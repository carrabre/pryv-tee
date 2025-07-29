import io
import json
import os
import time

from flask import current_app

from ai_functions import generate_title
from secure_openai_client import SecureHTTPXClient
from utils import MIN_CID_LENGTH, MIN_USER_ID_LENGTH, MIN_UUID_LENGTH, dbg, now

PNT_BASE_URL = "https://api.pinata.cloud/v3"
PNT_UPLOADS_BASE_URL = "https://uploads.pinata.cloud/v3"
PNT_GATEWAY_HOST = os.environ["PNT_GATEWAY_HOST"]
PNT_JWT = os.environ["PNT_JWT"]
PNT_NETWORK = "private"  # "private" or "public"

secure_httpx = SecureHTTPXClient(
    timeout=30.0,
    verify=True,  # Always verify SSL certificates
    follow_redirects=False,  # Don't follow redirects automatically
)

secure_httpx.headers.update({"Authorization": f"Bearer {PNT_JWT}"})


def setup_pinata():
    groups_to_ensure = {
        "PNT_CHAT_MSGS_GROUP_ID": "chat_msgs",
        "PNT_CHAT_HISTORIES_GROUP_ID": "chat_histories",
    }

    # Get existing groups
    res = secure_httpx.get(f"{PNT_BASE_URL}/groups/{PNT_NETWORK}")
    data = res.json()["data"]
    groups = data["groups"]

    for var, group_name in groups_to_ensure.items():
        group_id = None
        for group in groups:
            if group["name"] == group_name:
                group_id = group["id"]

        # Create the necessary group
        if group_id is None:
            create_res = secure_httpx.post(
                f"{PNT_BASE_URL}/groups/{PNT_NETWORK}", json={"name": group_name}
            )
            if create_res.status_code == 200:
                print(f"Created a new group on IPFS: {group_name}")
                group_id = create_res.json()["data"]["id"]

        # Save group IDs in global variables
        if group_id is None:
            print(f"FAILED TO FIND OR CREATE GROUP {group_name} ON IPFS")
        else:
            current_app.config[var] = group_id


def save_chat_message(message: dict, user_id: str, chat_id: str):
    if (
        not isinstance(message, dict)
        or "id" not in message
        or "content" not in message
        or "role" not in message
        or "createdAt" not in message
        or not isinstance(user_id, str)
        or not isinstance(chat_id, str)
        or len(user_id) < MIN_USER_ID_LENGTH
        or len(chat_id) < MIN_UUID_LENGTH
    ):
        raise ValueError("Invalid parameters.")

    dbg("Saving message onto IPFS", message)

    save_json(
        message,
        form_data={
            "network": PNT_NETWORK,
            "group_id": current_app.config["PNT_CHAT_MSGS_GROUP_ID"],
            "keyvalues": json.dumps({"user_id": user_id, "chat_id": chat_id}),
            "name": "chat-msg.json",
        },
    )


def get_chat(user_id: str, chat_id: str):
    if (
        not isinstance(user_id, str)
        or not isinstance(chat_id, str)
        or len(user_id) < MIN_USER_ID_LENGTH
        or len(chat_id) < MIN_UUID_LENGTH
    ):
        raise ValueError("Invalid parameters.")

    res = secure_httpx.get(
        f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
        params={
            "group": current_app.config["PNT_CHAT_MSGS_GROUP_ID"],
            "keyvalues[user_id]": user_id,
            "keyvalues[chat_id]": chat_id,
            "order": "ASC",
        },
    )

    data = res.json()["data"]

    chat = []
    for file in data["files"]:
        cid = file["cid"]
        chat_msg = get_json_from_cid(cid)
        chat.append(chat_msg)

    return chat


def delete_chat(chat_id: str):
    if not isinstance(chat_id, str) or len(chat_id) < MIN_UUID_LENGTH:
        raise ValueError("Invalid parameters.")

    # Get all files associated with chat
    get_res = secure_httpx.get(
        f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
        params={
            "keyvalues[chat_id]": chat_id,
        },
    )
    files = get_res.json()["data"]["files"]

    dbg(f"Found {len(files)} chat message files for deletion.")

    # Delete all files associated with chat
    for file in files:
        file_id = file["id"]
        res = secure_httpx.delete(f"{PNT_BASE_URL}/files/{PNT_NETWORK}/{file_id}")
        dbg("File deletion", res.status_code)


def update_chat_history(
    user_id: str,
    chat_id: str,
    clean_context: str = None,
    pii_replacements: dict[str, str] = None,
):
    if (
        not isinstance(user_id, str)
        or not isinstance(chat_id, str)
        or len(user_id) < MIN_USER_ID_LENGTH
        or len(chat_id) < MIN_UUID_LENGTH
    ):
        raise ValueError("Invalid parameters.")

    current_time = now()

    # Get existing history
    file = get_chat_history_file(user_id)

    form_data = {
        "network": PNT_NETWORK,
        "group_id": current_app.config["PNT_CHAT_HISTORIES_GROUP_ID"],
        "keyvalues": json.dumps({"user_id": user_id}),
        "name": "chat-history.json",
    }

    if file is None:
        # Create a new chat history
        chat_history_item = {
            "id": chat_id,
            "title": generate_title(clean_context, pii_replacements),
            "createdAt": current_time,
            "updatedAt": current_time,
        }

        save_res = save_json(
            [chat_history_item],
            form_data=form_data,
        )
        dbg("Create new chat history", save_res.status_code)
    else:
        # Get complete chat history from existent file
        chat_history = get_json_from_cid(file["cid"])

        # Look if entry already exists
        chat_history_item = next(
            (item for item in chat_history if item["id"] == chat_id), None
        )

        # If found entry, update it with latest timestamp
        if chat_history_item:
            chat_history_item["updatedAt"] = current_time
            replace_json(
                chat_history,
                form_data=form_data,
                file_id=file["id"],
            )
        # Otherwise, add a whole new entry
        if not chat_history_item:
            chat_history_item = {
                "id": chat_id,
                "title": generate_title(clean_context, pii_replacements),
                "createdAt": current_time,
                "updatedAt": current_time,
            }
            chat_history.append(chat_history_item)
            replace_json(
                chat_history,
                form_data=form_data,
                file_id=file["id"],
            )


