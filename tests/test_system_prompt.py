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
