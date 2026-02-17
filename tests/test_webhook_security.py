import json
import os
import unittest


class TestWebhookSecurity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["FLASK_DEBUG"] = "0"
        os.environ["SKIP_TESSERACT_CHECK"] = "1"

    def _make_app(self):
        import app as app_module

        flask_app = app_module.create_app()
        flask_app.testing = True
        return flask_app, app_module

    def test_webhook_signature_enforced_even_when_debug_flag_is_true(self):
        flask_app, app_module = self._make_app()
        original_debug = app_module.DEBUG
        original_verify = app_module.verify_webhook_signature
        try:
            app_module.DEBUG = True
            app_module.verify_webhook_signature = lambda payload, sig: False
            with flask_app.test_client() as client:
                res = client.post(
                    "/stripe/webhook",
                    data=json.dumps({"type": "checkout.session.completed", "data": {"object": {}}}),
                    content_type="application/json",
                    headers={"Stripe-Signature": "t=123,v1=deadbeef"},
                )
                self.assertEqual(res.status_code, 400, res.data[:200])
                body = res.get_json(silent=True) or {}
                self.assertIn("error", body)
        finally:
            app_module.DEBUG = original_debug
            app_module.verify_webhook_signature = original_verify


if __name__ == "__main__":
    unittest.main()
