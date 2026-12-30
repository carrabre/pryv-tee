"""Free answers without a plan (free_answers.py), and what an answer costs (ai_functions.take_answer_cost)."""

import json
import threading
import time
import uuid
from types import SimpleNamespace

import pytest

import ai_functions
import app as app_module
import free_answers
import pinata
from test_billing_integrity import USER, _subscribe, _wait_for, env  # noqa: F401


TRIAL, ASTRA, OLDER, DAILY = free_answers.OFFERS


@pytest.fixture(autouse=True)
def settings(monkeypatch, tmp_path):
    monkeypatch.setenv("PRYV_WALLET_AUTH_STATE_DIR", str(tmp_path / "auth"))
    monkeypatch.setenv("PRYV_FREE_ANSWERS", "2")
    monkeypatch.setenv("PRYV_FREE_ANSWERS_A_DAY", "5")
    monkeypatch.setenv("PRYV_FREE_LUNA_ANSWERS", "3")
    monkeypatch.setenv("PRYV_FREE_LUNA_ANSWERS_A_DAY", "4")


def _user(**changes) -> dict:
    return {"period_begin_time": int(time.time() * 1000), "requests_by_model": {}, "usd_spent_in_period": 0, **changes}


def _left(account: str = "a", **changes) -> tuple[int, int]:
    left = free_answers.left(account, _user(**changes))
    return left["freeAnswersLeft"], left["freeDailyLeft"]


def _claims(offer, accounts: str) -> list[bool]:
    return [free_answers.claim(offer, account, _user()) for account in accounts]


def test_an_account_gets_a_few_and_everybody_together_a_limited_number(monkeypatch):
    assert _claims(TRIAL, "aaa") == [True, True, False]
    assert _left("a") == (0, 3) and _left("b") == (2, 3)
    assert _claims(TRIAL, "bbcc") == [True, True, True, False]  # five a day
    assert _left("d") == (0, 3)
    tomorrow = free_answers._today() + 1
    monkeypatch.setattr(free_answers, "_today", lambda: tomorrow)
    assert _claims(TRIAL, "da") == [True, False]


def test_the_small_model_answers_again_every_day(monkeypatch):
    assert _claims(DAILY, "aaaa") == [True, True, True, False]
    assert _left("a") == (2, 0)
    assert _claims(DAILY, "bb") == [True, False]  # four a day
    tomorrow = free_answers._today() + 1
    monkeypatch.setattr(free_answers, "_today", lambda: tomorrow)
    assert _left("a") == (2, 3) and _claims(DAILY, "a") == [True]


def test_the_largest_model_answers_once(monkeypatch):
    assert free_answers.left("a", _user())["freeAstraLeft"] == 0
    assert "needs a plan" in free_answers.refusal({}, "gpt-6.3-astra", None, free_answers.left("a", _user()))
    monkeypatch.setenv("PRYV_FREE_ASTRA_ANSWERS", "1")
    monkeypatch.setenv("PRYV_FREE_ASTRA_ANSWERS_A_DAY", "2")
    assert free_answers.refusal({}, "gpt-6.3-astra", None, free_answers.left("a", _user())) is None
    assert _claims(ASTRA, "aabc") == [True, False, True, False]  # two a day
    assert _left("a") == (2, 3)
    assert "no free answer from GPT 6.3 Astra left" in free_answers.refusal(
        {}, "gpt-6.3-astra", None, free_answers.left("a", _user()))
    tomorrow = free_answers._today() + 1
    monkeypatch.setattr(free_answers, "_today", lambda: tomorrow)
    assert free_answers.left("c", _user())["freeAstraLeft"] == 1
    assert free_answers.left("c", _user(requests_by_model={"gpt-6.3-astra": 1}))["freeAstraLeft"] == 0


def test_the_older_models_have_answers_of_their_own(monkeypatch):
    assert "needs a plan" in free_answers.refusal({}, "gpt-5.6-sol", None, free_answers.left("a", _user()))
    monkeypatch.setenv("PRYV_FREE_OLDER_ANSWERS", "2")
    monkeypatch.setenv("PRYV_FREE_OLDER_ANSWERS_A_DAY", "9")
    for model in ("gpt-5.6-sol", "gpt-5.1", "gpt-4.1", "gpt-4o-2024-11-20"):
        assert free_answers.offer_of(model) is OLDER
        assert free_answers.refusal({}, model, None, free_answers.left("a", _user())) is None
    assert _claims(OLDER, "aaa") == [True, True, False]
    assert _left("a") == (2, 3)
    assert "older GPT model" in free_answers.refusal({}, "gpt-5.1", None, free_answers.left("a", _user()))
    assert free_answers.left("b", _user(requests_by_model={"gpt-5.6-sol": 1}))["freeOlderLeft"] == 1


