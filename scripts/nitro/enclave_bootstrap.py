#!/usr/bin/env python3
from __future__ import annotations

import base64
import grp
import hashlib
import json
import os
import pwd
import shutil
import socket
import ssl
import stat
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.nitro.gunicorn_tls import policy_path
from scripts.nitro.outgoing import APPLE_REVOCATIONS, needed_servers
from scripts.nitro.secret_bundle import SecretBundleError, load_secret_bundle, materialize_secret_bundle
from scripts.nitro.secret_envelope import (
    SecretEnvelopeError,
    decrypt_secret_bundle as decrypt_secret_envelope,
    load_envelope,
    validate_envelope,
)


DEFAULT_APP_COMMAND = [
    "/usr/local/bin/gunicorn",
    "--chdir",
    "/app",
    "-w",
    "2",
    "--worker-class",
    "scripts.nitro.gunicorn_worker.DeadlineThreadWorker",
    "--threads",
    "32",
    "--timeout",
    "300",
    "--graceful-timeout",
    "60",
    "--keep-alive",
    "75",
    "--log-level",
    "critical",
    "--access-logfile",
    "/dev/null",
    "--error-logfile",
    "/dev/null",
    "-b",
    "127.0.0.1:5000",
    "wsgi:app",
]

DEFAULT_RUNTIME_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
NSM_DEVICE = "/dev/nsm"


@dataclass
class ForwarderSpec:
    name: str
    command: list[str]
    ready_host: str | None = None
    ready_port: int | None = None


def main() -> int:
    load_static_runtime_env()
    require_production_security_invariants()
    ensure_loopback_ready()
    maybe_drop_privileges()
    # No other user may even list it. A later mkdir(parents=True) would create it open to everybody.
    os.makedirs("/tmp/nitro", mode=0o700, exist_ok=True)  # nosec B108
    ciphertext_path = Path(
        os.environ.get(
            "NITRO_SECRET_CIPHERTEXT_PATH",
            "/tmp/nitro/runtime/enclave-secrets.bin",  # nosec B108
        )
    )
    plaintext_path = Path(
        os.environ.get(
            "NITRO_SECRET_PLAINTEXT_PATH",
            "/tmp/nitro/runtime/secret-bundle.json",  # nosec B108
        )
    )
    secret_root = os.environ.get("NITRO_SECRET_ROOT", "/tmp/nitro/runtime")  # nosec B108

    children = start_forwarders()
    try:
        if plaintext_path.exists():
            secure_unlink(plaintext_path)
            raise RuntimeError("A pre-existing plaintext secret bundle is forbidden.")
        if not ciphertext_path.exists():
            fetch_parent_ciphertext_with_retries(ciphertext_path)
        wait_for_local_tcp_listener(
            host="127.0.0.1",
            port=int(os.environ.get("KMS_PROXY_PORT", "8000")),
            timeout_seconds=float(os.environ.get("NITRO_PROXY_READY_TIMEOUT_SEC", "20")),
        )
        credentials = load_bootstrap_credentials_with_retries()
        decrypt_secret_bundle_with_retries(
            ciphertext_path=ciphertext_path,
            plaintext_path=plaintext_path,
            credentials=credentials,
        )
        give_up_root()
        try:
            bundle = load_secret_bundle(plaintext_path)
            env = materialize_secret_bundle(
                bundle,
                default_root=secret_root,
                require_enclave_tls=True,
                expected_source_commit=os.environ["PRYV_BUILD_COMMIT"],
                expected_tls_spki_pin=os.environ["EXPECTED_TLS_SPKI_SHA256"],
                expected_release_security_epoch=os.environ["PRYV_RELEASE_SECURITY_EPOCH"],
                runtime_env=dict(os.environ),  # the measured runtime config, loaded at start
            )
        finally:
            secure_unlink(plaintext_path)
        os.environ.update(env)  # allowlisted secrets and the paths of the bundle's files only
        create_sealed_state_dir(secret_root)
        ensure_runtime_path()
        configure_outbound_proxy_env()
        os.environ.setdefault("APP_PORT", "5000")
        validate_enclave_tls_identity()

        app_command = normalize_app_command(list(sys.argv[1:]) or list(DEFAULT_APP_COMMAND))
        return run_supervised_app(app_command, children)
    finally:
        stop_forwarders(children)

    return 0


