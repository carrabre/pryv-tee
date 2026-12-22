import re
from types import SimpleNamespace

import numpy as np
import pytest

import nym_redaction
from ai_functions import anonymize_prompt
from pii_recognizers import REDACTION_ACCOUNT, AccountResults, analyze_private_text, get_aggressive_entities


def test_local_checkpoint_required_before_runtime_import(tmp_path):
    with pytest.raises(ValueError, match="absolute"):
        nym_redaction.detect("test", "relative-path")
    with pytest.raises(ValueError, match="Missing"):
        nym_redaction.detect("test", tmp_path)
    file = tmp_path / "model_q4.onnx"
    file.write_bytes(b"different")
    with pytest.raises(ValueError, match="verification failed"):
        nym_redaction.detect("test", tmp_path)
    file.unlink()
    file.symlink_to(tmp_path / "other")
    with pytest.raises(ValueError, match="unsafe"):
        nym_redaction.detect("test", tmp_path)


class _FakeNym:
    """Tokenizer and model in one. A token is at most six characters of a word, with the space
    before it, and gets the class listed for its text."""

    def __init__(self, classes):
        self.classes, self.vocabulary, self.windows = classes, ["<s>", "</s>"], []

    def encode(self, text, add_special_tokens=True):
        if add_special_tokens:
            return SimpleNamespace(ids=[0, 1], offsets=[(0, 0), (0, 0)])
        offsets = [match.span() for match in re.finditer(r"\s?\w{1,6}|\s|[^\w\s]", text)]
        tokens = [text[a:b].strip() for a, b in offsets]
        self.vocabulary += sorted(set(tokens) - set(self.vocabulary))
        return SimpleNamespace(ids=[self.vocabulary.index(token) for token in tokens], offsets=offsets)

    def run(self, _, inputs):
        self.windows.append([self.vocabulary[i] for i in inputs["input_ids"][0]])
        logits = np.zeros((1, len(self.windows[-1]), 81))
        for index, token in enumerate(self.windows[-1]):
            logits[0, index, self.classes.get(token, 0)] = 1
        return [logits]


def _use_fake_model(monkeypatch, classes):
    model = _FakeNym(classes)
    monkeypatch.setattr(nym_redaction, "_load", lambda _: (model, model))
    monkeypatch.setattr(nym_redaction, "_window_results", AccountResults(8192))
    return model


@pytest.mark.parametrize("separator", [" ", "\n"])
def test_nym_reads_every_word_of_a_long_text(monkeypatch, separator):
    model = _use_fake_model(monkeypatch, {"Ann": 36})
    words = ["Ann" if index % 97 == 0 else "word" for index in range(5000)]
    text = separator.join(words)

    spans = nym_redaction.detect(text, "/dummy")

    assert [text[span.start:span.end] for span in spans] == ["Ann"] * words.count("Ann")
    assert max(map(len, model.windows)) <= nym_redaction.WINDOW + 2
    assert all(window[0] == "<s>" and window[-1] == "</s>" for window in model.windows)


def test_nym_returns_whole_typed_words_without_the_space_before_them(monkeypatch):
    _use_fake_model(monkeypatch, {"Ann": 35, "Zimmer": 67, "secret": 80, "请告诉王小明": 35})
    text = "Ask Ann Zimmermann\nAnn secret.请告诉王小明明天来一下吧"

    spans = nym_redaction.detect(text, "/dummy")

    assert [(span.entity_type, text[span.start:span.end]) for span in spans] == [
        ("PERSON", "Ann Zimmermann"),  # one person, although the model marked only half of the surname
        ("PERSON", "Ann"),
        ("ADDRESS", "secret"),
        ("PERSON", "请告诉王小明"),  # written without spaces: there is no whole word to complete
    ]


def test_nym_reads_repeated_history_once_and_keeps_no_text(monkeypatch):
    model = _use_fake_model(monkeypatch, {"Ann": 35})
    history = "\n".join(f"Ann wrote line {number}" for number in range(400))
    account = REDACTION_ACCOUNT.set("alice")
    try:
        nym_redaction.detect(history, "/dummy")
        first_read = len(model.windows)
        spans = nym_redaction.detect(history + "\nAnn again", "/dummy")

        assert len(spans) == 401
        assert len(model.windows) - first_read <= 1
        kept = nym_redaction._window_results._entries.items()
        assert all(len(key) == 32 and set(classes) <= {0, 35} for key, (_, classes) in kept)

        # Another account must not learn from the response time that this text was read before.
        REDACTION_ACCOUNT.set("bob")
        read = len(model.windows)
        nym_redaction.detect(history, "/dummy")
        assert len(model.windows) - read == first_read
    finally:
        REDACTION_ACCOUNT.reset(account)


def test_nym_fails_closed_on_invalid_output_and_when_time_runs_out(monkeypatch):
    model = _use_fake_model(monkeypatch, {})
    monkeypatch.setattr(model, "run", lambda *args: [np.full((1, 1, 81), np.nan)])
    with pytest.raises(ValueError, match="Invalid detector output"):
        nym_redaction.detect("test", "/dummy")

    _use_fake_model(monkeypatch, {})
    monkeypatch.setenv("PII_TEXT_REDACTION_TIMEOUT_MS", "-1")
    with pytest.raises(TimeoutError):
        nym_redaction.detect("test", "/dummy")


def test_pattern_rules_run_beside_nym_without_the_english_name_model(monkeypatch):
    monkeypatch.setenv("PII_NYM_DIRECTORY", "/dummy")
    monkeypatch.setattr(nym_redaction, "detect", lambda text, directory: [])

    text = "Shakespeare wrote Hamlet in London, and Rembrandt never left Amsterdam."
    assert anonymize_prompt(text, get_aggressive_entities())["clean_prompt"] == text
    assert "ann@example.com" not in anonymize_prompt("Mail ann@example.com", ["PERSON"])["clean_prompt"]


def test_configured_detector_cannot_be_narrowed_or_skipped(monkeypatch):
    monkeypatch.setenv("PII_NYM_DIRECTORY", "/missing")
    def analyze(**kwargs):
        assert "PERSON" in kwargs["entities"]
        return []
    with pytest.raises(ValueError):
        analyze_private_text(SimpleNamespace(analyze=analyze), "test", entities=["EMAIL_ADDRESS"])


def test_nym_gets_more_time_and_smaller_tables_unless_the_operator_decides(monkeypatch):
    from utils import max_csv_chars, text_redaction_timeout_ms

    for name in ("PII_NYM_DIRECTORY", "PII_TEXT_REDACTION_TIMEOUT_MS", "PII_CSV_MAX_CHARS"):
        monkeypatch.delenv(name, raising=False)
    assert (text_redaction_timeout_ms(), max_csv_chars()) == (8_000, 200_000)
    monkeypatch.setenv("PII_NYM_DIRECTORY", "/models/nym")
    assert (text_redaction_timeout_ms(), max_csv_chars()) == (30_000, 10_000)
    monkeypatch.setenv("PII_TEXT_REDACTION_TIMEOUT_MS", "12000")
    monkeypatch.setenv("PII_CSV_MAX_CHARS", "500")
    assert (text_redaction_timeout_ms(), max_csv_chars()) == (12_000, 500)
