#!/usr/bin/env python3
from __future__ import annotations

import argparse
import contextlib
import ipaddress
import socket
import threading

# Everything the enclave sends is TLS through CONNECT, except the question whether Apple revoked the
# certificate of a purchase (OCSP). Apple takes it over plain HTTP only and signs the answer.
APPLE_OCSP_HOST = "ocsp.apple.com"
APPLE_OCSP_URL = f"http://{APPLE_OCSP_HOST}/"


def _log(event: str, payload: dict | None = None, *, level: str = "INFO") -> None:
    return None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Minimal HTTP CONNECT proxy for Nitro parent-host egress, and Apple's plain OCSP."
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
    _log(
        "nitro.http_connect_proxy.start",
        {
            "listen_host": args.listen_host,
            "listen_port": args.listen_port,
            "allowed_ports": sorted(allowed_ports),
        },
    )

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind((args.listen_host, args.listen_port))
        server.listen()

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
    client_ref = f"{address[0]}:{address[1]}"
    method = None
    host = None
    port = None
    with contextlib.closing(client):
        try:
            request_buffer = recv_headers(client)
            if not request_buffer:
                return

            header_text = request_buffer.decode("iso-8859-1")
            lines = header_text.split("\r\n")
            request_line = lines[0]
            method, target, _version = request_line.split(" ", 2)
            plain_request = None
            if method.upper() == "CONNECT":
                host, port = parse_target(target)
            elif method.upper() == "POST" and target.startswith(APPLE_OCSP_URL):
                host, port = APPLE_OCSP_HOST, 80
                plain_request = ocsp_request(target, request_buffer)
            else:
                _log(
                    "nitro.http_connect_proxy.reject",
                    {"client": client_ref, "reason": "METHOD_NOT_ALLOWED", "method": method},
                    level="WARNING",
                )
                send_error(client, 405, "Only CONNECT is supported")
                return

            if port not in allowed_ports:
                _log(
                    "nitro.http_connect_proxy.reject",
                    {"client": client_ref, "reason": "PORT_NOT_ALLOWED", "host": host, "port": port},
                    level="WARNING",
                )
                send_error(client, 403, f"Port {port} is not allowed")
                return

            upstream = connect_public_target(host, port)
        except (OSError, ValueError) as exc:
            _log(
                "nitro.http_connect_proxy.error",
                {
                    "client": client_ref,
                    "method": method,
                    "host": host,
                    "port": port,
                    "error": str(exc),
                },
                level="WARNING",
            )
            send_error(client, 502, "Bad gateway")
            return

        with contextlib.closing(upstream):
            restore_blocking_mode(client, upstream)
            if plain_request is None:
                client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            else:
                upstream.sendall(plain_request)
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
    if target.startswith("["):
        closing = target.find("]")
        if closing < 0:
            raise ValueError("Invalid CONNECT target")
        host = target[1:closing]
        suffix = target[closing + 1 :]
        if not suffix:
            return host, 443
        if not suffix.startswith(":"):
            raise ValueError("Invalid CONNECT target")
        port = int(suffix[1:])
    elif ":" in target:
        host, port_text = target.rsplit(":", 1)
        if ":" in host:
            raise ValueError("IPv6 CONNECT targets must be bracketed")
        port = int(port_text)
    else:
        host, port = target, 443
    if not host or not 1 <= port <= 65535:
        raise ValueError("Invalid CONNECT target")
    return host, port


def ocsp_request(target: str, request_buffer: bytes) -> bytes:
    """The request as Apple's server expects it: its own path instead of the full address that a client
    sends to a proxy, and one request per connection."""
    head, separator, body = request_buffer.partition(b"\r\n\r\n")
    if not separator:
        raise ValueError("Incomplete request headers")
    for_the_proxy = (b"connection", b"proxy-connection", b"proxy-authorization", b"keep-alive")
    headers = [line for line in head.split(b"\r\n")[1:] if line.split(b":", 1)[0].strip().lower() not in for_the_proxy]
    path = "/" + target[len(APPLE_OCSP_URL):]
    lines = [f"POST {path} HTTP/1.1".encode("iso-8859-1"), *headers, b"Connection: close"]
    return b"\r\n".join(lines) + b"\r\n\r\n" + body


def connect_public_target(host: str, port: int) -> socket.socket:
    """Connect only to globally routable IPs, using the address we validated."""
    candidate = host.rstrip(".")
    try:
        literal = ipaddress.ip_address(candidate)
    except ValueError:
        if not candidate or ":" in candidate or any(ch.isspace() for ch in candidate):
            raise ValueError("Invalid CONNECT hostname")
        infos = socket.getaddrinfo(candidate, port, type=socket.SOCK_STREAM)
    else:
        infos = [(socket.AF_INET6 if literal.version == 6 else socket.AF_INET, socket.SOCK_STREAM, 0, "", (str(literal), port))]

    addresses: list[tuple[int, str]] = []
    for family, socktype, _proto, _canonname, sockaddr in infos:
        if family not in (socket.AF_INET, socket.AF_INET6) or socktype != socket.SOCK_STREAM:
            continue
        address = ipaddress.ip_address(sockaddr[0])
        if not address.is_global:
            raise ValueError("CONNECT target resolves to a non-public address")
        entry = (family, str(address))
        if entry not in addresses:
            addresses.append(entry)
    if not addresses:
        raise ValueError("CONNECT target has no public address")

    family, address = addresses[0]
    destination = (address, port, 0, 0) if family == socket.AF_INET6 else (address, port)
    upstream = socket.socket(family, socket.SOCK_STREAM)
    try:
        upstream.settimeout(10)
        upstream.connect(destination)
        return upstream
    except Exception:
        upstream.close()
        raise


def send_error(client: socket.socket, code: int, message: str) -> None:
    payload = (
        f"HTTP/1.1 {code} {message}\r\n"
        f"Content-Length: {len(message)}\r\n"
        "Connection: close\r\n\r\n"
        f"{message}"
    ).encode("utf-8")
    with contextlib.suppress(OSError):
        client.sendall(payload)


def restore_blocking_mode(*sockets: socket.socket) -> None:
    for sock in sockets:
        with contextlib.suppress(OSError):
            sock.settimeout(None)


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
