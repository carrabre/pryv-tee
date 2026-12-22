"""What a client without an account can make the server hold: threads, memory and time."""

from __future__ import annotations

import contextlib
import datetime
import http.client
import io
import json
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
import tracemalloc
from pathlib import Path

import pytest

import app as app_module
import sealed_channel as sc
import sealed_inference
from rate_limiter import RateLimiter
from test_sealed_channel import (  # noqa: F401 (some are fixtures)
    attest,
    client,
    env,
    inner_request,
    plain_app,
    post_sealed,
    sealed_app,
    sealed_call,
)

REPO = Path(__file__).resolve().parents[1]
WORKER = "scripts.nitro.gunicorn_worker.DeadlineThreadWorker"


def _certificate(directory: Path) -> list[str]:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.timezone.utc)
    certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                   .serial_number(1).not_valid_before(now - datetime.timedelta(days=1))
                   .not_valid_after(now + datetime.timedelta(days=1)).sign(key, hashes.SHA256()))
    (directory / "cert.pem").write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    (directory / "key.pem").write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return ["--certfile", str(directory / "cert.pem"), "--keyfile", str(directory / "key.pem")]


@contextlib.contextmanager
def _gunicorn(tmp_path: Path, worker_class: str, *options: str):
    """The real server with two threads and a trivial app. Headers are due after two seconds here."""
    (tmp_path / "tiny.py").write_text(
        "import scripts.nitro.gunicorn_worker as worker\n"
        "worker.REQUEST_HEAD_TIMEOUT_S, worker.REQUEST_HEAD_GRACE_S = 2, 0\n"
        "def app(environ, start_response):\n"
        "    start_response('200 OK', [('Content-Length', '2')])\n"
        "    return [b'ok']\n")
    server = subprocess.Popen(
        [sys.executable, "-m", "gunicorn", "--chdir", str(REPO), "--pythonpath", str(tmp_path), "-w", "1", "--threads", "2",
         "--worker-class", worker_class, "--keep-alive", "30", "-b", "127.0.0.1:0", *options, "tiny:app"],
        stderr=subprocess.PIPE, text=True)
    try:
        port = next(int(found.group(1)) for line in server.stderr if (found := re.search(r"127\.0\.0\.1:(\d+)", line)))
        yield port
    finally:
        server.terminate()
        server.stderr.close()
        server.wait(20)


@pytest.mark.parametrize("tls", [False, True])
@pytest.mark.parametrize("worker_class, answered", [("gthread", False), (WORKER, True)])
def test_connections_that_send_one_byte_do_not_hold_the_threads(tmp_path, worker_class, answered, tls):
    context = ssl._create_unverified_context() if tls else None

    def ask(timeout):
        connection = (http.client.HTTPSConnection("127.0.0.1", port, timeout=timeout, context=context) if tls
                      else http.client.HTTPConnection("127.0.0.1", port, timeout=timeout))
        connection.request("GET", "/")
        assert connection.getresponse().read() == b"ok"
        return connection

    with _gunicorn(tmp_path, worker_class, *(_certificate(tmp_path) if tls else [])) as port:
        kept = ask(20)  # also waits for the worker
        stalled = [socket.create_connection(("127.0.0.1", port)) for _ in range(16)]
        for connection in stalled:
            connection.sendall(b"\x16" if tls else b"G")
        time.sleep(0.3)
        if answered:
            ask(12).close()  # after eight timeouts in a row it would be 16 seconds
            # An idle connection is not a late one: it holds no thread.
            time.sleep(2.5)
            kept.request("GET", "/")
            assert kept.getresponse().read() == b"ok"
        else:
            with pytest.raises(OSError):  # the plain thread worker, as a control: no thread is left
                ask(4)
        for connection in (*stalled, kept):
            connection.close()


def test_every_image_runs_the_worker_with_the_deadline():
    from scripts.nitro import enclave_bootstrap

    command = enclave_bootstrap.DEFAULT_APP_COMMAND
    assert command[command.index("--worker-class") + 1] == WORKER
    for name in ("Dockerfile", "Dockerfile.nitro", "docker-compose.yml"):
        text = (REPO / name).read_text(encoding="utf-8")
        assert text.count(WORKER) == 1 and "gthread" not in text, name


