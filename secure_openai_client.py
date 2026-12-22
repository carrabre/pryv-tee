from __future__ import annotations

"""
Secure OpenAI client implementation that uses secure HTTP transport
based on network-hardening-playbook.md recommendations
"""

from openai import OpenAI
import httpx
from http.cookiejar import CookieJar, DefaultCookiePolicy
import os
import re
import ssl
import time
from typing import Iterable
from urllib.parse import urlparse

from models import ANTHROPIC_BASE_URL, GOOGLE_BASE_URL, OPENAI_BASE_URL, PROVIDER_BASE_URLS, XAI_BASE_URL  # noqa: F401
from utils import runtime_log

_SENSITIVE_URL_QUERY_RE = re.compile(
    r"([?&](?:key|api_key|apikey|token|secret|access_token|auth|signature|jwt)=)([^&\s'\"]+)",
    re.IGNORECASE,
)


def _redact_sensitive_url_params(text: str) -> str:
    return _SENSITIVE_URL_QUERY_RE.sub(r"\1[REDACTED]", text)

class EgressNotAllowed(Exception):
    """A provider client was asked to reach a host outside its allowlist."""


def provider_host(base_url: str) -> str:
    """The host of a pinned provider base URL (models.PROVIDER_BASE_URLS); refuses any other URL.
    Provider clients reach only that host, an egress allowlist measured with the image."""
    if base_url not in PROVIDER_BASE_URLS:
        raise EgressNotAllowed("provider base URL is not one of the pinned endpoints")
    return urlparse(base_url).hostname


def check_egress(host: str | None, allowed_hosts: frozenset[str] | None) -> None:
    if allowed_hosts is not None and host not in allowed_hosts:
        raise EgressNotAllowed("egress to this host is not allowed for this client")


# A strict release refuses every server without post-quantum key exchange, except the hosts that
# PRYV_CLASSICAL_TLS_HOSTS names. The setting is measured and may name only hosts of this list: they never
# receive chats, files, search terms or their keys. scripts/nitro/secret_bundle.py has the same list.
CLASSICAL_TLS_CANDIDATES = frozenset({"api.pinata.cloud", "api.stripe.com"})
# Pinata's API had only classical key exchange on 2026-12-22, and without it no chat loads or saves.
DEFAULT_CLASSICAL_TLS_HOSTS = "api.pinata.cloud"


def classical_tls_hosts() -> frozenset[str]:
    """The hosts that may fall back to classical key exchange. Empty without the strict profile, which is
    what refuses the others."""
    value = os.environ.get("PRYV_CLASSICAL_TLS_HOSTS", DEFAULT_CLASSICAL_TLS_HOSTS)
    hosts = frozenset(host.strip() for host in value.split(",") if host.strip())
    if not hosts <= CLASSICAL_TLS_CANDIDATES:
        raise ValueError(f"PRYV_CLASSICAL_TLS_HOSTS may name only {', '.join(sorted(CLASSICAL_TLS_CANDIDATES))}")
    return hosts if os.environ.get("NITRO_TLS_PROFILE") == "strict" else frozenset()


def outbound_ssl_context(*, classical: bool = False) -> ssl.SSLContext:
    """TLS for the provider, storage and billing clients: certificates are always checked, and TLS 1.3 is
    the minimum unless PRYV_OUTBOUND_MIN_TLS_VERSION=TLSv1.2 allows an old server. A strict release never
    speaks TLS 1.2 (deployment/nitro/tls/strict.cnf). `classical` is for ExemptHostTransport only."""
    minimum = os.environ.get("PRYV_OUTBOUND_MIN_TLS_VERSION") or "TLSv1.3"
    if minimum not in ("TLSv1.2", "TLSv1.3"):
        raise ValueError("PRYV_OUTBOUND_MIN_TLS_VERSION must be TLSv1.3 or TLSv1.2")
    context = httpx.create_ssl_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2 if minimum == "TLSv1.2" else ssl.TLSVersion.TLSv1_3
    context.options |= ssl.OP_NO_TICKET
    if classical:
        context.set_ecdh_curve("X25519")
    return context


