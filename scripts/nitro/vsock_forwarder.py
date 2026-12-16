#!/usr/bin/env python3
from __future__ import annotations

import argparse
import contextlib
import os
import socket
import threading
from typing import Callable

_SOCKET_IO_TIMEOUT_S = float(os.environ.get("VSOCK_SOCKET_TIMEOUT_S", "300"))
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


def run_tcp_listener(*, tcp_host: str, tcp_port: int, vsock_cid: int, vsock_port: int) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind((tcp_host, tcp_port))
        server.listen()
        while True:
            client, address = server.accept()
            _spawn_proxy(
                client,
                lambda: _open_vsock(vsock_cid=vsock_cid, vsock_port=vsock_port),
            )


def _spawn_proxy(
    client_socket: socket.socket,
    upstream_factory: Callable[[], socket.socket],
) -> None:
    thread = threading.Thread(
        target=_proxy_connection,
        args=(client_socket, upstream_factory),
        daemon=True,
    )
    thread.start()


def _proxy_connection(
    client_socket: socket.socket,
    upstream_factory: Callable[[], socket.socket],
) -> None:
    with contextlib.closing(client_socket):
        client_socket.settimeout(_SOCKET_IO_TIMEOUT_S)
        try:
            upstream_socket = upstream_factory()
        except OSError:
            return
        with contextlib.closing(upstream_socket):
            upstream_socket.settimeout(_SOCKET_IO_TIMEOUT_S)
            _pump_bidirectional(client_socket, upstream_socket)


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
    stop_event = threading.Event()
    threads = [
        threading.Thread(target=_pipe_socket, args=(left, right, stop_event), daemon=True),
        threading.Thread(target=_pipe_socket, args=(right, left, stop_event), daemon=True),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()


def _pipe_socket(source: socket.socket, target: socket.socket, stop_event: threading.Event) -> None:
    try:
        while not stop_event.is_set():
            try:
                data = source.recv(65536)
            except socket.timeout:
                break
            if not data:
                break
            target.sendall(data)
    except OSError:
        pass
    finally:
        stop_event.set()
        with contextlib.suppress(OSError):
            source.shutdown(socket.SHUT_RD)
        with contextlib.suppress(OSError):
            target.shutdown(socket.SHUT_WR)


if __name__ == "__main__":
    raise SystemExit(main())
