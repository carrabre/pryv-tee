import contextlib
import socket
import threading
import time

import pytest

from scripts.nitro import vsock_forwarder


def test_pump_bidirectional_transfers_data_both_ways():
    left_peer, left_pump = socket.socketpair()
    right_pump, right_peer = socket.socketpair()
    thread = threading.Thread(
        target=vsock_forwarder._pump_bidirectional,
        args=(left_pump, right_pump),
        daemon=True,
    )
    thread.start()
    try:
        left_peer.sendall(b"hello")
        assert right_peer.recv(5) == b"hello"

        right_peer.sendall(b"world")
        assert left_peer.recv(5) == b"world"
    finally:
        left_peer.close()
        right_peer.close()
        left_pump.close()
        right_pump.close()
        thread.join(timeout=2)

    assert not thread.is_alive()


def _proxied(monkeypatch, timeout):
    """client <-> forwarder <-> upstream, with the forwarder's real socket timeout set to `timeout`."""
    monkeypatch.setattr(vsock_forwarder, "_SOCKET_IO_TIMEOUT_S", timeout)
    client, client_pump = socket.socketpair()
    upstream_pump, upstream = socket.socketpair()
    thread = threading.Thread(
        target=vsock_forwarder._proxy_connection, args=(client_pump, lambda: upstream_pump), daemon=True
    )
    thread.start()
    client.settimeout(5)
    upstream.settimeout(5)
    return client, upstream, thread


def _read_all(sock):
    data = b""
    while chunk := sock.recv(65536):
        data += chunk
    return data


def test_a_stream_longer_than_the_socket_timeout_is_not_cut(monkeypatch):
    client, upstream, thread = _proxied(monkeypatch, 0.2)
    client.sendall(b"request")
    assert upstream.recv(7) == b"request"

    def stream():
        for _ in range(8):  # 0.8 s of answer while the client side stays silent
            upstream.sendall(b"token ")
            time.sleep(0.1)
        upstream.sendall(b"DONE")
        upstream.close()

    threading.Thread(target=stream, daemon=True).start()
    assert _read_all(client) == b"token " * 8 + b"DONE"
    client.close()
    thread.join(timeout=2)
    assert not thread.is_alive()


def test_a_connection_silent_in_both_directions_is_closed(monkeypatch):
    client, upstream, thread = _proxied(monkeypatch, 0.2)
    assert _read_all(client) == b"" and _read_all(upstream) == b""
    thread.join(timeout=2)
    assert not thread.is_alive()


def test_an_answer_arrives_after_the_client_finished_sending(monkeypatch):
    client, upstream, thread = _proxied(monkeypatch, 5)
    client.sendall(b"request")
    client.shutdown(socket.SHUT_WR)
    assert _read_all(upstream) == b"request"
    upstream.sendall(b"answer")
    upstream.close()
    assert _read_all(client) == b"answer"
    thread.join(timeout=2)
    assert not thread.is_alive()


ONLY = ["api.openai.com:443", "ocsp.apple.com:80"]


@pytest.mark.parametrize("request_line", [
    b"CONNECT api.openai.com:443 HTTP/1.1", b"CONNECT API.OpenAI.com:443 HTTP/1.1", b"POST http://ocsp.apple.com/ocsp03-wwdrg601 HTTP/1.1"])
def test_a_request_for_a_listed_server_passes_unchanged(request_line):
    client, client_pump = socket.socketpair()
    upstream_pump, upstream = socket.socketpair()
    arguments = client_pump, lambda: upstream_pump, ONLY
    threading.Thread(target=vsock_forwarder._proxy_connection, args=arguments, daemon=True).start()
    for peer in (client, upstream):
        peer.settimeout(5)
    client.sendall(request_line + b"\r\nHost: x")
    client.sendall(b"\r\n\r\nfirst bytes")
    head = request_line + b"\r\nHost: x\r\n\r\nfirst bytes"
    received = b""
    while len(received) < len(head):
        received += upstream.recv(65536)
    assert received == head
    upstream.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
    upstream.close()
    assert _read_all(client) == b"HTTP/1.1 200 Connection Established\r\n\r\n"


@pytest.mark.parametrize("request_line", [
    b"CONNECT mobile.events.data.microsoft.com:443 HTTP/1.1", b"CONNECT api.openai.com:80 HTTP/1.1", b"CONNECT api.openai.com HTTP/1.1",
    b"CONNECT api.openai.com.evil.example:443 HTTP/1.1", b"CONNECT evil.example:443 HTTP/1.1 api.openai.com:443",
    b"POST http://ocsp.apple.com@evil.example/ HTTP/1.1", b"GET http://evil.example/?api.openai.com:443 HTTP/1.1",
    b"CONNECT [::1]:443 HTTP/1.1", b"GET http://[ HTTP/1.1", b"", b"\x16\x03\x01"])
def test_a_request_for_any_other_server_never_leaves(request_line):
    client, client_pump = socket.socketpair()
    arguments = client_pump, lambda: pytest.fail("the parent was asked"), ONLY
    client.settimeout(5)
    client.sendall(request_line + b"\r\nHost: api.openai.com:443\r\n\r\n")
    vsock_forwarder._proxy_connection(*arguments)
    assert _read_all(client) in (b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n", b"")


def test_a_request_without_an_end_never_leaves(monkeypatch):
    monkeypatch.setattr(vsock_forwarder, "_CONNECT_TIMEOUT_S", 0.2)

    def send(client, data):
        with contextlib.suppress(OSError):  # the forwarder hangs up
            client.sendall(data)

    for data in (b"CONNECT api.openai.com:443 HTTP/1.1\r\n", b"x" * 200_000):
        client, client_pump = socket.socketpair()
        thread = threading.Thread(target=send, args=(client, data))
        thread.start()
        vsock_forwarder._proxy_connection(client_pump, lambda: pytest.fail("the parent was asked"), ONLY)
        thread.join(timeout=5)
        client.close()
        assert not thread.is_alive()
