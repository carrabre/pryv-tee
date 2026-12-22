from __future__ import annotations

import hashlib
import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

from pii_recognizers import check_deadline


RECOMMENDED_PII_MODEL_ID = "gretelai/gretel-gliner-bi-large-v1.0"
FALLBACK_PII_MODEL_ID = "gretelai/gretel-gliner-bi-base-v1.0"
PII_MODEL_TAXONOMY_VERSION = "2026-04-30"
PII_MODEL_GENERATED_CASE_VERSION = "2026-04-30"

_MODEL_CACHE_LOCK = threading.Lock()
_MODEL_CACHE: dict[str, object] = {}


class ModelPiiRedactionUnavailable(RuntimeError):
    """Raised when the optional model-backed redaction dependencies are absent."""


@dataclass(frozen=True)
class ModelPiiDetection:
    text: str
    start: int
    end: int
    label: str
    score: float


_CORE_PII_LABELS = [
    "person",
    "name",
    "full legal name",
    "first name",
    "middle name",
    "last name",
    "suffix",
    "name suffix",
    "previous legal name",
    "former legal name",
    "maiden name",
    "preferred name",
    "alias",
    "nickname",
    "date of birth",
    "age",
    "gender",
    "ethnicity",
    "nationality",
    "email",
    "email address",
    "phone number",
    "mobile phone number",
    "landline phone number",
    "fax number",
    "street address",
    "mailing address",
    "billing address",
    "shipping address",
    "home address",
    "work address",
    "city",
    "state",
    "province",
    "postal code",
    "zip code",
    "country",
    "coordinate",
    "latitude",
    "longitude",
    "location history",
    "home location history",
    "ip address",
    "ipv4",
    "ipv6",
    "home ip address",
    "home ip address history",
    "work ip address",
    "public ip address",
    "private ip address",
    "mac address",
    "device id",
    "device identifier",
    "device serial number",
    "hardware serial number",
    "imei",
    "imsi",
    "meid",
    "advertising id",
    "cookie id",
    "session id",
    "api key",
    "access token",
    "refresh token",
    "password",
    "pin",
    "security question answer",
    "social security number",
    "ssn",
    "national id",
    "tax id",
    "passport number",
    "passport expiration date",
    "driver license number",
    "identity card number",
    "birth certificate number",
    "visa number",
    "green card number",
    "alien registration number",
    "bank account number",
    "bank routing number",
    "iban",
    "swift bic",
    "credit card number",
    "credit card expiration date",
    "credit card cvv",
    "card last four",
    "crypto wallet address",
    "transaction number",
    "invoice number",
    "receipt number",
    "order number",
    "customer id",
    "account number",
    "insurance number",
    "health insurance id",
    "health plan beneficiary number",
    "medical record number",
    "medical license number",
    "patient id",
    "prescription number",
    "student id",
    "employee id",
    "member id",
    "license plate number",
    "vehicle identification number",
    "vehicle registration number",
    "biometric identifier",
    "fingerprint",
    "faceprint",
    "voiceprint",
    "digital signature",
    "social media handle",
    "username",
    "url",
]

_CONTEXT_PREFIXES = [
    "personal",
    "legal",
    "previous",
    "current",
    "home",
    "work",
    "mobile",
    "billing",
    "shipping",
    "mailing",
    "emergency",
    "family",
    "spouse",
    "child",
    "dependent",
    "guardian",
    "patient",
    "provider",
    "member",
    "subscriber",
    "beneficiary",
    "customer",
    "account",
    "employee",
    "student",
    "applicant",
    "owner",
    "device",
    "network",
    "travel",
    "vehicle",
    "household",
]

_IDENTIFIER_NOUNS = [
    "id",
    "identifier",
    "number",
    "code",
    "token",
    "credential",
    "credential history",
    "record id",
    "profile id",
    "account id",
    "account number",
    "serial number",
    "registration number",
    "license number",
    "certificate number",
    "document number",
    "reference number",
    "case number",
    "claim number",
    "policy number",
    "member number",
    "subscriber number",
    "beneficiary number",
    "phone number",
    "email address",
    "mailing address",
    "street address",
    "ip address",
    "ip address history",
    "mac address",
    "device id",
    "device serial number",
    "location",
    "location history",
    "login",
    "username",
    "handle",
    "url",
    "api key",
    "access token",
    "digital signature",
]

