"""Run the real release command against a synthetic WSGI app in an isolated image."""
import base64
import hashlib
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, "/app")
from scripts.nitro.enclave_bootstrap import normalize_app_command
from scripts.nitro.gunicorn_tls import policy_path


def check(profile, directory, cert, key, pin):
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    os.environ.update(
        APP_PORT=str(port),
        NITRO_REQUIRE_ENCLAVE_TLS="1",
        NITRO_TLS_CERT_PATH=str(cert),
        NITRO_TLS_KEY_PATH=str(key),
        NITRO_TLS_PROFILE=profile,
    )
    command = normalize_app_command([
        "gunicorn", "--worker-class", "gthread", "--chdir", str(directory), "smoke:app",
    ])
    with subprocess.Popen(command, env={**os.environ, "OPENSSL_CONF": str(policy_path(profile))}) as server:
        try:
            deadline = time.monotonic() + 15
            while server.poll() is None and time.monotonic() < deadline:
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=1):
                        break
                except ConnectionRefusedError:
                    time.sleep(0.1)
            else:
                raise RuntimeError("Gunicorn failed to start")
            subprocess.run(
                ["/tmp/tlscheck", "-loopback", "-url", f"https://localhost:{port}/health",
                 "-pin", pin, "-profile", profile],
                check=True, timeout=45, env={**os.environ, "SSL_CERT_FILE": str(cert)},
            )
        finally:
            server.terminate()


def main():
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        cert = directory / "test.crt"
        key = directory / "test.key"
        subprocess.run([
            "openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
            "-nodes", "-days", "1", "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
            "-keyout", str(key), "-out", str(cert),
        ], check=True)
        spki = subprocess.check_output(["openssl", "pkey", "-in", str(key), "-pubout", "-outform", "DER"])
        pin = "sha256//" + base64.b64encode(hashlib.sha256(spki).digest()).decode("ascii")
        (directory / "smoke.py").write_text(
            "def app(environ, start_response):\n"
            "    start_response('200 OK', [('Content-Length', '2')])\n"
            "    return [b'OK']\n", encoding="utf-8",
        )
        for profile in ("compatibility", "strict"):
            check(profile, directory, cert, key, pin)


if __name__ == "__main__":
    main()
