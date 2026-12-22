import socket
import threading
import time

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
