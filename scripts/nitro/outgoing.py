"""The servers that the backend needs. An enclave lets nothing go to any other (vsock_forwarder.py), and
scripts/pqtls/check_dependencies.py finds out whether a strict release can reach them."""

from __future__ import annotations

from collections.abc import Mapping
from urllib.parse import urlsplit

# Those of every deployment, and what for. They take HTTPS.
HOSTS = {
    "api.openai.com": "answers",
    "api.anthropic.com": "answers",
    "generativelanguage.googleapis.com": "answers",
    "api.x.ai": "answers",
    "uploads.pinata.cloud": "saving chats and accounts",
    "api.pinata.cloud": "finding, opening and deleting them",
    "gateway.pinata.cloud": "pictures that a client links to",
    "api.stripe.com": "plans and payments",
    "api.storekit.apple.com": "Apple purchases",
    "api.storekit-sandbox.apple.com": "Apple purchases, test environment",
}
APPLE_REVOCATIONS = "ocsp.apple.com:80"  # plain HTTP, and the answers are signed


def needed_servers(settings: Mapping[str, str]) -> dict[str, str]:
    """host:port of each server that a release with these settings needs, and what for."""
    servers = {f"{host}:443": purpose for host, purpose in HOSTS.items()}
    if gateway := settings.get("PNT_GATEWAY_HOST"):
        servers[f"{gateway.lower()}:443"] = "loading chats and accounts"
    if address := settings.get("RPC_URL"):
        rpc = urlsplit(address)
        servers[f"{rpc.hostname}:{rpc.port or 443}"] = "sign-in with contract wallets"
    return servers