def require_production_security_invariants() -> None:
    required_values = {
        "NITRO_ENCLAVE_MODE": "1",
        "NITRO_REQUIRE_ATTESTED_KMS": "1",
        "NITRO_REQUIRE_ENCLAVE_TLS": "1",
    }
    for key, expected in required_values.items():
        if os.environ.get(key) != expected:
            raise RuntimeError(f"Required enclave security invariant is not enabled: {key}")
    policy_path(os.environ.get("NITRO_TLS_PROFILE"))
    for key in (
        "PRYV_BUILD_COMMIT",
        "EXPECTED_TLS_SPKI_SHA256",
        "PRYV_RELEASE_SECURITY_EPOCH",
    ):
        if not os.environ.get(key, "").strip():
            raise RuntimeError(f"Required immutable enclave build value is missing: {key}")
    # The image must say how it searches text, so that a missing model can never pass for "rules alone".
    detector = os.environ.get("PII_LOCAL_MODEL", "").strip()
    if detector.lower() != "off" and not detector.startswith("/"):
        raise RuntimeError("PII_LOCAL_MODEL must be the directory of the local text models, or off.")
    # A request's Host or headers must never select sandbox storage in the enclave.
    for key in ("PNT_SANDBOX_STORAGE_ENABLED", "PNT_ALLOW_CLIENT_SANDBOX_HEADER", "PNT_SANDBOX_HOSTS"):
        if os.environ.get(key, "").strip():
            raise RuntimeError(f"Sandbox storage cannot be enabled in the enclave: {key}")


def load_bootstrap_credentials() -> dict[str, str]:
    access_key_id = os.environ.get("AWS_ACCESS_KEY_ID", "").strip()
    secret_access_key = os.environ.get("AWS_SECRET_ACCESS_KEY", "").strip()
    session_token = os.environ.get("AWS_SESSION_TOKEN", "").strip()
    expiration = os.environ.get("AWS_CREDENTIAL_EXPIRATION", "").strip()

    if access_key_id and secret_access_key and session_token and not _static_credentials_expired(expiration):
        credentials = {
            "AccessKeyId": access_key_id,
            "SecretAccessKey": secret_access_key,
            "Token": session_token,
        }
        if expiration:
            credentials["Expiration"] = expiration
        role_name = os.environ.get("AWS_ROLE_NAME", "").strip()
        if role_name:
            credentials["RoleName"] = role_name
        return credentials

    return fetch_parent_credentials()


def _static_credentials_expired(expiration: str) -> bool:
    if not expiration:
        return False

    try:
        normalized = expiration.strip()
        if normalized.endswith("Z"):
            normalized = normalized[:-1] + "+00:00"
        expires_at = datetime.fromisoformat(normalized)
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
    except ValueError:
        return False

    # Refresh a little early to avoid boot races around credential expiry.
    return datetime.now(timezone.utc) >= (expires_at - timedelta(minutes=5))


def ensure_loopback_ready() -> None:
    if os.geteuid() != 0:
        return

    ip_bin = resolve_executable("ip")
    if not ip_bin:
        raise RuntimeError("iproute2 is required in the enclave image to bring up loopback.")

    subprocess.run([ip_bin, "link", "set", "lo", "up"], check=True)
    subprocess.run([ip_bin, "addr", "add", "127.0.0.1/8", "dev", "lo"], check=False)


