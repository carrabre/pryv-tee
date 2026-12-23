"""The enclave's outgoing connections under the measured TLS profiles, through a CONNECT proxy as in the
enclave. OpenSSL reads its profile when a process starts, so each case runs the real clients in its own
process (`python test_outbound_tls.py`) against servers in this one. The storage tests also run the servers
in that process: only there can one of them refuse classical key exchange."""

from __future__ import annotations

import datetime
import email
import http.server
import io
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
from urllib.parse import parse_qsl, urlsplit

import certifi
import pytest

ROOT = Path(__file__).resolve().parents[1]
CONTENT_CLIENTS = ("OpenAI", "Anthropic", "Gemini", "Pinata uploads", "Pinata gateway", "Picture links")
PINATA_HOSTS = ("api.pinata.cloud", "uploads.pinata.cloud", "gateway.fake")
needs_hybrid_tls = pytest.mark.skipif(ssl.OPENSSL_VERSION_INFO < (3, 5), reason="needs Python with OpenSSL 3.5")


def ask_every_client() -> None:
    """One request from every client; prints which of them the server answered."""
    sys.path.insert(0, str(ROOT))
    import ai_functions
    import pinata
    import requests
    import utils
    from secure_anthropic_client import create_secure_anthropic_client
    from secure_openai_client import create_secure_openai_client

    calls = {
        "OpenAI": lambda: create_secure_openai_client("k").with_options(max_retries=0).models.list(),
        "Anthropic": lambda: create_secure_anthropic_client("k").with_options(max_retries=0).models.list(),
        "Gemini": lambda: ai_functions.ai_httpx.post("https://generativelanguage.googleapis.com/x"),
        "Pinata uploads": lambda: pinata.pinata_httpx.post("https://uploads.pinata.cloud/x"),
        "Pinata gateway": lambda: pinata.pinata_httpx.post("https://gateway.fake/x"),
        "Pinata API": lambda: pinata.pinata_httpx.post("https://api.pinata.cloud/x"),
        "Picture links": lambda: utils._get_image_fetch_client().get("https://api.pinata.cloud/x"),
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
    hosts = ("api.openai.com", "api.anthropic.com", "generativelanguage.googleapis.com", "api.stripe.com", "rpc.example.com",
             *PINATA_HOSTS)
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
    return context  # "hybrid": the groups of this process. In tests OpenSSL's own order, X25519MLKEM768 first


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
    try:
        return set(_run(certificate, profile, HTTPS_PROXY=proxy, HTTP_PROXY=proxy, **environment))
    finally:
        listener.close()


def _run(certificate, profile: str | None, *arguments: str, **environment: str):
    """This file as a program under a TLS profile; returns the JSON of its last line."""
    variables = {name: os.environ[name] for name in ("PATH", "HOME", "TMPDIR") if name in os.environ} | {
        "SSL_CERT_FILE": certificate[0], "REQUESTS_CA_BUNDLE": certificate[0],
        "PYTHON_DOTENV_DISABLED": "1", "PYTHONDONTWRITEBYTECODE": "1", **environment}
    if profile:
        variables |= {"NITRO_TLS_PROFILE": profile, "OPENSSL_CONF": str(ROOT / f"deployment/nitro/tls/{profile}.cnf")}
    result = subprocess.run([sys.executable, __file__, *arguments], env=variables, capture_output=True, text=True, timeout=120)
    if result.returncode:
        raise RuntimeError(result.stderr[-2000:])
    return json.loads(result.stdout.splitlines()[-1])


EVERY_CLIENT = {*CONTENT_CLIENTS, "Pinata API", "Stripe", "Apple and wallet RPC"}


@needs_hybrid_tls
@pytest.mark.parametrize(
    ("profile", "server", "answered"),
    [
        ("strict", "hybrid", EVERY_CLIENT),
        # The default exemption. It is for the storage client: a picture on the same host is content.
        ("strict", "classical", {"Pinata API"}),
        ("strict", "old", set()),
        ("compatibility", "hybrid", EVERY_CLIENT),
        ("compatibility", "classical", EVERY_CLIENT),
        # TLS 1.3 is the minimum outside a strict release too, except for the libraries that use requests and
        # for picture links.
        ("compatibility", "old", {"Apple and wallet RPC", "Picture links"}),
    ],
)
def test_outgoing_connections(certificate, profile, server, answered):
    assert _answered(certificate, server, profile) == answered


@needs_hybrid_tls
@pytest.mark.parametrize(
    ("hosts", "server", "answered"),
    [
        ("", "classical", set()),
        ("api.stripe.com", "classical", {"Stripe"}),
        ("api.pinata.cloud, api.stripe.com", "classical", {"Pinata API", "Stripe"}),
        ("api.pinata.cloud, api.stripe.com", "old", set()),
        ("api.pinata.cloud, api.stripe.com", "hybrid", EVERY_CLIENT),
    ],
)
def test_the_setting_replaces_the_default_and_exempts_nothing_else(certificate, hosts, server, answered):
    assert _answered(certificate, server, "strict", PRYV_CLASSICAL_TLS_HOSTS=hosts) == answered


@needs_hybrid_tls
def test_an_exempt_host_still_needs_a_valid_certificate(certificate):
    public = {"SSL_CERT_FILE": certifi.where(), "REQUESTS_CA_BUNDLE": certifi.where()}  # does not know the test certificate
    assert _answered(certificate, "classical", "strict", **public) == set()


def use_storage(*kinds: str) -> None:
    """Save, load, list and delete a chat through the real pinata.py, with a server in place of each Pinata
    host. Under the strict profile a "hybrid" server refuses classical key exchange, as this process does."""
    sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
    from pinata_fake import FakePinata

    pinata_service, certificate = FakePinata(), (sys.argv[-2], sys.argv[-1])
    contexts = {host: _server(certificate, kind) for host, kind in zip(PINATA_HOSTS, kinds)}
    connections, refused = [], []  # hosts, one entry per attempt
    requests_to = {host: [] for host in PINATA_HOSTS}
    seen_by = {host: b"" for host in PINATA_HOSTS}  # every body in both directions

    class Pinata(http.server.BaseHTTPRequestHandler):
        def _answer(self, response, received: bytes = b"") -> None:
            host, body = self.server.host, response.text.encode()
            requests_to[host].append(f"{self.command} {urlsplit(self.path).path}")
            seen_by[host] += self.path.encode() + received + body
            self.send_response(response.status_code)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            self._answer(pinata_service.get(urlsplit(self.path).path, params=dict(parse_qsl(urlsplit(self.path).query))))

        def do_DELETE(self) -> None:
            self._answer(pinata_service.delete(self.path))

        def do_POST(self) -> None:
            received, kind = self.rfile.read(int(self.headers["Content-Length"])), self.headers["Content-Type"]
            if kind == "application/json":
                self._answer(pinata_service.post(self.path, json=json.loads(received)), received)
                return
            form, files = {}, {}
            for part in email.message_from_bytes(b"Content-Type: " + kind.encode() + b"\r\n\r\n" + received).get_payload():
                name, content = part.get_param("name", header="content-disposition"), part.get_payload(decode=True)
                if part.get_filename():
                    files[name] = (part.get_filename(), io.BytesIO(content), part.get_content_type())
                else:
                    form[name] = content.decode()
            self._answer(pinata_service.post(self.path, data=form, files=files), received)

        def log_message(self, *_args) -> None:
            pass

    def serve(client: socket.socket) -> None:
        with client:
            client.settimeout(10)
            host = client.recv(65536).split()[1].decode().removesuffix(":443")
            connections.append(host)
            client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            try:
                peer = contexts[host].wrap_socket(client, server_side=True)
            except (KeyError, OSError):
                refused.append(host)
                return
            with peer:
                Pinata(peer, None, SimpleNamespace(host=host))

    def accept() -> None:
        while True:
            client, _ = listener.accept()
            threading.Thread(target=serve, args=(client,), daemon=True).start()

    listener = socket.create_server(("127.0.0.1", 0))
    threading.Thread(target=accept, daemon=True).start()
    os.environ["HTTPS_PROXY"] = f"http://127.0.0.1:{listener.getsockname()[1]}"
    connect = socket.create_connection

    def connect_through_proxy(address: tuple[str, int], timeout: float) -> socket.socket:
        connection = connect(listener.getsockname(), timeout)
        connection.sendall(b"CONNECT %s:%d HTTP/1.1\r\n\r\n" % (address[0].encode(), address[1]))
        connection.recv(65536)
        return connection

    def takes_classical(host: str) -> bool:
        context = ssl.create_default_context()
        context.set_ecdh_curve("X25519")
        try:
            with connect_through_proxy((host, 443), 10) as connection, context.wrap_socket(connection, server_hostname=host):
                return True
        except OSError:
            return False

    import ai_functions
    import flask
    import pinata
    from encrypted_chat_fixture_data import clone_encrypted_chat_e2e_fixture
    from models import models
    from scripts.pqtls import check_dependencies
    from utils import snakeize_json

    documents = snakeize_json(clone_encrypted_chat_e2e_fixture()["documents"])
    user, chat, chat_id = "a" * 64, documents["chat"], documents["chat"]["chat_id"]
    steps = {}

    def step(name: str, action) -> None:
        try:
            steps[name] = action()
        except Exception as error:
            steps[name] = getattr(error, "code", type(error).__name__)

    with flask.Flask("storage").app_context():
        pinata.setup_pinata()
        step("save", lambda: pinata.put_encrypted_document_version(user, chat, "legacy", chat_id=chat_id))
        step("save the list", lambda: pinata.put_encrypted_document_version(user, documents["chat_history"], "legacy"))
        step("load", lambda: pinata.get_encrypted_chat_document(user, chat_id, bypass_cache=True)[0] == chat)
        step("list", lambda: [entry["chat_id"] for entry in pinata.get_indexed_encrypted_chat_export(user)["chats"]])
        step("delete", lambda: pinata.delete_chat_v2(user, chat_id))
        step("load again", lambda: pinata.get_encrypted_chat_document(user, chat_id, bypass_cache=True)[0])
    traffic = {"connections": list(connections), "refused": list(refused), "requests": {k: list(v) for k, v in requests_to.items()}}

    check_dependencies.socket = SimpleNamespace(create_connection=connect_through_proxy)
    checked = {host: check_dependencies.key_exchange(host)[0] for host in PINATA_HOSTS}
    classical_hosts = [host for host in PINATA_HOSTS if takes_classical(host)]  # the others are hybrid only
    connections.clear()
    openai_model = next(name for name, model in models.items() if model["provider"] == "openai")
    tokens = ai_functions.count_tokens("How many tokens?", openai_model)
    secrets = [value["ciphertext"].encode() for value in (chat["messages"][0]["content"], chat["pii_parameters"])]
    print(json.dumps({
        "steps": steps, **traffic, "checked": checked, "takes classical": classical_hosts,
        "hosts that saw the chat": [host for host in PINATA_HOSTS if any(secret in seen_by[host] for secret in secrets)],
        "tokens": tokens, "connections for tokens": connections}))


EVERY_STEP = {
    "save": 1, "save the list": 1, "load": True, "list": ["chat-encrypted-e2e-fixture-1234567890"], "delete": 1, "load again": None}
API, UPLOADS, GATEWAY = PINATA_HOSTS


def _use_storage(certificate, *kinds: str, **environment: str) -> dict:
    return _run(certificate, "strict", "storage", *kinds, *certificate, PNT_JWT="jwt", PNT_GATEWAY_HOST=GATEWAY, **environment)


@needs_hybrid_tls
def test_a_strict_release_saves_loads_lists_and_deletes_chats_at_pinata(certificate):
    """The key exchange of Pinata's hosts as measured on 2026-12-22 (scripts/pqtls/check_dependencies.py)."""
    result = _use_storage(certificate, "classical", "hybrid", "hybrid")
    assert result["steps"] == EVERY_STEP
    assert result["takes classical"] == [API]
    assert result["checked"] == {API: "classical", UPLOADS: "hybrid", GATEWAY: "hybrid"}
    # The API is asked for hybrid key exchange first. Its refusal is remembered for the many requests after it.
    assert result["refused"] == [API] and result["connections"].count(API) > 10
    assert result["hosts that saw the chat"] == [UPLOADS, GATEWAY]
    # The tokenizer tables come from a server without hybrid key exchange: no attempt is made.
    assert result["tokens"] == 4 and result["connections for tokens"] == []


@needs_hybrid_tls
@pytest.mark.parametrize("setting", [{}, {"PRYV_CLASSICAL_TLS_HOSTS": ""}])
def test_storage_is_hybrid_throughout_as_soon_as_pinata_is(certificate, setting):
    result = _use_storage(certificate, "hybrid", "hybrid", "hybrid", **setting)
    assert result["steps"] == EVERY_STEP
    assert result["takes classical"] == result["refused"] == []


@needs_hybrid_tls
def test_storage_fails_closed_where_hybrid_key_exchange_is_required(certificate):
    for kinds, setting, failing, classical_host in (
        (("classical", "hybrid", "hybrid"), {"PRYV_CLASSICAL_TLS_HOSTS": ""}, "save", API),
        (("classical", "classical", "hybrid"), {}, "save", UPLOADS),
        (("classical", "hybrid", "classical"), {}, "load", GATEWAY),
    ):
        result = _use_storage(certificate, *kinds, **setting)
        assert result["steps"][failing] == "STORAGE_UNAVAILABLE"
        assert classical_host in result["refused"] and result["requests"][classical_host] == []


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


@pytest.mark.parametrize("hosts", ["api.openai.com", "api.pinata.cloud,uploads.pinata.cloud", "*.stripe.com", "*"])
def test_only_a_host_without_content_can_be_exempt(monkeypatch, hosts):
    import secure_openai_client
    from scripts.nitro import secret_bundle

    assert secret_bundle.CLASSICAL_TLS_CANDIDATES == secure_openai_client.CLASSICAL_TLS_CANDIDATES
    monkeypatch.setenv("PRYV_CLASSICAL_TLS_HOSTS", hosts)
    with pytest.raises(ValueError, match="only api.pinata.cloud, api.stripe.com"):
        secure_openai_client.SecureHTTPXClient()
    site = dict.fromkeys(("PUBLIC_WEB_APP_URL", "PRYV_ALLOWED_REDIRECT_ORIGINS", "PRYV_ALLOWED_CORS_ORIGINS"), "https://example.com")
    with pytest.raises(secret_bundle.SecretBundleError, match="only api.pinata.cloud, api.stripe.com"):
        secret_bundle.validate_release_settings(site | {"PRYV_CLASSICAL_TLS_HOSTS": hosts})
    for allowed in ("", "api.pinata.cloud", "api.stripe.com", "api.pinata.cloud, api.stripe.com"):
        assert secret_bundle.validate_release_settings(site | {"PRYV_CLASSICAL_TLS_HOSTS": allowed})


def test_the_exempt_connections_reach_one_host():
    import httpx
    from secure_openai_client import EgressNotAllowed, ExemptHostTransport

    transport = ExemptHostTransport("api.pinata.cloud", proxy="http://127.0.0.1:9")
    with pytest.raises(httpx.ConnectError):  # allowed, but nothing listens there
        transport.handle_request(httpx.Request("GET", "https://api.pinata.cloud/v3"))
    for host in ("uploads.pinata.cloud", "gateway.fake", "api.openai.com"):
        with pytest.raises(EgressNotAllowed):
            transport.handle_request(httpx.Request("POST", f"https://{host}/v3"))


@pytest.mark.parametrize(
    ("servers", "settings", "status", "message"),
    [
        ({}, {}, 0, ""),
        ({"api.pinata.cloud": "hybrid"}, {}, 0, "No exemption needed any more: api.pinata.cloud"),
        ({}, {"PRYV_CLASSICAL_TLS_HOSTS": ""}, 1, "Out of reach for a strict release: api.pinata.cloud."),
        ({"uploads.pinata.cloud": "classical"}, {}, 1, "Out of reach for a strict release: uploads.pinata.cloud."),
        ({"rpc.example.com": "classical"}, {}, 1, "Out of reach for a strict release: rpc.example.com."),
        ({"gateway.example.com": "none"}, {}, 1, "Out of reach for a strict release: gateway.example.com."),
    ],
)
def test_the_check_before_a_release(monkeypatch, tmp_path, capsys, servers, settings, status, message):
    from scripts.pqtls import check_dependencies

    (tmp_path / "settings.json").write_text(json.dumps({"RPC_URL": "https://rpc.example.com/v3/secret-key", **settings}))
    monkeypatch.setenv("ENCLAVE_SETTINGS_FILE", str(tmp_path / "settings.json"))
    monkeypatch.setenv("PNT_GATEWAY_HOST", "gateway.example.com")
    monkeypatch.setattr(check_dependencies.ssl, "OPENSSL_VERSION_INFO", (3, 5, 0, 6, 0))
    measured = {"api.pinata.cloud": "classical", "openaipublic.blob.core.windows.net": "classical"} | servers
    monkeypatch.setattr(check_dependencies, "key_exchange", lambda host: (measured.get(host, "hybrid"), "reset"))
    assert check_dependencies.main([]) == status
    printed = capsys.readouterr().out
    assert message in printed and "secret-key" not in printed


def test_the_gate_the_check_and_the_guide_name_every_server_the_enclave_uses(monkeypatch):
    import inspect

    import pinata
    import secure_openai_client
    import utils
    from appstoreserverlibrary import api_client
    from models import PROVIDER_BASE_URLS
    from scripts.nitro import enclave_bootstrap, outgoing
    from scripts.pqtls import check_dependencies

    for name in ("PNT_GATEWAY_HOST", "NEXT_PUBLIC_PINATA_GATEWAY", "PINATA_GATEWAY_HOST", "RPC_URL"):
        monkeypatch.delenv(name, raising=False)
    addresses = (*PROVIDER_BASE_URLS, pinata.PNT_BASE_URL, pinata.PNT_UPLOADS_BASE_URL, pinata.STRIPE_API_BASE)
    used = {urlsplit(address).hostname for address in addresses} | utils._image_allowlist_hosts()
    used |= set(re.findall(r'"https://(api\.storekit[a-z.-]*)"', inspect.getsource(api_client)))
    assert used == set(outgoing.HOSTS)
    monkeypatch.setenv("PNT_GATEWAY_HOST", "Gateway.example.com")
    monkeypatch.setenv("RPC_URL", "https://rpc.example.com/v3/secret-key")
    [egress] = [spec.command for spec in enclave_bootstrap.build_forwarder_specs() if spec.name.startswith("tcp-egress")]
    assert {part for part in egress if part.startswith("--only")} == {
        f"--only={server}" for server in (*(f"{host}:443" for host in used), "gateway.example.com:443", "rpc.example.com:443", "ocsp.apple.com:80")}
    guide = (ROOT / "docs/NITRO_DEPLOYMENT.md").read_text()
    assert all(f"`{host}`" in guide for host in used | set(check_dependencies.OPTIONAL_HOSTS))
    assert check_dependencies.DEFAULT_CLASSICAL_TLS_HOSTS == secure_openai_client.DEFAULT_CLASSICAL_TLS_HOSTS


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
    use_storage(*sys.argv[2:-2]) if sys.argv[1:2] == ["storage"] else ask_every_client()
