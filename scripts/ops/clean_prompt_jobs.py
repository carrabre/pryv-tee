#!/usr/bin/env python3
"""List, and with --apply delete, old prompt job records that hold an answer in plaintext.

The job record of a prompt in a plaintext chat used to keep the full answer for good, even after the
chat was deleted. New records do not. Nothing runs this automatically, and without --apply it only counts.

    python scripts/ops/clean_prompt_jobs.py
    python scripts/ops/clean_prompt_jobs.py --older-than-days 30 --apply

It needs PNT_JWT and PNT_GATEWAY_HOST. It reads the prompt_jobs storage group and nothing else. A chat
that could not be saved at the time has its answer only in the job record, so keep the age well above
the minutes a client needs to fetch an answer. Each record is deleted as soon as it is read, so stopping
it halfway and running it again is safe. The storage provider limits the requests a minute, for the
service too: when it refuses one, the script waits a minute.
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import flask

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pinata

GROUP = "PNT_PROMPT_JOBS_GROUP_ID"
PLAINTEXT_FIELDS = ("assistantMessage", "outputText", "outputPreview")


def _patiently(action, record: dict):
    for _attempt in range(3):
        try:
            return action(record)
        except pinata.StorageEpochError:
            print("Storage refused a request. Trying again in a minute.", file=sys.stderr)
            time.sleep(60)
    return action(record)


def _delete(record: dict) -> None:
    if not pinata._delete_storage_objects([record]):
        raise pinata._storage_unavailable()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--older-than-days", type=int, default=30)
    parser.add_argument("--apply", action="store_true", help="delete the records instead of only counting them")
    args = parser.parse_args(argv)
    if args.older_than_days < 1:
        parser.error("--older-than-days must be at least 1")
    before = datetime.now(timezone.utc) - timedelta(days=args.older_than_days)

    app = flask.Flask("clean_prompt_jobs")
    with app.app_context():
        names = pinata.PINATA_GROUP_SPECS[GROUP]
        names = [names] if isinstance(names, str) else names
        groups = [group["id"] for group in pinata._list_pinata_groups() or [] if group["name"] in names]
        if not groups:
            print(f"No storage group named {' or '.join(names)}.", file=sys.stderr)
            return 1
        app.config[GROUP] = groups[0]
        records = pinata._list_storage_files(GROUP, {})
        old = [
            record for record in records
            if pinata._may_hold_plaintext(record) and datetime.fromisoformat(record["created_at"]) < before
        ]
        found, failed, users = 0, 0, set()
        for record in reversed(old):  # the older version of a job first
            try:
                content = _patiently(pinata._load_json_object, record)
                if any(content.get(key) for key in PLAINTEXT_FIELDS):
                    if args.apply:
                        _patiently(_delete, record)
                    found += 1
                    users.add(pinata._keyvalues_of(record).get("user_id"))
            except pinata.StorageEpochError:
                failed += 1
        print(f"{len(records)} job records, {len(old)} older than {args.older_than_days} days and not marked encrypted, "
              f"{found} of these with a plaintext answer, of {len(users)} accounts.")
        if args.apply:
            print(f"Deleted {found} records.")
        else:
            print("Nothing was deleted. Run again with --apply to delete them.")
        if failed:
            print(f"{failed} more records could not be read or deleted. Run it again.", file=sys.stderr)
        return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
