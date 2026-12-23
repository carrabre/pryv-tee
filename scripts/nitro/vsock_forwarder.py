#!/usr/bin/env python3
from __future__ import annotations

import argparse
import contextlib
import os
import socket
import threading
import time
from typing import Callable
from urllib.parse import urlsplit

# A connection that is silent in both directions for this long is closed. Longer than the 600 seconds
# that a provider client waits for a byte (secure_openai_client).
_SOCKET_IO_TIMEOUT_S = float(os.environ.get("VSOCK_SOCKET_TIMEOUT_S", "660"))
_CONNECT_TIMEOUT_S = float(os.environ.get("VSOCK_CONNECT_TIMEOUT_S", "15"))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Small TCP<->VSOCK forwarder used by the Pryv Nitro deployment."
    )
    subparsers = parser.add_subparsers(dest="mode", required=True)

    listen_vsock = subparsers.add_parser(
        "listen-vsock",
        help="Listen on a VSOCK port and forward each connection to a TCP destination.",
    )
    listen_vsock.add_argument("--vsock-port", type=int, required=True)
    listen_vsock.add_argument("--tcp-host", default="127.0.0.1")
    listen_vsock.add_argument("--tcp-port", type=int, required=True)

    listen_tcp = subparsers.add_parser(
        "listen-tcp",
        help="Listen on a TCP port and forward each connection to a VSOCK destination.",
    )
    listen_tcp.add_argument("--tcp-host", default="127.0.0.1")
    listen_tcp.add_argument("--tcp-port", type=int, required=True)
    listen_tcp.add_argument("--vsock-cid", type=int, required=True)
    listen_tcp.add_argument("--vsock-port", type=int, required=True)
    listen_tcp.add_argument(
        "--only",
        action="append",
        metavar="HOST:PORT",
        help="The destination is an HTTP proxy. Pass on only requests for these servers.",
    )
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    if not hasattr(socket, "AF_VSOCK"):
        raise SystemExit("AF_VSOCK is not available on this runtime.")

    if args.mode == "listen-vsock":
        run_vsock_listener(
            vsock_port=args.vsock_port,
            tcp_host=args.tcp_host,
            tcp_port=args.tcp_port,
        )
        return 0

    run_tcp_listener(
        tcp_host=args.tcp_host,
        tcp_port=args.tcp_port,
        vsock_cid=args.vsock_cid,
        vsock_port=args.vsock_port,
        only=args.only,
    )
    return 0


def run_vsock_listener(*, vsock_port: int, tcp_host: str, tcp_port: int) -> None:
    listen_addr = (getattr(socket, "VMADDR_CID_ANY", -1), vsock_port)

    with socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM) as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(listen_addr)
        server.listen()
        while True:
            client, address = server.accept()
            _spawn_proxy(client, lambda: socket.create_connection((tcp_host, tcp_port), timeout=_CONNECT_TIMEOUT_S))


def run_tcp_listener(
    *, tcp_host: str, tcp_port: int, vsock_cid: int, vsock_port: int, only: list[str] | None = None
) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind((tcp_host, tcp_port))
        server.listen()
        while True:
            client, address = server.accept()
            _spawn_proxy(
                client,
                lambda: _open_vsock(vsock_cid=vsock_cid, vsock_port=vsock_port),
                only,
            )


def _spawn_proxy(
    client_socket: socket.socket,
    upstream_factory: Callable[[], socket.socket],
    only: list[str] | None = None,
) -> None:
    thread = threading.Thread(
        target=_proxy_connection,
        args=(client_socket, upstream_factory, only),
        daemon=True,
    )
    thread.start()


def _proxy_connection(
    client_socket: socket.socket,
    upstream_factory: Callable[[], socket.socket],
    only: list[str] | None = None,
) -> None:
    with contextlib.closing(client_socket):
        try:
            request = b""
            if only is not None:
                request = _request_head(client_socket)
                if _server_of(request) not in only:
                    client_socket.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                    return
            client_socket.settimeout(_SOCKET_IO_TIMEOUT_S)
            upstream_socket = upstream_factory()
        except (OSError, ValueError):
            return
        with contextlib.closing(upstream_socket):
            upstream_socket.settimeout(_SOCKET_IO_TIMEOUT_S)
            with contextlib.suppress(OSError):
                upstream_socket.sendall(request)
                _pump_bidirectional(client_socket, upstream_socket)


def _request_head(client_socket: socket.socket) -> bytes:
    """The start of a request to a proxy, at least up to its empty line."""
    client_socket.settimeout(_CONNECT_TIMEOUT_S)
    head = b""
    while b"\r\n\r\n" not in head:
        chunk = client_socket.recv(65536)
        if not chunk or len(head) > 65536:
            raise ValueError("no complete request")
        head += chunk
    return head


def _server_of(head: bytes) -> str:
    """The server that a request to a proxy names: CONNECT host:port, or POST http://host/path."""
    method, _, rest = head.split(b"\r\n", 1)[0].decode("latin-1").partition(" ")
    target = rest.partition(" ")[0].lower()
    if method.upper() == "CONNECT":
        return target
    address = urlsplit(target)
    return f"{address.hostname}:{address.port or 80}"


def _open_vsock(*, vsock_cid: int, vsock_port: int) -> socket.socket:
    sock = socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM)
    sock.settimeout(_CONNECT_TIMEOUT_S)
    try:
        sock.connect((vsock_cid, vsock_port))
    except Exception:
        sock.close()
        raise
    return sock


def _pump_bidirectional(left: socket.socket, right: socket.socket) -> None:
    # When a byte last moved, in either direction: while a long answer streams, the request direction is
    # silent, and that must not end the connection.
    last_byte = [time.monotonic()]
    threads = [
        threading.Thread(target=_pipe_socket, args=(left, right, last_byte), daemon=True),
        threading.Thread(target=_pipe_socket, args=(right, left, last_byte), daemon=True),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()


def _pipe_socket(source: socket.socket, target: socket.socket, last_byte: list[float]) -> None:
    finished = False
    try:
        while True:
            try:
                data = source.recv(65536)
            except socket.timeout:
                if time.monotonic() - last_byte[0] < _SOCKET_IO_TIMEOUT_S:
                    continue
                break
            if not data:
                finished = True  # sending; the other direction may still be streaming
                break
            last_byte[0] = time.monotonic()
            target.sendall(data)
            last_byte[0] = time.monotonic()
    except OSError:
        pass
    finally:
        with contextlib.suppress(OSError):
            target.shutdown(socket.SHUT_WR if finished else socket.SHUT_RDWR)
        with contextlib.suppress(OSError):
            source.shutdown(socket.SHUT_RD if finished else socket.SHUT_RDWR)


if __name__ == "__main__":
    raise SystemExit(main())