def get_chat_history(user_id: str):
    if not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
        raise ValueError("Invalid parameters.")

    file = get_chat_history_file(user_id)

    if file is None:
        dbg("No chat history saved, returning empty.")
        return []

    chat_history: list = get_json_from_cid(file["cid"])

    return chat_history


def get_chat_history_file(user_id: str):
    if not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
        raise ValueError("Invalid parameters.")

    res = secure_httpx.get(
        f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
        params={
            "group": current_app.config["PNT_CHAT_HISTORIES_GROUP_ID"],
            "keyvalues[user_id]": user_id,
        },
    )

    files = res.json()["data"]["files"]

    if len(files) == 0:
        return None

    if len(files) > 1:
        dbg(
            f"There should not be more than one file for chat history, found {len(files)}"
        )

    file = files[0]
    return file


def remove_from_chat_history(user_id: str, chat_id: str):
    """Removes a chat ID from user's chat history."""
    if (
        not isinstance(user_id, str)
        or not isinstance(chat_id, str)
        or len(user_id) < MIN_USER_ID_LENGTH
        or len(chat_id) < MIN_UUID_LENGTH
    ):
        raise ValueError("Invalid parameters.")

    file = get_chat_history_file(user_id)
    chat_history = get_json_from_cid(file["cid"])

    # Filter out the chat history item
    chat_history = [item for item in chat_history if item["id"] != chat_id]

    replace_json(
        chat_history,
        form_data={
            "network": PNT_NETWORK,
            "group_id": current_app.config["PNT_CHAT_HISTORIES_GROUP_ID"],
            "keyvalues": json.dumps({"user_id": user_id}),
            "name": "chat-history.json",
        },
        file_id=file["id"],
    )


def delete_chat_history(user_id: str):
    """Deletes the whole chat history for user."""
    if not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
        raise ValueError("Invalid parameters.")

    file = get_chat_history_file(user_id)

    if file is None:
        return

    # Delete all chat messages associated with user's chats
    chat_history = get_json_from_cid(file["cid"])
    for chat_id in chat_history:
        delete_chat(chat_id)

    # Delete the very chat history file
    delete_res = secure_httpx.delete(f"{PNT_BASE_URL}/files/{PNT_NETWORK}/{file["id"]}")
    dbg("Delete chat history", delete_res.status_code)


def create_file_access_link(cid: str, expires=1800):
    """
    Uses JWT to sign and allow accessing actual data behind a file.
    Default expiration is 1800 (30 seconds).
    """
    if not isinstance(cid, str) or len(cid) < MIN_CID_LENGTH:
        raise ValueError("Invalid parameters.")

    payload = {
        "url": f"https://{PNT_GATEWAY_HOST}/files/{cid}",
        "expires": expires,
        "date": int(time.time()),
        "method": "GET",
    }

    res = secure_httpx.post(f"{PNT_BASE_URL}/files/private/download_link", json=payload)
    url = res.json()["data"]

    return url


def get_json_from_cid(cid: str):
    dl_url = create_file_access_link(cid)
    return secure_httpx.get(dl_url).json()


def save_json(json_data: dict, form_data: dict):
    file_name = form_data["name"] or "data.json"
    json_bytes = json.dumps(json_data).encode("utf-8")
    files = {"file": (file_name, io.BytesIO(json_bytes), "application/json")}

    return secure_httpx.post(
        f"{PNT_UPLOADS_BASE_URL}/files",
        data=form_data,
        files=files,
    )


def replace_json(json_data: dict, form_data: dict, file_id: str):
    # Upload the new JSON
    if json_data:  # Upload only non-empty JSONs
        save_res = save_json(json_data=json_data, form_data=form_data)
        dbg(f"Save new json", save_res.status_code)

    # Delete the old JSON
    if not json_data or save_res.status_code == 200:
        delete_res = secure_httpx.delete(
            f"{PNT_BASE_URL}/files/{PNT_NETWORK}/{file_id}"
        )
        dbg(f"Delete old json", delete_res.status_code)


def get_all_files():
    """DEV"""
    return  # INVOKE SELECTIVELY (REASON: COULD EXPOSE ALL FILE METADATA)

    res = secure_httpx.get(f"{PNT_BASE_URL}/files/{PNT_NETWORK}?limit=999")
    data = res.json()["data"]["files"]
    return data


def delete_all_files():
    """DEV"""
    return  # INVOKE SELECTIVELY (REASON: DELETES ALL FILES)

    files = get_all_files()
    nr = 1

    for file in files:
        delete_res = secure_httpx.delete(
            f"{PNT_BASE_URL}/files/{PNT_NETWORK}/{file["id"]}"
        )
        dbg(f"Delete file #{nr}", delete_res.status_code)
        nr += 1


def delete_all_groups():
    """DEV"""
    return  # INVOKE SELECTIVELY (REASON: DELETES ALL GROUPS, BUT NOT FILES THEREIN)

    res = secure_httpx.get(f"{PNT_BASE_URL}/groups/{PNT_NETWORK}")
    data = res.json()["data"]

    for group in data["groups"]:
        secure_httpx.delete(f"{PNT_BASE_URL}/groups/{PNT_NETWORK}/{group["id"]}")
