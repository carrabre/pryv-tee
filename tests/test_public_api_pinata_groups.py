from flask import Flask, current_app

import pinata


class _FakeResponse:
    def __init__(self, status_code: int, payload: dict):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


def _api_key_record():
    return {
        "key_id": "key_123456",
        "key_index_hash": "x" * 32,
        "key_bcrypt_hash": "bcrypt_hash",
        "account_user_id": "u_" + ("a" * 32),
        "name": "Test Key",
        "created_at": 1,
        "last_used_at": None,
        "expires_at": None,
        "rate_limit_rpm": 60,
        "rate_limit_tpm": 100_000,
        "daily_spend_limit_usd": None,
        "is_active": True,
        "metadata": {},
    }


def test_save_api_key_bootstraps_only_key_group(monkeypatch):
    captured = {}

    def fake_setup_pinata():
        current_app.config["PNT_API_KEYS_GROUP_ID"] = "grp_keys"

    def fake_replace_json(*, json_data, form_data, old_file_id=None):
        captured["json_data"] = json_data
        captured["form_data"] = form_data
        captured["old_file_id"] = old_file_id
        return {"id": "file_123"}

    monkeypatch.setattr(pinata, "setup_pinata", fake_setup_pinata)
    monkeypatch.setattr(pinata, "replace_json", fake_replace_json)

    app = Flask(__name__)
    with app.app_context():
        result = pinata.save_api_key(_api_key_record())

    assert result == {"id": "file_123"}
    assert captured["form_data"]["group_id"] == "grp_keys"
    assert captured["json_data"]["name"] == "Test Key"


def test_setup_pinata_accepts_created_status_for_new_groups(monkeypatch):
    calls = []

    class _FakeClient:
        def get(self, url, params=None):
            calls.append(("get", url))
            return _FakeResponse(200, {"data": {"groups": []}})

        def post(self, url, json=None):
            calls.append(("post", url, json))
            group_name = (json or {}).get("name", "unknown")
            return _FakeResponse(201, {"data": {"id": f"grp_{group_name}"}})

    monkeypatch.setattr(pinata, "pinata_httpx", _FakeClient())

    app = Flask(__name__)
    with app.app_context():
        pinata.setup_pinata()

        assert app.config["PNT_API_KEYS_GROUP_ID"] == "grp_api_keys"
        assert app.config["PNT_API_BILLING_GROUP_ID"] == "grp_api_billing"
        assert app.config["PNT_API_KEY_USAGE_GROUP_ID"] == "grp_api_key_usage"

    group_names = [
        payload["name"]
        for call in calls
        if call[0] == "post"
        for payload in [call[2]]
    ]
    assert "api_keys" in group_names
    assert "api_billing" in group_names
    assert "api_key_usage" in group_names
