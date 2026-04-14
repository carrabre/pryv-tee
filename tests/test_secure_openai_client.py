from __future__ import annotations

import secure_openai_client as soc


def test_build_openai_timeout_uses_long_reasoning_defaults(monkeypatch):
    for env_name in (
        "OPENAI_CONNECT_TIMEOUT_S",
        "OPENAI_READ_TIMEOUT_S",
        "OPENAI_WRITE_TIMEOUT_S",
        "OPENAI_POOL_TIMEOUT_S",
    ):
        monkeypatch.delenv(env_name, raising=False)

    timeout = soc.build_openai_timeout()

    assert timeout.connect == soc.DEFAULT_OPENAI_CONNECT_TIMEOUT_S
    assert timeout.read == soc.DEFAULT_OPENAI_READ_TIMEOUT_S
    assert timeout.write == soc.DEFAULT_OPENAI_WRITE_TIMEOUT_S
    assert timeout.pool == soc.DEFAULT_OPENAI_POOL_TIMEOUT_S


def test_build_openai_timeout_honors_valid_env_overrides(monkeypatch):
    monkeypatch.setenv("OPENAI_CONNECT_TIMEOUT_S", "11")
    monkeypatch.setenv("OPENAI_READ_TIMEOUT_S", "601")
    monkeypatch.setenv("OPENAI_WRITE_TIMEOUT_S", "121")
    monkeypatch.setenv("OPENAI_POOL_TIMEOUT_S", "61")

    timeout = soc.build_openai_timeout()

    assert timeout.connect == 11.0
    assert timeout.read == 601.0
    assert timeout.write == 121.0
    assert timeout.pool == 61.0