def maybe_drop_privileges() -> None:
    target_user = os.environ.get("NITRO_APP_USER", "").strip()
    if not target_user or os.geteuid() != 0:
        return

    passwd_entry = pwd.getpwnam(target_user)
    # The NSM driver creates /dev/nsm with mode 0666. Only root and the app group may request
    # attestation documents (the app, kmstool), never a media user; the app checks this at start.
    os.chown(NSM_DEVICE, 0, passwd_entry.pw_gid)
    os.chmod(NSM_DEVICE, 0o660)
    media_group = os.environ.get("NITRO_MEDIA_GROUP", "").strip()
    if media_group:
        # The media groups are the only supplementary groups (the workers share media job files
        # through them); parsers run as a media user with its own groups (utils.media_command).
        group = grp.getgrnam(media_group)
        os.setgroups([group.gr_gid, *(pwd.getpwnam(name).pw_gid for name in group.gr_mem)])
    else:
        os.initgroups(target_user, passwd_entry.pw_gid)
    os.setgid(passwd_entry.pw_gid)
    # Root stays the saved user id, for kmstool alone (become_root). No other program inherits it, and main() gives
    # it up before it uses the secrets.
    os.setresuid(passwd_entry.pw_uid, passwd_entry.pw_uid, 0)
    os.environ["HOME"] = passwd_entry.pw_dir
    os.environ["USER"] = target_user
    os.environ["LOGNAME"] = target_user


def become_root() -> None:
    """In the child that turns into kmstool. It first adds random numbers of the NSM to the kernel's, which only
    root may do, and stops if it cannot."""
    os.setresuid(0, 0, 0)


def give_up_root() -> None:
    user = os.getuid()
    os.setresuid(user, user, user)


def load_bootstrap_credentials_with_retries() -> dict[str, str]:
    attempts = int(os.environ.get("NITRO_CREDENTIAL_FETCH_ATTEMPTS", "20"))
    delay_seconds = float(os.environ.get("NITRO_CREDENTIAL_FETCH_DELAY_SEC", "1"))
    last_error: Exception | None = None

    for attempt in range(1, attempts + 1):
        try:
            return load_bootstrap_credentials()
        except Exception as exc:  # pragma: no cover - exercised in integration flows
            last_error = exc
            if attempt < attempts:
                time.sleep(delay_seconds)

    if last_error is None:
        raise RuntimeError("Credential fetch failed without an explicit exception.")
    raise RuntimeError(f"Unable to load Nitro bootstrap credentials: {last_error}") from last_error


def ensure_runtime_path() -> None:
    path_entries: list[str] = []
    seen: set[str] = set()
    for candidate in DEFAULT_RUNTIME_PATH.split(":") + os.environ.get("PATH", "").split(":"):
        entry = candidate.strip()
        if not entry or entry in seen:
            continue
        path_entries.append(entry)
        seen.add(entry)
    os.environ["PATH"] = ":".join(path_entries)


def configure_outbound_proxy_env() -> str:
    """Force all supported HTTP clients through the measured local bridge."""
    default_port = str(os.environ.get("PARENT_EGRESS_PROXY_PORT", "3128")).strip() or "3128"
    proxy_url = f"http://127.0.0.1:{default_port}"

    os.environ["HTTP_PROXY"] = proxy_url
    os.environ["HTTPS_PROXY"] = proxy_url
    os.environ["http_proxy"] = proxy_url
    os.environ["https_proxy"] = proxy_url

    no_proxy = "127.0.0.1,localhost"
    os.environ["NO_PROXY"] = no_proxy
    os.environ["no_proxy"] = no_proxy

    return proxy_url


