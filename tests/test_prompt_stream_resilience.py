import json
import os
import threading
import time
import unittest

from api_key_functions import compute_api_key_index_hash


class TestPromptStreamResilience(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("FLASK_DEBUG", "0")
        os.environ.setdefault("SKIP_TESSERACT_CHECK", "1")
        os.environ.setdefault("API_KEY_INDEX_PEPPER", "test_pepper")
        os.environ.setdefault("PROMPT_JOB_CANCEL_POLL_MS", "0")
        os.environ.setdefault("PROMPT_JOB_CHAT_PROGRESS_FLUSH_MS", "25")
        os.environ.setdefault("PNT_GATEWAY_HOST", "example.invalid")
        os.environ.setdefault("PNT_JWT", "test-jwt")
        os.environ.setdefault("OPENAI_API_KEY", "test-openai")
        os.environ.setdefault("XAI_API_KEY", "test-xai")
        os.environ.setdefault("CLAUDE_API_KEY", "test-claude")
        os.environ.setdefault("GOOGLE_API_KEY", "test-google")
        os.environ.setdefault("PLAN_MAX_USD_SPENT_FREE", "100")
        os.environ.setdefault("PLAN_MAX_USD_SPENT_BASIC", "100")
        os.environ.setdefault("PLAN_MAX_USD_SPENT_PRO", "100")
        os.environ.setdefault("WALLET_HASH_SALT", "test-wallet-salt")
        os.environ.setdefault("PII_APPROVAL_HMAC_SECRET", "test-pii-secret")

    def _make_app(self):
        import app as app_module

        original_debug = app_module.DEBUG
        app_module.DEBUG = True
        self.addCleanup(lambda: setattr(app_module, "DEBUG", original_debug))

        flask_app = app_module.create_app()
        flask_app.testing = True
        return flask_app, app_module

    def _auth_headers(self, app_module, user_id: str):
        api_key = "pryv_test_stream_key"
        index_hash = compute_api_key_index_hash(api_key)
        key_rec = {
            "key_id": "test_key_id_stream",
            "key_index_hash": index_hash,
            "key_bcrypt_hash": None,
            "account_user_id": user_id,
            "name": "stream-test",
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

    def _install_in_memory_storage(self, app_module):
        state = {
            "users": {},
            "chats": {},
            "jobs": {},
            "jobs_by_request": {},
        }
        lock = threading.Lock()

        def _clone(value):
            return json.loads(json.dumps(value))

        def fake_get_user(user_id):
            with lock:
                user = state["users"].get(user_id)
                if not isinstance(user, dict):
                    user = {
                        "tier": "pro",
                        "usd_spent_in_period": 0.0,
                        "period_begin_time": int(time.time() * 1000),
                        "spent_on_model": {},
                        "requests_by_model": {},
                    }
                    state["users"][user_id] = _clone(user)
            return _clone(user), "user-file"

        def fake_save_user(user, user_id, old_file_id=None):
            with lock:
                state["users"][user_id] = _clone(user)
            return old_file_id or "user-file"

        def fake_get_chat(user_id, chat_id):
            key = (user_id, chat_id)
            with lock:
                chat = state["chats"].get(key)
                if not isinstance(chat, dict):
                    chat = {"messages": [], "pii_parameters": {}}
                    state["chats"][key] = _clone(chat)
            return _clone(chat), f"chat-file-{chat_id}"

        def fake_save_chat(chat, user_id, chat_id, old_file_id=None):
            key = (user_id, chat_id)
            with lock:
                state["chats"][key] = _clone(chat)
            return old_file_id or f"chat-file-{chat_id}"

        def fake_save_prompt_job(job, *, job_id, user_id, chat_id, request_id=None, old_file_id=None):
            with lock:
                state["jobs"][job_id] = _clone(job)
                if isinstance(request_id, str) and request_id:
                    state["jobs_by_request"][request_id] = job_id
            return old_file_id or f"job-file-{job_id}"

        def fake_get_prompt_job(job_id):
            with lock:
                job = state["jobs"].get(job_id)
            if not isinstance(job, dict):
                return None, None
            return _clone(job), f"job-file-{job_id}"

        def fake_get_prompt_job_by_request_id(request_id):
            with lock:
                jid = state["jobs_by_request"].get(request_id)
                job = state["jobs"].get(jid) if isinstance(jid, str) else None
            if not isinstance(job, dict):
                return None, None
            return _clone(job), f"job-file-{jid}"

        def fake_get_prompt_job_file(job_id, bypass_cache=False):
            with lock:
                if job_id in state["jobs"]:
                    return {"cid": f"jobcid:{job_id}"}
            return None

        def fake_get_json_from_cid(cid):
            if not isinstance(cid, str) or not cid.startswith("jobcid:"):
                return None
            jid = cid.split(":", 1)[1]
            with lock:
                job = state["jobs"].get(jid)
            return _clone(job) if isinstance(job, dict) else None

        patch_targets = {
            "get_user": fake_get_user,
            "save_user": fake_save_user,
            "get_chat": fake_get_chat,
            "save_chat": fake_save_chat,
            "save_prompt_job": fake_save_prompt_job,
            "get_prompt_job": fake_get_prompt_job,
            "get_prompt_job_by_request_id": fake_get_prompt_job_by_request_id,
            "get_prompt_job_file": fake_get_prompt_job_file,
            "get_json_from_cid": fake_get_json_from_cid,
            "update_chat_history": lambda *_args, **_kwargs: None,
            "elog_on_pinata": lambda *_args, **_kwargs: None,
            "calculate_price_for_text": lambda *_args, **_kwargs: 0.0001,
        }

        for name, replacement in patch_targets.items():
            original = getattr(app_module, name)
            setattr(app_module, name, replacement)
            self.addCleanup(lambda n=name, o=original: setattr(app_module, n, o))

        return state

    def _base_payload(self, *, user_id: str, chat_id: str, message_id: str):
        return {
            "userId": user_id,
            "chatId": chat_id,
            "modelId": "gpt-5.2",
            "message": {
                "id": message_id,
                "content": "Say hello then continue.",
                "role": "user",
                "createdAt": int(time.time() * 1000),
            },
            "skipPiiRedaction": True,
        }

    def test_cancel_idempotent_and_partial_persisted(self):
        flask_app, app_module = self._make_app()
        state = self._install_in_memory_storage(app_module)
        user_id = "test_user_stream_resilience_12345"
        chat_id = "test_chat_stream_resilience_12345"
        headers = self._auth_headers(app_module, user_id)

        original_stream = app_module.stream_ai_response

        def fake_stream(*_args, **_kwargs):
            yield ["Hello"]
            time.sleep(0.2)
            yield [" world"]
            time.sleep(0.2)
            yield [" again"]

        app_module.stream_ai_response = fake_stream
        self.addCleanup(lambda: setattr(app_module, "stream_ai_response", original_stream))

        payload = self._base_payload(user_id=user_id, chat_id=chat_id, message_id="msg_cancel_1")
        with flask_app.test_client() as client:
            accepted_res = client.post(
                "/prompt",
                json=payload,
                headers={**headers, "Prefer": "respond-async", "X-Request-Id": "req-cancel-1"},
            )
            self.assertEqual(accepted_res.status_code, 202, accepted_res.data[:300])
            accepted = accepted_res.get_json()
            self.assertTrue(accepted.get("accepted"))

            job_id = accepted["jobId"]
            request_id = accepted["requestId"]
            assistant_message_id = accepted["assistantMessageId"]

            time.sleep(0.1)

            cancel_payload = {
                "userId": user_id,
                "chatId": chat_id,
                "jobId": job_id,
                "requestId": request_id,
                "assistantMessageId": assistant_message_id,
                "preservePartial": True,
                "reason": "user_stop",
            }
            cancel_res = client.post("/prompt/cancel", json=cancel_payload, headers=headers)
            self.assertEqual(cancel_res.status_code, 200, cancel_res.data[:300])
            cancel_data = cancel_res.get_json()
            self.assertEqual(cancel_data.get("result"), "cancel_acknowledged")

            deadline = time.time() + 4.0
            while time.time() < deadline:
                job = state["jobs"].get(job_id)
                if isinstance(job, dict) and job.get("status") == "stopped":
                    break
                time.sleep(0.05)

            final_job = state["jobs"].get(job_id) or {}
            self.assertEqual(final_job.get("status"), "stopped")

            chat_res = client.get("/chat", query_string={"userId": user_id, "chatId": chat_id}, headers=headers)
            self.assertEqual(chat_res.status_code, 200, chat_res.data[:300])
            chat = json.loads(chat_res.data)
            messages = chat.get("messages", [])
            assistant = next(
                (m for m in messages if isinstance(m, dict) and m.get("id") == assistant_message_id),
                None,
            )
            self.assertIsNotNone(assistant)
            self.assertEqual(assistant.get("status"), "stopped")
            self.assertTrue(bool(assistant.get("stoppedEarly")))
            self.assertEqual(assistant.get("stopReason"), "user_stop")
            self.assertEqual(assistant.get("requestId"), request_id)
            self.assertEqual(assistant.get("jobId"), job_id)
            self.assertIn("Hello", assistant.get("content", ""))

            cancel_res_again = client.post("/prompt/cancel", json=cancel_payload, headers=headers)
            self.assertEqual(cancel_res_again.status_code, 200, cancel_res_again.data[:300])
            self.assertEqual(cancel_res_again.get_json().get("result"), "already_stopped")

    def test_stream_frames_include_assistant_metadata(self):
        flask_app, app_module = self._make_app()
        self._install_in_memory_storage(app_module)
        user_id = "test_user_stream_contract_12345"
        chat_id = "test_chat_stream_contract_12345"
        headers = self._auth_headers(app_module, user_id)

        original_stream = app_module.stream_ai_response

        def fake_stream(*_args, **_kwargs):
            yield ["Hello"]
            yield [" world"]

        app_module.stream_ai_response = fake_stream
        self.addCleanup(lambda: setattr(app_module, "stream_ai_response", original_stream))

        payload = self._base_payload(user_id=user_id, chat_id=chat_id, message_id="msg_stream_1")
        with flask_app.test_client() as client:
            res = client.post(
                "/prompt",
                json=payload,
                headers={**headers, "X-Request-Id": "req-stream-1"},
            )
            self.assertEqual(res.status_code, 200, res.data[:300])
            lines = [json.loads(line) for line in res.data.decode("utf-8").splitlines() if line.strip()]
            self.assertGreaterEqual(len(lines), 3)

            accepted = lines[0]
            self.assertTrue(accepted.get("accepted"))
            self.assertIsInstance(accepted.get("assistantMessageId"), str)
            assistant_message_id = accepted["assistantMessageId"]

            token_lines = [line for line in lines if isinstance(line, dict) and isinstance(line.get("w"), list)]
            self.assertGreaterEqual(len(token_lines), 1)
            for token_line in token_lines:
                self.assertEqual(token_line.get("assistantMessageId"), assistant_message_id)

            complete_line = next((line for line in lines if line.get("complete") is True), None)
            self.assertIsNotNone(complete_line)
            self.assertEqual(complete_line.get("assistantMessageId"), assistant_message_id)
            assistant_message = complete_line.get("assistantMessage") or {}
            self.assertEqual(assistant_message.get("id"), assistant_message_id)
            self.assertEqual(assistant_message.get("status"), "completed")
            self.assertFalse(bool(assistant_message.get("stoppedEarly")))


if __name__ == "__main__":
    unittest.main()
