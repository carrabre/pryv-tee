"""Names that stay visible: those of public_names.txt, the model's own words and what the user decided to show."""

import pytest

import app as app_module
import public_names
from pii_recognizers import REDACTION_VISIBLE, get_aggressive_entities
from test_pii_local_model import _hidden, _use
from test_pii_preview import _make_payload, client, flask_app  # noqa: F401  (the fixtures)


@pytest.fixture
def names(monkeypatch):
    """A model that takes every one of these words for a name."""
    words = ("Taylor Swift Joe Goethe Goethes Faust Rilke Harper Lee Maria Schiller Anna Weber Elon Musk Martin Luther King Jr Dr "
             "Rewe Silvester Claude Ozempic Mickiewicza Adama Mann Lukas Brandner Seeblick Sol Luna Plus Fable Flash").split()
    # The stand-in cuts words into pieces of six letters.
    _use(monkeypatch, {word[i:i + 6]: "PERSON" for word in words for i in range(0, len(word), 6)} | {
        "大谷翔平の": "PERSON", "佐藤花子": "PERSON", "Sol과": "PERSON",
        "제미나이와": "PERSON", "그록": "PERSON", "グロック": "PERSON", "ジェミニ": "PERSON", "克勞德": "PERSON"})


@pytest.mark.parametrize("text", [
    "What are the best Taylor Swift songs?",
    "what did joe biden do",
    "What did Joe Biden do as president?",  # a detector may mark only half of the name
    "Fasse Goethes Faust zusammen.",
    "Schreib ein Gedicht im Stil von Rilke.",
    "Write about Dr. Martin Luther King Jr. in five sentences.",
    "Hat Rewe an Silvester offen?",
    "Is Claude better than ChatGPT?",
    "Is GPT-6.2 Sol better than GPT-6 Luna?",
    "Lohnt sich ChatGPT Plus, oder reicht Gemini 3.5 Flash?",
    "What does Claude Fable 5.2 cost?",
    "GPT-6.2 Sol과 GPT-6 Luna의 차이가 뭔가요?",
    "제미나이와 그록 중에 뭐가 더 좋아요?",
    "グロックとジェミニはどっちがいい？",
    "克勞德和 Grok 哪個比較好？",
    "What is Ozempic?",
    "Dzieła Adama Mickiewicza",
    "Wer siegte im Zweiten Weltkrieg?",
    "Was schenke ich meinem Freund zu Weihnachten?",
])
def test_names_that_the_world_knows_stay(names, text):
    assert _hidden(text) == text


@pytest.mark.parametrize(("text", "hidden"), [
    ("My name is Taylor Swift.", "Taylor Swift"),
    ("Dear Elon Musk,\nthe rent is late.", "Elon Musk"),
    ("Patient: Harper Lee, 41 years", "Harper Lee"),
    ("my boss Harper Lee is late again", "Harper Lee"),
    ("Mein Nachbar Elon Musk ist laut.", "Elon Musk"),
    ("Mail Harper Lee at harper.lee@example.com", "Harper Lee"),
    ("Kennst du Maria Schiller?", "Maria Schiller"),
    ("Anna Weber hat Diabetes.", "Anna Weber"),
    ("Is Claude late for dinner?", "Claude"),
    ("ChatGPT helped my daughter Luna with her homework.", "Luna"),
    ("I use GPT-6 at work. Luna Weber uses it, too.", "Luna Weber"),
    ("hi im Anna Weber", "Anna Weber"),
])
def test_somebodys_own_name_is_hidden(names, text, hidden):
    assert hidden not in _hidden(text), _hidden(text)


def test_the_list_has_names_of_the_world_and_not_those_of_many_people():
    listed, first_names = public_names._names()
    for name in ("Taylor Swift", "George Orwell", "Johann Wolfgang von Goethe", "Rewe", "대한항공", "大谷翔平"):
        assert public_names._key(name) in listed, name
    for name in ("Thomas Müller", "Michael Jackson", "Anna", "Emma", "Claude", "Maria", "Will Smith", "John Smith", "佐藤健"):
        assert public_names._key(name) not in listed, name
    assert {"maria", "john", "anna", "hans"} <= first_names


def test_the_models_own_words_and_shown_values_stay_visible(names):
    answer = "1. Lukas Brandner, painter\n2. Seeblick, 1723 N Halsted St, Chicago\nDear <PERSON_1>, …"
    text = "Tell me more about Lukas Brandner, Seeblick and Anna Weber. Is 1723 N Halsted St near 1724 N Halsted St?"
    token = REDACTION_VISIBLE.set(answer)
    try:
        clean = _hidden(text)
    finally:
        REDACTION_VISIBLE.reset(token)
    assert clean == "Tell me more about Lukas Brandner, Seeblick and <PERSON_1>. Is 1723 N Halsted St near <ADDRESS_1>?"
    assert "Brandner" not in _hidden(text) and "1723" not in _hidden(text)

    token = REDACTION_VISIBLE.set("Hartmann")
    try:
        assert _hidden("Ask Mann today") == "Ask <PERSON_1> today"  # only a part of a word that the model may see
    finally:
        REDACTION_VISIBLE.reset(token)


def test_the_chat_routes_take_visible_texts(client, monkeypatch):  # noqa: F811
    seen = []

    def record(prompt, entities=None, **_):
        seen.append(REDACTION_VISIBLE.get())
        return {"clean_prompt": prompt, "pii_parameters": {}}

    monkeypatch.setattr(app_module, "anonymize_prompt", record)
    payload = _make_payload(next(iter(app_module.models)))
    payload.pop("csvs", None)
    assert client.post("/pii/preview", json={**payload, "visible": ["Lukas Brandner", "Seeblick"]}).status_code == 200
    assert client.post("/pii/preview", json=payload).status_code == 200
    assert seen == ["Lukas Brandner\nSeeblick", ""]
    for wrong in ("Lukas Brandner", [1], {"text": True}):
        assert client.post("/pii/preview", json={**payload, "visible": wrong}).get_json()["code"] == "INVALID_VISIBLE_TEXTS"
    assert REDACTION_VISIBLE.get() == ""


def test_the_rules_alone_keep_the_names_too():
    assert "PERSON" in get_aggressive_entities()
    assert _hidden("Write a summary of Don Quijote.") == "Write a summary of Don Quijote."