def load_static_runtime_env() -> None:
    config_path = Path(
        os.environ.get(
            "NITRO_RUNTIME_CONFIG_PATH",
            "/app/deployment/nitro/release/enclave-runtime.json",
        )
    )
    if not config_path.exists():
        return

    try:
        raw = json.loads(config_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Invalid Nitro runtime config JSON: {config_path}") from exc

    if not isinstance(raw, dict):
        raise RuntimeError("Nitro runtime config root must be a JSON object.")

    env_values = raw.get("env", raw)
    if not isinstance(env_values, dict):
        raise RuntimeError("Nitro runtime config 'env' value must be an object.")

    for key, value in env_values.items():
        if not isinstance(key, str) or not key:
            raise RuntimeError("Nitro runtime config keys must be non-empty strings.")
        if not isinstance(value, str):
            raise RuntimeError(f"Nitro runtime config value for '{key}' must be a string.")
        os.environ[key] = value


def fetch_parent_credentials() -> dict[str, str]:
    port = int(os.environ.get("PARENT_CREDENTIALS_VSOCK_PORT", "7000"))
    host_cid = int(os.environ.get("PARENT_VSOCK_CID", "3"))

    with socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM) as client:
        client.connect((host_cid, port))
        data = b""
        while True:
            chunk = client.recv(65536)
            if not chunk:
                break
            data += chunk

    payload = json.loads(data.decode("utf-8"))
    if "error" in payload:
        raise RuntimeError(f"Failed to fetch parent credentials: {payload['error']}")
    return payload


def fetch_parent_ciphertext(ciphertext_path: Path) -> None:
    port = int(os.environ.get("PARENT_SECRET_BUNDLE_VSOCK_PORT", "7001"))
    host_cid = int(os.environ.get("PARENT_VSOCK_CID", "3"))
    maximum_size = 8 * 1024 * 1024
    data = bytearray()

    with socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM) as client:
        client.settimeout(10)
        client.connect((host_cid, port))
        while True:
            chunk = client.recv(65536)
            if not chunk:
                break
            data.extend(chunk)
            if len(data) > maximum_size:
                raise RuntimeError("Encrypted secret bundle exceeded the maximum size.")

    if not data:
        raise RuntimeError("Parent returned an empty encrypted secret bundle.")
    ciphertext_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(ciphertext_path.parent, 0o700)
    ciphertext_path.write_bytes(bytes(data))
    os.chmod(ciphertext_path, 0o600)


def fetch_parent_ciphertext_with_retries(ciphertext_path: Path) -> None:
    attempts = int(os.environ.get("NITRO_CIPHERTEXT_FETCH_ATTEMPTS", "20"))
    delay_seconds = float(os.environ.get("NITRO_CIPHERTEXT_FETCH_DELAY_SEC", "1"))
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            fetch_parent_ciphertext(ciphertext_path)
            return
        except Exception as exc:  # pragma: no cover - exercised on Nitro
            last_error = exc
            secure_unlink(ciphertext_path)
            if attempt < attempts:
                time.sleep(delay_seconds)
    raise RuntimeError("Unable to fetch the encrypted bundle from the parent.") from last_error


