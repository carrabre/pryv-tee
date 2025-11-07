import os
import sys
import json
from pathlib import Path
from typing import Dict, List

# Add parent directory to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from dotenv import load_dotenv
from flask import Flask, current_app

# Pinata symbols are imported lazily in main() after env vars are ensured


def dedupe_user_files() -> dict:
    """
    Delete duplicate user files in the Pinata users group, keeping the most recent
    file per user_id (based on DESC ordering from Pinata API).

    Returns a summary dict with counts of affected users and files deleted.
    """
    try:
        res = pinata_httpx.get(
            f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
            params={
                "limit": 999,
                "group": current_app.config["PNT_USERS"],
                "order": "DESC",
            },
        )
        res.raise_for_status()
        files = res.json().get("data", {}).get("files", [])
    except Exception as e:
        return {"error": f"Failed to list user files: {e}"}

    by_user: Dict[str, List[dict]] = {}
    for f in files:
        kv = f.get("keyvalues") or {}
        uid = kv.get("user_id")
        if not isinstance(uid, str) or not uid:
            # Skip files without a user_id keyvalue
            continue
        by_user.setdefault(uid, []).append(f)

    deleted_files = 0
    affected_users = 0

    # Files are already in DESC order; keep the first for each user, delete the rest
    for uid, user_files in by_user.items():
        if len(user_files) <= 1:
            continue
        affected_users += 1
        # Keep the first (most recent), delete the rest
        for f in user_files[1:]:
            try:
                file_id = f.get("id")
                if not file_id:
                    continue
                del_res = pinata_httpx.delete(
                    f"{PNT_BASE_URL}/files/{PNT_NETWORK}/{file_id}"
                )
                # Don't raise; count as deleted if request went through
                if del_res is not None:
                    deleted_files += 1
            except Exception:
                # Continue best-effort
                pass

    return {
        "users_with_duplicates": affected_users,
        "duplicate_files_deleted": deleted_files,
    }


def main():
    # Load .env if present
    load_dotenv()

    # Provide dummy AI keys to satisfy import-time requirements in modules that expect them
    if not os.environ.get("OPENAI_API_KEY"):
        os.environ["OPENAI_API_KEY"] = "DUMMY"
    if not os.environ.get("XAI_API_KEY"):
        os.environ["XAI_API_KEY"] = "DUMMY"

    # Ensure required Pinata env vars exist BEFORE importing pinata
    missing = [k for k in ["PNT_GATEWAY_HOST", "PNT_JWT"] if not os.environ.get(k)]
    if missing:
        print(json.dumps({"error": f"Missing required env vars: {', '.join(missing)}"}, indent=2))
        return 2

    # Lazy import after envs are set
    from pinata import (
        purge_all_user_subscriptions,
        pinata_httpx as _pinata_httpx,
        ensure_pinata_groups_initialized,
        PNT_BASE_URL as _PNT_BASE_URL,
        PNT_NETWORK as _PNT_NETWORK,
    )

    # Expose required pinata symbols as globals for helper function
    global pinata_httpx, PNT_BASE_URL, PNT_NETWORK
    pinata_httpx = _pinata_httpx
    PNT_BASE_URL = _PNT_BASE_URL
    PNT_NETWORK = _PNT_NETWORK

    app = Flask(__name__)
    with app.app_context():
        ensure_pinata_groups_initialized()

        # 1) Purge all subscription records
        sub_summary = purge_all_user_subscriptions()

        # 2) Dedupe user files (accounts)
        dup_summary = dedupe_user_files()

        summary = {
            "subscriptions": sub_summary,
            "duplicates": dup_summary,
        }
        print(json.dumps(summary, indent=2))

    return 0


if __name__ == "__main__":
    sys.exit(main()) 