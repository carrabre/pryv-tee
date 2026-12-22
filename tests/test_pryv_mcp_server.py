from __future__ import annotations

import asyncio
import base64
import hmac
import os
import time
from hashlib import sha256
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

pytest.importorskip("mcp", reason="MCP sidecar tests require the optional Python 3.11+ mcp dependency")

from pryv_mcp.config import MCPConfig
from pryv_mcp.shared_web_auth import PRYV_AUTH_COOKIE_NAME
from pryv_mcp.server import build_server
from starlette.testclient import TestClient

os.environ.setdefault("WALLET_HASH_SALT", "test-wallet-hash-salt")


def _config(tmp_path: Path) -> MCPConfig:
    return MCPConfig(
        host="127.0.0.1",
        port=3002,
        public_base_url="https://mcp.example.com",
        issuer_url="https://mcp.example.com",
        resource_server_url="https://mcp.example.com/mcp",
        sqlite_path=str(tmp_path / "oauth.db"),
        parent_proxy_port=5000,
        internal_shared_secret="test-internal-secret",
        access_token_ttl_sec=900,
        refresh_token_ttl_sec=3600,
        auth_request_ttl_sec=600,
        browser_session_ttl_sec=3600,
        cookie_name="pryv_mcp_session",
        cookie_secure=True,
        web_app_base_url="https://www.example.com",
        pryv_auth_shared_secret="shared-auth-secret",
        enable_wallet_login_fallback=False,
        service_documentation_url=None,
        subscription_url=None,
        jwt_private_key_path=str(tmp_path / "es256-private-key.pem"),
        jwt_private_key_pem=None,
        cookie_secret_raw=None,
        required_scope="pryv:mcp",
    )


class DummyInternalClient:
    def __init__(self, status: dict[str, object] | None = None):
        self.status = status or {"has_subscription": True, "tier": "pro"}
        self.calls: list[tuple[str, bool]] = []

    async def get_account_status(self, *, user_id: str, allow_live_refresh: bool = False):
        self.calls.append((user_id, allow_live_refresh))
        return self.status


def _make_pryv_auth_cookie(wallet_address: str, secret: str, *, expires_at: int | None = None) -> str:
    exp = expires_at if expires_at is not None else int(time.time()) + 300
    addr_b64 = base64.urlsafe_b64encode(wallet_address.encode("utf-8")).decode("utf-8").rstrip("=")
    payload = f"{wallet_address}|{exp}".encode("utf-8")
    sig = hmac.new(secret.encode("utf-8"), payload, sha256).digest()
    sig_b64 = base64.urlsafe_b64encode(sig).decode("utf-8").rstrip("=")
    return f"{addr_b64}.{exp}.{sig_b64}"


def _seed_auth_request(server, request_id: str) -> None:
    server.pryv_store.save_auth_request(
        {
            "request_id": request_id,
            "client_id": "codex-cli",
            "redirect_uri": "http://127.0.0.1:62859/callback",
            "redirect_uri_provided_explicitly": True,
            "state": "oauth-state",
            "scopes": ["pryv:mcp"],
            "code_challenge": "code-challenge",
            "resource": server.pryv_config.resource_server_url,
            "created_at": int(time.time()),
            "expires_at": int(time.time()) + 600,
            "wallet_nonce": None,
            "wallet_message": None,
            "wallet_message_expires_at": None,
            "completed_at": None,
            "browser_session_id": None,
        }
    )


def _parse_redirect_params(location: str) -> dict[str, list[str]]:
    parts = urlparse(location)
    return parse_qs(parts.query or parts.fragment)


def _pkce_challenge(verifier: str) -> str:
    return base64.urlsafe_b64encode(sha256(verifier.encode("utf-8")).digest()).decode("utf-8").rstrip("=")


def test_build_server_lists_tools_and_resources(tmp_path: Path) -> None:
    server = build_server(config=_config(tmp_path))

    tools = asyncio.run(server.list_tools())
    resources = asyncio.run(server.list_resources())

    tool_names = {tool.name for tool in tools}
    assert tool_names == {"chat.run", "agent.command", "pii.preview", "account.status"}

    chat_tool = next(tool for tool in tools if tool.name == "chat.run")
    assert chat_tool.execution is not None
    assert chat_tool.execution.taskSupport == "optional"

    agent_tool = next(tool for tool in tools if tool.name == "agent.command")
    assert agent_tool.execution is not None
    assert agent_tool.execution.taskSupport == "optional"

    resource_uris = {str(resource.uri) for resource in resources}
    assert resource_uris == {"pryv://models", "pryv://capabilities"}


