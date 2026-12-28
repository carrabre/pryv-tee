"""The two local text models beside the rules: pii_local_model.py and pii_model_files.py."""

import hashlib
import io
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

import app as app_module
import pii_local_model
import pii_model_files
from ai_functions import anonymize_prompt
from pii_recognizers import REDACTION_ACCOUNT, AccountResults, analyze_private_text, get_aggressive_entities
from scripts.nitro import enclave_bootstrap

ROOT = Path(__file__).resolve().parents[1]
NUMBER = {name: index for index, name in enumerate(pii_local_model.TYPES, 1)}


# The files


def test_every_file_must_be_the_reviewed_one(tmp_path, monkeypatch):
    monkeypatch.setattr(pii_model_files, "FILES", {"a": hashlib.sha256(b"a").hexdigest(), "b": hashlib.sha256(b"b").hexdigest()})
    for directory in (Path("relative"), tmp_path / "missing"):
        with pytest.raises(ValueError, match="absolute"):
            pii_model_files.verify(directory)
    (tmp_path / "a").write_bytes(b"a")
    with pytest.raises(ValueError, match="Missing"):
        pii_model_files.verify(tmp_path)
    (tmp_path / "b").write_bytes(b"changed")
    with pytest.raises(ValueError, match="not the reviewed one"):
        pii_model_files.verify(tmp_path)
    (tmp_path / "b").write_bytes(b"b")
    pii_model_files.verify(tmp_path)
    (tmp_path / "b").unlink()
    (tmp_path / "b").symlink_to(tmp_path / "a")
    with pytest.raises(ValueError, match="unsafe"):
        pii_model_files.verify(tmp_path)


def test_the_download_keeps_only_files_with_the_reviewed_digest(tmp_path, monkeypatch):
    answers = {"model": b"weights", "vocabulary": b"words"}
    monkeypatch.setattr(pii_model_files, "SOURCES", {name: (f"repository/{name}", hashlib.sha256(content).hexdigest()) for name, content in answers.items()})
    monkeypatch.setattr(pii_model_files, "FILES", {"model": hashlib.sha256(b"weights in 8 bits").hexdigest(), "vocabulary": hashlib.sha256(b"words").hexdigest()})
    monkeypatch.setattr(pii_model_files, "to_8_bits", lambda content: content + b" in 8 bits")
    monkeypatch.setattr(pii_model_files, "PICTURE_SOURCES", {})
    monkeypatch.setattr(pii_model_files, "PICTURE_FILES", {})
    asked = []

    def urlopen(address, timeout):
        asked.append(address)
        return io.BytesIO(answers[address.rsplit("/", 1)[1]])

    monkeypatch.setattr(pii_model_files.urllib.request, "urlopen", urlopen)
    pii_model_files.fetch(tmp_path / "models")
    assert {path.name: path.read_bytes() for path in (tmp_path / "models").iterdir()} == {"model": b"weights in 8 bits", "vocabulary": b"words"}
    pii_model_files.fetch(tmp_path / "models")
    assert asked == ["https://huggingface.co/repository/model", "https://huggingface.co/repository/vocabulary"]

    answers["model"] = b"other weights"
    with pytest.raises(SystemExit, match="not the reviewed"):
        pii_model_files.fetch(tmp_path / "again")
    assert not list((tmp_path / "again").iterdir())


def test_a_server_with_only_the_picture_models_has_no_text_models(tmp_path, monkeypatch):
    monkeypatch.delenv("PII_LOCAL_MODEL", raising=False)
    monkeypatch.setattr(pii_local_model, "DEFAULT_DIRECTORY", tmp_path)
    monkeypatch.setattr(pii_model_files, "PICTURE_SOURCES", {"finder.onnx": ("repository/finder", hashlib.sha256(b"finder").hexdigest())})
    monkeypatch.setattr(pii_model_files, "PICTURE_FILES", {"finder.onnx": hashlib.sha256(b"finder").hexdigest()})
    monkeypatch.setattr(pii_model_files.urllib.request, "urlopen", lambda *_, **__: io.BytesIO(b"finder"))
    pii_model_files.fetch(tmp_path, only_pictures=True)
    assert [path.name for path in tmp_path.iterdir()] == ["finder.onnx"] and pii_local_model.configured_directory() is None


