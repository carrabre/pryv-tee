"""Gunicorn hook for the measured Nitro TLS profiles."""

import os
import ssl
from pathlib import Path

POLICY_DIR = Path(__file__).resolve().parents[2] / "deployment/nitro/tls"


def policy_path(profile):
    if profile not in ("compatibility", "strict"):
        raise RuntimeError("Unsupported Nitro TLS profile")
    return POLICY_DIR / f"{profile}.cnf"


def ssl_context(conf, default_ssl_context_factory):
    profile = os.environ["NITRO_TLS_PROFILE"]
    path = policy_path(profile)
    if os.environ.get("OPENSSL_CONF") != str(path) or not path.is_file():
        raise RuntimeError("The measured OpenSSL configuration is required")
    if ssl.OPENSSL_VERSION_INFO < (3, 5):
        raise RuntimeError("Hybrid TLS requires Python linked to OpenSSL 3.5 or newer")
    context = default_ssl_context_factory()
    context.options |= ssl.OP_NO_COMPRESSION
    if profile == "strict":
        context.minimum_version = ssl.TLSVersion.TLSv1_3
        context.maximum_version = ssl.TLSVersion.TLSv1_3
        context.num_tickets = 0
        context.options |= ssl.OP_NO_TICKET
    else:
        context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context
