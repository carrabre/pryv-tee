from __future__ import annotations

"""
Custom PII Recognizers for Aggressive Detection
Provides pattern-based and context-aware recognizers to catch PII that NLP models miss.
"""
import copy
import hashlib
import ipaddress
import marshal
import os
import secrets
import threading
import time
import unicodedata
import zlib
from collections import OrderedDict
from collections.abc import Callable
from contextvars import ContextVar, copy_context
from functools import lru_cache
from typing import List

import regex
from presidio_analyzer import (
    Pattern,
    PatternRecognizer,
    RecognizerResult,
    predefined_recognizers,
)
from presidio_analyzer.nlp_engine import NlpArtifacts

from public_names import is_first_name, without_public_names

# Passed instead of a spaCy analysis when only the pattern rules should run.
_NO_NLP = NlpArtifacts([], [], [], [], None, "en")

_CJK = r"[\p{Han}\p{Hiragana}\p{Katakana}\p{Hangul}]"
_HTML = {
    "&nbsp;": " ", "&#160;": " ", "&#xa0;": " ", "&#45;": "-", "&#8209;": "-", "&#8211;": "-",
    "&ndash;": "-", "&hyphen;": "-", "&#64;": "@", "&#x40;": "@", "&commat;": "@",
}
_HTML_ENTITY = regex.compile("|".join(map(regex.escape, _HTML)), regex.I)
_JOINTS = regex.compile(
    r"(?P<dash>(?:(?<=\d)|(?=.\d))[\u2010-\u2014\u2212\ufe58\ufe63\uff0d])"
    r"|(?P<mark>[*`_]{1,3}(?=\d)|(?<=\d)[*`_]{1,3}|(?<=[:=])[*_]{1,3}(?=\h))"
    r"|(?P<wrap>(?:(?<=@)|(?<=\d)|(?<=\d[-)]))\r?\n[>\h]*(?=[a-z0-9]))"
    rf"|(?P<edge>(?<=[a-z0-9])(?={_CJK})|(?<={_CJK})(?=[a-z0-9+]))",
    regex.I,
)

# spaCy's model reads English only and guesses on everything else. These decide which guesses count.
_WORD = regex.compile(r"[^\W\d_]+")
_ENGLISH = frozenset(
    "the and of to is for that it with are this be by at from you your my we can how what please if have does not "
    "she his her they our but why when which who write give make explain".split()
)
_GERMAN = frozenset(
    "der die das und ist nicht mit den dem ein eine einen ich sie wir wie auf für von zu im bei oder wird werden an am "
    "vom zum zur bitte mir mein meine unter hat haben kein noch nach aus über wo wann schreibe schreib erkläre".split()
)
_OTHER_LANGUAGE = frozenset(
    "le les des et est une un dans pour que qui vous je il elle nous sur avec pas du au aux mon ma ce cette "
    "el los las y es una unos con para por que del se su al lo como más mi tu está qué cómo "
    "o os um uma não com dos da do em ao mais são meu minha você como quanto "
    "il gli della di che non sono per una con nel dei alla più come mio quanto "
    "het een van niet voor zijn met aan op te hoe nie jest się dla oraz jak bir ve için ile bu nasıl".split()
)
_PARTICLE = r"(?:d[aeio]|das|dos|del|della|de\h+la|du|von(?:\h+de[rn])?|van(?:\h+de[nr]?)?|zu|la|le|al|el|bin|ibn|y|e|of|the)"
_NAME_WORD = r"\p{Lu}[\p{Ll}\p{M}’'-]{1,45}(?:\p{Lu}\p{Ll}+)?"
_CAPITAL_WORD = r"\p{Lu}(?:[\p{L}\p{M}’'-]|\.(?!\p{L}\p{L}))*"
_CAPITALIZED = regex.compile(rf"(?<![\p{{L}}\p{{N}}_$.]){_CAPITAL_WORD}(?:\h+(?:{_PARTICLE}\h+)?{_CAPITAL_WORD})*")
_CAMEL_CASE = regex.compile(r"(?!Mc|Mac|De|Di|Du|La|Le|Van|Von|Fitz|O['’]|D['’])\p{Lu}?\p{Ll}+\p{Lu}|\p{Lu}\p{Ll}+\p{Lu}\p{Ll}+\p{Lu}")
# In a language the model cannot read, two capitalized words in a row inside a sentence are a name.
_NAME_IN_TEXT = regex.compile(
    rf"(?<=[\p{{L}}\p{{N}},:;(]\h|[:,]\n){_NAME_WORD}(?:\h+(?:{_PARTICLE}\h+)?{_NAME_WORD}){{1,3}}")
_NEXT_NAME = regex.compile(rf"\h+(?:{_PARTICLE}\h+)?\p{{Lu}}[\p{{L}}\p{{M}}’'-]+(?:\h+\p{{Lu}}[\p{{L}}\p{{M}}’'-]+)?")
_PREVIOUS_NAME = regex.compile(r"(?<!\p{L})(\p{Lu}[\p{L}\p{M}’'-]+)\h$")
_CALENDAR = regex.compile(
    r"\d{1,4}\h?[./-]\h?\d{1,2}\h?[./-]\h?\d{1,4}|(?=.*\d)\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)", regex.I)
_PRONOUN_DE = regex.compile(r"Sie|Ihr\p{L}{0,2}|Ihnen|Du|Dein\p{L}{0,2}")
_BIRTH = regex.compile(r"\b(?:born|birth\w*|dob|d\.o\.b)\b[^\n]{0,30}$", regex.I)
_LANGUAGE_NAME = regex.compile(r"\b(?:in|into|to|speaks?|speaking|learn|learning)\h$", regex.I)
# Without a scheme or a path, "main.rs", "Date.now" and "record.id" are far more often code than links.
_CODE_NOT_LINK = regex.compile(
    r"[\"']?[\w.-]+\.(?:py|rs|sh|md|now|id|is|at|host|name|run|link|pro|info|page|call|new|map|data|group|select|events|store)[\"']?", regex.I)
# Products and scales that the model labels as people or places. None of them is a common name.
_NOT_A_PERSON = frozenset(
    "openai chatgpt gpt gemini copilot grok llama mistral deepseek perplexity anthropic google microsoft github gitlab "
    "linkedin facebook instagram whatsapp tiktok youtube reddit slack zoom excel python java javascript typescript "
    "react docker kubernetes linux ubuntu windows android ios iphone macos postgres redis nginx celsius fahrenheit "
    "ai ia api url pdf csv json html css sql vpn faq sso mfa gdpr hipaa saas b2b".split()
)


def _language(text: str) -> str:
    """English ("en"), German ("de") or another language, by counting function words."""
    words = [w.lower() for w in _WORD.findall(text[:4000]) if len(w) == 1 or not w.isupper()]
    if 2 * sum(map(str.isascii, words)) < len(words):
        return "other"
    counts = {"en": sum(w in _ENGLISH for w in words),
              "de": sum(w in _GERMAN for w in words) + any(c in text for c in "äöüß"),
              "other": sum(w in _OTHER_LANGUAGE for w in words) + any(c in text for c in "áéíóúàèìòùâêôãõçñ¿¡")}
    return max(counts, key=counts.get)


# Set while a long text is read in parts.
_WHOLE_TEXT_LANGUAGE: ContextVar[str | None] = ContextVar("whole_text_language", default=None)


# The types that spaCy still looks for when the local models find the names, places and dates.
_BESIDE_MODELS: ContextVar[frozenset | None] = ContextVar("beside_models", default=None)


def _languages(part: str) -> set[str]:
    """The language of a part and of the whole text. A conversation can change its language, so a
    name counts if it is plausible in either."""
    return {_language(part), _WHOLE_TEXT_LANGUAGE.get() or _language(part)}


def _canonical_form(text: str):
    """Plain letters and digits for compatibility forms and HTML entities, without invisible
    characters, and the original span of each character."""
    chars, starts, ends = [], [], []
    entities = {m.start(): m for m in _HTML_ENTITY.finditer(text)}
    index = 0
    while index < len(text):
        char, end = text[index], index + 1
        if index in entities:
            char, end = _HTML[entities[index][0].lower()], entities[index].end()
        elif char.isdecimal():
            char = str(unicodedata.decimal(char))
        elif not char.isascii():
            char = "" if unicodedata.category(char) == "Cf" else unicodedata.normalize("NFKC", char)
        chars.append(char)
        starts += [index] * len(char)
        ends += [end] * len(char)
        index = end
    return "".join(chars), starts, ends


def _plain_form(text: str):
    """Ordinary separators, so that a number or address split by typographic dashes, Markdown marks,
    a line wrap or a neighbouring CJK character reads as one value. None if nothing changes."""
    parts, starts, ends, last = [], [], [], 0
    for joint in _JOINTS.finditer(text):
        begin, end = joint.span()
        kind = joint.lastgroup
        if kind == "dash":
            new = "-"
        elif kind == "mark" and not (text[max(0, begin - 1):begin].isalpha() or text[end:end + 1].isalpha()):
            new = ""
        elif kind == "wrap" and text[begin - 1] in "@-":
            new = ""
        elif kind == "wrap" and not (
            text[end].isdigit() and any(map(str.isalpha, text[text.rfind("\n", 0, begin) + 1:begin]))
        ):
            continue  # a column of numbers, not one number that ran over the end of a line
        else:
            new = " "
        parts += [text[last:begin], new]
        starts += [*range(last, begin), *[begin] * len(new)]
        ends += [*range(last + 1, begin + 1), *[end] * len(new)]
        last = end
    if not parts:
        return None
    starts += range(last, len(text))
    ends += range(last + 1, len(text) + 1)
    return "".join(parts) + text[last:], starts, ends


class _ModelRecognizer(predefined_recognizers.SpacyRecognizer):
    """Names, places, nationalities and dates found by the English spaCy model, without its known
    false alarms. Filtering here, not afterwards, matters: Presidio drops a rule's hit when a wider
    model hit of the same type contains it."""

    def __init__(self):
        # Presidio also claims EMAIL, ID and AGE, which this model never returns.
        super().__init__(name="SpacyRecognizer", supported_entities=["PERSON", "LOCATION", "NRP", "DATE_TIME", "ORGANIZATION"])

    def analyze(self, text, entities, nlp_artifacts=None):
        hits = super().analyze(text, entities, nlp_artifacts)
        if (wanted := _BESIDE_MODELS.get()) is not None:
            hits = [hit for hit in hits if hit.entity_type in wanted]
        languages = _languages(text) if hits else ()
        return [part for hit in hits for language in languages for part in _trusted_parts(hit, text, language)]


def _trusted_parts(hit, text: str, language: str) -> list:
    """The parts of a model hit that look like what the model says they are."""
    value, before = text[hit.start:hit.end], text[max(0, hit.start - 40):hit.start]
    if hit.entity_type == "DATE_TIME":
        # A calendar date identifies someone; "3 days", "Monday" and "2026" do not, except as a birth date.
        dated = _CALENDAR.search(value) or (_BIRTH.search(before) and any(map(str.isdigit, value)))
        return [hit] if dated else []
    if hit.entity_type == "ORGANIZATION":
        return [hit]
    if hit.entity_type == "NRP" and _LANGUAGE_NAME.search(before):
        return []  # "Translate this into French"
    if language == "de":
        return []  # every noun is capitalized: the name rules below are more reliable
    if language == "en" and value.islower() and text.islower():
        return [] if regex.search(r"[\d_:/@<>=]", value) else [hit]  # all-lowercase chat
    kept = []
    for name in _CAPITALIZED.finditer(value):
        found = name[0].rstrip(" .-'’")
        start, end = hit.start + name.start(), hit.start + name.start() + len(found)
        single = " " not in found
        if single and hit.entity_type == "PERSON":
            # The model often finds only one half of "Florian Zimmermann" or "PRIYA ANDERSON".
            if more := _NEXT_NAME.match(text, end):
                end, single = more.end(), False
            elif more := _PREVIOUS_NAME.search(text, max(0, start - 48), start):
                if (more[1].isupper() and found.isupper()) or _mid_sentence(text, more.start(1)):
                    start, single = more.start(1), False
        if single and (
            len(found) < 2
            or found.lower() in _NOT_A_PERSON
            or (hit.entity_type == "LOCATION" and found.replace(".", "") in ("US", "USA", "UK", "EU"))  # names nobody
            or (found.isupper() and not text.isupper())  # an abbreviation or a constant
            or _CAMEL_CASE.match(found) or text[max(0, start - 1):start] in tuple("</_$\\") or text[end:end + 1] in tuple("(<{[=_")
            or (language != "en" and not _mid_sentence(text, start))
        ):
            continue
        part = copy.copy(hit)
        part.start, part.end = start, end
        kept.append(part)
    return kept


_TECHNICAL_CODE = regex.compile(
    r"^(?:(?:ORA|ERR|HTTP|SQL|CVE|CWE|RFC|ISO|IEEE|KB|GHSA)[-_ ]?\d{3,}(?:-\d+)?|"
    r"0x[0-9a-fA-F]{6,16}|"
    r"\d{3}-\d{7}-\d{7}|"
    r"(?:process\.env|os\.environ|env)\.[A-Z][A-Z0-9_]{2,}|"
    r"(?:YOUR|MY|USER|FIRST|LAST|FULL|CUSTOMER|CLIENT|SAMPLE|DUMMY|TEST|PLACEHOLDER)_[A-Z0-9_]{2,}|"
    r"(?i:your_(?:user|username|name|email|token|key|password|secret)))$"
)


_BARE_IM = regex.compile(r"(?<!\p{L})im\h+$", regex.I)
_ZU = regex.compile(r"zu\h+\p{Lu}\p{Ll}+")


def _is_german_phrase(text: str, start: int, value: str) -> bool:
    """"im Zweiten Weltkrieg", which reads like "im John Smith", and "mein Freund zu Weihnachten"."""
    if _ZU.fullmatch(value):
        return True
    return bool(_BARE_IM.search(text[max(0, start - 6):start])) and not is_first_name(value.split()[0])


def _is_code_or_count(hit, text: str) -> bool:
    """Known false alarms of the built-in pattern rules."""
    value = text[hit.start:hit.end]
    if hit.entity_type == "PERSON" and _is_german_phrase(text, hit.start, value):
        return True
    stripped = value.strip().strip("'\"`")
    if hit.entity_type != "SECRET" and stripped and _TECHNICAL_CODE.fullmatch(stripped):
        return True
    if hit.entity_type == "US_DRIVER_LICENSE":
        return hit.score < 0.4 or len(value) < 5  # without "license" nearby: "v1", "Q3", "120400"
    if hit.entity_type == "PHONE_NUMBER":
        return max(sum(map(str.isdigit, value)), len(_SPELLED_DIGITS.findall(value))) < 7
    if hit.entity_type == "IP_ADDRESS" and ":" in value:  # "std::cout", and "::1", which is every computer
        return sum(map(str.isalnum, value)) < 5
    if hit.entity_type == "URL":  # "total.toFixed"
        return text[hit.end:hit.end + 1].isalnum() or bool(_CODE_NOT_LINK.fullmatch(value))
    return False


def _mid_sentence(text: str, start: int) -> bool:
    before = text[:start].rstrip()
    return bool(before) and before[-1] not in ".!?¿¡:;\n\"“”«»(-–•|" and "\n" not in text[len(before):start]


_NAME_PART = regex.compile(r"\p{Lu}[\p{L}\p{M}’'-]{2,}")


_NOT_AN_OWNER = frozenset(
    "info sales support team contact office help helpdesk admin service services customer hello jobs press billing accounts booking bookings orders reply mail post kontakt".split()
)


def _plain_letters(word: str) -> str:
    return "".join(filter(str.isalpha, unicodedata.normalize("NFKD", word))).casefold()


# "my boss Harper Lee": somebody that the user knows. Only German has a capital letter in "Mein Nachbar".
_SOMEBODY_KNOWN = regex.compile(
    r"\b(?:(?:mein|unser)\p{L}{0,2}\h+\p{L}+"
    r"|(?:my|our|mon|ma|notre|mi|nuestr[oa]|mio|mia|nostr[oa]|m[oó]j|moja|mijn|onze|min|mitt|vår|meu|minha|noss[oa])\h+(?-i:\p{Ll})\p{L}+)"
    r",?\h+\K\p{L}+", regex.I)


@lru_cache(maxsize=1)
def _introductions() -> list:
    names = {"NAME_AFTER_LABEL", "NAME_AFTER_PHRASE", "NAME_AFTER_MY_NAME_IS", "NAME_AFTER_I_AM", "NAME_AFTER_GREETING", "NAME_AFTER_SIGN_OFF",
             "NAME_IN_SIGN_OFF_LINE", "NAME_UNDER_LABEL", "NAME_OF_DEVICE"}
    rules = [pattern.regex for pattern in create_name_context_recognizer().patterns if pattern.name in names]
    return [regex.compile(rule, regex.I | regex.M | regex.S) for rule in rules] + [_SOMEBODY_KNOWN]