def test_each_source_names_a_fixed_revision():
    assert pii_model_files.SOURCES.keys() == pii_model_files.FILES.keys()
    for address, digest in (pii_model_files.SOURCES | pii_model_files.PICTURE_SOURCES).values():
        assert re.search(r"/resolve/[0-9a-f]{40}/", address) and re.fullmatch("[0-9a-f]{64}", digest)


@pytest.mark.parametrize("rows", [96, 128, 300])
def test_a_layer_in_8_bits_gives_practically_the_same_answers(rows):
    ort = pytest.importorskip("onnxruntime")
    field, varint, columns = pii_model_files._field, pii_model_files._varint, 5
    weights = np.random.default_rng(7).normal(size=(rows, columns)).astype("<f4")
    weights[:, 2] = 0  # a block of zeros has no range

    def value(name, *shape):  # ValueInfoProto of a float tensor
        sizes = b"".join(field(1, b"\x08" + varint(size)) for size in shape)
        return field(1, name) + field(2, field(1, b"\x08\x01" + field(2, sizes)))

    node = field(1, b"x") + field(1, b"w") + field(2, b"y") + field(4, b"MatMul")
    tensor = b"\x08" + varint(rows) + b"\x08" + varint(columns) + b"\x10\x01" + field(8, b"w") + field(9, weights.tobytes())
    graph = field(1, node) + field(2, b"g") + field(5, tensor) + field(11, value(b"x", 4, rows)) + field(12, value(b"y", 4, columns))
    model = b"\x08\x08" + field(8, b"\x10\x11") + field(7, graph)

    x = np.random.default_rng(8).normal(size=(4, rows)).astype(np.float32)
    small = pii_model_files.to_8_bits(model)
    assert b"MatMulNBits" in small and weights.tobytes() not in small
    before, after = (ort.InferenceSession(form, providers=["CPUExecutionProvider"]).run(None, {"x": x})[0] for form in (model, small))
    assert np.abs(before - x @ weights).max() < 1e-4
    assert np.abs(before - after).max() < 0.02 * np.abs(before).max()
    assert pii_model_files.to_8_bits(model) == small


@pytest.mark.parametrize("program", [
    "import app",
    "import contextlib, picture_reader\nwith contextlib.suppress(Exception): picture_reader.model('none')",
])
def test_onnx_runtime_reports_nothing_to_its_maker(tmp_path, program):
    """It would keep a number for this computer and tell Microsoft how often and how long it works, but never in CI,
    hence the new environment. Presidio loads it where GLiNER is installed, before any model is needed."""
    pytest.importorskip("onnxruntime")
    (tmp_path / "gliner.py").write_text("import onnxruntime\nGLiNER = GLiNERConfig = None\n")
    subprocess.run([sys.executable, "-c", f"{program}\nimport onnxruntime"], cwd=ROOT, check=True,
                   env={"HOME": str(tmp_path), "PYTHONPATH": str(tmp_path)})
    assert not list(tmp_path.rglob("deviceid"))


# Reading a text


class _FakeModel:
    """Tokenizer and model in one. A token is at most six characters of a word, with the space before it.
    `classes` gives its type and, optionally, how likely that is."""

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
        chance = np.full((1, len(self.windows[-1]), len(NUMBER) + 1), 1e-9)
        for index, token in enumerate(self.windows[-1]):
            found = self.classes.get(token)
            name, sure = found if isinstance(found, tuple) else (found, 1 - 1e-6)
            if name:
                chance[0, index, NUMBER[name]] = sure
            chance[0, index, 0] = 1 - sure if name else 1
        return [np.log(chance)]


def _use(monkeypatch, *all_classes, directory="/models"):
    models = [_FakeModel(classes) for classes in all_classes]
    for model in models:
        model.vocabulary = models[0].vocabulary  # one tokenizer serves both
    same = np.eye(len(NUMBER) + 1, dtype=np.float32)
    monkeypatch.setattr(pii_local_model, "_load", lambda _: (models[0], [(model, same) for model in models]))
    monkeypatch.setattr(pii_local_model, "_window_results", AccountResults(8192))
    monkeypatch.setenv("PII_LOCAL_MODEL", directory)
    return models[0]


