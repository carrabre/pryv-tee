#!/usr/bin/env python3
from __future__ import annotations

import http.client
import json
import os
import re
import socket


IMDS_HOST = "169.254.169.254"
_ROLE_NAME_RE = re.compile(r"^[A-Za-z0-9+=,.@_-]{1,128}$")


def _imds_request(path: str, *, method: str, headers: dict[str, str]) -> str:
    if not path.startswith("/latest/") or any(char in path for char in ("\r", "\n", "?", "#")):
        raise RuntimeError("Invalid instance metadata path.")
    connection = http.client.HTTPConnection(IMDS_HOST, 80, timeout=2)
    try:
        connection.request(method, path, headers=headers)
        response = connection.getresponse()
        if response.status != 200:
            raise RuntimeError(f"Instance metadata returned HTTP {response.status}.")
        return response.read().decode("utf-8")
    finally:
        connection.close()


def _fetch_imds_token() -> str:
    return _imds_request(
        "/latest/api/token",
        method="PUT",
        headers={"X-aws-ec2-metadata-token-ttl-seconds": "21600"},
    )


def _imds_get(path: str, token: str) -> str:
    return _imds_request(
        f"/latest/{path}",
        method="GET",
        headers={"X-aws-ec2-metadata-token": token},
    )


def _fetch_role_credentials() -> dict[str, str]:
    token = _fetch_imds_token()
    role_name = _imds_get("meta-data/iam/security-credentials/", token).strip()
    if not role_name:
        raise RuntimeError("Instance profile role name is empty.")
    expected_role_name = os.environ.get("ENCLAVE_INSTANCE_ROLE_NAME", "").strip()
    if not expected_role_name or role_name != expected_role_name:
        raise RuntimeError("Instance profile role is not the approved enclave role.")
    if not _ROLE_NAME_RE.fullmatch(role_name):
        raise RuntimeError("Instance profile role name is invalid.")
    payload = _imds_get(f"meta-data/iam/security-credentials/{role_name}", token)
    data = json.loads(payload)
    return {
        "AccessKeyId": data["AccessKeyId"],
        "SecretAccessKey": data["SecretAccessKey"],
        "Token": data["Token"],
        "Expiration": data["Expiration"],
        "Region": os.environ["AWS_REGION"],
        "RoleName": role_name,
    }


def main() -> int:
    if not hasattr(socket, "AF_VSOCK"):
        raise SystemExit("AF_VSOCK is not available on this runtime.")

    port = int(os.environ.get("PARENT_CREDENTIALS_VSOCK_PORT", "7000"))
    expected_enclave_cid = int(os.environ["ENCLAVE_CID"])
    bind_addr = (getattr(socket, "VMADDR_CID_ANY", -1), port)

    with socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM) as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(bind_addr)
        server.listen()

        while True:
            conn, addr = server.accept()
            with conn:
                if not isinstance(addr, tuple) or not addr or addr[0] != expected_enclave_cid:
                    continue
                try:
                    credentials = _fetch_role_credentials()
                    response = json.dumps(credentials).encode("utf-8")
                except (KeyError, OSError, RuntimeError, TimeoutError) as exc:
                    response = json.dumps({"error": str(exc)}).encode("utf-8")
                conn.sendall(response)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
