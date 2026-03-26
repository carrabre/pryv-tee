#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import pwd
import shlex
import shutil
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import boto3
from botocore.config import Config

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.nitro.secret_bundle import SecretBundleError, load_secret_bundle, materialize_secret_bundle


DEFAULT_APP_COMMAND = [
    "/usr/local/bin/gunicorn",
    "--chdir",
    "/app",
    "-w",
    "4",
    "--worker-class",
    "gthread",
    "--threads",
    "16",
    "--timeout",
    "300",
    "--graceful-timeout",
    "60",
    "--keep-alive",
    "75",
    "--capture-output",
    "--error-logfile",
    "-",
    "-b",
    "127.0.0.1:5000",
    "wsgi:app",
]

DEFAULT_RUNTIME_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"


@dataclass
class ForwarderSpec:
    name: str
    command: list[str]
    ready_host: str | None = None
    ready_port: int | None = None


def main() -> int:
    load_static_runtime_env()
    ensure_loopback_ready()
    maybe_drop_privileges()
    ciphertext_path = Path(
        os.environ.get(
            "NITRO_SECRET_CIPHERTEXT_PATH",
            "/app/deployment/nitro/release/enclave-secrets.bin",
        )
    )
    plaintext_path = Path(
        os.environ.get(
            "NITRO_SECRET_PLAINTEXT_PATH",
            "/tmp/nitro/runtime/secret-bundle.json",
        )
    )
    secret_root = os.environ.get("NITRO_SECRET_ROOT", "/tmp/nitro/runtime")

    children = start_forwarders()
    try:
        if plaintext_path.exists():
            bundle = load_secret_bundle(plaintext_path)
        else:
            wait_for_local_tcp_listener(
                host="127.0.0.1",
                port=int(os.environ.get("PARENT_EGRESS_PROXY_PORT", "3128")),
                timeout_seconds=float(os.environ.get("NITRO_PROXY_READY_TIMEOUT_SEC", "20")),
            )
            credentials = load_bootstrap_credentials_with_retries()
            decrypt_secret_bundle_with_retries(
                ciphertext_path=ciphertext_path,
                plaintext_path=plaintext_path,
                credentials=credentials,
            )
            bundle = load_secret_bundle(plaintext_path)

        env = materialize_secret_bundle(bundle, default_root=secret_root)
        os.environ.update(env)
        ensure_runtime_path()
        configure_outbound_proxy_env()
        os.environ.setdefault("APP_PORT", "5000")

        app_command = normalize_app_command(list(sys.argv[1:]) or list(DEFAULT_APP_COMMAND))
        return run_supervised_app(app_command, children)
    finally:
        stop_forwarders(children)

    return 0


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
    os.initgroups(target_user, passwd_entry.pw_gid)
    os.setgid(passwd_entry.pw_gid)
    os.setuid(passwd_entry.pw_uid)
    os.environ["HOME"] = passwd_entry.pw_dir
    os.environ["USER"] = target_user
    os.environ["LOGNAME"] = target_user


