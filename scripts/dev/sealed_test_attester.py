"""TEST-ONLY attester for pryv.sealed.v1. Never trust its documents.

It issues documents with the AWS Nitro NSM field layout, signed (COSE_Sign1, ES384, CBOR tag 18)
by a locally generated P-384 chain whose root names itself as a test root. scripts/dev is not
part of the enclave image (.dockerignore) and the constructor refuses to run in enclave mode.
Only test code and scripts/dev/sealed_local_server.py inject it, through
sealed_inference.enable_local(); no environment variable can enable it.
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import os
import time

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.x509.oid import NameOID

TEST_ROOT_NAME = "Pryv Sealed Inference TEST Root - not AWS - do not trust"
TEST_PCRS = {i: hashlib.sha384(b"pryv sealed test pcr %d" % i).digest() for i in (0, 1, 2, 8)}


class CborTag:
    def __init__(self, tag: int, value):
        self.tag = tag
        self.value = value


def _head(major: int, value: int) -> bytes:
    if value < 24:
        return bytes([major << 5 | value])
    for info, size in ((24, 1), (25, 2), (26, 4), (27, 8)):
        if value < 1 << (8 * size):
            return bytes([major << 5 | info]) + value.to_bytes(size, "big")
    raise ValueError("CBOR integer too large")


def cbor(value) -> bytes:
    """Deterministic definite-length CBOR for the types an attestation document uses."""
    if isinstance(value, CborTag):
        return _head(6, value.tag) + cbor(value.value)
    if isinstance(value, bool) or value is None:
        raise TypeError("unsupported CBOR value")
    if isinstance(value, int):
        return _head(0, value) if value >= 0 else _head(1, -1 - value)
    if isinstance(value, bytes):
        return _head(2, len(value)) + value
    if isinstance(value, str):
        data = value.encode("utf-8")
        return _head(3, len(data)) + data
    if isinstance(value, list):
        return _head(4, len(value)) + b"".join(cbor(item) for item in value)
    if isinstance(value, dict):
        return _head(5, len(value)) + b"".join(cbor(k) + cbor(v) for k, v in value.items())
    raise TypeError("unsupported CBOR value")


def _name(common_name: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])


def _certificate(subject, subject_key, issuer, issuer_key, *, ca: bool, path_length, lifetime):
    now = datetime.datetime.now(datetime.timezone.utc)
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(subject_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + lifetime)
        .add_extension(x509.BasicConstraints(ca=ca, path_length=path_length), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=not ca,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=ca,
                crl_sign=ca,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
    )
    return builder.sign(issuer_key, hashes.SHA384())


class TestAttester:
    """Root -> intermediate -> per-document leaf, all P-384. The root CN says TEST."""

    __test__ = False  # not a pytest test class

    def __init__(self, state: dict | None = None):
        if os.environ.get("NITRO_ENCLAVE_MODE") == "1":
            raise RuntimeError("The test attester is unavailable in enclave mode.")
        if state is None:
            self._root_key = ec.generate_private_key(ec.SECP384R1())
            self._root = _certificate(
                _name(TEST_ROOT_NAME), self._root_key, _name(TEST_ROOT_NAME), self._root_key,
                ca=True, path_length=1, lifetime=datetime.timedelta(days=365),
            )
            self._ca_key = ec.generate_private_key(ec.SECP384R1())
            self._ca = _certificate(
                _name("Pryv Sealed Inference TEST Intermediate"), self._ca_key, self._root.subject,
                self._root_key, ca=True, path_length=0, lifetime=datetime.timedelta(days=365),
            )
        else:
            der = {name: base64.b64decode(value) for name, value in state.items()}
            self._root_key = serialization.load_der_private_key(der["rootKey"], None)
            self._root = x509.load_der_x509_certificate(der["root"])
            self._ca_key = serialization.load_der_private_key(der["intermediateKey"], None)
            self._ca = x509.load_der_x509_certificate(der["intermediate"])

    @property
    def root_der(self) -> bytes:
        return self._root.public_bytes(serialization.Encoding.DER)

    def state(self) -> dict:
        encoding, pkcs8 = serialization.Encoding.DER, serialization.PrivateFormat.PKCS8
        unencrypted = serialization.NoEncryption()
        der = {
            "rootKey": self._root_key.private_bytes(encoding, pkcs8, unencrypted),
            "root": self.root_der,
            "intermediateKey": self._ca_key.private_bytes(encoding, pkcs8, unencrypted),
            "intermediate": self._ca.public_bytes(encoding),
        }
        return {name: base64.b64encode(value).decode("ascii") for name, value in der.items()}

    def attest(self, *, nonce: bytes, public_key: bytes, user_data: bytes) -> bytes:
        leaf_key = ec.generate_private_key(ec.SECP384R1())
        leaf = _certificate(
            _name("pryv-sealed-test-enclave"), leaf_key, self._ca.subject, self._ca_key,
            ca=False, path_length=None, lifetime=datetime.timedelta(hours=3),
        )
        payload = cbor(
            {
                "module_id": "i-00000000000000000-enc0000000000000000",
                "digest": "SHA384",
                "timestamp": int(time.time() * 1000),
                "pcrs": {index: TEST_PCRS.get(index, bytes(48)) for index in range(16)},
                "certificate": leaf.public_bytes(serialization.Encoding.DER),
                "cabundle": [self.root_der, self._ca.public_bytes(serialization.Encoding.DER)],
                "public_key": public_key,
                "user_data": user_data,
                "nonce": nonce,
            }
        )
        protected = cbor({1: -35})
        to_sign = cbor(["Signature1", protected, b"", payload])
        r, s = decode_dss_signature(leaf_key.sign(to_sign, ec.ECDSA(hashes.SHA384())))
        signature = r.to_bytes(48, "big") + s.to_bytes(48, "big")
        return cbor(CborTag(18, [protected, {}, payload, signature]))
