import os
import sys
from pathlib import Path

# Add parent directory to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from flask import current_app
from app import create_app
from pinata import (
    PNT_BASE_URL,
    PNT_NETWORK,
    pinata_httpx,
    setup_pinata,
)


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


def _delete_file(file_id: str) -> int:
    try:
        resp = pinata_httpx.delete(f"{PNT_BASE_URL}/files/{PNT_NETWORK}/{file_id}")
        return resp.status_code
    except Exception:
        return -1


def purge_all_chats() -> dict:
    setup_pinata()

    chats_gid = current_app.config.get("PNT_CHATS_GROUP_ID")
    histories_gid = current_app.config.get("PNT_CHAT_HISTORIES_GROUP_ID")

    if not chats_gid and not histories_gid:
        return {"ok": False, "error": "Pinata groups not initialized"}

    summary = {
        "chat_files_found": 0,
        "chat_files_deleted": 0,
        "history_files_found": 0,
        "history_files_deleted": 0,
    }

    # Delete chat message files
    if chats_gid:
        chat_files = _list_group_files(chats_gid)
        summary["chat_files_found"] = len(chat_files)
        for f in chat_files:
            fid = f.get("id")
            if not fid:
                continue
            code = _delete_file(fid)
            if code == 200:
                summary["chat_files_deleted"] += 1

    # Delete chat history files
    if histories_gid:
        history_files = _list_group_files(histories_gid)
        summary["history_files_found"] = len(history_files)
        for f in history_files:
            fid = f.get("id")
            if not fid:
                continue
            code = _delete_file(fid)
            if code == 200:
                summary["history_files_deleted"] += 1

    return {"ok": True, **summary}


if __name__ == "__main__":
    # Ensure we don't crash on missing envs: prefer non-DEBUG behavior
    os.environ.setdefault("FLASK_DEBUG", "0")

    app = create_app()
    with app.app_context():
        result = purge_all_chats()
        print(result)


