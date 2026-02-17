import os
import unittest

import apple_iap as apple_iap_module


class TestAppleIapVerifyAuth(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["FLASK_DEBUG"] = "0"
        os.environ["SKIP_TESSERACT_CHECK"] = "1"

    def _make_app(self):
        import app as app_module

        flask_app = app_module.create_app()
        flask_app.testing = True
        return flask_app

    def test_verify_requires_auth(self):
        original_enabled = apple_iap_module.APPLE_IAP_ENABLED
        try:
            apple_iap_module.APPLE_IAP_ENABLED = True
            flask_app = self._make_app()
            with flask_app.test_client() as client:
                res = client.post(
                    "/apple-iap/verify",
                    json={
                        "userId": "test_user_guard_12345",
                        "signedTransaction": "invalid.signed.tx",
                        "productId": "pryv.pro",
                    },
                )
                self.assertEqual(res.status_code, 401, res.data[:200])
        finally:
            apple_iap_module.APPLE_IAP_ENABLED = original_enabled


if __name__ == "__main__":
    unittest.main()
