"""Writes the names from Wikidata (public domain, CC0) into public_names.txt, below those that were added by hand.

    python scripts/dev/public_names.py        about 15 minutes, a second run less

A name gets in if it is known and hardly any private person has it:
- people with an article in at least 25 Wikipedias (15 if they are from Japan or South Korea). Athletes need 60, because
  Wikipedias in many languages have articles about footballers that few people know;
- shops, companies and brands, characters, bands and mythical figures with 12, and books, films, games and songs with 25.
Wikidata also has millions of people that few have heard of. If several of them share the name, private people do too:
102 are called Thomas Müller, 1 is called Taylor Swift. Of the names with one word only those of things count, and only
if the word is neither a first name nor a family name of many people."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import hashlib
from http.client import HTTPException
import json
from pathlib import Path
import re
import sys
import tempfile
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from public_names import _key  # noqa: E402

LIST = ROOT / "public_names.txt"
LANGUAGES = ("en", "mul", "de", "fr", "es", "it", "pt", "nl", "sv", "pl", "ja", "ko")
EAST = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")
COMPANIES = (  # shops, trademarks, makers of cars and clothes, airlines, banks, software, websites, medicines
    "Q4830453 Q6881511 Q783794 Q891723 Q431289 Q507619 Q18043413 Q180846 Q18509232 Q18534542 Q167270 Q3661311 Q17412622 Q786820 "
    "Q46970 Q22687 Q7397 Q35127 Q620615 Q3220391 Q12140 Q28885102 Q4611891 Q1331793 Q1480166 Q2221906 Q1616075 Q188509 Q210167 "
    "Q1762059 Q1107679 Q17127659 Q936518 Q2424752")
CHARACTERS = (  # of books, films, games and comics, gods, bands
    "Q15632617 Q95074 Q15773347 Q3658341 Q15773317 Q1114461 Q80447738 Q87576284 Q22988604 Q22989102 Q20643955 Q1569167 Q188784 "
    "Q215380 Q2088357 Q641066 Q5741069 Q216337 Q56816954 Q28020127 Q178885 Q205985 Q1307329 Q63998451 Q17624054 Q30017383")
WORKS = (  # books, novels, films, series, games, songs, albums, paintings, operas, plays, fairy tales, poems
    "Q7725634 Q571 Q8261 Q47461344 Q11424 Q5398426 Q7889 Q7366 Q482994 Q134556 Q3305213 Q1344 Q699 Q25379 Q25372 Q1667921 Q277759 "
    "Q1004 Q21191270 Q24856 Q202866 Q63952888 Q21198342 Q581714 Q149537 Q49084 Q1318295 Q35760 Q8274")
# For somebody with at least this many articles: how many people in Wikidata may have the name, and how ordinary its two
# words may be together (people here with the first name, times those with the family name). "Lucía Pérez" is more
# common among private people than Wikidata knows.
SHARED = ((180, 12, 1_000_000), (90, 6, 5_000), (60, 4, 1_000), (40, 2, 250), (0, 1, 250))


def query(sparql: str) -> list[dict[str, str]]:
    """An answer of the Wikidata query service. It stops after a minute, so a second run goes on with what the first one has."""
    kept = Path(tempfile.gettempdir()) / "public-names" / hashlib.sha256(sparql.encode()).hexdigest()
    if kept.exists():
        return json.loads(kept.read_text("utf-8"))
    request = urllib.request.Request(
        "https://query.wikidata.org/sparql", data=urllib.parse.urlencode({"query": sparql, "format": "json"}).encode(),
        headers={"User-Agent": "public-names/1.0 (list for an open-source text filter)"})
    for attempt in range(6):
        try:
            with urllib.request.urlopen(request, timeout=90) as response:
                rows = [{key: cell["value"] for key, cell in row.items()} for row in json.load(response)["results"]["bindings"]]
            kept.parent.mkdir(exist_ok=True)
            kept.write_text(json.dumps(rows, ensure_ascii=False), "utf-8")
            return rows
        except (urllib.error.URLError, HTTPException, TimeoutError, json.JSONDecodeError) as error:
            print("again:", error, file=sys.stderr)
            time.sleep(10 * (attempt + 1))
    raise SystemExit(f"Wikidata does not answer: {sparql[:200]}")


def ask_all(queries: list[str]):
    with ThreadPoolExecutor(3) as pool:
        for number, rows in enumerate(pool.map(query, queries), 1):
            print(f"\r{number} of {len(queries)}", end="", file=sys.stderr)
            yield rows
    print(file=sys.stderr)


def labels(kinds: list[tuple[str, range]]) -> dict[str, dict]:
    """The names, by language, and the number of articles of everything that a kind describes."""
    languages, found = " ".join(f'"{language}"' for language in LANGUAGES).replace(" ", ","), {}
    # Many of them have few articles, so those are asked for one number at a time.
    ranges = [[n] for n in range(9, 40)] + [list(range(n, n + 20)) for n in range(40, 100, 20)] + [list(range(n, n + 50)) for n in range(100, 400, 50)]
    queries = [
        f"SELECT ?item ?n ?label (LANG(?label) AS ?language) WHERE {{ VALUES ?n {{ {' '.join(map(str, wanted))} }} "
        f"?item wikibase:sitelinks ?n . {kind} ?item rdfs:label ?label . FILTER(LANG(?label) IN ({languages})) }}"
        for kind, limits in kinds for numbers in ranges if (wanted := [n for n in numbers if n in limits])
    ]
    for rows in ask_all(queries):
        for row in rows:
            entry = found.setdefault(row["item"], {"articles": int(row["n"]), "names": {}})
            entry["names"][row["language"]] = re.sub(r"\s*\(.*?\)", "", row["label"]).strip()
    return found


def counts(names: set[str], pattern: str, languages=("en", "mul")) -> dict[str, int]:
    """How many ?item with one of these names (as ?label) fit the pattern."""
    ordered, found = sorted(names), {}
    texts = [" ".join(f"{json.dumps(name, ensure_ascii=False)}@{language}" for name in ordered[i:i + 400] for language in languages)
             for i in range(0, len(ordered), 400)]
    for rows in ask_all([f"SELECT ?label (COUNT(DISTINCT ?item) AS ?n) WHERE {{ VALUES ?label {{ {text} }} {pattern} }} GROUP BY ?label" for text in texts]):
        for row in rows:
            found[row["label"]] = max(found.get(row["label"], 0), int(row["n"]))
    return found


def kinds_of(kinds: str, least: int) -> dict[str, dict]:
    kinds = kinds.split()
    groups = [" ".join(f"wd:{kind}" for kind in kinds[i:i + 6]) for i in range(0, len(kinds), 6)]
    return labels([(f"VALUES ?kind {{ {group} }} ?item wdt:P31 ?kind .", range(least, 400)) for group in groups])


def bare(name: str) -> str:
    """The word without accents and marks: "Emma." is a film, and still somebody's name."""
    return "".join(char for char in unicodedata.normalize("NFKD", name) if char.isalnum()).casefold()