def test_streamable_http_accepts_public_mcp_host_header(tmp_path: Path) -> None:
    server = build_server(config=_config(tmp_path), internal_client=DummyInternalClient())

    with TestClient(server.streamable_http_app(), base_url="https://mcp.example.com") as client:
        response = client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest", "version": "1.0"},
                },
            },
        )

    assert response.status_code == 401
    assert response.json()["error"] == "invalid_token"


def test_dynamic_registration_defaults_include_offline_access_for_codex_oauth(tmp_path: Path) -> None:
    server = build_server(config=_config(tmp_path), internal_client=DummyInternalClient())
    redirect_uri = "http://127.0.0.1:62859/callback"
    verifier = "codex-login-test-verifier"

    with TestClient(server.streamable_http_app(), base_url="https://mcp.example.com") as client:
        registration = client.post(
            "/register",
            json={
                "redirect_uris": [redirect_uri],
                "client_name": "codex-cli",
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
            },
        )
        assert registration.status_code == 201
        client_info = registration.json()
        assert client_info["scope"] == "pryv:mcp offline_access"

        authorization = client.get(
            "/authorize",
            params={
                "response_type": "code",
                "client_id": client_info["client_id"],
                "state": "oauth-state",
                "code_challenge": _pkce_challenge(verifier),
                "code_challenge_method": "S256",
                "redirect_uri": redirect_uri,
                "scope": "pryv:mcp offline_access",
            },
            follow_redirects=False,
        )

    assert authorization.status_code == 302
    assert authorization.headers["location"].startswith("https://mcp.example.com/oauth/interaction?request_id=")


def test_codex_oauth_flow_issues_refresh_token_and_authorizes_mcp_transport(tmp_path: Path) -> None:
    config = _config(tmp_path)
    server = build_server(config=config, internal_client=DummyInternalClient({"has_subscription": True, "tier": "pro"}))
    redirect_uri = "http://127.0.0.1:62859/callback"
    verifier = "codex-login-test-verifier"
    wallet_address = "0x1111111111111111111111111111111111111111"

    with TestClient(server.streamable_http_app(), base_url="https://mcp.example.com") as client:
        registration = client.post(
            "/register",
            json={
                "redirect_uris": [redirect_uri],
                "client_name": "codex-cli",
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
            },
        )
        assert registration.status_code == 201
        client_info = registration.json()

        authorization = client.get(
            "/authorize",
            params={
                "response_type": "code",
                "client_id": client_info["client_id"],
                "state": "oauth-state",
                "code_challenge": _pkce_challenge(verifier),
                "code_challenge_method": "S256",
                "redirect_uri": redirect_uri,
                "scope": "pryv:mcp offline_access",
            },
            follow_redirects=False,
        )
        assert authorization.status_code == 302
        request_id = parse_qs(urlparse(authorization.headers["location"]).query)["request_id"][0]

        cookie = _make_pryv_auth_cookie(wallet_address, config.pryv_auth_shared_secret or "")
        client.cookies.set(PRYV_AUTH_COOKIE_NAME, cookie)
        consent_page = client.get(
            "/oauth/interaction",
            params={"request_id": request_id},
            follow_redirects=False,
        )
        assert consent_page.status_code == 200

        approved = client.post(
            "/oauth/interaction",
            data={
                "step": "consent",
                "request_id": request_id,
                "decision": "approve",
            },
            follow_redirects=False,
        )
        assert approved.status_code == 302
        callback_params = _parse_redirect_params(approved.headers["location"])
        assert callback_params["state"] == ["oauth-state"]
        code = callback_params["code"][0]

        token_response = client.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "client_id": client_info["client_id"],
                "client_secret": client_info["client_secret"],
                "code": code,
                "redirect_uri": redirect_uri,
                "code_verifier": verifier,
            },
        )
        assert token_response.status_code == 200
        tokens = token_response.json()
        assert tokens["token_type"] == "Bearer"
        assert tokens["scope"] == "pryv:mcp offline_access"
        assert tokens["access_token"]
        assert tokens["refresh_token"]

        mcp_response = client.post(
            "/mcp",
            headers={
                "Accept": "application/json, text/event-stream",
                "Authorization": f"Bearer {tokens['access_token']}",
            },
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest", "version": "1.0"},
                },
            },
        )
        assert mcp_response.status_code == 200
        assert mcp_response.json()["result"]["serverInfo"]["name"] == "Pryv MCP"


