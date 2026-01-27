import unittest
from datetime import datetime, timezone, timedelta

from eth_account import Account
from eth_account.messages import encode_defunct

import wallet_auth as wallet_auth_module
from wallet_auth import verify_wallet_auth_message


def _build_message(action: str, nonce: str, ts_iso: str) -> str:
    return f"action={action}|nonce={nonce}|ts={ts_iso}"


class TestWalletAuthReplay(unittest.TestCase):
    def setUp(self):
        with wallet_auth_module._NONCE_LOCK:
            wallet_auth_module._NONCE_LRU.clear()

    def _sign(self, message: str):
        acct = Account.create()
        signed = Account.sign_message(encode_defunct(text=message), private_key=acct.key)
        return acct.address, signed.signature.hex()

    def test_nonce_replay_is_rejected(self):
        action = "prompt"
        nonce = "nonce-123"
        ts = datetime.now(timezone.utc).isoformat()
        message = _build_message(action, nonce, ts)
        address, signature = self._sign(message)

        res1 = verify_wallet_auth_message(
            wallet_address=address,
            message=message,
            signature=signature,
            expected_action=action,
        )
        self.assertTrue(res1.ok, res1.code)

        res2 = verify_wallet_auth_message(
            wallet_address=address,
            message=message,
            signature=signature,
            expected_action=action,
        )
        self.assertFalse(res2.ok)
        self.assertEqual(res2.code, "NONCE_REPLAY")

    def test_expired_timestamp_is_rejected(self):
        action = "prompt"
        nonce = "nonce-expired"
        ts = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
        message = _build_message(action, nonce, ts)
        address, signature = self._sign(message)

        res = verify_wallet_auth_message(
            wallet_address=address,
            message=message,
            signature=signature,
            expected_action=action,
            max_age_ms=60 * 1000,
        )
        self.assertFalse(res.ok)
        self.assertEqual(res.code, "TS_EXPIRED")


if __name__ == "__main__":
    unittest.main()