_PRESIDIO_ENTITY_LABEL_HINTS = {
    "ADDRESS": ["address", "street address", "mailing address", "home address"],
    "CREDIT_CARD": ["credit card number"],
    "CREDIT_CARD_LAST4": ["card last four", "credit card last four"],
    "CRYPTO": ["crypto wallet address"],
    "DATE": ["date", "date of birth"],
    "DATE_TIME": ["date", "time", "date time"],
    "EMAIL_ADDRESS": ["email", "email address"],
    "IBAN_CODE": ["iban"],
    "IP_ADDRESS": ["ip address", "ipv4", "ipv6", "home ip address", "home ip address history"],
    "LOCATION": ["location", "coordinate", "city", "state", "country", "location history"],
    "MEDICAL_LICENSE": ["medical license number"],
    "NRP": ["nationality", "religion", "political affiliation"],
    "PERSON": ["person", "name", "full legal name", "first name", "last name"],
    "PHONE_NUMBER": ["phone number", "mobile phone number", "landline phone number"],
    "RECEIPT_NUMBER": ["receipt number", "invoice number", "order number"],
    "URL": ["url"],
    "US_BANK_NUMBER": ["bank account number", "bank routing number"],
    "US_DRIVER_LICENSE": ["driver license number"],
    "US_EIN": ["employer identification number", "tax id"],
    "US_ITIN": ["taxpayer identification number", "tax id"],
    "US_PASSPORT": ["passport number"],
    "US_SSN": ["social security number", "ssn"],
    "UK_NHS": ["national health service number", "health insurance id"],
    "UK_NINO": ["national insurance number"],
}


