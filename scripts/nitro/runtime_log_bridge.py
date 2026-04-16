#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import socket
import threading
from datetime import datetime, timezone


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _emit(line: str) -> None:
    print(line, flush=True)


def _log_event(event: str, payload: dict | None = None, *, level: str = "INFO") -> None:
    record = {"ts": _now_iso(), "level": level, "event": event}
    if isinstance(payload, dict) and payload:
        record["payload"] = payload
    _emit(json.dumps(record, ensure_ascii=False, separators=(",", ":")))


def handle_connection(conn: socket.socket) -> None:
    with conn:
        buffer = b""
        while True:
            chunk = conn.recv(65536)
            if not chunk:
                break
            buffer += chunk
            while b"\n" in buffer:
                line, buffer = buffer.split(b"\n", 1)
                text = line.decode("utf-8", errors="replace").strip()
                if text:
                    _emit(text)
        trailing = buffer.decode("utf-8", errors="replace").strip()
        if trailing:
            _emit(trailing)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Bridge enclave runtime logs into the parent journal.")
    parser.add_argument("--listen-port", type=int, required=True)
    return parser


def main() -> int:
    if not hasattr(socket, "AF_VSOCK"):
        raise SystemExit("AF_VSOCK is not available on this runtime.")

    args = build_parser().parse_args()
    bind_addr = (getattr(socket, "VMADDR_CID_ANY", -1), int(args.listen_port))
    _log_event("nitro.runtime_log_bridge.start", {"listen_port": int(args.listen_port)})

    with socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM) as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(bind_addr)
        server.listen()

        while True:
            conn, _addr = server.accept()
            threading.Thread(target=handle_connection, args=(conn,), daemon=True).start()


if __name__ == "__main__":
    raise SystemExit(main())
