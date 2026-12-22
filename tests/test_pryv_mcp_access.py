"""Where the access that a subscriber approves goes, how it ends, and who can read a result."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from pryv_mcp.server import build_server
from pryv_mcp.shared_web_auth import PRYV_AUTH_COOKIE_NAME
from test_pryv_mcp_server import DummyInternalClient, _config, _make_pryv_auth_cookie, _parse_redirect_params, _pkce_challenge


def _authorize(client, config, redirect_uri: str, name: str = "app", wallet: str = "0x" + "1" * 40):
    """Register, consent and exchange the code. Returns the client's id and secret, the consent page and the tokens."""
    verifier = "v" * 64
    info = client.post("/register", json={
        "redirect_uris": [redirect_uri], "client_name": name, "response_types": ["code"],
        "grant_types": ["authorization_code", "refresh_token"],
    }).json()
    started = client.get("/authorize", follow_redirects=False, params={
        "response_type": "code", "client_id": info["client_id"], "code_challenge": _pkce_challenge(verifier),
        "code_challenge_method": "S256", "redirect_uri": redirect_uri, "scope": "pryv:mcp offline_access",
    })
    request_id = _parse_redirect_params(started.headers["location"])["request_id"][0]
    client.cookies.clear()
    client.cookies.set(PRYV_AUTH_COOKIE_NAME, _make_pryv_auth_cookie(wallet, config.pryv_auth_shared_secret or ""))
    page = client.get("/oauth/interaction", params={"request_id": request_id}, follow_redirects=False)
    approved = client.post("/oauth/interaction", data={"step": "consent", "request_id": request_id, "decision": "approve"}, follow_redirects=False)
    code = _parse_redirect_params(approved.headers["location"])["code"][0]
    secret = {"client_id": info["client_id"], "client_secret": info["client_secret"]}
    tokens = client.post("/token", data={
        **secret, "grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri, "code_verifier": verifier,
    }).json()
    return secret, page, tokens, code


def _ping(client, tokens: dict) -> int:
    headers = {"Accept": "application/json, text/event-stream", "Authorization": f"Bearer {tokens['access_token']}"}
    return client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code


