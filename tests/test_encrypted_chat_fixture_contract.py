from __future__ import annotations

import hashlib
import json

from encrypted_chat_fixture_data import load_encrypted_chat_e2e_fixture


def test_fixture_expected_user_hashes_match_wallets_and_salt():
    fixture = load_encrypted_chat_e2e_fixture()
    wallet_hash_salt = fixture["constants"]["walletHashSalt"]

    for wallet_name in ("walletA", "walletB"):
        wallet = fixture["wallets"][wallet_name]
        expected = hashlib.sha256((wallet_hash_salt + wallet["address"].lower()).encode("utf-8")).hexdigest()
        assert wallet["expectedUserHash"] == expected


def test_fixture_documents_are_opaque_and_use_wrapped_key_contract():
    fixture = load_encrypted_chat_e2e_fixture()
    sentinel = fixture["expectedPlaintext"]["sentinel"]

    chat_document = fixture["documents"]["chat"]
    history_document = fixture["documents"]["chatHistory"]

    assert "wrappedKey" in chat_document["encryption"]
    assert "wrappedKey" in history_document["encryption"]
    assert "ciphertext" not in chat_document["encryption"]
    assert "ciphertext" not in history_document["encryption"]
    assert sentinel not in json.dumps(chat_document, sort_keys=True)
    assert sentinel not in json.dumps(history_document, sort_keys=True)
