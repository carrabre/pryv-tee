import os
import json
import time
import unittest

from api_key_functions import compute_api_key_index_hash


class TestPiiPreviewApproval(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Ensure Flask debug isn't required for imports
        os.environ.setdefault("FLASK_DEBUG", "0")
        # Avoid requiring a local Tesseract binary for unit tests.
        os.environ.setdefault("SKIP_TESSERACT_CHECK", "1")
        os.environ.setdefault("API_KEY_INDEX_PEPPER", "test_pepper")

    def _make_app(self):
        # Import here so tests fail fast if app.py has syntax issues
        import app as app_module
        flask_app = app_module.create_app()
        flask_app.testing = True
        return flask_app

    def _auth_headers(self, app_module, user_id: str):
        api_key = "pryv_test_key_123"
        index_hash = compute_api_key_index_hash(api_key)
        key_rec = {
            "key_id": "test_key_id",
            "key_index_hash": index_hash,
            "key_bcrypt_hash": None,
            "account_user_id": user_id,
            "name": "test",
            "created_at": 0,
            "last_used_at": None,
            "rate_limit_rpm": 0,
            "rate_limit_tpm": 0,
            "daily_spend_limit_usd": None,
            "is_active": True,
            "metadata": {},
        }

        original_get = app_module.get_api_key_by_index_hash
        original_touch = app_module.touch_api_key_last_used

        def fake_get(idx_hash: str):
            if idx_hash == index_hash:
                return key_rec, "file"
            return None, None

        app_module.get_api_key_by_index_hash = fake_get
        app_module.touch_api_key_last_used = lambda *_args, **_kwargs: None
        self.addCleanup(lambda: setattr(app_module, "get_api_key_by_index_hash", original_get))
        self.addCleanup(lambda: setattr(app_module, "touch_api_key_last_used", original_touch))

        return {"Authorization": f"Bearer {api_key}"}

    def _base_payload(self):
        return {
            "userId": "test_user_preview_12345",
            "chatId": "test_chat_preview_67890",
            "modelId": "gpt-5.2",
            "message": {
                "id": "test_msg_preview_1",
                "content": "Contact me at john@example.com",
                "role": "user",
                "createdAt": int(time.time() * 1000),
            },
            # keep requests lightweight
            "skipPiiRedaction": {"image": True, "pdf": True, "text": False},
            "piiEntities": ["EMAIL_ADDRESS"],
        }

    def test_preview_accepts_face_knobs_and_emits_debug_in_debug_mode(self):
        """
        Ensure request-level piiConfig.image.faces knobs are accepted, and that
        preview debug metadata can be returned in debug mode.
        """
        flask_app = self._make_app()
        flask_app.debug = True

        # Patch get_chat to avoid Pinata dependency for preview
        import app as app_module
        original_get_chat = app_module.get_chat
        app_module.get_chat = lambda user_id, chat_id: ({"messages": [], "pii_parameters": {}}, None)
        self.addCleanup(lambda: setattr(app_module, "get_chat", original_get_chat))
        headers = self._auth_headers(app_module, self._base_payload()["userId"])

        # 1x1 PNG data URI (tiny)
        tiny_png_b64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO6n1l0AAAAASUVORK5CYII="
        tiny_png_data_url = f"data:image/png;base64,{tiny_png_b64}"

        payload = self._base_payload()
        payload["skipPiiRedaction"] = {"image": False, "pdf": True, "text": True}  # only exercise image pipeline
        payload["images"] = [{"url": tiny_png_data_url, "detail": "low"}]
        payload["piiConfig"] = {
            "preview": {"includeRedactedMedia": False},
            "image": {
                "faces": {
                    "blur": True,
                    "method": "face_recognition",  # may fall back depending on deps
                    "detectionStrength": 0.9,
                    "blurStrength": 0.8,
                    "facePaddingPx": 12,
                    "minFaceSizePx": 10,
                    "upsample": 1,
                    "model": "hog",
                    "scaleFactor": 1.05,
                    "minNeighbors": 3,
                }
            },
        }

        with flask_app.test_client() as client:
            r = client.post("/pii/preview", json=payload, headers=headers)
            self.assertEqual(r.status_code, 200, r.data[:300])
            data = r.get_json()
            self.assertIn("preview", data)
            # Debug object is DEV-only; in this test it should be present
            self.assertIn("debug", data["preview"])
            dbg = data["preview"]["debug"]
            self.assertIn("images", dbg)
            self.assertIsInstance(dbg["images"], list)
            self.assertEqual(len(dbg["images"]), 1)

            img_meta = dbg["images"][0].get("meta") if isinstance(dbg["images"][0], dict) else None
            if isinstance(img_meta, dict) and isinstance(img_meta.get("faces_cfg"), dict):
                # If redaction reached utils.redact_base64_image, it echoes faces_cfg.
                self.assertIn(img_meta["faces_cfg"].get("method"), ("auto", "opencv", "face_recognition"))

    def test_preview_then_approve_then_prompt_rejected_without_provider_calls(self):
        """
        This test validates the preview/approve roundtrip and that /prompt accepts the draft token.
        We do NOT call upstream providers; we only check that /prompt gets far enough to validate the draft.
        """
        flask_app = self._make_app()

        # Patch get_chat to avoid Pinata dependency for preview
        import app as app_module
        original_get_chat = app_module.get_chat
        app_module.get_chat = lambda user_id, chat_id: ({"messages": [], "pii_parameters": {}}, None)
        self.addCleanup(lambda: setattr(app_module, "get_chat", original_get_chat))
        headers = self._auth_headers(app_module, self._base_payload()["userId"])

        with flask_app.test_client() as client:
            # 1) preview
            r = client.post("/pii/preview", json=self._base_payload(), headers=headers)
            self.assertEqual(r.status_code, 200, r.data)
            data = r.get_json()
            self.assertIn("draftId", data)
            self.assertIn("draftDigest", data)
            self.assertIn("expiresAt", data)

            draft_id = data["draftId"]
            draft_digest = data["draftDigest"]

            # 2) approve
            r2 = client.post("/pii/approve", json={"draftId": draft_id, "clientDigest": draft_digest}, headers=headers)
            self.assertEqual(r2.status_code, 200, r2.data)
            data2 = r2.get_json()
            self.assertIn("approvalToken", data2)
            token = data2["approvalToken"]

            # 3) prompt with draft should at least validate the draft/token binding.
            # We stub the upstream streaming function to avoid network/provider calls.
            from ai_functions import stream_ai_response as original_stream
            import ai_functions as ai_module

            def fake_stream(*args, **kwargs):
                # minimal generator that yields one chunk
                yield ["ok"]

            ai_module.stream_ai_response = fake_stream
            self.addCleanup(lambda: setattr(ai_module, "stream_ai_response", original_stream))

            prompt_payload = dict(self._base_payload())
            prompt_payload["piiDraftId"] = draft_id
            prompt_payload["piiApprovalToken"] = token

            r3 = client.post("/prompt", json=prompt_payload, headers=headers)
            # /prompt streams NDJSON; status 200 indicates draft accepted and stream started
            self.assertEqual(r3.status_code, 200, r3.data[:200])

    def test_preview_debug_does_not_crash_without_request_images(self):
        """
        Regression: /pii/preview in debug mode should not crash when no request-level
        images are provided (image_debug must be defined regardless of branches).
        """
        flask_app = self._make_app()
        flask_app.debug = True

        import app as app_module
        original_get_chat = app_module.get_chat
        app_module.get_chat = lambda user_id, chat_id: ({"messages": [], "pii_parameters": {}}, None)
        self.addCleanup(lambda: setattr(app_module, "get_chat", original_get_chat))
        headers = self._auth_headers(app_module, self._base_payload()["userId"])

        payload = self._base_payload()
        payload["skipPiiRedaction"] = {"image": True, "pdf": True, "text": True}
        payload["piiConfig"] = {"preview": {"includeRedactedMedia": False}}

        with flask_app.test_client() as client:
            r = client.post("/pii/preview", json=payload, headers=headers)
            self.assertEqual(r.status_code, 200, r.data[:300])
            data = r.get_json()
            self.assertIn("draftId", data)
            self.assertIn("preview", data)

    def test_approve_expired_draft(self):
        flask_app = self._make_app()
        import app as app_module
        headers = self._auth_headers(app_module, self._base_payload()["userId"])

        # Insert an expired draft directly into the in-memory store
        now_ms = int(time.time() * 1000)
        draft_id = "expired-draft-1"
        with app_module._PII_DRAFTS_LOCK:
            app_module._PII_DRAFTS[draft_id] = {
                "created_at": now_ms - 10000,
                "expires_at": now_ms - 1,
                "approved_at": None,
                "draft_digest": "deadbeef",
                "user_id": self._base_payload()["userId"],
                "chat_id": "c",
                "model_id": "gpt-5.2",
                "message_id": "m",
                "input_sha256": "x",
            }

        with flask_app.test_client() as client:
            r = client.post("/pii/approve", json={"draftId": draft_id}, headers=headers)
            self.assertEqual(r.status_code, 410, r.data)
            data = r.get_json()
            self.assertEqual(data.get("code"), "DRAFT_EXPIRED")


if __name__ == "__main__":
    unittest.main()


