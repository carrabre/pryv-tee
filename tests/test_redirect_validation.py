import unittest

import app as app_module


class TestRedirectValidation(unittest.TestCase):
    def test_allows_trusted_redirects(self):
        self.assertTrue(app_module.validate_redirect_url("https://pryv.xyz/chat"))
        self.assertTrue(app_module.validate_redirect_url("https://sub.pryv.ai/path"))
        self.assertTrue(app_module.validate_redirect_url("pryvapp://close"))
        self.assertTrue(app_module.validate_redirect_url("com.pryv.xyz://payment/success"))
        self.assertTrue(app_module.validate_redirect_url("http://127.0.0.1:3000/callback"))

    def test_rejects_open_redirect_bypasses(self):
        self.assertFalse(app_module.validate_redirect_url("https://pryv.xyz.attacker.tld/pwn"))
        self.assertFalse(app_module.validate_redirect_url("https://app.pryv.ai.evil.org/"))
        self.assertFalse(app_module.validate_redirect_url("http://pryv.xyz/chat"))
        self.assertFalse(app_module.validate_redirect_url("javascript:alert(1)"))
        self.assertFalse(app_module.validate_redirect_url("http://127.0.0.1.evil.tld/callback"))


if __name__ == "__main__":
    unittest.main()