def _dedupe_labels(labels: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    deduped: list[str] = []
    for label in labels:
        normalized = str(label or "").strip().lower().replace("_", " ")
        normalized = re.sub(r"\s+", " ", normalized)
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        deduped.append(normalized)
    return deduped


def get_model_pii_labels() -> list[str]:
    generated = [
        f"{prefix} {identifier}"
        for prefix in _CONTEXT_PREFIXES
        for identifier in _IDENTIFIER_NOUNS
    ]
    return _dedupe_labels([*_CORE_PII_LABELS, *generated])


def model_pii_taxonomy_metadata() -> dict[str, object]:
    labels = get_model_pii_labels()
    return {
        "version": PII_MODEL_TAXONOMY_VERSION,
        "labelCount": len(labels),
        "generatedCaseVersion": PII_MODEL_GENERATED_CASE_VERSION,
        "recommendedModel": RECOMMENDED_PII_MODEL_ID,
        "fallbackModel": FALLBACK_PII_MODEL_ID,
    }


def sample_value_for_pii_label(label: str, index: int) -> str:
    normalized = str(label or "").strip().lower()
    safe_index = max(1, int(index) + 1)

    if "ip address" in normalized or normalized in ("ipv4", "public ip address", "private ip address"):
        return f"203.0.{113 + (safe_index % 10)}.{1 + (safe_index % 240)}"
    if normalized == "ipv6" or "ipv6" in normalized:
        return f"2001:db8::{safe_index:x}"
    if "mac address" in normalized:
        return f"02:00:5e:{safe_index % 256:02x}:{(safe_index // 2) % 256:02x}:{(safe_index // 3) % 256:02x}"
    if "serial number" in normalized:
        return f"SN-{safe_index:08X}-PRYV"
    if "device id" in normalized or "device identifier" in normalized:
        return f"dev-{safe_index:08d}-a9f3"
    if "email" in normalized:
        return f"person{safe_index}@example.test"
    if "phone" in normalized or "fax" in normalized:
        return f"+1-555-{100 + (safe_index % 800):03d}-{safe_index % 10000:04d}"
    if "street address" in normalized or "mailing address" in normalized or "address" in normalized:
        return f"{1000 + safe_index} Cedar Lane Apt {safe_index % 50}, Springfield, IL 62704"
    if normalized in ("city",):
        return f"Springfield-{safe_index}"
    if normalized in ("state", "province"):
        return "Illinois"
    if "postal code" in normalized or "zip code" in normalized or "postcode" in normalized:
        return f"{10000 + (safe_index % 89999):05d}"
    if normalized == "country" or normalized.endswith(" country"):
        return "United States"
    if "coordinate" in normalized or "latitude" in normalized or "longitude" in normalized:
        return f"37.{safe_index % 10000:04d}, -122.{(safe_index * 7) % 10000:04d}"
    if "location" in normalized:
        return f"Location Trail {safe_index}, San Jose, CA"
    if "suffix" in normalized:
        return ["Jr.", "Sr.", "III", "IV"][safe_index % 4]
    if "first name" in normalized:
        return f"Riley{safe_index}"
    if "middle name" in normalized:
        return f"James{safe_index}"
    if "last name" in normalized:
        return f"Stone{safe_index}"
    if "maiden name" in normalized:
        return f"Taylor Patel{safe_index}"
    if "previous legal name" in normalized or "former legal name" in normalized:
        return f"Morgan Chen{safe_index}"
    if "legal name" in normalized or normalized in ("person", "name") or " name" in normalized:
        return f"Taylor Jordan{safe_index}"
    if "date of birth" in normalized:
        return f"1988-04-{1 + (safe_index % 27):02d}"
    if normalized == "age" or normalized.endswith(" age"):
        return str(18 + (safe_index % 70))
    if "credit card cvv" in normalized or normalized == "cvv" or normalized == "pin" or normalized.endswith(" pin"):
        return f"{100 + (safe_index % 900)}"
    if "credit card expiration" in normalized:
        return f"{1 + (safe_index % 12):02d}/3{safe_index % 10}"
    if "credit card" in normalized:
        return f"4111 1111 1111 {safe_index % 10000:04d}"
    if "iban" in normalized:
        return f"GB82 WEST 1234 5698 {safe_index % 10000:04d} 32"
    if "swift" in normalized:
        return "BOFAUS3NXXX"
    if "routing" in normalized:
        return f"0210000{safe_index % 100:02d}"
    if "bank" in normalized or "account number" in normalized:
        return f"ACCT-{safe_index:010d}"
    if "crypto" in normalized:
        return f"bc1q{safe_index:08x}examplewalletaddress0000000000"
    if "passport" in normalized:
        return f"P{safe_index:08d}"
    if "driver" in normalized or "license number" in normalized:
        return f"D{safe_index:09d}"
    if "social security" in normalized or normalized == "ssn":
        return f"{100 + (safe_index % 800):03d}-{10 + (safe_index % 80):02d}-{1000 + (safe_index % 9000):04d}"
    if "tax" in normalized or "ein" in normalized or "itin" in normalized:
        return f"{10 + (safe_index % 80):02d}-{1000000 + (safe_index % 9000000):07d}"
    if "token" in normalized or "api key" in normalized or "access token" in normalized or "refresh token" in normalized:
        return f"sk-pryv-{safe_index:08d}-abcdef123456"
    if "password" in normalized:
        return f"P@ss-{safe_index:06d}-Vault"
    if "url" in normalized:
        return f"https://example.test/private/{safe_index}"
    if "handle" in normalized or "username" in normalized or "login" in normalized:
        return f"user_{safe_index:06d}"
    if "vehicle identification" in normalized:
        return f"1HGCM82633A{safe_index % 1000000:06d}"
    if "license plate" in normalized:
        return f"PRYV{safe_index % 10000:04d}"
    if "fingerprint" in normalized or "faceprint" in normalized or "voiceprint" in normalized or "biometric" in normalized:
        return f"bio-template-{safe_index:08d}"
    if "digital signature" in normalized:
        return f"sig-{safe_index:08d}-5f2d9c"

    return f"PII-{safe_index:08d}"


def build_model_pii_eval_cases(limit: int | None = None, labels: Sequence[str] | None = None) -> list[dict[str, object]]:
    label_list = list(labels or get_model_pii_labels())
    if limit is not None:
        label_list = label_list[: max(0, int(limit))]

    cases: list[dict[str, object]] = []
    for index, label in enumerate(label_list):
        value = sample_value_for_pii_label(label, index)
        cases.append(
            {
                "id": f"generated-{index + 1:04d}",
                "label": label,
                "text": f"Please process {label}: {value}.",
                "entities": [{"text": value, "label": label}],
            }
        )
    return cases


def _entity_to_label_words(entity: str) -> str:
    return re.sub(r"\s+", " ", str(entity or "").strip().lower().replace("_", " "))


def labels_for_entities(entities: Sequence[str] | None) -> list[str]:
    if not entities:
        return get_model_pii_labels()

    taxonomy = get_model_pii_labels()
    labels: list[str] = []
    for entity in entities:
        entity_name = str(entity or "").strip().upper()
        words = _entity_to_label_words(entity_name)
        labels.append(words)
        labels.extend(_PRESIDIO_ENTITY_LABEL_HINTS.get(entity_name, []))
        for label in taxonomy:
            if words and words in label:
                labels.append(label)
    return _dedupe_labels(labels)


def normalize_text_redaction_engine(value: object | None) -> str:
    engine = str(value or "").strip().lower()
    if engine in ("model", "ml", "gliner", "gliner-pii", "gliner_bi", "gliner-bi"):
        return "model"
    return "presidio"


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)))
    except Exception:
        return default


