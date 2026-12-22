"""Which signed texts are a Pryv credential: exactly those that Pryv's clients build, no others."""

from __future__ import annotations

import hashlib
import threading
import time
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
from eth_account import Account
from eth_account.messages import encode_defunct
from web3 import Web3

import app as app_module
import crypto_functions
import wallet_auth

WALLET = Account.create()


@pytest.fixture(autouse=True)
def _state(monkeypatch, tmp_path):
    monkeypatch.setenv("PRYV_WALLET_AUTH_STATE_DIR", str(tmp_path))


def _verify(message: str, action: str, **expected) -> str:
    signature = Account.sign_message(encode_defunct(text=message), WALLET.key).signature.hex()
    return wallet_auth.verify_wallet_auth_message(
        wallet_address=WALLET.address, message=message, expected_action=action,
        signature=signature if signature.startswith("0x") else "0x" + signature, **expected,
    ).code


def _fields() -> tuple[str, str]:
    return str(uuid.uuid4()), datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def test_every_message_a_pryv_client_builds_is_accepted():
    nonce, ts = _fields()  # pryv-app utils/api.ts, pryv-chat-ui lib/auth/tee-auth.ts
    assert _verify(f"Pryv TEE | action=prompt | nonce={nonce} | ts={ts}", "prompt") == "OK"
    nonce, ts = _fields()
    body = b'{"userId":"u"}'
    digest = hashlib.sha256(body).hexdigest()
    assert _verify(f"Pryv TEE | action=chat_write | nonce={nonce} | ts={ts} | body={digest}", "chat_write", body=body) == "OK"
    nonce, ts = _fields()
    assert _verify(f"Pryv TEE | action=revoke | nonce={nonce} | ts={ts} | keyId=key-1", "revoke", expected_key_id="key-1") == "OK"
    nonce, ts = _fields()  # pryv-API lib/platform/api-client.ts
    assert _verify(f"Pryv API key mgmt | action=create | keyId= | nonce={nonce} | ts={ts}", "create") == "OK"
    nonce, ts = _fields()
    revoke = f"Pryv API key mgmt | action=revoke | keyId=key-1 | nonce={nonce} | ts={ts}"
    assert _verify(revoke, "revoke", expected_key_id="key-1") == "OK"


def test_the_mcp_sign_in_message_is_accepted(tmp_path, monkeypatch):
    pytest.importorskip("mcp", reason="the MCP sidecar's dependency")
    from pryv_mcp.server import build_server
    from test_pryv_mcp_server import _config, _seed_auth_request

    server = build_server(config=_config(tmp_path))
    for request_id, client_name in (("request-1", "Codex | CLI"), ("request-2", "x\nline " + "y" * 200)):
        _seed_auth_request(server, request_id)
        client = {"client_id": "codex-cli", "client_name": client_name}
        monkeypatch.setattr(type(server.pryv_store), "get_client", lambda _store, _client_id, client=client: client)
        message = server.pryv_provider.get_or_create_wallet_challenge(request_id)["wallet_message"]
        assert _verify(message, "mcp_authorize") == "OK"
        assert _verify(message, "create") == "ACTION_MISMATCH"


@pytest.mark.parametrize("text", [
    "evil-nft.example wants you to sign in with your Ethereum account:\n0x1111\n\nClaim your free mint.\n\n"
    "URI: https://evil-nft.example\nVersion: 1\nChain ID: 1\nSession: action=create nonce={nonce} ts={ts}",
    "Vote on proposal 7\naction=create\nnonce={nonce}\nts={ts}",
    "action=create nonce={nonce} ts={ts}",
    "Welcome! Pryv TEE | action=create | nonce={nonce} | ts={ts}",
    "Pryv TEE | action=create | nonce={nonce} | ts={ts}\nThis request will not cost any gas.",
    "Pryv TEE | action=create | nonce={nonce} | ts={ts} | note=free",
    "Pryv TEE | nonce={nonce} | action=create | ts={ts}",
    "pryv tee | action=create | nonce={nonce} | ts={ts}",
    "Pryv API key mgmt | action=create | nonce={nonce} | ts={ts}",
    "Pryv MCP authorization\nclient=x\nrequestId=r\naction=create nonce={nonce} ts={ts}",
])
def test_text_signed_for_another_site_is_no_credential(text):
    nonce, ts = _fields()
    assert _verify(text.format(nonce=nonce, ts=ts), "create") == "INVALID_MESSAGE"
    # Nothing was recorded: the nonce is still free.
    assert _verify(f"Pryv TEE | action=create | nonce={nonce} | ts={ts}", "create") == "OK"


# --- Signatures that do not recover locally ask the RPC node, before anybody is authenticated.

JUNK = "0x" + "22" * 65


def _rpc(monkeypatch, get_code):
    monkeypatch.setattr(crypto_functions, "_NO_CODE_UNTIL", {}, raising=False)
    rpc = SimpleNamespace(eth=SimpleNamespace(get_code=get_code, call=lambda _tx: b""),
                          to_checksum_address=Web3.to_checksum_address, to_bytes=Web3.to_bytes)
    monkeypatch.setattr(crypto_functions, "_get_rpc_web3", lambda: rpc)


def test_junk_signatures_hold_only_a_few_threads(monkeypatch):
    waiting, answer, results = threading.Semaphore(0), threading.Event(), []

    def get_code(_address):
        waiting.release()
        answer.wait(10)
        return b""

    _rpc(monkeypatch, get_code)

    def junk(index):
        try:
            results.append(crypto_functions.verify_signature("hello", JUNK, f"0x{index:040x}"))
        except RuntimeError as exc:
            results.append(str(exc))

    threads = [threading.Thread(target=junk, args=(index,)) for index in range(16)]
    for thread in threads:
        thread.start()
    for _ in range(3):
        assert waiting.acquire(timeout=5)
    deadline = time.monotonic() + 5
    while len(results) < 13 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert results == ["too many contract wallet checks at once"] * 13  # answered while three wait
    nonce, ts = _fields()
    refused = wallet_auth.verify_wallet_auth_message(
        wallet_address="0x" + "33" * 20, message=f"Pryv TEE | action=prompt | nonce={nonce} | ts={ts}",
        signature=JUNK, expected_action="prompt")
    assert app_module._wallet_auth_status(refused)[0] == 503  # not "invalid": it was not checked
    answer.set()
    for thread in threads:
        thread.join(10)
    assert crypto_functions.verify_signature("hello", JUNK, "0x" + "44" * 20) is False  # free again


def test_an_address_without_code_is_asked_about_once(monkeypatch):
    asked = []
    _rpc(monkeypatch, lambda address: asked.append(address) or b"")
    for _ in range(5):
        assert crypto_functions.verify_signature("hello", JUNK, WALLET.address) is False
    assert len(asked) == 1
    signature = "0x" + Account.sign_message(encode_defunct(text="hello"), WALLET.key).signature.hex().removeprefix("0x")
    assert crypto_functions.verify_signature("hello", signature, WALLET.address) is True


def test_a_failing_rpc_node_is_not_asked_again_for_the_same_signature(monkeypatch):
    requests = []

    class Node(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_error(500)

        def log_message(self, *_args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Node) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        monkeypatch.setenv("RPC_URL", f"http://127.0.0.1:{server.server_port}")
        monkeypatch.setattr(crypto_functions, "_RPC_WEB3", None)
        assert crypto_functions.verify_signature("hello", JUNK, "0x" + "55" * 20) is False
        server.shutdown()
    assert len(requests) == 1
