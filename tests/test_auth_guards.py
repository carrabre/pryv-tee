import os
import time
import unittest


class TestAuthGuards(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["FLASK_DEBUG"] = "0"
        os.environ["SKIP_TESSERACT_CHECK"] = "1"

    def _make_app(self):
        import app as app_module
        flask_app = app_module.create_app()
        flask_app.testing = True
        return flask_app

    def _base_payload(self):
        return {
            "userId": "test_user_guard_12345",
            "chatId": "test_chat_guard_67890",
            "modelId": "gpt-5.2",
            "message": {
                "id": "test_msg_guard_1",
                "content": "hello",
                "role": "user",
                "createdAt": int(time.time() * 1000),
            },
        }

    def test_prompt_requires_auth(self):
        flask_app = self._make_app()
        with flask_app.test_client() as client:
            r = client.post("/prompt", json=self._base_payload())
            self.assertEqual(r.status_code, 401, r.data[:200])

    def test_pii_preview_requires_auth(self):
        flask_app = self._make_app()
        with flask_app.test_client() as client:
            r = client.post("/pii/preview", json=self._base_payload())
            self.assertEqual(r.status_code, 401, r.data[:200])

    def test_chat_deletes_require_auth(self):
        flask_app = self._make_app()
        payload = {"userId": "test_user_guard_12345", "chatId": "test_chat_guard_67890"}
        with flask_app.test_client() as client:
            r = client.delete("/chat", json=payload)
            self.assertEqual(r.status_code, 401, r.data[:200])
            r_pin = client.post("/chat-history/pin", json=payload)
            self.assertEqual(r_pin.status_code, 401, r_pin.data[:200])
            r_unpin = client.post("/chat-history/unpin", json=payload)
            self.assertEqual(r_unpin.status_code, 401, r_unpin.data[:200])
            r2 = client.delete("/chat-history", json={"userId": "test_user_guard_12345"})
            self.assertEqual(r2.status_code, 401, r2.data[:200])

    def test_billing_requires_auth(self):
        flask_app = self._make_app()
        with flask_app.test_client() as client:
            r = client.get("/subscription-status", query_string={"userId": "test_user_guard_12345"})
            self.assertEqual(r.status_code, 401, r.data[:200])
            r2 = client.get("/subscription-details", query_string={"userId": "test_user_guard_12345"})
            self.assertEqual(r2.status_code, 401, r2.data[:200])
            r3 = client.get("/stripe/user-data/test_user_guard_12345")
            self.assertEqual(r3.status_code, 401, r3.data[:200])
            r4 = client.post("/stripe/create-portal-session", json={"userId": "test_user_guard_12345"})
            self.assertEqual(r4.status_code, 401, r4.data[:200])
            r5 = client.post(
                "/stripe/create-checkout-session",
                json={"userId": "test_user_guard_12345", "tier": "basic"},
            )
            self.assertEqual(r5.status_code, 401, r5.data[:200])
            r6 = client.get(
                "/api/mobile/subscription-status",
                query_string={"walletAddress": "0x1111111111111111111111111111111111111111"},
            )
            self.assertEqual(r6.status_code, 401, r6.data[:200])

    def test_job_metadata_requires_auth(self):
        flask_app = self._make_app()
        with flask_app.test_client() as client:
            r1 = client.get(
                "/prompt/metadata",
                query_string={"requestId": "req_test_1", "userId": "test_user_guard_12345"},
            )
            self.assertEqual(r1.status_code, 401, r1.data[:200])
            r2 = client.get(
                "/jobs",
                query_string={"requestId": "req_test_1", "userId": "test_user_guard_12345"},
            )
            self.assertEqual(r2.status_code, 401, r2.data[:200])
            r3 = client.get(
                "/jobs/job_test_12345",
                query_string={"userId": "test_user_guard_12345"},
            )
            self.assertEqual(r3.status_code, 401, r3.data[:200])


if __name__ == "__main__":
    unittest.main()