def _introduced(text: str) -> list:
    """Where the text says whose name it is: "My name is …", "Dear …", "Patient: …"."""
    found = [match for rule in _introductions() for match in rule.finditer(text) if match[0]]
    return [match.span() for match in found if not _is_german_phrase(text, match.start(), match[0])]


def _names_in_emails(text: str, hits: list) -> list:
    """"Olu Fadeyi olu.fadeyi@example.com": an address often spells out who owns it."""
    owners = {_plain_letters(text[hit.start:hit.end].partition("@")[0]) for hit in hits if hit.entity_type == "EMAIL_ADDRESS"}
    owners = {owner for owner in owners if len(owner) >= 5}
    if not owners:
        return []
    found, words = [], [(match.span(), _plain_letters(match[0])) for match in regex.finditer(r"\p{L}[\p{L}\p{M}'’-]*", text)]
    for ((start, middle), first), ((after, end), second) in zip(words, words[1:]):
        if text[middle:after] not in (" ", ", ", "\t") or not first or not second or {first, second} & _NOT_AN_OWNER:
            continue
        if owners & {first + second, second + first, first[0] + second, second + first[0], first + second[0]}:
            found.append(RecognizerResult("PERSON", start, end, 0.8))
    return found


def _name_repeats(text: str, hits: list) -> list:
    """Once a full name is known, its parts are known too: "John Smith ... Smith's ... john smith"."""
    def mentions(words, within, flags=0):
        if not words:
            return []
        options = "|".join(sorted(map(regex.escape, words), key=len, reverse=True))
        # The regex module would keep the pattern, and the names in it, for later.
        rule = regex.compile(rf"(?<![\p{{L}}\p{{N}}])(?:{options})(?![\p{{L}}\p{{N}}])", flags, cache_pattern=False)
        return [m.span() for m in rule.finditer(within)]

    names = {text[h.start:h.end] for h in hits if h.entity_type == "PERSON"}
    full = {name for name in names if "\n" not in name and len(_NAME_PART.findall(name)) > 1}
    found, others, last = mentions(full, text, regex.I), [], 0
    for start, end in found:
        others += [text[last:start], " " * (end - start)]
        last = end
    rest = "".join(others) + text[last:]
    # "Mark" is no longer a sure sign of the person when the text also uses the word "mark".
    parts = {part for name in full for part in _NAME_PART.findall(name) if part.lower() not in _NOT_A_PERSON}
    common = {rest[start:end] for start, end in mentions({part.lower() for part in parts}, rest)}
    found += mentions({part for part in parts if part.lower() not in common}, text)
    return [RecognizerResult("PERSON", start, end, 0.8) for start, end in found]


# app.py sets these for the text of one request: when to give up, in time.monotonic() seconds, the
# signed-in account, and texts without anything to hide.
REDACTION_DEADLINE: ContextVar[float | None] = ContextVar("redaction_deadline", default=None)
REDACTION_ACCOUNT: ContextVar[str | None] = ContextVar("redaction_account", default=None)
# What the model may see as it is: its own earlier answers, and values that the user decided to show.
REDACTION_VISIBLE: ContextVar[str] = ContextVar("redaction_visible", default="")


def check_deadline() -> None:
    """Nobody waits for a result after the deadline, so stop and let others use the CPU."""
    deadline = REDACTION_DEADLINE.get()
    if deadline is not None and time.monotonic() > deadline:
        raise TimeoutError("Redaction stopped at its deadline")


class AccountResults:
    """Earlier results for the same account and input. A preview, its send and every later turn hold
    the same text. Keys are digests with a random key, and values must not contain any text. Accounts
    never share results: a faster answer would tell one what another one sent."""

    _KEEP_S = 3600

    def __init__(self, max_entries: int):
        self._entries: OrderedDict[bytes, tuple[float, bytes]] = OrderedDict()
        self._max_entries = max_entries
        self._lock = threading.Lock()
        self._secret = secrets.token_bytes(32)

    def get(self, compute: Callable[[], bytes], *inputs) -> bytes:
        account = REDACTION_ACCOUNT.get()
        if account is None:
            return compute()
        key = hashlib.blake2b(repr((account, *inputs)).encode("utf-8", "surrogatepass"), key=self._secret, digest_size=32).digest()
        now = time.monotonic()
        with self._lock:
            while self._entries and next(iter(self._entries.values()))[0] < now - self._KEEP_S:
                self._entries.popitem(last=False)
            _, value = self._entries.get(key, (now, None))
        if value is None:
            value = compute()
        with self._lock:
            self._entries[key] = (now, value)
            self._entries.move_to_end(key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)
        return value


_PIECE, _OVERLAP = 4000, 400
_piece_results = AccountResults(2000)
# Marks alone say nothing about anyone, but a long row of them costs spaCy quadratic time.
_ROW_OF_MARKS = regex.compile(r"((?:[^\w\s]|_){16})((?:[^\w\s]|_){32,})((?:[^\w\s]|_){16})")
_PAUSE = regex.compile(r"(?<!\s)\s")
_NOT_IN_A_LINK_OR_KEY = regex.compile(r"[\"'`<>{}|\\^,;]|[^\x00-\x7F]")


def _pieces(text: str):
    """Overlapping parts, so that time and memory grow with the text and not with its square. A part
    ends before a space or, without one, before a mark that no link or key contains. The text itself
    decides which one, so that a change early in a conversation does not move every later part."""
    start = 0
    while len(text) - start > _PIECE:
        middle, last = start + _PIECE // 2, start + _PIECE
        ends = ([m.start() for m in _PAUSE.finditer(text, middle, last)]
                or [m.start() for m in _NOT_IN_A_LINK_OR_KEY.finditer(text, middle, last)] or [last])
        end = max(ends, key=lambda i: zlib.crc32(text[i - 16:i].encode("utf-8", "surrogatepass")))
        yield start, end
        start = end - _OVERLAP
    yield start, len(text)


# A token or link of over 200 characters. Private keys contain line breaks.
_LONG_VALUE = regex.compile(r"(?<!\S)\S{200}|-----BEGIN ")


def _long_values(analyzer, text: str, entities: list | None):
    """Private keys, tokens and links can be longer than two parts overlap: their rules read the whole text."""
    if not _LONG_VALUE.search(text):
        return
    for recognizer in analyzer.registry.recognizers:
        entity = recognizer.supported_entities[0]
        if entity in ("SECRET", "URL") and entity in (entities or [entity]):
            for pattern in recognizer.patterns:
                check_deadline()
                for match in regex.finditer(pattern.regex, text, regex.I | regex.M | regex.S):
                    if len(match[0]) >= _OVERLAP // 2:
                        yield RecognizerResult(entity, *match.span(), pattern.score)


