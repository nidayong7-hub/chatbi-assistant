"""Real HTTP Embedding providers with DLP gating and strict dimension validation."""

from __future__ import annotations

import asyncio
import math
from typing import Any, Literal, Protocol, runtime_checkable

import httpx

from app.core.config import Settings
from app.core.errors import ServiceUnavailableError
from app.modules.llm_gateway.contracts import EgressBlockedError
from app.modules.llm_gateway.dlp import EnterpriseEgressDLP
from app.modules.semantic.embeddings.config import (
    EmbeddingProfile,
    resolve_embedding_profile,
)

EmbeddingContentKind = Literal["schema", "query"]

_RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({408, 429, 500, 502, 503, 504})


class EmbeddingProviderError(ServiceUnavailableError):
    """Safe domain error raised when embedding generation or validation fails."""

    default_code = "EMBEDDING_PROVIDER_ERROR"

    def __init__(self, detail: str, *, status_code: int = 502, code: str | None = None) -> None:
        super().__init__(detail, code=code or self.default_code, status_code=status_code)


@runtime_checkable
class EmbeddingProvider(Protocol):
    profile: EmbeddingProfile

    async def embed_texts(
        self,
        texts: list[str],
        *,
        content_kind: EmbeddingContentKind = "schema",
        no_egress: bool = False,
    ) -> list[list[float]]: ...


def validate_embedding_vectors(
    vectors: Any,
    *,
    expected_count: int,
    expected_dim: int,
) -> list[list[float]]:
    """Strictly verify vector count, element finiteness, non-zero norm, and exact dimension.

    NEVER truncates or zero-pads mismatched vectors.
    """
    if not isinstance(vectors, list) or len(vectors) != expected_count:
        got = len(vectors) if isinstance(vectors, list) else type(vectors).__name__
        raise EmbeddingProviderError(
            f"Embedding 返回条数不匹配（expected={expected_count}, got={got}）",
            code="EMBEDDING_COUNT_MISMATCH",
        )

    validated: list[list[float]] = []
    for raw_vec in vectors:
        if not isinstance(raw_vec, list):
            raise EmbeddingProviderError(
                "Embedding 向量格式非法（非数组）",
                code="EMBEDDING_INVALID_RESPONSE",
            )
        if len(raw_vec) != expected_dim:
            raise EmbeddingProviderError(
                f"Embedding 返回维度不匹配（expected={expected_dim}, got={len(raw_vec)}），"
                "已拒绝截断或填充",
                code="EMBEDDING_DIMENSION_MISMATCH",
            )
        floats: list[float] = []
        sq_sum = 0.0
        for item in raw_vec:
            if isinstance(item, bool) or not isinstance(item, (int, float)):
                raise EmbeddingProviderError(
                    "Embedding 向量包含非数值元素",
                    code="EMBEDDING_INVALID_RESPONSE",
                )
            val = float(item)
            if not math.isfinite(val):
                raise EmbeddingProviderError(
                    "Embedding 向量包含 NaN 或无穷值",
                    code="EMBEDDING_NON_FINITE_VECTOR",
                )
            floats.append(val)
            sq_sum += val * val
        if sq_sum <= 0.0:
            raise EmbeddingProviderError(
                "Embedding 返回了全零向量，已拒绝写入或检索",
                code="EMBEDDING_ZERO_VECTOR",
            )
        validated.append(floats)
    return validated


