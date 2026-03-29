#!/usr/bin/env python3

import argparse
import json
import os
import urllib.parse
import urllib.request

PNT_BASE_URL = "https://api.pinata.cloud/v3"
PNT_NETWORK = "private"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Reset Apple IAP state for one Pryv user while preserving the stable "
            "appAccountToken by default."
        )
    )
    parser.add_argument("--user-id", required=True, help="Hashed Pryv user ID")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Inspect matching Apple state without deleting anything",
    )
    parser.add_argument(
        "--keep-apple-events",
        action="store_true",
        help="Do not delete matching Apple IAP event records",
    )
    parser.add_argument(
        "--clear-app-account-token",
        action="store_true",
        help="Reserved for a full user-record rewrite; not supported by this script yet",
    )
    return parser


def _request_json(
    jwt: str,
    url: str,
    *,
    method: str = "GET",
    payload: dict | None = None,
) -> dict:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {jwt}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def _load_group_map(jwt: str) -> dict[str, str]:
    payload = _request_json(jwt, f"{PNT_BASE_URL}/groups/{PNT_NETWORK}")
    groups = payload.get("data", {}).get("groups", [])
    return {
        group.get("name"): group.get("id")
        for group in groups
        if isinstance(group, dict) and group.get("name") and group.get("id")
    }


def _list_files(jwt: str, group_id: str, **keyvalues: str | None) -> list[dict]:
    params = {
        "group": group_id,
        "order": "DESC",
        "limit": 999,
    }
    for key, value in keyvalues.items():
        if value:
            params[f"keyvalues[{key}]"] = value
    query = urllib.parse.urlencode(params)
    payload = _request_json(jwt, f"{PNT_BASE_URL}/files/{PNT_NETWORK}?{query}")
    files = payload.get("data", {}).get("files", [])
    return files if isinstance(files, list) else []


def _delete_file(jwt: str, file_id: str) -> None:
    _request_json(jwt, f"{PNT_BASE_URL}/files/{PNT_NETWORK}/{file_id}", method="DELETE")


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    jwt = os.environ.get("PNT_JWT", "").strip()
    if not jwt:
        raise SystemExit("PNT_JWT must be set in the environment before running this script.")
    if args.clear_app_account_token:
        raise SystemExit(
            "--clear-app-account-token is not supported by this direct Pinata reset script yet."
        )

    group_map = _load_group_map(jwt)
    subscription_group_id = group_map.get("user_subscriptions")
    users_group_id = group_map.get("users")
    events_group_id = group_map.get("apple_iap_events")
    if not subscription_group_id or not users_group_id or not events_group_id:
        raise SystemExit("Required Pinata groups are missing from the current environment.")

    subscription_files_before = _list_files(
        jwt, subscription_group_id, user_id=args.user_id
    )
    user_files = _list_files(jwt, users_group_id, user_id=args.user_id)
    stable_token_before = (
        ((user_files[0].get("keyvalues") if user_files else {}) or {}).get(
            "apple_app_account_token"
        )
    )

    event_matches: list[dict] = _list_files(jwt, events_group_id, user_id=args.user_id)
    if stable_token_before:
        event_matches.extend(
            _list_files(jwt, events_group_id, app_account_token=stable_token_before)
        )

    seen_event_ids: set[str] = set()
    deduped_event_files: list[dict] = []
    for file in event_matches:
        file_id = file.get("id")
        if not isinstance(file_id, str) or not file_id or file_id in seen_event_ids:
            continue
        seen_event_ids.add(file_id)
        deduped_event_files.append(file)

    deleted_subscription_file_ids: list[str] = []
    deleted_event_file_ids: list[str] = []

    if not args.dry_run:
        for file in subscription_files_before:
            file_id = file.get("id")
            if not isinstance(file_id, str) or not file_id:
                continue
            _delete_file(jwt, file_id)
            deleted_subscription_file_ids.append(file_id)

        if not args.keep_apple_events:
            for file in deduped_event_files:
                file_id = file.get("id")
                if not isinstance(file_id, str) or not file_id:
                    continue
                _delete_file(jwt, file_id)
                deleted_event_file_ids.append(file_id)

    subscription_files_after = _list_files(
        jwt, subscription_group_id, user_id=args.user_id
    )
    summary = {
        "userId": args.user_id,
        "dryRun": args.dry_run,
        "hadSubscriptionRecord": bool(subscription_files_before),
        "subscriptionFileIdsBefore": [
            file.get("id") for file in subscription_files_before if file.get("id")
        ],
        "stableAppAccountToken": stable_token_before,
        "appleEventFileIdsBefore": [
            file.get("id") for file in deduped_event_files if file.get("id")
        ],
        "deletedSubscriptionFileIds": deleted_subscription_file_ids,
        "deletedAppleEventFileIds": deleted_event_file_ids,
        "hasSubscriptionRecordAfter": bool(subscription_files_after),
        "remainingSubscriptionFileIds": [
            file.get("id") for file in subscription_files_after if file.get("id")
        ],
        "stableAppAccountTokenAfter": stable_token_before,
    }
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
