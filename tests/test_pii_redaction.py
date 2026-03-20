import uuid

from ai_functions import anonymize_prompt
from utils import build_presidio_analyzer


def _configure_tld_cache(monkeypatch, tmp_path) -> None:
    cache_dir = tmp_path / f"tldextract-{uuid.uuid4().hex}"
    monkeypatch.setenv("TLDEXTRACT_CACHE", str(cache_dir))
    monkeypatch.setenv("TLDEXTRACT_CACHE_TIMEOUT", "1")


def test_build_presidio_analyzer_detects_ssn_like_values(monkeypatch, tmp_path):
    _configure_tld_cache(monkeypatch, tmp_path)

    analyzer = build_presidio_analyzer()
    text = "My SSN is 123-45-6789."

    results = analyzer.analyze(
        text=text,
        entities=["US_SSN"],
        language="en",
        score_threshold=0,
    )

    assert any(result.entity_type == "US_SSN" and text[result.start : result.end] == "123-45-6789" for result in results)


def test_anonymize_prompt_defaults_focus_on_high_confidence_identifiers(monkeypatch, tmp_path):
    _configure_tld_cache(monkeypatch, tmp_path)

    prompt = "Email me at alex@example.com, call me at 415-555-1234, and note my SSN is 123-45-6789."
    result = anonymize_prompt(prompt)

    assert result["clean_prompt"] == (
        "Email me at <EMAIL_ADDRESS_1>, call me at <PHONE_NUMBER_1>, "
        "and note my SSN is <US_SSN_1>."
    )
    assert result["pii_parameters"] == {
        "<EMAIL_ADDRESS_1>": "alex@example.com",
        "<PHONE_NUMBER_1>": "415-555-1234",
        "<US_SSN_1>": "123-45-6789",
    }
