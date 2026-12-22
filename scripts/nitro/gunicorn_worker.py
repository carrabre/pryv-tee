"""gunicorn's thread worker with a time limit for the TLS handshake and a request's headers.

gthread reads both on one of its threads without any limit, so a few hundred connections that send a
single byte would hold every thread. The body has its own limits, in sealed_inference.
"""

from __future__ import annotations

import socket
import threading
import time

from gunicorn.workers.gthread import ThreadWorker

# From a request's first byte. A connection may wait for a thread that long and longer, so it then has at
# least a few seconds for its handshake. Counting from the first byte lets a queue of stalled connections
# drain at once, instead of one timeout after the other.
REQUEST_HEAD_TIMEOUT_S = 15
REQUEST_HEAD_GRACE_S = 3


class DeadlineThreadWorker(ThreadWorker):
    def init_process(self):
        self._reading = {}  # connection -> when its headers are due
        self._reading_lock = threading.Lock()
        threading.Thread(target=self._cut_late_requests, name="request-deadline", daemon=True).start()
        super().init_process()  # returns when the worker stops

    def enqueue_req(self, conn):
        conn.first_byte_at = time.monotonic()
        super().enqueue_req(conn)

    def handle(self, conn):
        with self._reading_lock:
            self._reading[conn] = max(
                conn.first_byte_at + REQUEST_HEAD_TIMEOUT_S, time.monotonic() + REQUEST_HEAD_GRACE_S
            )
        try:
            return super().handle(conn)
        finally:
            self._headers_read(conn)

    def handle_request(self, req, conn):
        self._headers_read(conn)
        return super().handle_request(req, conn)

    def _headers_read(self, conn):
        with self._reading_lock:
            self._reading.pop(conn, None)

    def _cut_late_requests(self):
        while True:
            time.sleep(0.5)
            now = time.monotonic()
            with self._reading_lock:
                late = [conn for conn, due in self._reading.items() if due <= now]
                for conn in late:
                    del self._reading[conn]
                    try:
                        # Ends the read that the thread is blocked in, also inside the TLS handshake.
                        socket.socket.shutdown(conn.sock, socket.SHUT_RDWR)
                    except OSError:
                        pass
