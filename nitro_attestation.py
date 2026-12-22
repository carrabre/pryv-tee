"""Issue nonce-bound evidence for the enclave's measured strict TLS configuration."""

import base64
import ctypes
import hashlib
import os
import re
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from flask import Response, request

from sealed_inference import _ATTESTATION_SLOTS, ATTESTATION_WAIT_S


def _attest(user_data: bytes, nonce: bytes, public_key: bytes) -> bytes:
    # ABI from aws-nitro-enclaves-nsm-api/nsm-lib/src/lib.rs.
    nsm = ctypes.CDLL("/usr/local/lib/libnsm.so")
    nsm.nsm_lib_init.argtypes = []
    nsm.nsm_lib_init.restype = ctypes.c_int32
    nsm.nsm_lib_exit.argtypes = [ctypes.c_int32]
    nsm.nsm_lib_exit.restype = None
    nsm.nsm_get_attestation_doc.argtypes = [
        ctypes.c_int32,
        ctypes.c_char_p, ctypes.c_uint32,
        ctypes.c_char_p, ctypes.c_uint32,
        ctypes.c_char_p, ctypes.c_uint32,
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32),
    ]
    nsm.nsm_get_attestation_doc.restype = ctypes.c_int32
    buffer = ctypes.create_string_buffer(16384)
    size = ctypes.c_uint32(len(buffer))
    fd = nsm.nsm_lib_init()
    if fd < 0:
        raise RuntimeError("NSM unavailable")
    try:
        status = nsm.nsm_get_attestation_doc(
            fd, user_data, len(user_data), nonce, len(nonce),
            public_key, len(public_key), buffer, ctypes.byref(size),
        )
        if status != 0 or not 0 < size.value <= len(buffer):
            raise RuntimeError("NSM attestation failed")
        return buffer.raw[:size.value]
    finally:
        nsm.nsm_lib_exit(fd)


def _document(nonce: bytes) -> bytes:
    epoch = os.environ["PRYV_RELEASE_SECURITY_EPOCH"]
    if not re.fullmatch(r"[a-f0-9]{32}", epoch):
        raise ValueError("Invalid release epoch")
    cert = x509.load_pem_x509_certificate(Path(os.environ["NITRO_TLS_CERT_PATH"]).read_bytes())
    spki = cert.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    pin = "sha256//" + base64.b64encode(hashlib.sha256(spki).digest()).decode("ascii")
    if len(spki) > 1024 or pin != os.environ["EXPECTED_TLS_SPKI_SHA256"]:
        raise ValueError("Invalid TLS identity")
    return _attest(b"pryv.strict-tls.v1:" + epoch.encode("ascii"), nonce, spki)


def attest_tls():
    headers = {"Cache-Control": "no-store"}
    if (
        os.environ.get("NITRO_ENCLAVE_MODE") != "1"
        or os.environ.get("NITRO_TLS_PROFILE") != "strict"
        or not request.is_secure
    ):
        return "", 404, headers
    if request.mimetype != "application/octet-stream" or request.content_length != 32:
        return "", 400, headers
    nonce = request.get_data(cache=False)
    if len(nonce) != 32:
        return "", 400, headers
    # A limit on simultaneous NSM calls, as for the sealed key. A budget per minute would be shared by
    # everyone, because every connection comes from 127.0.0.1, so one client could use it up.
    if not _ATTESTATION_SLOTS.acquire(timeout=ATTESTATION_WAIT_S):
        return "", 503, headers
    try:
        return Response(_document(nonce), headers=headers, mimetype="application/cose")
    except Exception:
        # No operational details or substitute evidence on failure.
        return "", 503, headers
    finally:
        _ATTESTATION_SLOTS.release()