def _score_threshold(score_threshold: float | None) -> float:
    if score_threshold is not None:
        try:
            return float(score_threshold)
        except Exception:
            pass
    try:
        return float(os.environ.get("PII_MODEL_SCORE_THRESHOLD", "0.5"))
    except Exception:
        return 0.5


def model_directory_digest(root: Path) -> str:
    """Hash names and contents of every file in an immutable, standalone checkpoint."""
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ModelPiiRedactionUnavailable("The PII checkpoint must not contain symlinks.")
        if path.is_dir():
            continue
        if not path.is_file():
            raise ModelPiiRedactionUnavailable("Unexpected file in PII checkpoint.")
        with path.open("rb") as stream:
            file_hash = hashlib.file_digest(stream, "sha256").digest()
        digest.update(path.relative_to(root).as_posix().encode() + b"\0" + file_hash)
    return digest.hexdigest()


def _get_model(model_name: str | None = None):
    root = Path(model_name or os.environ.get("PII_MODEL_NAME", ""))
    expected = os.environ.get("PII_MODEL_SHA256", "")
    if not root.is_absolute() or not root.is_dir() or root.is_symlink() or not re.fullmatch("[0-9a-f]{64}", expected):
        raise ModelPiiRedactionUnavailable("Configure an absolute local PII_MODEL_NAME and PII_MODEL_SHA256.")
    with _MODEL_CACHE_LOCK:
        cached = _MODEL_CACHE.get(expected)
        if cached is not None:
            return cached
        if model_directory_digest(root) != expected:
            raise ModelPiiRedactionUnavailable("PII checkpoint digest mismatch.")
        if not any(root.glob("*.safetensors")) or any(
            path.suffix.lower() in {".bin", ".pt", ".pth", ".ckpt", ".pkl", ".pickle", ".py"}
            for path in root.rglob("*")
        ):
            raise ModelPiiRedactionUnavailable("Require a standalone safetensors checkpoint without code or pickle weights.")
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["TRANSFORMERS_OFFLINE"] = "1"
        try:
            from gliner import GLiNER  # type: ignore
        except Exception as exc:
            raise ModelPiiRedactionUnavailable(
                "Model-backed PII redaction requires the optional gliner package. "
                "Install requirements-pii-model.txt before enabling it."
            ) from exc

        model = GLiNER.from_pretrained(str(root), local_files_only=True, trust_remote_code=False)
        _MODEL_CACHE[expected] = model
        return model


