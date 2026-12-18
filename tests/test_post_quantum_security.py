from __future__ import annotations

import base64
import copy
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import textwrap
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import httpx
import httpx2
import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric import mldsa, mlkem

import app as app_module
import encrypted_chat as ec
import secure_anthropic_client as sac
import secure_openai_client as soc
from scripts.nitro.secret_envelope import (
    SecretEnvelopeError,
    decrypt_secret_bundle,
    encrypt_secret_bundle,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
STRICT_CNF = REPO_ROOT / "deployment" / "nitro" / "tls" / "strict.cnf"
COMPAT_CNF = REPO_ROOT / "deployment" / "nitro" / "tls" / "compatibility.cnf"


def _generate_localhost_cert(tmp_path: Path) -> tuple[Path, Path]:
    cert_path = tmp_path / "localhost.crt"
    key_path = tmp_path / "localhost.key"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:prime256v1",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=DNS:localhost",
            "-keyout",
            str(key_path),
            "-out",
            str(cert_path),
        ],
        check=True,
        capture_output=True,
    )
    key_path.chmod(0o600)
    return cert_path, key_path


def _reserve_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _run_tls_pair(
    *,
    profile: str,
    cert_path: Path,
    key_path: Path,
    client_min_version: str = "TLSv1.3",
    client_max_version: str = "TLSv1.3",
) -> dict:
    """Spawn a clean Python process with measured OPENSSL_CONF and perform a live TLS handshake."""
    conf_path = STRICT_CNF if profile == "strict" else COMPAT_CNF
    script = textwrap.dedent(
        """
        import json, os, socket, ssl, sys, threading
        from scripts.nitro.gunicorn_tls import ssl_context

        cert_path, key_path = sys.argv[1], sys.argv[2]
        client_min = getattr(ssl.TLSVersion, sys.argv[3])
        client_max = getattr(ssl.TLSVersion, sys.argv[4])

        server_base = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server_base.load_cert_chain(cert_path, key_path)
        server_ctx = ssl_context(None, lambda: server_base)

        srv_sock, cli_sock = socket.socketpair()
        result = {"server_ok": False, "client_ok": False, "num_tickets": server_ctx.num_tickets}

        def run_server():
            try:
                with server_ctx.wrap_socket(srv_sock, server_side=True) as tls_srv:
                    tls_srv.settimeout(5.0)
                    result["server_ok"] = tls_srv.recv(4) == b"ping"
                    if result["server_ok"]:
                        tls_srv.sendall(b"pong")
                    result["server_version"] = tls_srv.version()
                    result["server_cipher"] = tls_srv.cipher()
            except Exception as exc:
                result["server_error"] = f"{type(exc).__name__}: {exc}"
            finally:
                srv_sock.close()

        t = threading.Thread(target=run_server, daemon=True)
        t.start()

        try:
            cli_ctx = ssl.create_default_context(cafile=cert_path)
            cli_ctx.minimum_version = client_min
            cli_ctx.maximum_version = client_max
            with cli_ctx.wrap_socket(cli_sock, server_hostname="localhost") as tls_cli:
                tls_cli.settimeout(5.0)
                tls_cli.sendall(b"ping")
                reply = tls_cli.recv(4)
                result["client_ok"] = reply == b"pong"
                result["version"] = tls_cli.version()
                result["cipher"] = tls_cli.cipher()
                result["session_reused"] = tls_cli.session_reused
        except Exception as exc:
            result["client_error"] = f"{type(exc).__name__}: {exc}"
        finally:
            cli_sock.close()

        t.join(timeout=5.0)
        print(json.dumps(result))
        """
    )

    env = {
        **os.environ,
        "PYTHONPATH": str(REPO_ROOT),
        "NITRO_TLS_PROFILE": profile,
        "OPENSSL_CONF": str(conf_path),
    }

    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            script,
            str(cert_path),
            str(key_path),
            client_min_version,
            client_max_version,
        ],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr} stdout={proc.stdout}"
    return json.loads(proc.stdout.strip())


