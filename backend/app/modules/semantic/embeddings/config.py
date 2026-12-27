"""Local-first configurable Embedding service profile and egress policy checks."""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from app.core.config import EmbeddingProviderName, Settings

SILICONFLOW_DEFAULT_EMBEDDINGS_URL = "https://api.siliconflow.cn/v1/embeddings"

_ALWAYS_BLOCKED_HOSTS: frozenset[str] = frozenset(
    {
        "metadata.google.internal",
        "metadata",
        "169.254.169.254",
    }
)
_BUILTIN_LOOPBACK_HOSTS: frozenset[str] = frozenset(
    {"localhost", "localhost.localdomain", "127.0.0.1", "::1"}
)


@dataclass(frozen=True, slots=True)
class EmbeddingProfile:
    """Resolved non-secret profile defining vector isolation & endpoint policy."""

    provider: EmbeddingProviderName
    endpoint_url: str
    model_name: str
    model_version: str
    dimension: int
    send_dimensions_param: bool
    allow_external: bool
    is_external_endpoint: bool
    timeout_seconds: float
    batch_size: int
    max_retries: int
    api_key_source: str  # SILICONFLOW_API_KEY | EMBEDDING_API_KEY | none

    @property
    def profile_key(self) -> tuple[str, str, int]:
        return (self.model_name, self.model_version, self.dimension)

    def to_safe_dict(self) -> dict[str, Any]:
        """Return trace/API-safe metadata without any API key or credential."""
        return {
            "provider": self.provider,
            "endpoint_host": _safe_host_display(self.endpoint_url),
            "model_name": self.model_name,
            "model_version": self.model_version,
            "dimension": self.dimension,
            "is_external_endpoint": self.is_external_endpoint,
            "allow_external": self.allow_external,
            "api_key_source": self.api_key_source,
            "timeout_seconds": self.timeout_seconds,
            "batch_size": self.batch_size,
        }


def _safe_host_display(url: str) -> str:
    if not url:
        return ""
    parsed = urlparse(url)
    host = parsed.hostname or ""
    if parsed.port is not None:
        return f"{parsed.scheme}://{host}:{parsed.port}"
    return f"{parsed.scheme}://{host}" if parsed.scheme and host else host


def normalize_embedding_endpoint(provider: EmbeddingProviderName, raw_url: str) -> str:
    """Normalize base URL or full embeddings endpoint without duplicating path segments."""
    cleaned = raw_url.strip().rstrip("/")
    if provider == "siliconflow":
        if not cleaned:
            return SILICONFLOW_DEFAULT_EMBEDDINGS_URL
        if cleaned.endswith("/embeddings"):
            return cleaned
        if cleaned.endswith("/v1"):
            return f"{cleaned}/embeddings"
        return f"{cleaned}/v1/embeddings"

    if not cleaned:
        return ""

    if provider == "ollama":
        if cleaned.endswith("/api/embed") or cleaned.endswith("/embeddings"):
            return cleaned
        if cleaned.endswith("/v1"):
            return f"{cleaned}/embeddings"
        return f"{cleaned}/api/embed"

    # local_openai_compatible | openai_compatible
    if cleaned.endswith("/embeddings"):
        return cleaned
    return f"{cleaned}/embeddings"


def _parse_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return None


def classify_embedding_endpoint(
    endpoint_url: str,
    *,
    allowed_local_hosts: list[str] | tuple[str, ...],
) -> tuple[bool, str | None, str | None]:
    """Validate URL safety and return (is_external, error_code, error_reason)."""
    parsed = urlparse(endpoint_url)
    if parsed.scheme not in ("http", "https"):
        return True, "EMBEDDING_INVALID_URL", "Embedding 地址仅支持 http 或 https 协议"
    if parsed.username is not None or parsed.password is not None:
        return True, "EMBEDDING_INVALID_URL", "禁止在 Embedding 地址中内嵌凭据"
    host = (parsed.hostname or "").strip().lower().strip("[]")
    if not host:
        return True, "EMBEDDING_INVALID_URL", "Embedding 地址缺少有效主机名"
    if host in _ALWAYS_BLOCKED_HOSTS:
        return True, "EMBEDDING_SSRF_BLOCKED", "Embedding 目标元数据地址已被安全策略拦截"

    ip_lit = _parse_ip(host)
    if ip_lit is not None:
        if (
            ip_lit.is_link_local
            or ip_lit.is_multicast
            or ip_lit.is_unspecified
            or ip_lit.is_reserved
        ):
            return True, "EMBEDDING_SSRF_BLOCKED", "Embedding 目标 IP 属于保留/链路本地网段，已拦截"
        if ip_lit.is_loopback:
            return False, None, None

    allowlist = {h.strip().lower().strip("[]") for h in allowed_local_hosts if h.strip()}
    if host in _BUILTIN_LOOPBACK_HOSTS or host.endswith(".localhost") or host in allowlist:
        return False, None, None

    return True, None, None