def decrypt_secret_bundle(
    *,
    ciphertext_path: Path,
    plaintext_path: Path,
    credentials: dict[str, str],
) -> None:
    if os.environ.get("NITRO_REQUIRE_ATTESTED_KMS") != "1":
        raise RuntimeError("Attested KMS decryption is required.")
    if not ciphertext_path.exists():
        raise FileNotFoundError(f"Encrypted secret bundle not found: {ciphertext_path}")
    kmstool_bin = Path(
        os.environ.get("KMSTOOL_ENCLAVE_CLI_BIN", "/usr/local/bin/kmstool_enclave_cli")
    )
    if not kmstool_bin.is_file() or not os.access(kmstool_bin, os.X_OK):
        raise RuntimeError("The real executable kmstool_enclave_cli is required.")
    if kmstool_bin.read_bytes()[:4] != b"\x7fELF":
        raise RuntimeError("kmstool_enclave_cli is not an ELF binary.")

    for required_key in ("AccessKeyId", "SecretAccessKey", "Token"):
        if not isinstance(credentials.get(required_key), str) or not credentials[required_key]:
            raise RuntimeError("Bootstrap credentials are incomplete.")

    envelope = load_envelope(ciphertext_path)
    _metadata, encrypted_data_key, _nonce, _ciphertext = validate_envelope(
        envelope,
        expected_source_commit=os.environ["PRYV_BUILD_COMMIT"],
        expected_tls_spki_pin=os.environ["EXPECTED_TLS_SPKI_SHA256"],
        expected_release_security_epoch=os.environ["PRYV_RELEASE_SECURITY_EPOCH"],
    )
    ciphertext_b64 = base64.b64encode(encrypted_data_key).decode("ascii")
    command = [
        str(kmstool_bin),
        "decrypt",
        "--region",
        os.environ["AWS_REGION"],
        "--proxy-port",
        os.environ.get("KMS_PROXY_PORT", "8000"),
        "--aws-access-key-id",
        credentials["AccessKeyId"],
        "--aws-secret-access-key",
        credentials["SecretAccessKey"],
        "--aws-session-token",
        credentials["Token"],
        "--ciphertext",
        ciphertext_b64,
    ]
    completed = subprocess.run(command, capture_output=True, check=False, preexec_fn=become_root)
    if completed.returncode != 0:
        raise RuntimeError(
            f"Attested kmstool decryption failed with exit status {completed.returncode}."
        )
    if len(completed.stdout) > 1024:
        raise RuntimeError("Attested KMS returned an oversized response.")
    try:
        kmstool_output = completed.stdout.decode("ascii").strip()
    except UnicodeDecodeError as exc:
        raise RuntimeError("Attested KMS returned a malformed response.") from exc
    if not kmstool_output.startswith("PLAINTEXT: ") or "\n" in kmstool_output:
        raise RuntimeError("Attested KMS returned an unexpected response format.")
    try:
        data_key = base64.b64decode(
            kmstool_output.removeprefix("PLAINTEXT: "),
            validate=True,
        )
    except ValueError as exc:
        raise RuntimeError("Attested KMS returned malformed base64.") from exc
    if len(data_key) != 32:
        raise RuntimeError("Attested KMS returned an invalid envelope data key.")

    plaintext = decrypt_secret_envelope(
        envelope,
        data_key=data_key,
        expected_source_commit=os.environ["PRYV_BUILD_COMMIT"],
        expected_tls_spki_pin=os.environ["EXPECTED_TLS_SPKI_SHA256"],
        expected_release_security_epoch=os.environ["PRYV_RELEASE_SECURITY_EPOCH"],
    )

    plaintext_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(plaintext_path.parent, 0o700)
    partial_path = plaintext_path.with_name(f".{plaintext_path.name}.partial")
    secure_unlink(partial_path)
    partial_path.write_bytes(plaintext)
    os.chmod(partial_path, 0o600)
    try:
        load_secret_bundle(partial_path)
        partial_path.replace(plaintext_path)
    except Exception:
        secure_unlink(partial_path)
        raise


def decrypt_secret_bundle_with_retries(
    *,
    ciphertext_path: Path,
    plaintext_path: Path,
    credentials: dict[str, str],
) -> None:
    attempts = int(os.environ.get("NITRO_DECRYPT_ATTEMPTS", "25"))
    delay_seconds = float(os.environ.get("NITRO_DECRYPT_DELAY_SEC", "1"))
    last_error: Exception | None = None

    for attempt in range(1, attempts + 1):
        try:
            secure_unlink(plaintext_path)
            decrypt_secret_bundle(
                ciphertext_path=ciphertext_path,
                plaintext_path=plaintext_path,
                credentials=credentials,
            )
            return
        except Exception as exc:  # pragma: no cover - exercised in integration flows
            last_error = exc
            if attempt < attempts:
                time.sleep(delay_seconds)

    if last_error is None:
        raise RuntimeError("Secret decryption failed without an explicit exception.")
    raise RuntimeError("Unable to decrypt the Nitro secret bundle with attested KMS.") from last_error


def secure_unlink(path: Path) -> None:
    try:
        if path.is_file() and not path.is_symlink():
            size = path.stat().st_size
            with path.open("r+b", buffering=0) as stream:
                remaining = size
                zeros = b"\0" * min(65536, max(1, size))
                while remaining > 0:
                    chunk = zeros[: min(len(zeros), remaining)]
                    stream.write(chunk)
                    remaining -= len(chunk)
                os.fsync(stream.fileno())
        path.unlink(missing_ok=True)
    except OSError:
        path.unlink(missing_ok=True)


