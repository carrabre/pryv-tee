"""Names that are no secret: people known all over the world, their works, shops and brands.

Hiding them protects nobody, and "What are the best <PERSON_1> songs?" has no useful answer.
public_names.txt lists them; scripts/dev/public_names.py writes most of it from Wikidata."""
from collections import Counter
from functools import lru_cache
from itertools import chain
from pathlib import Path
import unicodedata

import regex

# What a detector can take such a name for. Never a password, even if it is "Einstein".
_TYPES = frozenset({"PERSON", "ADDRESS", "LOCATION", "NRP", "ORGANIZATION"})
_WORD = regex.compile(r"[\p{L}\p{M}\p{N}]+")
_INSIDE_A_NAME = regex.compile(r"[\h.'’&-]{1,3}")
_LONGEST = 8
# Words that a hit may have beside a name: "Dr. Martin Luther King Jr.", "im Stil von Rilke"
_BESIDE = frozenset(
    "dr doctor prof professor mr mrs ms sir st saint san king queen jr sr ii iii s and und et y e i en och of the von van de der die das "
    "stil style estilo stile styl stijl president präsident presidente président kanzler kanzlerin".split()
)
_NOT_FIRST_NAMES = _BESIDE | frozenset("del della dos des ibn bin abu will may art".split())
_CJK = regex.compile(r"[\p{Han}\p{Hiragana}\p{Katakana}\p{Hangul}]")
_PARTICLE = regex.compile(r"\p{Hiragana}{1,3}|은|는|이|가|을|를|의|에|와|과|도|로|에서|에게|한테|처럼|보다|이랑|랑")
# "Penny Lane" is a song, and also where people live.
_STREET = regex.compile(
    r"\b(?:street|road|lane|drive|avenue|boulevard|court|place|square|rue|via|viale|piazza|calle|avenida|plaza|rua|praça|ulica|aleja)\b"
    r"|(?:stra(?:ß|ss)e|weg|platz|allee|straat|laan|gatan|vägen)\b", regex.I)
# "Claude" is also a first name, except beside another assistant.
_ASSISTANT = regex.compile(r"\b(?:chatgpt|gpt|openai|anthropic|gemini|grok|copilot|mistral|deepseek)\b", regex.I)
# "GPT-6.2 Sol", "ChatGPT Plus", "Claude Fable 5.2": anywhere else, Sol, Luna and Claude are first names.
_AI_MODEL = regex.compile(
    r"\b(?:GPT[ -]?\d+(?:\.\d+)?|ChatGPT|Claude|Gemini|Grok)"
    r"(?:[ -](?:\d+(?:\.\d+)?|Sol|Luna|Astra|Terra|Plus|Pro|Go|Max|Ultra|Business|Team|Free|Code|Opus|Sonnet|Haiku|Fable"
    r"|Flash|Lite|Helium|Neon|Carbon|Hydrogen|Nano|Mini|Instant|Thinking))+(?!\p{Latin})", regex.I)
# The assistants as they are written in Japanese, Korean and Chinese, but not Claude Monet.
_ASSISTANT_ABROAD = regex.compile(
    r"グロック|ジェミニ|クロード(?![・･=＝])|チャッピー|チャットGPT|그록|제미나이|클로드|챗(?:지피티|GPT)|克[勞劳]德", regex.I)


def _plain(word: str) -> str:
    return "".join(char for char in unicodedata.normalize("NFKD", word) if not unicodedata.combining(char)).casefold()


def _key(text: str) -> str:
    return " ".join(map(_plain, _WORD.findall(text)))


@lru_cache(maxsize=1)
def _names() -> tuple[frozenset[str], frozenset[str]]:
    """The names as _key() writes them, and the first names among those of people. The long parts of the file are
    written that way already: to normalize them here takes a second, and minutes while other threads compute."""
    by_hand, people, others = (Path(__file__).parent / "public_names.txt").read_text("utf-8").split("# From Wikidata")
    people = people.splitlines()[1:]
    names = {_key(line) for line in by_hand.splitlines() if line and not line.startswith("#")}
    names.update(people, others.splitlines()[1:])
    first = Counter(name.partition(" ")[0] for name in people if " " in name)
    return frozenset(names), frozenset(word for word, count in first.items() if count >= 10 and len(word) > 2) - _NOT_FIRST_NAMES


def _spans(text: str):
    """Where the text has a name from the list, the longest one first: also "Goethes" and "Adama Mickiewicza"."""
    names, first_names = _names()
    words = [(*match.span(), _plain(match[0])) for match in _WORD.finditer(text)]
    has_assistant = _ASSISTANT.search(text)
    i = 0
    while i < len(words):
        parts, found = [], 0
        for n, (start, _, word) in enumerate(words[i:i + _LONGEST], 1):
            if n > 1 and not _INSIDE_A_NAME.fullmatch(text, words[i + n - 2][1], start):
                break
            parts.append(word)
            name = " ".join(parts)
            if (name in names or name.removesuffix("s") in names
                    or all(part.endswith("a") for part in parts) and " ".join(part[:-1] for part in parts) in names):
                found = n
        if found == 1 and i and words[i - 1][2] in first_names and _INSIDE_A_NAME.fullmatch(text, words[i - 1][1], words[i][0]):
            found = 0  # "Maria Schiller" is not the poet
        if not found and has_assistant and words[i][2] == "claude":
            found = 1
        if found:
            yield words[i][0], words[i + found - 1][1]
        i += found or 1


def _is_listed_without_spaces(text: str, start: int, end: int) -> bool:
    """Japanese, Chinese and Korean: a name that starts where the hit does, perhaps with a particle after it."""
    if not _CJK.match(text, start):
        return False
    names = _names()[0]
    for stop in range(min(len(text), start + 24), start + 1, -1):
        if _key(text[start:stop]) in names:
            return stop >= end or bool(_PARTICLE.fullmatch(text, stop, end))
    return False


def is_first_name(word: str) -> bool:
    return _plain(word) in _names()[1]


def without_public_names(text: str, hits: list, introduced) -> list:
    """The hits, without those that are only names from the list. In a range of introduced(text) such a name is
    somebody's own: "My name is Elon Musk"."""
    if not any(hit.entity_type in _TYPES for hit in hits):
        return hits
    own, public = bytearray(len(text)), bytearray(len(text))
    for start, end in introduced(text):
        own[start:end] = b"\1" * (end - start)
    models = []
    for match in chain(_AI_MODEL.finditer(text), _ASSISTANT_ABROAD.finditer(text)):
        particle = _PARTICLE.match(text, match.end())  # "Sol과"
        models.append((match.start(), particle.end() if particle else match.end()))
    for start, end in (*_spans(text), *models):
        if own.find(1, start, end) < 0:
            public[start:end] = b"\1" * (end - start)

    def is_public(hit) -> bool:
        if own.find(1, hit.start, hit.end) >= 0:
            return False
        if hit.entity_type in ("ADDRESS", "LOCATION") and _STREET.search(text, hit.start, hit.end):
            return False
        words = [(match, public.find(0, match.start(), match.end()) < 0) for match in _WORD.finditer(text, hit.start, hit.end)]
        return any(listed for _, listed in words) and all(listed or _plain(match[0]) in _BESIDE for match, listed in words) or (
            _is_listed_without_spaces(text, hit.start, hit.end))

    return [hit for hit in hits if hit.entity_type not in _TYPES or not is_public(hit)]
