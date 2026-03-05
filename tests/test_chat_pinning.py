import copy
import unittest
from unittest.mock import MagicMock, patch

from flask import Flask

import pinata


class TestChatPinning(unittest.TestCase):
    def setUp(self):
        self.flask_app = Flask(__name__)
        self.flask_app.config["PNT_CHAT_HISTORIES_GROUP_ID"] = "test-chat-history-group"
        self.user_id = "test_user_pin_12345"

    @staticmethod
    def _history_file():
        return {"id": "file_123", "cid": "cid_123"}

    def test_get_chat_history_sorts_pinned_first_and_normalizes_fields(self):
        raw_history = [
            {
                "id": "chat_unpinned_0001",
                "title": "Unpinned",
                "created_at": 100,
                "updated_at": 500,
            },
            {
                "id": "chat_pinned_0002",
                "title": "Pinned",
                "created_at": 200,
                "updated_at": 400,
                "is_pinned": True,
                "pinned_at": 900,
            },
        ]

        with self.flask_app.app_context():
            with patch.object(pinata, "get_chat_history_file", return_value=self._history_file()):
                with patch.object(pinata, "get_json_from_cid", return_value=raw_history):
                    result = pinata.get_chat_history(self.user_id)

        self.assertEqual([item["id"] for item in result], ["chat_pinned_0002", "chat_unpinned_0001"])
        self.assertTrue(result[0]["is_pinned"])
        self.assertEqual(result[0]["pinned_at"], 900)
        self.assertFalse(result[1]["is_pinned"])
        self.assertIsNone(result[1]["pinned_at"])

    def test_set_chat_history_pin_state_enforces_max_limit(self):
        raw_history = [
            {
                "id": f"chat_pinned_{i:04d}",
                "title": f"Pinned {i}",
                "created_at": i,
                "updated_at": i,
                "is_pinned": True,
                "pinned_at": 1000 + i,
            }
            for i in range(pinata.MAX_PINNED_CHATS)
        ]
        raw_history.append(
            {
                "id": "chat_target_9999",
                "title": "Target",
                "created_at": 1,
                "updated_at": 2,
                "is_pinned": False,
                "pinned_at": None,
            }
        )

        replace_mock = MagicMock()

        with self.flask_app.app_context():
            with patch.object(pinata, "get_chat_history_file", return_value=self._history_file()):
                with patch.object(pinata, "get_json_from_cid", return_value=raw_history):
                    with patch.object(pinata, "replace_json", replace_mock):
                        with self.assertRaises(pinata.MaxPinnedChatsReachedError):
                            pinata.set_chat_history_pin_state(
                                user_id=self.user_id,
                                chat_id="chat_target_9999",
                                is_pinned=True,
                            )

        replace_mock.assert_not_called()

    def test_set_chat_history_pin_state_pins_and_unpins(self):
        stored_history = [
            {
                "id": "chat_target_9999",
                "title": "Target",
                "created_at": 10,
                "updated_at": 20,
                "is_pinned": False,
                "pinned_at": None,
            },
            {
                "id": "chat_other_8888",
                "title": "Other",
                "created_at": 15,
                "updated_at": 30,
                "is_pinned": False,
                "pinned_at": None,
            },
        ]

        def fake_get_json_from_cid(_cid):
            return copy.deepcopy(stored_history)

        def fake_replace_json(json_data, form_data, old_file_id):
            self.assertEqual(form_data["group_id"], "test-chat-history-group")
            self.assertEqual(old_file_id, "file_123")
            stored_history[:] = copy.deepcopy(json_data)
            return old_file_id

        with self.flask_app.app_context():
            with patch.object(pinata, "get_chat_history_file", return_value=self._history_file()):
                with patch.object(pinata, "get_json_from_cid", side_effect=fake_get_json_from_cid):
                    with patch.object(pinata, "replace_json", side_effect=fake_replace_json):
                        with patch.object(pinata, "now", side_effect=[1000, 2000]):
                            pin_result = pinata.set_chat_history_pin_state(
                                user_id=self.user_id,
                                chat_id="chat_target_9999",
                                is_pinned=True,
                            )
                            unpin_result = pinata.set_chat_history_pin_state(
                                user_id=self.user_id,
                                chat_id="chat_target_9999",
                                is_pinned=False,
                            )

        self.assertTrue(pin_result["is_pinned"])
        self.assertEqual(pin_result["pinned_at"], 1000)
        self.assertEqual(pin_result["pinned_count"], 1)

        self.assertFalse(unpin_result["is_pinned"])
        self.assertIsNone(unpin_result["pinned_at"])
        self.assertEqual(unpin_result["pinned_count"], 0)


if __name__ == "__main__":
    unittest.main()