def _hidden(text, entities=None):
    return anonymize_prompt(text, entities or get_aggressive_entities())["clean_prompt"]


@pytest.mark.parametrize("separator", [" ", "\n"])
def test_every_word_of_a_long_text_is_read(monkeypatch, separator):
    model = _use(monkeypatch, {"Ann": "PERSON"})
    words = ["Ann" if index % 97 == 0 else "word" for index in range(5000)]
    text = separator.join(words)

    spans = pii_local_model.detect(text, "/models")

    assert [text[span.start:span.end] for span in spans] == ["Ann"] * words.count("Ann")
    assert max(map(len, model.windows)) <= pii_local_model.WINDOW + 2
    assert all(window[0] == "<s>" and window[-1] == "</s>" for window in model.windows)


def test_whole_typed_words_without_the_space_before_them(monkeypatch):
    _use(monkeypatch, {"Ann": "PERSON", "Zimmer": "PERSON", "secret": "SECRET", "请告诉王小明": "PERSON"})
    text = "Ask Ann Zimmermann\nAnn secret.请告诉王小明明天来一下吧"

    spans = pii_local_model.detect(text, "/models")

    assert [(span.entity_type, text[span.start:span.end]) for span in spans] == [
        ("PERSON", "Ann Zimmermann"),  # one person, although the model marked only half of the surname
        ("PERSON", "Ann"),
        ("SECRET", "secret"),
        ("PERSON", "请告诉王小明"),  # written without spaces: there is no whole word to complete
    ]


def test_a_word_stays_visible_only_if_both_models_together_are_sure(monkeypatch):
    _use(monkeypatch, {"mara": "PERSON", "mint": ("PERSON", 0.2), "rose": ("PERSON", 0.2)}, {"rose": ("PERSON", 0.2)})

    assert _hidden("tell mara about mint and rose") == "tell <PERSON_1> about mint and <PERSON_2>"


def test_a_bare_number_counts_only_beside_another_hidden_value(monkeypatch):
    _use(monkeypatch, {"86400": "ADDRESS", "350": "ADDRESS", "F": "ADDRESS", "28012": "ADDRESS", "Madrid": "LOCATION",
                       "404": "CREDIT_CARD", "7719": "SECRET", "7": "DATE", ".": "DATE", "12": "DATE"})

    for text in ("What is 15% of 86400?", "Bake at 350 F", "HTTP code 404"):
        assert _hidden(text) == text
    assert _hidden("moved to 28012 Madrid") == "moved to <ADDRESS_1> <LOCATION_1>"
    assert _hidden("the word is 7719 now") == "the word is <SECRET_1> now"
    assert "12" not in _hidden("krank am 7.12")


def test_the_types_of_the_request_are_respected(monkeypatch):
    _use(monkeypatch, {"mara": "PERSON", "bamber": "LOCATION", "42": "DATE", "xk": "DATE"})
    text = "mara from bamberg, ann@example.com, 42 xk"

    assert _hidden(text) == "<PERSON_1> from <LOCATION_1>, <EMAIL_ADDRESS_1>, <DATE_1>"
    assert _hidden(text, ["EMAIL_ADDRESS"]) == "mara from bamberg, <EMAIL_ADDRESS_1>, 42 xk"
    assert _hidden(text, ["PERSON", "DATE_TIME"]) == "<PERSON_1> from bamberg, ann@example.com, <DATE_1>"


def test_the_english_name_model_leaves_names_and_places_to_the_local_models(monkeypatch):
    _use(monkeypatch, {})

    text = "Shakespeare wrote Hamlet in London, and Rembrandt never left Amsterdam."
    assert _hidden(text) == text
    # Organizations, which are hidden only on request, are still its work.
    assert "Microsoft" not in _hidden("She works at Microsoft Corporation in Seattle.", ["ORGANIZATION"])


