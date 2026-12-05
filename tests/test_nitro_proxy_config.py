import importlib
import sys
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


def test_build_forwarder_specs_ignores_log_bridge_env(monkeypatch):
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
    ]


def test_normalize_app_command_strips_logging_flags(monkeypatch):
    monkeypatch.setitem(sys.modules, "boto3", types.SimpleNamespace(client=None))
    monkeypatch.setitem(
        sys.modules,
        "botocore.config",
        types.SimpleNamespace(Config=lambda **kwargs: kwargs),
    )
    bootstrap_mod = importlib.import_module("scripts.nitro.enclave_bootstrap")
    monkeypatch.setenv("APP_PORT", "5000")
    monkeypatch.setenv("NITRO_REQUIRE_ENCLAVE_TLS", "1")
    monkeypatch.setenv("NITRO_TLS_CERT_PATH", "/tmp/nitro/runtime/tls/fullchain.pem")
    monkeypatch.setenv("NITRO_TLS_KEY_PATH", "/tmp/nitro/runtime/tls/private-key.pem")
    monkeypatch.setenv("PATH", "/usr/local/bin:/usr/bin:/bin")
    monkeypatch.setattr(
        bootstrap_mod,
        "resolve_executable",
        lambda executable: f"/usr/local/bin/{executable}",
    )

    normalized = bootstrap_mod.normalize_app_command(
        [
            "gunicorn",
            "--log-level",
            "debug",
            "--access-logfile",
            "-",
            "--error-logfile",
            "-",
            "--capture-output",
            "--certfile",
            "/tmp/attacker-cert.pem",
            "--keyfile=/tmp/attacker-key.pem",
            "-b",
            "0.0.0.0:9999",
            "wsgi:app",
        ]
    )

    assert "--capture-output" not in normalized
    assert normalized.count("--log-level") == 1
    assert normalized[normalized.index("--log-level") + 1] == "critical"
    assert normalized[normalized.index("--access-logfile") + 1] == "/dev/null"
    assert normalized[normalized.index("--error-logfile") + 1] == "/dev/null"
    assert normalized.count("--certfile") == 1
    assert normalized[normalized.index("--certfile") + 1] == "/tmp/nitro/runtime/tls/fullchain.pem"
    assert normalized.count("--keyfile") == 1
    assert normalized[normalized.index("--keyfile") + 1] == "/tmp/nitro/runtime/tls/private-key.pem"
    bind_index = normalized.index("-b")
    assert normalized[bind_index + 1] == "127.0.0.1:5000"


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


def test_http_connect_proxy_restores_blocking_mode_for_established_tunnel(monkeypatch):
    proxy_mod = importlib.import_module("scripts.nitro.http_connect_proxy")

    class _FakeSocket:
        def __init__(self):
            self.timeout = None
            self.timeouts = []
            self.sent = []
            self.closed = False

        def settimeout(self, value):
            self.timeout = value
            self.timeouts.append(value)

        def sendall(self, data):
            self.sent.append(data)

        def close(self):
            self.closed = True

    client = _FakeSocket()
    upstream = _FakeSocket()
    client.settimeout(10)
    upstream.settimeout(10)
    pump_calls = []

    monkeypatch.setattr(
        proxy_mod,
        "recv_headers",
        lambda _client: b"CONNECT api.openai.com:443 HTTP/1.1\r\nHost: api.openai.com:443\r\n\r\n",
    )
    monkeypatch.setattr(proxy_mod.socket, "create_connection", lambda address, timeout=10: upstream)
    monkeypatch.setattr(
        proxy_mod,
        "pump_bidirectional",
        lambda left, right: pump_calls.append((left.timeout, right.timeout)),
    )

    proxy_mod.handle_client(client, ("127.0.0.1", 4242), {443})

    assert client.sent == [b"HTTP/1.1 200 Connection Established\r\n\r\n"]
    assert pump_calls == [(None, None)]
    assert client.timeouts[-1] is None
    assert upstream.timeouts[-1] is None
