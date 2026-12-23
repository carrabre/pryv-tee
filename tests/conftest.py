from __future__ import annotations

import ipaddress
import os
import socket
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

# The results must not depend on whether this machine holds the local text models.
os.environ.setdefault("PII_LOCAL_MODEL", "off")

import pinata  # noqa: E402


def _is_loopback_host(host: object) -> bool:
    if not isinstance(host, str):
        return True
    normalized = host.rstrip(".").lower()
    if normalized == "localhost":
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


@pytest.fixture(autouse=True)
def block_external_network(monkeypatch):
    """Make every test fail if it attempts to reach a non-loopback host."""
    blocked_hosts: set[str] = set()
    original_getaddrinfo = socket.getaddrinfo
    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex

    def guarded_getaddrinfo(host, *args, **kwargs):
        if host is not None and not _is_loopback_host(host):
            blocked_hosts.add(str(host))
            raise socket.gaierror("external network access is disabled during tests")
        return original_getaddrinfo(host, *args, **kwargs)

    def guarded_connect(sock, address):
        if isinstance(address, tuple) and address and not _is_loopback_host(address[0]):
            blocked_hosts.add(str(address[0]))
            raise OSError("external network access is disabled during tests")
        return original_connect(sock, address)

    def guarded_connect_ex(sock, address):
        if isinstance(address, tuple) and address and not _is_loopback_host(address[0]):
            blocked_hosts.add(str(address[0]))
            return 101
        return original_connect_ex(sock, address)

    monkeypatch.setattr(socket, "getaddrinfo", guarded_getaddrinfo)
    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", guarded_connect_ex)
    yield
    assert not blocked_hosts, (
        "test attempted external network access: " + ", ".join(sorted(blocked_hosts))
    )


class _OfflineProviderClient:
    """Synthetic provider backend used unless a test supplies a more specific fake."""

    headers: dict[str, str] = {}

    @staticmethod
    def _response(method: str, url: str) -> httpx.Response:
        request = httpx.Request(method, url)
        return httpx.Response(
            503,
            request=request,
            json={"error": "external provider disabled during tests"},
        )

    def get(self, url, **_kwargs):
        return self._response("GET", str(url))

    def post(self, url, **_kwargs):
        return self._response("POST", str(url))

    def put(self, url, **_kwargs):
        return self._response("PUT", str(url))

    def delete(self, url, **_kwargs):
        return self._response("DELETE", str(url))


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "encrypted_storage: runs the encrypted-chat storage code on the in-memory Pinata fake"
    )


@pytest.fixture(autouse=True)
def no_encrypted_chat_storage(request, monkeypatch):
    """With offline Pinata, accounts store no encrypted chats. In production the check fails closed
    (503) when storage cannot be listed; tests of the storage code opt out with
    @pytest.mark.encrypted_storage and run it on the in-memory Pinata fake."""
    if request.node.get_closest_marker("encrypted_storage") is None:
        monkeypatch.setattr(pinata, "has_encrypted_chat_data", lambda _user_id: False)


@pytest.fixture(autouse=True)
def use_synthetic_provider_backends(monkeypatch):
    """Prevent provider SDK globals from using real HTTP transports in tests."""
    monkeypatch.setattr(pinata, "pinata_httpx", _OfflineProviderClient())
    monkeypatch.setattr(pinata, "stripe_httpx", _OfflineProviderClient())
    monkeypatch.setattr(pinata, "stripe_sandbox_httpx", _OfflineProviderClient())
    yield
    # What the app still does after its answer has to end before the real storage client is back.
    for thread in threading.enumerate():
        if thread.name == "api-key-last-used":
            thread.join(10)
    app = sys.modules.get("app")
    for name in ("PROMPT_POST_EXECUTOR", "PROMPT_JOB_EXECUTOR"):
        if isinstance(executor := getattr(app, name, None), ThreadPoolExecutor):
            executor.shutdown()
            setattr(app, name, None)  # the app makes a new one when it needs it