def _sanitize_texts(
    texts: list[str],
    *,
    dlp: EnterpriseEgressDLP,
    is_external: bool,
    content_kind: EmbeddingContentKind,
    no_egress: bool,
) -> list[str]:
    if not texts:
        return []
    if is_external and no_egress:
        raise EmbeddingProviderError(
            "禁出网策略阻断了向外部 Embedding 服务发送文本",
            status_code=403,
            code="NO_EGRESS_POLICY",
        )

    messages = [{"role": "user", "content": t} for t in texts]
    meta: dict[str, Any] = {"no_egress": bool(no_egress and is_external)}
    if content_kind == "schema":
        meta["content_kind"] = "schema"

    try:
        # Local endpoints still redact credentials/PII/DSNs; external endpoints also enforce
        # raw-row blocking on query texts and full L1 egress DLP boundaries.
        effective_dlp = (
            dlp
            if is_external
            else EnterpriseEgressDLP(
                block_on_credentials=False,
                block_on_db_stack=True,
                block_on_raw_rows=False,
            )
        )
        res = effective_dlp.sanitize_with_map(
            provider="embedding",
            model_name="embedding",
            messages=messages,
            dlp_level="L1",
            metadata=meta,
        )
    except EgressBlockedError as exc:
        raise EmbeddingProviderError(
            f"Embedding 文本未通过出网脱敏策略 ({', '.join(exc.matched_rules)})",
            status_code=403,
            code="EMBEDDING_DLP_BLOCKED",
        ) from exc

    return [str(m.get("content", "")) for m in res.payload.sanitized_messages]


def _extract_openai_embeddings(data: Any, *, expected_count: int) -> list[Any]:
    if not isinstance(data, dict):
        raise EmbeddingProviderError(
            "Embedding 服务响应不是合法 JSON 对象",
            code="EMBEDDING_INVALID_RESPONSE",
        )
    items = data.get("data")
    if not isinstance(items, list):
        raise EmbeddingProviderError(
            "Embedding 服务响应缺少 data 数组",
            code="EMBEDDING_INVALID_RESPONSE",
        )
    if len(items) != expected_count:
        raise EmbeddingProviderError(
            f"Embedding 返回条数不匹配（expected={expected_count}, got={len(items)}）",
            code="EMBEDDING_COUNT_MISMATCH",
        )

    indexed: list[tuple[int, Any]] = []
    seen_indices: set[int] = set()
    for pos, item in enumerate(items):
        if not isinstance(item, dict) or "embedding" not in item:
            raise EmbeddingProviderError(
                "Embedding 响应条目缺少 embedding 字段",
                code="EMBEDDING_INVALID_RESPONSE",
            )
        raw_idx = item.get("index", pos)
        if isinstance(raw_idx, bool) or not isinstance(raw_idx, int):
            raise EmbeddingProviderError(
                "Embedding 响应 index 字段非法",
                code="EMBEDDING_INVALID_RESPONSE",
            )
        if raw_idx in seen_indices or not (0 <= raw_idx < expected_count):
            raise EmbeddingProviderError(
                "Embedding 响应 index 重复或越界",
                code="EMBEDDING_INVALID_RESPONSE",
            )
        seen_indices.add(raw_idx)
        indexed.append((raw_idx, item["embedding"]))

    indexed.sort(key=lambda pair: pair[0])
    return [vec for _, vec in indexed]


