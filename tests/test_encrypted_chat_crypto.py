from __future__ import annotations

import binascii

import pytest

pytest.importorskip("nacl.bindings")

from encrypted_chat import (
    DEFAULT_HISTORY_AAD,
    DEFAULT_MESSAGE_AAD,
    DEFAULT_WRAP_INFO,
    decrypt_history_title,
    decrypt_json_value,
    decrypt_message_text,
    derive_user_wrap_key,
    encrypt_json_value,
    encrypt_message_text,
    generate_chat_key,
    unwrap_chat_key,
    wrap_chat_key,
)
from encrypted_chat_fixture_data import load_encrypted_chat_e2e_fixture


def test_derive_user_wrap_key_is_stable_for_same_wallet_material():
    wallet_material = b"wallet-owned-secret-material"

    first = derive_user_wrap_key(wallet_material, salt=b"salt-1", info=DEFAULT_WRAP_INFO)
    second = derive_user_wrap_key(wallet_material, salt=b"salt-1", info=DEFAULT_WRAP_INFO)

    assert first == second
    assert len(first) == 32


def test_wrap_and_unwrap_chat_key_round_trip():
    wallet_material = b"wallet-owned-secret-material"
    user_wrap_key = derive_user_wrap_key(wallet_material, salt=b"salt-1")
    chat_key = generate_chat_key()

    envelope = wrap_chat_key(chat_key, user_wrap_key)
    recovered = unwrap_chat_key(envelope, user_wrap_key)

    assert "wrapped_key" in envelope
    assert "ciphertext" not in envelope
    assert recovered == chat_key


def test_wrap_fails_with_wrong_wallet_material():
    correct_wrap_key = derive_user_wrap_key(b"wallet-a", salt=b"salt-1")
    wrong_wrap_key = derive_user_wrap_key(b"wallet-b", salt=b"salt-1")
    chat_key = generate_chat_key()

    envelope = wrap_chat_key(chat_key, correct_wrap_key)

    with pytest.raises(Exception):
        unwrap_chat_key(envelope, wrong_wrap_key)


def test_message_decrypt_fails_after_tampering():
    chat_key = generate_chat_key()
    envelope = encrypt_message_text("hello encrypted world", chat_key, aad=DEFAULT_MESSAGE_AAD)
    envelope["ciphertext"] = envelope["ciphertext"][:-2] + "ab"

    with pytest.raises(Exception):
        decrypt_message_text(envelope, chat_key, aad=DEFAULT_MESSAGE_AAD)


def test_encrypt_json_value_round_trip():
    chat_key = generate_chat_key()
    payload = {"<EMAIL_0>": "ada@example.com", "<PERSON_0>": "Ada Lovelace"}

    envelope = encrypt_json_value(payload, chat_key, aad=DEFAULT_MESSAGE_AAD)

    assert decrypt_json_value(envelope, chat_key, aad=DEFAULT_MESSAGE_AAD) == payload


def test_shared_fixture_decrypts_for_wallet_a_and_fails_for_wallet_b():
    fixture = load_encrypted_chat_e2e_fixture()
    wallet_a = fixture["wallets"]["walletA"]
    wallet_b = fixture["wallets"]["walletB"]

    user_wrap_key = derive_user_wrap_key(
        binascii.unhexlify(wallet_a["ownedSecretHex"]),
        salt=fixture["constants"]["wrapSalt"].encode("utf-8"),
        info=fixture["constants"]["wrapInfo"].encode("utf-8"),
    )
    wrong_wrap_key = derive_user_wrap_key(
        binascii.unhexlify(wallet_b["ownedSecretHex"]),
        salt=fixture["constants"]["wrapSalt"].encode("utf-8"),
        info=fixture["constants"]["wrapInfo"].encode("utf-8"),
    )

    chat_key = unwrap_chat_key(fixture["wrappedChatKeyEnvelope"], user_wrap_key)
    assert decrypt_message_text(
        fixture["encryptedValues"]["userMessage"],
        chat_key,
        aad=fixture["constants"]["messageAad"].encode("utf-8"),
    ) == fixture["expectedPlaintext"]["userMessage"]
    assert decrypt_message_text(
        fixture["encryptedValues"]["assistantMessage"],
        chat_key,
        aad=fixture["constants"]["messageAad"].encode("utf-8"),
    ) == fixture["expectedPlaintext"]["assistantMessage"]
    assert decrypt_history_title(
        fixture["encryptedValues"]["historyTitle"],
        chat_key,
        aad=fixture["constants"]["historyAad"].encode("utf-8"),
    ) == fixture["expectedPlaintext"]["historyTitle"]
    assert decrypt_json_value(
        fixture["encryptedValues"]["piiParameters"],
        chat_key,
        aad=fixture["constants"]["messageAad"].encode("utf-8"),
    ) == fixture["expectedPlaintext"]["piiParameters"]

    with pytest.raises(Exception):
        unwrap_chat_key(fixture["wrappedChatKeyEnvelope"], wrong_wrap_key)