def validate_enclave_tls_identity() -> None:
    cert_path = Path(os.environ.get("NITRO_TLS_CERT_PATH", ""))
    key_path = Path(os.environ.get("NITRO_TLS_KEY_PATH", ""))
    expected_pin = os.environ.get("EXPECTED_TLS_SPKI_SHA256", "")
    if not expected_pin.startswith("sha256//"):
        raise RuntimeError("The immutable TLS SPKI pin is invalid.")

    for label, path in (("certificate", cert_path), ("private key", key_path)):
        if not path.is_file() or path.is_symlink():
            raise RuntimeError(f"Enclave TLS {label} must be a regular non-symlink file.")
    if stat.S_IMODE(key_path.stat().st_mode) != 0o600:
        raise RuntimeError("Enclave TLS private key permissions must be 0600.")

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    try:
        context.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
    except ssl.SSLError as exc:
        raise RuntimeError("Enclave TLS certificate and private key are invalid or mismatched.") from exc

    openssl_bin = resolve_executable("openssl")
    if not openssl_bin:
        raise RuntimeError("OpenSSL is required to validate the enclave TLS identity.")
    check = subprocess.run(
        [openssl_bin, "x509", "-in", str(cert_path), "-noout", "-checkend", "86400"],
        capture_output=True,
        check=False,
    )
    if check.returncode != 0:
        raise RuntimeError("Enclave TLS certificate is expired or expires within 24 hours.")
    domain_name = os.environ.get("DOMAIN_NAME", "").strip()
    if domain_name:
        hostname_check = subprocess.run(
            [openssl_bin, "verify", "-partial_chain", "-trusted", str(cert_path),
             "-purpose", "sslserver", "-verify_hostname", domain_name, str(cert_path)],
            capture_output=True,
            check=False,
        )
        if hostname_check.returncode != 0:
            raise RuntimeError("Enclave TLS certificate does not cover DOMAIN_NAME.")

    public_key = subprocess.run(
        [openssl_bin, "x509", "-in", str(cert_path), "-pubkey", "-noout"],
        capture_output=True,
        check=False,
    )
    if public_key.returncode != 0 or not public_key.stdout:
        raise RuntimeError("Unable to extract the enclave TLS public key.")
    public_key_der = subprocess.run(
        [openssl_bin, "pkey", "-pubin", "-outform", "DER"],
        input=public_key.stdout,
        capture_output=True,
        check=False,
    )
    if public_key_der.returncode != 0 or not public_key_der.stdout:
        raise RuntimeError("Unable to encode the enclave TLS public key.")
    actual_pin = "sha256//" + base64.b64encode(
        hashlib.sha256(public_key_der.stdout).digest()
    ).decode("ascii")
    if actual_pin != expected_pin:
        raise RuntimeError("Enclave TLS certificate does not match the KMS-signed release pin.")


def start_forwarders() -> list[subprocess.Popen[str]]:
    specs = build_forwarder_specs()
    children: list[subprocess.Popen[str]] = []
    for spec in specs:
        children.append(spawn_forwarder(spec))
    return children


