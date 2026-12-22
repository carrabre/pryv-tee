"""The enclave's outgoing connections under the measured TLS profiles, through a CONNECT proxy as in the
enclave. OpenSSL reads its profile when a process starts, so each case runs the real clients in its own
process (`python test_outbound_tls.py`) against servers in this one."""

from __future__ import annotations

import datetime
import ipaddress
import json
import os
import re
import socket
import ssl
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
CONTENT_CLIENTS = ("OpenAI", "Anthropic", "Gemini", "Pinata")
needs_hybrid_tls = pytest.mark.skipif(ssl.OPENSSL_VERSION_INFO < (3, 5), reason="needs Python with OpenSSL 3.5")


def ask_every_client() -> None:
    """One request from every client; prints which of them the server answered."""
    sys.path.insert(0, str(ROOT))
    import ai_functions
    import pinata
    import requests
    from secure_anthropic_client import create_secure_anthropic_client
    from secure_openai_client import create_secure_openai_client

    calls = {
        "OpenAI": lambda: create_secure_openai_client("k").with_options(max_retries=0).models.list(),
        "Anthropic": lambda: create_secure_anthropic_client("k").with_options(max_retries=0).models.list(),
        "Gemini": lambda: ai_functions.ai_httpx.post("https://generativelanguage.googleapis.com/x"),
        "Pinata": lambda: pinata.pinata_httpx.post("https://api.pinata.cloud/x"),
        "Stripe": lambda: pinata.stripe_httpx.post(f"{pinata.STRIPE_API_BASE}/x"),
        "Apple and wallet RPC": lambda: requests.get("https://rpc.example.com/x", timeout=5),
    }
    answered = []
    for name, call in calls.items():
        try:
            call()
            answered.append(name)
        except Exception as error:
            print(name, repr(error), file=sys.stderr)
    print(json.dumps(answered))


