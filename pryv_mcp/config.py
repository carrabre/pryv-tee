from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec


DEFAULT_REQUIRED_SCOPE = "pryv:mcp"
OFFLINE_ACCESS_SCOPE = "offline_access"


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except Exception:
        return default


def _env_optional_str(name: str) -> str | None:
    raw = os.environ.get(name)
    if raw is None:
        return None
    value = str(raw).strip()
    return value or None


def _default_mcp_domain(domain_name: str) -> str:
    host = str(domain_name or "").strip()
    if not host or host in {"localhost", "127.0.0.1"}:
        return "127.0.0.1"
    if host.count(".") >= 2:
        return "mcp." + ".".join(host.split(".")[1:])
    return f"mcp.{host}"


@dataclass(slots=True)
class MCPConfig:
    host: str
    port: int
    public_base_url: str
    issuer_url: str
    resource_server_url: str
    sqlite_path: str
    parent_proxy_port: int
    internal_shared_secret: str
    access_token_ttl_sec: int
    refresh_token_ttl_sec: int
    auth_request_ttl_sec: int
    browser_session_ttl_sec: int
    cookie_name: str
    cookie_secure: bool
    web_app_base_url: str
    pryv_auth_shared_secret: str | None
    enable_wallet_login_fallback: bool
    service_documentation_url: str | None
    subscription_url: str | None
    jwt_private_key_path: str
    jwt_private_key_pem: str | None
    cookie_secret_raw: str | None
    required_scope: str

    @classmethod
    def from_env(cls) -> "MCPConfig":
        domain_name = os.environ.get("DOMAIN_NAME", "localhost")
        mcp_domain = os.environ.get("MCP_DOMAIN_NAME") or _default_mcp_domain(domain_name)
        public_base_url = os.environ.get("MCP_PUBLIC_BASE_URL") or (
            "http://127.0.0.1:3002"
            if mcp_domain == "127.0.0.1"
            else f"https://{mcp_domain}"
        )
        issuer_url = os.environ.get("MCP_ISSUER_URL") or public_base_url
        resource_server_url = os.environ.get("MCP_RESOURCE_SERVER_URL") or f"{public_base_url.rstrip('/')}/mcp"
        # Local development uses a private file; production should set an
        # application-owned persistent path.
        sqlite_path = os.environ.get("MCP_SQLITE_PATH", "/tmp/pryv-mcp.db")  # nosec B108
        return cls(
            host=os.environ.get("MCP_HOST", "127.0.0.1"),
            port=_env_int("MCP_PORT", 3002),
            public_base_url=public_base_url.rstrip("/"),
            issuer_url=issuer_url.rstrip("/"),
            resource_server_url=resource_server_url.rstrip("/"),
            sqlite_path=sqlite_path,
            parent_proxy_port=_env_int("PARENT_PROXY_PORT", 5000),
            internal_shared_secret=os.environ.get("MCP_INTERNAL_SHARED_SECRET", ""),
            access_token_ttl_sec=_env_int("MCP_ACCESS_TOKEN_TTL_SEC", 900),
            refresh_token_ttl_sec=_env_int("MCP_REFRESH_TOKEN_TTL_SEC", 30 * 24 * 60 * 60),
            auth_request_ttl_sec=_env_int("MCP_AUTH_REQUEST_TTL_SEC", 10 * 60),
            browser_session_ttl_sec=_env_int("MCP_BROWSER_SESSION_TTL_SEC", 24 * 60 * 60),
            cookie_name=os.environ.get("MCP_COOKIE_NAME", "pryv_mcp_session"),
            cookie_secure=_env_bool("MCP_COOKIE_SECURE", True),
            web_app_base_url=(
                os.environ.get("MCP_WEB_APP_BASE_URL") or "http://127.0.0.1:8743"
            ).rstrip("/"),
            pryv_auth_shared_secret=(
                _env_optional_str("PRYV_AUTH_SHARED_SECRET")
                or _env_optional_str("AUTH_SECRET")
                or _env_optional_str("NEXTAUTH_SECRET")
            ),
            enable_wallet_login_fallback=_env_bool("MCP_ENABLE_WALLET_LOGIN_FALLBACK", False),
            service_documentation_url=_env_optional_str("MCP_SERVICE_DOCUMENTATION_URL"),
            subscription_url=_env_optional_str("MCP_SUBSCRIPTION_URL"),
            jwt_private_key_path=os.environ.get("MCP_JWT_PRIVATE_KEY_PATH", "/var/lib/pryv/mcp/es256-private-key.pem"),
            jwt_private_key_pem=os.environ.get("MCP_JWT_PRIVATE_KEY_PEM"),
            cookie_secret_raw=_env_optional_str("MCP_COOKIE_SECRET"),
            required_scope=os.environ.get("MCP_REQUIRED_SCOPE", DEFAULT_REQUIRED_SCOPE),
        )

    def ensure_runtime_dirs(self) -> None:
        Path(self.sqlite_path).parent.mkdir(parents=True, exist_ok=True)
        Path(self.jwt_private_key_path).parent.mkdir(parents=True, exist_ok=True)

    def is_resource_allowed(self, resource: str | None) -> bool:
        if resource in (None, "", self.resource_server_url):
            return True
        return str(resource).rstrip("/") == self.resource_server_url

    def is_redirect_uri_allowed(self, redirect_uri: str) -> bool:
        try:
            parsed = urlparse(redirect_uri)
        except Exception:
            return False
        if parsed.scheme == "https":
            return bool(parsed.netloc) and not parsed.fragment
        if parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}:
            return not parsed.fragment
        return False

    def allowed_registration_scopes(self) -> list[str]:
        return [self.required_scope, OFFLINE_ACCESS_SCOPE]

    def transport_allowed_hosts(self) -> list[str]:
        hosts: list[str] = ["127.0.0.1:*", "localhost:*", "[::1]:*"]
        for candidate in (self.public_base_url, self.resource_server_url):
            parsed = urlparse(candidate)
            netloc = str(parsed.netloc or "").strip()
            hostname = str(parsed.hostname or "").strip()
            if netloc and netloc not in hosts:
                hosts.append(netloc)
            if hostname:
                if hostname not in hosts:
                    hosts.append(hostname)
                wildcard = f"{hostname}:*"
                if wildcard not in hosts:
                    hosts.append(wildcard)
        return hosts

    def transport_allowed_origins(self) -> list[str]:
        origins: list[str] = ["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"]
        for candidate in (self.public_base_url, self.resource_server_url):
            parsed = urlparse(candidate)
            if not parsed.scheme or not parsed.netloc:
                continue
            origin = f"{parsed.scheme}://{parsed.netloc}"
            if origin not in origins:
                origins.append(origin)
        return origins

    def shared_web_auth_enabled(self) -> bool:
        return bool(self.web_app_base_url and self.pryv_auth_shared_secret)

    def mcp_continue_path(self, request_id: str) -> str:
        return f"/mcp/continue?{urlencode({'request_id': request_id})}"

    def web_login_url(self, request_id: str) -> str:
        params = urlencode({"redirect": self.mcp_continue_path(request_id)})
        return f"{self.web_app_base_url}/login?{params}"

    def web_logout_url(self, request_id: str) -> str:
        return self._merge_query_params(
            f"{self.web_app_base_url}/logout",
            {
                "redirect": self.mcp_continue_path(request_id),
            },
        )

    def web_account_subscription_url(self, request_id: str) -> str:
        return self._merge_query_params(
            f"{self.web_app_base_url}/account",
            {
                "section": "subscription",
                "mcp_request_id": request_id,
            },
        )

    @staticmethod
    def _merge_query_params(base_url: str, params: dict[str, str]) -> str:
        parsed = urlparse(base_url)
        merged = dict(parse_qsl(parsed.query, keep_blank_values=True))
        merged.update(params)
        return urlunparse(parsed._replace(query=urlencode(merged)))

    def load_private_key_pem(self) -> str:
        self.ensure_runtime_dirs()
        raw_env = self.jwt_private_key_pem
        if isinstance(raw_env, str) and raw_env.strip():
            return raw_env.replace("\\n", "\n")

        key_path = Path(self.jwt_private_key_path)
        if key_path.exists():
            return key_path.read_text(encoding="utf-8")

        private_key = ec.generate_private_key(ec.SECP256R1())
        pem = private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        ).decode("utf-8")
        fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(pem)
        os.chmod(key_path, 0o600)
        return pem

    def load_public_key_pem(self) -> str:
        private_key = serialization.load_pem_private_key(
            self.load_private_key_pem().encode("utf-8"),
            password=None,
        )
        public_key = private_key.public_key()
        return public_key.public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        ).decode("utf-8")

    def cookie_secret(self) -> str:
        if isinstance(self.cookie_secret_raw, str) and self.cookie_secret_raw:
            return self.cookie_secret_raw
        digest = hashlib.sha256(self.load_private_key_pem().encode("utf-8")).hexdigest()
        return digest
