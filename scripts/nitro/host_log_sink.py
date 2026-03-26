#!/usr/bin/env python3
from __future__ import annotations

import argparse
import socketserver
import threading
from pathlib import Path


class ThreadingLogSinkServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        *,
        output_path: Path,
        stdout_prefix: str,
    ) -> None:
        self.output_path = output_path
        self.output_path.parent.mkdir(parents=True, exist_ok=True)
        self.stdout_prefix = stdout_prefix
        self._write_lock = threading.Lock()
        self._log_handle = self.output_path.open("a", encoding="utf-8", buffering=1)
        super().__init__(server_address, _LogSinkHandler)

    def emit_line(self, raw_line: bytes) -> None:
        text = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
        if not text:
            return
        with self._write_lock:
            self._log_handle.write(text + "\n")
            print(f"{self.stdout_prefix} {text}", flush=True)

    def server_close(self) -> None:
        try:
            self._log_handle.close()
        finally:
            super().server_close()


class _LogSinkHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        server = self.server
        assert isinstance(server, ThreadingLogSinkServer)
        with self.request.makefile("rb") as stream:
            for raw_line in stream:
                server.emit_line(raw_line)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Accept enclave log lines and mirror them to a host file."
    )
    parser.add_argument("--listen-host", default="127.0.0.1")
    parser.add_argument("--listen-port", type=int, required=True)
    parser.add_argument("--output-path", required=True)
    parser.add_argument("--stdout-prefix", default="[ENCLAVE]")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    output_path = Path(args.output_path).expanduser().resolve()
    with ThreadingLogSinkServer(
        (args.listen_host, args.listen_port),
        output_path=output_path,
        stdout_prefix=args.stdout_prefix,
    ) as server:
        print(
            f"{args.stdout_prefix} log sink listening on {args.listen_host}:{args.listen_port} -> {output_path}",
            flush=True,
        )
        server.serve_forever(poll_interval=0.5)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