def build_forwarder_specs() -> list[ForwarderSpec]:
    app_port = int(os.environ.get("APP_PORT", "5000"))
    parent_cid = int(os.environ.get("PARENT_VSOCK_CID", "3"))
    app_vsock_port = int(os.environ.get("APP_VSOCK_PORT", str(app_port)))
    egress_proxy_port = int(os.environ.get("PARENT_EGRESS_PROXY_PORT", "3128"))
    kms_proxy_port = int(os.environ.get("KMS_PROXY_PORT", "8000"))
    forwarder = "/app/scripts/nitro/vsock_forwarder.py"

    specs = [
        ForwarderSpec(
            name=f"vsock-app-{app_vsock_port}",
            command=[
                sys.executable,
                forwarder,
                "listen-vsock",
                "--vsock-port",
                str(app_vsock_port),
                "--tcp-host",
                "127.0.0.1",
                "--tcp-port",
                str(app_port),
            ],
        ),
        ForwarderSpec(
            name=f"tcp-egress-{egress_proxy_port}",
            command=[
                sys.executable,
                forwarder,
                "listen-tcp",
                "--tcp-host",
                "127.0.0.1",
                "--tcp-port",
                str(egress_proxy_port),
                "--vsock-cid",
                str(parent_cid),
                "--vsock-port",
                str(egress_proxy_port),
                # The settings are measured, so nobody can add a server to a running release.
                *(f"--only={server}" for server in (*needed_servers(os.environ), APPLE_REVOCATIONS)),
            ],
            ready_host="127.0.0.1",
            ready_port=egress_proxy_port,
        ),
        ForwarderSpec(
            name=f"tcp-kms-{kms_proxy_port}",
            command=[
                sys.executable,
                forwarder,
                "listen-tcp",
                "--tcp-host",
                "127.0.0.1",
                "--tcp-port",
                str(kms_proxy_port),
                "--vsock-cid",
                str(parent_cid),
                "--vsock-port",
                str(kms_proxy_port),
            ],
            ready_host="127.0.0.1",
            ready_port=kms_proxy_port,
        ),
    ]
    return specs


def spawn_forwarder(spec: ForwarderSpec) -> subprocess.Popen[str]:
    child = subprocess.Popen(
        spec.command,
        text=False,
        stdin=subprocess.DEVNULL,
        stdout=None,
        stderr=None,
        start_new_session=True,
    )

    time.sleep(float(os.environ.get("NITRO_FORWARDER_STARTUP_DELAY_SEC", "0.2")))
    if child.poll() is not None:
        raise RuntimeError(f"Forwarder exited immediately: {' '.join(spec.command)}")

    if spec.ready_host and spec.ready_port:
        wait_for_local_tcp_listener(
            host=spec.ready_host,
            port=spec.ready_port,
            timeout_seconds=float(os.environ.get("NITRO_FORWARDER_READY_TIMEOUT_SEC", "10")),
        )
    return child


def stop_forwarders(children: list[subprocess.Popen[str]]) -> None:
    for child in children:
        if child.poll() is None:
            child.kill()


def ensure_forwarders_running(
    specs: list[ForwarderSpec],
    children: list[subprocess.Popen[str]],
) -> list[subprocess.Popen[str]]:
    refreshed: list[subprocess.Popen[str]] = list(children)
    for idx, child in enumerate(children):
        if child.poll() is None:
            continue
        spec = specs[idx]
        refreshed[idx] = spawn_forwarder(spec)
    return refreshed