class OpenAICompatibleEmbeddingProvider:
    """OpenAI-compatible /embeddings client (covers local TEI/vLLM/Ollama-v1 & SiliconFlow)."""

    def __init__(
        self,
        *,
        profile: EmbeddingProfile,
        api_key: str = "",
        transport: httpx.AsyncBaseTransport | None = None,
        dlp: EnterpriseEgressDLP | None = None,
        retry_base_delay: float = 0.2,
    ) -> None:
        self.profile = profile
        self._api_key = api_key
        self._transport = transport
        self._dlp = dlp or EnterpriseEgressDLP()
        self._retry_base_delay = retry_base_delay

    async def embed_texts(
        self,
        texts: list[str],
        *,
        content_kind: EmbeddingContentKind = "schema",
        no_egress: bool = False,
    ) -> list[list[float]]:
        if not texts:
            return []
        if self.profile.is_external_endpoint and not self.profile.allow_external:
            raise EmbeddingProviderError(
                "外部 Embedding 出网未授权",
                status_code=403,
                code="EMBEDDING_EXTERNAL_DISABLED",
            )
        if self.profile.provider in ("siliconflow", "openai_compatible") and not self._api_key:
            raise EmbeddingProviderError(
                f"缺少专用凭据 {self.profile.api_key_source}",
                status_code=503,
                code="EMBEDDING_API_KEY_MISSING",
            )

        sanitized = _sanitize_texts(
            texts,
            dlp=self._dlp,
            is_external=self.profile.is_external_endpoint,
            content_kind=content_kind,
            no_egress=no_egress,
        )

        body: dict[str, Any] = {
            "model": self.profile.model_name,
            "input": sanitized,
            "encoding_format": "float",
        }
        if self.profile.send_dimensions_param:
            body["dimensions"] = self.profile.dimension

        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        last_err = "unknown"
        async with httpx.AsyncClient(
            timeout=self.profile.timeout_seconds,
            transport=self._transport,
        ) as client:
            for attempt in range(self.profile.max_retries + 1):
                try:
                    resp = await client.post(
                        self.profile.endpoint_url,
                        headers=headers,
                        json=body,
                    )
                except httpx.TimeoutException as exc:
                    last_err = "timeout"
                    if attempt < self.profile.max_retries:
                        await asyncio.sleep(self._retry_base_delay * (2**attempt))
                        continue
                    raise EmbeddingProviderError(
                        f"Embedding 服务请求超时（>{self.profile.timeout_seconds}s）",
                        code="EMBEDDING_TIMEOUT",
                    ) from exc
                except httpx.TransportError as exc:
                    last_err = type(exc).__name__
                    if attempt < self.profile.max_retries:
                        await asyncio.sleep(self._retry_base_delay * (2**attempt))
                        continue
                    raise EmbeddingProviderError(
                        f"Embedding 服务连接失败 ({last_err})",
                        code="EMBEDDING_TRANSPORT_ERROR",
                    ) from exc

                if resp.status_code == 200:
                    try:
                        payload = resp.json()
                    except ValueError as exc:
                        raise EmbeddingProviderError(
                            "Embedding 服务返回非 JSON 响应",
                            code="EMBEDDING_INVALID_RESPONSE",
                        ) from exc
                    raw_vecs = _extract_openai_embeddings(payload, expected_count=len(sanitized))
                    return validate_embedding_vectors(
                        raw_vecs,
                        expected_count=len(sanitized),
                        expected_dim=self.profile.dimension,
                    )

                last_err = f"HTTP {resp.status_code}"
                if (
                    resp.status_code in _RETRYABLE_STATUS_CODES
                    and attempt < self.profile.max_retries
                ):
                    await asyncio.sleep(self._retry_base_delay * (2**attempt))
                    continue
                if resp.status_code == 401:
                    raise EmbeddingProviderError(
                        "Embedding 服务鉴权失败 (HTTP 401)，已立即中止后续批次",
                        status_code=401,
                        code="EMBEDDING_AUTH_ERROR",
                    )
                if resp.status_code == 403:
                    raise EmbeddingProviderError(
                        "Embedding 服务拒绝访问 (HTTP 403)，已立即中止后续批次",
                        status_code=403,
                        code="EMBEDDING_FORBIDDEN",
                    )
                raise EmbeddingProviderError(
                    f"Embedding 服务返回错误状态 ({last_err})",
                    status_code=502,
                    code="EMBEDDING_HTTP_ERROR",
                )

        raise EmbeddingProviderError(f"Embedding 调用失败 ({last_err})")


