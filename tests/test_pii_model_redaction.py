from __future__ import annotations

import app as app_module
import pii_model_redaction as model_redaction
from utils import multireplace


def test_model_pii_taxonomy_has_1000_plus_labels_and_requested_examples():
    labels = model_redaction.get_model_pii_labels()
    cases = model_redaction.build_model_pii_eval_cases()

    assert len(labels) >= 1000
    assert len(cases) == len(labels)
    for expected in (
        "ip address",
        "home ip address history",
        "device serial number",
        "full legal name",
        "first name",
        "middle name",
        "last name",
        "suffix",
        "previous legal name",
        "maiden name",
    ):
        assert expected in labels
        assert any(case["label"] == expected for case in cases)


def test_generated_1000_plus_cases_redact_and_reinsert_every_value(monkeypatch):
    labels = model_redaction.get_model_pii_labels()
    cases = model_redaction.build_model_pii_eval_cases()

    def fake_predict(text, labels, *, threshold, model_name=None):
        predictions = []
        for index, label in enumerate(labels):
            value = model_redaction.sample_value_for_pii_label(label, index)
            start = text.find(value)
            if start >= 0:
                predictions.append(
                    {
                        "text": value,
                        "start": start,
                        "end": start + len(value),
                        "label": label,
                        "score": 0.99,
                    }
                )
        return predictions

    monkeypatch.setattr(model_redaction, "_predict_gliner_entities", fake_predict)

    failures = []
    for case in cases:
        text = case["text"]
        value = case["entities"][0]["text"]
        result = model_redaction.anonymize_prompt_with_model(text, labels=labels)
        clean_prompt = result["clean_prompt"]
        pii_parameters = result["pii_parameters"]
        restored = multireplace(clean_prompt, pii_parameters)
        if value in clean_prompt or restored != text:
            failures.append(case["id"])

    assert len(cases) >= 1000
    assert failures == []


def test_labeled_value_layer_redacts_1000_plus_field_shaped_cases_without_model_predictions(monkeypatch):
    labels = model_redaction.get_model_pii_labels()
    cases = model_redaction.build_model_pii_eval_cases()
    monkeypatch.setattr(model_redaction, "_predict_gliner_entities", lambda *args, **kwargs: [])

    failures = []
    for case in cases:
        text = case["text"]
        value = case["entities"][0]["text"]
        result = model_redaction.anonymize_prompt_with_model(text, labels=labels)
        clean_prompt = result["clean_prompt"]
        pii_parameters = result["pii_parameters"]
        restored = multireplace(clean_prompt, pii_parameters)
        if value in clean_prompt or restored != text:
            failures.append(case["id"])

    assert len(cases) >= 1000
    assert failures == []


def test_model_anonymizer_redacts_and_reinserts_detected_pii(monkeypatch):
    prompt = (
        "Full legal name Taylor Jordan used home IP address history 198.51.100.10 "
        "and device serial number C02ZK1ABMD6T. Previous legal name Taylor Chen, "
        "maiden name Taylor Patel, suffix Jr."
    )
    expected_entities = [
        ("Taylor Jordan", "full legal name"),
        ("198.51.100.10", "home ip address history"),
        ("C02ZK1ABMD6T", "device serial number"),
        ("Taylor Chen", "previous legal name"),
        ("Taylor Patel", "maiden name"),
        ("Jr.", "suffix"),
    ]

    def fake_predict(text, labels, *, threshold, model_name=None):
        predictions = []
        for value, label in expected_entities:
            start = text.index(value)
            predictions.append(
                {
                    "text": value,
                    "start": start,
                    "end": start + len(value),
                    "label": label,
                    "score": 0.99,
                }
            )
        return predictions

    monkeypatch.setattr(model_redaction, "_predict_gliner_entities", fake_predict)

    result = model_redaction.anonymize_prompt_with_model(prompt)
    clean_prompt = result["clean_prompt"]
    pii_parameters = result["pii_parameters"]

    for value, _label in expected_entities:
        assert value not in clean_prompt
    assert len(pii_parameters) == len(expected_entities)
    assert multireplace(clean_prompt, pii_parameters) == prompt


