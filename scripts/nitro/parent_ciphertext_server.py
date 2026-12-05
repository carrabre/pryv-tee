#!/usr/bin/env python3
"""Serve only the opaque KMS ciphertext bundle to the enclave over vsock."""

from __future__ import annotations

import os
import socket
from pathlib import Path


MAX_CIPHERTEXT_BYTES = 8 * 1024 * 1024


def load_ciphertext(path: Path) -> bytes:
    try:
        stat_result = path.stat()
    except FileNotFoundError as exc:
        raise RuntimeError("Encrypted enclave bundle is missing.") from exc
    if not path.is_file() or path.is_symlink():
        raise RuntimeError("Encrypted enclave bundle must be a regular non-symlink file.")
    if stat_result.st_size <= 0 or stat_result.st_size > MAX_CIPHERTEXT_BYTES:
        raise RuntimeError("Encrypted enclave bundle has an invalid size.")
    return path.read_bytes()


def main() -> int:
    if not hasattr(socket, "AF_VSOCK"):
        raise SystemExit("AF_VSOCK is not available on this runtime.")

    port = int(os.environ.get("PARENT_SECRET_BUNDLE_VSOCK_PORT", "7001"))
    expected_enclave_cid = int(os.environ["ENCLAVE_CID"])
    ciphertext_path = Path(
        os.environ.get(
            "ENCLAVE_SECRET_CIPHERTEXT_PATH",
            "/opt/pryv-tee/current/enclave-secrets.bin",
        )
    )
    bind_addr = (getattr(socket, "VMADDR_CID_ANY", -1), port)

    with socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM) as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(bind_addr)
        server.listen(8)
        while True:
            conn, addr = server.accept()
            with conn:
                if not isinstance(addr, tuple) or not addr or addr[0] != expected_enclave_cid:
                    continue
                try:
                    ciphertext = load_ciphertext(ciphertext_path)
                except RuntimeError:
                    conn.shutdown(socket.SHUT_RDWR)
                    continue
                conn.sendall(ciphertext)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
