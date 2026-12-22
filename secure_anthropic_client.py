"""
Secure Anthropic client implementation built on httpx2 (required by anthropic 2.x)
with the same privacy, proxy, cookie, and retry hardening as SecureHTTPXClient.
"""

from __future__ import annotations

from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import Iterable

from anthropic import Anthropic
import httpx2

from secure_openai_client import (
    ANTHROPIC_BASE_URL,
    _maybe_log_proxy_resolution,
    _outbound_verify,
    _request_with_retry_and_tracing,
    check_egress,
    provider_host,
    resolve_proxy_url_from_env,
    strip_tracking_headers,
)


class SecureAnthropicHTTPXClient(httpx2.Client):
    """Privacy-preserving httpx2.Client for the Anthropic 2.x SDK."""

    def __init__(
        self,
        *args,
        retries: int = 3,
        backoff_factor: float = 0.2,
        retry_on_methods: Iterable[str] | None = None,
        **kwargs,
    ):
        kwargs["cookies"] = CookieJar(policy=DefaultCookiePolicy(allowed_domains=[]))
        kwargs["verify"] = _outbound_verify(kwargs.get("verify", True))
        kwargs.setdefault("http2", False)
        kwargs.setdefault("trust_env", True)
        kwargs.setdefault(
            "limits",
            httpx2.Limits(max_connections=100, max_keepalive_connections=20),
        )

        if not kwargs.get("proxy") and not kwargs.get("mounts") and not kwargs.get("transport"):
            proxy_url, proxy_source = resolve_proxy_url_from_env()
            if proxy_url:
                kwargs["proxy"] = proxy_url
            _maybe_log_proxy_resolution(proxy_url, proxy_source)

        self._retries = max(0, int(retries))
        self._backoff = float(backoff_factor)
        self._retry_on_methods = {
            m.upper() for m in (retry_on_methods or ["GET", "HEAD", "OPTIONS"])
        }

        super().__init__(*args, **kwargs)

    def _merge_headers(self, headers):
        return strip_tracking_headers(super()._merge_headers(headers))

    def send(self, request, **kwargs):  # type: ignore[override]
        check_egress(request.url.host, frozenset({provider_host(ANTHROPIC_BASE_URL)}))
        return super().send(request, **kwargs)

    def request(self, method, url, **kwargs):  # type: ignore[override]
        return _request_with_retry_and_tracing(
            super().request,
            method=method,
            url=url,
            retries=self._retries,
            backoff=self._backoff,
            retry_on_methods=self._retry_on_methods,
            retryable_exceptions=(
                httpx2.ReadError,
                httpx2.ConnectError,
                httpx2.RemoteProtocolError,
                httpx2.WriteError,
                httpx2.TimeoutException,
            ),
            **kwargs,
        )


def create_secure_anthropic_client(api_key: str) -> Anthropic:
    """Create an Anthropic client with privacy-preserving httpx2 transport."""
    http_client = SecureAnthropicHTTPXClient(
        timeout=httpx2.Timeout(connect=10.0, read=300.0, write=120.0, pool=60.0),
        verify=True,
        follow_redirects=False,
    )

    # A pinned endpoint only: without an explicit base_url the SDK would read ANTHROPIC_BASE_URL.
    return Anthropic(api_key=api_key, http_client=http_client, base_url=ANTHROPIC_BASE_URL)