def test_oauth_interaction_redirects_to_pryv_login_without_shared_web_session(tmp_path: Path) -> None:
    server = build_server(config=_config(tmp_path), internal_client=DummyInternalClient())
    request_id = "authreq_" + ("1" * 32)
    _seed_auth_request(server, request_id)

    with TestClient(server.streamable_http_app()) as client:
        response = client.get(
            "/oauth/interaction",
            params={"request_id": request_id},
            follow_redirects=False,
        )

    assert response.status_code == 302
    assert response.headers["location"] == (
        "https://www.example.com/login"
        f"?redirect=%2Fmcp%2Fcontinue%3Frequest_id%3D{request_id}"
    )


def test_oauth_interaction_redirects_to_pryv_login_for_expired_shared_web_session(tmp_path: Path) -> None:
    config = _config(tmp_path)
    server = build_server(config=config, internal_client=DummyInternalClient())
    request_id = "authreq_" + ("2" * 32)
    _seed_auth_request(server, request_id)
    expired_cookie = _make_pryv_auth_cookie(
        "0x1111111111111111111111111111111111111111",
        config.pryv_auth_shared_secret or "",
        expires_at=int(time.time()) - 60,
    )

    with TestClient(server.streamable_http_app()) as client:
        client.cookies.set(PRYV_AUTH_COOKIE_NAME, expired_cookie)
        response = client.get(
            "/oauth/interaction",
            params={"request_id": request_id},
            follow_redirects=False,
        )

    assert response.status_code == 302
    assert response.headers["location"] == (
        "https://www.example.com/login"
        f"?redirect=%2Fmcp%2Fcontinue%3Frequest_id%3D{request_id}"
    )


def test_oauth_interaction_from_web_without_auth_renders_terminal_error_and_clears_stale_session(tmp_path: Path) -> None:
    config = _config(tmp_path)
    server = build_server(config=config, internal_client=DummyInternalClient())
    request_id = "authreq_" + ("8" * 32)
    _seed_auth_request(server, request_id)

    with TestClient(server.streamable_http_app()) as client:
        client.cookies.set(config.cookie_name, "bs_missing")
        response = client.get(
            "/oauth/interaction",
            params={"request_id": request_id, "from_web": "1"},
            follow_redirects=False,
        )

    assert response.status_code == 200
    assert "Unable to continue MCP login" in response.text
    assert "Pryv could not find the short-lived web sign-in cookie" in response.text
    assert "location" not in response.headers
    set_cookie = response.headers.get("set-cookie") or ""
    assert f"{config.cookie_name}=" in set_cookie
    assert "max-age=0" in set_cookie.lower()


def test_oauth_interaction_clears_stale_mcp_session_cookie_on_web_login_redirect(tmp_path: Path) -> None:
    config = _config(tmp_path)
    server = build_server(config=config, internal_client=DummyInternalClient())
    request_id = "authreq_" + ("9" * 32)
    _seed_auth_request(server, request_id)

    with TestClient(server.streamable_http_app()) as client:
        client.cookies.set(config.cookie_name, "bs_missing")
        response = client.get(
            "/oauth/interaction",
            params={"request_id": request_id},
            follow_redirects=False,
        )

    assert response.status_code == 302
    assert response.headers["location"] == (
        "https://www.example.com/login"
        f"?redirect=%2Fmcp%2Fcontinue%3Frequest_id%3D{request_id}"
    )
    set_cookie = response.headers.get("set-cookie") or ""
    assert f"{config.cookie_name}=" in set_cookie
    assert "max-age=0" in set_cookie.lower()