class OllamaEmbeddingProvider:
    """Native Ollama /api/embed client (falls back to OpenAI-compatible if /embeddings URL)."""

    def __init__(
        self,
        *,
        profile: EmbeddingProfile,
        api_key: str = "",
        transport: httpx.AsyncBaseTransport | None = None,
        dlp: EnterpriseEgressDLP | None = None,
        retry_base_delay: float = 0.2,
    ) -> None:
        self.profile = profile
        self._api_key = api_key
        self._transport = transport
        self._dlp = dlp or EnterpriseEgressDLP()
        self._retry_base_delay = retry_base_delay
        self._compat = (
            OpenAICompatibleEmbeddingProvider(
                profile=profile,
                api_key=api_key,
                transport=transport,
                dlp=self._dlp,
                retry_base_delay=retry_base_delay,
            )
            if profile.endpoint_url.endswith("/embeddings")
            else None
        )

    async def embed_texts(
        self,
        texts: list[str],
        *,
        content_kind: EmbeddingContentKind = "schema",
        no_egress: bool = False,
    ) -> list[list[float]]:
        if self._compat is not None:
            return await self._compat.embed_texts(
                texts, content_kind=content_kind, no_egress=no_egress
            )
        if not texts:
            return []
        if self.profile.is_external_endpoint and not self.profile.allow_external:
            raise EmbeddingProviderError(
                "外部 Embedding 出网未授权",
                status_code=403,
                code="EMBEDDING_EXTERNAL_DISABLED",
            )
        sanitized = _sanitize_texts(
            texts,
            dlp=self._dlp,
            is_external=self.profile.is_external_endpoint,
            content_kind=content_kind,
            no_egress=no_egress,
        )
        body: dict[str, Any] = {
            "model": self.profile.model_name,
            "input": sanitized,
        }
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        async with httpx.AsyncClient(
            timeout=self.profile.timeout_seconds,
            transport=self._transport,
        ) as client:
            for attempt in range(self.profile.max_retries + 1):
                try:
                    resp = await client.post(
                        self.profile.endpoint_url,
                        headers=headers,
                        json=body,
                    )
                except httpx.TimeoutException as exc:
                    if attempt < self.profile.max_retries:
                        await asyncio.sleep(self._retry_base_delay * (2**attempt))
                        continue
                    raise EmbeddingProviderError(
                        f"Ollama Embedding 请求超时（>{self.profile.timeout_seconds}s）",
                        code="EMBEDDING_TIMEOUT",
                    ) from exc
                except httpx.TransportError as exc:
                    if attempt < self.profile.max_retries:
                        await asyncio.sleep(self._retry_base_delay * (2**attempt))
                        continue
                    raise EmbeddingProviderError(
                        f"Ollama Embedding 连接失败 ({type(exc).__name__})",
                        code="EMBEDDING_TRANSPORT_ERROR",
                    ) from exc

                if resp.status_code == 200:
                    try:
                        payload = resp.json()
                    except ValueError as exc:
                        raise EmbeddingProviderError(
                            "Ollama Embedding 返回非 JSON 响应",
                            code="EMBEDDING_INVALID_RESPONSE",
                        ) from exc
                    if not isinstance(payload, dict) or "embeddings" not in payload:
                        raise EmbeddingProviderError(
                            "Ollama Embedding 响应缺少 embeddings 字段",
                            code="EMBEDDING_INVALID_RESPONSE",
                        )
                    return validate_embedding_vectors(
                        payload["embeddings"],
                        expected_count=len(sanitized),
                        expected_dim=self.profile.dimension,
                    )
                if (
                    resp.status_code in _RETRYABLE_STATUS_CODES
                    and attempt < self.profile.max_retries
                ):
                    await asyncio.sleep(self._retry_base_delay * (2**attempt))
                    continue
                if resp.status_code == 401:
                    raise EmbeddingProviderError(
                        "Ollama Embedding 鉴权失败 (HTTP 401)，已立即中止后续批次",
                        status_code=401,
                        code="EMBEDDING_AUTH_ERROR",
                    )
                if resp.status_code == 403:
                    raise EmbeddingProviderError(
                        "Ollama Embedding 拒绝访问 (HTTP 403)，已立即中止后续批次",
                        status_code=403,
                        code="EMBEDDING_FORBIDDEN",
                    )
                raise EmbeddingProviderError(
                    f"Ollama Embedding 返回错误状态 (HTTP {resp.status_code})",
                    status_code=502,
                    code="EMBEDDING_HTTP_ERROR",
                )
        raise EmbeddingProviderError("Ollama Embedding 调用失败")


def resolve_embedding_provider(
    settings: Settings,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[EmbeddingProfile | None, EmbeddingProvider | None, str | None, str | None]:
    """Instantiate real EmbeddingProvider from settings or return exact degradation reason."""
    profile, err_code, err_reason, api_key = resolve_embedding_profile(settings)
    if profile is None or err_code is not None:
        return profile, None, err_code, err_reason

    if profile.provider == "ollama":
        return (
            profile,
            OllamaEmbeddingProvider(profile=profile, api_key=api_key, transport=transport),
            None,
            None,
        )
    return (
        profile,
        OpenAICompatibleEmbeddingProvider(profile=profile, api_key=api_key, transport=transport),
        None,
        None,
    )
