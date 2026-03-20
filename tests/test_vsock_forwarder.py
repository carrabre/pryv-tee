import socket
import threading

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