def test_valid_shared_web_session_renders_consent_and_sets_local_mcp_cookie(tmp_path: Path) -> None:
    config = _config(tmp_path)
    internal_client = DummyInternalClient({"has_subscription": True, "tier": "pro"})
    server = build_server(config=config, internal_client=internal_client)
    request_id = "authreq_" + ("3" * 32)
    _seed_auth_request(server, request_id)
    wallet_address = "0x1111111111111111111111111111111111111111"
    cookie = _make_pryv_auth_cookie(
        wallet_address,
        config.pryv_auth_shared_secret or "",
    )

    with TestClient(server.streamable_http_app()) as client:
        client.cookies.set(PRYV_AUTH_COOKIE_NAME, cookie)
        response = client.get(
            "/oauth/interaction",
            params={"request_id": request_id, "from_web": "1"},
            follow_redirects=False,
        )
        local_cookie = client.cookies.get(config.cookie_name)

    assert response.status_code == 200
    assert "Approve Pryv MCP access" in response.text
    assert "Already signed in to Pryv" in response.text
    assert "Connected wallet:" in response.text
    assert "0x1111...1111" in response.text
    assert "Sign out and switch wallet" in response.text
    assert "Sign in with the wallet" not in response.text
    assert local_cookie
    assert "pryv_mcp_session=" in (response.headers.get("set-cookie") or "")
    assert internal_client.calls


def test_switch_account_clears_local_mcp_session_and_redirects_to_pryv_logout(tmp_path: Path) -> None:
    config = _config(tmp_path)
    server = build_server(config=config, internal_client=DummyInternalClient())
    request_id = "authreq_" + ("7" * 32)
    _seed_auth_request(server, request_id)
    session_id = "bs_switch_wallet"
    server.pryv_store.save_browser_session(
        session_id=session_id,
        user_id="user_123",
        wallet_address="0x4444444444444444444444444444444444444444",
        expires_at=int(time.time()) + 600,
    )

    with TestClient(server.streamable_http_app()) as client:
        client.cookies.set(config.cookie_name, session_id)
        response = client.get(
            "/oauth/switch-account",
            params={"request_id": request_id},
            follow_redirects=False,
        )

    assert response.status_code == 302
    assert response.headers["location"] == (
        "https://www.example.com/logout"
        f"?redirect=%2Fmcp%2Fcontinue%3Frequest_id%3D{request_id}"
    )
    assert server.pryv_store.get_browser_session(session_id) is None
    assert config.cookie_name in (response.headers.get("set-cookie") or "")
    assert "max-age=0" in (response.headers.get("set-cookie") or "").lower()


def test_valid_shared_web_session_without_subscription_redirects_to_account_billing(tmp_path: Path) -> None:
    config = _config(tmp_path)
    internal_client = DummyInternalClient({"has_subscription": False, "tier": "free"})
    server = build_server(config=config, internal_client=internal_client)
    request_id = "authreq_" + ("4" * 32)
    _seed_auth_request(server, request_id)
    cookie = _make_pryv_auth_cookie(
        "0x2222222222222222222222222222222222222222",
        config.pryv_auth_shared_secret or "",
    )

    with TestClient(server.streamable_http_app()) as client:
        client.cookies.set(PRYV_AUTH_COOKIE_NAME, cookie)
        response = client.get(
            "/oauth/interaction",
            params={"request_id": request_id, "from_web": "1"},
            follow_redirects=False,
        )

    assert response.status_code == 302
    assert response.headers["location"] == (
        "https://www.example.com/account"
        f"?section=subscription&mcp_request_id={request_id}"
    )


