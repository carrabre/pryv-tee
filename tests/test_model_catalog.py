"""The catalogue against the providers' own pages, read on 22 December 2026.

Prices are USD per million tokens at the standard rate, and they feed billing. When a provider changes
one, change it here and in models.py together, with the new date. The older GPT models, and what OpenAI
charges for input it has read before, were read on 30 December 2026.

- OpenAI: https://developers.openai.com/api/docs/pricing, /api/docs/models/<id> and, for the levels,
  /api/docs/guides/reasoning and /api/docs/guides/deployment-checklist
- Anthropic: https://platform.claude.com/docs/en/about-claude/pricing and
  https://platform.claude.com/docs/en/build-with-claude/effort
- Google: https://aistudio.google.com/docs/pricing and https://aistudio.google.com/docs/thinking
- xAI: https://docs.grok.com/developers/pricing and /developers/models/<id>
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import ai_functions
import models
import utils

LOW_TO_MAX = ["low", "medium", "high", "xhigh", "max"]
LOW_TO_XHIGH = ["low", "medium", "high", "xhigh"]
LOW_TO_HIGH = ["low", "medium", "high"]

# id: input, output, (longest input at that price, input, output beyond it), levels, level without a setting.
# GPT-6.1 Terra, GPT-6 Luna and Grok 4.3 also take "none", which Pryv does not offer.
OFFICIAL = {
    "gpt-6.3-astra": (8.00, 40.00, (272_000, 16.00, 60.00), LOW_TO_MAX, "medium"),
    "gpt-6.2-sol": (2.00, 10.00, (272_000, 4.00, 15.00), LOW_TO_MAX, "medium"),
    "gpt-6.1-terra": (1.00, 5.00, (272_000, 2.00, 7.50), LOW_TO_MAX, "medium"),
    "gpt-6-luna": (0.10, 0.50, (272_000, 0.20, 0.75), LOW_TO_MAX, "medium"),
    "gpt-5.6-sol": (5.00, 30.00, (272_000, 10.00, 45.00), LOW_TO_MAX, "medium"),
    "gpt-5.6-terra": (2.00, 12.00, (272_000, 4.00, 18.00), LOW_TO_MAX, "medium"),
    "gpt-5.5": (5.00, 30.00, (272_000, 10.00, 45.00), LOW_TO_XHIGH, "medium"),
    "gpt-5.1": (1.25, 10.00, None, LOW_TO_HIGH, "none"),
    "gpt-4.1": (2.00, 8.00, None, [], "none"),
    "gpt-4o-2024-11-20": (2.50, 10.00, None, [], "none"),
    "claude-fable-5-2": (8.00, 40.00, None, LOW_TO_MAX, "high"),
    "claude-opus-5-6": (4.00, 20.00, None, LOW_TO_MAX, "medium"),
    "claude-opus-5-5": (4.00, 20.00, None, LOW_TO_MAX, "medium"),
    "claude-sonnet-5-6": (2.00, 10.00, None, LOW_TO_MAX, "medium"),
    "claude-sonnet-5-5": (2.00, 10.00, None, LOW_TO_MAX, "high"),
    "claude-haiku-5-5": (0.10, 0.50, (100_000, 0.50, 2.50), LOW_TO_MAX, "medium"),
    "gemini-4-carbon": (4.00, 20.00, None, ["low", "medium", "high"], "medium"),
    "gemini-4-neon": (3.00, 15.00, None, LOW_TO_XHIGH, "high"),
    "gemini-helium": (1.50, 7.50, None, ["minimal", *LOW_TO_XHIGH], "high"),
    "gemini-4-hydrogen": (1.50, 7.50, None, LOW_TO_XHIGH, "high"),
    "gemini-3.5-flash-lite": (0.30, 2.50, None, ["minimal", "low", "medium", "high"], "minimal"),
    "grok-4.7": (2.00, 6.00, (199_999, 4.00, 12.00), LOW_TO_XHIGH, "high"),
    "grok-4.3": (1.25, 2.50, (199_999, 2.50, 5.00), LOW_TO_XHIGH, "low"),
}

# OpenAI's prices for cached input.
CACHED = {
    "gpt-6.3-astra": 0.40, "gpt-6.2-sol": 0.10, "gpt-6.1-terra": 0.05, "gpt-6-luna": 0.01, "gpt-5.6-sol": 0.50,
    "gpt-5.6-terra": 0.20, "gpt-5.5": 0.50, "gpt-5.1": 0.125, "gpt-4.1": 0.50, "gpt-4o-2024-11-20": 1.25,
}

# What the provider charges for an older id today, or charged last if it has shut it down.
OLDER_PRICES = {
    "gpt-5.6": (5.00, 30.00),  # OpenAI's own alias of gpt-5.6-sol
    "gpt-5.6-luna": (0.20, 1.20),
    "gpt-5.5-pro": (30.00, 180.00),
    "gpt-5.4": (2.50, 15.00),
    "gpt-5.4-pro": (30.00, 180.00),
    "gpt-5.4-mini": (0.75, 4.50),
    "gpt-5.4-nano": (0.20, 1.25),
    "gpt-5.3": (1.75, 14.00),  # gpt-5.3-codex
    "gpt-5.2": (1.75, 14.00),
    "gpt-4o": (2.50, 10.00),
    "claude-opus-5": (5.00, 25.00),
    "claude-opus-4-7": (5.00, 25.00),
    "claude-opus-4-6": (5.00, 25.00),
    "claude-opus-4-5": (5.00, 25.00),
    "claude-sonnet-5": (2.00, 10.00),
    "claude-sonnet-4-6": (3.00, 15.00),
    "claude-sonnet-4-5": (3.00, 15.00),
    "claude-fable-5": (10.00, 50.00),
    "gemini-3.1-pro-preview": (2.00, 12.00),
    "gemini-3.1-pro": (2.00, 12.00),
    "gemini-3-pro-preview": (2.00, 12.00),
    # From 1 January 2027. Until then Google charges half for 3.8 Flash, which also answers for 2.5 Pro.
    "gemini-2.5-pro": (1.50, 7.50),
    "gemini-3.8-flash": (1.50, 7.50),
    "gemini-3-flash-preview": (0.50, 3.00),
    "gemini-2.5-flash": (0.30, 2.50),  # Google answers with, and charges for, 3.5 Flash-Lite
    "grok-4.6": (2.00, 6.00),
    "grok-4.5": (2.00, 6.00),
    # xAI answers these with, and charges them as, Grok 4.3.
    "grok-4-1-fast-reasoning": (1.25, 2.50),
    "grok-4-fast-reasoning": (1.25, 2.50),
    "grok-4": (1.25, 2.50),
}
# OpenAI names GPT-6.2 Sol as the successor. Its input costs more, its output the same or less. Documented.
DEARER_INPUT = {"gpt-5.2", "gpt-5.3"}


def test_prices_levels_and_defaults_are_the_providers():
    assert set(models.models) == set(OFFICIAL)
    for model_id, (input_price, output_price, long_context, levels, default) in OFFICIAL.items():
        spec = models.models[model_id]
        assert (spec["input_price"], spec["output_price"]) == (input_price, output_price), model_id
        listed = spec["long_context"]
        assert (tuple(listed.values()) if listed else None) == long_context, model_id
        assert (spec["reasoning_efforts"], spec["default_reasoning_effort"]) == (levels, default), model_id
        assert spec.get("cached_input_price") == CACHED.get(model_id), model_id
    assert models.DEFAULT_MODEL_ID == "gpt-6.2-sol"


def test_an_older_id_never_leads_to_a_dearer_model_unnoticed():
    assert set(models.LEGACY_MODEL_ALIASES) == set(OLDER_PRICES)
    for older, (input_price, output_price) in OLDER_PRICES.items():
        successor = models.models[models.LEGACY_MODEL_ALIASES[older]]
        assert successor["output_price"] <= output_price, older
        assert (successor["input_price"] <= input_price) != (older in DEARER_INPUT), older


def test_older_opus_ids_do_not_start_30_days_of_retention():
    # Anthropic requires 30-day retention for Fable 5.x and Opus 5.6. Opus 5.5 also works without it.
    for older, successor in models.LEGACY_MODEL_ALIASES.items():
        if "opus" in older:
            assert successor == "claude-opus-5-5", older


@pytest.mark.parametrize("model_id", list(OFFICIAL))
def test_long_requests_cost_what_the_provider_charges(model_id, monkeypatch):
    input_price, output_price, long_context, *_ = OFFICIAL[model_id]
    monkeypatch.setattr(ai_functions, "CONTEXT_TOKEN_BUDGET", 1_000_000)

    def price(kind, tokens, **kwargs):
        return ai_functions.calculate_price_for_text("", kind, model_id, token_count=tokens, **kwargs)

    limit, long_input, long_output = long_context or (900_000, input_price, output_price)
    assert price("input", limit) == pytest.approx(limit * input_price / 1e6)
    assert price("input", limit + 1) == pytest.approx((limit + 1) * long_input / 1e6)
    assert price("output", 1000) == pytest.approx(output_price / 1e3)
    assert price("output", 1000, prompt_tokens=limit) == pytest.approx(output_price / 1e3)
    assert price("output", 1000, prompt_tokens=limit + 1) == pytest.approx(long_output / 1e3)


def test_what_is_cut_off_before_sending_does_not_make_a_request_long():
    # 238,000 tokens of earlier messages are sent at most, fewer than where OpenAI's long prices begin.
    assert utils.CONTEXT_TOKEN_BUDGET < 272_000
    price = ai_functions.calculate_price_for_text("", "output", "gpt-6.2-sol", token_count=1000, prompt_tokens=500_000)
    assert price == pytest.approx(0.01)


# --- What is sent. The clients record it, so these need no key and no network.


class _Stream:
    """Enough of a Claude or a Responses stream."""

    def __init__(self, text="hello", stop_reason="end_turn"):
        self.text_stream = iter([text] if text else [])
        self._stop_reason = stop_reason

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def __iter__(self):
        return iter([SimpleNamespace(type="response.output_text.delta", delta="hello")])

    def until_done(self):
        return None

    def get_final_response(self):
        return SimpleNamespace(id="r", status="completed", usage=None, output=[])

    def get_final_message(self):
        return SimpleNamespace(content=[], stop_reason=self._stop_reason)


class _GeminiAnswer:
    status_code = 200

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def raise_for_status(self):
        return None

    def iter_bytes(self):
        yield b'data: {"candidates":[{"content":{"parts":[{"text":"hello"}]}}]}\n\n'

    def json(self):
        return {"candidates": [{"content": {"parts": [{"text": "hello"}]}}]}


@pytest.fixture
def sent(monkeypatch):
    """Every request body, in order. `sent.answer` is what Claude answers."""
    bodies = SimpleNamespace(all=[], answer=_Stream, timeouts=[])

    def record(answer):
        def call(**kwargs):
            bodies.all.append(kwargs)
            return answer()

        return call

    responses = SimpleNamespace(
        stream=record(_Stream), create=record(lambda: SimpleNamespace(output_text="hello", output=[], usage=None))
    )
    messages = SimpleNamespace(
        stream=record(lambda: bodies.answer()),
        create=record(lambda: SimpleNamespace(content=[SimpleNamespace(type="text", text="hello")])),
    )

    def gemini(*args, json=None, timeout=None, **_kwargs):
        bodies.all.append(json)
        bodies.timeouts.append(timeout)
        return _GeminiAnswer()

    monkeypatch.setattr(ai_functions, "create_secure_openai_client", lambda **_: SimpleNamespace(responses=responses))
    monkeypatch.setattr(ai_functions, "create_secure_anthropic_client", lambda **_: SimpleNamespace(messages=messages))
    monkeypatch.setattr(ai_functions, "ai_httpx", SimpleNamespace(stream=gemini, post=gemini))
    return bodies


def _ask(model_id, prompt="hi", **kwargs):
    return ["".join(words) for words in ai_functions.stream_ai_response(prompt, model_id, None, **kwargs)]


@pytest.mark.parametrize("model_id", list(OFFICIAL))
def test_every_level_arrives_as_the_provider_spells_it(sent, model_id):
    provider = models.models[model_id]["provider"]
    for effort in models.models[model_id]["reasoning_efforts"]:
        reasoning, invalid = models.normalize_reasoning_for_request(model_id, {"effort": effort})
        assert (reasoning, invalid) == ({"effort": effort}, False)
        assert _ask(model_id, reasoning=reasoning) == ["hello"]
        body = sent.all[-1]
        if provider in ("openai", "xai"):
            assert body["reasoning"] == {"effort": effort}
        elif provider == "anthropic":
            assert (body["thinking"], body["output_config"]) == ({"type": "adaptive"}, {"effort": effort})
        else:
            assert body["generationConfig"] == {"thinkingConfig": {"thinkingLevel": effort.upper()}}


@pytest.mark.parametrize("model_id", list(OFFICIAL))
def test_no_level_and_none_send_no_setting(sent, model_id):
    # Most of these models refuse to stop thinking, so "none" can only mean the provider's own default.
    for asked in (None, {"effort": "none"}):
        reasoning, invalid = models.normalize_reasoning_for_request(model_id, asked)
        assert (reasoning, invalid) == (None, False)
        _ask(model_id, reasoning=reasoning)
        assert not {"reasoning", "thinking", "output_config", "generationConfig"} & set(sent.all[-1])


@pytest.mark.parametrize("model_id", list(OFFICIAL))
def test_nothing_sent_is_kept_or_refused(sent, model_id):
    """No storage where the provider lets a request choose, no names, and no parameter that current models refuse."""
    provider = models.models[model_id]["provider"]
    parts = [{"type": "input_text", "text": "Read this."}, {"type": "input_csv", "text": "a,b", "file_name": "jane.csv"}]
    _ask(model_id, parts, tools=[{"type": "web_search"}], owner_user_id="usr_1", request_id="req_1")
    ai_functions.get_ai_response(model_id, [{"role": "user", "content": "hi"}], tools=[{"type": "web_search"}])
    assert len(sent.all) == 2
    for body in sent.all:
        assert body.get("store") is (None if provider == "anthropic" else False)
        assert not {"metadata", "user", "safety_identifier", "labels", "temperature", "top_p", "top_k"} & set(body)
        assert not any(private in json.dumps(body) for private in ("usr_1", "req_1", "jane.csv"))
        if provider == "xai":
            assert body["include"] == ["reasoning.encrypted_content"]
        if provider == "anthropic":
            # Later versions run code in a container that keeps data for up to 30 days.
            assert body["tools"] == [{"type": "web_search_20250305", "name": "web_search", "max_uses": 5}]


@pytest.mark.parametrize("ask", ["stream", "create"])
def test_grok_gets_pictures_and_text_in_the_parts_of_the_responses_api(sent, monkeypatch, ask):
    monkeypatch.setattr(ai_functions, "_pdf_pages_for_xai", lambda _pdf: ["UEFHRQ=="])
    parts = [
        {"type": "input_text", "text": "What is this?"},
        {"type": "input_csv", "text": "a,b"},
        {"type": "input_image", "image_url": "data:image/png;base64,iVBORw0KGgo=", "_pryv_image_redacted": True},
        {"type": "input_pdf", "base64": "JVBERi0xLjQK"},
    ]
    if ask == "stream":
        _ask("grok-4.7", parts)
    else:
        ai_functions.get_ai_response("grok-4.7", [{"role": "user", "content": parts}])
    content = sent.all[-1]["input"][-1]["content"]
    assert [part["type"] for part in content] == ["input_text", "input_text", "input_image", "input_image"]
    # A string, not the {"url": ...} of Chat Completions.
    assert all(part["image_url"].startswith("data:image/") for part in content[2:])


def test_claude_has_room_to_think_and_answer(sent):
    # Thinking counts toward max_tokens, and Claude thinks without a setting too.
    limits = {}
    for effort in (None, *LOW_TO_MAX):
        _ask("claude-opus-5-6", reasoning={"effort": effort} if effort else None)
        limits[effort] = sent.all[-1]["max_tokens"]
    assert limits == {None: 16_384, "low": 16_384, "medium": 16_384, "high": 64_000, "xhigh": 64_000, "max": 64_000}
    ai_functions.get_ai_response("claude-opus-5-6", [{"role": "user", "content": "hi"}], reasoning={"effort": "max"})
    assert sent.all[-1]["max_tokens"] <= 21_333  # more, and the SDK insists on streaming


@pytest.mark.parametrize("stop_reason", ["refusal", "max_tokens"])
def test_claude_without_an_answer_is_an_error_not_an_empty_answer(sent, stop_reason):
    sent.answer = lambda: _Stream(text="", stop_reason=stop_reason)
    with pytest.raises(RuntimeError, match=stop_reason):
        _ask("claude-sonnet-5-6")


def test_gemini_may_think_longer_than_a_minute_before_it_answers(sent):
    _ask("gemini-4-carbon", reasoning={"effort": "high"})
    assert sent.timeouts[-1].read >= 600


def test_a_closed_provider_leaves_the_catalogue():
    import json
    import os
    import subprocess
    import sys
    from pathlib import Path

    code = "import json, models; print(json.dumps([sorted({m['provider'] for m in models.models.values()}), models.public_model_catalog()]))"
    env = {**os.environ, "PRYV_CLOSED_PROVIDERS": "anthropic,google"}
    done = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).parents[1], env=env, capture_output=True, text=True, check=True)
    providers, catalogue = json.loads(done.stdout)
    assert providers == ["openai", "xai"]
    offered = {model["id"] for model in catalogue["models"]}
    assert "gpt-6.2-sol" in offered and set(catalogue["aliases"].values()) <= offered