def load_bootstrap_credentials_with_retries() -> dict[str, str]:
    attempts = int(os.environ.get("NITRO_CREDENTIAL_FETCH_ATTEMPTS", "20"))
    delay_seconds = float(os.environ.get("NITRO_CREDENTIAL_FETCH_DELAY_SEC", "1"))
    last_error: Exception | None = None

    for attempt in range(1, attempts + 1):
        try:
            return load_bootstrap_credentials()
        except Exception as exc:  # pragma: no cover - exercised in integration flows
            last_error = exc
            print(
                f"[nitro-bootstrap] credential fetch attempt {attempt}/{attempts} failed: {exc}",
                file=sys.stderr,
            )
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
    """
    Ensure the enclave has a concrete outbound proxy URL.

    Blank HTTP(S)_PROXY values are treated as unset so misconfigured secret
    bundles or inherited environments do not disable the Nitro parent egress
    proxy silently.
    """
    default_port = str(os.environ.get("PARENT_EGRESS_PROXY_PORT", "3128")).strip() or "3128"
    default_proxy = f"http://127.0.0.1:{default_port}"

    https_proxy = str(os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or "").strip()
    http_proxy = str(os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy") or "").strip()
    proxy_url = https_proxy or http_proxy or default_proxy

    os.environ["HTTP_PROXY"] = proxy_url
    os.environ["HTTPS_PROXY"] = proxy_url
    os.environ["http_proxy"] = proxy_url
    os.environ["https_proxy"] = proxy_url

    current_no_proxy = str(
        os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or ""
    ).strip()
    no_proxy_values: list[str] = []
    for candidate in (current_no_proxy, "127.0.0.1,localhost"):
        for item in candidate.split(","):
            normalized = item.strip()
            if normalized and normalized not in no_proxy_values:
                no_proxy_values.append(normalized)
    no_proxy = ",".join(no_proxy_values)
    os.environ["NO_PROXY"] = no_proxy
    os.environ["no_proxy"] = no_proxy

    try:
        print(
            "[nitro-bootstrap] outbound proxy configured",
            {"proxy": proxy_url, "no_proxy": no_proxy},
            file=sys.stderr,
        )
    except Exception:
        pass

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
        os.environ.setdefault(key, value)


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


def decrypt_secret_bundle(
    *,
    ciphertext_path: Path,
    plaintext_path: Path,
    credentials: dict[str, str],
) -> None:
    plaintext_path.parent.mkdir(parents=True, exist_ok=True)

    if not ciphertext_path.exists():
        raise FileNotFoundError(f"Encrypted secret bundle not found: {ciphertext_path}")

    kmstool_errors = try_kmstool_decrypt(
        ciphertext_path=ciphertext_path,
        plaintext_path=plaintext_path,
        credentials=credentials,
    )
    if plaintext_path.exists():
        return

    try_boto3_kms_decrypt(
        ciphertext_path=ciphertext_path,
        plaintext_path=plaintext_path,
        credentials=credentials,
    )
    if plaintext_path.exists():
        return

    if kmstool_errors:
        raise RuntimeError(
            "Unable to decrypt secret bundle with kmstool_enclave_cli or boto3 fallback: "
            + " | ".join(kmstool_errors)
        )
    raise RuntimeError("Unable to decrypt secret bundle with boto3 fallback.")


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
            decrypt_secret_bundle(
                ciphertext_path=ciphertext_path,
                plaintext_path=plaintext_path,
                credentials=credentials,
            )
            return
        except Exception as exc:  # pragma: no cover - exercised in integration flows
            last_error = exc
            print(
                f"[nitro-bootstrap] secret decrypt attempt {attempt}/{attempts} failed: {exc}",
                file=sys.stderr,
            )
            if attempt < attempts:
                time.sleep(delay_seconds)

    if last_error is None:
        raise RuntimeError("Secret decryption failed without an explicit exception.")
    raise RuntimeError(f"Unable to decrypt Nitro secret bundle: {last_error}") from last_error


def try_kmstool_decrypt(
    *,
    ciphertext_path: Path,
    plaintext_path: Path,
    credentials: dict[str, str],
) -> list[str]:
    kmstool_bin = os.environ.get("KMSTOOL_ENCLAVE_CLI_BIN", "/usr/local/bin/kmstool_enclave_cli")
    if not Path(kmstool_bin).exists():
        return ["kmstool_enclave_cli is not present in the enclave image"]

    command_templates = [
        os.environ.get(
            "KMSTOOL_ENCLAVE_CLI_TEMPLATE",
            (
                "{kmstool_bin} decrypt --region {aws_region} --proxy-port {kms_proxy_port} "
                "--aws-access-key-id {access_key_id} "
                "--aws-secret-access-key {secret_access_key} "
                "--aws-session-token {session_token} "
                "--ciphertext {ciphertext_path} --plaintext {plaintext_path}"
            ),
        ),
        (
            "{kmstool_bin} decrypt --region {aws_region} --proxy-port {kms_proxy_port} "
            "--aws-access-key-id {access_key_id} "
            "--aws-secret-access-key {secret_access_key} "
            "--aws-session-token {session_token} "
            "--ciphertext-file {ciphertext_path} --plaintext-file {plaintext_path}"
        ),
    ]

    substitutions = {
        "kmstool_bin": kmstool_bin,
        "aws_region": os.environ["AWS_REGION"],
        "kms_proxy_port": os.environ.get("KMS_PROXY_PORT", "8000"),
        "access_key_id": credentials["AccessKeyId"],
        "secret_access_key": credentials["SecretAccessKey"],
        "session_token": credentials["Token"],
        "ciphertext_path": str(ciphertext_path),
        "plaintext_path": str(plaintext_path),
    }

    errors: list[str] = []
    for template in command_templates:
        command = shlex.split(template.format(**substitutions))
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            check=False,
        )
        if completed.returncode == 0 and plaintext_path.exists():
            return []
        errors.append(
            f"cmd={' '.join(command)} stderr={completed.stderr.strip()} stdout={completed.stdout.strip()}"
        )
    return errors