def analyze_private_text(analyzer, text: str, *, with_models: bool | str = True, **options):
    """Everything private in the text: merged ranges in original string coordinates. `with_models` is
    "elsewhere" if the local models read the same text in another form. Then only the rules run here,
    without the English model, as they do beside the local models."""
    models = None
    if with_models:
        from pii_local_model import configured_directory

        models = configured_directory()

    results = []
    language = _language(text) if len(text) > _PIECE else None
    for start, end in _pieces(text):
        check_deadline()
        piece = text[start:end]
        hits = marshal.loads(_piece_results.get(
            lambda: marshal.dumps(copy_context().run(_rule_hits, analyzer, piece, language, models is None, options)),
            piece, language, models is None, sorted(options.items(), key=str),
        ))
        for a, b, entity, score in hits:
            # A place near a cut belongs to the part that also shows what stands around it.
            if (start == 0 or b > _OVERLAP // 2) and (end == len(text) or a < end - start - _OVERLAP // 2):
                results.append(RecognizerResult(entity, start + a, start + b, score))
    if len(text) > _PIECE:
        results += _long_values(analyzer, text, options.get("entities"))
    if models is not None and with_models != "elsewhere":
        results += _model_hits(text, models, options.get("entities"), results)
    results = without_public_names(text, results, _introduced)
    if "PERSON" in (options.get("entities") or ["PERSON"]):
        results += _names_in_emails(text, results)
        results += _name_repeats(text, results)

    # Every eleventh number of ten digits passes the check of an NHS number, also "888-555-0142".
    has_nhs = "nhs" in text.casefold()

    def label_order(hit):  # the same label in every process
        score = hit.score if has_nhs or hit.entity_type != "UK_NHS" else min(hit.score, 0.4)
        return hit.start, -hit.end, -score, hit.entity_type

    # Keeping just the highest scoring hit can expose the end of a longer one.
    merged = []
    for hit in sorted(results, key=label_order):
        if merged and hit.start < merged[-1].end:
            merged[-1].end = max(merged[-1].end, hit.end)
        else:
            merged.append(hit)
    for hit in merged:  # some rules match a space or a bracket before a value, which would come back with it
        while hit.start < hit.end - 1 and (text[hit.start].isspace() or text[hit.start] == "(" and ")" not in text[hit.start:hit.end]):
            hit.start += 1
    # A label from an earlier turn ("my password is <SECRET_1>") is not a new value.
    return [hit for hit in merged if not _ONLY_A_LABEL.fullmatch(text[hit.start:hit.end])]


def _model_hits(text: str, directory: str, entities: list | None, rule_hits: list) -> list:
    """What the local models find of the wanted types, in original string coordinates."""
    from pii_local_model import detect, is_nym

    readable, starts, ends = _readable_form(text)
    wanted = {*entities, *(["DATE"] if "DATE_TIME" in entities else [])} if entities else None
    nym = is_nym(directory)
    if nym and wanted and set(get_aggressive_entities()) <= wanted:
        wanted.add("PII")
    hits, numbers = [], []
    for hit in detect(readable, directory):
        hit.start, hit.end = starts[hit.start], ends[hit.end - 1]
        value = text[hit.start:hit.end].lower()
        if (wanted is not None and hit.entity_type not in wanted) or value in _NOT_A_PERSON or value in _NOT_AN_ACCOUNT:
            continue
        if hit.entity_type == "DATE" and not _is_calendar_date(value) or hit.entity_type == "LOCATION" and value.replace(".", "") in ("us", "usa", "uk", "eu"):
            continue
        if hit.entity_type in ("PERSON", "USERNAME", "NRP") and (initials := _INITIALS.search(text, max(0, hit.start - 12), hit.start)):
            hit.start = initials.start()  # "a. petrossian"
        (numbers if not nym and _is_bare_number(hit.entity_type, value) else hits).append(hit)
    # The models take many a bare number for a postcode, a flat or a card code: "15% of 86400", "bake at 350 F".
    # A real one stands beside another hidden value, or after a word such as "pin" that the rules know.
    hidden = bytearray(len(text))
    for hit in [*rule_hits, *hits]:
        hidden[hit.start:hit.end] = b"\1" * (hit.end - hit.start)
    return hits + [hit for hit in numbers if any(hidden[max(0, hit.start - 3):hit.end + 3])]


# Technical words that the models take for user names
_NOT_AN_ACCOUNT = frozenset("md5 sha1 sha256 sha512 base64 utf8 http https ssh ssl tls tcp udp dns jwt oauth localhost admin root".split())
_INITIALS = regex.compile(r"(?<![\p{L}\p{N}.])(?:\p{L}\.\h?){1,3}$")
_DAY_AND_MONTH = regex.compile(r"(?:0?[1-9]|[12]\d|3[01])\h?[./-]\h?(?:0?[1-9]|1[0-2])\.?|(?:0?[1-9]|1[0-2])[/-](?:0?[1-9]|[12]\d|3[01])")
_LETTERS = regex.compile(r"\p{L}+")
# "45 minutes", "3 Tage", "2026年"
_PERIODS = frozenset(
    "s sec secs second seconds min mins minute minutes h hr hrs hour hours day days week weeks month months year years yr yrs old ago "
    "sekunde sekunden minuten stunde stunden tag tage tagen woche wochen monat monate monaten jahr jahre jahren uhr "
    "segundo segundos minuto minutos hora horas día días dia dias semana semanas mes meses mês año años ano anos "
    "seconde secondes heure heures jour jours semaine semaines mois an ans année années ora ore minuti giorno giorni settimana settimane mese mesi anno anni "
    "uur dag dagen week weken maand maanden jaar 秒 分 分钟 時間 小时 日間 天 周 週間 か月 個月 个月 年 分间 초 분 시간 일 주 개월 년".split()
)


def _is_calendar_date(value: str) -> bool:
    """A calendar date identifies someone. "Monday", "45 minutes" and "2026" do not."""
    words = _LETTERS.findall(value)
    return any(map(str.isnumeric, value)) and not (words and all(word in _PERIODS for word in words))


def _is_bare_number(entity: str, value: str) -> bool:
    """At most five digits and one letter, or a single letter or mark. Not a day with its month, a code of four
    characters, or a single character of a script in which it can be a name."""
    letters, digits = [char for char in value if char.isalpha()], sum(map(str.isdigit, value))
    if digits > 5 or len(letters) > 1 or (letters and not digits and not letters[0].isascii()):
        return False
    if entity == "DATE" and _DAY_AND_MONTH.fullmatch(value):
        return False
    return not (entity == "SECRET" and digits + len(letters) > 3)


_ONLY_A_LABEL = regex.compile(r"\W*<[A-Z][A-Z0-9_]*_\d{1,4}>\W*")


def _readable_form(text: str):
    """The text and the original span of each character, normalized if that changes anything."""
    if not text.isascii() or "&" in text:
        canonical = _canonical_form(text)
        if canonical[0] and canonical[0] != text:
            return canonical
    return text, range(len(text)), range(1, len(text) + 1)


def _rule_hits(analyzer, text: str, whole_text_language: str | None, with_language_model: bool, options: dict) -> list:
    """Search the text, its Unicode-normalized form and its form with ordinary separators. Returns
    the union of all spans in original string coordinates, as (start, end, type, score)."""
    _WHOLE_TEXT_LANGUAGE.set(whole_text_language)
    text = _ROW_OF_MARKS.sub(lambda row: row[1] + " " * len(row[2]) + row[3], text)
    forms = [(text, range(len(text)), range(1, len(text) + 1))]
    readable, starts, ends = _readable_form(text)
    if readable != text:
        forms.append((readable, starts, ends))
    plain = _plain_form(readable)
    if plain is not None:
        forms.append((plain[0], [starts[i] for i in plain[1]], [ends[max(i, 1) - 1] for i in plain[2]]))

    if not with_language_model:
        # The local models replace spaCy's names, places and dates. They know no organizations that the product
        # should hide, and fewer nationalities than spaCy in English.
        types = {"ORGANIZATION", *(["NRP"] if _languages(text) == {"en"} else [])} & {*(options.get("entities") or ["NRP"])}
        _BESIDE_MODELS.set(frozenset(types))
    hits = []
    for form, starts, ends in forms:
        # The language model reads the normalized text once.
        rules_only = {} if form is readable and (with_language_model or types) else {"nlp_artifacts": _NO_NLP}
        for hit in analyzer.analyze(text=form, **options, **rules_only):
            if not _is_code_or_count(hit, form):
                hits.append((starts[hit.start], ends[hit.end - 1], hit.entity_type, hit.score))
    if with_language_model and "PERSON" in (options.get("entities") or ["PERSON"]) and _languages(text) != {"en"}:
        hits += [(*m.span(), "PERSON", 0.6) for m in _NAME_IN_TEXT.finditer(text)
                 if not any(word.lower() in _NOT_A_PERSON or _PRONOUN_DE.fullmatch(word) for word in m[0].split())]
    return hits


# Names are case-sensitive although Presidio compiles every pattern with IGNORECASE.
_NAME = r"\p{Lu}[\p{L}\p{M}’'-]{1,45}"
_FULL_NAME = rf"(?-i:(?:{_PARTICLE}\h+)?{_NAME}(?:\h+(?:{_PARTICLE}\h+)?(?:{_NAME}|\p{{Lu}}\.)){{0,3}})"
_TWO_NAMES = rf"(?-i:{_NAME}(?:\h+(?:{_PARTICLE}\h+)?(?:{_NAME}|\p{{Lu}}\.)){{1,3}})"
_ADDRESSEE = r"(?!(?:Sir|Madam|Sirs|Team|All|Everyone|Everybody|There|Folks|Guys|Friends?|Customers?|Users?|Colleagues|Hiring|World|Neighbou?rs?|Parents|Students|Mom|Mum|Dad|Reader|Siri|Alexa|Google|Zusammen|Damen|Herren|Señores|Todos|Tous|Tutti)\b)"
_TITLE = (
    r"(?:mr|mrs|ms|miss|mx|dr|prof|professor|sir|rev|capt|sgt|judge|officer|nurse|herr|herrn|frau|señora?|sra?|srta|don|doña"
    r"|doctora?|dra|monsieur|madame|mademoiselle|mme|mlle|maître|docteur|doktor|senhora?|seu|dona|doutora?|signora?|sig|sig\.ra"
    r"|dott|dott\.ssa|dottore|dottoressa|avv|avvocato|господин|госпожа|доктор|врач)"
)
_ROLE = (
    r"(?:cliente?|clienta|paciente|paziente|patiente?|inquilin[oa]|locataire|propriétaire|propietari[oa]|proprietari[oa]"
    r"|vecin[oa]|vicin[oa]|vizinh[oa]|voisine?|jef[ea]|chefe|capo|collega|collègue|compañer[oa]|coinquilin[oa]|amig[oa]|amic[oa]|amie?"
    r"|herman[oa]|fratello|sorella|frère|sœur|irmão|irmã|hij[oa]|figli[oa]|filh[oa]|fille|fils|madre|padre|mère|père|mãe|pai"
    r"|espos[oa]|marito|moglie|mari|femme|novi[oa]|namorad[oa]|profesora?|professora?|professeure?|abogad[oa]|avocate?"
    r"|(?-i:Patient(?:in)?|Kund(?:e|in)|Nachbar(?:in)?|Vermieter(?:in)?|Mieter(?:in)?|Chef(?:in)?|Kolleg(?:e|in)|Freund(?:in)?"
    r"|Bruder|Schwester|Sohn|Tochter|Mutter|Vater|Ärztin|Arzt|Hausärztin|Hausarzt|Halter(?:in)?|Empfänger(?:in)?|Lehrer(?:in)?|sag)"
    r"|клиент|пациент|сосед|друг|сын|дочь|отец|мать|брат|сестра|начальник|директор|передай|сообщи|позвони)"
)
_ZH_NAME = (
    r"(?:欧阳|司马|上官|诸葛|[王李张刘陈杨黄赵吴周徐孙马朱胡郭何高林罗郑梁谢宋唐许韩冯邓曹彭曾肖田董袁潘于蒋蔡余杜叶程苏魏吕丁任沈"
    r"姚卢姜崔钟谭陆汪范金石廖贾夏韦付方白邹孟熊秦邱江尹薛闫段雷侯龙史陶黎贺顾毛郝龚邵万钱严覃武戴莫孔向汤])"
    r"\p{Han}(?:(?![的是和与跟在说给让要会想不没把被从对到了也都就还很请有出住发因今昨明我你他她它这那])\p{Han})?"
)
_KO_NAME = (
    r"(?:남궁|황보|제갈|선우|독고|[김이박최정강조윤장임한오서신권황안송류유홍전고문양손배백허남심노하곽성차주우구민진나지엄채원천방공현함변염여추도소석선설마길연위표명기반라왕금옥육인맹])"
    r"\p{Hangul}{1,2}"
)
_JA_FAMILY = (
    r"(?:佐々木|長谷川|五十嵐|佐藤|鈴木|高橋|田中|伊藤|渡辺|渡邊|山本|中村|小林|加藤|吉田|山田|山口|松本|井上|木村|斎藤|斉藤|清水|山崎|池田|橋本|阿部|石川|山下|中島|石井|小川|前田|岡田"
    r"|藤田|後藤|近藤|村上|遠藤|青木|坂本|福田|太田|西村|藤井|金子|岡本|藤原|三浦|中野|中川|原田|松田|竹内|小野|田村|中山|和田|石田|森田|上田|内田|柴田|酒井|宮崎|横山|高木|安藤|宮本|大野"
    r"|小島|谷口|今井|工藤|高田|増田|丸山|杉山|村田|大塚|新井|小山|平野|藤本|河野|上野|野口|武田|松井|千葉|菅原|岩崎|久保|木下|佐野|野村|松尾|市川|菊地|杉本|古川|大西)"
)
_JA_NOT_NAME = r"(?!お?(?:客|皆|患者|医者|奥|神|仏|父|母|兄|姉|弟|妹|子|娘|息子|旦那|利用者|担当者|関係者|会員|嬢|業者|何|店員|先生|王|お))"
_AR_WORD = r"[\p{Arabic}\p{M}]{2,20}"
_HI_WORD = r"[\p{Devanagari}\p{M}]{2,20}"


def create_email_recognizer() -> PatternRecognizer:
    # Built-in word boundaries miss ASCII addresses directly beside CJK prose.
    return PatternRecognizer(
        supported_entity="EMAIL_ADDRESS",
        name="script_boundary_email_recognizer",
        patterns=[
            Pattern(
                "EMAIL_ADJACENT_TEXT",
                r"(?<![a-z0-9._%+-])[a-z0-9._%+'-]{1,64}@(?:[a-z0-9-]{1,63}\.){1,10}[a-z]{2,63}(?![a-z0-9-])",
                0.95,
            ),
            # "ann [at] example [dot] com" and "ann at example dot com", but not "ask us at example.com"
            Pattern(
                "EMAIL_SPOKEN",
                r"(?<![a-z0-9._%+-])[a-z0-9][a-z0-9_%+-]{0,63}+(?:(?:\.|\h+dot\h+|\h*[\[({]\h*dot\h*[\])}]\h*)[a-z0-9_%+-]{1,63}+){0,4}"
                r"(?:\h*[\[({]\h*at\h*[\])}]\h*[a-z0-9-]{1,63}+(?:(?:\.|\h+dot\h+|\h*[\[({]\h*dot\h*[\])}]\h*)[a-z0-9-]{1,63}+){1,5}"
                r"|\h+at\h+[a-z0-9-]{1,63}+(?:\.[a-z0-9-]{1,63}+){0,4}(?:\h+dot\h+[a-z0-9-]{1,63}+){1,4})\b",
                0.8,
            ),
        ],
    )


_SEVEN_DIGITS = regex.compile(r"\d(?:[^\d\n]{0,4}\d){6}")


class _PhoneRecognizer(predefined_recognizers.PhoneRecognizer):
    """Presidio's defaults name the regions "UK" and "FE", which do not exist, so British numbers
    written without a country code are missed."""

    def __init__(self):
        super().__init__(supported_regions=("US", "GB", "DE", "FR", "ES", "IT", "BR", "IN", "JP", "CN", "KR", "RU", "SA", "NL", "PL", "TR"))

    def analyze(self, text, entities, nlp_artifacts=None):
        # The matcher reads the text once per region: only start when it holds a possible number.
        return super().analyze(text, entities, nlp_artifacts) if _SEVEN_DIGITS.search(text) else []


_DIGIT_WORD = r"\b(?:zero|oh|one|two|three|four|five|six|seven|eight|nine)\b"
_SPELLED_DIGITS = regex.compile(_DIGIT_WORD, regex.I)


def create_phone_recognizer() -> PatternRecognizer:
    """
    Enhanced phone number recognizer with comprehensive pattern coverage.
    Catches all common US/international phone formats.
    """
    patterns = [
        # International format: +1 123-456-7890, +49 (0)69 90009 123
        Pattern("PHONE_INTL", r"(?<![\w+])\+\d{1,3}(?:[\h\-./()]{0,3}\d){7,13}(?!\d)", 0.9),
        # Parentheses format: (123) 456-7890
        Pattern("PHONE_PARENS", r"(?<!\d)\(\d{3}\)[\s\-]?\d{3}[\s\-]?\d{4}(?!\d)", 0.9),
        Pattern("PHONE_JP_MOBILE", r"(?<!\d)0[789]0[- ]\d{4}[- ]\d{4}(?!\d)", 0.9),
        # Dots format: 123.456.7890
        Pattern("PHONE_DOTS", r"(?<![\d.])\d{3}\.\d{3}\.\d{4}(?![\d.])", 0.9),
        # Simple dash: 123-456-7890
        Pattern("PHONE_DASH", r"(?<!\d)\d{3}\-\d{3}\-\d{4}(?!\d)", 0.9),
        # A local phone number in its own table field, even if only the first row has a label.
        Pattern("PHONE_LOCAL_FIELD", r"(?:^ *(?=\d{3}-\d{4} *[,;|\t])|[,;|\t] *)\K\d{3}-\d{4}(?= *(?:[,;|\t]|\r?$))", 0.6),
        # Space separated: 123 456 7890
        Pattern("PHONE_SPACE", r"(?<!\d)(?<!\d )\d{3}\s\d{3}\s\d{4}(?! ?\d)", 0.85),
        # Continuous: 1234567890 (10 digits)
        Pattern("PHONE_CONTINUOUS", r"\b\d{10}\b", 0.7),
        # National numbers written with their leading zero: 0171 3920045, 06 39 98 12 34, 030/23125-12
        Pattern("PHONE_NATIONAL", r"(?<![\d.,/-])(?:\(0\d{1,4}\)|0\d{1,4})(?:\h?[-./ ]\h?\d{2,8}){1,5}(?![\d/]|[.,]\d)", 0.6),
        # "eight four seven, five five five, oh one two eight", but not counting
        Pattern("PHONE_IN_WORDS", rf"(?<!{_DIGIT_WORD}[\h,.-]{{1,3}})\b(?!one\W+two\W+three\W+four\b)(?:(?:{_DIGIT_WORD}|double|triple)[\h,.-]{{1,3}}){{6,14}}{_DIGIT_WORD}\b", 0.8),
        Pattern("PHONE_CN_MOBILE", r"(?<!\d)1[3-9]\d(?:[- ]?\d{4}){2}(?!\d)", 0.8),
        # Written after its label, whatever the grouping
        Pattern(
            "PHONE_LABELLED",
            r"\b(?:tel(?:e?(?:phone|fono|fon|fone|éfono))?|phone|mobile?|mobil|móvil|celular|cellulare|cell|fax|whatsapp|handy|portable|numero|número|numéro|телефон|тел)\b"
            r"[^\d\n+(]{0,14}\K\+?\(?\d(?:[\h\-./()]{0,3}\d){6,13}(?!\d)",
            0.7,
        ),
    ]
    
    return PatternRecognizer(
        supported_entity="PHONE_NUMBER",
        name="enhanced_phone_recognizer",
        patterns=patterns,
        context=["phone", "tel", "call", "mobile", "cell"]
    )


# Pieces of street addresses. Names are case-sensitive and a suffix must end its word:
# "5 different ways" and "10 healthy snacks please" are not addresses.
_STREET = (
    r"Street|Avenue|Boulevard|Road|Lane|Drive|Way|Court|Place|Circle|Parkway|Terrace|Broadway|Gardens|Crescent|Close|Grove|Mews|Square|Walk|Parade|Highway|Green"
    r"|St|Ave|Blvd|Rd|Ln|Dr|Ct|Pl|Cir|Pkwy|Ter|Hwy"
)
_UNIT_NO = r"(?:apartment|apt|unit|suite|ste|flat|floor|fl|room|rm|\#)\.?\h*\#?\w{1,6}\b"
_US_STATE = (
    r"(?:A[KLRZ]|C[AOT]|D[CE]|FL|GA|HI|I[ADLN]|K[SY]|LA|M[ADEINOST]|N[CDEHJMVY]|O[HKR]|P[AR]|RI|S[CD]|T[NX]|UT|V[AT]|W[AIVY])"
)
_UK_POSTCODE = r"[A-PR-UWYZ][A-HK-Y]?\d[A-Z\d]?\h?\d[ABD-HJLNP-UW-Z]{2}"
_CA_POSTCODE = r"[ABCEGHJ-NPRSTVXY]\d[A-Z]\h?\d[A-Z]\d"
_TOWN = r"\p{Lu}[\p{L}\p{M}'’.-]{1,40}(?:\h+\p{Lu}[\p{L}\p{M}'’.-]{1,40}){0,3}"
_ENGLISH_TAIL = (
    rf"(?:,?\h*{_UNIT_NO})?(?-i:(?:,\h*{_TOWN})?(?:,?\h*(?:{_US_STATE},?\h+\d{{5}}(?:-\d{{4}})?|{_UK_POSTCODE}|[A-Z]{{2}}\h+{_CA_POSTCODE}"
    r"|(?:NSW|VIC|QLD|WA|SA|TAS|ACT|NT)\h+\d{4}))\b)?"
)
_POSTAL_TOWN = rf"(?-i:\h*,?\h*\d{{4,5}}\h+{_TOWN}|\h*,\h*{_TOWN}|\h+(?:in|à|a|en)\h+{_TOWN})?"


def create_address_recognizer() -> PatternRecognizer:
    """
    Address recognizer for common street and postal formats.
    Catches street numbers + street names + common suffixes, with the unit, town and postcode.
    """
    patterns = [
        # 123 Main St, 1444 N Broadway #64, 329 W 141st St, 12-14 Church Lane, Leeds LS6 2AB
        Pattern(
            "STREET_FULL",
            r"(?<![\w.,/-])\d{1,6}(?:-\d{1,4})?[a-z]?,?\h+(?-i:(?:(?:[NSEW]|N[EW]|S[EW]|North|South|East|West)\.?\h+)?"
            r"(?:(?:\p{Lu}[\p{L}'’.-]+|\d{1,3}(?:st|nd|rd|th))\h+){0,4}"
            rf"(?:{_STREET}|{_STREET.upper()})\b\.?(?:\h+(?:[NSEW]|N[EW]|S[EW])\b)?)" + _ENGLISH_TAIL,
            0.85,
        ),
        # The same without capitals: "1187 maple ave"
        Pattern("STREET_LOWER", r"(?<![\w.,/-])\d{1,6}\h+(?-i:(?:[a-z]+\h+){1,3}(?:street|avenue|ave|blvd|road|rd|lane|ln))\b" + rf"(?:,?\h*{_UNIT_NO})?", 0.7),
        Pattern("ROAD_NUMBERED", r"(?<![\w.,/-])\d{1,6}\h+(?-i:(?:County|State|Farm)\h+(?:Road|Route|Highway))\h+\d{1,5}\b" + _ENGLISH_TAIL, 0.8),
        Pattern("UNIT_FIRST", rf"\b(?-i:(?:Flat|Unit|Apartment|Apt|Suite)\h+\d{{1,4}}[A-Za-z]?)(?=,\h*\d{{1,5}}[a-z]?\h+\p{{Lu}})", 0.8),
        Pattern("POSTCODE_UK", rf"(?-i:(?:\b{_TOWN},?\h+)?\b{_UK_POSTCODE}\b)", 0.8),
        Pattern("POSTCODE_CA", rf"(?-i:(?:\b{_TOWN},\h*[A-Z]{{2}}\h+)?\b{_CA_POSTCODE}\b)", 0.8),
        # PO Box
        Pattern("PO_BOX", r"\bP\.?\h?O\.?\h*Box\h+\d+" + _ENGLISH_TAIL, 0.9),
        # Bare five-digit numbers in prose are also counts and job numbers.
        Pattern(
            "ZIP_CODE",
            r"\b(?:zip(?:[ _-]?code)?|postal[ _-]?code|postcode|code postal|código postal|cep|cap|plz)\b\W{0,3}(?:is\h+)?\K\d{4,5}(?:-\d{3,4})?\b"
            rf"|(?-i:\b{_US_STATE}\h+\K\d{{5}}\b)|\b\d{{5}}-\d{{4}}\b",
            0.8,
        ),
        Pattern("STREET_FR", r"\b\d{1,5}(?:\h*(?:bis|ter|quater))?,?\h+(?:rue|avenue|av\.|boulevard|bd|chemin|allée|impasse|quai|route|place|cours|square|passage)(?:\h+(?:de|du|des|la|le|les|aux|l['’]|d['’]))*\h*(?-i:\p{Lu}[\p{L}\p{M}’'-]{1,50}(?:\h+\p{Lu}[\p{L}\p{M}’'-]{1,50}){0,3})" + _POSTAL_TOWN, 0.9),
        Pattern("STREET_ES", r"\b(?:calle|c/|avenida|avda\.?|av\.|plaza|pza\.|carretera|ctra\.|paseo|p\.º|camino|ronda|travesía)\h*(?:[\p{L}\p{M}’'-]{1,45}\h+){0,5}[\p{L}\p{M}’'-]{1,45},?\h+(?:n[.º°]*\h*)?\d{1,5}[a-z]?\b(?:,?\h*\d{1,2}\.?[ºª°]\h*(?:[A-Z]\b|izq\.?|dcha\.?)?)?" + _POSTAL_TOWN, 0.9),
        Pattern("STREET_DE", r"(?:(?<![\p{L}-])(?-i:(?:Am|An der|Auf der|Im|In der|Unter den|Zum|Zur|Alte|Alter|Neue|Neuer)\h+\p{Lu}[\p{L}-]{2,40})|\b[\p{L}-]{2,60}(?:straße|strasse|str\.|gasse|weg|platz|allee|ring|damm|ufer))\h+\d{1,5}\h?[a-z]?\b" + _POSTAL_TOWN, 0.9),
        Pattern("STREET_PT", r"\b(?:rua|(?-i:R\.)|avenida|av\.|travessa|alameda|praça|rodovia|estrada|largo)\h+(?:[\p{L}\p{M}’'-]{1,45}\h+){0,5}[\p{L}\p{M}’'-]{1,45},?\h+(?:n[.º°]*\h*)?\d{1,5}\b(?:,?\h*(?:apto?|apartamento|bloco|casa|sala)\.?\h*\d{1,5})?" + rf"(?-i:(?:\h*[,–-]\h*{_TOWN}){{0,2}}(?:\h*[/–-]\h*[A-Z]{{2}})?)(?:,?\h*\d{{5}}-?\d{{3}})?", 0.85),
        Pattern("STREET_IT", r"\b(?:via|viale|v\.le|piazza|p\.za|corso|largo|vicolo|strada|piazzale|lungotevere)\h+(?:(?:d(?:i|a|e|ei|egli|el|ella|elle)|dell['’]|sant?[aeo]?|sant['’])\h*)*(?-i:\p{Lu}[\p{L}\p{M}’'.-]*(?:\h+(?:d(?:i|a|e|ei|el|ella)\h+)?\p{Lu}[\p{L}\p{M}’'.-]*){0,3}),?\h+(?:n[.º°]*\h*)?\d{1,5}(?:/?[a-z])?\b" + _POSTAL_TOWN, 0.85),
        Pattern("STREET_AR", r"(?:حي\h+[\p{Arabic}\p{M}]{2,20}(?:\h+[\p{Arabic}\p{M}]{2,20})?\h*،\h*)?(?:شارع|طريق|ميدان)(?:\h+[\p{Arabic}\p{M}]{1,40}){1,5}\h+\d{1,5}(?:\h*،\h*(?:حي\h+)?[\p{Arabic}\p{M}]{2,20}(?:\h+(?!و)[\p{Arabic}\p{M}]{2,20})?){0,2}", 0.9),
        Pattern("STREET_JA", r"(?:住所|宛先|所在地|送付先)[は：:\h]*\K[^。、，,\r\n]{1,90}?(?=です|[。、，,\r\n]|$)", 0.9),
        Pattern("ADDRESS_JA", r"(?:〒?\d{3}-\d{4}\h*)?(?:東京都|北海道|(?:大阪|京都)府|\p{Han}{2,3}県)[\p{Han}\p{Hiragana}\p{Katakana}ー]{1,30}[\d０-９]+(?:丁目|番地?|号室?|棟|階|[-ー−‐－]\d+|[\d０-９]+)*(?:\h*[\p{Han}\p{Katakana}ー]{0,12}\d{1,4}号室)?", 0.9),
        Pattern("ADDRESS_ZH", r"(?:\p{Han}{2,8}省)?(?:\p{Han}{2,6}市)?(?:\p{Han}{1,6}[区县镇])?\p{Han}{1,10}(?:路|街|道|巷|弄|大厦)\h*\d+\h*[号弄](?:\h*(?:\d+|[A-Z])\h*(?:号|栋|幢|座|单元|楼|层|室))*(?:\h*\d+室?)?", 0.85),
        # 新北市板橋區文化路一段168巷7號3樓
        Pattern("ADDRESS_TW", r"(?:\d{3,6}\h*)?(?![在住是於到去從寄給的])(?:\p{Han}{2}[市縣])?(?:\p{Han}{1,3}[區鄉鎮市])?(?:\p{Han}{1,4}[里村])?(?![在住是於到去從寄給的])\p{Han}{1,6}(?:路|街|大道)(?:[一二三四五六七八九十\d]{1,3}段)?(?:\h*\d+巷)?(?:\h*\d+弄)?\h*\d+(?:之\d+)?\h*號(?:\h*(?:地下)?\h*\d{1,3}\h*樓(?:之\d+)?)?(?:\h*\d+\h*室)?", 0.9),
        Pattern("ADDRESS_KO", r"(?:\p{Hangul}{2,7}(?:특별시|광역시|특별자치시|특별자치도|도|시)\h+)?(?:\p{Hangul}{1,6}[시군구]\h+){1,2}(?:\p{Hangul}{1,6}[읍면동]\h+)?\p{Hangul}[\p{Hangul}\d]{0,12}(?:로|길|동)\h*\d+(?:-\d+)?(?:\h*(?:번길|길)\h*\d+(?:-\d+)?)?(?:,?\h*\d+\h*(?:동|층|호))*", 0.9),
        Pattern("ADDRESS_HI", r"(?:(?:मकान|फ्लैट|प्लॉट|घर)\h*(?:नंबर|नं\.?|संख्या)?\h*\d{1,5}|\d{1,5},?\h+(?=[\p{Devanagari}\p{M}\h]{2,40}(?:रोड|मार्ग|नगर|गली|कॉलोनी|विहार|सेक्टर)))(?:,?\h*[\p{Devanagari}\p{M}]{1,20}+|\h\d{1,3}(?!\d)){0,16}?(?:\h+\d{6}|(?=\h+(?:में|पर|को|से|है)(?!\p{Devanagari}))|(?=[,।\n]\h*+[^\p{Devanagari}\h])|(?=[।\n]|$))", 0.8),
        Pattern("ADDRESS_RU", r"(?-i:(?:г\.\h*\p{Lu}[\p{L}-]{1,40},?\h+)?(?:(?:ул\.|улица|проспект|просп\.|пр-т|пер\.|переулок|шоссе|наб\.|набережная|бульвар|б-р|площадь|пл\.)\h+\p{Lu}[\p{L}\h-]{2,40}?|\p{Lu}[\p{L}-]{1,40}\h+(?:проспект|улица|шоссе|бульвар|переулок|набережная|площадь)),?\h+(?:д(?:ом|\.)\h*)?\d+[а-я]?(?:,?\h*(?:корп|к|стр|кв|оф)\.?\h*\d+)*(?:,?\h+(?:г\.\h*)?\p{Lu}[\p{L}]+(?:-\p{L}+)*)?)", 0.9),
        # City, State ZIP format
        Pattern("CITY_STATE_ZIP", rf"(?-i:{_TOWN},\h*{_US_STATE}\h+\d{{5}}(?:-\d{{4}})?)", 0.85),
    ]
    
    return PatternRecognizer(
        supported_entity="ADDRESS",
        name="enhanced_address_recognizer",
        patterns=patterns,
        context=["address", "street", "city", "located", "from", "to", "ship", "bill"]
    )


def create_card_last4_recognizer() -> PatternRecognizer:
    """
    Recognizer for credit card last 4 digits in common formats.
    Catches patterns like "Mastercard - 1137", "Visa ****1234", etc.
    """
    patterns = [
        # Card type followed by last 4: Mastercard - 1137
        Pattern(
            "CARD_TYPE_LAST4",
            r'(?:Mastercard|Visa|American\s*Express|Amex|Discover|Card)[\s\-]+\d{4}(?![\s-]?\d)',  # not the start of a whole number
            0.9
        ),
        # Masked format: **** **** **** 1234
        Pattern("CARD_MASKED", r'\*{4}\s?\*{4}\s?\*{4}\s?\d{4}', 0.95),
        # x's format: xxxx xxxx xxxx 1234
        Pattern("CARD_X_FORMAT", r'x{4}\s?x{4}\s?x{4}\s?\d{4}', 0.95),
        # The same in other languages: "endet auf 1234", "ender på 1234", "末四碼 1234"
        Pattern("CARD_ENDING_LOCAL", r"(?:\b(?:endet\h+auf|endend\h+auf|(?:ender|slutar|slutter)\h+på|eindig(?:t|end)\h+op|termin(?:e|ée|ant)\h+par"
                r"|(?:termina|terminada|acaba)\h+en|(?:termina|terminata|finisce)\h+(?:con|in)|termina\h+em|kończ\p{L}+\h+się\h+na|konč\p{L}+\h+na"
                r"|végződ\p{L}+|termin\p{L}+\h+în|λήγει\h+σε|закінчується\h+на|berakhiran|kết\h+thúc\h+bằng)|(?:末|後|尾)[四4][碼位]|下4桁|끝자리)\h*[:：]?\h*\K\d{4}(?!\d)", 0.85),
        # Ending in: ending in 1234
        Pattern("CARD_ENDING", r'(?:ending\s+in|last\s+\d+\s+digits?)\s*:?\s*\d{4}|\b(?:card|visa|mastercard|amex|account|ssn)\s+ending\s+\d{4}\b', 0.85),
    ]
    
    return PatternRecognizer(
        supported_entity="CREDIT_CARD_LAST4",
        name="card_last4_recognizer",
        patterns=patterns,
        context=["payment", "card", "credit", "debit", "charged", "paid"]
    )


def create_receipt_number_recognizer() -> PatternRecognizer:
    """
    Recognizer for receipt/invoice/confirmation numbers.
    These often contain sensitive tracking information.
    """
    patterns = [
        # Invoice format: 1046F911-0025
        Pattern("INVOICE_ALPHA_NUM", r'\d{4}[A-Z]\d{3}\-\d{4}', 0.8),
        # Receipt number: 1234-5678
        Pattern("RECEIPT_DASH", r'(?:receipt|confirmation|invoice|order)[\s#:]*\d{4}\-\d{4}', 0.85),
        # Simple numeric: 12345678 near "receipt"/"invoice"
        Pattern("RECEIPT_SIMPLE", r'(?:receipt|confirmation|invoice|order)[\s#:]*\d{6,12}', 0.75),
        # Alphanumeric codes: ABC123DEF456, 7f3k9921, but not "sha256sum" or "python312"
        Pattern("ALPHA_NUM_CODE", r'(?-i:\b(?!0x)(?=[a-z0-9]*[A-Z])(?=(?:[A-Za-z]*\d){2})(?![a-z]+[A-Z]?[a-z]*[A-Z]?[a-z]*\d+\b)[A-Za-z0-9]{8,16}\b)|\b(?!0x)(?=(?:[a-z]*\d){4})[a-z0-9]{8,16}\b', 0.6),
    ]
    
    return PatternRecognizer(
        supported_entity="RECEIPT_NUMBER",
        name="receipt_number_recognizer",
        patterns=patterns,
        context=["receipt", "invoice", "confirmation", "order", "number", "transaction"]
    )


def create_name_context_recognizer() -> PatternRecognizer:
    """
    Context-aware name recognizer: names after labels ("Name:", "Bill to:"), titles, greetings,
    sign-offs and family or role words, in the languages the English model cannot read.
    """
    patterns = [
        # Presidio enables IGNORECASE. Scope it off for proper names and
        # exclude label text from the detected span via the regex match reset.
        Pattern(
            "NAME_AFTER_LABEL",
            r"(?<![\p{L}\p{N}])(?:(?:(?:full|first|last|middle|given|family|legal|maiden|preferred|customer|client|patient|contact|employee"
            r"|tenant|guest|billing|shipping|account|holder|owner|recipient|sender|member|applicant|spouse|child|parent|your)[ _-]?)?name"
            r"|surname|bill\h+to|ship\h+to|sold\h+to|to|from|cc|attn|attention|contact|customer|client|patient|tenant|landlord|employee"
            r"|applicant|passenger|candidate|guest|owner|(?:account|card|policy)[ _-]?holder|beneficiary|insured|payee|payer|signed|author|sender"
            r"|recipient|requester|manager|supervisor|doctor|physician|insurer contact|emergency\h+contact|next\h+of\h+kin|spouse|witness"
            r"|nombre(?:\h+completo)?|apellidos?|titular|remitente|nom(?:\h+complet)?|prénom|titulaire|expéditeur|vorname|nachname|familienname"
            r"|kund(?:e|in)|ansprechpartner(?:in)?|absender|empfänger(?:in)?|nome(?:\h+completo)?|sobrenome|cognome|nominativo|intestatario"
            r"|destinataire|destinatari[oa]|paciente|paziente|cliente|имя|фамилия|фио|клиент|пациент|получатель|отправитель)"
            rf"[\"'’]?\h*(?:[:=]|=>)\h*[\"'“«]?\h*\K{_ADDRESSEE}{_FULL_NAME}(?![\p{{L}}\p{{M}}])",
            0.9,
        ),
        Pattern(
            "NAME_AFTER_PHRASE",
            r"\b(?:name(?:['’]s|\h+is|\h+was)|names|attention|me llamo|mi nombre es|je m['’]appelle|ich heiße|ich heisse|mein name ist"
            r"|meu nome é|me chamo|chamo-me|mi chiamo|il mio nome è|меня зовут|мо[её] имя|bill\h+to|empfänger|destinataire|destinatario)"
            rf"\h+\K{_FULL_NAME}(?![\p{{L}}\p{{M}}])",
            0.9,
        ),
        # Who writes "my name is anna" in small letters still means a name.
        Pattern(
            "NAME_AFTER_MY_NAME_IS",
            r"\b(?:my\h+name\h+is|ich\h+hei(?:ß|ss)e|je\h+m['’]appelle|me\h+llamo|mi\h+chiamo|(?:o\h+)?meu\h+nome\h+é|me\h+chamo|nazywam\h+się|mam\h+na\h+imię"
            r"|ik\h+heet|jeg\h+hedder|jeg\h+heter|jag\h+heter|nimeni\h+on|jmenuj[iu]\h+se|a\h+nevem|m[ăa]\h+numesc|m[ăa]\h+cheam[ăa]|με\h+λένε|ονομάζομαι"
            r"|benim\h+ad[ıi]m|nama\h+saya|(?:em|tôi|mình|con|cháu|bé)\h+tên(?:\h+là)?|tên\h+(?:em|tôi|mình|con|cháu|bé)\h+là|мене\h+звати)"
            r"\h+\K(?!(?:not|nicht|nur|pas|non|la|el|lo|nie|niet|ikke|inte|ei|není|nem|nu|δεν|değil|bukan|không|не)\b)\p{L}[\p{L}\p{M}’'-]{1,30}"
            r"(?:\h+(?-i:\p{Lu})[\p{L}\p{M}’'-]{1,30}){0,2}", 0.85),
        Pattern("NAME_AFTER_I_AM", rf"\b(?:i['’]?m|i\h+am|this\h+is|soy|je\h+suis|ich\h+bin|eu\h+sou|sono|signed|sincerely)\h*,?\h+\K{_TWO_NAMES}\b", 0.7),
        Pattern(
            "NAME_AFTER_GREETING",
            r"\b(?:dear|hi|hello|hey|hola|querid[oa]|estimad[oa]|bonjour|salut|chère?|hallo|liebe[r]?|sehr\h+geehrte[r]?|moin|ciao|gentile|car[oa]|olá|oi|prezad[oa]"
            rf"|привет|здравствуйте|уважаем(?:ый|ая)|дорог(?:ой|ая))\h+(?:{_TITLE}\.?\h+)?\K{_ADDRESSEE}{_FULL_NAME}(?=\h*[,!:\n]|\h*$|\h+[-–—])",
            0.8,
        ),
        Pattern(
            "NAME_AFTER_SIGN_OFF",
            r"(?:\b(?:regards|best|sincerely|thanks|thank\h+you|cheers|yours|saludos?|atentamente|cordialement|gr(?:ü|u)(?:ß|ss)(?:e|en)?|abraço|atenciosamente|saluti|a\h+presto"
            rf"|с\h+уважением)|\")\h*[,!.]?\h*\n\s*\K{_FULL_NAME}(?=\h*(?:\n|$))",
            0.8,
        ),
        Pattern("NAME_IN_SIGN_OFF_LINE", rf"\b(?:un\h+saludo|saludos|cordialement|gruß|grüße|abraço|a\h+presto|regards|cheers|thanks)\h*,\h*\K{_FULL_NAME}(?=\h*(?:[\n.\"]|$))", 0.8),
        Pattern("NAME_AFTER_TITLE", rf"(?<![\p{{L}}\p{{N}}]){_TITLE}\.?\h+(?:(?:dr|prof|med)\.?\h+)*\K{_FULL_NAME}(?![\p{{L}}\p{{M}}])", 0.85),
        Pattern("NAME_AFTER_ROLE", rf"(?<![\p{{L}}\p{{N}}])(?-i:(?i:{_ROLE}))\h+\K{_FULL_NAME}(?![\p{{L}}\p{{M}}])", 0.7),
        # ID cards and passports print the label above a name in capitals: "Surname / Nom\nMARTIN"
        Pattern(
            "NAME_UNDER_LABEL",
            r"^\h*(?-i:(?:\d{1,2}[a-z]?\.?\h+)?(?:LAST|FIRST|MIDDLE|LN|FN)|(?i:(?:\d{1,2}[a-z]?\.?\h+)?(?:(?:last|first|middle|family|given|full)\h+names?|surnames?|prénoms?|apellidos|nachname|vornamen?|cognome)))"
            r"(?:\h*/\h*[\p{L}\h]{2,24})?\h*:?\h*\n\h*(?!(?:last|first|middle|family|given|full|user|company|name|surname|e-?mail|phone|mobile|tel|address|street|city|state|zip|country|date|dob|ssn|id|sex|age|title|role|password)\b)"
            r"\K(?-i:\p{Lu}[\p{Lu}\p{M}'’-]+(?:\h+\p{Lu}[\p{Lu}\p{M}'’-]+){0,3})(?=\h*(?:\n|$))",
            0.7,
        ),
        # "J. Smith", but not the list item "B. Results"
        Pattern("NAME_WITH_INITIAL", r"(?:(?<=[:,;(]\h)|(?<=\b(?:and|by|from|with|to|dr\.?|mr\.?|ms\.?|mrs\.?)\h))(?-i:\p{Lu}\.(?:\h?\p{Lu}\.)?\h?\p{Lu}[\p{L}’'-]{2,30})\b", 0.7),
        # As a network lists it: "Delphine's-iPhone", but not "Apple's iPhone"
        Pattern("NAME_OF_DEVICE", r"(?-i:\b\p{Lu}\p{Ll}{1,20}(?=['’]?s-(?:iPhone|iPad|MacBook|Mac|PC|Laptop|Phone|Galaxy|Pixel|AirPods|Watch)\b))", 0.8),
        Pattern("PERSON_RU", r"(?-i:\p{Lu}\p{Ll}+(?:\h+\p{Lu}\p{Ll}+(?:вич|вна|ична)(?:а|у|ем|ом|ой|е)?)?\h+\p{Lu}\p{Ll}+(?:[оеё]в|[иы]н|ск(?:ий|ого|ому|им|ая|ой)|ко|ук|юк|[оеё]ва|[иы]на)(?:а|у|ым|ом|е|ой|ых)?)\b", 0.8),
        Pattern("PERSON_JA", r"(?:名前|氏名|担当者?|お客様|申請者|受取人|差出人|宛名|代表者|患者|友達)(?:は|の|：|:|\h)*\K(?!様|さん)[\p{Han}\p{Hiragana}\p{Katakana}ー・　 ]{2,35}?(?=です|でござ|さん|様|に|と|へ|が|を|(?:は|の)|[。、，,\r\n]|$)", 0.9),
        Pattern("PERSON_JA_HONORIFIC", rf"(?<![\p{{Han}}]){_JA_NOT_NAME}\p{{Han}}{{1,3}}[\h　]?[\p{{Han}}\p{{Hiragana}}\p{{Katakana}}ー]{{0,4}}?(?=(?:さん|様|さま|氏|先生|くん|君|ちゃん|殿|課長|部長|社長)(?!々))", 0.85),
        Pattern("PERSON_JA_I_AM", r"(?:私|僕|俺|わたし|父|母|夫|妻|兄|姉|弟|妹|娘|息子)(?:は|の)\K[\p{Han}\p{Katakana}]{2,4}[\p{Han}\p{Hiragana}\p{Katakana}]{0,4}?(?=と申|です|といい|と言い|と(?:いう|言う)|は)", 0.8),
        Pattern("PERSON_JA_FAMILY", rf"(?<!\p{{Han}}){_JA_FAMILY}[\h　]?[\p{{Han}}\p{{Hiragana}}\p{{Katakana}}]{{1,3}}?(?=と|の|が|は|へ|に|を|です|さん|様|[。、，,\r\n(（]|$)", 0.7),
        Pattern("PERSON_ZH", rf"(?:叫|我是|姓名|名字是|联系人|收件人|寄件人|持卡人|收款人|患者|病人|客户|租客|房东|医生|大夫|律师|朋友|同事|同学|经理|老师|老板|邻居|女儿|儿子|妻子|丈夫|老婆|老公|爸爸|妈妈|父亲|母亲|哥哥|姐姐|弟弟|妹妹|通知|告诉|转告|联系|给|和|与|跟)(?:是|叫|为|[：:\h])*\K{_ZH_NAME}(?!\p{{Han}}*[省市区县路街号])", 0.7),
        Pattern("PERSON_ZH_TITLE", rf"(?<![\p{{Han}}]){_ZH_NAME}(?=先生|女士|小姐|老师|医生|经理|教授|律师|同学|您好|你好)|(?:^|[\n：:，。])\K{_ZH_NAME}(?=您好|你好|[\n，。]|$)", 0.7),
        Pattern("PERSON_KO", rf"(?:이름|성함|성명|고객|환자|담당의|담당자|보호자|받는\h*(?:사람|분)|보내는\h*사람|친구|집주인|세입자|아버지|어머니|아들|딸|남편|아내|동료|상사|선생님|대표)(?:은|는|이|가|의|님|[：:])?\h*\K{_KO_NAME}(?=\h*(?:씨|님|군|양|드림|올림|한테|에게|께|이고|이며|이라|라고|입니다|은|는|이|가|을|를|과|와|의|[,.\n])|$|\h)", 0.8),
        Pattern("PERSON_KO_HONORIFIC", rf"(?<!\p{{Hangul}})(?!선생|고객|사장|부장|과장|기사|손님|이모|고모|주인|선배|교수|원장|이웃|모두){_KO_NAME}(?=\h*(?:씨|님)(?:에게|께|한테|은|는|이|가|의|을|를|과|와|도|께서)?(?!\p{{Hangul}})|\h*(?:군|양|드림|올림)(?!\p{{Hangul}})|\h+(?:과장|대리|부장|사장|차장|팀장|교수|박사|선생|원장|변호사))", 0.8),
        Pattern("PERSON_AR", r"(?:اسمي|الاسم|إلى|السيد|السيدة|الدكتور|الدكتورة|الطبيب المعالج|المريض|المريضة|صديقي|صديقتي|جاري|جارتي|والدي|والدتي|أخي|أختي|زوجي|زوجتي|ابني|ابنتي|باسم|المستلم|المرسل|العميل|العميلة|أخبر|مرحبا|صاحب البيت|المستأجر|بين)\h*[:：]?\h+\K" + rf"{_AR_WORD}(?:\h+(?!(?:عن|في|عبر|من|على|إلى|و|أن|رقم|مولود|مولودة|مدين|يعاني|ورقم)\b)(?:بن\h+|بنت\h+|آل\h+)?(?:ال)?{_AR_WORD}){{1,2}}", 0.85),
        Pattern("PERSON_AR_FIRST", rf"(?:مرحبا|أهلا|عزيزي|عزيزتي|السيد|السيدة|الدكتور|الدكتورة|صديقي|صديقتي)\h+\K{_AR_WORD}(?=\h*[،,!؟?.\n]|$)", 0.7),
        Pattern("PERSON_AR_FAMILY", rf"(?<!\p{{Arabic}})(?:و)?\K{_AR_WORD}\h+ال\p{{Arabic}}{{2,10}}ي(?!\p{{Arabic}})(?=\h*(?:[،,.؛:\n]|$)|\h+(?:و|أن|على|في|مولود))", 0.6),
        Pattern("PERSON_HI", rf"{_HI_WORD}\h+(?:शर्मा|वर्मा|गुप्ता|सिंह|कुमारी?|पटेल|यादव|मिश्रा?|तिवारी|पांडेय?|जोशी|अग्रवाल|मेहता|चौहान|चौधरी|रेड्डी|नायर|अय्यर|राव|दास|घोष|बोस|सेन|शाह|जैन|खान|सक्सेना|श्रीवास्तव|द्विवेदी|त्रिपाठी|ठाकुर|राजपूत|मल्होत्रा|कपूर|खन्ना|भट्ट?|देसाई|कुलकर्णी|देशमुख|पाटिल|नायक|साहू|बंसल|गोयल|मित्तल)(?!\p{{Devanagari}})", 0.8),
        Pattern("PERSON_HI_FIRST", rf"(?:नमस्ते|प्रिय|श्री|श्रीमती|डॉ\.?)\h+\K{_HI_WORD}(?=[,!।\n]|\h+जी)", 0.7),
        Pattern("PERSON_HI_LABEL", rf"(?:नाम|मरीज़|ग्राहक|दोस्त|डॉक्टर|पड़ोसी|प्राप्तकर्ता|नमस्ते|पिता|माता)\h*[:：]?\h+\K(?!है|हैं|का|के|की|को|ने|से|मेरा|मेरे){_HI_WORD}\h+(?!है|हैं|का|के|की|को|ने|से|और){_HI_WORD}", 0.7),
    ]

    return PatternRecognizer(
        supported_entity="PERSON",
        name="context_name_recognizer",
        patterns=patterns,
        context=["bill", "to", "from", "name", "customer", "client", "attention", "contact"]
    )


_MONTH_EN = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_MONTH_LOCAL = (
    r"(?:enero|febrero|marzo|abril|mayo|junio|julio|agosto|sept?iembre|octubre|noviembre|diciembre|janvier|février|mars|avril|mai|juin|juillet|août|septembre|octobre|novembre|décembre"
    r"|januar|februar|märz|april|juni|juli|august|september|oktober|november|dezember|janeiro|fevereiro|março|maio|junho|julho|setembro|outubro|novembro|dezembro"
    r"|gennaio|febbraio|aprile|maggio|giugno|luglio|settembre|ottobre|dicembre|januari|februari|maart|maret|mei|augustus|agustus|augusti|december|desember|marts|maj"
    r"|stycznia|lutego|marca|kwietnia|maja|czerwca|lipca|sierpnia|września|października|listopada|grudnia|ledna|února|března|dubna|května|června|července|srpna|září|října|listopadu|prosince"
    r"|(?:tammi|helmi|maalis|huhti|touko|kesä|heinä|elo|syys|loka|marras|joulu)kuuta|ocak|şubat|mart|nisan|mayıs|haziran|temmuz|ağustos|eylül|ekim|kasım|aralık"
    r"|ianuarie|februarie|martie|aprilie|iunie|iulie|septembrie|octombrie|noiembrie|decembrie|január|február|március|április|május|június|július|augusztus|szeptember|október|november"
    r"|января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря|січня|лютого|березня|квітня|травня|червня|липня|серпня|вересня|жовтня|листопада|грудня"
    r"|ιανουαρίου|φεβρουαρίου|μαρτίου|απριλίου|μαΐου|ιουνίου|ιουλίου|αυγούστου|σεπτεμβρίου|οκτωβρίου|νοεμβρίου|δεκεμβρίου"
    r"|يناير|فبراير|مارس|أبريل|مايو|يونيو|يوليو|أغسطس|سبتمبر|أكتوبر|نوفمبر|ديسمبر|كانون\h(?:الثاني|الأول)|شباط|آذار|نيسان|أيار|حزيران|تموز|آب|أيلول|تشرين\h(?:الأول|الثاني)"
    r"|ב?(?:ינואר|פברואר|מרץ|אפריל|מאי|יוני|יולי|אוגוסט|ספטמבר|אוקטובר|נובמבר|דצמבר)|มกราคม|กุมภาพันธ์|มีนาคม|เมษายน|พฤษภาคม|มิถุนายน|กรกฎาคม|สิงหาคม|กันยายน|ตุลาคม|พฤศจิกายน|ธันวาคม"
    r"|जनवरी|फ़रवरी|फरवरी|मार्च|अप्रैल|मई|जून|जुलाई|अगस्त|सितंबर|सितम्बर|अक्टूबर|नवंबर|नवम्बर|दिसंबर|दिसम्बर)"
)
_DAY, _MONTH, _YEAR = r"(?:0?[1-9]|[12]\d|3[01])", r"(?:0?[1-9]|1[0-2])", r"(?:19|20)\d{2}"


def create_date_recognizer() -> PatternRecognizer:
    """
    Date recognizer for dates that may be considered sensitive.
    Useful for birth dates, transaction dates, etc.
    """
    patterns = [
        # MM/DD/YYYY, DD.MM.YYYY, DD-MM-YYYY
        Pattern("DATE_NUMERIC", rf"(?<![\d./-])(?:{_DAY}([/.-]){_MONTH}\1|{_MONTH}([/.-]){_DAY}\2){_YEAR}(?![\d/]|[.-]\d)", 0.7),
        # 3/14/86 and 14.3.86. A version number has no such separator pair and range.
        Pattern("DATE_SHORT_YEAR", rf"(?<![\d./-])(?:{_MONTH}/{_DAY}/\d{{2}}|{_DAY}/{_MONTH}/\d{{2}}|{_DAY}\.{_MONTH}\.\d{{2}})(?![\d/.-])", 0.6),
        # Month DD, YYYY (November 4, 2025)
        Pattern("DATE_WRITTEN", rf"\b{_MONTH_EN}\.?\s+{_DAY}(?:st|nd|rd|th)?,?\s+{_YEAR}\b", 0.75),
        Pattern("DATE_DAY_FIRST", rf"\b{_DAY}(?:st|nd|rd|th)?[\s-]+(?:of\s+)?{_MONTH_EN}\.?,?[\s-]+{_YEAR}\b", 0.75),
        Pattern("DATE_JA", r"(?:\d{4}|(?:昭和|平成|令和)\d{1,2})年\h?\d{1,2}月\h?\d{1,2}日", 0.9),
        Pattern("DATE_KO", r"\d{4}년\h?\d{1,2}월\h?\d{1,2}일", 0.9),
        Pattern("DATE_LOCAL", rf"(?<!\d)(?:\d{{1,2}}|1er)[.º]?\h+(?:de\h+)?{_MONTH_LOCAL}\h+(?:de\h+)?\d{{4}}(?!\d)(?:\h+(?:года|г\.))?", 0.9),
        # Without a year, as birthdays are given: "8th of May", "23 january", "3 de enero", "March 9". Small "may 3" can be a verb.
        Pattern("DATE_DAY_MONTH", rf"(?<![\d.,/-])(?:{_DAY}(?:(?:st|nd|rd|th)?\h+(?:of\h+)?(?!(?-i:may)\b){_MONTH_EN}|(?:(?:st|nd|rd|th)\h+(?:of\h+)?|\h+of\h+)may)\b|(?:{_DAY}|1er|[٠-٩۰-۹०-९]{{1,2}})[.º]?\h+(?:de\h+)?{_MONTH_LOCAL}(?!\p{{L}}))", 0.6),
        # 3月12日, 3월 12일, "7. 12.", "ngày 7 tháng 3"
        Pattern("DATE_DAY_MONTH_SIGNS", rf"(?<![年년\d]\h?)\d{{1,2}}(?:月\h?\d{{1,2}}[日号號]|월\h?\d{{1,2}}일)|(?<![\d.])(?<!\d\.\h){_DAY}\.\h{_MONTH}\.(?!\h?\d)|\bngày\h+{_DAY}(?:\h+tháng\h+|/){_MONTH}\b", 0.6),
        Pattern("DATE_MONTH_DAY", rf"\b(?!(?-i:may|mar|dec)\b){_MONTH_EN}\.?\h+{_DAY}(?:st|nd|rd|th)?\b(?!\h?[%:.,]?\d|\h?%)|\bmay\h+{_DAY}(?:st|nd|rd|th)\b", 0.6),
        # YYYY-MM-DD, YYYY/MM/DD, YYYY.MM.DD
        Pattern("DATE_ISO", rf"(?<![\d./-]){_YEAR}([/.-]){_MONTH}\1{_DAY}(?![\d/-]|\.\d)", 0.7),
    ]
    
    return PatternRecognizer(
        supported_entity="DATE",
        name="date_recognizer",
        patterns=patterns,
        context=["birth", "dob", "date", "born", "expires", "expiration"]
    )


def create_ein_recognizer() -> PatternRecognizer:
    """
    Employer Identification Number (EIN/Tax ID) recognizer.
    Format: XX-XXXXXXX (e.g., 87-4436547)
    """
    patterns = [
        # EIN format with context: US EIN 87-4436547
        Pattern("EIN_WITH_LABEL", r'(?:US\s+)?EIN[\s:]+\d{2}\-\d{7}', 0.95),
        # EIN format standalone: 87-4436547
        Pattern("EIN_STANDALONE", r'\b\d{2}\-\d{7}\b', 0.8),
        # Tax ID variations
        Pattern("TAX_ID", r'(?:Tax\s+ID|TIN)[\s:]+\d{2}\-\d{7}', 0.95),
    ]
    
    return PatternRecognizer(
        supported_entity="US_EIN",
        name="ein_recognizer",
        patterns=patterns,
        context=["ein", "tax", "employer", "identification", "federal"]
    )


def create_ssn_recognizer() -> PatternRecognizer:
    """
    Recognizer for SSN-style values, including common dummy/test values.
    Presidio's built-in US_SSN recognizer intentionally invalidates several
    placeholder values such as 123-45-6789. For privacy protection, we still
    want those obvious SSN-like strings redacted when they appear in prompts.
    """
    patterns = [
        Pattern("SSN_DASHED", r"(?<![\d-])\d{3}[- ]\d{2}[- ]\d{4}\b", 0.9),
        Pattern("SSN_DOTTED", r"\b\d{3}\.\d{2}\.\d{4}\b", 0.9),
        Pattern("SSN_CONTIGUOUS", r"\b\d{9}\b", 0.5),
        # After its label, whatever stands between the digits: a scan can turn a dash into a colon
        Pattern("SSN_LABELLED", r"\b(?:ssn|social\h+security(?:\h+(?:number|no\.?))?)\b\D{0,6}\K\d(?:\W{0,3}\d){8}(?!\d)", 0.9),
    ]

    return PatternRecognizer(
        supported_entity="US_SSN",
        name="fallback_ssn_recognizer",
        patterns=patterns,
        context=["ssn", "social", "security"],
    )


def _luhn(text: str) -> bool:
    digits = [int(c) for c in text if c.isdigit()][::-1]
    return sum(sum(divmod(d * 2, 10)) if i % 2 else d for i, d in enumerate(digits)) % 10 == 0


class _LuhnRecognizer(PatternRecognizer):
    def validate_result(self, pattern_text: str):
        return _luhn(pattern_text)


# How many characters an IBAN has in each country
_IBAN_LENGTHS = {
    country: int(length) for length, countries in (part.split(":") for part in
    "15:NO 16:BE 18:DK,FI,FO,GL,NL 19:MK,SI 20:AT,BA,EE,KZ,LT,LU,XK 21:CH,HR,LI,LV 22:BG,BH,CR,DE,GB,GE,IE,ME,RS 23:AE,GI,IL 24:AD,CZ,ES,MD,PK,RO,SA,SE,SK,TN,VG 25:LY,PT 26:IS,TR "
    "27:FR,GR,IT,MC,MR,SM 28:AL,AZ,BY,CY,DO,GT,HU,LB,PL 29:BR,EG,PS,QA,UA 30:JO,KW,MU 31:MT".split()) for country in countries.split(",")
}


class _GroupedIbanRecognizer(PatternRecognizer):
    """"IT60 X 05428 11101 000000123456": the groups can have any length, so the checksum decides."""

    def analyze(self, text, entities, nlp_artifacts=None, regex_flags=None):
        found = []
        for start in regex.finditer(r"(?<![\p{L}\d])\p{Lu}{2}\d{2}(?=[\h.-]?[\p{Lu}\d])", text):
            wanted, characters = _IBAN_LENGTHS.get(start[0][:2]), []
            for match in regex.finditer(r"\G[\h.-]?([A-Z\d])", text, pos=start.start()):
                characters.append(match[1])
                if len(characters) == wanted:
                    digits = "".join(str(int(character, 36)) for character in characters[4:] + characters[:4])
                    if int(digits) % 97 == 1:
                        found.append(RecognizerResult("IBAN_CODE", start.start(), match.end(), 0.9))
                    break
        return found


class _IPv6Recognizer(PatternRecognizer):
    """The built-in rule stops at "::" and leaves the rest of the address visible."""

    def validate_result(self, pattern_text: str):
        try:
            return ipaddress.ip_address(pattern_text).version == 6
        except ValueError:
            return False


class _PeselRecognizer(PatternRecognizer):
    """Presidio compares the PESEL check digit with the wrong value, so it misses most real numbers."""

    def validate_result(self, pattern_text: str):
        *digits, check = map(int, pattern_text)
        return (10 - sum(d * w for d, w in zip(digits, (1, 3, 7, 9) * 3)) % 10) % 10 == check


class _SpelledDigitsRecognizer(PatternRecognizer):
    """Digits typed one by one, but not a count such as "1 2 3 4 5 6 7 8 9"."""

    def invalidate_result(self, pattern_text: str):
        digits = [int(c) for c in pattern_text if c.isdigit()]
        return len({b - a for a, b in zip(digits, digits[1:])}) < 3


# Labels of numbers that belong to one person: at work, at school, in a shop, with an insurer, a court, a doctor or a carrier
_NUMBER_LABEL = (
    # English
    r"(?:\b(?:staff|personnel|payroll|badge|worker|crew|library(?:\h+card)?|tracking|parcel|shipment|consignment|booking|reservation|confirmation|order|contract|loan|mortgage|meter"
    r"|application|registration|enrol?lment|candidate|applicant|membership|account|roll|record|permit|reference|ref)\h*(?:(?:id|no|nr|number|num|code)\b\.?|\#)|\b(?:booking|reservation|confirmation)\h+(?:reference|ref|locator)\b\.?"
    # German, Dutch, Swedish, Danish, Norwegian: one word
    r"|\b(?:personal|mitarbeiter|matrikel|sendungs|paket|kunden|auftrags|bestell|versicherungs|versicherten|mitglieds|buchungs|reservierungs|vertrags|vorgangs|fall|schadens|akten|patienten|rechnungs|zähler|policen|konto|ausweis|schüler|dienst|steuer"
    r"|personeels|klant|student|order|zending|pakket|polis|verzekerings|lidmaatschaps|lid|boekings|reserverings|dossier|zaak|contract|patiënt|factuur|meter|rekening|relatie|leerling"
    r"|anställnings|kund|beställnings|försäkrings|medlems|boknings|ärende|avtals|patient|faktura|kolli|spårnings|försändelse|mätar|diarie"
    r"|medarbejder|kunde|ordre|police|forsikrings|booking|bestillings|reservations|sags|kontrakt|pakke|forsendelses|sporings|måler|journal|ansatt|polise|saks|avtale|pasient|sendings)-?\h?(?:nummer|nr\b\.?)|\btrack\h?(?:&|and|en)\h?trace(?:-?code)?"
    # French, Spanish, Portuguese, Italian, Romanian
    r"|\bmatricule|\b(?:n[°º.]|no\.|num[ée]ro|réf(?:érence|\.)?)\h*(?:(?:de\h+|du\h+|d['’])?(?:salarié|employé|client|commande|suivi|étudiant|colis|contrat|police|dossier|adhérent|membre|réservation|sinistre|allocataire|patient|facture|compteur|abonné|compte|sécu(?:rité\h+sociale)?))"
    r"|\b(?:legajo|localizador|matr[íi]cula(?=\W{1,3}\d{5}))|\b(?:n[°º.]|n[úu]m(?:ero|\.)?)\h*(?:de\h+|del\h+|do\h+|da\h+)?(?:empleado|seguimiento|cliente|pedido|env[íi]o|socio|sócio|funcion[áa]rio|rastreio|aluno|alumno|p[óo]liza|apólice|expediente|processo|reserva|contrato|siniestro|sinistro|paciente"
    r"|utente|factura|fatura|afiliado|beneficiário|cuenta|conta|matr[íi]cula|gu[íi]a|historia(?:\h+clínica)?|encomenda|protocolo|colegiado|caso)|\bc[óo]digo\h+de\h+(?:rastreio|rastreamento|seguimiento|reserva|cliente)"
    r"|\bmatricola|\b(?:n[°º.]|num(?:ero|\.))\h*(?:di\h+|del(?:la)?\h+|dell['’]|d['’])?(?:ordine|spedizione|dipendente|cliente|polizza|pratica|prenotazione|contratto|sinistro|paziente|fattura|tessera|conto|socio|iscrizione)|\bcodice\h+(?:cliente|spedizione|dipendente|prenotazione|paziente|ordine)"
    r"|\b(?:nr\.?|num[ăa]r(?:ul)?)\h*(?:de\h+)?(?:angajat|client|comandă|matricol|dosar|poliță|rezervare|contract|factură|membru|pacient|urmărire|cont|card|awb)|\bmarc[ăa](?=\W{1,3}(?!(?:19|20)\d\d\b)\d{4,6}\b)|\bawb\b"
    # Polish, Czech, Slovak, Croatian, Serbian
    r"|\b(?:nr\.?|numer(?:em|u)?)\h+(?:pracownika|pracowniczy|klienta|zamówienia|przesyłki|albumu|ewidencyjny|polisy|umowy|rezerwacji|sprawy|pacjenta|faktury|członkowski|legitymacji|konta|szkody|zgłoszenia|karty|licznika|paczki|listu\h+przewozowego)"
    r"|\bosobní(?:ho)?\h+čísl[oa]|\bosobné\h+číslo|\b(?:čísl[oa]|č\.)\h*(?:zaměstnance|objednávky|zásilky|zákazníka|smlouvy|pojist(?:ky|né\h+smlouvy)|rezervace|pacienta|faktury|člena|průkazu|účtu|balíku|případu|studenta|zamestnanca|zásielky|zmluvy|poistky|rezervácie|faktúry|preukazu|prípadu|študenta)"
    r"|\bbroj\h+(?:zaposlen(?:ika|og)|kupca|klijenta|narudžb[ei]|porudžbine|pošiljke|police|polise|ugovora|rezervacije|predmeta|pacijenta|računa)"
    # Finnish, Hungarian, Turkish, Greek
    r"|\b(?:henkilö|asiakas|tilaus|vakuutus|jäsen|varaus|asia|sopimus|potilas|lasku|opiskelija|paketti|lähetys|seuranta|työntekijä|tili)n?(?:numero|tunnus)"
    r"|\b(?:törzs|ügyfél|rendelési?|kötvény|tagsági|foglalási|ügy(?:irat)?|szerződés|beteg|számla|hallgatói|csomag|nyomkövetési|dolgozói|bankszámla)\h?-?(?:szám|azonosító)\p{Ll}{0,4}"
    r"|\b(?:sicil|müşteri|sipariş|takip|öğrenci|poliçe|rezervasyon|sözleşme|dosya|hasta|fatura|üye(?:lik)?|kargo(?:\h+takip)?|hesap|personel|abone)\h+(?:no(?:su|m)?\b\.?|numara(?:sı|m|mız)|kodu)"
    r"|\b(?:αρ(?:ιθμός|\.)|κωδικός)\h*(?:μητρώου|παραγγελίας|πελάτη|αποστολής|συμβολαίου|ασφαλιστηρίου|κράτησης|φακέλου|υπόθεσης|ασθενούς|τιμολογίου|λογαριασμού|μέλους|δέματος)"
    # Russian, Ukrainian, Bulgarian
    r"|\bтаб(?:ельный|ельний|\.)?\h*(?:номер|№)|\b(?:номер(?:ом|а)?|№)\h+(?:на\h+)?(?:сотрудника|клиента|заказа|посылки|полиса|договора|брони(?:рования)?|дела|пациента|сч[её]та|карты|зач[её]тки|отправления|заявки|обращения"
    r"|працівника|клієнта|замовлення|договору|бронювання|справи|пацієнта|рахунку|посилки|накладної|заявки|служител|клиент|поръчка|полица|договор|резервация|дело|пациент|фактура|пратка)|\b(?:лицевой\h+сч[её]т|особовий\h+рахунок)|\bтрек(?:-?номер)?\b|\bттн\b|\bнакладн(?:ая|ой|а)\b"
    # Vietnamese, Indonesian, Malay
    r"|\b(?:mã|số)\h+(?:nhân\h+viên|khách\h+hàng|đơn\h+hàng|vận\h+đơn|sinh\h+viên|hợp\h+đồng|hồ\h+sơ|đặt\h+(?:chỗ|phòng|vé)|bệnh\h+nhân|hóa\h+đơn|thành\h+viên|tài\h+khoản|bảo\h+hiểm|theo\h+dõi)"
    r"|\b(?:nomor|no\b\.?|kode)\h+(?:karyawan|pegawai|pelanggan|pesanan|resi|polis|kontrak|pemesanan|booking|reservasi|pasien|faktur|anggota|rekening|mahasiswa|rekam\h+medis|peserta|induk(?:\h+(?:siswa|mahasiswa|pegawai|karyawan))?)|\bni[mp]\b(?=\W{1,3}\d)"
    # Arabic, Hebrew, Hindi
    r"|الرقم\h+(?:الوظيفي|الجامعي|القومي|الوطني)|رقم\h+(?:الموظف|الطلب|العميل|الشحنة|التتبع|الحجز|الملف|البوليصة|الوثيقة|العقد|المريض|الفاتورة|العضوية|الهوية|الحساب|القضية|الطالب|المعاملة|البلاغ)"
    r"|מספר\h+ה?(?:עובד|לקוח|הזמנה|משלוח|תיק|פוליסה|חוזה|מטופל|חשבונית|חבר|חשבון|סטודנט|פנייה|מעקב|אישי)|(?:कर्मचारी|ग्राहक|ऑर्डर|पॉलिसी|बुकिंग|केस|मरीज़?|सदस्यता?|छात्र|खाता|रोल|शिकायत|अनुबंध|ट्रैकिंग)\h*(?:संख्या|नंबर|आईडी|कोड|क्रमांक)"
    # Japanese, Chinese, Korean, Thai
    r"|(?:社員|従業員|職員|会員|顧客|お客様|注文|予約|受付|伝票|追跡|学籍|お問い合わせ|証券|契約|患者|診察券|請求書?|口座|整理|事件|管理|申込|送り状|確認|被保険者|受験)番号"
    r"|(?:员工|員工|会员|會員|客户|客戶|订单|訂單|保单|保單|合同|合約|预订|預訂|预约|預約|病历|病歷|患者|就诊|就診|发票|發票|账户|帳戶|案件|档案|檔案|学生|學生|快递|快遞|运单|運單|物流|流水|工单|工單|社保|医保|醫保|准考证)(?:编号|編號|号码|號碼|单号|單號|号|號)|工号|工號|学号|學號"
    r"|사번|학번|(?:사원|직원|고객|회원|주문|예약|운송장|송장|학생|증권|계약|환자|접수|청구|계좌|사건|문의|수험)\h?번호"
    r"|(?:รหัส|เลขที่|หมายเลข|เลข)(?:พนักงาน|นักศึกษา|นักเรียน|ลูกค้า|สมาชิก|พัสดุ|คำสั่งซื้อ|การจอง|จอง|กรมธรรม์|สัญญา|ผู้ป่วย|ใบแจ้งหนี้|บัญชี|คดี|ติดตาม(?:พัสดุ)?))"
)


def create_number_recognizers() -> List[PatternRecognizer]:
    """Cards, IPv6 addresses and national, medical, vehicle and account numbers that no built-in rule covers."""
    return [
        # Presidio leaves out Mastercard 2221-2720.
        _LuhnRecognizer("CREDIT_CARD", name="card_any_range_recognizer", patterns=[
            Pattern("CARD", r"(?<![\d.])(?:[2-6]\d{3}([ -]?)\d{4}\1\d{4}\1\d{4}|3[47]\d{2}[ -]?\d{6}[ -]?\d{5})(?!\d)", 0.5)]),
        PatternRecognizer("CREDIT_CARD", name="card_details_recognizer", patterns=[
            Pattern("CARD_CVV", r"\b(?:cvv2?|cvc2?|security code)(?:\h+on\h+the\h+back)?\W{0,3}(?:is\h+)?\K\d{3,4}\b", 0.8),
            Pattern("CARD_LABELLED", r"\b(?:card|visa|mastercard|amex)\b\D{0,16}\K\d(?:[^\w\n]{0,3}\d){12,18}(?!\d)", 0.8),
            Pattern("CARD_EXPIRY", r"\bexp(?:iry|ires|iration)?(?:\h+date)?\W{0,3}\K(?:0[1-9]|1[0-2])\h?/\h?\d{2,4}\b|\b(?:0[1-9]|1[0-2])/\d{2}(?=,?\h+cvv)", 0.8)]),
        # Without the checksum: one mistyped or misread digit must not show the other twenty.
        PatternRecognizer("IBAN_CODE", name="iban_shape_recognizer", patterns=[
            Pattern(
                "IBAN_SHAPE",
                r"(?-i:\b(?:A[DELTZ]|B[AEGHR]|C[HYZ]|D[EKO]|E[ES]|F[IRO]|G[BEILRT]|H[RU]|I[ELST]|JO|K[WZ]|L[BITUV]|M[CDEKRTU]|N[LO]|P[KLST]|QA|R[OS]|S[AEIKM]|T[NR]|UA|XK)"
                r"[\dO]{2}(?:\h?[A-Z0-9]{4}){3,7}(?:\h?[A-Z0-9]{1,3})?\b)",
                0.6,
            ),
            Pattern("IBAN_LABELLED", r"\bIBAN\b\W{0,4}\K[a-z]{2}[a-z0-9]{2}(?:\h?(?=[a-z]*\d)[a-z0-9]{2,4}){3,8}\b", 0.8)]),
        _GroupedIbanRecognizer("IBAN_CODE", name="grouped_iban_recognizer", patterns=[Pattern("IBAN", r"[A-Z]{2}\d{2}", 0.1)]),
        _IPv6Recognizer("IP_ADDRESS", name="ipv6_recognizer", patterns=[
            Pattern("IPV6", r"(?<![\w:.])[0-9a-f]{0,4}(?::[0-9a-f]{0,4}){2,7}(?![\w:])", 0.6)]),
        PatternRecognizer("IP_ADDRESS", name="ipv4_recognizer", patterns=[
            Pattern("IPV4", r"(?<![\d.])(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)(?![\d.]\d|\d)", 0.6)]),
        PatternRecognizer("UK_NINO", name="uk_nino_recognizer", patterns=[
            # QQ is never issued, but it is the prefix of the official sample number.
            Pattern("UK_NINO", r"\b(?:[a-ceghj-prstw-z][a-ceghj-nprstw-z]|qq)\h?\d{2}\h?\d{2}\h?\d{2}\h?[a-d]\b", 0.8)]),
        PatternRecognizer("US_DRIVER_LICENSE", name="labelled_license_recognizer", patterns=[
            Pattern("LICENSE", r"\b(?:driver['’]?s?\h+licen[cs]e|driving\h+licen[cs]e|(?<!medical )licen[cs]e(?=\h+(?:n|#|is)|:)|dl\h?\#)\h*(?:number|no\.?|nr\.?|\#)?\h*(?:is|:|=)?\h*\K(?=[a-z0-9-]*\d)[a-z0-9][a-z0-9-]{5,16}\b", 0.7)]),
        PatternRecognizer("US_BANK_NUMBER", name="uk_sort_code_recognizer", patterns=[
            Pattern("UK_SORT_CODE", r"\bsort\h?code\W{0,3}(?:is\h+)?\K\d{2}-?\d{2}-?\d{2}\b|\b\d{2}-\d{2}-\d{2}(?=\h+\d{8}\b)", 0.8)]),
        _LuhnRecognizer("NATIONAL_ID", name="luhn_id_recognizer", patterns=[
            Pattern("CA_SIN", r"(?<!\d)(?<!\d[ -])[1-9]\d{2}([ -])\d{3}\1\d{3}(?![ -]?\d)", 0.6)]),
        _PeselRecognizer("PL_PESEL", name="pesel_recognizer", patterns=[
            Pattern("PESEL", r"\b\d{2}(?:[02468][1-9]|[13579][0-2])(?:0[1-9]|[12]\d|3[01])\d{5}\b", 0.5)]),
        _SpelledDigitsRecognizer("NATIONAL_ID", name="spelled_digits_recognizer", patterns=[
            Pattern("SPELLED_DIGITS", r"(?<!\d)(?<!\d\h)(?:\d\h){8,18}\d(?!\h?\d)", 0.6)]),
        PatternRecognizer("NATIONAL_ID", name="national_id_recognizer", patterns=[
            Pattern("BR_CPF", r"\b\d{3}\.\d{3}\.\d{3}-\d{2}\b", 0.8),
            Pattern("ES_DNI_NIE", r"\b(?:\d{8}|[xyz]-?\d{7})[- ]?[a-hj-np-tv-z]\b", 0.7),
            Pattern("FR_NIR", r"\b[12]\h?\d{2}\h?(?:0[1-9]|1[0-2])\h?(?:\d{2}|2[ab])\h?\d{3}\h?\d{3}\h?\d{2}\b", 0.7),
            Pattern("DE_STEUER_ID", r"(?<!\d\h)\b[1-9]\d \d{3} \d{3} \d{3}\b", 0.7),
            # Aadhaar and My Number, but not three years in a row
            Pattern("DIGITS_4_4_4", r"(?<!\d)(?<!\d[ -])(?!(?:19|20)\d\d[ -](?:19|20)\d\d)\d{4}([ -])\d{4}\1\d{4}(?![ -]?\d)", 0.7),
            Pattern("KR_RRN", r"\b\d{6}-[1-8]\d{6}\b", 0.8),
            Pattern("CN_ID", r"\b[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dx]\b", 0.8),
            Pattern("IT_CODICE_FISCALE", r"\b[a-z]{6}\d{2}[a-ehlmpr-t]\d{2}[a-z]\d{3}[a-z]\b", 0.8),
            Pattern("IN_PAN", r"(?-i:\b[A-Z]{3}[ABCFGHJLPT][A-Z]\d{4}[A-Z]\b)", 0.7),
            Pattern("MX_CURP", r"\b[a-z]{4}\d{6}[hmx][a-z]{5}[a-z\d]\d\b", 0.8),
            Pattern("AR_CUIL", r"\b(?:20|2[347]|3[034])-\d{8}-\d\b", 0.8),
            Pattern("JP_MY_NUMBER", r"(?:マイナンバー|個人番号)\D{0,6}\K\d{4}([ -]?)\d{4}\1\d{4}(?!\d)", 0.8),
            Pattern("RU_SNILS", r"\b\d{3}-\d{3}-\d{3} \d{2}\b", 0.8),
            Pattern("RU_PASSPORT", r"(?<!\d\h)\b\d{2} \d{2} \d{6}\b", 0.6),
            # The two or three lines at the bottom of a passport or ID card
            Pattern("MRZ", r"(?-i:(?<![A-Z0-9<])(?=[A-Z0-9<]*<<)[A-Z0-9<]{25,44}(?![A-Z0-9<])|^[PVIAC][A-Z<]\p{Lu}{4,}<[^\n]{8,60}$)", 0.9),
            Pattern("US_MBI", r"\b[1-9][ac-hj-km-np-rt-y][ac-hj-km-np-rt-y0-9]\d-?[ac-hj-km-np-rt-y][ac-hj-km-np-rt-y0-9]\d-?[ac-hj-km-np-rt-y]{2}\d{2}\b", 0.8),
            Pattern("LABELLED_ID", r"\b(?:mrn|medical\h+record|chart|member|policy|insurance|patient|customer|claim|employee|student|case|passport|visa|tax\h?payer|tax|id\h+card|identity\h+card)\h*(?:(?:id|no|nr|number|num|file|\#)\b\.?|\#)\W{0,3}(?:is\h+|was\h+)?\K(?=[\w.-]*\d)[a-z0-9][a-z0-9.-]{3,}\d*(?:\h\d{3}){0,3}\b", 0.7),
            Pattern("LABELLED_FILE", r"\b(?:(?:case|docket|matter|file|dossier|expediente|historia(?:\h+clínica)?|pratica|processo|sprawa|sygn)\b\.?\h*(?:(?:no|nr|number|num)\b\.?|n[º°]\.?|\#)|(?:aktenzeichen|az\.|docket|expediente)\h*:)\W{0,3}\K(?=[\w/.-]*\d{3})[a-z0-9][\w/.-]{3,24}\b", 0.7),
            Pattern(
                "LABELLED_NUMBER",
                rf"{_NUMBER_LABEL}[\h:：#№]{{0,4}}(?:(?:is|ist|est|es|è|é|jest|je|to|это|は|是|为|為|는|은)\h*)?\K(?=(?:[^\n\d]{{0,2}}\d){{3}})[a-z\d](?:[a-z\d./-]{{0,24}}[a-z\d])?(?:\h(?:\d{{2,6}}(?!\d)|(?-i:[A-Z])(?=\h\d))){{0,6}}",
                0.7,
            ),
            # "(employee E-55820)", "Tobias (grade 4, id 20419-B)"
            Pattern("LABELLED_CODE", r"\b(?:employee|staff|student|member|patient|customer|client|passenger)\h+\K(?-i:[A-Z]{1,3}-?\d{3,9})\b|\bid\h+\K\d{4,10}(?:-[a-z\d]{1,3})?(?=\h*\))", 0.7),
            Pattern("LABELLED_RECORD", r"\b(?:mrn|medical record|policy|insurance|chart)\W{1,3}\K(?-i:(?=[\w-]*\d)[A-Z0-9][A-Z0-9-]{4,}(?:\h\d{3}){0,3})\b", 0.6),
            Pattern("DEVICE_SERIAL", r"\b(?:s/n|serial(?:\h+(?:no\.?|nr\.?|number))?|imei)\h*[:=#]?\h*\K(?-i:(?=[A-Z0-9-]*\d)[A-Z0-9][A-Z0-9-]{7,19})\b", 0.75)]),
        PatternRecognizer("CRYPTO", name="crypto_shapes_recognizer", patterns=[
            Pattern("ETH", r"\b0x[a-f0-9]{40}\b", 0.9),
            Pattern("BASE58_KEY", r"(?-i:\b(?=[1-9A-HJ-NP-Za-km-z]*\d)(?=[1-9A-HJ-NP-Za-km-z]*[A-Z])(?=[1-9A-HJ-NP-Za-km-z]*[a-z])[1-9A-HJ-NP-Za-km-z]{43,44}\b)", 0.7)]),
        PatternRecognizer("LOCATION", name="coordinates_recognizer", patterns=[
            Pattern("CITY_LABELLED", r"(?<!\p{L})(?:(?:city|town|birthplace|stadt|ort|ciudad|ville|città|cidade|город)\h*[:=]|wohnort|geburtsort|hometown)\h*:?\h*\K(?-i:\p{Lu}[\p{L}\p{M}'’-]+(?:\h+\p{Lu}[\p{L}\p{M}'’-]+){0,2})", 0.7),
            Pattern("LAT_LONG", r"(?<![\d.])-?\d{1,2}\.\d{4,}\h*,\h*-?\d{1,3}\.\d{4,}\b", 0.8),
            Pattern("LAT_LONG_DEG", r"(?<![\d.])\d{1,2}\.\d{3,}\h*°\h*[NS]\h*,?\h*\d{1,3}\.\d{3,}\h*°\h*[EW]\b", 0.8),
            Pattern("LAT_LONG_LABELLED", r"\blat(?:itude)?\h*[:=]\h*-?\d{1,2}\.\d{2,}\h*,?\h*lon(?:g|gitude)?\h*[:=]\h*-?\d{1,3}\.\d{2,}\b", 0.8),
            Pattern("DMS", r"\b\d{1,2}°\h?\d{1,2}['′]\h?\d{1,2}(?:\.\d+)?[\"″]?\h?[NS],?\h+\d{1,3}°\h?\d{1,2}['′]\h?\d{1,2}(?:\.\d+)?[\"″]?\h?[EW]", 0.8)]),
        PatternRecognizer("VEHICLE_PLATE", name="plate_recognizer", patterns=[
            Pattern("PLATE_UK", r"(?-i:\b[A-Z]{2}\d{2}\h?[A-Z]{3}\b)", 0.7),
            Pattern("PLATE_FR_BR", r"(?-i:\b(?:[A-HJ-NP-TV-Z]{2}-\d{3}-[A-HJ-NP-TV-Z]{2}|[A-Z]{3}\d[A-Z]\d{2})\b)", 0.7),
            Pattern("VIN", r"(?-i:\b(?=[A-HJ-NPR-Z0-9]*\d{4}\b)(?=[A-HJ-NPR-Z0-9]*[A-HJ-NPR-Z])[A-HJ-NPR-Z0-9]{17}\b)", 0.7),
            Pattern("PLATE_PL", r"\bnr\h+rej(?:estracyjny)?\b\.?:?\h*\K(?-i:[A-Z]{1,3}\h?(?=[A-Z]*\d)[A-Z\d]{4,5})\b", 0.7),
            Pattern("PLATE_LABELLED", r"\b(?:plates?|registration|reg|kennzeichen|matrícula|immatriculée?|plaque|targata|targa|placa)\b\W{0,3}(?:is\h+|no\.?\h*|number\h+|nr\.?\h*)?\K(?-i:(?=[A-ZÄÖÜ\d -]*\d)(?=[\d -]*[A-ZÄÖÜ])[A-ZÄÖÜ\d]{1,8}(?:[ -][A-Z\d]{1,5}){0,2})\b", 0.7)]),
    ]


def create_url_recognizer() -> PatternRecognizer:
    """A whole link, so that no query string or token is left behind when its host looks unusual."""
    return PatternRecognizer("URL", name="whole_url_recognizer", patterns=[
        Pattern("URL_WITH_SCHEME", r"\bhttps?://[^\s<>\"'`{}|\\^）】」』，。、]+[^\s<>\"'`{}|\\^）】」』，。、.,;:!?)\]*_]", 0.9)])


def create_username_recognizer() -> PatternRecognizer:
    """Handles and account names. "@media", "@app.route" and "@types/node" are code, not people."""
    return PatternRecognizer("USERNAME", name="username_recognizer", patterns=[
        Pattern("HANDLE", r"(?<![\w.@/:-])@(?=[\w.]*[\d_.]\w)[a-z]\w*+(?:\.\w++)*+(?![(@/]|\h*\(|\h*\n\h*(?:@|def|class|async|function|public|private|export)\b)", 0.7),
        Pattern("HANDLE_LABELLED", r"\b(?:insta(?:gram)?|ig|twitter|x|tiktok|snap(?:chat)?|threads|discord|telegram|handle|account|konto|cuenta|compte)\b\W{0,3}(?:(?:is|at|on)\h+)?\K@[a-z]\w{2,29}\b(?!/)", 0.7),
        Pattern(
            "USERNAME_LABELLED",
            r"(?:(?<![\p{L}\p{N}.])(?:user(?:[ _-]?(?:name|id))?|login(?:[ _-]?name)?|screen[ _-]?name|nick(?:name)?|benutzer(?:name)?|usuari[oa]|usuário|utilisateur|utente|account|compte|conta|cuenta|konto|github|gitlab|skype"
            r"|المستخدم|الحساب|пользователь|аккаунт|उपयोगकर्ता)(?:[\"']?\h*(?:[:=]|=>)\h*[\"']?|\h+(?:(?:name\h+)?(?:is|est|ist|es)\h+)?[\"'(]?)|(?:用户名?|账号|微信|ユーザー名?|アカウント|사용자|계정)(?:是|は)?[\h:：]*)"
            r"\K(?!https?:)(?=[a-z\d._-]*(?:[\d_]|\.[a-z\d]))[a-z][a-z\d]*(?:[._-][a-z\d]+)*(?![\w@(/]|\.\w)",
            0.6,
        ),
        # "user=mnelson" needs no digit; "ssh ann@host" and "linkedin.com/in/ann" name the account
        Pattern("USERNAME_ASSIGNED", r"\b(?:user(?:name)?|login)=[\"']?\K[a-z][\w.-]{2,31}\b(?![(@])|\bssh\h+(?:-\w+\h+\S+\h+)?\K[a-z][\w.-]{1,31}(?=@)|\b(?:linkedin\.com/in|github\.com|x\.com|twitter\.com|instagram\.com|t\.me)/\K[\w.-]{3,39}\b(?!/)", 0.7),
        Pattern("USERNAME_IN_LOG", r"(?<=\d\h-\h)[a-z][\w.-]{2,31}(?=\h\[)|\b(?:accepted|failed)\h+(?:publickey|password|none|hostbased|keyboard-interactive\S*|gssapi\S*)\h+for\h+(?:invalid\h+user\h+)?\K[\w.-]{2,32}(?=\h+from\h)", 0.7),
        Pattern("USERNAME_IN_URL", r"\b[a-z][a-z\d+.-]{1,20}://\K[^\s:/@]{2,64}(?=:[^\s@/]{3,}@)", 0.8),
        Pattern("FILEPATH_USER", r"(?:(?:/(?:Users|home)/)|(?:[A-Za-z]:\\Users\\))\K(?!(?:Shared|Public|Default|All Users|root|ubuntu|runner|appuser|admin|guest|user)\b)[a-zA-Z][a-zA-Z0-9._-]{2,31}(?=[/\\])", 0.75),
    ])


_PASSWORD_WORD = (
    r"(?:(?<!\p{L})(?:pass(?:word|wort|code|phrase|wd)|pwd|pw|contraseña|senha|mot de passe|mdp|kennwort|wachtwoord|hasło|şifre(?:si|m|miz)?|parola(?:sı|m)?"
    r"|lösenord(?:et)?|adgangskode|passord(?:et)?|salasana|heslo|jelszó|пароль|kata sandi|sandi|mật khẩu|κωδικός|סיסמה|كلمة (?:السر|المرور|سر)|पासवर्ड)"
    r"|密码|パスワード|비밀번호|비번)"
)
# Six characters or more with a letter and a digit or symbol, but not the names of methods and products
_PASSWORD_SHAPE = (
    r"(?!(?:sha-?\d|md5|base64|utf-?\d|aes-?\d|wpa\d|oauth|argon2|pbkdf2|bcrypt|1password|iso|https?:|<)|[\p{L}\d.-]+\.(?:com|org|net)\b)"
    r"(?=[^\s\"'`]{0,64}\p{L})(?=[^\s\"'`]{0,64}[\d!@#$%^&*_])[\p{Latin}\p{Cyrillic}\p{M}\d!-/:-@\[-`{-~--[\s\"'`,;()<>]]{6,64}(?<![.:?])"
)
_CODE_WORD = (
    r"(?:pin(?:[ -]?code)?s?|otp|passcode|(?:one[ -]time|door|gate|garage|keypad|building|alarm|entry|access|verification|login|security|sms|2fa|mfa|backup|recovery|unlock|lock|safe|locker|phone|tablet|ipad)[ -](?:pass)?codes?"
    r"|(?:key|lock)[ -]?box|(?:safe|lock|locker)\h+comb(?:o|ination)|comb(?:o|ination)\h+(?:to|for|of|on)\h+(?:the|my|our|his|her|their)\h+(?:[\p{L}-]+\h+){0,2}(?:safe|lock|locker|padlock|gate|door|vault|suitcase)"
    # Spanish, Italian, French, Portuguese, Romanian
    r"|digicode|(?:código|codice|code)(?:\h+(?:de|di|da|d['’]|del|della|do|du))?\h*(?:la\h+|l['’])?(?:acceso|entrada|seguridad|verificación|alarma|puerta|port[óo]n|portal|edificio|garaje|caja\h+fuerte|candado|sicurezza|verifica|accesso|ingresso|allarme|cancello|portone|citofono|cassaforte|lucchetto"
    r"|sécurité|vérification|accès|entrée|alarme|porte|portail|immeuble|résidence|coffre|cadenas|segurança|verificação|acesso|portão|portaria|prédio|garagem|cofre|cadeado)"
    r"|cod(?:ul)?\h+(?:(?:de|la|pentru)\h+){0,2}(?:interfon|poart[ăa]|u[șş][ăa]|intrare|alarm[ăa]|seif|acces|verificare|securitate|siguranță)"
    # German, Dutch, Swedish, Danish, Norwegian
    r"|(?:sicherheits|bestätigungs|zugangs|(?:haus)?tür|eingangs|tor|tresor|alarm|einmal|entsperr|toegangs|beveiligings|verificatie|(?:voor)?deur|poort|kluis)-?code|geheimzahl|(?:port|dörr|entré|larm|engångs|säkerhets|verifierings|lås|grind)kod(?:en)?"
    r"|(?:dør|port|alarm|engangs|sikkerheds|sikkerhets|bekræftelses|bekreftelses|låse?)koden?|(?:der\h+)?code\h+(?:für|vom|zum|zur|van|voor)\h+(?:de[nrmt]?\h+|die\h+|das\h+|het\h+)?(?:haustür|tür|tor|garage|haus|safe|tresor|alarmanlage|schloss|deur|voordeur|poort|kluis|alarm|gebouw)|kod(?:en)?\h+till\h+(?:porten|dörren|larmet|grinden|kassaskåpet)|koden?\h+til\h+(?:døren|døra|porten|alarmen|låsen|boksen)"
    # Polish, Czech, Slovak, Croatian, Finnish, Hungarian, Turkish, Greek
    r"|kod(?:em)?\h+do\h+\p{L}+|kód\h+(?:ke?|od|do|na)\h+\p{L}+|(?:kod|šifra)\h+za\h+(?:ulaz|vrata|kapiju|alarm|sef)|(?:ovi|portti|hälytys|varmennus|vahvistus|turva|kerta)koodi|tunnusluku"
    r"|(?:kapu|belépő|riasztó|ajtó|biztonsági|megerősítő|ellenőrző)\h?kód\p{Ll}{0,3}|(?:kapı|giriş|apartman|alarm|kasa|doğrulama|onay|güvenlik)\h+(?:kodu|şifresi)|κωδικός\h+(?:της?\h+|του\h+)?(?:πόρτας|εισόδου|συναγερμού|πολυκατοικίας|ασφαλείας|επαλήθευσης)"
    # Russian, Ukrainian, Arabic, Hebrew, Hindi, Vietnamese, Indonesian
    r"|пин(?:-?код)?|пін(?:-?код)?|код\h+(?:(?:от|від|на|для|из|з)\h+)?(?:домофон[ау]|подъезда|двери|дверей|сейфа|калитки|ворот|воріт|хвіртки|сигнализации|сигналізації|замка|під['’ʼ]їзду|подтверждения|підтвердження|смс)"
    r"|[وفبلك]?(?:ال)?(?:رقم|رمز|كود)\h+(?:السري|الدخول|الباب|التحقق|التأكيد|البوابة|القفل|الخزنة|الأمان|المرور)|ה?קוד\h+(?:ה?(?:כניסה|דלת|שער|אזעקה|אימות|בניין|כספת|סודי|גישה)|ל(?:דלת|שער|בניין|כניסה|כספת|אזעקה))"
    r"|(?:পিন|ওটিপি|पिन|ओटीपी|(?:गेट|दरवाज़े|दरवाजे|ताले|तिजोरी|अलार्म|सत्यापन)(?:\h+का)?\h+(?:कोड|नंबर|पिन))|mã\h+(?:pin|otp|cửa|cổng|khóa|khoá|két|xác\h+(?:minh|thực)|bảo\h+mật|mở\h+(?:cửa|khóa|khoá)|truy\h+cập)"
    r"|kode\h+(?:pintu|pagar|gerbang|akses|verifikasi|otp|pin|keamanan|alarm|brankas))"
)
# The same in scripts that put no space between words
_CODE_SIGN = (
    r"(?:暗証番号|(?:認証|確認|セキュリティ)コード|認証番号|(?:オートロック|玄関|ドア|金庫|キーボックス|宅配ボックス|解錠|ワンタイム)の?(?:番号|コード|パスワード)|パスワード"
    r"|(?:门禁|門禁|开门|開門|门锁|門鎖|大门|大門|保险箱|保險箱|取件|验证|驗證|校验|動態|动态|解锁|解鎖|支付|取款|提款)(?:密码|密碼|码|碼)|密码|密碼|인증\h?(?:번호|코드)|핀\h?번호|비밀번호|비번|(?:현관|도어락|금고|대문|출입문)\h?(?:번호|코드)"
    r"|รหัส(?:ผ่าน|ลับ|ประตู|ยืนยัน|เข้า(?:บ้าน|อาคาร|ห้อง|ตึก)|ล็อกเกอร์|ตู้เซฟ|เซฟ|ปลดล็อ[กค]|เอทีเอ็ม)?)"
)


def create_secret_recognizer() -> PatternRecognizer:
    """Credentials. A leaked key is as harmful as a leaked name and has a far more regular shape."""
    return PatternRecognizer("SECRET", name="secret_recognizer", patterns=[
        Pattern("PRIVATE_KEY", r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----.{16,20000}?-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----", 0.95),
        # A key whose end was cut off is still a key.
        Pattern("PRIVATE_KEY_CUT", r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----(?:\s*[A-Za-z0-9+/=:,-]{16,})+", 0.95),
        Pattern("JWT", r"(?-i:\beyJ[\w-]{8,8000}+\.[\w-]{8,}(?:\.[\w-]*)?)", 0.95),
        Pattern(
            "KEY_PREFIX",
            r"(?<![a-zA-Z0-9])(?-i:sk-[\w-]{16,}|(?:gh[pousr]_|github_pat_|gl(?:pat|dt|rt|cbt)-|xox[abeoprs]-|xapp-|[rsp]k_(?:live|test)_|whsec_|AIza|ya29\.|GOCSPX-|hf_|npm_|pypi-|dop_v1_"
            r"|doo_v1_|SG\.|shp(?:at|ca|pa|ss)_|sq0(?:atp|csp)-|EAAC|dckr_pat_|lin_api_|ntn_|secret_|figd_|r8_|gsk_|xai-|pplx-|tvly-|key-|AC(?=[a-f0-9]{32}\b)|SK(?=[a-f0-9]{32}\b)"
            r"|sbp_|vercel_|tskey-|age-secret-key-)[\w.-]{12,}|(?:AKIA|ASIA)[A-Z0-9]{16}\b|\d{8,10}:AA[\w-]{32,}|https://hooks\.slack\.com/services/[\w/]{20,})",
            0.95,
        ),
        Pattern("URL_PASSWORD", r"://[^\s:/@]{0,64}:\K[^\s@/]{3,}(?=@)", 0.9),
        Pattern("URL_TOKEN", r"[?&](?:[a-z_-]*(?:token|signature|credential)|key|api_?key|sig|secret|password|session(?:_?id)?|code|auth)=\K[^\s&#\"'<>]{6,}", 0.8),
        Pattern("AUTH_HEADER", r"\b(?:bearer|basic)\h+\K(?=[\w.+/=-]*\d)[\w.+/=-]{16,}", 0.9),
        Pattern("BASE64_KEY", r"(?<![\w/+=.-])(?-i:(?=[A-Za-z0-9/+]*\d)(?=[A-Za-z0-9/+]*[A-Z])(?=[A-Za-z0-9/+]*[a-z])(?:[A-Za-z0-9/+]{40}|[A-Za-z0-9/+]{43}=|[A-Za-z0-9/+]{86}==))(?![\w/+=])", 0.7),
        # 40 hex digits are usually a commit; 32 and 64 also serve as keys and session ids.
        Pattern("HEX_KEY", r"(?<!sha256:)(?<![\w-])(?:[0-9a-f]{32}|[0-9a-f]{64})(?![\w-])", 0.6),
        Pattern(
            "LABELLED_SECRET",
            r"(?<![\p{L}])(?:[a-z]+[ _-])?(?:pass(?:word|wort|wd|code|phrase)?|pwd|contraseña|senha|mot de passe|пароль|密码|パスワード|비밀번호|secret|api[ _-]?key|access[ _-]?key|private[ _-]?key|(?:auth|access|refresh)?[ _-]?token|credential|pin)"
            r"[\"']?\h*(?:(?:[:=]|=>|：)\h*|\h(?:is|was|ist|es|est|é|è)\h+)[\"'`]?\K(?=[^\s\"'`]{0,200}[\d!@#$%^&*])[^\s\"'`,;)]{4,}",
            0.8,
        ),
        # What a leaked user table holds: bcrypt, SHA-crypt, Argon2, scrypt, yescrypt
        Pattern("PASSWORD_HASH", r"(?-i:\$(?:2[abxy]|[156y]|argon2(?:id?|d)|scrypt)\$[^\s'\"`]{20,400})", 0.9),
        # "la contraseña del wifi es gatonegro88", "hasło do routera to Borsuk_1410", "パスワードはmikan55box"
        Pattern("PASSWORD_IN_SENTENCE", rf"(?V1){_PASSWORD_WORD}(?:(?:\h+[\p{{L}}\p{{M}}'’.-]{{1,15}}){{0,5}}?(?:\h*[:=：]\h*|\h+(?:is|was|ist|lautet|es|est|é|è|to|är|er|je|jest|adalah|là|είναι|это)\h+|\h+c['’]est\h+)|\h*(?:は|是|为|는|은|이|가)[\h：:]*|\h+)\K{_PASSWORD_SHAPE}", 0.8),
        # "login for the portal is mrs.thackeray / Conker$Fight12"
        Pattern("LOGIN_PAIR", rf"(?V1)\b(?:log-?\h?ins?|credentials?|zugangsdaten|identifiants?|credenziali|credenciales)\b[^\n/]{{0,80}}\h/\h\K{_PASSWORD_SHAPE}", 0.8),
        Pattern("CODE_IN_SENTENCE", rf"(?<!\p{{L}}){_CODE_WORD}(?!\p{{L}})[^\d\n]{{0,40}}?\K(?<![\d.,])(?:(?<=(?:is|es|est|é|è|ist|:|=)\h?)|(?!(?:19|20)\d\d(?!\d)))\d(?:[\h-]?\d){{3,9}}(?:(?:\h*[,;/]\h*|\h+(?:and|or|und|oder|et|ou|en|of|och|eller|og|y|o|e|a|i|nebo|lub|и|или|та|або)\h+)\d(?:[\h-]?\d){{3,9}})*(?![\d%]|[.,]\d)", 0.8),
        # "暗証番号は4821", "门禁密码 4821", "현관 비밀번호는 4821", "รหัสประตู 4821"
        Pattern("CODE_AFTER_SIGN", rf"{_CODE_SIGN}[^\d\n]{{0,12}}?\K(?!(?:19|20)\d\d(?!\d))\d(?:[\h-]?\d){{3,9}}(?![\d%]|[.,]\d)", 0.8),
        # "wifi şifresi 48213907", "hasło: 4821"
        Pattern("PASSWORD_OF_DIGITS", rf"(?<!\p{{L}}){_PASSWORD_WORD}(?:(?:\h+[\p{{L}}\p{{M}}'’.-]{{1,15}}){{0,3}}?(?:\h*[:=：]\h*|\h+(?:is|was|ist|lautet|es|est|é|è|to|är|er|je|jest|adalah|là|είναι|это)\h+)|\h+)\K(?!(?:19|20)\d\d(?!\d))\d(?:[\h-]?\d){{3,11}}(?![\d%]|[.,]\d)", 0.7),
        # "le digicode est 7A42"
        Pattern("CODE_WITH_LETTER", rf"(?<!\p{{L}}){_CODE_WORD}(?!\p{{L}})[^\d\n]{{0,30}}?(?:\h(?:is|es|est|é|è|ist|to)\h+|\h+c['’]est\h+|[:=]\h*)\K(?-i:(?=[A-Z]*\d[A-Z]*\d)(?=\d*[A-Z])[A-Z\d]{{4,8}})\b", 0.8),
        # The words of a wallet: 12 to 24 lower-case words in a row
        Pattern("SEED_PHRASE", r"(?-i:(?i:\b(?:seed|recovery|mnemonic)(?:\h+(?:phrase|words?))?\b)\W{0,3}(?:\h*(?:is|are)\h+)?\K(?:(?!(?:and|but|the|for|with|not|does|are|was|has)\b)[a-z]{3,8}\s+){11,23}(?!(?:and|but|the|for|with|not|does|are|was|has)\b)[a-z]{3,8}\b)", 0.8),
        # "log in with password Winter!2024x": no separator, so it must look like a password.
        Pattern("PASSWORD_SHAPE", r"\b(?:password|passwort|pass|pwd|pw)\h+(?:auth\h+)?(?:with\h+)?\K(?-i:(?=[^\s]*\d)(?=[^\s]*[A-Za-z])(?=[^\s]*(?:[!@#$%^&*_]|[A-Z])|[a-z]{4,}\d{2,}\b)[^\s\"'`,;)]{7,})", 0.7),
    ])


def create_advertised_recognizers() -> List[PatternRecognizer]:
    """National identifiers the API advertises. Presidio ships them switched off outside their own language."""
    shipped = [
        getattr(predefined_recognizers, f"{name}Recognizer")(supported_language="en")
        for name in (
            "UkNino", "EsNif", "EsNie", "ItFiscalCode", "ItDriverLicense", "ItVatCode", "ItPassport", "ItIdentityCard",
            "PlPesel", "SgFin", "SgUen", "AuAbn", "AuAcn", "AuTfn", "AuMedicare", "InPan", "InAadhaar",
            "InVehicleRegistration", "InVoter", "InPassport", "FiPersonalIdentityCode",
        )
    ]
    for recognizer in shipped:
        # Any ten characters somewhere before a four-digit number: masks ordinary words, in quadratic time.
        recognizer.patterns = [pattern for pattern in recognizer.patterns if pattern.name != "PAN (Low)"]
    return shipped


def get_custom_recognizers() -> List[PatternRecognizer]:
    """
    Returns all custom recognizers for aggressive PII detection.
    Add these to Presidio's AnalyzerEngine registry for enhanced detection.
    """
    return [
        create_email_recognizer(),
        create_phone_recognizer(),
        _PhoneRecognizer(),
        _ModelRecognizer(),
        create_address_recognizer(),
        create_card_last4_recognizer(),
        create_receipt_number_recognizer(),
        create_name_context_recognizer(),
        create_date_recognizer(),
        create_ein_recognizer(),
        create_ssn_recognizer(),
        *create_number_recognizers(),
        create_url_recognizer(),
        create_username_recognizer(),
        create_secret_recognizer(),
        *create_advertised_recognizers(),
    ]


def add_custom_recognizers_to_analyzer(analyzer) -> int:
    """
    Add all custom recognizers to an existing AnalyzerEngine.
    Modifies the analyzer in-place.
    """
    custom_recognizers = get_custom_recognizers()
    for replaced in ("PhoneRecognizer", "SpacyRecognizer"):
        analyzer.registry.remove_recognizer(replaced)
    for recognizer in custom_recognizers:
        analyzer.registry.add_recognizer(recognizer)
    return len(custom_recognizers)


def get_aggressive_entities() -> List[str]:
    """
    Returns comprehensive entity list for aggressive PII detection.
    Includes all standard Presidio entities plus custom ones.
    """
    return [
        # Standard Presidio entities
        "EMAIL_ADDRESS", "PHONE_NUMBER", "CREDIT_CARD", "US_SSN",
        "IBAN_CODE", "IP_ADDRESS", "MEDICAL_LICENSE",
        "US_BANK_NUMBER", "US_DRIVER_LICENSE", "US_ITIN", "US_PASSPORT",
        "UK_NHS", "UK_NINO", "NRP", "PERSON", "URL",
        "CRYPTO", "DATE_TIME",  # Added for consistency with text redaction
        # Custom entities from our recognizers
        "ADDRESS", "CREDIT_CARD_LAST4", "US_EIN",
        "LOCATION", "RECEIPT_NUMBER", "DATE",  # Re-added per request
        *_NEW_DEFAULT_ENTITIES,
    ]


# Default types that released web and mobile apps do not know yet.
_NEW_DEFAULT_ENTITIES = ("MAC_ADDRESS", "NATIONAL_ID", "VEHICLE_PLATE", "USERNAME", "SECRET")


def add_new_default_entities(entities: List[str]) -> List[str]:
    """The apps send the default types of their own version by name. A list that holds every
    older default type and no newer one stands for the default set, so it also gets the types added
    since. A list with some of the newer ones comes from an app whose user turned the others off."""
    older = set(get_aggressive_entities()) - set(_NEW_DEFAULT_ENTITIES)
    if older <= set(entities) and not set(_NEW_DEFAULT_ENTITIES) & set(entities):
        return list(dict.fromkeys([*entities, *_NEW_DEFAULT_ENTITIES]))
    return entities


def get_supported_entities() -> List[str]:
    """Every type a caller can name: the default set, then the types that only run on request."""
    return [
        *get_aggressive_entities(),
        "ORGANIZATION", "ES_NIF", "ES_NIE", "IT_FISCAL_CODE", "IT_DRIVER_LICENSE", "IT_VAT_CODE",
        "IT_PASSPORT", "IT_IDENTITY_CARD", "PL_PESEL", "SG_NRIC_FIN", "SG_UEN", "AU_ABN", "AU_ACN",
        "AU_TFN", "AU_MEDICARE", "IN_PAN", "IN_AADHAAR", "IN_VEHICLE_REGISTRATION", "IN_VOTER",
        "IN_PASSPORT", "FI_PERSONAL_IDENTITY_CODE",
    ]
