"""Redaction stays bounded, forgets what people typed, and finds the same values in long texts as in short ones."""
from __future__ import annotations

import base64
import contextvars
import gc
import io
import json
import random
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pypdfium2
import pytest
import regex
from PIL import Image, ImageDraw, ImageFont

import app as app_module
import image_ocr
import pii_recognizers
import utils
from ai_functions import anonymize_prompt, get_analyzer
from pii_recognizers import analyze_private_text, get_aggressive_entities
from test_redaction_requests import service  # noqa: F401 (a fixture)

WORDS = "the garden was quiet and the train left early so we walked home along the river and talked about lunch".split()


def _prose(length: int, seed: int = 1) -> str:
    words = random.Random(seed)
    return " ".join(words.choice(WORDS) for _ in range(length // 5))


def _finder(pattern, seen=None):
    def analyze(text, **_):
        if seen is not None:
            seen.append(text)
        return [SimpleNamespace(start=m.start(), end=m.end(), entity_type="ID", score=1.0) for m in re.finditer(pattern, text)]
    return SimpleNamespace(analyze=analyze, registry=SimpleNamespace(recognizers=[]))


def _as(account, function, deadline=None):
    def run():
        pii_recognizers.REDACTION_ACCOUNT.set(account)
        pii_recognizers.REDACTION_DEADLINE.set(deadline)
        return function()
    return contextvars.copy_context().run(run)


# Time and memory grow with the text, not with its square


@pytest.mark.parametrize("mark", [".", "(", "_", "…", "!?", "(.)"])
def test_a_long_row_of_marks_is_cheap_and_hides_nothing_less(mark):
    anonymize_prompt("warm up", get_aggressive_entities())
    text = "Name " + mark * (2000 // len(mark)) + " see docs.example.com/a and ..example.org, or ann@example.com"
    started = time.process_time()
    result = anonymize_prompt(text, get_aggressive_entities())
    assert time.process_time() - started < 0.3  # dots took 13 seconds, brackets 0.4
    assert "example" not in result["clean_prompt"]


@pytest.mark.parametrize("unit", ["pass=", "eyJabcdefgh-"])
def test_a_long_line_that_repeats_the_start_of_a_secret_takes_time_in_proportion(unit):
    def seconds(length):
        started = time.process_time()
        anonymize_prompt(unit * (length // len(unit)), get_aggressive_entities())
        return time.process_time() - started

    seconds(5000)
    assert seconds(80_000) < 8 * seconds(20_000)  # 4 times the text took 14 and 9 times as long


def test_the_deadline_also_stops_the_search_for_long_values():
    text = "a" * 9000

    def search():
        list(pii_recognizers._long_values(get_analyzer(), text, None))

    _as(None, search)
    with pytest.raises(TimeoutError):
        _as(None, search, deadline=time.monotonic() - 1)


def test_a_masked_card_number_after_a_long_row_of_stars_stays_hidden():
    assert "4242" not in anonymize_prompt("*" * 80 + "4242 was charged", get_aggressive_entities())["clean_prompt"]


def test_a_list_of_records_takes_time_in_proportion_to_its_length():
    def seconds(count):
        text = "\n".join(f"{i % 12 + 1:02d}/{i % 28 + 1:02d}/{1950 + i % 60}" for i in range(count))
        started = time.process_time()
        assert "/19" not in anonymize_prompt(text, get_aggressive_entities())["clean_prompt"]
        return time.process_time() - started

    seconds(30)
    assert seconds(2400) < 12 * seconds(300)  # 8 times the text took about 60 times as long


@pytest.mark.parametrize("separator", [" ", "\n", ""])
def test_a_long_text_gives_the_same_spans_as_one_pass(separator):
    rng = random.Random(3)
    words = ["".join(rng.choices("abcdefgh", k=rng.randint(1, 12))) for _ in range(9000)]
    for i in range(0, 9000, 7):
        words[i] = "9" * rng.randint(3, 190)  # up to just under half an overlap, at every position
    text = separator.join(words)
    found = analyze_private_text(_finder(r"9+"), text)
    assert [(r.start, r.end) for r in found] == [m.span() for m in re.finditer(r"9+", text)]


_BODY = "".join(random.Random(5).choices("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789", k=1536))
_LINES = "\n".join(_BODY[i:i + 64] for i in range(0, len(_BODY), 64))


@pytest.mark.parametrize(("before", "value", "after"), [
    ("\n", "-----BEGIN RSA " + f"PRIVATE KEY-----\n{_LINES}\n-----END RSA " + "PRIVATE KEY-----", "\n"),
    ("\n", "-----BEGIN RSA " + f"PRIVATE KEY-----\n{_LINES}", "\n"),  # its end was not copied
    ('{"t":"', "eyJhbGciOiJSUzI1NiJ9." + _BODY[:1200] + "." + _BODY[1200:], '"},'),
    ('{"t":"', "https://files.example.com/a?X-Signature=" + _BODY[:900], '"},'),
])
def test_a_key_or_token_longer_than_the_overlap_is_hidden_wherever_it_stands(before, value, after):
    filler = _prose(9000) if before == "\n" else ",".join('{"id":%d,"state":"open"}' % i for i in range(420))
    for position in range(500, 6500, 750):
        text = filler[:position] + before + value + after + filler[position:]
        clean = anonymize_prompt(text, get_aggressive_entities())["clean_prompt"]
        assert not [i for i in range(0, 1536, 64) if _BODY[i + 8:i + 40] in clean], position


def test_a_name_counts_in_the_language_of_its_part_and_of_the_whole_conversation():
    text = "Please write a short note about the garden and the river. " + _prose(6000) + (
        " Schreibe bitte eine Erinnerung an Florian Zimmermann, dass er mir das Buch und die Karte nicht vergessen soll."
        " Ich habe ihn und die Kinder lange nicht gesehen, und wir wollen am Montag mit dem Zug zu ihm fahren." * 12)
    assert "Zimmermann" not in anonymize_prompt(text, get_aggressive_entities())["clean_prompt"]


def test_simultaneous_texts_do_not_mix_up_their_results():
    texts = [f"{_prose(900, seed)} Ann Lee{seed} wrote to user{seed}@example.com on 0{seed % 9 + 1}/04/1961." for seed in range(24)]
    alone = [anonymize_prompt(text, get_aggressive_entities()) for text in texts]
    with ThreadPoolExecutor(8) as pool:
        assert list(pool.map(lambda text: anonymize_prompt(text, get_aggressive_entities()), texts)) == alone


# Work that nobody waits for stops


def test_a_text_past_its_deadline_is_not_read():
    seen = []
    with pytest.raises(TimeoutError):
        _as(None, lambda: analyze_private_text(_finder("x", seen), "word " * 20000), deadline=time.monotonic() - 1)
    assert seen == []


def test_a_redaction_that_timed_out_frees_its_thread(monkeypatch):
    pieces = []

    def analyze(**_):
        pieces.append(1)
        time.sleep(0.02)
        return []

    analyzer = SimpleNamespace(analyze=analyze, registry=SimpleNamespace(recognizers=[]))
    monkeypatch.setattr(app_module, "anonymize_prompt", lambda text, entities=None: analyze_private_text(analyzer, text))
    monkeypatch.setenv("PII_TEXT_REDACTION_TIMEOUT_MS", "100")
    with app_module.Flask(__name__).test_request_context(), pytest.raises(app_module._PromptBuildError) as error:
        app_module._anonymize_prompt_with_timeout(_prose(400_000))
    assert (error.value.code, error.value.status) == ("PII_REDACTION_TIMEOUT", 503)
    time.sleep(0.1)
    done = len(pieces)
    time.sleep(0.1)
    assert 0 < len(pieces) == done < 40


def test_all_tables_of_a_request_share_one_time_limit(service, monkeypatch):  # noqa: F811
    reads = []

    def slow(text, entities=None):
        reads.append(text)
        time.sleep(0.05)
        return {"clean_prompt": text, "pii_parameters": {}}

    monkeypatch.setattr(app_module, "anonymize_prompt", slow)
    monkeypatch.setenv("PII_CSV_TIMEOUT_S", "0.4")
    table = "Note\n" + "\n".join(f"{i} " + "word " * 100 for i in range(150))
    started = time.monotonic()
    response = service.post("/v1/pii/redact", csvs=[{"text": table}, {"text": table}])
    assert (response.status_code, response.get_json()["error"]["code"]) == (503, "PII_REDACTION_TIMEOUT")
    assert time.monotonic() - started < 3 and len(reads) < 20


def test_a_worker_reads_two_pictures_at_a_time_and_refuses_what_waits_too_long(monkeypatch):
    running, most = [], []

    def read(*_args, **_options):
        running.append(1)
        most.append(len(running))
        time.sleep(0.05)
        running.pop()
        return "redacted"

    monkeypatch.setattr(utils, "_redact_base64_image", read, raising=False)
    with ThreadPoolExecutor(8) as pool:
        assert list(pool.map(utils.redact_image_with_style, ["picture"] * 8)) == ["redacted"] * 8
    assert max(most) == 2

    monkeypatch.setenv("PII_IMAGE_TIMEOUT_S", "0.01")
    with ThreadPoolExecutor(8) as pool:
        results = [pool.submit(utils.redact_image_with_style, "picture") for _ in range(8)]
    refused = [result.exception() for result in results if result.exception()]
    assert refused and {(error.code, error.status) for error in refused} == {("IMAGE_REDACTION_TIMEOUT", 503)}


def test_a_pdf_that_cannot_get_a_turn_is_refused_as_too_slow(monkeypatch):
    page = io.BytesIO()
    Image.new("RGB", (200, 200), "white").save(page, format="PDF")
    monkeypatch.setenv("PII_IMAGE_TIMEOUT_S", "0.01")
    monkeypatch.setattr(utils, "_PICTURE_SLOTS", threading.BoundedSemaphore(1), raising=False)
    utils._PICTURE_SLOTS.acquire()
    with pytest.raises(utils.PDFTimeLimitError):
        utils.redact_pdf_base64(base64.b64encode(page.getvalue()).decode())
    utils._PICTURE_SLOTS.release()
    monkeypatch.setenv("PII_IMAGE_TIMEOUT_S", "45")
    assert utils.redact_pdf_base64(base64.b64encode(page.getvalue()).decode())  # its own turn was given back


def test_pdfium_never_works_on_two_documents_at_once(monkeypatch):
    # Without the lock the whole process crashes sooner or later, so this counts and draws nothing.
    running, most = [], []

    def render(_page, **_options):
        running.append(1)
        most.append(len(running))
        time.sleep(0.02)
        running.pop()
        return SimpleNamespace(to_pil=lambda: Image.new("RGB", (100, 100), "white"), close=lambda: None)

    page = io.BytesIO()
    Image.new("RGB", (100, 100), "white").save(page, format="PDF")
    monkeypatch.setattr(pypdfium2.PdfPage, "render", render)
    monkeypatch.setattr(utils, "redact_image_with_style", lambda picture, **_options: picture)
    encoded = base64.b64encode(page.getvalue()).decode()
    with ThreadPoolExecutor(6) as pool:
        pdfs = [pool.submit(utils.redact_pdf_base64, encoded) for _ in range(6)]
        pictures = [pool.submit(utils.pdf_bytes_to_page_images_jpeg_b64, page.getvalue()) for _ in range(6)]
    assert all(job.result() for job in pdfs + pictures)
    assert max(most) == 1


# What people typed is forgotten, and what is kept says nothing to other accounts


def test_words_that_people_typed_do_not_stay_in_the_worker():
    name, mail, password = "Zoraida Quintrellbury", "zq@quintrell-example.com", "Xq7-unforgettable-pass"
    anonymize_prompt(f"I am {name}, my email is {mail} and my password is {password}.", get_aggressive_entities())
    gc.collect()

    strings = get_analyzer().nlp_engine.nlp["en"].vocab.strings
    assert not [word for word in ("Zoraida", "Quintrellbury", mail, password) if word in strings]
    kept_patterns = [key for cache in (regex._main._cache, regex._main._named_args, re._cache, re._cache2) for key in cache]
    assert "Quintrellbury" not in repr(kept_patterns)


def test_context_words_still_raise_weak_scores():
    for text, expected in (("My bank account is 12345678901.", True), ("The parcel weighs 12345678901.", False)):
        hits = get_analyzer().analyze(text=text, language="en", entities=["US_BANK_NUMBER"], score_threshold=0.35)
        assert bool(hits) is expected


def test_results_are_reused_only_within_one_account_and_hold_no_text(monkeypatch):
    seen = []
    analyzer, text = _finder("Ann", seen), f"Ann {time.time()}"
    for account, reads in (("alice", 1), ("alice", 1), ("bob", 2), (None, 3), (None, 4), ("alice", 4)):
        assert len(_as(account, lambda: analyze_private_text(analyzer, text))) == 1
        assert len(seen) == reads, account
    assert b"Ann" not in b"".join(value for _, value in pii_recognizers._piece_results._entries.values())

    _as("alice", lambda: analyze_private_text(analyzer, text, entities=["PERSON"]))
    assert len(seen) == 5  # another question about the same text

    monkeypatch.setattr(pii_recognizers._piece_results, "_KEEP_S", -1)
    _as("alice", lambda: analyze_private_text(analyzer, text))
    assert len(seen) == 6  # too old


def test_a_next_turn_reads_only_the_new_part_of_the_history():
    seen = []
    history = _prose(40_000)
    _as("carol", lambda: analyze_private_text(_finder("x", seen), history))
    first = len(seen)
    _as("carol", lambda: analyze_private_text(_finder("x", seen), history + " One more sentence."))
    assert first >= 10 and len(seen) - first <= 2

    before, after = ([text[a:b] for a, b in pii_recognizers._pieces(text)] for text in (history, "A new start. " + history))
    assert len(set(before) & set(after)) >= len(before) - 4  # an early edit moves few of the later parts


def test_only_a_signed_in_account_can_reuse_results(service, monkeypatch):  # noqa: F811
    accounts = []

    def anonymize(text, entities=None):
        accounts.append(pii_recognizers.REDACTION_ACCOUNT.get())
        return {"clean_prompt": text, "pii_parameters": {}}

    monkeypatch.setattr(app_module, "anonymize_prompt", anonymize)
    service.chat("Hello", userId="victim", user_id="victim", account="victim")
    service.post("/v1/pii/redact", text="Hello")
    service.preview("Hello")
    assert accounts[:2] == ["api_user_1234567890"] * 2
    assert len(set(accounts)) == 2 and "victim" not in str(accounts)  # the wallet's account comes third
    assert pii_recognizers.REDACTION_ACCOUNT.get() is None


def test_a_picture_that_was_previewed_is_not_read_again_for_the_send(service, monkeypatch):  # noqa: F811
    picture = Image.new("RGB", (900, 260), "white")
    font = ImageFont.load_default(34)
    ImageDraw.Draw(picture).multiline_text((30, 30), "Invoice for Ann Lee\nCall 415-555-0134\nann@example.com", fill="black", font=font, spacing=24)
    data = io.BytesIO()
    picture.save(data, format="PNG")
    url = "data:image/png;base64," + base64.b64encode(data.getvalue()).decode()
    reads, read = [], image_ocr.pytesseract.image_to_data
    monkeypatch.setattr(image_ocr.pytesseract, "image_to_data", lambda *args, **kwargs: (reads.append(1), read(*args, **kwargs))[1])

    def ask():
        response = service.post("/v1/pii/redact", images=[{"url": url}])
        assert response.status_code == 200, response.get_data(as_text=True)
        return json.dumps(response.get_json()["redacted"]["images"])

    first = ask()
    once = len(reads)
    assert ask() == first
    assert once and len(reads) == once

    _as("someone else", lambda: utils.redact_image_with_style(url.split(",")[1]))
    assert len(reads) > once


# The health check


def test_the_health_check_is_red_while_the_detector_cannot_run(service, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setenv("PII_LOCAL_MODEL", str(tmp_path / "not-mounted"))
    client = app_module.create_app().test_client()
    for thread in threading.enumerate():
        if thread.name == "pii-redaction-warmup":
            thread.join(30)
    response = client.get("/health/presidio")
    assert (response.status_code, response.get_json()["textRedaction"]) == (503, False)
    assert response.get_json()["textDetector"] == "rules-and-local-models"

    monkeypatch.setenv("PII_LOCAL_MODEL", "off")
    now = time.monotonic()
    monkeypatch.setattr(app_module.time, "monotonic", lambda: now + 60)
    response = client.get("/health/presidio")
    assert (response.status_code, response.get_json()["textRedaction"]) == (200, True)
    assert response.get_json()["textDetector"] == "rules"
