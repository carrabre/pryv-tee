import importlib
import os
from pathlib import Path
import socket
import subprocess
import threading

import pytest


proxy = importlib.import_module("scripts.nitro.http_connect_proxy")


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.8",
        "172.16.10.2",
        "192.168.1.10",
        "169.254.169.254",
        "100.64.0.1",
        "::1",
        "fc00::1",
        "fe80::1",
        "::ffff:127.0.0.1",
    ],
)
def test_connect_proxy_rejects_non_public_ip_literals(address):
    with pytest.raises(ValueError, match="non-public"):
        proxy.connect_public_target(address, 443)


def test_connect_proxy_rejects_hostname_with_any_private_dns_answer(monkeypatch):
    monkeypatch.setattr(
        proxy.socket,
        "getaddrinfo",
        lambda *args, **kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 443)),
        ],
    )
    with pytest.raises(ValueError, match="non-public"):
        proxy.connect_public_target("attacker.example", 443)


def test_connect_proxy_connects_to_the_validated_numeric_dns_answer(monkeypatch):
    connected = []

    class FakeSocket:
        def settimeout(self, timeout):
            assert timeout == 10

        def connect(self, destination):
            connected.append(destination)

        def close(self):
            pass

    monkeypatch.setattr(
        proxy.socket,
        "getaddrinfo",
        lambda *args, **kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443)),
        ],
    )
    monkeypatch.setattr(proxy.socket, "socket", lambda family, kind: FakeSocket())

    assert proxy.connect_public_target("dns.example", 443).__class__ is FakeSocket
    assert connected == [("8.8.8.8", 443)]


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        ("api.example.com", ("api.example.com", 443)),
        ("api.example.com:8443", ("api.example.com", 8443)),
        ("[2606:4700:4700::1111]:443", ("2606:4700:4700::1111", 443)),
    ],
)
def test_parse_connect_target(target, expected):
    assert proxy.parse_target(target) == expected


@pytest.mark.parametrize("target", ["[::1", "host:0", "host:65536", "::1:443", "host:abc"])
def test_parse_connect_target_rejects_invalid_targets(target):
    with pytest.raises((ValueError, OverflowError)):
        proxy.parse_target(target)


def _through_proxy(monkeypatch, request):
    """Send raw bytes to handle_client; returns (hosts it connected to, what they received, the answer)."""
    upstream, upstream_side = socket.socketpair()
    targets, received = [], []

    def connect(host, port):
        targets.append((host, port))
        return upstream_side

    def serve():
        if data := upstream.recv(65536):
            received.append(data)
            upstream.sendall(b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\nsigned answer")
        upstream.close()

    monkeypatch.setattr(proxy, "connect_public_target", connect)
    threading.Thread(target=serve, daemon=True).start()
    client, client_side = socket.socketpair()
    handler = threading.Thread(target=proxy.handle_client, args=(client_side, ("c", 1), {80, 443}), daemon=True)
    handler.start()
    client.settimeout(5)
    client.sendall(request)
    answer = b""
    while chunk := client.recv(65536):
        answer += chunk
    client.close()
    handler.join(timeout=5)
    return targets, received, answer


def test_apples_revocation_check_passes_over_plain_http(monkeypatch):
    # What requests sends through HTTP_PROXY for the address in Apple's certificates.
    targets, received, answer = _through_proxy(
        monkeypatch,
        b"POST http://ocsp.apple.com/ocsp03-wwdr HTTP/1.1\r\nHost: ocsp.apple.com\r\n"
        b"Connection: keep-alive\r\nProxy-Connection: keep-alive\r\nContent-Length: 4\r\n\r\nreq!",
    )
    assert targets == [("ocsp.apple.com", 80)]
    assert received == [
        b"POST /ocsp03-wwdr HTTP/1.1\r\nHost: ocsp.apple.com\r\nContent-Length: 4\r\nConnection: close\r\n\r\nreq!"
    ]
    assert answer.endswith(b"signed answer")


@pytest.mark.parametrize(
    "request_line",
    [
        b"POST http://host.example/ HTTP/1.1",
        b"POST http://ocsp.apple.com.host.example/ HTTP/1.1",
        b"POST http://ocsp.apple.com@host.example/ HTTP/1.1",
        b"POST http://ocsp.apple.com:8080/ HTTP/1.1",
        b"GET http://ocsp.apple.com/ HTTP/1.1",
        b"POST / HTTP/1.1",
    ],
)
def test_nothing_else_leaves_unencrypted(monkeypatch, request_line):
    targets, _received, answer = _through_proxy(monkeypatch, request_line + b"\r\n\r\n")
    assert targets == [] and answer.startswith(b"HTTP/1.1 405")


def test_nitro_strict_tls_profile_excludes_128_bit_tls13_cipher():
    profile = Path(__file__).parents[1] / "deployment/nitro/tls/strict.cnf"
    env = {**os.environ, "OPENSSL_CONF": str(profile)}
    result = subprocess.run(
        ["openssl", "ciphers", "-s", "-tls1_3", "-v"],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    assert "TLS_AES_256_GCM_SHA384" in result.stdout
    assert "TLS_CHACHA20_POLY1305_SHA256" in result.stdout
    assert "TLS_AES_128_GCM_SHA256" not in result.stdout
