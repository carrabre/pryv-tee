import uuid

import pytest

from ai_functions import anonymize_prompt
from utils import build_presidio_analyzer
import utils as utils_module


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


def test_build_presidio_analyzer_disables_public_suffix_network_fetches(monkeypatch, tmp_path):
    import tldextract

    _configure_tld_cache(monkeypatch, tmp_path)
    build_presidio_analyzer()

    assert tldextract.extract.suffix_list_urls == ()
    assert tldextract.extract("user@example.com").fqdn == "example.com"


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


def test_image_redaction_runtime_is_cached(monkeypatch):
    build_calls = []

    def fake_build_runtime():
        build_calls.append("built")
        return {
            "redactor": object(),
            "custom_recognizer_count": 3,
            "init_elapsed_ms": 17,
        }

    utils_module._reset_image_redaction_runtime_cache_for_tests()
    monkeypatch.setattr(utils_module, "_build_image_redaction_runtime", fake_build_runtime)

    runtime_first, cache_hit_first = utils_module._get_image_redaction_runtime()
    runtime_second, cache_hit_second = utils_module._get_image_redaction_runtime()

    assert runtime_first is runtime_second
    assert cache_hit_first is False
    assert cache_hit_second is True
    assert build_calls == ["built"]

    utils_module._reset_image_redaction_runtime_cache_for_tests()


def test_build_image_redaction_runtime_uses_explicit_presidio_analyzer(monkeypatch):
    class FakeAnalyzer:
        def __init__(self):
            self.registry = type("Registry", (), {"add_recognizer": lambda self, recognizer: None})()

    created = {}

    class FakeTesseractOCR:
        pass

    class FakeImageAnalyzerEngine:
        def __init__(self, *, analyzer_engine, ocr):
            created["analyzer_engine"] = analyzer_engine
            created["ocr"] = ocr

    class FakeImageRedactorEngine:
        def __init__(self, *, image_analyzer_engine):
            created["image_analyzer_engine"] = image_analyzer_engine

    monkeypatch.setattr(utils_module, "build_presidio_analyzer", lambda: FakeAnalyzer())
    monkeypatch.delitem(__import__("sys").modules, "presidio_image_redactor", raising=False)

    fake_module = type(
        "FakePresidioImageRedactorModule",
        (),
        {
            "ImageRedactorEngine": FakeImageRedactorEngine,
            "ImageAnalyzerEngine": FakeImageAnalyzerEngine,
            "TesseractOCR": FakeTesseractOCR,
        },
    )()
    monkeypatch.setitem(__import__("sys").modules, "presidio_image_redactor", fake_module)

    runtime = utils_module._build_image_redaction_runtime()

    assert isinstance(created["analyzer_engine"], FakeAnalyzer)
    assert isinstance(created["ocr"], FakeTesseractOCR)
    assert created["image_analyzer_engine"] is not None
    assert runtime["redactor"] is not None


def test_scrub_file_metadata_with_exiftool_invokes_expected_command(monkeypatch):
    run_calls = []

    class FakeCompletedProcess:
        returncode = 0
        stdout = "1 image files updated"
        stderr = ""

    def fake_run(args, stdout=None, stderr=None, text=None, check=None):
        run_calls.append(args)
        assert args[:3] == ["exiftool", "-overwrite_original", "-all="]
        assert args[3].endswith(".png")
        with open(args[3], "rb") as fh:
            assert fh.read() == b"original-image-bytes"
        with open(args[3], "wb") as fh:
            fh.write(b"scrubbed-image-bytes")
        return FakeCompletedProcess()

    monkeypatch.setattr(utils_module.shutil, "which", lambda name: "/usr/bin/exiftool")
    monkeypatch.setattr(utils_module.subprocess, "run", fake_run)

    scrubbed = utils_module.scrub_file_metadata_with_exiftool(
        b"original-image-bytes",
        media_type="image/png",
    )

    assert scrubbed == b"scrubbed-image-bytes"
    assert len(run_calls) == 1


def test_scrub_file_metadata_with_exiftool_raises_on_subprocess_failure(monkeypatch):
    class FakeCompletedProcess:
        returncode = 1
        stdout = ""
        stderr = "fatal exiftool error"

    monkeypatch.setattr(utils_module.shutil, "which", lambda name: "/usr/bin/exiftool")
    monkeypatch.setattr(utils_module.subprocess, "run", lambda *args, **kwargs: FakeCompletedProcess())

    with pytest.raises(utils_module.MetadataScrubError, match="fatal exiftool error"):
        utils_module.scrub_file_metadata_with_exiftool(
            b"broken-image-bytes",
            media_type="image/png",
        )
