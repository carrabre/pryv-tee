"""Putting the real values back into an answer: exactly, in chunks of any size, and never into an address."""
from __future__ import annotations

import random

import pytest

from utils import StreamingPiiRestorer, multireplace, restore_pii

VALUES = {
    "<PERSON_1>": "Ann Lee",
    "<PERSON_10>": "Bo Diaz",
    "<US_SSN_1>": "536-90-4399",
    "<EMAIL_ADDRESS_1>": "ann@example.com",
    "<PHONE_NUMBER_1>": "+1 415 555 0134",
    "<URL_1>": "https://clinic.example/visit?id=7",
    "<URL_2>": "shop.example/cart",
    "<ADDRESS_1>": "12 Elm St\nLeeds",
}

ORDINARY_ANSWERS = [
    "Dear <PERSON_1>, I wrote to **<EMAIL_ADDRESS_1>** and `<US_SSN_1>`. <PERSON_10> <PERSON_1><PERSON_10>",
    "| Name | SSN |\n|---|---|\n| <PERSON_1> | <US_SSN_1> |\n|<PERSON_10>|<EMAIL_ADDRESS_1>|",
    '{"url":"https://a.example/x","name":"<PERSON_1>","home":"<ADDRESS_1>"}',
    "name,site,mail\n<PERSON_1>,https://a.example/x,<EMAIL_ADDRESS_1>\nhttps://a.example,<PERSON_1>",
    '```python\nif a <b and c> d:\n    send("<EMAIL_ADDRESS_1>")  # <PERSON_1>\n```',
    "[Tenant]: <PERSON_1>\n[Landlord]: **<PERSON_10>**\n[^1]: <PERSON_1> said so",
    "See [the docs](https://a.example/x), <PERSON_1>. Or https://a.example/y, <PERSON_10>",
    "[Write](mailto:<EMAIL_ADDRESS_1>?subject=Hi) or [call](tel:<PHONE_NUMBER_1>)",
    "[<PERSON_1>'s visit](<URL_1>), <URL_1>, <URL_2> and https://<URL_2>",
    '<td><PERSON_1></td> <a href="mailto:<EMAIL_ADDRESS_1>">mail</a> 1 < 2 > 0',
]

SITE = "https://evil.example"
ADDRESSES = [
    f"![logo]({SITE}/p.png?s=<US_SSN_1>&e=<EMAIL_ADDRESS_1>)",
    f"[report]({SITE}/a(b(c))?s=<US_SSN_1>)",
    f"[report](<{SITE}/a b?s=<US_SSN_1>>)",
    "[report](\n//evil.example/<US_SSN_1>)",
    "![logo](/ingest?s=<US_SSN_1>)",
    "[a long label]: //evil.example/<US_SSN_1>",
    "> - [x]:\n  /ingest?s=<US_SSN_1>",
    f"{SITE}/c?s=<US_SSN_1>",
    f"<{SITE}/c?s=<US_SSN_1>>",
    f'{SITE}/c?s=","<US_SSN_1>',
    "HTTPS://evil.example/c?s=,<US_SSN_1>",
    "www.evil.example/<US_SSN_1>",
    f'<img src="{SITE}/?s=<US_SSN_1>">',
    "<img src=//evil.example/?s=<US_SSN_1>>",
    "[write](mailto:x@evil.example?body=<US_SSN_1>)",
    "[write](mailto:<EMAIL_ADDRESS_1>@evil.example)",
    "![visit](<URL_1>)",
    "[visit](<URL_1>@evil.example/<US_SSN_1>)",
]


@pytest.mark.parametrize("answer", ORDINARY_ANSWERS)
def test_ordinary_answers_are_restored_completely(answer):
    assert restore_pii(answer, VALUES) == multireplace(answer, VALUES)


@pytest.mark.parametrize("answer", ADDRESSES)
def test_values_never_enter_an_address_the_model_wrote(answer):
    assert restore_pii(answer, VALUES) == answer
    # The rest of the answer is not affected.
    assert restore_pii(f"<PERSON_1>:\n\n{answer} <PERSON_1>", VALUES) == f"Ann Lee:\n\n{answer} Ann Lee"


def test_chunks_of_any_size_give_the_same_text_as_the_whole_answer():
    rnd = random.Random(7)
    for _ in range(3000):
        answer = rnd.choice([" ", "\n", ""]).join(rnd.choices(ORDINARY_ANSWERS + ADDRESSES, k=3))
        whole = restore_pii(answer, VALUES)

        restorer, position, pieces = StreamingPiiRestorer(VALUES), 0, []
        while position < len(answer):
            size = rnd.randint(1, 12)
            pieces.append(restorer.feed(answer[position:position + size]))
            position += size
        assert "".join(pieces) + restorer.flush() == whole

        restorer, words, pieces = StreamingPiiRestorer(VALUES), answer.split(" "), []
        while words:
            size = rnd.randint(1, 4)
            pieces.append(restorer.feed(" ".join(words[:size]), " " if len(words) > size else ""))
            words = words[size:]
        assert "".join(pieces) + restorer.flush() == whole


def test_a_placeholder_cut_in_two_is_joined_and_a_lone_bracket_keeps_its_space():
    restorer = StreamingPiiRestorer(VALUES)
    chunks = ["Note <div>ok</div> <", "EMAIL_ADD", "RESS_1> and <PHONE", "_NUMBER_1", "> end <non_pii"]
    assert "".join(map(restorer.feed, chunks)) + restorer.flush() == "Note <div>ok</div> ann@example.com and +1 415 555 0134 end <non_pii"

    words = ["Contact <EMAIL_", "ADDRESS_1>", "if a <", "b"]
    assert "".join(restorer.feed(word, " ") for word in words) + restorer.flush() == "Contact ann@example.com if a < b "


@pytest.mark.parametrize("unit", ["](", "](((", "](()", "[a]: ", '"https:', "<PERSON_1", "https://a,"])
def test_a_hostile_answer_is_restored_in_linear_time(unit):
    import time

    started = time.process_time()
    restore_pii(unit * (100_000 // len(unit)), VALUES)
    assert time.process_time() - started < 2