def test_shared_web_session_preserves_consent_approve_and_deny_paths(tmp_path: Path) -> None:
    config = _config(tmp_path)
    internal_client = DummyInternalClient({"has_subscription": True, "tier": "basic"})
    server = build_server(config=config, internal_client=internal_client)
    deny_request_id = "authreq_" + ("5" * 32)
    approve_request_id = "authreq_" + ("6" * 32)
    _seed_auth_request(server, deny_request_id)
    _seed_auth_request(server, approve_request_id)
    cookie = _make_pryv_auth_cookie(
        "0x3333333333333333333333333333333333333333",
        config.pryv_auth_shared_secret or "",
    )

    with TestClient(server.streamable_http_app(), base_url="https://testserver") as client:
        client.cookies.set(PRYV_AUTH_COOKIE_NAME, cookie)
        deny_bootstrap = client.get(
            "/oauth/interaction",
            params={"request_id": deny_request_id},
            follow_redirects=False,
        )
        assert deny_bootstrap.status_code == 200

        deny_response = client.post(
            "/oauth/interaction",
            data={
                "step": "consent",
                "request_id": deny_request_id,
                "decision": "deny",
            },
            follow_redirects=False,
        )

        approve_bootstrap = client.get(
            "/oauth/interaction",
            params={"request_id": approve_request_id},
            follow_redirects=False,
        )
        assert approve_bootstrap.status_code == 200

        approve_response = client.post(
            "/oauth/interaction",
            data={
                "step": "consent",
                "request_id": approve_request_id,
                "decision": "approve",
            },
            follow_redirects=False,
        )

    assert deny_response.status_code == 302
    deny_parts = urlparse(deny_response.headers["location"])
    deny_query = _parse_redirect_params(deny_response.headers["location"])
    assert deny_parts.scheme in {"http", "https"}
    assert deny_query["error"] == ["access_denied"]
    assert deny_query["state"] == ["oauth-state"]

    assert approve_response.status_code == 302
    approve_parts = urlparse(approve_response.headers["location"])
    approve_query = _parse_redirect_params(approve_response.headers["location"])
    assert approve_parts.scheme in {"http", "https"}
    assert approve_query["state"] == ["oauth-state"]
    assert approve_query["code"][0].startswith("code_")


@pytest.mark.parametrize(("padding_mib", "expected_status"), [(5, 200), (21, 413)])
def test_streamable_http_accepts_request_bodies_up_to_20_mib(
    tmp_path: Path, padding_mib: int, expected_status: int
) -> None:
    config = _config(tmp_path)
    server = build_server(config=config, internal_client=DummyInternalClient())
    server.pryv_store.save_grant(
        grant_id="grant-body-limit",
        user_id="user-body-limit",
        client_id="client-body-limit",
        scopes=[config.required_scope],
        resource=config.resource_server_url,
    )
    access_token = server.pryv_provider._issue_access_token(
        user_id="user-body-limit",
        client_id="client-body-limit",
        scopes=[config.required_scope],
        resource=config.resource_server_url,
        grant_id="grant-body-limit",
    )["token"]

    with TestClient(server.streamable_http_app(), base_url="https://mcp.example.com") as client:
        response = client.post(
            "/mcp",
            headers={
                "Accept": "application/json, text/event-stream",
                "Authorization": f"Bearer {access_token}",
            },
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {
                        "experimental": {"padding": {"data": "x" * (padding_mib * 1024 * 1024)}}
                    },
                    "clientInfo": {"name": "pytest", "version": "1.0"},
                },
            },
        )

    assert response.status_code == expected_status


def test_mcp_rejects_mismatched_token_resource(tmp_path: Path) -> None:
    import jwt

    config = _config(tmp_path)
    server = build_server(config=config, internal_client=DummyInternalClient())
    private_pem = config.load_private_key_pem()
    assert private_pem

    now_s = int(time.time())
    server.pryv_store.save_grant(
        grant_id="grant_wrong_aud",
        user_id="usr_wrong_aud",
        client_id="codex-cli",
        scopes=["pryv:mcp"],
        resource="https://other.example.com/mcp",
    )
    bad_token = jwt.encode(
        {
            "sub": "usr_wrong_aud",
            "gid": "grant_wrong_aud",
            "cid": "codex-cli",
            "scope": "pryv:mcp",
            "iss": config.issuer_url,
            "aud": "https://other.example.com/mcp",
            "iat": now_s,
            "exp": now_s + 300,
        },
        private_pem,
        algorithm="ES256",
    )

    with TestClient(server.streamable_http_app(), base_url="https://mcp.example.com") as client:
        response = client.post(
            "/mcp",
            headers={
                "Accept": "application/json, text/event-stream",
                "Authorization": f"Bearer {bad_token}",
            },
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest", "version": "1.0"},
                },
            },
        )
    assert response.status_code == 401
