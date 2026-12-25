"""Bounded public-IP lookup that rejects local or invalid addresses."""

from __future__ import annotations

import ipaddress
import http.client
import ssl
import socket
import time
from dataclasses import dataclass
from typing import Callable
from urllib.parse import urlsplit

from ireboot.address_policy import is_public_unicast


@dataclass(frozen=True)
class PublicIPResult:
    address: str | None
    attempts: int
    error: str | None = None


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """Connect to a prevalidated IP while retaining hostname TLS verification."""

    def __init__(self, host: str, address: str, port: int, timeout: int):
        self._pinned_address = address
        self._tls_context = ssl.create_default_context()
        super().__init__(host, port=port, timeout=timeout, context=self._tls_context)

    def connect(self):
        raw_socket = socket.create_connection(
            (self._pinned_address, self.port), timeout=self.timeout
        )
        self.sock = self._tls_context.wrap_socket(raw_socket, server_hostname=self.host)


def parse_public_ip(response_text: str) -> str | None:
    """Return a canonical globally routable IP, or None for any other value."""
    if not isinstance(response_text, str) or len(response_text) > 128:
        return None
    try:
        address = ipaddress.ip_address(response_text.strip())
    except ValueError:
        return None
    if not is_public_unicast(address):
        return None
    return str(address)


def _resolve_public_addresses(host: str) -> list[str]:
    results = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return [entry[4][0] for entry in results]


def _request_text(url: str, timeout: int, addresses: list[str]) -> str:
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise ValueError("invalid public IP service URL")
    target = parts.path or "/"
    if parts.query:
        target += f"?{parts.query}"
    last_error: OSError | None = None
    for address in addresses:
        connection = _PinnedHTTPSConnection(
            parts.hostname, address, parts.port or 443, timeout
        )
        try:
            connection.request(
                "GET", target, headers={"Accept": "text/plain", "User-Agent": "iReboot/0.1"}
            )
            response = connection.getresponse()
            if response.status != 200:
                raise OSError("public IP service returned a non-success status")
            return response.read(129).decode("ascii", errors="strict")
        except OSError as error:
            last_error = error
        finally:
            connection.close()
    if last_error:
        raise last_error
    raise OSError("public IP service has no usable address")


def check_public_ip(
    settings,
    *,
    request: Callable[[str, int, list[str]], str | bytes] | None = None,
    resolver: Callable[[str], list[str]] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> PublicIPResult:
    """Resolve a public address with finite attempts and no redirects."""
    request = request or _request_text
    resolver = resolver or _resolve_public_addresses
    host = urlsplit(settings.public_ip_url).hostname
    if not host:
        return PublicIPResult(None, 0, "public_ip_unavailable")

    for attempt in range(1, settings.public_ip_retries + 1):
        try:
            resolved = resolver(host)
            addresses = [ipaddress.ip_address(value) for value in resolved]
            if not addresses or any(not is_public_unicast(address) for address in addresses):
                raise ValueError("service host resolved to a non-public address")
            response = request(
                settings.public_ip_url, settings.public_ip_timeout_seconds,
                [str(address) for address in addresses],
            )
            if isinstance(response, bytes):
                response = response.decode("ascii", errors="strict")
            public_ip = parse_public_ip(response)
            if public_ip:
                return PublicIPResult(public_ip, attempt)
        except (OSError, UnicodeError, ValueError):
            pass
        if attempt < settings.public_ip_retries:
            sleep(1)
    return PublicIPResult(None, settings.public_ip_retries, "public_ip_unavailable")