def test_repeated_history_is_read_once_and_no_text_is_kept(monkeypatch):
    model = _use(monkeypatch, {"Ann": "PERSON"})
    history = "\n".join(f"Ann wrote line {number}" for number in range(400))
    account = REDACTION_ACCOUNT.set("alice")
    try:
        pii_local_model.detect(history, "/models")
        first_read = len(model.windows)
        spans = pii_local_model.detect(history + "\nAnn again", "/models")

        assert len(spans) == 401
        assert len(model.windows) - first_read <= 1
        kept = pii_local_model._window_results._entries.items()
        assert all(len(key) == 32 and set(types) <= {0, NUMBER["PERSON"]} for key, (_, types) in kept)

        # Another account must not learn from the response time that this text was read before.
        REDACTION_ACCOUNT.set("bob")
        read = len(model.windows)
        pii_local_model.detect(history, "/models")
        assert len(model.windows) - read == first_read
    finally:
        REDACTION_ACCOUNT.reset(account)


def test_invalid_output_and_lost_time_stop_the_request(monkeypatch):
    model = _use(monkeypatch, {})
    monkeypatch.setattr(model, "run", lambda *args: [np.full((1, 1, len(NUMBER) + 1), np.nan)])
    with pytest.raises(ValueError, match="Invalid detector output"):
        _hidden("test")

    _use(monkeypatch, {})
    monkeypatch.setenv("PII_TEXT_REDACTION_TIMEOUT_MS", "-1")
    with pytest.raises(TimeoutError):
        _hidden("test")


# The operator's choice


def test_without_a_setting_the_models_are_used_when_their_files_are_there(monkeypatch, tmp_path):
    monkeypatch.delenv("PII_LOCAL_MODEL")
    monkeypatch.setattr(pii_local_model, "DEFAULT_DIRECTORY", tmp_path / "pii-models")
    assert pii_local_model.text_detector() == "rules"

    (tmp_path / "pii-models").mkdir()
    (tmp_path / "pii-models/horizon.onnx").write_bytes(b"half of it")
    assert pii_local_model.text_detector() == "rules-and-local-models"
    with pytest.raises(ValueError):  # an incomplete download must not look like a working detector
        _hidden("test")

    monkeypatch.setenv("PII_LOCAL_MODEL", "off")
    assert pii_local_model.text_detector() == "rules"
    assert _hidden("test") == "test"


@pytest.mark.parametrize("name, value", [("PII_LOCAL_MODEL", "/not-mounted"), ("PII_LOCAL_MODEL", ""), ("PII_NYM_DIRECTORY", "/models/nym")])
def test_a_chosen_model_that_cannot_run_stops_the_request(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError):
        analyze_private_text(SimpleNamespace(analyze=lambda **_: [], registry=SimpleNamespace(recognizers=[])), "test")


def test_an_enclave_does_not_start_without_its_detector(monkeypatch):
    monkeypatch.setenv("NITRO_ENCLAVE_MODE", "1")
    monkeypatch.setenv("PII_LOCAL_MODEL", "/not-mounted")
    for name in ("PNT_GATEWAY_HOST", "PNT_JWT", "PII_APPROVAL_HMAC_SECRET", "API_KEY_INDEX_PEPPER", "WALLET_HASH_SALT"):
        monkeypatch.setenv(name, "synthetic-value-of-at-least-32-characters")
    monkeypatch.setattr(app_module, "setup_pinata", lambda: None)
    monkeypatch.setattr(app_module.sealed_inference, "startup_check", lambda *_: None, raising=False)
    with pytest.raises(RuntimeError, match="text detector"):
        app_module.create_app()


@pytest.mark.parametrize("value, starts", [(None, False), ("", False), ("pii-models", False), ("off", True), ("/opt/pii-models", True)])
def test_the_enclave_image_must_name_its_detector(monkeypatch, value, starts):
    for name in ("NITRO_ENCLAVE_MODE", "NITRO_REQUIRE_ATTESTED_KMS", "NITRO_REQUIRE_ENCLAVE_TLS"):
        monkeypatch.setenv(name, "1")
    for name in ("PRYV_BUILD_COMMIT", "EXPECTED_TLS_SPKI_SHA256", "PRYV_RELEASE_SECURITY_EPOCH"):
        monkeypatch.setenv(name, "set")
    monkeypatch.setenv("NITRO_TLS_PROFILE", "strict")
    monkeypatch.delenv("PII_LOCAL_MODEL")
    if value is not None:
        monkeypatch.setenv("PII_LOCAL_MODEL", value)
    if starts:
        enclave_bootstrap.require_production_security_invariants()
    else:
        with pytest.raises(RuntimeError, match="PII_LOCAL_MODEL"):
            enclave_bootstrap.require_production_security_invariants()


