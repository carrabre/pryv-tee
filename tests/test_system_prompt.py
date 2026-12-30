"""The instructions for the models (utils.system_prompt)."""

from datetime import datetime, timezone

import pytest

import ai_functions
import utils

SEARCH = [{"type": "web_search"}]


def test_the_models_learn_the_date_and_whether_they_can_look_things_up():
    now = datetime.now(timezone.utc)
    plain, search = utils.system_prompt(), utils.system_prompt(SEARCH)
    for text in (plain, search):
        assert f"{now:%A, %B} {now.day}, {now.year}" in text and "only those that are in the user's text" in text
    assert "instead of guessing" in plain and "instead of guessing" not in search


@pytest.mark.parametrize("model_id", ["gpt-6.2-sol", "gpt-6-luna"])
@pytest.mark.parametrize("prompt", ["Hello", [{"type": "text", "text": "Hello"}]])
def test_openai_gets_them(model_id, prompt):
    def sent(tools):
        kwargs = ai_functions._build_openai_responses_request_kwargs(
            clean_prompt=prompt, context=None, model_id=model_id, tools=tools, include_attachments=False)
        return str(kwargs.get("instructions") or kwargs["input"])

    assert "instead of guessing" in sent(None) and "instead of guessing" not in sent(SEARCH)
    assert str(datetime.now(timezone.utc).year) in sent(None)


@pytest.mark.parametrize("model_id", ["gpt-5.6-sol", "gpt-4o-2024-11-20"])
@pytest.mark.parametrize("as_parts", [False, True])
def test_an_older_model_hears_about_pryv_only_when_a_detail_is_hidden(model_id, as_parts):
    def sent(prompt, context=None, model_id=model_id):
        kwargs = ai_functions._build_openai_responses_request_kwargs(
            clean_prompt=[{"type": "input_text", "text": prompt}] if as_parts else prompt,
            context=context, model_id=model_id, include_attachments=False)
        return str(kwargs.get("instructions") or kwargs["input"][0])

    assert "Pryv" not in sent("Hello") and "Today is" in sent("Hello") and "instead of guessing" in sent("Hello")
    for prompt, context in (("Write to <PERSON_1>", None), ("Go on", "You wrote: Hi <PERSON_1>")):
        assert "labels for details" in sent(prompt, context)
    assert "Pryv" in sent("Hello", model_id="gpt-6.2-sol")
