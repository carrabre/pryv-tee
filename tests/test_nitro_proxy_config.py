import importlib
import io
import socket
import sys
import threading
import types


def test_resolve_proxy_url_from_env_falls_back_to_nitro_proxy(monkeypatch):
    monkeypatch.setenv("NITRO_ENCLAVE_MODE", "1")
    monkeypatch.setenv("PARENT_EGRESS_PROXY_PORT", "3128")
    monkeypatch.setenv("HTTP_PROXY", "")
    monkeypatch.setenv("HTTPS_PROXY", "")

    client_mod = importlib.import_module("secure_openai_client")
    proxy_url, source = client_mod.resolve_proxy_url_from_env()

    assert proxy_url == "http://127.0.0.1:3128"
    assert source == "nitro-default"


def test_secure_httpx_client_explicitly_mounts_proxy(monkeypatch):
    monkeypatch.setenv("NITRO_ENCLAVE_MODE", "1")
    monkeypatch.setenv("PARENT_EGRESS_PROXY_PORT", "3128")
    monkeypatch.delenv("HTTP_PROXY", raising=False)
    monkeypatch.delenv("HTTPS_PROXY", raising=False)
    monkeypatch.delenv("http_proxy", raising=False)
    monkeypatch.delenv("https_proxy", raising=False)

    client_mod = importlib.import_module("secure_openai_client")
    client = client_mod.SecureHTTPXClient()
    try:
        assert client._mounts, "expected proxy mounts to be configured"
    finally:
        client.close()


def test_configure_outbound_proxy_env_treats_blank_values_as_unset(monkeypatch):
    monkeypatch.setenv("PARENT_EGRESS_PROXY_PORT", "3128")
    monkeypatch.setenv("HTTP_PROXY", "")
    monkeypatch.setenv("HTTPS_PROXY", "")
    monkeypatch.setenv("NO_PROXY", "")
    monkeypatch.setitem(sys.modules, "boto3", types.SimpleNamespace(client=None))
    monkeypatch.setitem(
        sys.modules,
        "botocore.config",
        types.SimpleNamespace(Config=lambda **kwargs: kwargs),
    )

    bootstrap_mod = importlib.import_module("scripts.nitro.enclave_bootstrap")
    proxy_url = bootstrap_mod.configure_outbound_proxy_env()

    assert proxy_url == "http://127.0.0.1:3128"
    assert bootstrap_mod.os.environ["HTTP_PROXY"] == "http://127.0.0.1:3128"
    assert bootstrap_mod.os.environ["HTTPS_PROXY"] == "http://127.0.0.1:3128"
    assert bootstrap_mod.os.environ["NO_PROXY"] == "127.0.0.1,localhost"


def test_build_forwarder_specs_includes_persistent_egress_and_kms(monkeypatch):
    monkeypatch.setenv("APP_PORT", "5000")
    monkeypatch.setenv("PARENT_VSOCK_CID", "3")
    monkeypatch.setenv("PARENT_EGRESS_PROXY_PORT", "3128")
    monkeypatch.setenv("KMS_PROXY_PORT", "8000")
    monkeypatch.setitem(sys.modules, "boto3", types.SimpleNamespace(client=None))
    monkeypatch.setitem(
        sys.modules,
        "botocore.config",
        types.SimpleNamespace(Config=lambda **kwargs: kwargs),
    )

    bootstrap_mod = importlib.import_module("scripts.nitro.enclave_bootstrap")
    specs = bootstrap_mod.build_forwarder_specs()

    assert [spec.name for spec in specs] == [
        "vsock-app-5000",
        "tcp-egress-3128",
        "tcp-kms-8000",
    ]
    assert specs[1].ready_host == "127.0.0.1"
    assert specs[1].ready_port == 3128
    assert specs[2].ready_host == "127.0.0.1"
    assert specs[2].ready_port == 8000


def test_build_forwarder_specs_adds_log_bridge_when_configured(monkeypatch):
    monkeypatch.setenv("APP_PORT", "5000")
    monkeypatch.setenv("PARENT_VSOCK_CID", "3")
    monkeypatch.setenv("PARENT_EGRESS_PROXY_PORT", "3128")
    monkeypatch.setenv("KMS_PROXY_PORT", "8000")
    monkeypatch.setenv("ENCLAVE_LOG_PORT", "5501")
    monkeypatch.setenv("PARENT_ENCLAVE_LOG_VSOCK_PORT", "5501")
    monkeypatch.setitem(sys.modules, "boto3", types.SimpleNamespace(client=None))
    monkeypatch.setitem(
        sys.modules,
        "botocore.config",
        types.SimpleNamespace(Config=lambda **kwargs: kwargs),
    )

    bootstrap_mod = importlib.import_module("scripts.nitro.enclave_bootstrap")
    specs = bootstrap_mod.build_forwarder_specs()

    assert [spec.name for spec in specs] == [
        "vsock-app-5000",
        "tcp-egress-3128",
        "tcp-kms-8000",
        "tcp-log-5501",
    ]
    assert specs[3].ready_host == "127.0.0.1"
    assert specs[3].ready_port == 5501


def test_relay_app_output_writes_to_file_and_socket(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "boto3", types.SimpleNamespace(client=None))
    monkeypatch.setitem(
        sys.modules,
        "botocore.config",
        types.SimpleNamespace(Config=lambda **kwargs: kwargs),
    )
    bootstrap_mod = importlib.import_module("scripts.nitro.enclave_bootstrap")
    received: list[bytes] = []

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)

    def _accept() -> None:
        conn, _addr = listener.accept()
        with conn:
            while True:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                received.append(chunk)

    thread = threading.Thread(target=_accept, daemon=True)
    thread.start()

    log_path = tmp_path / "gunicorn.log"
    try:
        bootstrap_mod.relay_app_output(
            io.BytesIO(b"first line\nsecond line\n"),
            log_path=log_path,
            tcp_host="127.0.0.1",
            tcp_port=listener.getsockname()[1],
        )
    finally:
        listener.close()
        thread.join(timeout=2)

    assert log_path.read_text(encoding="utf-8") == "first line\nsecond line\n"
    assert b"".join(received) == b"first line\nsecond line\n"


def test_ensure_forwarders_running_restarts_dead_forwarder(monkeypatch):
    monkeypatch.setitem(sys.modules, "boto3", types.SimpleNamespace(client=None))
    monkeypatch.setitem(
        sys.modules,
        "botocore.config",
        types.SimpleNamespace(Config=lambda **kwargs: kwargs),
    )
    bootstrap_mod = importlib.import_module("scripts.nitro.enclave_bootstrap")

    class _DeadProc:
        returncode = 17

        def poll(self):
            return self.returncode

    class _AliveProc:
        returncode = None

        def poll(self):
            return None

    restarted = _AliveProc()

    def fake_spawn(spec):
        assert spec.name == "tcp-egress-3128"
        return restarted

    monkeypatch.setattr(bootstrap_mod, "spawn_forwarder", fake_spawn)
    specs = [
        bootstrap_mod.ForwarderSpec(name="tcp-egress-3128", command=["python", "fwd"]),
    ]
    refreshed = bootstrap_mod.ensure_forwarders_running(specs, [_DeadProc()])

    assert refreshed == [restarted]
