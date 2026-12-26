"""SSRF protection and structured host/port validation for datasource connections."""

from __future__ import annotations

import ipaddress
import re
import socket
from dataclasses import dataclass

from app.core.errors import BadRequestError, ForbiddenError


@dataclass(frozen=True, slots=True)
class ValidatedTarget:
    """DNS-resolved and SSRF-validated target bound to a concrete safe IP."""

    hostname: str
    ip: str
    port: int
    is_ip_literal: bool


_HOST_FORBIDDEN_CHARS_RE = re.compile(r"[\s/@?#\\:\x00-\x1f\x7f]")
_ALWAYS_BLOCKED_HOSTS: frozenset[str] = frozenset(
    {
        "metadata.google.internal",
        "metadata",
        "169.254.169.254",
    }
)
_LOOPBACK_HOSTNAMES: frozenset[str] = frozenset({"localhost", "localhost.localdomain"})


def _is_ip_literal(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return None


def _check_ip(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
    *,
    allow_private: bool,
) -> None:
    if ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved:
        raise ForbiddenError(
            "Target datasource IP address is in a reserved/link-local range",
            code="SSRF_HOST_BLOCKED",
        )
    if not allow_private and (ip.is_loopback or ip.is_private):
        raise ForbiddenError(
            "Loopback and private network datasource hosts are blocked by SSRF policy",
            code="SSRF_HOST_BLOCKED",
        )


def resolve_and_validate_target(
    host: str,
    port: int,
    *,
    allow_private: bool = False,
) -> ValidatedTarget:
    """Validate host/port structurally, resolve DNS, and pin a concrete SSRF-safe IP."""
    cleaned = host.strip()
    if not cleaned:
        raise BadRequestError("Datasource host must not be empty", code="INVALID_HOST")
    if ("://" in cleaned or _HOST_FORBIDDEN_CHARS_RE.search(cleaned)) and (
        _is_ip_literal(cleaned) is None
    ):
        raise BadRequestError(
            "Datasource host contains forbidden URL syntax or characters",
            code="INVALID_HOST",
        )
    if not (1 <= port <= 65535):
        raise BadRequestError("Datasource port must be between 1 and 65535", code="INVALID_PORT")

    lowered = cleaned.strip("[]").lower()
    if lowered in _ALWAYS_BLOCKED_HOSTS:
        raise ForbiddenError(
            "Target metadata host is blocked by SSRF policy",
            code="SSRF_HOST_BLOCKED",
        )
    if not allow_private and (lowered in _LOOPBACK_HOSTNAMES or lowered.endswith(".localhost")):
        raise ForbiddenError(
            "Loopback hostname is blocked by SSRF policy",
            code="SSRF_HOST_BLOCKED",
        )

    ip_lit = _is_ip_literal(cleaned)
    if ip_lit is not None:
        _check_ip(ip_lit, allow_private=allow_private)
        return ValidatedTarget(
            hostname=str(ip_lit),
            ip=str(ip_lit),
            port=port,
            is_ip_literal=True,
        )

    try:
        addr_infos = socket.getaddrinfo(cleaned, port, type=socket.SOCK_STREAM)
    except OSError:
        raise ForbiddenError(
            "Datasource hostname could not be resolved for SSRF verification",
            code="SSRF_HOST_UNRESOLVED",
        ) from None

    if not addr_infos:
        raise ForbiddenError(
            "Datasource hostname resolved to no addresses",
            code="SSRF_HOST_UNRESOLVED",
        )

    pinned_ip: str | None = None
    for info in addr_infos:
        ip_str = str(info[4][0])
        resolved_ip = _is_ip_literal(ip_str)
        if resolved_ip is None:
            continue
        _check_ip(resolved_ip, allow_private=allow_private)
        if pinned_ip is None:
            pinned_ip = str(resolved_ip)

    if pinned_ip is None:
        raise ForbiddenError(
            "Datasource hostname resolved to no valid IP addresses",
            code="SSRF_HOST_UNRESOLVED",
        )

    return ValidatedTarget(
        hostname=cleaned,
        ip=pinned_ip,
        port=port,
        is_ip_literal=False,
    )


def validate_datasource_host_port(
    host: str,
    port: int,
    *,
    allow_private: bool = False,
) -> str:
    """Validate host/port structurally and reject forbidden SSRF target IPs."""
    return resolve_and_validate_target(host, port, allow_private=allow_private).hostname