def test_model_anonymizer_handles_mixed_repeated_multi_value_and_format_variations(monkeypatch):
    prompt = (
        "Email ada@example.com, then ada@example.com again. "
        "Device serial SN-0000ABCD-PRYV and alternate serial sn-0000abcd-pryv. "
        "IPs: 203.0.113.7, 2001:db8::7. Legal names: Taylor Jordan and TAYLOR JORDAN."
    )
    expected_entities = [
        ("ada@example.com", "email"),
        ("SN-0000ABCD-PRYV", "device serial number"),
        ("sn-0000abcd-pryv", "device serial number"),
        ("203.0.113.7", "ip address"),
        ("2001:db8::7", "ipv6"),
        ("Taylor Jordan", "full legal name"),
        ("TAYLOR JORDAN", "full legal name"),
    ]

    def fake_predict(text, labels, *, threshold, model_name=None):
        predictions = []
        search_from_by_value = {}
        for value, label in expected_entities:
            start = text.index(value, search_from_by_value.get(value, 0))
            search_from_by_value[value] = start + len(value)
            predictions.append(
                {
                    "text": value,
                    "start": start,
                    "end": start + len(value),
                    "label": label,
                    "score": 0.99,
                }
            )
        repeated_start = text.index("ada@example.com", text.index("ada@example.com") + 1)
        predictions.append(
            {
                "text": "ada@example.com",
                "start": repeated_start,
                "end": repeated_start + len("ada@example.com"),
                "label": "email",
                "score": 0.99,
            }
        )
        return predictions

    monkeypatch.setattr(model_redaction, "_predict_gliner_entities", fake_predict)

    result = model_redaction.anonymize_prompt_with_model(prompt)
    clean_prompt = result["clean_prompt"]
    pii_parameters = result["pii_parameters"]

    assert "ada@example.com" not in clean_prompt
    assert clean_prompt.count("<EMAIL_1>") == 2
    assert len(pii_parameters) == len(expected_entities)
    assert multireplace(clean_prompt, pii_parameters) == prompt


def test_model_engine_can_be_selected_without_changing_presidio_default(monkeypatch):
    monkeypatch.delenv("PII_TEXT_REDACTION_ENGINE", raising=False)
    assert app_module.resolve_pii_text_redaction_engine({}) == "presidio"
    assert app_module.resolve_pii_text_redaction_engine({"text": {"engine": "model"}}) == "model"


def test_anonymize_timeout_uses_model_engine_when_selected(monkeypatch):
    calls = []

    def fake_model_anonymizer(prompt, entities=None, score_threshold=None):
        calls.append({"prompt": prompt, "entities": entities, "score_threshold": score_threshold})
        return {
            "clean_prompt": "Email <EMAIL_1>",
            "pii_parameters": {"<EMAIL_1>": "ada@example.com"},
        }

    monkeypatch.setattr(app_module, "PROMPT_FETCH_EXECUTOR", None)
    monkeypatch.setattr(app_module, "_ensure_prompt_executors", lambda: None)
    monkeypatch.setattr(app_module, "anonymize_prompt_with_model", fake_model_anonymizer)
    monkeypatch.setattr(
        app_module,
        "anonymize_prompt",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("Presidio path should not run")),
    )

    result = app_module._anonymize_prompt_with_timeout(
        "Email ada@example.com",
        entities=["EMAIL_ADDRESS"],
        redaction_engine="model",
        model_score_threshold=0.42,
    )

    assert result["clean_prompt"] == "Email <EMAIL_1>"
    assert calls == [
        {
            "prompt": "Email ada@example.com",
            "entities": ["EMAIL_ADDRESS"],
            "score_threshold": 0.42,
        }
    ]
