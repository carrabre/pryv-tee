#!/usr/bin/env python3
"""Can a strict release reach every outside server it needs?

Run it before each release build, in the shell with the settings of the build:

    python3 scripts/pqtls/check_dependencies.py [<another host>...]

It opens TLS connections as the strict profile does and closes them again. It sends no request, no key and no
data. It takes the gateway from PNT_GATEWAY_HOST, and RPC_URL and PRYV_CLASSICAL_TLS_HOSTS from the file in
ENCLAVE_SETTINGS_FILE. Python must link to OpenSSL 3.5 or newer. Exit status 1: a server is out of reach.
"""

from __future__ import annotations

import json
import os
import socket
import ssl
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]
STRICT_PROFILE = ROOT / "deployment/nitro/tls/strict.cnf"
DEFAULT_CLASSICAL_TLS_HOSTS = "api.pinata.cloud"  # as in secure_openai_client.py

# The servers of every deployment and what the enclave needs them for.
HOSTS = {
    "api.openai.com": "answers",
    "api.anthropic.com": "answers",
    "generativelanguage.googleapis.com": "answers",
    "api.x.ai": "answers",
    "uploads.pinata.cloud": "saving chats and accounts",
    "api.pinata.cloud": "finding, opening and deleting them",
    "api.stripe.com": "plans and payments",
    "api.storekit.apple.com": "Apple purchases",
    "api.storekit-sandbox.apple.com": "Apple purchases, test environment",
}
# The enclave does without these.
OPTIONAL_HOSTS = {"openaipublic.blob.core.windows.net": "tokenizer tables, which the enclave image already contains"}


def key_exchange(host: str) -> tuple[str, str]:
    """"hybrid", "classical" (only that) or "none", and why hybrid key exchange failed."""
    problem = ""
    for kind, curve in (("hybrid", None), ("classical", "X25519"), ("classical", "prime256v1")):
        context = ssl.create_default_context()  # the strict profile: TLS 1.3 with X25519MLKEM768 only
        if curve:
            context.set_ecdh_curve(curve)
        try:
            with socket.create_connection((host, 443), 10) as connection, context.wrap_socket(connection, server_hostname=host):
                return kind, problem
        except OSError as error:  # refused, reset, no answer, or an invalid certificate
            problem = problem or str(error)
    return "none", problem


def main(arguments: list[str]) -> int:
    if ssl.OPENSSL_VERSION_INFO < (3, 5):
        sys.exit(f"This Python uses {ssl.OPENSSL_VERSION}. Use one with OpenSSL 3.5 or newer.")
    settings_file, gateway = os.environ.get("ENCLAVE_SETTINGS_FILE"), os.environ.get("PNT_GATEWAY_HOST")
    settings = json.loads(Path(settings_file).read_text(encoding="utf-8")) if settings_file else {}
    exempt = {host.strip() for host in settings.get("PRYV_CLASSICAL_TLS_HOSTS", DEFAULT_CLASSICAL_TLS_HOSTS).split(",")}
    hosts = HOSTS | OPTIONAL_HOSTS | {host: "named on the command line" for host in arguments}
    if gateway:
        hosts[gateway] = "loading chats and accounts"
    if settings.get("RPC_URL"):
        hosts[urlsplit(settings["RPC_URL"]).hostname] = "sign-in with contract wallets"

    with ThreadPoolExecutor(8) as pool:
        results = dict(zip(hosts, pool.map(key_exchange, hosts)))
    out_of_reach, no_longer_exempt = [], []
    for host, (kind, problem) in results.items():
        note = hosts[host]
        if kind == "hybrid" and host in exempt:
            no_longer_exempt.append(host)
        elif kind == "classical" and host in exempt:
            note += " (exempt)"
        elif kind != "hybrid":
            note += f" [{problem}]"
            if host not in OPTIONAL_HOSTS:
                out_of_reach.append(host)
        print(f"{host:36} {kind:10} {note}")

    if not gateway:
        print("\nPNT_GATEWAY_HOST is not set, so the storage gateway was not checked.")
    if no_longer_exempt:
        print(f"\nNo exemption needed any more: {', '.join(no_longer_exempt)}. Leave it out of PRYV_CLASSICAL_TLS_HOSTS.")
    if out_of_reach:
        print(f"\nOut of reach for a strict release: {', '.join(out_of_reach)}.")
    return 1 if out_of_reach or not gateway else 0


if __name__ == "__main__":
    if os.environ.get("OPENSSL_CONF") != str(STRICT_PROFILE):  # OpenSSL reads it when a process starts
        os.execve(sys.executable, [sys.executable, *sys.argv], os.environ | {"OPENSSL_CONF": str(STRICT_PROFILE)})
    sys.exit(main(sys.argv[1:]))
