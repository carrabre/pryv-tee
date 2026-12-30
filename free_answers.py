"""Answers for accounts without a plan, so that people can use the chat before they pay for it.

There are four offers. Each is off unless its settings are there:
- TRIAL, a few answers from better models: PRYV_FREE_ANSWERS per account in 30 days.
- ASTRA, answers from the largest model: PRYV_FREE_ASTRA_ANSWERS per account in 30 days.
- OLDER, answers from the models that ChatGPT has dropped: PRYV_FREE_OLDER_ANSWERS per account in 30 days.
- DAILY, answers from the small model: PRYV_FREE_LUNA_ANSWERS per account and day.

All accounts together get ..._A_DAY of each, because anybody can make new accounts. An answer ends when
it has cost max_usd, so a day costs at most ..._A_DAY * max_usd, plus the earlier messages
(MAX_CONTEXT_CHARACTERS) and what the last word costs.
"""

from __future__ import annotations

import contextlib
import os
import sqlite3
import time
from typing import NamedTuple

from utils import ensure_private_db_file
from wallet_auth import auth_state_directory

_DAY_MS = 24 * 60 * 60 * 1000


def _setting(name: str) -> int:
    try:
        return max(0, int(os.environ.get(name) or 0))
    except ValueError:
        return 0


class Offer(NamedTuple):
    name: str
    models: tuple[str, ...]
    days: int
    max_usd: float
    setting: str

    @property
    def per_account(self) -> int:
        return _setting(self.setting)

    @property
    def a_day(self) -> int:
        return _setting(f"{self.setting}_A_DAY")


MAX_CHARACTERS = 4000  # of a message for a free answer, about a page and a half
# Of the earlier messages, which the model reads again: $0.05 at the price of GPT 5.6 Sol.
MAX_CONTEXT_CHARACTERS = 40_000
# Enough for about 700 words from GPT 6.2 Sol. Grok 4.3 costs less.
TRIAL = Offer("trial", ("gpt-6.2-sol", "grok-4.3"), 30, 0.01, "PRYV_FREE_ANSWERS")
# About 900 words, so that people can compare before they choose a plan.
ASTRA = Offer("astra", ("gpt-6.3-astra",), 30, 0.05, "PRYV_FREE_ASTRA_ANSWERS")
# About 900 words from GPT 5.6 Sol, less when it thinks. The others cost a third of that.
OLDER = Offer("older", ("gpt-5.6-sol", "gpt-5.1", "gpt-4.1", "gpt-4o-2024-11-20"), 30, 0.04, "PRYV_FREE_OLDER_ANSWERS")
# About 3,000 words. A usual answer costs $0.0003.
DAILY = Offer("daily", ("gpt-6-luna",), 1, 0.002, "PRYV_FREE_LUNA_ANSWERS")
OFFERS = (TRIAL, ASTRA, OLDER, DAILY)


def offer_of(model_id: str) -> Offer | None:
    return next((offer for offer in OFFERS if model_id in offer.models), None)


@contextlib.contextmanager
def _claims():
    """The claims of the last 30 days, shared by all workers. They live as long as this instance."""
    path = auth_state_directory() / "free-answers.sqlite3"
    ensure_private_db_file(path)
    connection = sqlite3.connect(path, timeout=5.0, isolation_level=None)
    try:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS claims (day INTEGER NOT NULL, offer TEXT NOT NULL, account TEXT NOT NULL)"
        )
        connection.execute("BEGIN IMMEDIATE")
        try:
            yield connection
        except BaseException:
            connection.execute("ROLLBACK")
            raise
        connection.execute("COMMIT")
    finally:
        connection.close()


def _today() -> int:
    return int(time.time() * 1000) // _DAY_MS