# --- The size, speed and shape of a body, on every route.


def _too_many(kind: str, size: int = 1_000_000) -> bytes:
    unit = {"lists": b"[],", "objects": b'{"a":[]},', "numbers": b"1,", "strings": b'"",'}[kind]
    return b"[" + unit * (size // len(unit)) + b"1]"


def _peak(action) -> int:
    tracemalloc.start()
    try:
        action()
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


@pytest.mark.parametrize("path", ["/prompt", "/pii/preview", "/v1/chat/completions", "/chat-history/pin"])
@pytest.mark.parametrize("kind", ["lists", "objects"])
def test_a_body_of_tiny_values_costs_no_more_memory_than_its_text(client, kind, path):
    body = _too_many(kind)
    client.post(path, data=b"{}", content_type="application/json")  # what the route loads once
    peak = _peak(lambda: client.post(path, data=body, content_type="application/json"))
    assert peak < 8 * len(body)  # its copies while it is read; parsed, it would be 25 to 50 times


@pytest.mark.parametrize("kind", ["lists", "objects", "numbers", "strings"])
def test_a_sealed_request_of_tiny_values_is_refused_before_it_is_parsed(client, kind):
    kc = attest(client)[0]
    padding = _too_many(kind).decode()
    request = json.dumps(inner_request("POST", "/prompt"))
    for text in (padding, request[:-1] + f', "x": {padding}}}', request.replace('"headers": [', '"headers": [' + padding[1:-2])):
        head, body, _frames = sealed_call(client, kc, text.encode())
        assert (head["status"], json.loads(body)) == (400, {"code": "SEALED_INVALID_REQUEST"})
    body, _enc, _context = sc.seal_request(kc, padding.encode())
    assert _peak(lambda: post_sealed(client, body).get_data()) < 8 * len(body)


def test_real_documents_and_text_full_of_commas_are_accepted(client):
    loads = client.application.json.loads
    table = {"csvs": [{"content": "1,2,3\n[4],{5}" * 400_000}], "context": 'quote " \\ and ] [ {' * 1000}
    assert loads(json.dumps(table).encode()) == table  # five million commas and brackets, all inside strings
    envelope = {"algorithm": "xchacha20poly1305", "nonce": "n" * 32, "ciphertext": "c" * 30, "aad": "a" * 54}
    item = {"id": "i" * 36, "title": envelope, "createdAt": 1760000000000, "updatedAt": 1760000000000, "isPinned": False,
            "pinnedAt": None, "parentChatId": None, "branchedFromMessageId": None}
    history = json.dumps({"items": [item] * 25_000}).encode()
    assert len(history) > 8 << 20 and len(loads(history)["items"]) == 25_000
    for text in (_too_many("lists"), b'["' + b"," * 1_000_000 + b'", ' + _too_many("objects") + b"]"):
        with pytest.raises(ValueError, match="too many values"):
            loads(text)


def test_deciding_about_a_body_takes_time_in_proportion_to_its_size(client):
    provider = client.application.json
    for body in (b'["' + b"," * 1_000_000 + b'\\"' * 4_000_000, b"," * 1_000_000 + b'"' * 8_000_000, b'"\\' * 4_000_000 + b"," * 2_000_000):
        started = time.monotonic()
        with pytest.raises(ValueError):
            provider.loads(body)
        assert time.monotonic() - started < 5


def test_only_routes_with_attachments_or_documents_take_more_than_a_mebibyte(client):
    routes = {rule.rule for rule in client.application.url_map.iter_rules()}
    assert set(sealed_inference.MAX_BODY_BYTES) <= routes  # a renamed route would lose its limit
    origin = {"Origin": "http://localhost:8743"}

    def send(path, size, **options):
        body = b'{"a":"' + b"x" * (size - 8) + b'"}'
        return client.open(path, method=options.pop("method", "POST"), data=body, content_type="application/json",
                           headers=origin, **options)

    mebibyte = 1 << 20
    for path in ("/chat-history/pin", "/pii/approve", "/apple-iap/notifications", "/stripe/webhook", "/no-such-route"):
        assert send(path, mebibyte).status_code != 413, path
        refused = send(path, mebibyte + 1)
        assert (refused.status_code, refused.get_json()["code"]) == (413, "REQUEST_TOO_LARGE"), path
        assert refused.headers["Access-Control-Allow-Origin"] == origin["Origin"]  # a browser can read why
    # Without a length, the limit applies to what arrives.
    chunked = {"headers": {"Transfer-Encoding": "chunked"}, "environ_overrides": {"wsgi.input_terminated": True}}
    refused = client.post("/pii/approve", input_stream=io.BytesIO(b"x" * (mebibyte + 1)), **chunked)
    assert refused.status_code == 413
    assert client.post("/pii/approve", input_stream=io.BytesIO(b'{"draftId":"d"}'), content_type="application/json", **chunked).status_code == 404  # it looked for the draft
    for path, method, limit in (("/prompt", "POST", None), ("/v2/chat", "PUT", 17), ("/v2/chat-history", "PUT", 9)):
        assert send(path, 3 * mebibyte, method=method).status_code != 413, path
        if limit:
            assert send(path, limit * mebibyte + 1, method=method).status_code == 413, path


def test_a_verified_only_release_does_not_read_attachments_outside_the_sealed_channel(client, monkeypatch):
    monkeypatch.setenv("PRYV_REQUIRE_VERIFIED_INFERENCE", "true")
    stream = io.BytesIO(b"x" * (3 << 20))
    for path in [path for path, limit in sealed_inference.MAX_BODY_BYTES.items() if limit is None]:
        refused = client.post(path, input_stream=stream, content_type="application/json",
                              environ_overrides={"CONTENT_LENGTH": str(3 << 20)})
        assert (refused.status_code, refused.get_json()["code"]) == (403, "VERIFIED_INFERENCE_REQUIRED"), path
    assert stream.tell() == 0


@contextlib.contextmanager
def _upload(app, path: str, length: int, first: bytes):
    """A request whose body comes through a real socket, as in gunicorn. Gives the client's end."""
    listener = socket.create_server(("127.0.0.1", 0))
    peer = socket.create_connection(listener.getsockname())
    conn, _ = listener.accept()
    environ = {"REQUEST_METHOD": "POST", "PATH_INFO": path, "QUERY_STRING": "", "SERVER_NAME": "tee", "SERVER_PORT": "443",
               "SERVER_PROTOCOL": "HTTP/1.1", "wsgi.version": (1, 0), "wsgi.url_scheme": "https",
               "wsgi.input": conn.makefile("rb"), "wsgi.errors": io.StringIO(), "wsgi.multithread": True,
               "wsgi.multiprocess": True, "wsgi.run_once": False, "REMOTE_ADDR": "127.0.0.1",
               "CONTENT_TYPE": sealed_inference.REQUEST_CONTENT_TYPE if path == "/v3/sealed" else "application/json",
               "CONTENT_LENGTH": str(length), "gunicorn.socket": conn}
    threading.Thread(target=peer.sendall, args=(first,), daemon=True).start()
    gives_up = threading.Timer(8, peer.shutdown, (socket.SHUT_RDWR,))  # without a limit, the test would hang
    gives_up.start()

    def answer() -> tuple[int, dict]:
        statuses = []
        body = b"".join(app.wsgi_app(environ, lambda status, headers, *args: statuses.append(int(status[:3]))))
        return statuses[0], json.loads(body)

    try:
        yield answer
    finally:
        gives_up.cancel()
        for sock in (peer, conn, listener):
            sock.close()


ROUTES = [("/v3/sealed", "SEALED_UPLOAD_TOO_SLOW"), ("/prompt", "UPLOAD_TOO_SLOW"), ("/chat-history/pin", "UPLOAD_TOO_SLOW")]


@pytest.mark.parametrize("path, code", ROUTES)
def test_an_upload_that_stalls_is_cut_however_fast_it_began(sealed_app, monkeypatch, path, code):
    monkeypatch.setattr(sealed_inference, "UPLOAD_STALL_S", 0.5, raising=False)
    # 900 KiB at once is enough for the average rate of the next half minute.
    with _upload(sealed_app, path, 1 << 20, b"x" * (900 << 10)) as answer:
        started = time.monotonic()
        status, body = answer()
        assert (status, body["code"]) == (408, code)
        assert time.monotonic() - started < 5


def test_waiting_for_the_server_is_not_the_clients_fault(sealed_app, monkeypatch):
    size = (1 << 20) + (256 << 10)
    monkeypatch.setattr(sealed_inference, "SEALED_UPLOAD_GRACE_S", 0.2)
    monkeypatch.setattr(sealed_inference, "UPLOAD_STALL_S", 0.6, raising=False)
    monkeypatch.setattr(sealed_inference, "SEALED_MIN_UPLOAD_RATE", 1 << 20)
    budget = sealed_inference._BodyBudget(size)
    monkeypatch.setattr(sealed_inference, "_BODY_BUDGET", budget)
    assert budget.take(size, 0)  # held by the uploads of others
    threading.Timer(2, budget.give, (size,)).start()
    with _upload(sealed_app, "/v3/sealed", size, b"x" * size) as answer:
        assert answer() == (400, {"code": "SEALED_MALFORMED"})  # read to its end; it is no sealed request


def test_large_uploads_cannot_crowd_out_small_requests(client, monkeypatch):
    monkeypatch.setattr(sealed_inference, "SEALED_BUSY_WAIT_S", 0.2)
    monkeypatch.setattr(sealed_inference, "_BODY_BUDGET", sealed_inference._BodyBudget(0))  # all of it is taken
    kc = attest(client)[0]  # a POST with 32 bytes
    head, _body, _frames = sealed_call(client, kc, inner_request("POST", "/prompt/cancel", body=b"{}", headers=(("content-type", "application/json"),)))
    assert head["status"] == 400  # it ran: userId is required
    assert client.post("/pii/approve", json={}).status_code == 400
    large = client.post("/prompt", data=b'{"a":"' + b"x" * (2 << 20) + b'"}', content_type="application/json")
    assert (large.status_code, large.get_json()["code"]) == (503, "SERVER_BUSY")


def test_one_client_cannot_use_up_the_attestation_endpoint(env, monkeypatch):
    import nitro_attestation

    monkeypatch.setattr(app_module, "build_rate_limiter", RateLimiter)
    app = app_module.create_app()
    monkeypatch.setenv("NITRO_ENCLAVE_MODE", "1")
    monkeypatch.setenv("NITRO_TLS_PROFILE", "strict")
    release, running = threading.Event(), threading.Semaphore(0)

    def document(_nonce):
        running.release()
        assert release.wait(10)
        return b"document"

    def ask():
        return app.test_client().post(
            "https://localhost/.well-known/pryv-attestation", data=b"n" * 32, content_type="application/octet-stream").status_code

    monkeypatch.setattr(nitro_attestation, "_document", lambda _nonce: b"document")
    assert [ask() for _ in range(100)] == [200] * 100
    # Only the number of calls at the same time is limited, together with the sealed key's.
    monkeypatch.setattr(nitro_attestation, "_document", document)
    monkeypatch.setattr(nitro_attestation, "ATTESTATION_WAIT_S", 0.1, raising=False)
    answers = []
    threads = [threading.Thread(target=lambda: answers.append(ask())) for _ in range(sealed_inference.ATTESTATION_CONCURRENCY)]
    for thread in threads:
        thread.start()
    for _ in threads:
        assert running.acquire(timeout=5)
    assert ask() == 503
    release.set()
    for thread in threads:
        thread.join(10)
    assert answers == [200] * len(threads) and ask() == 200
