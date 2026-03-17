#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import socket
import urllib.error
import urllib.request


IMDS_BASE = "http://169.254.169.254/latest"


def _fetch_imds_token() -> str:
    request = urllib.request.Request(
        f"{IMDS_BASE}/api/token",
        method="PUT",
        headers={"X-aws-ec2-metadata-token-ttl-seconds": "21600"},
    )
    with urllib.request.urlopen(request, timeout=2) as response:
        return response.read().decode("utf-8")


def _imds_get(path: str, token: str) -> str:
    request = urllib.request.Request(
        f"{IMDS_BASE}/{path}",
        headers={"X-aws-ec2-metadata-token": token},
    )
    with urllib.request.urlopen(request, timeout=2) as response:
        return response.read().decode("utf-8")


def _fetch_role_credentials() -> dict[str, str]:
    token = _fetch_imds_token()
    role_name = _imds_get("meta-data/iam/security-credentials/", token).strip()
    if not role_name:
        raise RuntimeError("Instance profile role name is empty.")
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
    bind_addr = (getattr(socket, "VMADDR_CID_ANY", -1), port)

    with socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM) as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(bind_addr)
        server.listen()

        while True:
            conn, _addr = server.accept()
            with conn:
                try:
                    credentials = _fetch_role_credentials()
                    response = json.dumps(credentials).encode("utf-8")
                except (KeyError, RuntimeError, urllib.error.URLError, TimeoutError) as exc:
                    response = json.dumps({"error": str(exc)}).encode("utf-8")
                conn.sendall(response)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