class ExemptHostTransport(httpx.BaseTransport):
    """The connections to one host of classical_tls_hosts(), and to no other host.

    Each asks for hybrid key exchange first. If that fails, X25519 is used for the next ten minutes. So the
    host gets hybrid connections as soon as it can take them, without a new release. TLS 1.3 and a valid
    certificate are required either way. Two attempts, because Python can name only one group per context
    until SSLContext.set_groups (3.15); whoever can block the first one can keep the connection classical.
    """

    CLASSICAL_FOR_S = 600.0

    def __init__(self, host: str, **options):
        self._host = host
        self._hybrid = httpx.HTTPTransport(verify=outbound_ssl_context(), **options)
        self._classical = httpx.HTTPTransport(verify=outbound_ssl_context(classical=True), **options)
        self._classical_until = 0.0

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        check_egress(request.url.host, frozenset({self._host}))
        if time.monotonic() < self._classical_until:
            return self._classical.handle_request(request)
        try:
            return self._hybrid.handle_request(request)
        except httpx.ConnectError:  # raised before any part of the request was sent
            response = self._classical.handle_request(request)
            self._classical_until = time.monotonic() + self.CLASSICAL_FOR_S
            return response

    def close(self) -> None:
        self._hybrid.close()
        self._classical.close()


def _outbound_verify(verify: object) -> object:
    if verify is False:
        raise ValueError("TLS certificate checks cannot be switched off")
    return outbound_ssl_context() if verify is True else verify


DEFAULT_OPENAI_CONNECT_TIMEOUT_S = 10.0
DEFAULT_OPENAI_READ_TIMEOUT_S = 600.0
DEFAULT_OPENAI_WRITE_TIMEOUT_S = 120.0
DEFAULT_OPENAI_POOL_TIMEOUT_S = 60.0


_AI_PROVIDER_HOSTS = (
    ("openai", "openai.com"),
    ("xai", "x.ai"),
    ("anthropic", "anthropic.com"),
    ("google", "googleapis.com"),
    ("google", "generativelanguage.googleapis.com"),
)


def _provider_label_for_host(host: str | None) -> str | None:
    if not isinstance(host, str) or not host:
        return None
    host_l = host.lower()
    for label, suffix in _AI_PROVIDER_HOSTS:
        if host_l == suffix or host_l.endswith(f".{suffix}"):
            return label
    return None


def _should_trace_transport(provider: str | None) -> bool:
    return provider is not None or os.environ.get("SECURE_HTTPX_TRACE_ALL", "0") == "1"


def _sanitize_request_path(url: str) -> str | None:
    try:
        path = urlparse(url).path or "/"
    except Exception:
        return None
    return path[:120] if len(path) > 120 else path


def _extract_upstream_request_id(response: httpx.Response) -> str | None:
    for header_name in ("x-request-id", "request-id", "anthropic-request-id", "x-goog-request-id"):
        value = str(response.headers.get(header_name, "") or "").strip()
        if value:
            return value
    return None


def _log_transport_event(event: str, payload: dict[str, object], *, level: str = "INFO") -> None:
    try:
        runtime_log(event, payload, level=level)
    except Exception:
        pass


def _sanitize_proxy_url(proxy_url: str) -> str:
    try:
        parsed = urlparse(proxy_url)
        host = parsed.hostname or "unknown"
        port = parsed.port
        scheme = parsed.scheme or "http"
        if port is not None:
            return f"{scheme}://{host}:{port}"
        return f"{scheme}://{host}"
    except Exception:
        return "[invalid-proxy-url]"


def resolve_proxy_url_from_env() -> tuple[str | None, str | None]:
    """
    Resolve the outbound proxy URL from explicit env vars first.

    In Nitro, blank proxy env vars are effectively a misconfiguration because
    the enclave cannot reach the internet directly. Fall back to the parent
    CONNECT proxy when Nitro mode is enabled.
    """
    candidates = (
        ("HTTPS_PROXY", os.environ.get("HTTPS_PROXY")),
        ("https_proxy", os.environ.get("https_proxy")),
        ("HTTP_PROXY", os.environ.get("HTTP_PROXY")),
        ("http_proxy", os.environ.get("http_proxy")),
    )
    for key, raw_value in candidates:
        value = str(raw_value or "").strip()
        if value:
            return value, f"env:{key}"

    if os.environ.get("NITRO_ENCLAVE_MODE") == "1":
        port = str(os.environ.get("PARENT_EGRESS_PROXY_PORT", "3128")).strip() or "3128"
        return f"http://127.0.0.1:{port}", "nitro-default"

    return None, None


