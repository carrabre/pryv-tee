"""
Secure OpenAI client implementation that uses secure HTTP transport
based on network-hardening-playbook.md recommendations
"""

from openai import OpenAI
import httpx
import time
from typing import Iterable


class SecureHTTPXClient(httpx.Client):
    """
    HTTPX client wrapper that implements secure headers based on our playbook
    and adds simple retries for transient transport errors.
    """

    def __init__(self, *args, retries: int = 3, backoff_factor: float = 0.2, retry_on_methods: Iterable[str] | None = None, **kwargs):
        # Set secure default headers
        default_headers = {
            "User-Agent": "Mozilla/5.0 (TEEProxy)",
            "Accept-Language": "",
            "DNT": "1",
            "Sec-GPC": "1",
        }

        if "headers" in kwargs:
            kwargs["headers"].update(default_headers)
        else:
            kwargs["headers"] = default_headers

        # Disable cookies
        kwargs["cookies"] = None

        # Prefer HTTP/1.1 by default; many third-party APIs have flaky HTTP/2
        kwargs.setdefault("http2", False)
        # Sane connection pooling limits by default
        kwargs.setdefault("limits", httpx.Limits(max_connections=100, max_keepalive_connections=20))

        # Retry configuration
        self._retries = max(0, int(retries))
        self._backoff = float(backoff_factor)
        # Retry on these methods by default (safe to retry; also include POST if no response was received)
        self._retry_on_methods = {m.upper() for m in (retry_on_methods or ["GET", "HEAD", "OPTIONS", "DELETE", "PUT", "POST"])}

        super().__init__(*args, **kwargs)

    def _merge_headers(self, headers):
        """Override to ensure no tracking headers are added"""
        merged = super()._merge_headers(headers)

        # Remove any tracking headers
        tracking_headers = [
            "cookie",
            "set-cookie",
            "referer",
            "x-forwarded-for",
            "x-real-ip",
            "x-originating-ip",
        ]

        for header in tracking_headers:
            merged.pop(header, None)

        return merged

    def request(self, method, url, **kwargs):  # type: ignore[override]
        attempts = self._retries + 1
        last_exc = None
        method_upper = str(method).upper()
        for attempt in range(attempts):
            try:
                return super().request(method, url, **kwargs)
            except (
                httpx.ReadError,
                httpx.ConnectError,
                httpx.RemoteProtocolError,
                httpx.WriteError,
                httpx.TimeoutException,
            ) as exc:
                last_exc = exc
                # Only retry for chosen methods
                if method_upper not in self._retry_on_methods:
                    break
                # Stop if this was our last attempt
                if attempt >= self._retries:
                    break
                # Exponential backoff
                sleep_s = self._backoff * (2 ** attempt)
                time.sleep(sleep_s)
                continue
        # Exhausted retries or not eligible; re-raise last exception
        raise last_exc  # type: ignore[misc]


def create_secure_openai_client(api_key: str, base_url: str = None):
    """
    Create a secure OpenAI client with privacy-preserving HTTP transport

    Args:
        api_key: OpenAI API key
        base_url: Optional base URL for API (e.g., for x.ai)

    Returns:
        OpenAI client configured with secure HTTP transport
    """
    # Create secure HTTPX client
    http_client = SecureHTTPXClient(
        timeout=httpx.Timeout(connect=10.0, read=300.0, write=120.0, pool=60.0),
        verify=True,  # Always verify SSL certificates
        follow_redirects=False,  # Don't follow redirects automatically
    )

    # Create OpenAI client with secure HTTP client
    client_kwargs = {"api_key": api_key, "http_client": http_client}

    if base_url:
        client_kwargs["base_url"] = base_url

    return OpenAI(**client_kwargs)