def resolve_embedding_api_key(settings: Settings) -> tuple[str, str]:
    """Read credential strictly from the provider's dedicated backend env var.

    NEVER reuses LLM_API_KEY or cross-shares SILICONFLOW_API_KEY with other providers.
    """
    provider = settings.embedding_provider
    if provider == "siliconflow":
        key = settings.siliconflow_api_key.strip()
        return key, "SILICONFLOW_API_KEY"
    if provider == "openai_compatible":
        key = settings.embedding_api_key.strip()
        return key, "EMBEDDING_API_KEY"
    if provider in ("local_openai_compatible", "ollama"):
        key = settings.embedding_api_key.strip()
        return key, "EMBEDDING_API_KEY" if key else "none"
    return "", "none"


def resolve_embedding_profile(
    settings: Settings,
) -> tuple[EmbeddingProfile | None, str | None, str | None, str]:
    """Build validated EmbeddingProfile without touching network or returning secrets.

    Returns (profile, error_code, error_reason, api_key).
    When misconfigured or unauthorized, profile may still carry non-secret metadata
    for observability while error_code/error_reason explain why vector search degrades.
    """
    provider = settings.embedding_provider
    if provider == "disabled":
        return (
            None,
            "EMBEDDING_DISABLED",
            "未启用 Embedding 服务（EMBEDDING_PROVIDER=disabled）",
            "",
        )

    model_name = settings.embedding_model.strip()
    model_version = settings.embedding_model_version.strip() or "v1"
    endpoint_url = normalize_embedding_endpoint(provider, settings.embedding_api_base_url)
    api_key, key_source = resolve_embedding_api_key(settings)

    if not endpoint_url:
        profile = EmbeddingProfile(
            provider=provider,
            endpoint_url="",
            model_name=model_name,
            model_version=model_version,
            dimension=settings.embedding_dim,
            send_dimensions_param=settings.embedding_send_dimensions_param,
            allow_external=settings.embedding_allow_external,
            is_external_endpoint=provider in ("siliconflow", "openai_compatible"),
            timeout_seconds=settings.embedding_timeout_seconds,
            batch_size=settings.embedding_batch_size,
            max_retries=settings.embedding_max_retries,
            api_key_source=key_source,
        )
        return profile, "EMBEDDING_ENDPOINT_MISSING", "未配置 EMBEDDING_API_BASE_URL", ""

    is_external, url_err_code, url_err_reason = classify_embedding_endpoint(
        endpoint_url,
        allowed_local_hosts=settings.embedding_allowed_local_hosts,
    )
    profile = EmbeddingProfile(
        provider=provider,
        endpoint_url=endpoint_url,
        model_name=model_name,
        model_version=model_version,
        dimension=settings.embedding_dim,
        send_dimensions_param=settings.embedding_send_dimensions_param,
        allow_external=settings.embedding_allow_external,
        is_external_endpoint=is_external,
        timeout_seconds=settings.embedding_timeout_seconds,
        batch_size=settings.embedding_batch_size,
        max_retries=settings.embedding_max_retries,
        api_key_source=key_source,
    )
    if url_err_code is not None:
        return profile, url_err_code, url_err_reason, ""

    if not model_name:
        return profile, "EMBEDDING_MODEL_MISSING", "未配置 EMBEDDING_MODEL", ""

    if is_external and not settings.embedding_allow_external:
        return (
            profile,
            "EMBEDDING_EXTERNAL_DISABLED",
            "默认禁止向外部 Embedding 地址发送数据，需显式设置 EMBEDDING_ALLOW_EXTERNAL=true",
            "",
        )

    if provider == "siliconflow" and not api_key:
        return (
            profile,
            "EMBEDDING_API_KEY_MISSING",
            "缺少硅基流动专用凭据 SILICONFLOW_API_KEY（不复用对话模型密钥）",
            "",
        )

    if provider == "openai_compatible" and not api_key:
        return (
            profile,
            "EMBEDDING_API_KEY_MISSING",
            "缺少 EMBEDDING_API_KEY（不复用对话模型密钥）",
            "",
        )

    return profile, None, None, api_key
