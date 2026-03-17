import os


DEFAULT_SPACY_MODEL_CANDIDATES = (
    "en_core_web_lg",
    "en_core_web_md",
    "en_core_web_sm",
)


def get_spacy_model_candidates() -> list[str]:
    configured = os.environ.get("SPACY_MODEL_NAME", "").strip()
    candidates = []
    if configured:
        candidates.append(configured)
    candidates.extend(DEFAULT_SPACY_MODEL_CANDIDATES)

    deduped = []
    seen = set()
    for candidate in candidates:
        if candidate and candidate not in seen:
            deduped.append(candidate)
            seen.add(candidate)
    return deduped


def detect_spacy_model_name() -> str:
    import spacy  # type: ignore

    errors: dict[str, str] = {}
    for candidate in get_spacy_model_candidates():
        try:
            spacy.load(candidate)
            return candidate
        except Exception as exc:
            errors[candidate] = str(exc)

    configured = ", ".join(get_spacy_model_candidates())
    raise RuntimeError(f"No usable spaCy model found among: {configured}. Errors: {errors}")