def _maybe_log_proxy_resolution(proxy_url: str | None, source: str | None) -> None:
    if not proxy_url and not source:
        return None
    _log_transport_event(
        "ai.proxy.configured",
        {
            "proxy": _sanitize_proxy_url(proxy_url) if isinstance(proxy_url, str) and proxy_url else None,
            "source": source,
            "nitro_mode": os.environ.get("NITRO_ENCLAVE_MODE") == "1",
        },
    )
    return None


def _get_positive_timeout_seconds(env_name: str, default: float) -> float:
    try:
        value = float(os.environ.get(env_name, str(default)))
    except Exception:
        return default
    return value if value > 0 else default


def build_openai_timeout() -> httpx.Timeout:
    return httpx.Timeout(
        connect=_get_positive_timeout_seconds(
            "OPENAI_CONNECT_TIMEOUT_S",
            DEFAULT_OPENAI_CONNECT_TIMEOUT_S,
        ),
        read=_get_positive_timeout_seconds(
            "OPENAI_READ_TIMEOUT_S",
            DEFAULT_OPENAI_READ_TIMEOUT_S,
        ),
        write=_get_positive_timeout_seconds(
            "OPENAI_WRITE_TIMEOUT_S",
            DEFAULT_OPENAI_WRITE_TIMEOUT_S,
        ),
        pool=_get_positive_timeout_seconds(
            "OPENAI_POOL_TIMEOUT_S",
            DEFAULT_OPENAI_POOL_TIMEOUT_S,
        ),
    )


_TRACKING_HEADER_NAMES = (
    "cookie",
    "set-cookie",
    "referer",
    "x-forwarded-for",
    "x-real-ip",
    "x-originating-ip",
)


def strip_tracking_headers(headers):
    """Strip tracking, IP-forwarding, and SDK fingerprint headers in place."""
    for header in _TRACKING_HEADER_NAMES:
        headers.pop(header, None)

    # The OpenAI and Anthropic SDKs add X-Stainless-* headers describing this
    # host (OS, CPU architecture, exact runtime and SDK versions) and each call
    # (retry count, timeout). Providers don't need them to serve requests.
    for header in [name for name in headers if name.lower().startswith("x-stainless-")]:
        headers.pop(header, None)

    return headers


def _request_with_retry_and_tracing(
    send_fn,
    *,
    method,
    url,
    retries: int,
    backoff: float,
    retry_on_methods: set[str],
    retryable_exceptions: tuple[type[BaseException], ...],
    **kwargs,
):
    attempts = retries + 1
    last_exc = None
    method_upper = str(method).upper()
    request_url = str(url)
    parsed = urlparse(request_url)
    host = parsed.hostname or None
    provider = _provider_label_for_host(host)
    should_trace = _should_trace_transport(provider)
    path = _sanitize_request_path(request_url)
    for attempt in range(attempts):
        attempt_started_at = time.monotonic()
        try:
            response = send_fn(method, url, **kwargs)
            if should_trace:
                elapsed_ms = int((time.monotonic() - attempt_started_at) * 1000)
                payload: dict[str, object] = {
                    "provider": provider or "unknown",
                    "method": method_upper,
                    "host": host,
                    "path": path,
                    "status": response.status_code,
                    "elapsed_ms": elapsed_ms,
                    "attempt": attempt + 1,
                    "max_attempts": attempts,
                }
                upstream_request_id = _extract_upstream_request_id(response)
                if isinstance(upstream_request_id, str) and upstream_request_id:
                    payload["upstream_request_id"] = upstream_request_id
                _log_transport_event(
                    "ai.http.response",
                    payload,
                    level="WARNING" if response.status_code >= 500 or elapsed_ms >= 5000 else "INFO",
                )
            return response
        except retryable_exceptions as exc:
            last_exc = exc
            should_retry = method_upper in retry_on_methods and attempt < retries
            if should_trace:
                _log_transport_event(
                    "ai.http.retry" if should_retry else "ai.http.error",
                    {
                        "provider": provider or "unknown",
                        "method": method_upper,
                        "host": host,
                        "path": path,
                        "attempt": attempt + 1,
                        "max_attempts": attempts,
                        "elapsed_ms": int((time.monotonic() - attempt_started_at) * 1000),
                        "error_type": type(exc).__name__,
                        "error": _redact_sensitive_url_params(str(exc)),
                    },
                    level="WARNING" if should_retry else "ERROR",
                )
            if not should_retry:
                break
            time.sleep(backoff * (2 ** attempt))
            continue
    raise last_exc  # type: ignore[misc]