def _left(connection: sqlite3.Connection, offer: Offer, account: str, user: dict) -> int:
    (claimed,) = connection.execute(
        "SELECT COUNT(*) FROM claims WHERE account = ? AND offer = ? AND day > ?",
        (account, offer.name, _today() - offer.days),
    ).fetchone()
    (today,) = connection.execute(
        "SELECT COUNT(*) FROM claims WHERE day = ? AND offer = ?", (_today(), offer.name)
    ).fetchone()
    booked = 0
    # Claims are gone after a restart. The account's own record has the answers of the last 30 days.
    if offer is not DAILY and time.time() * 1000 - (user.get("period_begin_time") or 0) <= offer.days * _DAY_MS:
        booked = sum(int((user.get("requests_by_model") or {}).get(model) or 0) for model in offer.models)
    return max(0, min(offer.per_account - max(claimed, booked), offer.a_day - today))


def offered() -> bool:
    return any(offer.per_account and offer.a_day for offer in OFFERS)


def left(account: str, user: dict) -> dict[str, int]:
    """How many answers an account without a plan can still get now, as the app shows them."""
    try:
        with _claims() as connection:
            return {
                "freeAnswersLeft": _left(connection, TRIAL, account, user),
                "freeAstraLeft": _left(connection, ASTRA, account, user),
                "freeOlderLeft": _left(connection, OLDER, account, user),
                "freeDailyLeft": _left(connection, DAILY, account, user),
            }
    except (OSError, sqlite3.Error):
        return {"freeAnswersLeft": 0, "freeAstraLeft": 0, "freeOlderLeft": 0, "freeDailyLeft": 0}


def claim(offer: Offer, account: str, user: dict) -> bool:
    """Take one, before anything is sent. Two requests at once cannot take the same one."""
    try:
        with _claims() as connection:
            connection.execute("DELETE FROM claims WHERE day <= ?", (_today() - TRIAL.days,))
            if not _left(connection, offer, account, user):
                return False
            connection.execute("INSERT INTO claims VALUES (?, ?, ?)", (_today(), offer.name, account))
            return True
    except (OSError, sqlite3.Error):
        return False


def give_back(offer: Offer, account: str) -> None:
    """The answer failed. It still counts for the day, as it may have cost something."""
    with contextlib.suppress(OSError, sqlite3.Error), _claims() as connection:
        connection.execute(
            "UPDATE claims SET account = '' WHERE rowid ="
            " (SELECT MAX(rowid) FROM claims WHERE account = ? AND offer = ?)",
            (account, offer.name),
        )


def refusal(request: dict, model_id: str, reasoning: dict | None, remaining: dict[str, int]) -> str | None:
    """Why a request cannot be a free answer, for the person who sent it."""
    offer = offer_of(model_id)
    if offer is None or (offer in (ASTRA, OLDER) and not offer.per_account):
        return "This model needs a plan. Free answers come from GPT 6.2 Sol, Grok 4.3 and GPT 6 Luna."
    if request.get("tools"):
        return "Web search needs a plan. Turn it off to use a free answer."
    if any(request.get(kind) for kind in ("images", "pdfs", "csvs", "urls", "attachment_ids")):
        return "Files and links need a plan. Free answers are for text."
    if (reasoning or {}).get("effort") not in (None, "none", "minimal", "low"):
        return "Longer thinking needs a plan. Set it to Low to use a free answer."
    if len((request.get("message") or {}).get("content") or "") > MAX_CHARACTERS:
        return f"Messages of more than {MAX_CHARACTERS:,} characters need a plan. Shorten this one to use a free answer."
    context = request.get("context")
    if context and (not isinstance(context, str) or len(context) > MAX_CONTEXT_CHARACTERS):
        return "This conversation has become too long for a free answer. Start a new one, or choose a plan."
    if offer is TRIAL and not remaining["freeAnswersLeft"]:
        return "Your free answers from GPT 6.2 Sol and Grok 4.3 are used up. GPT 6 Luna still answers for free."
    if offer is ASTRA and not remaining["freeAstraLeft"]:
        return "There is no free answer from GPT 6.3 Astra left. A plan includes it."
    if offer is OLDER and not remaining["freeOlderLeft"]:
        return "There is no free answer from an older GPT model left. A plan includes them."
    if offer is DAILY and not remaining["freeDailyLeft"]:
        return "GPT 6 Luna has given all your free answers for today. GPT 6.2 Sol and Grok 4.3 still answer."
    return None
