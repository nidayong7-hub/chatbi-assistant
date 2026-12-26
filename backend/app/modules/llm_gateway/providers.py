"""Commercial LLM provider routing abstractions (OpenAI-compatible, Anthropic, Mock)."""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any, Literal, Protocol, runtime_checkable

import httpx
from pydantic import BaseModel, Field

from app.core.errors import ServiceUnavailableError

ProviderName = Literal["openai_compatible", "anthropic", "mock"]

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)


class LLMProviderError(ServiceUnavailableError):
    """Safe domain error raised when an outbound LLM provider call fails."""

    default_code = "LLM_PROVIDER_ERROR"

    def __init__(self, detail: str, *, status_code: int = 502, code: str | None = None) -> None:
        super().__init__(detail, code=code or self.default_code, status_code=status_code)


class LLMRequest(BaseModel):
    model: str
    messages: list[dict[str, Any]]
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    max_tokens: int = Field(default=1024, ge=1, le=32768)
    timeout_seconds: float = Field(default=60.0, gt=0.0, le=300.0)
    max_retries: int = Field(default=2, ge=0, le=5)
    json_mode: bool = False


class LLMResponse(BaseModel):
    provider: str
    model: str
    content: str
    parsed_json: dict[str, Any] | list[Any] | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    latency_ms: int = 0
    ttft_ms: int | None = None


def extract_json_payload(content: str) -> dict[str, Any] | list[Any]:
    """Parse strict JSON or fenced ```json``` output from an LLM response."""
    stripped = content.strip()
    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, (dict, list)):
            return parsed
    except json.JSONDecodeError:
        pass

    fence = _JSON_FENCE_RE.search(stripped)
    if fence:
        try:
            parsed = json.loads(fence.group(1))
            if isinstance(parsed, (dict, list)):
                return parsed
        except json.JSONDecodeError:
            pass

    raise LLMProviderError(
        "LLM response did not contain valid JSON object", code="LLM_INVALID_JSON"
    )


@runtime_checkable
class LLMProvider(Protocol):
    name: str

    async def complete(self, request: LLMRequest) -> LLMResponse: ...


def _is_retryable_status(code: int) -> bool:
    return code in (408, 429, 500, 502, 503, 504)


