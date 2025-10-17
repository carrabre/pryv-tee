"""
Secure Anthropic client implementation that reuses our hardened HTTP transport
from secure_openai_client.SecureHTTPXClient.
"""

from anthropic import Anthropic
import httpx

from secure_openai_client import SecureHTTPXClient


def create_secure_anthropic_client(api_key: str) -> Anthropic:
    """
    Create an Anthropic client with privacy-preserving HTTP transport.
    """
    http_client = SecureHTTPXClient(
        timeout=httpx.Timeout(connect=10.0, read=300.0, write=120.0, pool=60.0),
        verify=True,
        follow_redirects=False,
    )

    return Anthropic(api_key=api_key, http_client=http_client)