class SecureHTTPXClient(httpx.Client):
    """
    HTTPX client wrapper that implements secure headers based on our playbook
    and adds simple retries for transient transport errors.
    """

    def __init__(self, *args, retries: int = 3, backoff_factor: float = 0.2, retry_on_methods: Iterable[str] | None = None,
                 allowed_hosts: Iterable[str] | None = None, exempt_host: str | None = None, **kwargs):
        # None: any host (storage client). Provider and billing clients pass their pinned host.
        self._allowed_hosts = None if allowed_hosts is None else frozenset(allowed_hosts)
        # A jar that accepts no cookies. httpx otherwise keeps Set-Cookie values
        # (such as Cloudflare's __cf_bm and _cfuvid) and replays them on later
        # requests from the same client, which links those requests together.
        kwargs["cookies"] = CookieJar(policy=DefaultCookiePolicy(allowed_domains=[]))
        kwargs["verify"] = _outbound_verify(kwargs.get("verify", True))

        # Prefer HTTP/1.1 by default; many third-party APIs have flaky HTTP/2
        kwargs.setdefault("http2", False)
        kwargs.setdefault("trust_env", True)
        # Sane connection pooling limits by default
        kwargs.setdefault("limits", httpx.Limits(max_connections=100, max_keepalive_connections=20))

        if not any(kwargs.get(name) for name in ("proxy", "proxies", "mounts", "transport")):
            proxy_url, proxy_source = resolve_proxy_url_from_env()
            if proxy_url:
                kwargs["proxy"] = proxy_url
            _maybe_log_proxy_resolution(proxy_url, proxy_source)

        # The exemption belongs to the host: the client's other connections never use these.
        if exempt_host in classical_tls_hosts():
            options = {name: kwargs[name] for name in ("http2", "trust_env", "limits", "proxy") if name in kwargs}
            kwargs["mounts"] = {f"https://{exempt_host}": ExemptHostTransport(exempt_host, **options)}

        # Retry configuration
        self._retries = max(0, int(retries))
        self._backoff = float(backoff_factor)
        # Retry only idempotent methods by default to avoid duplicate LLM billing/side effects.
        self._retry_on_methods = {m.upper() for m in (retry_on_methods or ["GET", "HEAD", "OPTIONS"])}

        super().__init__(*args, **kwargs)

    def _merge_headers(self, headers):
        """Override to ensure no tracking headers are added"""
        return strip_tracking_headers(super()._merge_headers(headers))

    def send(self, request, **kwargs):  # type: ignore[override]
        # Every request passes here, including the OpenAI SDK's, which calls send() directly.
        check_egress(request.url.host, self._allowed_hosts)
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
                httpx.ReadError,
                httpx.ConnectError,
                httpx.RemoteProtocolError,
                httpx.WriteError,
                httpx.TimeoutException,
            ),
            **kwargs,
        )


def create_secure_openai_client(api_key: str, base_url: str = None):
    """
    Create a secure OpenAI client with privacy-preserving HTTP transport

    Args:
        api_key: OpenAI API key
        base_url: Optional base URL for API (e.g., for x.ai)

    Returns:
        OpenAI client configured with secure HTTP transport
    """
    # A pinned endpoint only: without an explicit base_url the SDK would read OPENAI_BASE_URL.
    base_url = base_url or OPENAI_BASE_URL
    http_client = SecureHTTPXClient(
        timeout=build_openai_timeout(),
        verify=True,  # Always verify SSL certificates
        follow_redirects=False,  # Don't follow redirects automatically
        allowed_hosts={provider_host(base_url)},
    )
    return OpenAI(api_key=api_key, http_client=http_client, base_url=base_url)
