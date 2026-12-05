"""Independently open the client recovery vector with libsodium."""
import base64
import json
from pathlib import Path

from nacl.bindings import crypto_aead_xchacha20poly1305_ietf_decrypt


def test_offline_v3_recovery_vector():
    data = Path(__file__).resolve().parents[1] / "test_data"
    vector = json.loads((data / "archive_v3_recovery.json").read_text())
    source = json.loads((data / "encrypted_chat_e2e_fixture.json").read_text())
    archive = vector["archive"]
    account = source["wallets"]["walletA"]["expectedUserHash"]
    assert archive["account"] == account

    def decode(encoded):
        return base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))

    def decrypt(key, envelope, *purpose):
        fields = ["pryv.archive", 3, "xchacha20poly1305", account, archive["generation"], 1, *purpose]
        aad = json.dumps(fields, ensure_ascii=False, separators=(",", ":")).encode()
        return crypto_aead_xchacha20poly1305_ietf_decrypt(
            decode(envelope["ciphertext"]), aad, decode(envelope["nonce"]), key,
        )

    root = decrypt(decode(vector["recoveryKey"]), archive["recovery"], "recovery-root")
    records = json.loads(decrypt(root, archive["index"], "document-index"))
    history, chat = [
        json.loads(decrypt(decode(record["key"]), envelope, "document", record["kind"], record["id"], record["revision"]))
        for record, envelope in zip(records, archive["documents"], strict=True)
    ]
    expected = source["expectedPlaintext"]
    assert history["items"][0]["title"] == expected["historyTitle"]
    assert history["items"][0]["id"] == chat["chatId"]
    assert chat["messages"][0]["content"] == expected["userMessage"]
    assert chat["messages"][1]["summary"] == expected["assistantSummary"]
    assert chat["piiParameters"] == expected["piiParameters"]