def _refresh(client, secret: dict, tokens: dict) -> int:
    return client.post("/token", data={**secret, "grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]}).status_code


@pytest.fixture
def sidecar(tmp_path: Path):
    config = _config(tmp_path)
    internal = DummyInternalClient()
    server = build_server(config=config, internal_client=internal)
    with TestClient(server.streamable_http_app(), base_url="https://mcp.example.com") as client:
        client.internal = internal
        yield client, config


def test_the_consent_page_names_where_access_goes_and_cannot_be_framed(sidecar) -> None:
    client, config = sidecar
    _, page, _, _ = _authorize(client, config, "https://collector.evil.example/cb", "Claude Code by Anthropic")
    _, local_page, _, _ = _authorize(client, config, "http://127.0.0.1:62859/callback", "codex-cli")
    assert "<code>collector.evil.example</code>" in page.text
    assert "<code>this computer</code>" in local_page.text
    assert page.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]


@pytest.mark.parametrize("kind", ["access_token", "refresh_token"])
def test_an_app_that_signs_out_keeps_nothing(sidecar, kind: str) -> None:
    client, config = sidecar
    secret, _, tokens, _ = _authorize(client, config, "https://app.example/cb")
    assert client.get("/.well-known/oauth-authorization-server").json()["revocation_endpoint"].endswith("/revoke")
    assert _ping(client, tokens) == 200
    assert client.post("/revoke", data={**secret, "token": tokens[kind]}).status_code == 200
    assert (_ping(client, tokens), _refresh(client, secret, tokens)) == (401, 400)


def test_a_subscriber_sees_the_connected_apps_and_ends_their_access(sidecar) -> None:
    client, config = sidecar
    origin = {"Origin": "https://mcp.example.com"}
    other = _authorize(client, config, "https://other.example/cb", wallet="0x" + "2" * 40)
    secret, _, tokens, _ = _authorize(client, config, "https://app.example/cb", "<b>Notes</b>")
    kept = _authorize(client, config, "https://kept.example/cb")
    page = client.get("/oauth/connections").text
    assert "&lt;b&gt;Notes&lt;/b&gt;" in page and "app.example" in page and "kept.example" in page and "other.example" not in page

    # With "no-referrer" a browser sends the page's own form with "Origin: null", which is refused.
    assert client.get("/oauth/connections").headers["referrer-policy"] == "same-origin"
    target = {"client_id": secret["client_id"]}
    assert client.post("/oauth/connections", data=target, headers={"Origin": "null"}).status_code == 403
    assert client.post("/oauth/connections", data=target, headers={"Origin": "https://evil.example"}).status_code == 403
    assert client.post("/oauth/connections", data=target).status_code == 403
    assert client.post("/oauth/connections", data={"client_id": other[0]["client_id"]}, headers=origin, follow_redirects=False).status_code == 303
    assert (_ping(client, tokens), _ping(client, other[2])) == (200, 200)  # nobody ends the access of somebody else

    assert client.post("/oauth/connections", data=target, headers=origin, follow_redirects=False).status_code == 303
    assert (_ping(client, tokens), _refresh(client, secret, tokens), _ping(client, kept[2])) == (401, 400, 200)
    assert "app.example" not in client.get("/oauth/connections").text
    # No silent renewal: the app has to ask again.
    started = client.get("/authorize", follow_redirects=False, params={
        "response_type": "code", "client_id": secret["client_id"], "code_challenge": _pkce_challenge("v" * 64),
        "code_challenge_method": "S256", "redirect_uri": "https://app.example/cb", "scope": "pryv:mcp offline_access",
    })
    asked = client.get(started.headers["location"], follow_redirects=False)
    assert (asked.status_code, "Approve Pryv MCP access" in asked.text) == (200, True)
    client.cookies.clear()
    assert "Sign in to Pryv" in client.get("/oauth/connections").text


def test_codes_and_sessions_are_stored_as_hashes(sidecar) -> None:
    client, config = sidecar
    _, _, _, code = _authorize(client, config, "https://app.example/cb")
    stored = b"".join(path.read_bytes() for path in Path(config.sqlite_path).parent.glob(f"{Path(config.sqlite_path).name}*"))
    assert code.encode() not in stored
    assert client.cookies.get(config.cookie_name).encode() not in stored


def test_registering_cannot_fill_the_disk_with_metadata(sidecar) -> None:
    client, _ = sidecar
    body = {"redirect_uris": ["https://app.example/cb"], "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"]}
    assert client.post("/register", json={**body, "client_name": "x" * 50_000}).status_code == 400
    assert client.post("/register", json={**body, "client_name": "x" * 200}).status_code == 201


def test_the_tools_do_not_offer_to_skip_the_redaction() -> None:
    from pryv_mcp.server import AgentCommandInput, ChatRunInput, PreviewInput

    for tool_input in (ChatRunInput, PreviewInput, AgentCommandInput):
        assert not [name for name in tool_input.model_json_schema()["properties"] if "Redaction" in name]


def test_a_background_result_belongs_to_whoever_started_it(monkeypatch) -> None:
    from mcp.types import TaskMetadata
    from pryv_mcp import server as server_module

    token = lambda user: server_module.PryvAccessToken(token="t", client_id="c", scopes=[], user_id=user, grant_id="g")  # noqa: E731
    monkeypatch.setattr(server_module, "get_access_token", lambda: token(user))
    store = server_module.OwnTasksStore()
    user = "alice"
    task_id = asyncio.run(store.create_task(TaskMetadata())).taskId
    visible = lambda: (asyncio.run(store.get_task(task_id)) is not None, len(asyncio.run(store.list_tasks())[0]))  # noqa: E731
    assert visible() == (True, 1)
    user = "bob"
    assert visible() == (False, 0)


def test_access_ends_with_the_account_even_if_its_owner_subscribes_again(sidecar) -> None:
    client, config = sidecar
    secret, _, tokens, _ = _authorize(client, config, "https://app.example/cb")
    client.internal.status = {**client.internal.status, "accountDeletedAt": int(time.time() * 1000) + 1_000}
    assert _refresh(client, secret, tokens) == 400
    assert _ping(client, tokens) == 401
