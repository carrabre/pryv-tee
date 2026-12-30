"""OpenAI reads a conversation from its cache (ai_functions._marked_conversation)."""

import pytest

import ai_functions

END = "New message from the user:"
TURNS = ["User: Who wrote Faust?\nAssistant: Goethe.", "User: When?\nAssistant: In 1808.\n\nPart two came later."]


def sent(context, prompt="Go on", model_id="gpt-6.2-sol"):
    return ai_functions._build_openai_responses_request_kwargs(
        clean_prompt=prompt, context=context, model_id=model_id, include_attachments=False)


def parts(kwargs):
    return kwargs["input"][-1]["content"]


def marked(kwargs):
    return [part["text"] for part in parts(kwargs) if "prompt_cache_breakpoint" in part]


@pytest.mark.parametrize("model_id", ["gpt-6.3-astra", "gpt-6.2-sol", "gpt-6-luna", "gpt-5.6-sol"])
def test_the_model_reads_the_same_text_with_a_mark_after_each_exchange(model_id):
    context = "\n".join([*TURNS, END])
    kwargs = sent(context, model_id=model_id)
    assert "".join(part["text"] for part in parts(kwargs)) == f"{context}\n\nGo on"
    assert marked(kwargs) == [TURNS[0], f"\n{TURNS[1]}"]
    assert kwargs["extra_body"] == {"prompt_cache_options": {"mode": "explicit"}}


def test_the_marks_stay_where_they_were_when_the_conversation_goes_on():
    before = marked(sent("\n".join([*TURNS, END])))
    after = marked(sent("\n".join([*TURNS, "User: Go on\nAssistant: Part two is from 1832.", END]), "Thanks"))
    assert after[: len(before)] == before and len(after) == len(before) + 1


def test_a_first_message_is_not_kept():
    kwargs = sent(None, "Hello")
    assert kwargs["input"] == "Hello" and kwargs["extra_body"] == {"prompt_cache_options": {"mode": "explicit"}}


def test_a_file_comes_after_the_conversation():
    kwargs = sent("\n".join([*TURNS, END]), [{"type": "input_text", "text": "Compare"}, {"type": "input_pdf", "base64": "AAAA"}])
    assert [message["role"] for message in kwargs["input"]] == ["system", "user"]
    assert [part["type"] for part in parts(kwargs)][-3:] == ["input_text", "input_text", "input_file"]
    assert marked(kwargs) == [TURNS[0], f"\n{TURNS[1]}"]


@pytest.mark.parametrize("model_id", ["gpt-5.5", "gpt-5.1", "gpt-4.1", "gpt-4o-2024-11-20"])
def test_older_models_know_no_marks(model_id):
    context = "\n".join([*TURNS, END])
    kwargs = sent(context, model_id=model_id)
    assert kwargs["input"] == f"{context}\n\nGo on" and "extra_body" not in kwargs
