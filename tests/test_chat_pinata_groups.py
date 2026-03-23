from flask import Flask, current_app

import pinata


class _FakeResponse:
    def __init__(self, status_code: int, payload: dict):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


def _chat_record():
    return {
        "messages": [
            {
                "id": "msg_1234567890",
                "content": "Hello",
                "role": "user",
                "created_at": 1,
            }
        ],
        "pii_parameters": {},
    }


def test_save_chat_bootstraps_only_chat_group(monkeypatch):
    captured = {}

    def fake_setup_pinata():
        current_app.config["PNT_CHATS_GROUP_ID"] = "grp_chats"

    def fake_replace_json(*, json_data, form_data, old_file_id=None):
        captured["json_data"] = json_data
        captured["form_data"] = form_data
        captured["old_file_id"] = old_file_id
        return "file_chat_123"

    monkeypatch.setattr(pinata, "setup_pinata", fake_setup_pinata)
    monkeypatch.setattr(pinata, "replace_json", fake_replace_json)

    app = Flask(__name__)
    with app.app_context():
        result = pinata.save_chat(_chat_record(), "user_123456", "chat_123456")

    assert result == "file_chat_123"
    assert captured["form_data"]["group_id"] == "grp_chats"
    assert captured["form_data"]["name"] == pinata.PNT_CHAT_FILE_NAME


def test_update_chat_history_bootstraps_only_history_group(monkeypatch):
    captured = {}

    def fake_setup_pinata():
        current_app.config["PNT_CHAT_HISTORIES_GROUP_ID"] = "grp_histories"

    def fake_get_chat_history_file(user_id, bypass_cache=False):
        assert user_id == "user_123456"
        assert bypass_cache is True
        return None

    def fake_save_json(json_data, form_data):
        captured["json_data"] = json_data
        captured["form_data"] = form_data

        class _FakeResponse:
            status_code = 200

        return _FakeResponse()

    monkeypatch.setattr(pinata, "setup_pinata", fake_setup_pinata)
    monkeypatch.setattr(pinata, "get_chat_history_file", fake_get_chat_history_file)
    monkeypatch.setattr(pinata, "save_json", fake_save_json)
    monkeypatch.setattr(pinata, "generate_title", lambda *_args, **_kwargs: "Generated title")

    app = Flask(__name__)
    with app.app_context():
        pinata.update_chat_history("user_123456", "chat_123456", clean_context="hello world")

    assert captured["form_data"]["group_id"] == "grp_histories"
    assert captured["form_data"]["name"] == pinata.PNT_CHAT_HISTORY_FILE_NAME
    assert captured["json_data"][0]["id"] == "chat_123456"


def test_setup_pinata_reuses_legacy_chat_msgs_group(monkeypatch):
    calls = []

    class _FakeClient:
        def get(self, url):
            calls.append(("get", url))
            return _FakeResponse(
                200,
                {
                    "data": {
                        "groups": [
                            {"name": "chat_msgs", "id": "grp_legacy_chat_msgs"},
                            {"name": "chat_histories", "id": "grp_histories"},
                        ]
                    }
                },
            )

        def post(self, url, json=None):
            calls.append(("post", url, json))
            group_name = (json or {}).get("name", "unknown")
            return _FakeResponse(201, {"data": {"id": f"grp_{group_name}"}})

    monkeypatch.setattr(pinata, "pinata_httpx", _FakeClient())

    app = Flask(__name__)
    with app.app_context():
        pinata.setup_pinata()

        assert app.config["PNT_CHATS_GROUP_ID"] == "grp_legacy_chat_msgs"
        assert app.config["PNT_CHATS_GROUP_ID_NAME"] == "chat_msgs"

    created_group_names = [
        payload["name"]
        for call in calls
        if call[0] == "post"
        for payload in [call[2]]
    ]
    assert "chats" not in created_group_names
