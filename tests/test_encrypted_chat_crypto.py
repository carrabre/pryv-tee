from __future__ import annotations

import binascii

import pytest

pytest.importorskip("nacl.bindings")

from encrypted_chat import (
    DEFAULT_HISTORY_AAD,
    DEFAULT_MESSAGE_AAD,
    DEFAULT_WRAP_INFO,
    _b64u_decode,
    _b64u_encode,
    decrypt_history_title,
    decrypt_json_value,
    decrypt_message_text,
    derive_user_wrap_key,
    encrypt_history_title,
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


def test_all_zero_keys_and_other_spellings_of_a_value_are_refused():
    """The cipher accepts 32 zero bytes, which is what a wiped key buffer holds: anyone could read that."""
    zero_key, key = bytes(32), generate_chat_key()
    message, title = encrypt_message_text("private", key), encrypt_history_title("Title", key)
    for refused in (
        lambda: encrypt_message_text("private", zero_key),
        lambda: decrypt_message_text(message, zero_key),
        lambda: wrap_chat_key(key, zero_key),
    ):
        with pytest.raises(ValueError, match="All-zero"):
            refused()

    assert decrypt_message_text(message, key) == "private"
    for change, reason in (
        ({"ciphertext": message["ciphertext"] + "="}, "canonical"),
        ({"nonce": " " + message["nonce"]}, "canonical"),
        ({"aad": ""}, "AAD"),
        ({"aad": title["aad"]}, "context"),
        ({"nonce": message["nonce"][:-4]}, "nonce length"),
    ):
        with pytest.raises(ValueError, match=reason):
            decrypt_message_text({**message, **change}, key)
    # 32 bytes need 43 characters. The last one carries 4 of its 6 bits, so four spellings decode alike.
    spelling = _b64u_encode(key)
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    other = spelling[:-1] + alphabet[alphabet.index(spelling[-1]) + 1]
    assert _b64u_decode(spelling) == key
    with pytest.raises(ValueError, match="Non-canonical"):
        _b64u_decode(other)


def test_the_key_for_an_encrypted_result_is_checked_like_any_other():
    import app as app_module

    def normalize(key: str):
        return app_module._normalize_prompt_result_encryption({
            "version": app_module.PROMPT_RESULT_ENCRYPTION_VERSION,
            "algorithm": app_module.PROMPT_RESULT_ENCRYPTION_ALGORITHM, "key": key})

    key = generate_chat_key()
    assert normalize(_b64u_encode(key)) == key
    for refused, reason in (
        (_b64u_encode(bytes(32)), "all-zero"), (_b64u_encode(key) + "=", "base64url"), ("é" * 43, "base64url"),
        (_b64u_encode(key[:31]), "length"),
    ):
        with pytest.raises(ValueError, match=reason):
            normalize(refused)
