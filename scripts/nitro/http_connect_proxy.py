#!/usr/bin/env python3
from __future__ import annotations

import argparse
import contextlib
import logging
import os
import socket
import threading


LOG_LEVEL = logging.getLevelName(os.environ.get("PRYV_EGRESS_PROXY_LOG_LEVEL", "INFO").upper())
logging.basicConfig(level=LOG_LEVEL, format="[%(levelname)s] %(message)s")
LOGGER = logging.getLogger("pryv-egress-proxy")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Minimal HTTP CONNECT proxy for Nitro parent-host egress."
    )
    parser.add_argument("--listen-host", default="127.0.0.1")
    parser.add_argument("--listen-port", type=int, required=True)
    parser.add_argument(
        "--allow-port",
        type=int,
        action="append",
        default=[80, 443],
        help="Allowed upstream port. Repeat the flag to allow more than one port.",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    allowed_ports = set(args.allow_port)

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind((args.listen_host, args.listen_port))
        server.listen()
        LOGGER.info("Listening on %s:%s", args.listen_host, args.listen_port)

        while True:
            client, address = server.accept()
            thread = threading.Thread(
                target=handle_client,
                args=(client, address, allowed_ports),
                daemon=True,
            )
            thread.start()


def handle_client(
    client: socket.socket,
    address: tuple[str, int],
    allowed_ports: set[int],
) -> None:
    with contextlib.closing(client):
        try:
            request_buffer = recv_headers(client)
            if not request_buffer:
                return

            header_text = request_buffer.decode("iso-8859-1")
            lines = header_text.split("\r\n")
            request_line = lines[0]
            method, target, _version = request_line.split(" ", 2)
            if method.upper() != "CONNECT":
                send_error(client, 405, "Only CONNECT is supported")
                return

            host, port = parse_target(target)
            if port not in allowed_ports:
                send_error(client, 403, f"Port {port} is not allowed")
                return

            LOGGER.info("CONNECT %s:%s from %s", host, port, address[0])
            upstream = socket.create_connection((host, port), timeout=10)
        except (OSError, ValueError) as exc:
            LOGGER.warning("Proxy setup failed for %s: %s", address[0], exc)
            send_error(client, 502, "Bad gateway")
            return

        with contextlib.closing(upstream):
            client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            pump_bidirectional(client, upstream)


def recv_headers(client: socket.socket) -> bytes:
    client.settimeout(10)
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = client.recv(65536)
        if not chunk:
            break
        data += chunk
        if len(data) > 1024 * 1024:
            raise ValueError("Request headers are too large")
    return data


def parse_target(target: str) -> tuple[str, int]:
    if ":" not in target:
        return target, 443
    host, port = target.rsplit(":", 1)
    return host, int(port)


def send_error(client: socket.socket, code: int, message: str) -> None:
    payload = (
        f"HTTP/1.1 {code} {message}\r\n"
        f"Content-Length: {len(message)}\r\n"
        "Connection: close\r\n\r\n"
        f"{message}"
    ).encode("utf-8")
    with contextlib.suppress(OSError):
        client.sendall(payload)


def pump_bidirectional(left: socket.socket, right: socket.socket) -> None:
    stop_event = threading.Event()
    threads = [
        threading.Thread(target=pipe_socket, args=(left, right, stop_event), daemon=True),
        threading.Thread(target=pipe_socket, args=(right, left, stop_event), daemon=True),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()


def pipe_socket(source: socket.socket, target: socket.socket, stop_event: threading.Event) -> None:
    try:
        while not stop_event.is_set():
            data = source.recv(65536)
            if not data:
                break
            target.sendall(data)
    except OSError:
        pass
    finally:
        stop_event.set()
        with contextlib.suppress(OSError):
            target.shutdown(socket.SHUT_WR)


if __name__ == "__main__":
    raise SystemExit(main())
