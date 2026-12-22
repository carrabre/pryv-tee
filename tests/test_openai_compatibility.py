"""What OpenAI's own client libraries expect from /v1/chat/completions."""

import json

from test_redaction_requests import OPENAI, service  # noqa: F401  (the fixture)

import app as app_module


def _events(response):
    lines = [line.removeprefix("data: ") for line in response.get_data(as_text=True).splitlines() if line]
    assert lines[-1] == "[DONE]"
    return [json.loads(line) for line in lines[:-1]]


def test_answers_report_the_estimated_tokens(service):  # noqa: F811
    service.reply = ["Three short words"]

    answer = service.chat("One two three four", history=[{"role": "user", "content": "Hi"}]).get_json()
    assert answer["usage"] == {"prompt_tokens": 6, "completion_tokens": 3, "total_tokens": 9}  # "user: Hi" are two

    events = _events(service.chat("One two three four", stream=True, stream_options={"include_usage": True}))
    assert events[-1]["choices"] == [] and events[-2]["choices"][0]["finish_reason"] == "stop"
    assert events[-1]["usage"] == {"prompt_tokens": 4, "completion_tokens": 3, "total_tokens": 7}
    # Clients read choices[0] of every event unless they asked for the numbers.
    assert all(event["choices"] for event in _events(service.chat("One", stream=True)))


def test_reasoning_effort_has_its_openai_name_too(service, monkeypatch):  # noqa: F811
    efforts = []

    def stream(*_args, reasoning=None, **_kwargs):
        efforts.append(reasoning)
        return iter([["ok"]])

    monkeypatch.setattr(app_module, "stream_ai_response", stream)
    model = next(name for name in app_module.models if "high" in app_module.get_supported_reasoning_efforts(name))
    for body in ({"reasoning_effort": "high"}, {"reasoning": {"effort": "low"}, "reasoning_effort": "high"}):
        assert service.chat("Hello", model=model, **body).status_code == 200
    assert efforts == [{"effort": "high"}, {"effort": "low"}]
    assert service.chat("Hello", model=model, reasoning_effort="extreme").status_code == 400


def test_answers_are_never_cached_and_name_the_billed_request(service, monkeypatch):  # noqa: F811
    billed = []

    def charge(*, delta_microusd, request_id, **_kwargs):
        billed.append(request_id)
        return {"balance_microusd": 1_000_000}, {"id": "entry", "amount_microusd": delta_microusd}

    monkeypatch.setattr(app_module, "apply_api_balance_delta", charge)
    for body in ({}, {"stream": True}):
        response = service.chat("Hello", **body)
        response.get_data()
        assert "no-store" in response.headers["Cache-Control"]
        assert set(billed) == {response.headers["X-Request-Id"]}
        billed.clear()
