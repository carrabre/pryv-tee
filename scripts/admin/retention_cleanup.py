import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from app import create_app
from pinata import (
    PNT_BASE_URL,
    PNT_CHAT_HISTORY_FILE_NAME,
    PNT_NETWORK,
    delete_chat,
    get_json_from_cid,
    pinata_httpx,
    replace_json,
    setup_pinata,
)
from utils import now


def _list_group_files(group_id: str) -> list[dict]:
    try:
        res = pinata_httpx.get(
            f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
            params={
                "limit": 999,
                "group": group_id,
                "order": "DESC",
            },
        )
        data = res.json().get("data", {})
        return data.get("files", [])
    except Exception:
        return []


def _coerce_ts(item: dict) -> int | None:
    for key in ("updated_at", "created_at"):
        val = item.get(key)
        if isinstance(val, int):
            return val
    return None


def enforce_chat_retention(*, retention_days: int, dry_run: bool) -> dict:
    setup_pinata()
    group_id = os.environ.get("PNT_CHAT_HISTORIES_GROUP_ID")
    if not group_id:
        return {"ok": False, "error": "Missing PNT_CHAT_HISTORIES_GROUP_ID"}

    cutoff_ms = now() - int(retention_days) * 24 * 60 * 60 * 1000
    files = _list_group_files(group_id)
    deleted_chats = 0
    updated_histories = 0
    for f in files:
        keyvalues = f.get("keyvalues") or {}
        user_id = keyvalues.get("user_id")
        if not isinstance(user_id, str) or not user_id:
            continue
        cid = f.get("cid")
        file_id = f.get("id")
        if not isinstance(cid, str) or not isinstance(file_id, str):
            continue
        history = get_json_from_cid(cid)
        if not isinstance(history, list):
            continue
        keep_items = []
        delete_ids: list[str] = []
        for item in history:
            if not isinstance(item, dict):
                continue
            ts = _coerce_ts(item)
            chat_id = item.get("id")
            if ts is None or not isinstance(chat_id, str):
                keep_items.append(item)
                continue
            if ts < cutoff_ms:
                delete_ids.append(chat_id)
            else:
                keep_items.append(item)
        if not delete_ids:
            continue
        if not dry_run:
            for chat_id in delete_ids:
                try:
                    delete_chat(user_id, chat_id)
                    deleted_chats += 1
                except Exception:
                    pass
            form_data = {
                "network": PNT_NETWORK,
                "group_id": group_id,
                "keyvalues": '{"user_id": "%s"}' % user_id,
                "name": PNT_CHAT_HISTORY_FILE_NAME,
            }
            replace_json(keep_items, form_data=form_data, old_file_id=file_id)
            updated_histories += 1

    return {
        "ok": True,
        "retention_days": retention_days,
        "dry_run": dry_run,
        "histories_scanned": len(files),
        "histories_updated": updated_histories,
        "chats_deleted": deleted_chats,
    }


if __name__ == "__main__":
    os.environ.setdefault("FLASK_DEBUG", "0")
    retention_days = int(os.environ.get("CHAT_RETENTION_DAYS", "365"))
    dry_run = os.environ.get("RETENTION_DRY_RUN", "1") == "1"
    app = create_app()
    with app.app_context():
        result = enforce_chat_retention(retention_days=retention_days, dry_run=dry_run)
        print(result)