class OpenAICompatibleProvider:
    """Routes requests to any OpenAI-compatible /chat/completions endpoint."""

    name = "openai_compatible"

    def __init__(
        self,
        *,
        api_base_url: str,
        api_key: str,
        transport: httpx.AsyncBaseTransport | None = None,
        retry_base_delay: float = 0.25,
    ) -> None:
        self._base_url = api_base_url.rstrip("/")
        self._api_key = api_key
        self._transport = transport
        self._retry_base_delay = retry_base_delay

    async def complete(self, request: LLMRequest) -> LLMResponse:
        if not self._api_key:
            raise LLMProviderError(
                "LLM_API_KEY is not configured for openai_compatible provider",
                status_code=503,
                code="LLM_NOT_CONFIGURED",
            )
        url = f"{self._base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        body: dict[str, Any] = {
            "model": request.model,
            "messages": request.messages,
            "temperature": request.temperature,
            "max_tokens": request.max_tokens,
        }
        if request.json_mode:
            body["response_format"] = {"type": "json_object"}

        t0 = time.perf_counter()
        last_err: str = "unknown error"
        async with httpx.AsyncClient(
            timeout=request.timeout_seconds, transport=self._transport
        ) as client:
            for attempt in range(request.max_retries + 1):
                try:
                    resp = await client.post(url, headers=headers, json=body)
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    last_err = type(exc).__name__
                    if attempt < request.max_retries:
                        await asyncio.sleep(self._retry_base_delay * (2**attempt))
                        continue
                    raise LLMProviderError(
                        f"LLM provider transport failure after retries ({last_err})",
                        code="LLM_TIMEOUT"
                        if isinstance(exc, httpx.TimeoutException)
                        else "LLM_TRANSPORT_ERROR",
                    ) from exc

                if resp.status_code == 200:
                    try:
                        data = resp.json()
                        if not isinstance(data, dict):
                            raise TypeError("Expected JSON object response")
                        choices = data.get("choices") or []
                        if not choices or not isinstance(choices[0], dict):
                            raise LLMProviderError(
                                "LLM response contained no choices",
                                code="LLM_INVALID_RESPONSE",
                            )
                        msg = choices[0].get("message") or {}
                        raw_content = msg.get("content")
                        content = "" if raw_content is None else str(raw_content)
                        raw_usage = data.get("usage")
                        usage: dict[str, Any] = raw_usage if isinstance(raw_usage, dict) else {}
                        model_out = str(data.get("model") or request.model)
                    except LLMProviderError:
                        raise
                    except (ValueError, KeyError, TypeError, AttributeError) as exc:
                        raise LLMProviderError(
                            f"LLM response payload could not be parsed ({type(exc).__name__})",
                            code="LLM_INVALID_RESPONSE",
                        ) from exc
                    latency_ms = max(0, int((time.perf_counter() - t0) * 1000))
                    parsed = extract_json_payload(content) if request.json_mode else None
                    return LLMResponse(
                        provider=self.name,
                        model=model_out,
                        content=content,
                        parsed_json=parsed,
                        prompt_tokens=usage.get("prompt_tokens"),
                        completion_tokens=usage.get("completion_tokens"),
                        latency_ms=latency_ms,
                    )

                last_err = f"HTTP {resp.status_code}"
                if _is_retryable_status(resp.status_code) and attempt < request.max_retries:
                    await asyncio.sleep(self._retry_base_delay * (2**attempt))
                    continue
                raise LLMProviderError(
                    f"LLM provider returned error status ({last_err})",
                    status_code=502,
                )

        raise LLMProviderError(f"LLM provider failed ({last_err})")


