"""A few answers for accounts without a plan, so that people can try the chat before they pay for it.

Off unless PRYV_FREE_ANSWERS is set. An account gets that many answers in 30 days, and all accounts
together get PRYV_FREE_ANSWERS_A_DAY, because anybody can make new accounts. An answer ends when it has
cost MAX_USD, so a day costs at most PRYV_FREE_ANSWERS_A_DAY * MAX_USD, plus what the last word costs.
"""

from __future__ import annotations

import contextlib
import os
import sqlite3
import time

from utils import ensure_private_db_file
from wallet_auth import auth_state_directory

# Enough for about 700 words from GPT 6.2 Sol. The other two cost less.
MAX_USD = 0.01
MODELS = ("gpt-6.2-sol", "gpt-6-luna", "grok-4.3")
_DAY_MS = 24 * 60 * 60 * 1000
_PERIOD_DAYS = 30


def _setting(name: str) -> int:
    try:
        return max(0, int(os.environ.get(name) or 0))
    except ValueError:
        return 0


@contextlib.contextmanager
def _claims():
    """The claims of the last 30 days, shared by all workers. They live as long as this instance."""
    path = auth_state_directory() / "free-answers.sqlite3"
    ensure_private_db_file(path)
    connection = sqlite3.connect(path, timeout=5.0, isolation_level=None)
    try:
        connection.execute("CREATE TABLE IF NOT EXISTS claims (day INTEGER NOT NULL, account TEXT NOT NULL)")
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


def _used(connection: sqlite3.Connection, account: str, user: dict) -> int:
    """Claims are gone after a restart, and the account's own record is written only after an answer."""
    (claimed,) = connection.execute(
        "SELECT COUNT(*) FROM claims WHERE account = ? AND day > ?", (account, _today() - _PERIOD_DAYS)
    ).fetchone()
    booked = 0
    if time.time() * 1000 - (user.get("period_begin_time") or 0) <= _PERIOD_DAYS * _DAY_MS:
        booked = sum(int(count or 0) for count in (user.get("requests_by_model") or {}).values())
    return max(claimed, booked)


def offered() -> bool:
    return bool(_setting("PRYV_FREE_ANSWERS") and _setting("PRYV_FREE_ANSWERS_A_DAY"))


def left(account: str, user: dict) -> int:
    """How many answers an account without a plan can still get now."""
    allowed, a_day = _setting("PRYV_FREE_ANSWERS"), _setting("PRYV_FREE_ANSWERS_A_DAY")
    if not offered():
        return 0
    try:
        with _claims() as connection:
            (today,) = connection.execute("SELECT COUNT(*) FROM claims WHERE day = ?", (_today(),)).fetchone()
            return max(0, min(allowed - _used(connection, account, user), a_day - today))
    except (OSError, sqlite3.Error):
        return 0


def claim(account: str, user: dict) -> bool:
    """Take one of them, before anything is sent. Two requests at once cannot take the same one."""
    allowed, a_day = _setting("PRYV_FREE_ANSWERS"), _setting("PRYV_FREE_ANSWERS_A_DAY")
    if not offered():
        return False
    try:
        with _claims() as connection:
            connection.execute("DELETE FROM claims WHERE day <= ?", (_today() - _PERIOD_DAYS,))
            (today,) = connection.execute("SELECT COUNT(*) FROM claims WHERE day = ?", (_today(),)).fetchone()
            if today >= a_day or _used(connection, account, user) >= allowed:
                return False
            connection.execute("INSERT INTO claims VALUES (?, ?)", (_today(), account))
            return True
    except (OSError, sqlite3.Error):
        return False


def give_back(account: str) -> None:
    """The answer failed. It still counts for the day, as it may have cost something."""
    with contextlib.suppress(OSError, sqlite3.Error), _claims() as connection:
        connection.execute(
            "UPDATE claims SET account = '' WHERE rowid = (SELECT MAX(rowid) FROM claims WHERE account = ?)", (account,)
        )


def refusal(request: dict, model_id: str, reasoning: dict | None) -> str | None:
    """Why a request cannot be a free answer, for the person who sent it."""
    if model_id not in MODELS:
        return "This model needs a plan. Free answers come from GPT 6.2 Sol, GPT 6 Luna and Grok 4.3."
    if request.get("tools"):
        return "Web search needs a plan. Turn it off to use a free answer."
    if any(request.get(kind) for kind in ("images", "pdfs", "csvs", "urls", "attachment_ids")):
        return "Files and links need a plan. Free answers are for text."
    if (reasoning or {}).get("effort") not in (None, "none", "minimal", "low"):
        return "Longer thinking needs a plan. Set it to Low to use a free answer."
    return None
