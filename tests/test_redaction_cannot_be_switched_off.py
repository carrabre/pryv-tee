"""No route takes a switch that sends original text, pictures or files to a provider.

Older versions had `skipPiiRedaction`, and GitHub's main branch still has it. A Git merge of the two lines
brings it back without a conflict, so these tests must stay when code is taken over from there."""

from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
from pathlib import Path
import re
import time
import uuid

import pytest
from PIL import Image

from test_redaction_requests import OPENAI, provider_requests, service  # noqa: F401  (the fixtures)

import app as app_module
import utils

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = ("536-90-4399", "jane@example.org")
TEXT = f"My SSN is {PRIVATE[0]} and my email is {PRIVATE[1]}"
MESSAGES = {"model": OPENAI, "messages": [{"role": "user", "content": TEXT}]}
CHAT = {"userId": "0x" + "1" * 40, "chatId": "chat_preview_12345", "modelId": OPENAI, "noSave": True,
        "message": {"id": "message_preview_12345", "content": TEXT, "role": "user", "createdAt": 1760000000000}}
# Every route that takes content for a provider, with an ordinary request.
CONTENT_ROUTES = {
    "/prompt": CHAT,
    "/pii/preview": CHAT,
    "/v1/chat/completions": MESSAGES,
    "/v1/pii/preview": MESSAGES,
    "/v1/pii/redact": {"text": TEXT},
    "/internal/mcp/chat": MESSAGES,
    "/internal/mcp/preview": MESSAGES,
    "/internal/mcp/agent-command": {"model": OPENAI, "command": "write_code", "instruction": TEXT},
    "/internal/mpp/chat": {**MESSAGES, "stream": True},
    "/internal/mpp/preview": MESSAGES,
}
OTHER_ROUTES = {
    "/.well-known/pryv-attestation", "/.well-known/pryv-sealed-key", "/api/mobile/create-portal-session",
    "/api/mobile/subscribe-simple", "/api/subscribe", "/api/v1/billing/checkout", "/api/v1/keys",
    "/apple-iap/notifications", "/apple-iap/verify", "/chat-history/pin", "/chat-history/unpin", "/chat/branch",
    "/internal/mpp/issue-key", "/pii/approve", "/prompt/cancel", "/stripe/create-checkout-session",
    "/stripe/create-portal-session", "/stripe/webhook", "/v2/account-keys", "/v2/chat", "/v2/chat-history",
    "/v2/chat-mode/activate", "/v2/storage-epoch",
}
NAMES = ("skipPiiRedaction", "skip_pii_redaction", "noPiiRedaction", "no_pii_redaction")


@pytest.fixture
def sent(provider_requests, monkeypatch):  # noqa: F811
    """Every text that leaves for a provider, through the real provider code."""
    monkeypatch.setenv("MCP_INTERNAL_SHARED_SECRET", "secret")
    monkeypatch.setenv("MPP_INTERNAL_SHARED_SECRET", "secret")
    monkeypatch.setattr(app_module, "is_encrypted_chat_only", lambda *_: False)
    monkeypatch.setattr(app_module, "check_user_has_active_subscription",
                        lambda *_args, **_kwargs: {"has_subscription": True, "ui_state": "paid", "tier": "basic"})
    monkeypatch.setattr(app_module, "_submit_direct_paid_usage_event_async", lambda *_args, **_kwargs: None)
    return provider_requests


def _send(service, path, body):
    data, headers = json.dumps(body).encode(), {"Content-Type": "application/json"}
    if path.startswith("/internal/"):
        kind = "Mcp" if "/mcp/" in path else "Mpp"
        signed = {"Ts": str(int(time.time() * 1000)), "Nonce": uuid.uuid4().hex, "Body-Sha256": hashlib.sha256(data).hexdigest()}
        signed |= {"User-Id": "user_1234567890"} if kind == "Mcp" else {
            "Payer-Source": "did:pkh:eip155:1:0xabc123", "Payment-Method": "tempo", "Challenge-Id": "challenge_1"}
        message = "\n".join(["POST", path, *signed.values()]).encode()
        signed["Signature"] = hmac.new(b"secret", message, hashlib.sha256).hexdigest()
        headers |= {f"X-Pryv-{kind}-{name}": value for name, value in signed.items()}
    return service.client.post(path, data=data, headers=headers, buffered=True)