def try_boto3_kms_decrypt(
    *,
    ciphertext_path: Path,
    plaintext_path: Path,
    credentials: dict[str, str],
) -> None:
    region = os.environ["AWS_REGION"]
    proxy_url = os.environ.get("HTTPS_PROXY", os.environ.get("HTTP_PROXY", "http://127.0.0.1:3128"))
    config = Config(
        region_name=region,
        proxies={"http": proxy_url, "https": proxy_url},
        retries={"max_attempts": 3, "mode": "standard"},
    )
    client = boto3.client(
        "kms",
        region_name=region,
        aws_access_key_id=credentials["AccessKeyId"],
        aws_secret_access_key=credentials["SecretAccessKey"],
        aws_session_token=credentials["Token"],
        config=config,
    )
    plaintext = client.decrypt(CiphertextBlob=ciphertext_path.read_bytes())["Plaintext"]
    plaintext_path.write_bytes(plaintext)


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
    app_log_port = int(os.environ.get("ENCLAVE_LOG_PORT", "0") or "0")
    parent_log_vsock_port = int(
        os.environ.get("PARENT_ENCLAVE_LOG_VSOCK_PORT", str(app_log_port)) or "0"
    )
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

    if app_log_port > 0 and parent_log_vsock_port > 0:
        specs.append(
            ForwarderSpec(
                name=f"tcp-log-{app_log_port}",
                command=[
                    sys.executable,
                    forwarder,
                    "listen-tcp",
                    "--tcp-host",
                    "127.0.0.1",
                    "--tcp-port",
                    str(app_log_port),
                    "--vsock-cid",
                    str(parent_cid),
                    "--vsock-port",
                    str(parent_log_vsock_port),
                ],
                ready_host="127.0.0.1",
                ready_port=app_log_port,
            )
        )

    return specs


def _forwarder_log_dir() -> Path:
    log_dir = Path(os.environ.get("NITRO_FORWARDER_LOG_DIR", "/tmp/nitro/runtime/forwarders"))
    log_dir.mkdir(parents=True, exist_ok=True)
    return log_dir


def _forwarder_log_path(spec: ForwarderSpec) -> Path:
    return _forwarder_log_dir() / f"{spec.name}.log"


def spawn_forwarder(spec: ForwarderSpec) -> subprocess.Popen[str]:
    log_path = _forwarder_log_path(spec)
    with log_path.open("ab", buffering=0) as log_handle:
        child = subprocess.Popen(
            spec.command,
            text=False,
            stdin=subprocess.DEVNULL,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )

    time.sleep(float(os.environ.get("NITRO_FORWARDER_STARTUP_DELAY_SEC", "0.2")))
    if child.poll() is not None:
        tail = ""
        try:
            tail = log_path.read_text(encoding="utf-8", errors="replace")[-2000:]
        except Exception:
            pass
        raise RuntimeError(
            f"Forwarder exited immediately: {' '.join(spec.command)}"
            + (f" log_tail={tail}" if tail else "")
        )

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
        print(
            f"[nitro-bootstrap] forwarder exited; restarting {spec.name} rc={child.returncode}",
            file=sys.stderr,
        )
        refreshed[idx] = spawn_forwarder(spec)
    return refreshed


