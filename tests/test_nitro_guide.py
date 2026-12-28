"""docs/NITRO_DEPLOYMENT.md followed step by step: build, approve, deploy to a new parent, start the enclave,
then use it from the web app and buy something through Apple. See nitro_release_sim.py for the stand-ins."""

from __future__ import annotations

import base64
import datetime
import http.server
import json
import os
import pwd
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import jwt
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509 import ocsp
from cryptography.x509.oid import AuthorityInformationAccessOID, NameOID

import nitro_release_sim as sim
from scripts.nitro import http_connect_proxy
from scripts.nitro.secret_bundle import SecretBundleError, validate_release_settings

needs_tools = pytest.mark.skipif(bool(sim.missing_tools()), reason=f"needs {', '.join(sim.missing_tools())}")


class Apple:
    """A certificate chain like Apple's, a signed purchase, and Apple's revocation server."""

    def __init__(self) -> None:
        self.keys = {name: ec.generate_private_key(ec.SECP256R1()) for name in ("root", "intermediate", "leaf")}
        self.certificates = {}
        for name, issuer, marker in (("root", "root", None), ("intermediate", "root", "2.1"), ("leaf", "intermediate", "11.1")):
            self.certificates[name] = self._certificate(name, issuer, marker)

    def _certificate(self, name: str, issuer: str, marker: str | None) -> x509.Certificate:
        def subject(value: str) -> x509.Name:
            return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"Test {value}")])

        now, authority = datetime.datetime.now(datetime.timezone.utc), name != "leaf"
        builder = (
            x509.CertificateBuilder().subject_name(subject(name)).issuer_name(subject(issuer))
            .public_key(self.keys[name].public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=365))
            .add_extension(x509.BasicConstraints(ca=authority, path_length=None), True)
            .add_extension(x509.KeyUsage(not authority, False, False, False, False, authority, authority, False, False), True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(self.keys[name].public_key()), False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(self.keys[issuer].public_key()), False)
            .add_extension(x509.AuthorityInformationAccess([x509.AccessDescription(
                AuthorityInformationAccessOID.OCSP, x509.UniformResourceIdentifier("http://ocsp.apple.com/ocsp03-test"))]), False)
        )
        if marker:
            oid = x509.ObjectIdentifier(f"1.2.840.113635.100.6.{marker}")
            builder = builder.add_extension(x509.UnrecognizedExtension(oid, b"\x05\x00"), False)
        return builder.sign(self.keys[issuer], hashes.SHA256())

    def der(self, name: str) -> bytes:
        return self.certificates[name].public_bytes(serialization.Encoding.DER)

    def purchase(self) -> str:
        now = int(time.time() * 1000)
        return jwt.encode(
            {"originalTransactionId": "1", "transactionId": "1", "bundleId": "com.example.app", "productId": "pryv.pro",
             "purchaseDate": now, "originalPurchaseDate": now, "expiresDate": now + 86_400_000, "signedDate": now,
             "type": "Auto-Renewable Subscription", "inAppOwnershipType": "PURCHASED", "environment": "Production"},
            self.keys["leaf"], algorithm="ES256",
            headers={"x5c": [base64.b64encode(self.der(name)).decode() for name in ("leaf", "intermediate", "root")]},
        )

    def revocation_answer(self, question: bytes) -> bytes:
        serial = ocsp.load_der_ocsp_request(question).serial_number
        name, issuer = next((name, issuer) for name, issuer in (("leaf", "intermediate"), ("intermediate", "root"))
                            if self.certificates[name].serial_number == serial)
        now = datetime.datetime.now(datetime.timezone.utc)
        return (
            ocsp.OCSPResponseBuilder()
            .add_response(self.certificates[name], self.certificates[issuer], hashes.SHA256(), ocsp.OCSPCertStatus.GOOD,
                          now, now + datetime.timedelta(hours=1), None, None)
            .responder_id(ocsp.OCSPResponderEncoding.HASH, self.certificates[issuer])
            .sign(self.keys[issuer], hashes.SHA256()).public_bytes(serialization.Encoding.DER)
        )


