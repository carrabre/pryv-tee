"""Cryptography for the pryv.sealed.v1 protocol.

The spec of record is docs/SEALED_INFERENCE.md in pryv-chat-ui. This module
implements X-Wing (draft-connolly-cfrg-xwing-kem, label at the end), RFC 9180
HPKE mode_base with X-Wing as the KEM, request padding (u32 len || data || zeros to a
multiple of 4096) and the padded response framing (each pt_i is u32 len || data || zeros to a
multiple of 1024, at most 65536). It has no Flask dependency and never logs.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import struct

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.asymmetric.mlkem import MLKEM768PrivateKey, MLKEM768PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

KEM_ID = 0x647A
KDF_ID = 0x0001
AEAD_ID = 0x0003
SUITE = struct.pack(">HHH", KEM_ID, KDF_ID, AEAD_ID)

XWING_SEED_LEN = 32
XWING_PK_LEN = 1216
XWING_CT_LEN = 1120
_MLKEM_PK_LEN = 1184
_MLKEM_CT_LEN = 1088
XWING_LABEL = b"\\.//^\\"  # 5c2e2f2f5e5c

KC_MAGIC = b"PSK1"
KC_LEN = 4 + 6 + 16 + XWING_PK_LEN  # 1242
REQUEST_MAGIC = b"PSR1"
HDR_LEN = 18
TAG_LEN = 16
REQUEST_INFO_PREFIX = b"pryv.sealed.v1 request\x00"
RESPONSE_EXPORT_CONTEXT = b"pryv.sealed.v1 response"
RESPONSE_NONCE_LEN = 32
REQUEST_BLOCK = 4096
FRAME_BLOCK = 1024
MAX_FRAME_PLAINTEXT = 65536  # padded pt_i
MAX_FRAME_DATA = MAX_FRAME_PLAINTEXT - 4

_NN = 12


class SealedError(Exception):
    """Malformed, unauthenticated or otherwise unacceptable sealed data."""


def _combiner(ss_m: bytes, ss_x: bytes, ct_x: bytes, pk_x: bytes) -> bytes:
    return hashlib.sha3_256(ss_m + ss_x + ct_x + pk_x + XWING_LABEL).digest()


class XWingKey:
    """X-Wing decapsulation key expanded from its 32-byte seed. The seed is not retained."""

    __slots__ = ("_mlkem", "_x25519", "public_key")

    def __init__(self, seed: bytes):
        if len(seed) != XWING_SEED_LEN:
            raise ValueError("X-Wing seed must be 32 bytes")
        expanded = hashlib.shake_256(seed).digest(96)
        self._mlkem = MLKEM768PrivateKey.from_seed_bytes(expanded[:64])
        self._x25519 = X25519PrivateKey.from_private_bytes(expanded[64:])
        self.public_key = (
            self._mlkem.public_key().public_bytes_raw()
            + self._x25519.public_key().public_bytes_raw()
        )

    def decapsulate(self, ct: bytes) -> bytes:
        if len(ct) != XWING_CT_LEN:
            raise SealedError("invalid X-Wing ciphertext length")
        ct_x = ct[_MLKEM_CT_LEN:]
        try:
            ss_m = self._mlkem.decapsulate(ct[:_MLKEM_CT_LEN])
            ss_x = self._x25519.exchange(X25519PublicKey.from_public_bytes(ct_x))
        except ValueError as exc:  # e.g. an all-zero X25519 result
            raise SealedError("X-Wing decapsulation failed") from exc
        return _combiner(ss_m, ss_x, ct_x, self.public_key[_MLKEM_PK_LEN:])


def xwing_encapsulate(pk: bytes) -> tuple[bytes, bytes]:
    """Randomized X-Wing encapsulation (sender side, used by tests and local tools)."""
    if len(pk) != XWING_PK_LEN:
        raise ValueError("X-Wing public key must be 1216 bytes")
    ss_m, ct_m = MLKEM768PublicKey.from_public_bytes(pk[:_MLKEM_PK_LEN]).encapsulate()
    ephemeral = X25519PrivateKey.generate()
    ct_x = ephemeral.public_key().public_bytes_raw()
    ss_x = ephemeral.exchange(X25519PublicKey.from_public_bytes(pk[_MLKEM_PK_LEN:]))
    return _combiner(ss_m, ss_x, ct_x, pk[_MLKEM_PK_LEN:]), ct_m + ct_x


# RFC 5869 HKDF-SHA256 and RFC 9180 sections 4 and 5.


def hkdf_extract(salt: bytes, ikm: bytes) -> bytes:
    return hmac.new(salt, ikm, hashlib.sha256).digest()


def hkdf_expand(prk: bytes, info: bytes, length: int) -> bytes:
    if not 0 < length <= 255 * 32:
        raise ValueError("invalid HKDF output length")
    output, block, counter = b"", b"", 1
    while len(output) < length:
        block = hmac.new(prk, block + info + bytes([counter]), hashlib.sha256).digest()
        output += block
        counter += 1
    return output[:length]


def labeled_extract(suite_id: bytes, salt: bytes, label: bytes, ikm: bytes) -> bytes:
    return hkdf_extract(salt, b"HPKE-v1" + suite_id + label + ikm)


def labeled_expand(suite_id: bytes, prk: bytes, label: bytes, info: bytes, length: int) -> bytes:
    labeled_info = struct.pack(">H", length) + b"HPKE-v1" + suite_id + label + info
    return hkdf_expand(prk, labeled_info, length)


def hpke_suite_id(kem_id: int) -> bytes:
    return b"HPKE" + struct.pack(">HHH", kem_id, KDF_ID, AEAD_ID)


SUITE_ID = hpke_suite_id(KEM_ID)


def key_schedule(suite_id: bytes, shared_secret: bytes, info: bytes) -> tuple[bytes, bytes, bytes]:
    """RFC 9180 KeySchedule, mode_base: returns (key, base_nonce, exporter_secret)."""
    psk_id_hash = labeled_extract(suite_id, b"", b"psk_id_hash", b"")
    info_hash = labeled_extract(suite_id, b"", b"info_hash", info)
    context = b"\x00" + psk_id_hash + info_hash
    secret = labeled_extract(suite_id, shared_secret, b"secret", b"")
    return (
        labeled_expand(suite_id, secret, b"key", context, 32),
        labeled_expand(suite_id, secret, b"base_nonce", context, _NN),
        labeled_expand(suite_id, secret, b"exp", context, 32),
    )


class HpkeContext:
    """RFC 9180 mode_base context for HKDF-SHA256 and ChaCha20-Poly1305."""

    def __init__(self, suite_id: bytes, shared_secret: bytes, info: bytes):
        key, self._base_nonce, self._exporter_secret = key_schedule(suite_id, shared_secret, info)
        self._suite_id = suite_id
        self._aead = ChaCha20Poly1305(key)
        self._seq = 0

    def _next_nonce(self) -> bytes:
        if self._seq >= (1 << (8 * _NN)) - 1:
            raise SealedError("HPKE message limit reached")
        return bytes(a ^ b for a, b in zip(self._base_nonce, self._seq.to_bytes(_NN, "big")))

    def seal(self, aad: bytes, plaintext: bytes) -> bytes:
        ciphertext = self._aead.encrypt(self._next_nonce(), plaintext, aad)
        self._seq += 1
        return ciphertext

    def open(self, aad: bytes, ciphertext: bytes) -> bytes:
        try:
            plaintext = self._aead.decrypt(self._next_nonce(), ciphertext, aad)
        except InvalidTag as exc:
            raise SealedError("HPKE open failed") from exc
        self._seq += 1
        return plaintext

    def export(self, exporter_context: bytes, length: int) -> bytes:
        return labeled_expand(
            self._suite_id, self._exporter_secret, b"sec", exporter_context, length
        )


def setup_base_r(enc: bytes, key: XWingKey, info: bytes) -> HpkeContext:
    return HpkeContext(SUITE_ID, key.decapsulate(enc), info)


def setup_base_s(pk: bytes, info: bytes) -> tuple[bytes, HpkeContext]:
    shared_secret, enc = xwing_encapsulate(pk)
    return enc, HpkeContext(SUITE_ID, shared_secret, info)


# Key configuration, request and response layouts.


def encode_key_config(public_key: bytes, not_before_ms: int, not_after_ms: int) -> bytes:
    if len(public_key) != XWING_PK_LEN:
        raise ValueError("X-Wing public key must be 1216 bytes")
    return KC_MAGIC + SUITE + struct.pack(">QQ", not_before_ms, not_after_ms) + public_key


def parse_key_config(kc: bytes) -> tuple[bytes, int, int]:
    """Return (public_key, not_before_ms, not_after_ms) of a strictly encoded KC."""
    if len(kc) != KC_LEN or kc[:4] != KC_MAGIC or kc[4:10] != SUITE:
        raise SealedError("invalid key configuration")
    not_before_ms, not_after_ms = struct.unpack(">QQ", kc[10:26])
    return kc[26:], not_before_ms, not_after_ms


def key_id(kc: bytes) -> bytes:
    return hashlib.sha256(kc).digest()[:8]


def request_header(kid: bytes) -> bytes:
    if len(kid) != 8:
        raise ValueError("key id must be 8 bytes")
    return REQUEST_MAGIC + kid + SUITE


def parse_request(body) -> tuple[bytes, bytes, bytes, memoryview]:
    """Split a sealed request into (key_id, hdr, enc, ciphertext) without decrypting or copying
    the ciphertext, which stays a view of `body`."""
    view = memoryview(body)
    if len(view) < HDR_LEN + XWING_CT_LEN + TAG_LEN:
        raise SealedError("sealed request too short")
    hdr = bytes(view[:HDR_LEN])
    if hdr[:4] != REQUEST_MAGIC or hdr[12:] != SUITE:
        raise SealedError("invalid sealed request header")
    enc = bytes(view[HDR_LEN:HDR_LEN + XWING_CT_LEN])
    return hdr[4:12], hdr, enc, view[HDR_LEN + XWING_CT_LEN:]


def pad(data, block: int) -> bytes:
    """u32 len(data) || data || zero bytes, to the smallest multiple of `block`."""
    size = -(-(4 + len(data)) // block) * block
    return struct.pack(">I", len(data)) + bytes(data) + bytes(size - 4 - len(data))


def unpad(padded: bytes, block: int) -> memoryview:
    """The data of a padded plaintext, as a view. Rejects a length that is not a multiple of
    `block`, a length prefix exceeding the bytes after it, and any non-zero padding byte."""
    if len(padded) < 4 or len(padded) % block:
        raise SealedError("padded plaintext length is not a multiple of the block")
    size = int.from_bytes(padded[:4], "big")
    if size > len(padded) - 4:
        raise SealedError("length prefix exceeds the plaintext")
    if padded.count(0, 4 + size) != len(padded) - 4 - size:
        raise SealedError("non-zero padding")
    return memoryview(padded)[4:4 + size]


def open_request(key: XWingKey, hdr: bytes, enc: bytes, ciphertext) -> tuple[bytes, HpkeContext]:
    """Decrypt to the padded plaintext; `unpad(plaintext, REQUEST_BLOCK)` yields the inner JSON."""
    context = setup_base_r(enc, key, REQUEST_INFO_PREFIX + hdr)
    return context.open(b"", ciphertext), context


def seal_request(kc: bytes, inner_request: bytes) -> tuple[bytes, bytes, HpkeContext]:
    """Client side: return (body, enc, context). Used by tests and local tools."""
    public_key, _, _ = parse_key_config(kc)
    hdr = request_header(key_id(kc))
    enc, context = setup_base_s(public_key, REQUEST_INFO_PREFIX + hdr)
    padded = pad(inner_request, REQUEST_BLOCK)
    return hdr + enc + context.seal(b"", padded), enc, context


class ResponseSealer:
    """Seals response frames: prefix (response_nonce), then flag || u32 len || ct, where each
    ct encrypts the padded pt_i of at most MAX_FRAME_DATA data bytes."""

    def __init__(self, context: HpkeContext, enc: bytes, response_nonce: bytes | None = None):
        nonce = os.urandom(RESPONSE_NONCE_LEN) if response_nonce is None else response_nonce
        if len(nonce) != RESPONSE_NONCE_LEN or len(enc) != XWING_CT_LEN:
            raise ValueError("invalid response nonce or enc")
        prk = hkdf_extract(enc + nonce, context.export(RESPONSE_EXPORT_CONTEXT, 32))
        self._aead = ChaCha20Poly1305(hkdf_expand(prk, b"key", 32))
        self._nonce = hkdf_expand(prk, b"nonce", _NN)
        self._index = 0
        self._closed = False
        self.prefix = nonce

    def frame(self, data: bytes, *, final: bool = False) -> bytes:
        if self._closed:
            raise SealedError("response stream already closed")
        if len(data) > MAX_FRAME_DATA:
            raise ValueError("frame data exceeds 65532 bytes")
        if final and self._index == 0:
            raise ValueError("the head (frame 0) is never final; n >= 1")
        flag = b"\x01" if final else b"\x00"
        nonce = bytes(a ^ b for a, b in zip(self._nonce, self._index.to_bytes(_NN, "big")))
        ciphertext = self._aead.encrypt(nonce, pad(data, FRAME_BLOCK), flag)
        self._index += 1
        self._closed = final
        return flag + struct.pack(">I", len(ciphertext)) + ciphertext