@pytest.fixture(scope="module")
def certificate(tmp_path_factory) -> tuple[str, str]:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key, now = rsa.generate_private_key(65537, 2048), datetime.datetime.now(datetime.timezone.utc)
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "test")])
    hosts = ("api.openai.com", "api.anthropic.com", "generativelanguage.googleapis.com", "api.pinata.cloud", "api.stripe.com",
             "rpc.example.com")
    certificate = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(1)
        .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=2))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
        .add_extension(x509.SubjectAlternativeName([*map(x509.DNSName, hosts), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)
        .sign(key, hashes.SHA256())
    )
    directory = tmp_path_factory.mktemp("tls")
    (directory / "cert.pem").write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    (directory / "key.pem").write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    subprocess.run(["openssl", "genpkey", "-genparam", "-algorithm", "DH", "-pkeyopt", "group:ffdhe2048",
                    "-out", directory / "dh.pem"], check=True, capture_output=True)
    return str(directory / "cert.pem"), str(directory / "key.pem")


def _server(certificate: tuple[str, str], kind: str) -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(*certificate)
    if kind == "classical":  # TLS 1.3 and 1.2 with X25519
        context.set_ecdh_curve("X25519")
    elif kind == "old":  # TLS 1.2 with the two key exchanges that need no group: DHE and static RSA
        context.maximum_version = ssl.TLSVersion.TLSv1_2
        context.load_dh_params(Path(certificate[0]).with_name("dh.pem"))
        context.set_ciphers("DHE-RSA-AES256-GCM-SHA384:AES256-GCM-SHA384")
    return context  # "hybrid": OpenSSL's own order, X25519MLKEM768 first


def _answered(certificate, kind: str, profile: str | None, **environment: str) -> set[str]:
    context = _server(certificate, kind)
    listener = socket.create_server(("127.0.0.1", 0))

    def serve(client: socket.socket) -> None:
        with client:
            client.settimeout(10)
            try:
                client.recv(65536)  # CONNECT host:443
                client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                with context.wrap_socket(client, server_side=True) as peer:
                    peer.recv(65536)
                    body = b'{"object":"list","data":[],"has_more":false,"first_id":null,"last_id":null}'
                    peer.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\n"
                                 b"Content-Length: %d\r\n\r\n%s" % (len(body), body))
            except OSError:
                pass

    def accept() -> None:
        while True:
            try:
                client, _ = listener.accept()
            except OSError:
                return
            threading.Thread(target=serve, args=(client,), daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()
    proxy = f"http://127.0.0.1:{listener.getsockname()[1]}"
    variables = {name: os.environ[name] for name in ("PATH", "HOME", "TMPDIR") if name in os.environ} | {
        "HTTPS_PROXY": proxy, "HTTP_PROXY": proxy, "SSL_CERT_FILE": certificate[0], "REQUESTS_CA_BUNDLE": certificate[0],
        "PYTHON_DOTENV_DISABLED": "1", "PYTHONDONTWRITEBYTECODE": "1", **environment}
    if profile:
        variables |= {"NITRO_TLS_PROFILE": profile, "OPENSSL_CONF": str(ROOT / f"deployment/nitro/tls/{profile}.cnf")}
    try:
        result = subprocess.run([sys.executable, __file__], env=variables, capture_output=True, text=True, timeout=120)
    finally:
        listener.close()
    if result.returncode:
        raise RuntimeError(result.stderr[-2000:])
    return set(json.loads(result.stdout.splitlines()[-1]))


EVERY_CLIENT = {*CONTENT_CLIENTS, "Stripe", "Apple and wallet RPC"}


@needs_hybrid_tls
@pytest.mark.parametrize(
    ("profile", "server", "answered"),
    [
        ("strict", "hybrid", EVERY_CLIENT),
        ("strict", "classical", set()),
        ("strict", "old", set()),
        ("compatibility", "hybrid", EVERY_CLIENT),
        ("compatibility", "classical", EVERY_CLIENT),
        # TLS 1.3 is the minimum outside a strict release too, except for the libraries that use requests.
        ("compatibility", "old", {"Apple and wallet RPC"}),
    ],
)
def test_outgoing_connections(certificate, profile, server, answered):
    assert _answered(certificate, server, profile) == answered


@needs_hybrid_tls
def test_the_exception_reaches_a_classical_stripe_and_nothing_else(certificate):
    exception = {"PRYV_CLASSICAL_TLS_HOSTS": "api.stripe.com"}
    assert _answered(certificate, "classical", "strict", **exception) == {"Stripe"}
    assert _answered(certificate, "old", "strict", **exception) == set()
    assert _answered(certificate, "hybrid", "strict", **exception) == EVERY_CLIENT


@needs_hybrid_tls
def test_an_old_server_can_be_allowed_but_never_in_a_strict_release(certificate):
    old = {"PRYV_OUTBOUND_MIN_TLS_VERSION": "TLSv1.2"}
    assert _answered(certificate, "old", None, **old) == EVERY_CLIENT
    assert _answered(certificate, "old", "strict", **old) == set()


@needs_hybrid_tls
@pytest.mark.parametrize("profile", ["strict", "compatibility"])
def test_the_first_message_already_carries_the_hybrid_key(profile):
    """A server that supports both kinds and gets only a classical key uses that one."""
    program = """import ssl
hello = ssl.MemoryBIO()
try: ssl.create_default_context().wrap_bio(ssl.MemoryBIO(), hello, server_hostname="example.com").do_handshake()
except ssl.SSLWantReadError: print(len(hello.read()))"""
    result = subprocess.run([sys.executable, "-c", program], capture_output=True, text=True, check=True, env={
        "PATH": os.environ["PATH"], "OPENSSL_CONF": str(ROOT / f"deployment/nitro/tls/{profile}.cnf")})
    assert int(result.stdout) > 1216  # the size of an X25519MLKEM768 key share


@pytest.mark.parametrize("dockerfile", ["Dockerfile", "Dockerfile.nitro"])
def test_the_images_are_not_built_on_an_openssl_without_the_fix_for_cve_2026_2673(dockerfile):
    [check] = re.findall(r'^RUN python -c "import ssl, sys; sys.exit\((.*)\)"$', (ROOT / dockerfile).read_text(), re.M)
    # As Python reports OpenSSL 3.0.20, 3.5.5, 3.5.6 and 3.6.2.
    versions = [(3, 0, 0, 20, 0), (3, 5, 0, 5, 0), (3, 5, 0, 6, 0), (3, 6, 0, 2, 0)]
    refused = [eval(check, {"ssl": SimpleNamespace(OPENSSL_VERSION_INFO=version)}) for version in versions]
    assert refused == [True, True, False, False]


@pytest.mark.parametrize("hosts", ["api.openai.com", "api.stripe.com,api.pinata.cloud", "*.stripe.com", "*"])
def test_only_a_host_without_content_can_be_exempt(monkeypatch, hosts):
    import secure_openai_client
    from scripts.nitro.secret_bundle import SecretBundleError, validate_release_settings

    monkeypatch.setenv("PRYV_CLASSICAL_TLS_HOSTS", hosts)
    with pytest.raises(ValueError, match="api.stripe.com"):
        secure_openai_client.outbound_ssl_context("api.stripe.com")
    site = dict.fromkeys(("PUBLIC_WEB_APP_URL", "PRYV_ALLOWED_REDIRECT_ORIGINS", "PRYV_ALLOWED_CORS_ORIGINS"), "https://example.com")
    with pytest.raises(SecretBundleError, match="api.stripe.com"):
        validate_release_settings(site | {"PRYV_CLASSICAL_TLS_HOSTS": hosts})
    assert validate_release_settings(site | {"PRYV_CLASSICAL_TLS_HOSTS": "api.stripe.com"})


def test_the_stripe_clients_reach_only_stripe():
    import pinata
    from secure_openai_client import EgressNotAllowed

    assert pinata.STRIPE_API_BASE == "https://api.stripe.com/v1"
    client = pinata._build_stripe_httpx("sk_test")
    with pytest.raises(EgressNotAllowed):
        client.post("https://api.openai.com/v1/chat/completions")


def test_certificate_checks_cannot_be_switched_off():
    from secure_anthropic_client import SecureAnthropicHTTPXClient
    from secure_openai_client import SecureHTTPXClient

    for client in (SecureHTTPXClient, SecureAnthropicHTTPXClient):
        with pytest.raises(ValueError, match="cannot be switched off"):
            client(verify=False)


if __name__ == "__main__":
    ask_every_client()
