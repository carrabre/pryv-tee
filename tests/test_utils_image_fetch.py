import unittest

import utils


class _FakeResponse:
    status_code = 302
    headers = {}

    def raise_for_status(self):
        return None


class _FakeClient:
    last_instance = None

    def __init__(self, timeout, follow_redirects):
        self.timeout = timeout
        self.follow_redirects = follow_redirects
        _FakeClient.last_instance = self

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def get(self, url):
        return _FakeResponse()


class TestFetchImageRedirects(unittest.TestCase):
    def test_redirects_are_rejected(self):
        original_client = utils.httpx.Client
        utils.httpx.Client = _FakeClient
        try:
            with self.assertRaises(ValueError):
                utils.fetch_image_to_base64("https://gateway.pinata.cloud/ipfs/redirect")
            self.assertIsNotNone(_FakeClient.last_instance)
            self.assertFalse(_FakeClient.last_instance.follow_redirects)
        finally:
            utils.httpx.Client = original_client


if __name__ == "__main__":
    unittest.main()