def run_supervised_app(
    app_command: list[str],
    forwarders: list[subprocess.Popen[str]],
) -> int:
    specs = build_forwarder_specs()
    app_process = subprocess.Popen(
        app_command,
        env=dict(os.environ),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=0,
    )
    log_thread: threading.Thread | None = None
    if app_process.stdout is not None:
        log_thread = threading.Thread(
            target=relay_app_output,
            args=(app_process.stdout,),
            kwargs={
                "log_path": _app_log_path(),
                "tcp_host": "127.0.0.1",
                "tcp_port": _resolve_optional_port(os.environ.get("ENCLAVE_LOG_PORT")),
            },
            daemon=True,
            name="nitro-app-log-relay",
        )
        log_thread.start()
    try:
        while True:
            rc = app_process.poll()
            if rc is not None:
                return rc
            forwarders[:] = ensure_forwarders_running(specs, forwarders)
            time.sleep(float(os.environ.get("NITRO_FORWARDER_WATCHDOG_SEC", "1")))
    finally:
        if app_process.poll() is None:
            app_process.terminate()
            try:
                app_process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                app_process.kill()
                app_process.wait(timeout=5)
        if app_process.stdout is not None:
            try:
                app_process.stdout.close()
            except Exception:
                pass
        if log_thread is not None:
            log_thread.join(timeout=5)


def _app_log_dir() -> Path:
    log_dir = Path(os.environ.get("NITRO_APP_LOG_DIR", "/tmp/nitro/runtime/app"))
    log_dir.mkdir(parents=True, exist_ok=True)
    return log_dir


def _app_log_path() -> Path:
    configured = str(os.environ.get("NITRO_APP_LOG_PATH", "")).strip()
    if configured:
        path = Path(configured)
        path.parent.mkdir(parents=True, exist_ok=True)
        return path
    return _app_log_dir() / "gunicorn.log"


def _resolve_optional_port(value: str | None) -> int | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    if not normalized:
        return None
    try:
        port = int(normalized)
    except ValueError:
        return None
    return port if port > 0 else None


def _connect_app_log_socket(*, tcp_host: str, tcp_port: int) -> socket.socket | None:
    timeout_seconds = float(os.environ.get("NITRO_APP_LOG_CONNECT_TIMEOUT_SEC", "1"))
    try:
        return socket.create_connection((tcp_host, tcp_port), timeout=timeout_seconds)
    except OSError:
        return None


def relay_app_output(
    stream,
    *,
    log_path: Path,
    tcp_host: str | None = None,
    tcp_port: int | None = None,
) -> None:
    reconnect_delay_seconds = float(os.environ.get("NITRO_APP_LOG_RECONNECT_DELAY_SEC", "1"))
    next_connect_attempt_at = 0.0
    tcp_socket: socket.socket | None = None

    with log_path.open("ab", buffering=0) as log_handle:
        while True:
            chunk = stream.readline()
            if not chunk:
                break

            try:
                log_handle.write(chunk)
            except Exception:
                pass

            if not tcp_host or not tcp_port:
                continue

            now_monotonic = time.monotonic()
            if tcp_socket is None and now_monotonic >= next_connect_attempt_at:
                tcp_socket = _connect_app_log_socket(tcp_host=tcp_host, tcp_port=tcp_port)
                if tcp_socket is None:
                    next_connect_attempt_at = now_monotonic + reconnect_delay_seconds

            if tcp_socket is None:
                continue

            try:
                tcp_socket.sendall(chunk)
            except OSError:
                try:
                    tcp_socket.close()
                except Exception:
                    pass
                tcp_socket = None
                next_connect_attempt_at = now_monotonic + reconnect_delay_seconds

    if tcp_socket is not None:
        try:
            tcp_socket.close()
        except Exception:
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
    while idx < len(normalized):
        arg = normalized[idx]
        if arg in {"-b", "--bind"} and idx + 1 < len(normalized):
            normalized[idx + 1] = bind_value
            saw_bind = True
            idx += 2
            continue
        if arg.startswith("--bind="):
            normalized[idx] = f"--bind={bind_value}"
            saw_bind = True
        idx += 1

    if not saw_bind:
        normalized.extend(["-b", bind_value])

    resolved_executable = resolve_executable(normalized[0])
    if not resolved_executable:
        raise RuntimeError(
            f"Unable to locate executable '{normalized[0]}' on PATH '{os.environ.get('PATH', '')}'"
        )
    normalized[0] = resolved_executable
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
    except (FileNotFoundError, RuntimeError, SecretBundleError) as exc:
        print(f"[nitro-bootstrap] {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