def _shown_as_sent(value) -> str:
    """What a preview says it would send. The table of placeholders and values belongs to the caller."""
    if isinstance(value, dict):
        return " ".join(_shown_as_sent(item) for key, item in value.items() if "parameters" not in key.lower())
    return " ".join(map(_shown_as_sent, value)) if isinstance(value, list) else str(value)


def _assert_only_labels_left(sent, response):
    text = " ".join(sent) or _shown_as_sent(response.get_json(silent=True))
    assert not [value for value in PRIVATE if value in text], text


def test_every_route_that_takes_content_is_covered_here(service):  # noqa: F811
    routes = {rule.rule for rule in service.client.application.url_map.iter_rules() if {"POST", "PUT"} & rule.methods}
    assert routes == {*CONTENT_ROUTES, *OTHER_ROUTES}, "add the new route to one of the two lists"


@pytest.mark.parametrize("path", CONTENT_ROUTES)
def test_an_ordinary_request_is_redacted_and_answered(service, sent, path):  # noqa: F811
    response = _send(service, path, CONTENT_ROUTES[path])

    assert response.status_code == 200, response.get_data(as_text=True)
    assert "<US_SSN_1>" in (" ".join(sent) or _shown_as_sent(response.get_json()))
    assert bool(sent) == (path == "/prompt" or path.endswith(("chat", "completions", "agent-command")))
    _assert_only_labels_left(sent, response)


@pytest.mark.parametrize("path", CONTENT_ROUTES)
def test_the_switch_is_refused(service, sent, path):  # noqa: F811
    for name in NAMES:
        for value in (True, "true", {"text": True}, {"image": True, "pdf": True}):
            response = _send(service, path, {**CONTENT_ROUTES[path], name: value})
            assert response.status_code == 400 and "bypass_unsupported" in response.get_data(as_text=True).lower(), (name, value)
    assert sent == []


@pytest.mark.parametrize("path", CONTENT_ROUTES)
def test_other_spellings_change_nothing(service, sent, path):  # noqa: F811
    for name in (*NAMES, "enabled", "skip"):
        for value in (1, False):
            for body in ({name: value}, {"piiConfig": {name: value, "text": {name: value}}}, {"pii_config": {"text": {name: value}}}):
                sent.clear()
                _assert_only_labels_left(sent, _send(service, path, {**CONTENT_ROUTES[path], **body}))


def test_pictures_are_redacted_whatever_the_environment_says(service, sent, monkeypatch):  # noqa: F811
    redacted = []
    monkeypatch.setattr(utils, "redact_image_with_style", lambda image, **_: redacted.append(image) or image)
    for name, value in (("PII_IMAGE_REDACTION", "0"), ("PII_IMAGE_FAIL_OPEN", "1")):  # both exist on GitHub's main
        monkeypatch.setenv(name, value)
    picture = io.BytesIO()
    Image.new("RGB", (40, 30), "white").save(picture, "PNG")
    url = "data:image/png;base64," + base64.b64encode(picture.getvalue()).decode()
    content = [{"type": "text", "text": TEXT}, {"type": "image_url", "image_url": {"url": url}}]

    response = _send(service, "/v1/chat/completions", {"model": OPENAI, "messages": [{"role": "user", "content": content}]})

    assert response.status_code == 200 and len(redacted) == 1
    _assert_only_labels_left(sent, response)


def test_the_code_has_none_of_the_switches_and_test_routes_of_github_main():
    for path in ROOT.glob("*.py"):
        source = path.read_text(encoding="utf-8")
        for name in ("PII_IMAGE_REDACTION", "PII_IMAGE_FAIL_OPEN", "STRIPE_VERIFY_WEBHOOKS", "/stripe/webhook/test", "/dev/seed-key"):
            assert not re.search(rf"[\"']{re.escape(name)}[\"']|{re.escape(name)}\b(?=[\"'/])", source), f"{path.name}: {name}"