def test_they_are_off_by_default(monkeypatch):
    for name in ("PRYV_FREE_ANSWERS", "PRYV_FREE_LUNA_ANSWERS_A_DAY"):
        monkeypatch.setenv(name, "")
    assert _left() == (0, 0) and _claims(TRIAL, "a") == _claims(DAILY, "a") == [False]
    assert not free_answers.offered()


def test_booked_answers_count_after_a_restart_and_for_a_month():
    assert _left(requests_by_model={"gpt-6.2-sol": 1}) == (1, 3)
    assert _left(requests_by_model={"gpt-6.2-sol": 1, "grok-4.3": 8, "gpt-6-luna": 9}) == (0, 3)
    long_ago = int(time.time() * 1000) - 31 * 24 * 60 * 60 * 1000
    assert _left(requests_by_model={"gpt-6.2-sol": 9}, period_begin_time=long_ago) == (2, 3)


def test_requests_at_the_same_time_cannot_take_the_same_one():
    taken = []
    threads = [threading.Thread(target=lambda: taken.extend(_claims(TRIAL, "a"))) for _ in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(taken) == [False] * 10 + [True] * 2


def test_a_failed_answer_is_given_back_but_counts_for_the_day():
    assert _claims(DAILY, "a") == _claims(TRIAL, "a") == [True]
    free_answers.give_back(TRIAL, "a")
    assert _left("a") == (2, 2)
    assert _claims(TRIAL, "bbcca") == [True, True, True, True, False]


@pytest.mark.parametrize("request_, model, effort, word", [
    ({}, "gpt-6.2-sol", "low", None), ({}, "gpt-6-luna", None, None), ({}, "grok-4.3", "low", None),
    ({}, "gpt-6.3-astra", "low", "model"), ({"tools": [{"type": "web_search"}]}, "gpt-6.2-sol", "low", "Web search"),
    ({"images": [{}]}, "gpt-6.2-sol", "low", "Files"), ({"pdfs": [{}]}, "gpt-6-luna", "low", "Files"),
    ({}, "gpt-6.2-sol", "high", "thinking"),
    ({"message": {"content": "x" * 4000}}, "gpt-6-luna", "low", None),
    ({"message": {"content": "x" * 4001}}, "gpt-6-luna", "low", "4,000 characters"),
    ({"context": "x" * 40_000}, "gpt-6.2-sol", "low", None),
    ({"context": "x" * 40_001}, "gpt-6.2-sol", "low", "conversation"),
    ({"context": ["x" * 40_001]}, "gpt-6-luna", "low", "conversation"),
])
def test_only_short_text_is_free(request_, model, effort, word):
    remaining = {"freeAnswersLeft": 1, "freeDailyLeft": 1}
    said = free_answers.refusal(request_, model, {"effort": effort} if effort else None, remaining)
    assert said is None if word is None else word in said


def test_the_other_offer_is_named_when_one_is_used_up():
    said = free_answers.refusal({}, "grok-4.3", None, {"freeAnswersLeft": 0, "freeDailyLeft": 1})
    assert "GPT 6 Luna still answers" in said
    said = free_answers.refusal({}, "gpt-6-luna", None, {"freeAnswersLeft": 1, "freeDailyLeft": 0})
    assert "for today" in said


def _ask(env, answer=("Hello", "there"), **changes):  # noqa: F811
    env.monkeypatch.setattr(app_module, "_require_user_auth", lambda user_id, **_kwargs: (user_id, None))
    env.monkeypatch.setattr(app_module, "_strict_preview", lambda: False)

    def stream(*_args, **_kwargs):
        if isinstance(answer, Exception):
            raise answer
        yield list(answer)

    env.monkeypatch.setattr(app_module, "stream_ai_response", stream)
    message = {"id": str(uuid.uuid4()), "content": "What is new?", "role": "user", "createdAt": int(time.time() * 1000)}
    response = env.client.post("/prompt", json={
        "message": message, "modelId": "gpt-6.2-sol", "userId": USER, "chatId": str(uuid.uuid4()), "noSave": True, **changes})
    lines = [json.loads(line) for line in response.get_data(as_text=True).splitlines() if line.strip()]
    return response.status_code, lines


def _requests(env) -> int:  # noqa: F811
    pinata._forget_cached_profile(USER)
    with env.app.app_context():
        return sum(pinata.get_user(USER)[0]["requests_by_model"].values())


def test_somebody_without_a_plan_can_ask_twice(env):  # noqa: F811
    status, lines = _ask(env)
    assert status == 200 and lines[-1]["complete"] and lines[-1]["freeAnswersLeft"] == 1
    status, lines = _ask(env, modelId="gpt-6.3-astra")
    assert status == 402 and lines[0]["freeAnswersLeft"] == 1 and "model needs a plan" in lines[0]["error"]
    status, lines = _ask(env)
    assert status == 200 and lines[-1]["freeAnswersLeft"] == 0
    status, lines = _ask(env)
    assert status == 402 and lines[0]["code"] == "SUBSCRIPTION_REQUIRED" and lines[0]["freeAnswersLeft"] == 0
    assert lines[0]["freeDailyLeft"] == 3 and "GPT 6 Luna still answers" in lines[0]["error"]
    status, lines = _ask(env, modelId="gpt-6-luna")
    assert status == 200 and (lines[-1]["freeAnswersLeft"], lines[-1]["freeDailyLeft"]) == (0, 2)
    _wait_for(lambda: _requests(env) == 3)


def test_a_free_answer_ends_at_its_own_limit(env):  # noqa: F811
    env.monkeypatch.setattr(app_module, "calculate_price_for_text", lambda text, *_a, **_k: 0.004 * len(text.split()[:1]))
    status, lines = _ask(env, answer=("one",))
    assert status == 200 and "limitReached" not in lines[-1]
    env.monkeypatch.setattr(app_module, "calculate_price_for_text", lambda *_a, **_k: 0.006)
    status, lines = _ask(env, answer=("one",))
    assert status == 200 and lines[-1]["limitReached"] is True
    env.monkeypatch.setattr(app_module, "calculate_price_for_text", lambda *_a, **_k: 1.0)
    pinata._forget_cached_profile(USER)


def test_a_provider_error_costs_no_free_answer(env):  # noqa: F811
    _status, lines = _ask(env, answer=RuntimeError("down"))
    assert "error" in lines[-1]
    status, lines = _ask(env)
    assert status == 200 and lines[-1]["freeAnswersLeft"] == 1


def _shown(env) -> dict:  # noqa: F811
    env.monkeypatch.setattr(app_module, "_require_user_auth", lambda user_id, **_kwargs: (user_id, None))
    return env.client.get(f"/user?userHash={USER}").get_json()["user"]


def test_a_plan_does_not_use_them(env):  # noqa: F811
    shown = _shown(env)
    assert (shown["freeAnswersLeft"], shown["freeDailyLeft"]) == (2, 3)
    _subscribe(env, "sub_1", tier="basic")
    status, lines = _ask(env)
    assert status == 200 and "freeAnswersLeft" not in lines[-1]
    assert _left(USER) == (2, 3)
    with env.app.app_context():  # an account record that lags behind the plan
        user, file_id = pinata.get_user(USER)
        pinata.save_user({**user, "tier": "free"}, USER, file_id)
    pinata._forget_cached_profile(USER)
    assert "freeAnswersLeft" not in _shown(env)


def _finished(read: int, written: int, output=()):
    usage = SimpleNamespace(input_tokens=read, output_tokens=written, total_tokens=read + written)
    return SimpleNamespace(type="response.completed", response=SimpleNamespace(usage=usage, output=list(output)))


def test_an_answer_costs_what_the_provider_counted():
    searches = [SimpleNamespace(type="web_search_call"), SimpleNamespace(type="reasoning"), SimpleNamespace(type="message")]
    ai_functions._note_answer_cost("r1", "gpt-6.2-sol", _finished(1_000_000 // 10, 1_000_000 // 100, searches))
    assert ai_functions.take_answer_cost("r1") == pytest.approx(0.2 + 0.1 + ai_functions.SEARCH_USD)
    assert ai_functions.take_answer_cost("r1") == 0  # once
    xai = _finished(7227, 977)  # with 11 posts from X, as the API answered on 2026-12-29
    xai.response.usage.cost_in_usd_ticks = 624_442_500
    ai_functions._note_answer_cost("r3", "grok-4.3", xai)
    assert ai_functions.take_answer_cost("r3") == pytest.approx(0.06244425)
    # Earlier messages of a chat, which OpenAI has read before, cost less, and keeping the new ones a quarter more.
    chat = _finished(100_000, 0)
    chat.response.usage.input_tokens_details = {"cached_tokens": 80_000, "cache_write_tokens": 15_000}
    ai_functions._note_answer_cost("r4", "gpt-5.6-sol", chat)
    assert ai_functions.take_answer_cost("r4") == pytest.approx(0.08 * 0.50 + 0.015 * 6.25 + 0.005 * 5.00)
    ai_functions._note_answer_cost("r2", "gpt-6.2-sol", SimpleNamespace(type="response.completed", response=None))
    assert ai_functions.take_answer_cost("r2") == 0 and ai_functions.take_answer_cost(None) == 0


def test_the_plan_pays_for_what_no_text_shows(env):  # noqa: F811
    _subscribe(env, "sub_1", tier="basic")
    env.monkeypatch.setattr(app_module, "take_answer_cost", lambda _request_id: 0.5)
    assert _ask(env)[0] == 200

    def spent() -> float:
        pinata._forget_cached_profile(USER)
        with env.app.app_context():
            return pinata.get_user(USER)[0]["usd_spent_in_period"]

    _wait_for(lambda: spent() == pytest.approx(0.5))