def _serve_revocations(apple: Apple) -> http.server.ThreadingHTTPServer:
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            answer = apple.revocation_answer(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(200 if self.path == "/ocsp03-test" else 404)
            self.end_headers()
            self.wfile.write(answer)

        def log_message(self, *_args) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.fixture(scope="module")
def apple() -> Apple:
    return Apple()


@pytest.fixture(scope="module")
def release(tmp_path_factory, apple) -> sim.Release:
    release = sim.Release(tmp_path_factory.mktemp("nitro"), apple_root=apple.der("root"))
    release.build()
    release.approve_and_deploy()
    return release


@needs_tools
def test_the_guide_leads_from_a_clean_commit_to_a_running_parent(release):
    installed = release.state / "parent/opt/pryv-tee/current"
    assert (installed / "artifacts/release-manifest.mldsa.sig").is_file()
    assert "memory_mib: 10240" in (release.state / "parent/etc/nitro_enclaves/allocator.yaml").read_text()
    calls = release.calls().splitlines()
    assert "systemctl start pryv-enclave.service" in calls
    assert calls.index("systemctl start pryv-enclave.service") < calls.index("systemctl enable --now haproxy.service")


@needs_tools
def test_the_builder_takes_no_other_kernel(release):
    kernel = release.state / "input/enclaves-blobs/build-X64/x86_64/bzImage"
    reviewed = kernel.read_bytes()
    kernel.write_bytes(b"the one that comes with the Nitro CLI")
    try:
        with pytest.raises(AssertionError, match="NITRO_CLI_BLOBS must hold the files of deployment/nitro/enclave-kernel.sha256"):
            release.build()
    finally:
        kernel.write_bytes(reviewed)


@needs_tools
def test_the_operator_stops_before_the_nitro_cli_would_refuse_the_enclave(release, monkeypatch):
    monkeypatch.setattr(release, "environment", {"ENCLAVE_MEMORY_MIB": "3"})
    with pytest.raises(AssertionError, match="ENCLAVE_MEMORY_MIB must be at least 4 for this image"):
        release.approve_and_deploy()


@needs_tools
def test_the_enclave_built_from_the_guide_serves_the_web_app_and_apple_purchases(release, apple, monkeypatch):
    revocations, targets = _serve_revocations(apple), []

    def connect(host, port):
        targets.append((host, port))
        if (host, port) != ("ocsp.apple.com", 80):
            raise OSError("no other host in this test")
        return socket.create_connection(revocations.server_address)

    monkeypatch.setattr(http_connect_proxy, "connect_public_target", connect)
    parent = socket.create_server(("127.0.0.1", 0))

    def egress_proxy() -> None:  # http_connect_proxy.main() on the parent
        while True:
            try:
                client, address = parent.accept()
            except OSError:
                return
            threading.Thread(target=http_connect_proxy.handle_client, args=(client, address, {80, 443}), daemon=True).start()

    threading.Thread(target=egress_proxy, daemon=True).start()
    (release.state / "purchase.jws").write_text(apple.purchase())
    with socket.create_server(("127.0.0.1", 0)) as free:
        port = free.getsockname()[1]
    tests = Path(__file__).parent
    enclave = subprocess.Popen(
        [sys.executable, tests / "nitro_enclave_sim.py", release.state, tests / "nitro_enclave_questions.py", str(port),
         str(parent.getsockname()[1])],
        env={name: os.environ[name] for name in ("PATH", "HOME", "TMPDIR", "LANG") if name in os.environ}
        | {"PYTHONDONTWRITEBYTECODE": "1"},
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True,
    )
    try:
        output, _ = enclave.communicate(timeout=240)
    finally:
        if enclave.poll() is None:
            os.killpg(enclave.pid, signal.SIGKILL)
        parent.close()
        revocations.shutdown()
    log = (release.state / "app.log").read_text(errors="replace")[-3000:]
    answers = {}
    for line in output.splitlines():
        if line.startswith("{"):
            answers |= json.loads(line)
    assert "health" in answers, f"the app did not start: {output}\n{log}"

    assert answers["stopped"] == 0
    assert (release.state / "tmp-nitro").stat().st_mode & 0o777 == 0o700  # /tmp/nitro
    assert answers["health"]["status"] == 200 and answers["health"]["tls"] == "TLSv1.3"
    assert json.loads(answers["health"]["body"]) == {
        "mediaDisabled": False, "spacyModel": True, "pictureModels": True, "textRedaction": True, "textDetector": "rules",
        "mediaIsolated": False,  # this machine lacks the image's media users; see media_isolation.py
    }
    # The web app's address, not the visitor's own computer.
    assert answers["payment page"] == "https://www.example.com/account"
    assert answers["redirect"] == {"https://www.example.com/account": True, "https://evil.example/": False}
    assert answers["site"]["origin"] == "https://www.example.com" and answers["stranger"]["origin"] is None
    # A production purchase is checked against the measured roots and with Apple's revocation server.
    assert answers["purchase"] == {"status": "active", "online": True}, log
    assert answers["roots"].endswith("/deployment/nitro/release/apple-root-certs")
    assert targets.count(("ocsp.apple.com", 80)) == 2


@pytest.mark.skipif(sys.platform != "linux" or os.geteuid() != 0, reason="needs root on Linux")
def test_kmstool_alone_runs_as_root_and_only_until_the_secrets_are_there(tmp_path):
    (tmp_path / "nsm").touch()
    program = """
import os, subprocess, sys
from scripts.nitro import enclave_bootstrap as bootstrap

def child(**options):  # its real, effective and saved user id
    command = [sys.executable, "-c", "import os; print(*os.getresuid())"]
    return subprocess.run(command, capture_output=True, text=True, check=True, **options).stdout.strip()

bootstrap.NSM_DEVICE = sys.argv[1]
bootstrap.maybe_drop_privileges()
print(child())
print(child(preexec_fn=bootstrap.become_root))
bootstrap.give_up_root()
print(*os.getresuid())
try:
    child(preexec_fn=bootstrap.become_root)
except subprocess.SubprocessError:
    print("refused")
"""
    environment = {"PATH": os.environ["PATH"], "PYTHONPATH": str(sim.ROOT), "NITRO_APP_USER": "nobody"}
    answer = subprocess.check_output([sys.executable, "-c", program, tmp_path / "nsm"], env=environment, text=True)
    nobody = " ".join([str(pwd.getpwnam("nobody").pw_uid)] * 3)
    assert answer.splitlines() == [nobody, "0 0 0", nobody, "refused"]


SETTINGS = {
    "PUBLIC_WEB_APP_URL": "https://www.example.com",
    "PRYV_ALLOWED_REDIRECT_ORIGINS": "https://www.example.com, https://example.com",
    "PRYV_ALLOWED_CORS_ORIGINS": "https://www.example.com",
}


def test_the_builder_accepts_a_web_app_without_apple():
    assert validate_release_settings(SETTINGS) == SETTINGS


@pytest.mark.parametrize(
    "change",
    [
        {"PUBLIC_WEB_APP_URL": ""},
        {"PRYV_ALLOWED_REDIRECT_ORIGINS": ""},
        {"PRYV_ALLOWED_CORS_ORIGINS": ""},
        {"PRYV_ALLOWED_REDIRECT_ORIGINS": "https://example.com"},  # the pages after a purchase would be refused
        {"PRYV_ALLOWED_CORS_ORIGINS": "www.example.com"},  # the app would ignore these three
        {"PRYV_ALLOWED_CORS_ORIGINS": "https://www.example.com/chat"},
        {"PRYV_ALLOWED_CORS_ORIGINS": "http://www.example.com"},
        {"APPLE_IAP_ENABLED": "true", "APPLE_ISSUER_ID": "i", "APPLE_KEY_ID": "k", "APPLE_BUNDLE_ID": "b"},
    ],
)
def test_the_builder_refuses_settings_that_would_only_fail_after_the_cutover(change):
    with pytest.raises(SecretBundleError):
        validate_release_settings(SETTINGS | change)


@needs_tools
def test_nym_release_stages_only_checkpoint_files(tmp_path, apple):
    release = sim.Release(tmp_path, apple_root=apple.der("root"))
    checkpoint = tmp_path / "checkpoint"
    checkpoint.mkdir()
    names = {"model_q4.onnx", "model_q4.onnx_data", "tokenizer.json"}
    for name in names | {"training.txt"}:
        (checkpoint / name).write_text(name)
    release.environment = {"NYM_MODEL_PATH": str(checkpoint)}
    release.build(settings={})
    directory = release.state / "image/app/deployment/nitro/release"
    settings = json.loads((directory / "enclave-runtime.json").read_text())["env"]
    assert settings["PII_LOCAL_MODEL"] == "/app/deployment/nitro/release/nym-ft4-q4"
    assert {p.name for p in (directory / "nym-ft4-q4").iterdir()} == names