def main_name(names: dict[str, str]) -> str:
    return next(names[language] for language in LANGUAGES if language in names)


def main() -> None:
    human = "?item wdt:P31 wd:Q5 ."
    eastern = labels([(f"{human} ?item wdt:P27 wd:{country} .", range(15, 400)) for country in ("Q17", "Q884")])
    people = labels([(human, range(25, 400))]) | eastern
    athletes = {row["item"] for rows in ask_all([
        f"SELECT DISTINCT ?item WHERE {{ ?item wikibase:sitelinks {n} ; wdt:P641 ?sport ; wdt:P31 wd:Q5 . }}" for n in range(15, 60)
    ]) for row in rows}
    given, family = Counter(), Counter()
    for entry in people.values():
        words = main_name(entry["names"]).split()
        if len(words) > 1:
            given[bare(words[0])] += 1
            family[bare(words[-1])] += 1
    people = {item: entry for item, entry in people.items() if item not in athletes}
    companies = kinds_of(COMPANIES, 12)
    things = kinds_of(WORKS, 25) | kinds_of(CHARACTERS, 12) | companies
    print(len(people), "people,", len(things), "things", file=sys.stderr)

    everything = things | people
    western = {name for entry in everything.values() for name in entry["names"].values() if " " in name and not EAST.search(name)}
    shared = counts(western, "?item rdfs:label ?label; wdt:P31 wd:Q5 .")
    for language in ("ja", "ko"):
        own = {name for item in eastern if item in people and (name := people[item]["names"].get(language))}
        shared |= counts(own, "?item rdfs:label ?label; wdt:P31 wd:Q5 .", (language,))
    words = {name for item, entry in things.items() if item not in people for name in entry["names"].values() if " " not in name}
    words |= {word.capitalize() for word in words}  # "EMMA" is a company, and still somebody's name
    first_names = counts(words, "VALUES ?kind { wd:Q202444 wd:Q12308941 wd:Q11879590 wd:Q3409032 } ?item rdfs:label ?label; wdt:P31 ?kind .",
                         ("en", "mul", "de", "fr", "es", "it", "pt"))
    families = counts(words, "?family rdfs:label ?label; wdt:P31 wd:Q101352 . ?item wdt:P734 ?family .")

    taken = {bare(name) for name in first_names}
    taken |= {bare(name.split()[0]) for entry in people.values() for name in entry["names"].values()}

    chosen_people, chosen_things = set(), set()
    for item, entry in everything.items():
        articles, is_person = entry["articles"], item in people
        allowed, ordinary = next((most, limit) for least, most, limit in SHARED if articles >= least)
        if shared.get(main_name(entry["names"]), 0) > allowed:
            continue
        for name in entry["names"].values():
            if len(name) < 3 or shared.get(name, 0) > allowed or len(name.split()) > 5 or not re.search(r"[^\W\d_]{2}", name):
                continue
            if EAST.search(name):
                # Japanese and Korean also spell every foreign name. Those of the best known people are enough.
                wanted = item in companies or is_person and (item in eastern or articles >= 60)
            elif " " in name or "-" in name:
                parts = name.split()
                bearers = family[bare(parts[-1])]
                wanted = len(parts) != 2 or bearers < 5 or given[bare(parts[0])] * bearers <= ordinary
            else:
                wanted = not is_person and bare(name) not in taken and not any(
                    families.get(word, 0) > 100 for word in (name, name.capitalize()))
            if wanted:
                (chosen_people if is_person else chosen_things).add(name)
    people, others = ({_key(name) for name in names} for names in (chosen_people, chosen_things))
    by_hand = LIST.read_text("utf-8").partition("# From Wikidata")[0]
    LIST.write_text("\n".join([
        f"{by_hand}# From Wikidata (CC0), as public_names.py compares them: people", *sorted(people),
        "# From Wikidata (CC0): works, characters, bands, companies", *sorted(others - people), ""]), "utf-8")
    print(len(people), "names of people,", len(others - people), "others", file=sys.stderr)


if __name__ == "__main__":
    main()