class AnthropicProvider:
    """Routes requests to Anthropic /messages API."""

    name = "anthropic"

    def __init__(
        self,
        *,
        api_base_url: str = "https://api.anthropic.com/v1",
        api_key: str,
        anthropic_version: str = "2023-06-01",
        transport: httpx.AsyncBaseTransport | None = None,
        retry_base_delay: float = 0.25,
    ) -> None:
        self._base_url = api_base_url.rstrip("/")
        self._api_key = api_key
        self._anthropic_version = anthropic_version
        self._transport = transport
        self._retry_base_delay = retry_base_delay

    async def complete(self, request: LLMRequest) -> LLMResponse:
        if not self._api_key:
            raise LLMProviderError(
                "LLM_API_KEY is not configured for anthropic provider",
                status_code=503,
                code="LLM_NOT_CONFIGURED",
            )
        system_parts: list[str] = []
        chat_messages: list[dict[str, Any]] = []
        for msg in request.messages:
            role = str(msg.get("role", "user")).lower()
            if role == "system":
                system_parts.append(str(msg.get("content", "")))
            else:
                chat_messages.append(
                    {
                        "role": "assistant" if role == "assistant" else "user",
                        "content": str(msg.get("content", "")),
                    }
                )

        body: dict[str, Any] = {
            "model": request.model,
            "messages": chat_messages,
            "max_tokens": request.max_tokens,
            "temperature": request.temperature,
        }
        if system_parts:
            body["system"] = "\n\n".join(system_parts)

        headers = {
            "x-api-key": self._api_key,
            "anthropic-version": self._anthropic_version,
            "Content-Type": "application/json",
        }
        url = f"{self._base_url}/messages"
        t0 = time.perf_counter()
        last_err = "unknown error"

        async with httpx.AsyncClient(
            timeout=request.timeout_seconds, transport=self._transport
        ) as client:
            for attempt in range(request.max_retries + 1):
                try:
                    resp = await client.post(url, headers=headers, json=body)
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    last_err = type(exc).__name__
                    if attempt < request.max_retries:
                        await asyncio.sleep(self._retry_base_delay * (2**attempt))
                        continue
                    raise LLMProviderError(
                        f"Anthropic provider transport failure after retries ({last_err})",
                        code="LLM_TIMEOUT"
                        if isinstance(exc, httpx.TimeoutException)
                        else "LLM_TRANSPORT_ERROR",
                    ) from exc

                if resp.status_code == 200:
                    try:
                        data = resp.json()
                        if not isinstance(data, dict):
                            raise TypeError("Expected JSON object response")
                        blocks = data.get("content") or []
                        if not isinstance(blocks, list):
                            raise TypeError("Expected list content blocks")
                        content = "".join(
                            str(b.get("text", ""))
                            for b in blocks
                            if isinstance(b, dict) and b.get("type") == "text"
                        )
                        raw_usage = data.get("usage")
                        usage: dict[str, Any] = raw_usage if isinstance(raw_usage, dict) else {}
                        model_out = str(data.get("model") or request.model)
                    except LLMProviderError:
                        raise
                    except (ValueError, KeyError, TypeError, AttributeError) as exc:
                        raise LLMProviderError(
                            f"Anthropic response payload could not be parsed "
                            f"({type(exc).__name__})",
                            code="LLM_INVALID_RESPONSE",
                        ) from exc
                    latency_ms = max(0, int((time.perf_counter() - t0) * 1000))
                    parsed = extract_json_payload(content) if request.json_mode else None
                    return LLMResponse(
                        provider=self.name,
                        model=model_out,
                        content=content,
                        parsed_json=parsed,
                        prompt_tokens=usage.get("input_tokens"),
                        completion_tokens=usage.get("output_tokens"),
                        latency_ms=latency_ms,
                    )

                last_err = f"HTTP {resp.status_code}"
                if _is_retryable_status(resp.status_code) and attempt < request.max_retries:
                    await asyncio.sleep(self._retry_base_delay * (2**attempt))
                    continue
                raise LLMProviderError(
                    f"Anthropic provider returned error status ({last_err})",
                    status_code=502,
                )

        raise LLMProviderError(f"Anthropic provider failed ({last_err})")


class MockTestProvider:
    """Deterministic in-process provider for tests and offline development."""

    name = "mock"

    def __init__(
        self,
        handler: Callable[[LLMRequest], Awaitable[LLMResponse] | LLMResponse] | None = None,
        *,
        default_content: str = '{"ok": true}',
        prompt_tokens: int = 42,
        completion_tokens: int = 18,
    ) -> None:
        self._handler = handler
        self._default_content = default_content
        self._prompt_tokens = prompt_tokens
        self._completion_tokens = completion_tokens
        self.recorded_requests: list[LLMRequest] = []

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.recorded_requests.append(request)
        if self._handler is not None:
            res = self._handler(request)
            if asyncio.iscoroutine(res):
                awaited = await res
                assert isinstance(awaited, LLMResponse)
                return awaited
            assert isinstance(res, LLMResponse)
            return res
        parsed = extract_json_payload(self._default_content) if request.json_mode else None
        return LLMResponse(
            provider=self.name,
            model=request.model,
            content=self._default_content,
            parsed_json=parsed,
            prompt_tokens=self._prompt_tokens,
            completion_tokens=self._completion_tokens,
            latency_ms=5,
        )


def build_provider(
    provider_name: str,
    *,
    api_base_url: str,
    api_key: str,
) -> LLMProvider:
    """Instantiate the configured commercial LLM provider adapter."""
    normalized = provider_name.strip().lower()
    if normalized in ("openai", "openai_compatible"):
        return OpenAICompatibleProvider(api_base_url=api_base_url, api_key=api_key)
    if normalized == "anthropic":
        return AnthropicProvider(api_base_url=api_base_url, api_key=api_key)
    if normalized == "mock":
        return MockTestProvider()
    raise LLMProviderError(f"Unsupported LLM provider '{provider_name}'", status_code=400)
