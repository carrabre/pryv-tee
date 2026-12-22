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


def test_model_engine_never_downloads_or_silently_falls_back(monkeypatch, tmp_path):
    import pytest

    monkeypatch.setenv("PII_MODEL_FALLBACK_TO_PRESIDIO", "1")
    monkeypatch.setenv("PII_MODEL_NAME", "some-org/remote")
    monkeypatch.setenv("PII_MODEL_SHA256", "a" * 64)
    monkeypatch.setattr(app_module, "_ensure_prompt_executors", lambda: None)
    monkeypatch.setattr(app_module, "PROMPT_FETCH_EXECUTOR", None)
    monkeypatch.setattr(app_module, "anonymize_prompt", lambda *_a, **_k: pytest.fail("downgrade"))
    with pytest.raises(model_redaction.ModelPiiRedactionUnavailable):
        app_module._anonymize_prompt_with_timeout("synthetic", redaction_engine="model")
    (tmp_path / "config.json").write_text("{}")
    with pytest.raises(model_redaction.ModelPiiRedactionUnavailable, match="digest mismatch"):
        model_redaction._get_model(str(tmp_path))


def test_model_checkpoint_is_pinned_and_loaded_offline(monkeypatch, tmp_path):
    import sys
    from types import SimpleNamespace

    (tmp_path / "config.json").write_text("{}")
    (tmp_path / "model.safetensors").write_bytes(b"synthetic")
    monkeypatch.setenv("PII_MODEL_SHA256", model_redaction.model_directory_digest(tmp_path))
    monkeypatch.setattr(model_redaction, "_MODEL_CACHE", {})
    monkeypatch.setenv("HF_HUB_OFFLINE", "0")
    monkeypatch.setenv("TRANSFORMERS_OFFLINE", "0")
    fake = SimpleNamespace(from_pretrained=lambda path, **kwargs: (path, kwargs))
    monkeypatch.setitem(sys.modules, "gliner", SimpleNamespace(GLiNER=fake))
    assert model_redaction._get_model(str(tmp_path)) == (
        str(tmp_path), {"local_files_only": True, "trust_remote_code": False}
    )


def test_malformed_detector_output_is_rejected(monkeypatch):
    import pytest
    from types import SimpleNamespace

    fake = SimpleNamespace(predict_entities=lambda *a, **kw: None)
    monkeypatch.setattr(model_redaction, "_get_model", lambda *a: fake)
    with pytest.raises(model_redaction.ModelPiiRedactionUnavailable):
        model_redaction.anonymize_prompt_with_model("synthetic")
    with pytest.raises(model_redaction.ModelPiiRedactionUnavailable):
        model_redaction._normalize_predictions("synthetic", [{"start": 0, "end": 100}])


def test_pinned_unsafe_checkpoint_format_is_rejected(monkeypatch, tmp_path):
    import pytest

    (tmp_path / "model.safetensors").write_bytes(b"synthetic")
    (tmp_path / "pytorch_model.bin").write_bytes(b"synthetic")
    monkeypatch.setenv("PII_MODEL_SHA256", model_redaction.model_directory_digest(tmp_path))
    with pytest.raises(model_redaction.ModelPiiRedactionUnavailable, match="safetensors"):
        model_redaction._get_model(str(tmp_path))


def test_model_windows_union_partial_predictions_and_preserve_literal_placeholders(monkeypatch):
    from types import SimpleNamespace

    def predict(window, labels, threshold):
        assert len(window) <= 256
        hits = []
        for value in ("qa@example", "example.org", "end@example.net"):
            if value in window:
                start = window.index(value)
                hits.append({"start": start, "end": start + len(value), "label": "email", "score": 0.9})
        return hits

    monkeypatch.setattr(model_redaction, "_get_model", lambda *args: SimpleNamespace(predict_entities=predict))
    text = "<EMAIL_1>".ljust(251) + "qa@example.org" + (" " * 510) + "end@example.net"
    result = model_redaction.anonymize_prompt_with_model(text, labels=["email"])
    assert result["pii_parameters"] == {"<EMAIL_2>": "qa@example.org", "<EMAIL_3>": "end@example.net"}
    assert multireplace(result["clean_prompt"], result["pii_parameters"]) == text
