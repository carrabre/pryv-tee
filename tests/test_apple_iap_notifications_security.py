import unittest

import apple_iap as apple_iap_module


class TestAppleIapNotificationSecurity(unittest.TestCase):
    def test_notification_secret_required(self):
        original = apple_iap_module.APPLE_IAP_NOTIFICATION_SECRET
        try:
            apple_iap_module.APPLE_IAP_NOTIFICATION_SECRET = ""
            self.assertFalse(apple_iap_module.verify_notification_secret("anything"))
        finally:
            apple_iap_module.APPLE_IAP_NOTIFICATION_SECRET = original

    def test_invalid_signed_payload_fails(self):
        with self.assertRaises(ValueError):
            apple_iap_module.decode_notification_payload("invalid.payload")


if __name__ == "__main__":
    unittest.main()