def _chunked(items: Sequence[str], size: int) -> Iterable[list[str]]:
    chunk_size = max(1, int(size or 1))
    for index in range(0, len(items), chunk_size):
        yield list(items[index : index + chunk_size])


def _predict_gliner_entities(
    text: str,
    labels: Sequence[str],
    *,
    threshold: float,
    model_name: str | None = None,
) -> list[dict]:
    model = _get_model(model_name)
    label_batch_size = _env_int("PII_MODEL_LABEL_BATCH_SIZE", 1200)
    predictions: list[dict] = []
    # A single long sequence may silently lose its tail during tokenization.
    # Overlap consecutive windows so short entities can cross a boundary.
    width = 256
    for offset in range(0, len(text), width // 2):
        check_deadline()
        window = text[offset:offset + width]
        for label_batch in _chunked(list(labels), label_batch_size):
            batch = model.predict_entities(window, label_batch, threshold=threshold)
            if not isinstance(batch, list) or not all(isinstance(p, dict) for p in batch):
                raise ModelPiiRedactionUnavailable("Invalid PII detector output.")
            for item in _normalize_predictions(window, batch):
                predictions.append({
                    "start": item.start + offset, "end": item.end + offset,
                    "score": item.score, "label": item.label,
                })
        if offset + width >= len(text):
            break
    return predictions


def _normalize_predictions(text: str, predictions: Sequence[dict]) -> list[ModelPiiDetection]:
    detections: list[ModelPiiDetection] = []
    for prediction in predictions:
        try:
            start = int(prediction.get("start"))
            end = int(prediction.get("end"))
        except (TypeError, ValueError) as exc:
            raise ModelPiiRedactionUnavailable("Invalid PII detector span.") from exc
        if start < 0 or end <= start or end > len(text):
            raise ModelPiiRedactionUnavailable("PII detector span outside input.")

        # Always mask the original characters, even when the tokenizer normalizes them.
        span_text = text[start:end]

        label = str(prediction.get("label") or prediction.get("entity") or "pii").strip()
        try:
            score = float(prediction.get("score", 0.0))
        except Exception:
            score = 0.0
        detections.append(
            ModelPiiDetection(
                text=span_text,
                start=start,
                end=end,
                label=label or "pii",
                score=score,
            )
        )
    return detections


def _strip_labeled_value(value: str) -> str:
    stripped = str(value or "").strip(" \t\r\n\"'`")
    while stripped and stripped[-1] in ".,;":
        stripped = stripped[:-1].rstrip()
    return stripped


def _labeled_value_detections(text: str, labels: Sequence[str]) -> list[ModelPiiDetection]:
    detections: list[ModelPiiDetection] = []
    lower_text = text.lower()
    for label in sorted(_dedupe_labels(labels), key=len, reverse=True):
        label_lower = label.lower()
        search_from = 0
        while True:
            label_start = lower_text.find(label_lower, search_from)
            if label_start < 0:
                break
            search_from = label_start + 1
            if label_start > 0 and (text[label_start - 1].isalnum() or text[label_start - 1] == "_"):
                continue

            cursor = label_start + len(label_lower)
            if cursor < len(text) and (text[cursor].isalnum() or text[cursor] == "_"):
                continue
            while cursor < len(text) and text[cursor].isspace():
                cursor += 1
            if cursor >= len(text) or text[cursor] not in ":=":
                continue
            cursor += 1
            while cursor < len(text) and text[cursor].isspace():
                cursor += 1
            if cursor >= len(text):
                continue

            value_end = len(text)
            for delimiter in ("\n", ";"):
                delimiter_at = text.find(delimiter, cursor)
                if delimiter_at >= 0:
                    value_end = min(value_end, delimiter_at)
            sentence_at = text.find(". ", cursor)
            if sentence_at >= 0:
                value_end = min(value_end, sentence_at)

            raw_value = text[cursor:value_end]
            value = _strip_labeled_value(raw_value)
            if not value:
                continue
            value_start = text.find(value, cursor, value_end)
            if value_start < 0:
                continue
            detections.append(
                ModelPiiDetection(
                    text=value,
                    start=value_start,
                    end=value_start + len(value),
                    label=label,
                    score=1.0,
                )
            )
    return detections


def _merge_overlapping(text: str, detections: Sequence[ModelPiiDetection]) -> list[ModelPiiDetection]:
    selected: list[ModelPiiDetection] = []
    for detection in sorted(detections, key=lambda d: (d.start, -d.end, -d.score)):
        if not selected or selected[-1].end <= detection.start:
            selected.append(detection)
            continue
        previous = selected[-1]
        end = max(previous.end, detection.end)
        best = max(previous, detection, key=lambda d: d.score)
        selected[-1] = ModelPiiDetection(
            text[previous.start:end], previous.start, end, best.label, best.score,
        )
    return selected


def _placeholder_type(label: str) -> str:
    ph_type = re.sub(r"[^A-Za-z0-9]+", "_", str(label or "PII")).strip("_").upper()
    ph_type = re.sub(r"_+", "_", ph_type)
    if not ph_type:
        ph_type = "PII"
    if ph_type[0].isdigit():
        ph_type = f"PII_{ph_type}"
    return ph_type[:80]


def _make_placeholder(label: str, count: int) -> str:
    return f"<{_placeholder_type(label)}_{count}>"


def _multi_replace(text: str, replacements: dict[str, str]) -> str:
    if not replacements:
        return text
    ordered = sorted(replacements.items(), key=lambda item: len(item[0]), reverse=True)
    escaped = {re.escape(key): value for key, value in ordered}
    pattern = re.compile("|".join(escaped.keys()))
    return pattern.sub(lambda match: escaped[re.escape(match.group(0))], text)


def anonymize_prompt_with_model(
    prompt: str,
    entities: list[str] | None = None,
    *,
    labels: Sequence[str] | None = None,
    score_threshold: float | None = None,
    model_name: str | None = None,
) -> dict[str, object]:
    prompt_text = prompt or ""
    if not prompt_text:
        return {
            "clean_prompt": prompt_text,
            "pii_parameters": {},
            "redaction_engine": "model",
        }

    label_list = _dedupe_labels(labels or labels_for_entities(entities))
    label_limit = _env_int("PII_MODEL_LABEL_LIMIT", 0)
    if label_limit > 0:
        label_list = label_list[:label_limit]

    threshold = _score_threshold(score_threshold)
    raw_predictions = _predict_gliner_entities(
        prompt_text,
        label_list,
        threshold=threshold,
        model_name=model_name,
    )
    detections = _merge_overlapping(
        prompt_text, [
            *_labeled_value_detections(prompt_text, label_list),
            *_normalize_predictions(prompt_text, raw_predictions),
        ]
    )

    text_to_placeholder: dict[str, str] = {}
    entity_counts: dict[str, int] = {}
    pii_parameters: dict[str, str] = {}
    for detection in detections:
        if detection.text in text_to_placeholder:
            continue
        ph_type = _placeholder_type(detection.label)
        next_count = entity_counts.get(ph_type, 0) + 1
        placeholder = _make_placeholder(detection.label, next_count)
        while placeholder in prompt_text:
            next_count += 1
            placeholder = _make_placeholder(detection.label, next_count)
        entity_counts[ph_type] = next_count
        text_to_placeholder[detection.text] = placeholder
        pii_parameters[placeholder] = detection.text

    replacements = {
        pii_value: placeholder
        for placeholder, pii_value in pii_parameters.items()
    }
    clean_prompt = _multi_replace(prompt_text, replacements)

    return {
        "clean_prompt": clean_prompt,
        "pii_parameters": pii_parameters,
        "redaction_engine": "model",
        "model_name": model_name or os.environ.get("PII_MODEL_NAME") or RECOMMENDED_PII_MODEL_ID,
        "label_count": len(label_list),
        "detected_count": len(pii_parameters),
        "score_threshold": threshold,
        "taxonomy_version": PII_MODEL_TAXONOMY_VERSION,
    }