def run_supervised_app(
    app_command: list[str],
    forwarders: list[subprocess.Popen[str]],
) -> int:
    specs = build_forwarder_specs()
    app_process = subprocess.Popen(
        app_command,
        env={**os.environ, "OPENSSL_CONF": str(policy_path(os.environ["NITRO_TLS_PROFILE"]))},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        while True:
            rc = app_process.poll()
            if rc is not None:
                return rc
            forwarders[:] = ensure_forwarders_running(specs, forwarders)
            maintain_sealed_key()
            time.sleep(float(os.environ.get("NITRO_FORWARDER_WATCHDOG_SEC", "1")))
    finally:
        if app_process.poll() is None:
            app_process.terminate()
            try:
                app_process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                app_process.kill()
                app_process.wait(timeout=5)


def create_sealed_state_dir(secret_root: str) -> None:
    """Sealed-inference state starts empty on every boot, in a directory created after the secret
    bundle and outside its root, bound to NITRO_SEALED_BOOT_ID. Startup fails if it exists."""
    from sealed_inference import create_enclave_state_dir

    create_enclave_state_dir(secret_root)


def maintain_sealed_key() -> None:
    """Rotate and retire the sealed-inference key on time even when no request arrives."""
    try:
        from sealed_inference import maintain_enclave_key

        maintain_enclave_key()
    except Exception:  # Workers also maintain the key on use; never stop supervision.
        pass


def wait_for_local_tcp_listener(*, host: str, port: int, timeout_seconds: float) -> None:
    deadline = time.time() + timeout_seconds
    last_error: OSError | None = None

    while time.time() < deadline:
        try:
            with socket.create_connection((host, port), timeout=1):
                return
        except OSError as exc:
            last_error = exc
            time.sleep(0.5)

    if last_error is None:
        raise RuntimeError(f"Timed out waiting for {host}:{port} to become ready.")
    raise RuntimeError(
        f"Timed out waiting for {host}:{port} to become ready: {last_error}"
    ) from last_error


def normalize_app_command(command: list[str]) -> list[str]:
    normalized = list(command)
    bind_value = f"127.0.0.1:{os.environ.get('APP_PORT', '5000')}"
    saw_bind = False

    idx = 0
    filtered: list[str] = []
    while idx < len(normalized):
        arg = normalized[idx]
        if arg == "--capture-output":
            idx += 1
            continue
        if arg in {
            "--access-logfile",
            "--error-logfile",
            "--log-level",
            "--certfile",
            "--keyfile",
            "-c",
            "--config",
        } and idx + 1 < len(normalized):
            idx += 2
            continue
        if (
            arg.startswith("--access-logfile=")
            or arg.startswith("--error-logfile=")
            or arg.startswith("--log-level=")
            or arg.startswith("--config=")
            or arg.startswith("--certfile=")
            or arg.startswith("--keyfile=")
        ):
            idx += 1
            continue
        if arg in {"-b", "--bind"} and idx + 1 < len(normalized):
            filtered.extend([arg, bind_value])
            saw_bind = True
            idx += 2
            continue
        if arg.startswith("--bind="):
            filtered.append(f"--bind={bind_value}")
            saw_bind = True
            idx += 1
            continue
        filtered.append(arg)
        idx += 1

    normalized = filtered

    if not saw_bind:
        normalized.extend(["-b", bind_value])

    resolved_executable = resolve_executable(normalized[0])
    if not resolved_executable:
        raise RuntimeError(
            f"Unable to locate executable '{normalized[0]}' on PATH '{os.environ.get('PATH', '')}'"
        )
    normalized[0] = resolved_executable
    if os.path.basename(resolved_executable) != "gunicorn":
        raise RuntimeError("The enclave requires its configured Gunicorn TLS listener.")
    cert_path = os.environ.get("NITRO_TLS_CERT_PATH", "").strip()
    key_path = os.environ.get("NITRO_TLS_KEY_PATH", "").strip()
    if os.environ.get("NITRO_REQUIRE_ENCLAVE_TLS") != "1" or not cert_path or not key_path:
        raise RuntimeError("Gunicorn may only start with required enclave TLS material.")
    normalized.extend(
        [
            "--config",
            str(Path(__file__).with_name("gunicorn_tls.py")),
            "--certfile",
            cert_path,
            "--keyfile",
            key_path,
            "--log-level",
            "critical",
            "--access-logfile",
            "/dev/null",
            "--error-logfile",
            "/dev/null",
        ]
    )
    return normalized


def resolve_executable(executable: str) -> str | None:
    if not executable:
        return None

    if os.path.isabs(executable) and os.access(executable, os.X_OK):
        return executable

    resolved = shutil.which(executable, path=os.environ.get("PATH"))
    if resolved:
        return resolved

    for base_dir in (
        "/usr/local/bin",
        "/usr/bin",
        "/bin",
        "/usr/local/sbin",
        "/usr/sbin",
        "/sbin",
    ):
        candidate = os.path.join(base_dir, executable)
        if os.access(candidate, os.X_OK):
            return candidate

    return None


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (FileNotFoundError, RuntimeError, SecretBundleError, SecretEnvelopeError) as exc:
        raise SystemExit(1) from exc