def test_the_enclave_image_holds_the_models_and_the_build_checks_them():
    dockerfile = (ROOT / "Dockerfile.nitro").read_text(encoding="utf-8")
    assert "PII_LOCAL_MODEL=/opt/pii-models" in dockerfile
    assert dockerfile.index("RUN python pii_model_files.py /opt/pii-models") < dockerfile.index("COPY . .")
    build = (ROOT / "scripts/nitro/build_release_artifacts.sh").read_text(encoding="utf-8")
    assert build.index("scripts/nitro/check_detector.py") < build.index("nitro-cli build-enclave")


def test_the_models_get_more_time_and_smaller_tables_unless_the_operator_decides(monkeypatch):
    from utils import max_csv_chars, text_redaction_timeout_ms

    for name in ("PII_TEXT_REDACTION_TIMEOUT_MS", "PII_CSV_MAX_CHARS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PII_LOCAL_MODEL", "off")
    assert (text_redaction_timeout_ms(), max_csv_chars()) == (8_000, 200_000)
    monkeypatch.setenv("PII_LOCAL_MODEL", "/models")
    assert (text_redaction_timeout_ms(), max_csv_chars()) == (30_000, 25_000)
    monkeypatch.setenv("PII_TEXT_REDACTION_TIMEOUT_MS", "12000")
    monkeypatch.setenv("PII_CSV_MAX_CHARS", "500")
    assert (text_redaction_timeout_ms(), max_csv_chars()) == (12_000, 500)


@pytest.mark.skipif(not (pii_model_files.DEFAULT_DIRECTORY / "horizon.onnx").is_file(), reason="needs the files of python3 pii_model_files.py")
def test_the_real_models_hide_what_the_rules_miss():
    result = subprocess.run([sys.executable, "scripts/nitro/check_detector.py"], cwd=ROOT, capture_output=True, text=True, timeout=300,
                            env={"PATH": "/usr/bin:/bin", "PII_LOCAL_MODEL": str(pii_model_files.DEFAULT_DIRECTORY)})
    assert result.returncode == 0, result.stdout + result.stderr
    assert "rules-and-local-models" in result.stdout


def test_nym_rejects_missing_or_changed_weights(tmp_path):
    root = tmp_path / "nym-ft4-q4"
    root.mkdir()
    with pytest.raises(ValueError, match="Missing.*model_q4.onnx"):
        pii_local_model.detect("test", root)
    (root / "model_q4.onnx").write_bytes(b"unreviewed")
    with pytest.raises(ValueError, match="not the reviewed one"):
        pii_local_model.detect("test", root)


def test_nym_calibration_and_entity_selection(monkeypatch):
    model = _use(monkeypatch, {}, directory="/models/nym-ft4-q4")

    def run(_, inputs):
        ids = inputs["input_ids"][0]
        logits = np.full((1, len(ids), 81), -20.0)
        logits[:, :, 0] = 3.5
        for index, token in enumerate(ids):
            word = model.vocabulary[token]
            if word == "asthma":
                logits[0, index, 45] = 0  # medical condition needs the class boost
            elif word == "Marta":
                logits[0, index, 35] = 5
        return [logits]

    monkeypatch.setattr(model, "run", run)
    monkeypatch.setattr(pii_local_model, "_load", lambda _: (model, [(model, None)]))
    assert _hidden("Marta has asthma") == "<PERSON_1> has <PII_1>"
    assert _hidden("Marta has asthma", ["PERSON"]) == "<PERSON_1> has asthma"
    monkeypatch.setattr(model, "run", lambda *_: [np.full((1, 3, 81), np.nan)])
    with pytest.raises(ValueError, match="Invalid Nym"):
        pii_local_model.detect("word", "/models/nym-ft4-q4")