def _run_openssl_sclient_against_py_server(
    *,
    profile: str,
    cert_path: Path,
    key_path: Path,
    sclient_args: list[str],
) -> tuple[int, str]:
    conf_path = STRICT_CNF if profile == "strict" else COMPAT_CNF
    port = _reserve_port()
    ready_file = cert_path.parent / f"ready-{port}"
    server_code = textwrap.dedent(
        """
        import os, pathlib, socket, ssl, sys
        from scripts.nitro.gunicorn_tls import ssl_context

        port = int(sys.argv[1])
        cert_path, key_path, ready_path = sys.argv[2], sys.argv[3], sys.argv[4]
        base = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        base.load_cert_chain(cert_path, key_path)
        ctx = ssl_context(None, lambda: base)

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind(("127.0.0.1", port))
            srv.listen(2)
            srv.settimeout(10.0)
            pathlib.Path(ready_path).write_text("ready")
            conn, _ = srv.accept()
            with conn:
                try:
                    with ctx.wrap_socket(conn, server_side=True) as tls_conn:
                        tls_conn.recv(16)
                except ssl.SSLError:
                    pass
        """
    )
    server_proc = subprocess.Popen(
        [sys.executable, "-c", server_code, str(port), str(cert_path), str(key_path), str(ready_file)],
        cwd=str(REPO_ROOT),
        env={
            **os.environ,
            "PYTHONPATH": str(REPO_ROOT),
            "NITRO_TLS_PROFILE": profile,
            "OPENSSL_CONF": str(conf_path),
        },
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        while not ready_file.exists():
            if server_proc.poll() is not None:
                out, err = server_proc.communicate()
                raise AssertionError(f"Server exited early: out={out} err={err}")
        cli = subprocess.run(
            [
                "openssl",
                "s_client",
                "-connect",
                f"127.0.0.1:{port}",
                "-servername",
                "localhost",
                "-CAfile",
                str(cert_path),
                "-verify_return_error",
                *sclient_args,
            ],
            input=b"Q\n",
            capture_output=True,
            timeout=10,
        )
        return cli.returncode, (cli.stdout + cli.stderr).decode("utf-8", "replace")
    finally:
        server_proc.wait(timeout=10)


def test_pq_tls_strict_enforces_x25519mlkem768_256bit_and_blocks_downgrades(tmp_path: Path) -> None:
    assert ssl.OPENSSL_VERSION_INFO >= (3, 5)
    cert_path, key_path = _generate_localhost_cert(tmp_path)

    # Strict profile accepts hybrid X25519MLKEM768 + 256-bit TLS 1.3 cipher without session tickets.
    rc, output = _run_openssl_sclient_against_py_server(
        profile="strict",
        cert_path=cert_path,
        key_path=key_path,
        sclient_args=[
            "-tls1_3",
            "-groups",
            "X25519MLKEM768",
            "-ciphersuites",
            "TLS_AES_256_GCM_SHA384:TLS_CHACHA20_POLY1305_SHA256",
        ],
    )
    assert rc == 0, output
    assert "Negotiated TLS1.3 group: X25519MLKEM768" in output
    assert "TLS_AES_256_GCM_SHA384" in output

    # Strict profile also accepts ChaCha20-Poly1305 (256-bit PQ symmetric cipher).
    rc_chacha, output_chacha = _run_openssl_sclient_against_py_server(
        profile="strict",
        cert_path=cert_path,
        key_path=key_path,
        sclient_args=[
            "-tls1_3",
            "-groups",
            "X25519MLKEM768",
            "-ciphersuites",
            "TLS_CHACHA20_POLY1305_SHA256",
        ],
    )
    assert rc_chacha == 0, output_chacha
    assert "TLS_CHACHA20_POLY1305_SHA256" in output_chacha

    # Break attempt 1: Grover-weak 128-bit TLS_AES_128_GCM_SHA256 cipher downgrade MUST fail!
    rc_aes128, output_aes128 = _run_openssl_sclient_against_py_server(
        profile="strict",
        cert_path=cert_path,
        key_path=key_path,
        sclient_args=[
            "-tls1_3",
            "-groups",
            "X25519MLKEM768",
            "-ciphersuites",
            "TLS_AES_128_GCM_SHA256",
        ],
    )
    assert rc_aes128 != 0, f"Strict mode accepted TLS_AES_128_GCM_SHA256: {output_aes128}"

    # Break attempt 2: Classical X25519-only KEM downgrade MUST fail!
    rc_classical, output_classical = _run_openssl_sclient_against_py_server(
        profile="strict",
        cert_path=cert_path,
        key_path=key_path,
        sclient_args=["-tls1_3", "-groups", "X25519"],
    )
    assert rc_classical != 0, f"Strict mode accepted classical X25519: {output_classical}"

    # Break attempt 3: TLS 1.2 downgrade MUST fail!
    tls12 = _run_tls_pair(
        profile="strict",
        cert_path=cert_path,
        key_path=key_path,
        client_min_version="TLSv1_2",
        client_max_version="TLSv1_2",
    )
    assert not tls12["client_ok"]
    assert tls12["num_tickets"] == 0

    # Compatibility profile prefers X25519MLKEM768 + TLS_AES_256_GCM_SHA384 when offered,
    # while allowing classical X25519 / TLS 1.2 clients to connect.
    rc_compat_pq, output_compat_pq = _run_openssl_sclient_against_py_server(
        profile="compatibility",
        cert_path=cert_path,
        key_path=key_path,
        sclient_args=[
            "-tls1_3",
            "-groups",
            "X25519MLKEM768:X25519",
            "-ciphersuites",
            "TLS_AES_128_GCM_SHA256:TLS_AES_256_GCM_SHA384",
        ],
    )
    assert rc_compat_pq == 0, output_compat_pq
    assert "Negotiated TLS1.3 group: X25519MLKEM768" in output_compat_pq
    assert "TLS_AES_256_GCM_SHA384" in output_compat_pq

    rc_compat_legacy, _ = _run_openssl_sclient_against_py_server(
        profile="compatibility",
        cert_path=cert_path,
        key_path=key_path,
        sclient_args=["-tls1_2"],
    )
    assert rc_compat_legacy == 0


def test_outbound_httpx_clients_enforce_tls13_and_block_downgrade(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("NITRO_ENCLAVE_MODE", "1")
    with pytest.raises(ValueError, match="Disabling TLS verification"):
        soc.SecureHTTPXClient(verify=False)
    with pytest.raises(ValueError, match="Disabling TLS verification"):
        sac.SecureAnthropicHTTPXClient(verify=False)

    monkeypatch.delenv("NITRO_ENCLAVE_MODE", raising=False)
    monkeypatch.setenv("PRYV_TLS_MODE", "require")
    with pytest.raises(ValueError, match="Disabling TLS verification"):
        soc.SecureHTTPXClient(verify=False)

    monkeypatch.setenv("PRYV_OUTBOUND_MIN_TLS_VERSION", "TLSv1.0")
    with pytest.raises(ValueError, match="PRYV_OUTBOUND_MIN_TLS_VERSION"):
        soc.build_outbound_ssl_context()

    monkeypatch.delenv("PRYV_OUTBOUND_MIN_TLS_VERSION", raising=False)
    ctx = soc.build_outbound_ssl_context()
    assert ctx.minimum_version == ssl.TLSVersion.TLSv1_3
    assert bool(ctx.options & ssl.OP_NO_COMPRESSION)
    assert bool(ctx.options & ssl.OP_NO_TICKET)

    # Start a local TLS 1.2-only server and verify SecureHTTPXClient and SecureAnthropicHTTPXClient
    # both fail closed instead of downgrading to TLS 1.2.
    cert_path, key_path = _generate_localhost_cert(tmp_path)

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *_args):
            return None

    server = HTTPServer(("127.0.0.1", 0), _Handler)
    srv_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    srv_ctx.load_cert_chain(str(cert_path), str(key_path))
    srv_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    srv_ctx.maximum_version = ssl.TLSVersion.TLSv1_2
    server.socket = srv_ctx.wrap_socket(server.socket, server_side=True)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setenv("SSL_CERT_FILE", str(cert_path))
        openai_http = soc.SecureHTTPXClient(retries=0, proxy=None)
        anthropic_http = sac.SecureAnthropicHTTPXClient(retries=0, proxy=None)
        try:
            with pytest.raises(httpx.ConnectError):
                openai_http.get(f"https://localhost:{port}/")
            with pytest.raises(httpx2.ConnectError):
                anthropic_http.get(f"https://localhost:{port}/")
        finally:
            openai_http.close()
            anthropic_http.close()
    finally:
        server.shutdown()
        server.server_close()


def test_fips_203_mlkem_and_fips_204_mldsa_adversarial_checks() -> None:
    for cls, ct_len in (
        (mlkem.MLKEM768PrivateKey, 1088),
        (mlkem.MLKEM1024PrivateKey, 1568),
    ):
        priv = cls.generate()
        pub = priv.public_key()
        shared_enc, ct = pub.encapsulate()
        assert len(ct) == ct_len
        assert len(shared_enc) == 32
        assert priv.decapsulate(ct) == shared_enc

        # Tampered ciphertext triggers implicit rejection (different pseudorandom secret).
        bad_ct = bytearray(ct)
        bad_ct[0] ^= 0xFF
        assert priv.decapsulate(bytes(bad_ct)) != shared_enc

        # Wrong private key cannot recover the encapsulated secret.
        other = cls.generate()
        assert other.decapsulate(ct) != shared_enc

    # ML-DSA-65 matches AWS KMS ML_DSA_SHAKE_256 manifest signing profile.
    sig_priv = mldsa.MLDSA65PrivateKey.generate()
    sig_pub = sig_priv.public_key()
    manifest = b'{"schemaVersion":2,"transport":{"preferredGroup":"X25519MLKEM768"}}'
    signature = sig_priv.sign(manifest)
    sig_pub.verify(signature, manifest)

    with pytest.raises(InvalidSignature):
        sig_pub.verify(signature, manifest.replace(b"X25519MLKEM768", b"X25519"))

    tampered_sig = bytearray(signature)
    tampered_sig[-1] ^= 0x01
    with pytest.raises(InvalidSignature):
        sig_pub.verify(bytes(tampered_sig), manifest)


def test_encrypted_chat_and_result_encryption_break_attempts() -> None:
    pytest.importorskip("nacl.bindings")
    key = ec.generate_chat_key()
    other_key = ec.generate_chat_key()

    # All-zero key MUST be rejected everywhere.
    zero_key = b"\x00" * 32
    with pytest.raises(ValueError, match="All-zero"):
        ec.encrypt_message_text("secret", zero_key)
    with pytest.raises(ValueError, match="all-zero"):
        app_module._normalize_prompt_result_encryption(
            {
                "version": app_module.PROMPT_RESULT_ENCRYPTION_VERSION,
                "algorithm": app_module.PROMPT_RESULT_ENCRYPTION_ALGORITHM,
                "key": base64.urlsafe_b64encode(zero_key).decode("ascii").rstrip("="),
            }
        )

    # Non-canonical base64url MUST be rejected.
    with pytest.raises(ValueError):
        app_module._normalize_prompt_result_encryption(
            {
                "version": app_module.PROMPT_RESULT_ENCRYPTION_VERSION,
                "algorithm": app_module.PROMPT_RESULT_ENCRYPTION_ALGORITHM,
                "key": base64.urlsafe_b64encode(key).decode("ascii"),  # padded '='
            }
        )

    msg_env = ec.encrypt_message_text("quantum resistant plaintext", key)
    title_env = ec.encrypt_history_title("Secret Title", key)

    # 1. Cross-purpose AAD swap (history title moved into message envelope) MUST fail.
    with pytest.raises(Exception):
        ec.decrypt_message_text(title_env, key)

    # 2. Tampered / blank AAD metadata MUST fail even before AEAD tag check.
    blank_aad = copy.deepcopy(msg_env)
    blank_aad["aad"] = ""
    with pytest.raises(ValueError, match="AAD"):
        ec.decrypt_message_text(blank_aad, key)

    tampered_aad = copy.deepcopy(msg_env)
    tampered_aad["aad"] = ec._b64u_encode(ec.DEFAULT_HISTORY_AAD)
    with pytest.raises(ValueError, match="context"):
        ec.decrypt_message_text(tampered_aad, key)

    # 3. Non-canonical base64url in ciphertext or nonce (extra padding '=' or trailing bits) MUST fail.
    padded_ct = copy.deepcopy(msg_env)
    padded_ct["ciphertext"] += "="
    with pytest.raises(ValueError):
        ec.decrypt_message_text(padded_ct, key)

    # 4. Ciphertext/tag truncation and bit-flip MUST fail.
    truncated = copy.deepcopy(msg_env)
    raw_ct = ec._b64u_decode(truncated["ciphertext"])
    truncated["ciphertext"] = ec._b64u_encode(raw_ct[:-4])
    with pytest.raises(Exception):
        ec.decrypt_message_text(truncated, key)

    flipped_nonce = copy.deepcopy(msg_env)
    raw_nonce = bytearray(ec._b64u_decode(flipped_nonce["nonce"]))
    raw_nonce[0] ^= 0x01
    flipped_nonce["nonce"] = ec._b64u_encode(bytes(raw_nonce))
    with pytest.raises(Exception):
        ec.decrypt_message_text(flipped_nonce, key)

    # 5. Wrong key MUST fail.
    with pytest.raises(Exception):
        ec.decrypt_message_text(msg_env, other_key)


def test_secret_envelope_tamper_resistance() -> None:
    data_key = os.urandom(32)
    commit = "c" * 40
    pin = "sha256//" + base64.b64encode(b"s" * 32).decode("ascii")
    epoch = "e" * 32
    env = encrypt_secret_bundle(
        b'{"SECRET":"top"}',
        data_key=data_key,
        encrypted_data_key=b"kms-blob",
        source_commit=commit,
        tls_spki_pin=pin,
        release_security_epoch=epoch,
    )
    assert (
        decrypt_secret_bundle(
            env,
            data_key=data_key,
            expected_source_commit=commit,
            expected_tls_spki_pin=pin,
            expected_release_security_epoch=epoch,
        )
        == b'{"SECRET":"top"}'
    )

    for mutator in (
        lambda e: e.update({"nonce": base64.b64encode(b"\x00" * 12).decode()}),
        lambda e: e.update({"algorithm": "AES-128-GCM"}),
        lambda e: e.update({"schemaVersion": 2}),
        lambda e: e["metadata"].update({"extra": "tamper"}),
    ):
        bad = copy.deepcopy(env)
        mutator(bad)
        with pytest.raises(SecretEnvelopeError):
            decrypt_secret_bundle(
                bad,
                data_key=data_key,
                expected_source_commit=commit,
                expected_tls_spki_pin=pin,
                expected_release_security_epoch=epoch,
            )


def test_archive_v3_recovery_break_attempts() -> None:
    nacl_bindings = pytest.importorskip("nacl.bindings")
    vector = json.loads((REPO_ROOT / "test_data" / "archive_v3_recovery.json").read_text(encoding="utf-8"))
    archive = vector["archive"]
    account = archive["account"]
    recovery_key = ec._b64u_decode(vector["recoveryKey"])

    def _decrypt_archive_box(key: bytes, box: dict, *purpose) -> bytes:
        fields = ["pryv.archive", 3, "xchacha20poly1305", account, archive["generation"], 1, *purpose]
        aad = json.dumps(fields, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return nacl_bindings.crypto_aead_xchacha20poly1305_ietf_decrypt(
            ec._b64u_decode(box["ciphertext"]),
            aad,
            ec._b64u_decode(box["nonce"]),
            key,
        )

    root = _decrypt_archive_box(recovery_key, archive["recovery"], "recovery-root")
    descriptors = json.loads(_decrypt_archive_box(root, archive["index"], "document-index"))
    assert len(descriptors) == len(archive["documents"]) == 2

    # Break attempts against V3 archive:
    # 1. Wrong recovery key fails.
    with pytest.raises(Exception):
        _decrypt_archive_box(os.urandom(32), archive["recovery"], "recovery-root")
    # 2. Tampered AAD purpose/account fails.
    with pytest.raises(Exception):
        _decrypt_archive_box(recovery_key, archive["recovery"], "document-index")
    # 3. Document key swap between history and chat fails AAD check.
    with pytest.raises(Exception):
        _decrypt_archive_box(
            ec._b64u_decode(descriptors[0]["key"]),
            archive["documents"][1],
            "document",
            descriptors[0]["kind"],
            descriptors[0]["id"],
            descriptors[0]["revision"],
        )

    # Also test full archive_v3.mjs when mpp-gateway dependencies are present.
    if shutil.which("node") and (REPO_ROOT / "mpp-gateway" / "node_modules" / "@noble" / "ciphers").is_dir():
        node_script = textwrap.dedent(
            """
            import assert from 'node:assert/strict'
            import crypto from 'node:crypto'
            import { readFileSync } from 'node:fs'
            import { prepareArchive, restoreArchive } from './scripts/archive_v3.mjs'

            const vector = JSON.parse(readFileSync('./test_data/archive_v3_recovery.json', 'utf8'))
            const recoveryKey = Buffer.from(vector.recoveryKey, 'base64url')
            const restored = restoreArchive(vector.archive, vector.archive.account, recoveryKey)
            assert.equal(restored.history.items.length, 1)
            assert.throws(() => restoreArchive(vector.archive, vector.archive.account, crypto.randomBytes(32)))
            assert.throws(() => restoreArchive({ ...vector.archive, suite: 'aes-128-gcm' }, vector.archive.account, recoveryKey))
            assert.throws(() => restoreArchive({ ...vector.archive, documents: vector.archive.documents.slice(0, 1) }, vector.archive.account, recoveryKey))
            const padded = structuredClone(vector.archive)
            padded.recovery.ciphertext += '='
            assert.throws(() => restoreArchive(padded, vector.archive.account, recoveryKey))
            assert.equal(typeof prepareArchive, 'function')
            console.log('ARCHIVE_V3_JS_OK')
            """
        )
        res = subprocess.run(
            ["node", "--input-type=module", "-e", node_script],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert res.returncode == 0, f"stderr={res.stderr} stdout={res.stdout}"
        assert "ARCHIVE_V3_JS_OK" in res.stdout


def test_self_hosted_docker_caddy_and_compose_pq_invariants() -> None:
    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "python:3.12-slim-trixie" in dockerfile
    assert "ssl.OPENSSL_VERSION_INFO < (3, 5)" in dockerfile
    assert "OPENSSL_CONF=/app/deployment/nitro/tls/compatibility.cnf" in dockerfile
    assert "openssl" in dockerfile

    caddy = (REPO_ROOT / "Caddyfile").read_text(encoding="utf-8")
    assert "curves x25519mlkem768" in caddy
    assert "protocols tls1.3" in caddy
    assert "reverse_proxy 127.0.0.1:" in caddy
    assert "includeSubDomains; preload" in caddy

    compose = (REPO_ROOT / "docker-compose.local-prod.yml").read_text(encoding="utf-8")
    assert "OPENSSL_CONF=/app/deployment/nitro/tls/${PRYV_TLS_PROFILE:-compatibility}.cnf" in compose
    assert '"127.0.0.1:${PRYV_LOCAL_HOST_PORT:-5001}:5001"' in compose
