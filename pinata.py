import io
import json
import os
import time

from flask import current_app
import time

from ai_functions import generate_title
from crypto_functions import salt_wallet_address
from data_structures import (
    Chat,
    ChatHistory,
    User,
    validate_chat_id,
    validate_user,
    validate_user_id,
)
from plans import get_plan_by_id, plans
from secure_openai_client import SecureHTTPXClient
from user_functions import create_new_user
from utils import (
    MIN_CID_LENGTH,
    MIN_USER_ID_LENGTH,
    MIN_UUID_LENGTH,
    dbg,
    dbg_stripe,
    now,
)
from typing import Optional
import threading
from collections import defaultdict, deque
import hmac
import hashlib

# In-process guards for write serialization and idempotency
_subscription_write_locks: dict[str, threading.Lock] = defaultdict(threading.Lock)
# Track recent processed events or saves to avoid duplicates (in-memory TTL)
_recent_subscription_events: dict[str, deque[tuple[int, str]]] = defaultdict(deque)  # key: user_id, value: deque of (ts_ms, event_key)
_RECENT_EVENT_TTL_MS = 5 * 60 * 1000  # 5 minutes
_MAX_RECENT_EVENTS = 200


def _make_event_key(subscription_id: str | None, status: str | None, current_period_end: int | None, event_id: str | None) -> str:
    try:
        sub = subscription_id or ""
        st = status or ""
        cpe = str(current_period_end or "")
        evid = event_id or ""
        return "|".join([sub, st, cpe, evid])
    except Exception:
        return f"{subscription_id}|{status}|{current_period_end}|{event_id}"


def _recent_event_seen(user_id: str, event_key: str, now_ms: int) -> bool:
    dq = _recent_subscription_events[user_id]
    # purge old
    while dq and (now_ms - dq[0][0]) > _RECENT_EVENT_TTL_MS:
        dq.popleft()
    # check
    for (_, ek) in dq:
        if ek == event_key:
            return True
    # append
    dq.append((now_ms, event_key))
    # cap size
    while len(dq) > _MAX_RECENT_EVENTS:
        dq.popleft()
    return False


PNT_BASE_URL = "https://api.pinata.cloud/v3"
PNT_UPLOADS_BASE_URL = "https://uploads.pinata.cloud/v3"
PNT_GATEWAY_HOST = os.environ.get("PNT_GATEWAY_HOST")
PNT_JWT = os.environ.get("PNT_JWT")
PNT_NETWORK = "private"  # "private" or "public"
PNT_CHAT_FILE_NAME = "chat.json"
PNT_CHAT_HISTORY_FILE_NAME = "chat-history.json"
PNT_STRIPE_SUB_FILE_NAME = "stripe-subscription.json"
PNT_USER_FILE_NAME = "user.json"
PNT_ERROR_LOG_FILE_NAME = "error-log.json"

# Stripe configuration
STRIPE_API_BASE = "https://api.stripe.com/v1"
STRIPE_SECRET_KEY = os.environ.get("STRIPE_SECRET_KEY")
STRIPE_WEBHOOK_SECRET = os.environ.get("STRIPE_WEBHOOK_SECRET")
STRIPE_PRICE_ID_BASIC = os.environ.get("STRIPE_PRICE_ID_BASIC")
STRIPE_PRICE_ID_PRO = os.environ.get("STRIPE_PRICE_ID_PRO")

# Validate Stripe configuration
if not STRIPE_SECRET_KEY:
    dbg(
        "STRIPE_SECRET_KEY not configured - Stripe functionality will be disabled"
    )
if not STRIPE_PRICE_ID_BASIC:
    dbg(
        "STRIPE_PRICE_ID_BASIC not configured - Basic pricing will be unavailable"
    )
if not STRIPE_PRICE_ID_PRO:
    dbg(
        "STRIPE_PRICE_ID_PRO not configured - Pro pricing will be unavailable"
    )

pinata_httpx = SecureHTTPXClient(
    timeout=30.0,
    verify=True,  # Always verify SSL certificates
    follow_redirects=False,  # Don't follow redirects automatically
    http2=False,
    retries=3,
    backoff_factor=0.25,
)

if PNT_JWT:
    pinata_httpx.headers.update({"Authorization": f"Bearer {PNT_JWT}"})
else:
    dbg("PNT_JWT not set - Pinata features will be limited")

# Separate Stripe HTTP client
stripe_httpx = SecureHTTPXClient(
    timeout=30.0,
    verify=True,
    follow_redirects=False,
    http2=False,
    retries=3,
    backoff_factor=0.25,
)

if STRIPE_SECRET_KEY:
    stripe_httpx.headers.update(
        {
            "Authorization": f"Bearer {STRIPE_SECRET_KEY}",
            "Content-Type": "application/x-www-form-urlencoded",
        }
    )


def setup_pinata():
    groups_to_ensure = {
        "PNT_CHATS_GROUP_ID": "chats",
        "PNT_CHAT_HISTORIES_GROUP_ID": "chat_histories",
        "PNT_USER_SUBSCRIPTIONS_GROUP_ID": "user_subscriptions",
        "PNT_USERS": "users",
        "PNT_ERROR_LOGS": "error_logs",
    }

    try:
        # Get existing groups
        res = pinata_httpx.get(f"{PNT_BASE_URL}/groups/{PNT_NETWORK}")

        if res.status_code != 200:
            dbg(
                "Failed to fetch Pinata groups. Are PNT_BASE_URL and PNT_NETWORK properly set?"
            )
            return
    except Exception as e:
        dbg(f"Failed to connect to Pinata: {e}")
        dbg("Server will continue without Pinata setup. Pinata features may be limited.")
        return

    try:
        data = res.json()["data"]
        groups = data["groups"]

        for var, group_name in groups_to_ensure.items():
            group_id = None
            for group in groups:
                if group["name"] == group_name:
                    group_id = group["id"]

            # Create the necessary group
            if group_id is None:
                create_res = pinata_httpx.post(
                    f"{PNT_BASE_URL}/groups/{PNT_NETWORK}", json={"name": group_name}
                )
                if create_res.status_code == 200:
                    dbg(f"Created a new group on IPFS: {group_name}")
                    group_id = create_res.json()["data"]["id"]

            # Save group IDs in global variables
            if group_id is None:
                dbg(f"FAILED TO FIND OR CREATE GROUP {group_name} ON IPFS")
            else:
                current_app.config[var] = group_id
    except Exception as e:
        dbg(f"Error setting up Pinata groups: {e}")
        dbg("Server will continue with limited Pinata functionality.")


def ensure_pinata_groups_initialized() -> bool:
    try:
        required = [
            "PNT_CHATS_GROUP_ID",
            "PNT_CHAT_HISTORIES_GROUP_ID",
            "PNT_USER_SUBSCRIPTIONS_GROUP_ID",
            "PNT_USERS",
            "PNT_ERROR_LOGS",
        ]
        missing = [k for k in required if not current_app.config.get(k)]
        if not missing:
            return True
        dbg(f"Pinata groups missing: {missing}; attempting setup")
        setup_pinata()
        missing_after = [k for k in required if not current_app.config.get(k)]
        return len(missing_after) == 0
    except Exception as e:
        dbg("ensure_pinata_groups_initialized failed", e)
        return False

# ============================================================================
# region Chat
# ============================================================================


def save_chat(chat: Chat, user_id: str, chat_id: str, old_file_id: str = None):
    if (
        not isinstance(user_id, str)
        or not isinstance(chat_id, str)
        or len(user_id) < MIN_USER_ID_LENGTH
        or len(chat_id) < MIN_UUID_LENGTH
    ):
        raise ValueError("Invalid parameters.")

    if "messages" not in chat or "pii_parameters" not in chat:
        raise ValueError("Invalid chat structure.")

    for message in chat["messages"]:
        if (
            not isinstance(message, dict)
            or "id" not in message
            or "content" not in message
            or "role" not in message
            or "created_at" not in message
        ):
            raise ValueError("Invalid chat structure.")

    if not current_app.config.get("PNT_CHATS_GROUP_ID"):
        if not ensure_pinata_groups_initialized():
            dbg("Pinata not configured; skipping save_chat")
            return old_file_id

    message_count = len(chat.get("messages", []))
    dbg(f"Replacing chat (has {message_count} messages) file on IPFS")

    return replace_json(
        json_data=chat,
        form_data={
            "network": PNT_NETWORK,
            "group_id": current_app.config["PNT_CHATS_GROUP_ID"],
            "keyvalues": json.dumps({"user_id": user_id, "chat_id": chat_id}),
            "name": PNT_CHAT_FILE_NAME,
        },
        old_file_id=old_file_id,
    )


def get_chat(user_id: str, chat_id: str) -> tuple[Chat, str | None]:
    if (
        not isinstance(user_id, str)
        or not isinstance(chat_id, str)
        or len(user_id) < MIN_USER_ID_LENGTH
        or len(chat_id) < MIN_UUID_LENGTH
    ):
        raise ValueError("Invalid parameters.")

    dbg(f"💬 get_chat: Looking up chat for user_id={user_id}, chat_id={chat_id}")

    res = pinata_httpx.get(
        f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
        params={
            "group": current_app.config["PNT_CHATS_GROUP_ID"],
            "keyvalues[user_id]": user_id,
            "keyvalues[chat_id]": chat_id,
            "order": "DESC",
        },
    )

    files = res.json()["data"]["files"]
    dbg(f"💬 get_chat: Found {len(files)} files for user_id={user_id}, chat_id={chat_id}")

    main_file_count = 1
    if len(files) > main_file_count:
        dbg(
            f"⚠️ Found more than 1 file for single chat ({len(files)} files); user_id={user_id}, chat_id={chat_id}"
        )

    if len(files) < main_file_count:
        dbg(f"📭 Did not find chat messages; user_id={user_id}, chat_id={chat_id}")
        return ({"messages": [], "pii_parameters": {}}, None)

    file = files[0]
    chat: Chat = get_json_from_cid(file["cid"])
    message_count = len(chat.get("messages", [])) if isinstance(chat, dict) else 0
    dbg(f"💬 get_chat: Retrieved chat with {message_count} messages for user_id={user_id}, chat_id={chat_id}")

    return (chat, file["id"])


def delete_chat(user_id: str, chat_id: str):
    if (
        not isinstance(user_id, str)
        or not isinstance(chat_id, str)
        or len(user_id) < MIN_USER_ID_LENGTH
        or len(chat_id) < MIN_UUID_LENGTH
    ):
        raise ValueError("Invalid parameters.")

    # Get all files associated with chat
    get_res = pinata_httpx.get(
        f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
        params={
            "group": current_app.config["PNT_CHATS_GROUP_ID"],
            "keyvalues[chat_id]": chat_id,
            "keyvalues[user_id]": user_id,
            "order": "DESC",
        },
    )
    files = get_res.json()["data"]["files"]

    dbg(f"Found {len(files)} chat message files for deletion.")

    # Delete all files associated with chat
    for file in files:
        file_id = file["id"]
        res = pinata_httpx.delete(f"{PNT_BASE_URL}/files/{PNT_NETWORK}/{file_id}")
        dbg("File deletion", res.status_code)


def update_chat_history(
    user_id: str,
    chat_id: str,
    clean_context: str = None,
    pii_parameters: dict[str, str] = None,
):
    if (
        not isinstance(user_id, str)
        or not isinstance(chat_id, str)
        or not isinstance(clean_context, str)
        or len(user_id) < MIN_USER_ID_LENGTH
        or len(chat_id) < MIN_UUID_LENGTH
        or not clean_context
    ):
        raise ValueError("Invalid parameters.")

    if not current_app.config.get("PNT_CHAT_HISTORIES_GROUP_ID"):
        if not ensure_pinata_groups_initialized():
            dbg("Pinata not configured; skipping update_chat_history")
            return

    dbg(f"📝 update_chat_history: Updating history for user_id={user_id}, chat_id={chat_id}")

    current_time = now()

    # Get existing history
    file = get_chat_history_file(user_id)

    form_data = {
        "network": PNT_NETWORK,
        "group_id": current_app.config["PNT_CHAT_HISTORIES_GROUP_ID"],
        "keyvalues": json.dumps({"user_id": user_id}),
        "name": PNT_CHAT_HISTORY_FILE_NAME,
    }

    if file is None:
        # Create a new chat history
        chat_history_item = {
            "id": chat_id,
            "title": generate_title(clean_context, pii_parameters),
            "created_at": current_time,
            "updated_at": current_time,
        }

        save_res = save_json(
            [chat_history_item],
            form_data=form_data,
        )
        dbg(f"✨ update_chat_history: Created new chat history for user_id={user_id} with 1 chat, status={save_res.status_code}")
    else:
        # Get complete chat history from existent file
        chat_history: ChatHistory = get_json_from_cid(file["cid"])
        existing_count = len(chat_history) if isinstance(chat_history, list) else 0

        # Look if entry already exists
        chat_history_item = next(
            (item for item in chat_history if item["id"] == chat_id), None
        )

        # If found entry, update it with latest timestamp
        if chat_history_item:
            chat_history_item["updated_at"] = current_time
            replace_json(
                chat_history,
                form_data=form_data,
                old_file_id=file["id"],
            )
            dbg(f"🔄 update_chat_history: Updated existing chat in history for user_id={user_id}, total chats={existing_count}")
        # Otherwise, add a whole new entry
        if not chat_history_item:
            chat_history_item = {
                "id": chat_id,
                "title": generate_title(clean_context, pii_parameters),
                "created_at": current_time,
                "updated_at": current_time,
            }
            chat_history.append(chat_history_item)
            replace_json(
                chat_history,
                form_data=form_data,
                old_file_id=file["id"],
            )
            dbg(f"➕ update_chat_history: Added new chat to history for user_id={user_id}, total chats now={existing_count + 1}")


def get_chat_history(user_id: str):
    validate_user_id(user_id)
    
    dbg(f"📚 get_chat_history: Looking up history for user_id={user_id}")

    file = get_chat_history_file(user_id)

    if file is None:
        dbg(f"📚 get_chat_history: No chat history file found for user_id={user_id}, returning empty.")
        return []

    chat_history: ChatHistory = get_json_from_cid(file["cid"])
    chat_count = len(chat_history) if isinstance(chat_history, list) else 0
    dbg(f"📚 get_chat_history: Found {chat_count} chats for user_id={user_id}")

    return chat_history


def get_chat_history_file(user_id: str):
    validate_user_id(user_id)
    
    dbg(f"📁 get_chat_history_file: Querying IPFS for user_id={user_id}")

    try:
        res = pinata_httpx.get(
            f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
            params={
                "group": current_app.config["PNT_CHAT_HISTORIES_GROUP_ID"],
                "keyvalues[user_id]": user_id,
                "order": "DESC",
            },
        )
    except Exception as e:
        dbg(f"❌ get_chat_history_file transport error for user_id={user_id}: {e}")
        return None

    files = res.json()["data"]["files"]
    dbg(f"📁 get_chat_history_file: Found {len(files)} files for user_id={user_id}")

    if len(files) == 0:
        return None

    if len(files) > 1:
        dbg(
            f"⚠️ There should not be more than one file for chat history, found {len(files)} for user_id={user_id}"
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
    chat_history: ChatHistory = get_json_from_cid(file["cid"])

    chat_history = [item for item in chat_history if item["id"] != chat_id]

    replace_json(
        chat_history,
        form_data={
            "network": PNT_NETWORK,
            "group_id": current_app.config["PNT_CHAT_HISTORIES_GROUP_ID"],
            "keyvalues": json.dumps({"user_id": user_id}),
            "name": PNT_CHAT_HISTORY_FILE_NAME,
        },
        old_file_id=file["id"],
    )


def delete_chat_history(user_id: str):
    """Deletes the whole chat history for user."""
    if not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
        raise ValueError("Invalid parameters.")

    file = get_chat_history_file(user_id)

    if file is None:
        return

    # Delete all individual chats
    chat_history: ChatHistory = get_json_from_cid(file["cid"])
    for chat in chat_history:
        chat_id = chat.get("id") if isinstance(chat, dict) else chat
        if not chat_id:
            continue
        delete_chat(user_id, chat_id)

    # Delete the chat history file
    delete_res = pinata_httpx.delete(
        f"{PNT_BASE_URL}/files/{PNT_NETWORK}/{file['id']}"
    )
    dbg("Delete chat history", delete_res.status_code)


# ============================================================================
# region Stripe
# ============================================================================


def find_user_id_by_subscription_id(subscription_id: str) -> Optional[str]:
    """Try to locate the userId for a given Stripe subscription by scanning the subscription files group.
    This is a fallback in case a webhook lacks metadata.user_id.
    """
    try:
        res = pinata_httpx.get(
            f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
            params={
                "limit": 999,
                "group": current_app.config["PNT_USER_SUBSCRIPTIONS_GROUP_ID"],
                "order": "DESC",
            },
        )
        files = res.json().get("data", {}).get("files", [])
    except Exception:
        files = []

    for file in files:
        try:
            cid = file.get("cid")
            if not cid:
                continue
            data = get_json_from_cid(cid)
            if isinstance(data, dict) and data.get("subscription_id") == subscription_id:
                # user_id is stored in keyvalues on the file
                kv = file.get("keyvalues") or {}
                uid = kv.get("user_id")
                if uid and isinstance(uid, str) and len(uid) >= MIN_USER_ID_LENGTH:
                    return uid
        except Exception:
            continue
    return None


def save_user_subscription(
    user_id: str,
    subscription_id: str,
    status: str,
    webhook_data: dict | None = None,
):
    """Save/update user subscription mapping on IPFS with per-user locking and idempotency."""
    if not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
        raise ValueError("Invalid user_id")

    if not isinstance(subscription_id, str) or not subscription_id.startswith("sub_"):
        raise ValueError("Invalid subscription_id")

    now_ms = now()

    # Build idempotency key from webhook_data details or minimal tuple
    event_id = None
    current_period_end = None
    try:
        if isinstance(webhook_data, dict):
            # Prefer true Stripe event id if provided by webhook handler.
            # For backfill calls (direct subscription object), don't set event_id so the write isn't deduped.
            # Detect backfill: subscription objects have id like 'sub_...' while webhook events have 'evt_...'.
            raw_id = webhook_data.get("event_id") or webhook_data.get("id") or webhook_data.get("eventId")
            if isinstance(raw_id, str) and raw_id.startswith("evt_"):
                event_id = raw_id
            else:
                event_id = None  # allow backfill writes to proceed
            # Stripe sends seconds; our stored uses ms
            cpe = webhook_data.get("current_period_end")
            # If seconds, convert to ms for the key so it de-dupes correctly against stored ms
            current_period_end = (cpe * 1000) if (isinstance(cpe, int) and cpe < 10_000_000_000) else cpe
    except Exception:
        pass
    idem_key = _make_event_key(subscription_id, status, current_period_end, event_id)

    # Take lock, then dedupe to ensure first write is not skipped
    lock = _subscription_write_locks[user_id]
    with lock:
        if _recent_event_seen(user_id, idem_key, now_ms):
            dbg_stripe(f"⏭️ Skipping duplicate (inside lock) for {user_id}: {idem_key}")
            return get_user_subscription(user_id) or {
                "subscription_id": subscription_id,
                "status": status,
            }

        # Load existing subscription record first (so we can merge instead of dropping fields)
        existing_file = get_user_subscription_file(user_id)
        existing_data = (
            get_json_from_cid(existing_file["cid"]) if existing_file else None
        )

        # Start from previous data to avoid zeroing-out fields when webhook omits them
        subscription_record = dict(existing_data or {})
        subscription_record.update(
            {
                "subscription_id": subscription_id,
                "status": status,
                "updated_at": now_ms,
            }
        )

        user_hash = salt_wallet_address(user_id)
        (user, old_user_file_id) = get_user(user_hash)

        # Add webhook data if provided
        if webhook_data:
            plan_id = (
                webhook_data.get("items", {})
                .get("data", [{}])[0]
                .get("price", {})
                .get("id")
                if webhook_data.get("items", {}).get("data")
                else None
            )

            # Prefer top-level period fields from Stripe subscription object (seconds)
            has_cps = "current_period_start" in webhook_data
            has_cpe = "current_period_end" in webhook_data
            current_period_start: int | None = webhook_data.get("current_period_start")
            current_period_end: int | None = webhook_data.get("current_period_end")

            # Cancellation / pending flags (seconds where applicable)
            has_cap = "cancel_at_period_end" in webhook_data
            cancel_at_period_end: bool = bool(webhook_data.get("cancel_at_period_end"))
            has_ca = "cancel_at" in webhook_data
            cancel_at: int | None = webhook_data.get("cancel_at")
            has_canceled = "canceled_at" in webhook_data
            canceled_at: int | None = webhook_data.get("canceled_at")
            has_pause = "pause_collection" in webhook_data
            pause_collection = webhook_data.get("pause_collection")
            has_pending = "pending_update" in webhook_data
            pending_update = webhook_data.get("pending_update")

            # Customer id (useful for portal and reconciliation)
            customer_id = webhook_data.get("customer")

            # Transform times to milliseconds (only if present)
            if has_cps:
                current_period_start = (
                    current_period_start * 1000 if current_period_start is not None else None
                )
            if has_cpe:
                current_period_end = (
                    current_period_end * 1000 if current_period_end is not None else None
                )
            if has_ca:
                cancel_at = cancel_at * 1000 if cancel_at is not None else None
            if has_canceled:
                canceled_at = canceled_at * 1000 if canceled_at is not None else None

            dbg("current_period_start", current_period_start if has_cps else "<unchanged>")
            dbg("current_period_end", current_period_end if has_cpe else "<unchanged>")

            # Determine current tier from plan_id, and detect plan changes
            current_plan = get_plan_by_id(plan_id) if plan_id else None
            previous_plan_id = (existing_data or {}).get("plan_id")
            previous_plan = get_plan_by_id(previous_plan_id) if previous_plan_id else None

            if current_plan:
                # Always include current tier for UI convenience
                subscription_record["tier"] = current_plan["tier"]

            # Detect plan change (upgrade/downgrade) and record metadata
            if plan_id and previous_plan_id and plan_id != previous_plan_id:
                tier_rank = {"free": 0, "basic": 1, "pro": 2}
                prev_tier = (previous_plan or {}).get("tier")
                curr_tier = (current_plan or {}).get("tier")
                change_type = None
                if prev_tier and curr_tier:
                    if tier_rank.get(curr_tier, -1) > tier_rank.get(prev_tier, -1):
                        change_type = "upgrade"
                    elif tier_rank.get(curr_tier, -1) < tier_rank.get(prev_tier, -1):
                        change_type = "downgrade"

                # Use the Stripe event timestamp if provided, convert to ms
                event_created = webhook_data.get("event_created")
                plan_changed_at_ms = None
                if isinstance(event_created, int):
                    plan_changed_at_ms = event_created * 1000
                else:
                    plan_changed_at_ms = now_ms

                subscription_record.update(
                    {
                        "previous_plan_id": previous_plan_id,
                        "previous_tier": prev_tier,
                        "plan_change": change_type,
                        "plan_changed_at": plan_changed_at_ms,
                    }
                )

            # Merge fields, only overwriting when webhook provided the value
            if plan_id:
                subscription_record["plan_id"] = plan_id
            if has_cps:
                subscription_record["current_period_start"] = current_period_start
            if has_cpe:
                subscription_record["current_period_end"] = current_period_end
            if has_cap:
                subscription_record["cancel_at_period_end"] = cancel_at_period_end
            if has_ca:
                subscription_record["cancel_at"] = cancel_at
            if has_canceled:
                subscription_record["canceled_at"] = canceled_at
            if has_pause:
                subscription_record["pause_collection"] = pause_collection
            if has_pending:
                subscription_record["pending_update"] = pending_update
            if customer_id:
                subscription_record["customer_id"] = customer_id

            plan = get_plan_by_id(plan_id)
            if plan:
                # Update tier only; preserve monthly usage so prior consumption counts post-upgrade
                user["tier"] = plan["tier"]
                # Preserve existing period start; if missing, initialize from Stripe period start when available
                if not user.get("period_begin_time") and subscription_record.get("current_period_start"):
                    user["period_begin_time"] = subscription_record.get("current_period_start")  # type: ignore
                dbg_stripe(f"Saving updated user (plan change, preserving usage)", user)

                save_user(user, user_hash, old_user_file_id)
            else:
                if plan_id:
                    dbg_stripe(f"[ERROR] Did not find plan with plan_id: {plan_id}")

        # Fallback: if critical timeline fields are missing, fetch fresh from Stripe once
        try:
            need_periods = not subscription_record.get("current_period_end") or not subscription_record.get("current_period_start")
            need_tier = not subscription_record.get("plan_id") and not subscription_record.get("tier")
            if (need_periods or need_tier) and STRIPE_SECRET_KEY:
                fresh = get_subscription_from_stripe(subscription_id)
                if isinstance(fresh, dict):
                    # Re-run minimal merge with fresh data without clobbering existing
                    fresh_items = (fresh.get("items") or {}).get("data") or []
                    fresh_plan_id = None
                    if fresh_items:
                        fresh_plan_id = ((fresh_items[0] or {}).get("price") or {}).get("id")
                    if fresh_plan_id and not subscription_record.get("plan_id"):
                        subscription_record["plan_id"] = fresh_plan_id
                        fresh_plan = get_plan_by_id(fresh_plan_id)
                        if fresh_plan:
                            subscription_record["tier"] = fresh_plan["tier"]
                    if not subscription_record.get("current_period_start") and fresh.get("current_period_start"):
                        subscription_record["current_period_start"] = int(fresh["current_period_start"]) * 1000
                    if not subscription_record.get("current_period_end") and fresh.get("current_period_end"):
                        subscription_record["current_period_end"] = int(fresh["current_period_end"]) * 1000
        except Exception as _:
            pass

        # If no meaningful changes vs existing_data, skip write
        try:
            def _meaningful(d: dict | None) -> dict:
                d = d or {}
                return {
                    k: d.get(k)
                    for k in [
                        "subscription_id",
                        "status",
                        "plan_id",
                        "current_period_start",
                        "current_period_end",
                        "cancel_at_period_end",
                        "cancel_at",
                        "canceled_at",
                        "pause_collection",
                        "pending_update",
                        "tier",
                        "customer_id",
                    ]
                }

            if _meaningful(existing_data) == _meaningful(subscription_record):
                dbg_stripe(f"🛑 No changes detected for {user_id}, skipping save")
                # Still perform cleanup to reduce duplicates if any
                if existing_file:
                    remove_older_subscription_files(user_id, keep_file_id=existing_file.get("id"))
                return subscription_record
        except Exception:
            pass

        dbg_stripe(
            "Saving user subscription",
            {"user_id": user_id, "subscription_id": subscription_id},
        )

        saved_file_id = None
        if existing_file:
            # Update existing record
            saved_file_id = replace_json(
                subscription_record,
                form_data={
                    "network": PNT_NETWORK,
                    "group_id": current_app.config["PNT_USER_SUBSCRIPTIONS_GROUP_ID"],
                    "keyvalues": json.dumps({"user_id": user_id}),
                    "name": PNT_STRIPE_SUB_FILE_NAME,
                },
                old_file_id=existing_file["id"],
            )
        else:
            # Create new record
            res_id = save_json(
                subscription_record,
                form_data={
                    "network": PNT_NETWORK,
                    "group_id": current_app.config["PNT_USER_SUBSCRIPTIONS_GROUP_ID"],
                    "keyvalues": json.dumps({"user_id": user_id}),
                    "name": PNT_STRIPE_SUB_FILE_NAME,
                },
            )
            try:
                # save_json returns response; extract id if possible for cleanup
                saved_file_id = res_id.json()["data"]["id"]
            except Exception:
                saved_file_id = None

        # Best-effort cleanup of older duplicates
        try:
            remove_older_subscription_files(user_id, keep_file_id=saved_file_id)
        except Exception:
            pass

        return subscription_record


def get_user_subscription(user_id: str):
    """Get user's subscription from IPFS."""
    dbg_stripe(f"🔍 get_user_subscription called with: {user_id}")

    if not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
        dbg_stripe(f"❌ Invalid user_id in get_user_subscription")
        raise ValueError("Invalid user_id")

    dbg_stripe(f"📁 Looking for subscription file...")
    file = get_user_subscription_file(user_id)
    dbg_stripe(f"📁 get_user_subscription_file returned: {file}")

    if file is None:
        dbg_stripe(f"📭 No subscription file found")
        return None

    dbg_stripe(f"📋 Fetching JSON from CID: {file.get('cid')}")
    subscription_data = get_json_from_cid(file["cid"])
    dbg_stripe(f"📋 Subscription data from IPFS: {subscription_data}")
    return subscription_data


def get_user_subscription_file(user_id: str):
    """Get the IPFS file containing user's subscription."""
    if not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
        raise ValueError("Invalid user_id")

    res = pinata_httpx.get(
        f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
        params={
            "group": current_app.config["PNT_USER_SUBSCRIPTIONS_GROUP_ID"],
            "keyvalues[user_id]": user_id,
            "order": "DESC",
        },
    )

    files = res.json()["data"]["files"]

    if len(files) == 0:
        return None

    if len(files) > 1:
        dbg_stripe(
            f"Multiple subscription files found for user {user_id}, using latest"
        )

    return files[0]  # Most recent


def get_subscription_from_stripe(subscription_id: str):
    """Lookup subscription details from Stripe API."""
    if not isinstance(subscription_id, str) or not subscription_id.startswith("sub_"):
        raise ValueError("Invalid subscription_id")

    response = stripe_httpx.get(f"{STRIPE_API_BASE}/subscriptions/{subscription_id}")

    if response.status_code == 200:
        return response.json()
    else:
        response.raise_for_status()


def check_user_has_active_subscription(user_id: str):
    """Check if user has an active subscription."""

    if not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
        dbg_stripe(f"❌ Invalid user_id validation failed")
        raise ValueError("Invalid user_id")

    user_subscription = get_user_subscription(user_id)
    dbg_stripe(f"📋 get_user_subscription returned: {user_subscription}")

    if not user_subscription:
        dbg_stripe(f"📭 No subscription found, returning false")
        return {"has_subscription": False, "status": None, "tier": "free", "ui_state": "free"}

    # Backfill period fields if missing by fetching fresh data from Stripe once
    try:
        need_periods = not user_subscription.get("current_period_end") or not user_subscription.get("current_period_start")
        subscription_id = user_subscription.get("subscription_id")
        if need_periods and subscription_id and STRIPE_SECRET_KEY:
            fresh = get_subscription_from_stripe(subscription_id)
            # Persist enriched data (conversion to ms handled inside save_user_subscription)
            save_user_subscription(
                user_id=user_id,
                subscription_id=subscription_id,
                status=fresh.get("status"),
                webhook_data=fresh,
            )
            # Reload to reflect updated fields
            user_subscription = get_user_subscription(user_id) or user_subscription
    except Exception as e:
        dbg_stripe(f"⚠️ Backfill of period fields failed: {e}")

    # Check if status indicates active subscription
    status = user_subscription.get("status")
    is_active = status in ["active", "trialing"]

    # Derive tier and UI state
    plan_id = user_subscription.get("plan_id")
    plan = get_plan_by_id(plan_id) if plan_id else None
    tier = (plan or {}).get("tier") or user_subscription.get("tier")

    cancel_at_period_end = bool(user_subscription.get("cancel_at_period_end"))
    current_period_end = user_subscription.get("current_period_end")
    cancel_at_val = user_subscription.get("cancel_at")

    # Compute expires_at: prefer cancel_at when cancellation at period end is scheduled
    expires_at = None
    if cancel_at_period_end and cancel_at_val:
        expires_at = cancel_at_val
    elif current_period_end:
        expires_at = current_period_end

    plan_change = user_subscription.get("plan_change")
    plan_changed_at = user_subscription.get("plan_changed_at")

    if not is_active:
        ui_state = "free"
    else:
        if cancel_at_period_end:
            ui_state = "cancelled_ending_soon"
        elif plan_change == "upgrade":
            ui_state = "upgraded"
        elif plan_change == "downgrade":
            ui_state = "downgraded"
        elif tier == "pro":
            ui_state = "subscribed_pro"
        elif tier == "basic":
            ui_state = "subscribed_basic"
        else:
            ui_state = "subscribed"

    result = {
        "has_subscription": is_active,
        "status": status,
        "subscription_id": user_subscription.get("subscription_id"),
        "expires_at": expires_at,
        "plan_id": plan_id,
        "tier": tier,
        "cancel_at_period_end": cancel_at_period_end,
        "cancel_at": cancel_at_val,
        "has_pending_update": bool(user_subscription.get("pending_update")),
        "ui_state": ui_state,
        "previous_plan_id": user_subscription.get("previous_plan_id"),
        "previous_tier": user_subscription.get("previous_tier"),
        "plan_change": plan_change,
        "plan_changed_at": plan_changed_at,
        "current_period_end": current_period_end,
        "current_period_start": user_subscription.get("current_period_start"),
    }

    dbg_stripe(f"✅ Final subscription check result: {result}")
    return result


def get_available_price_ids():
    """Get the configured price IDs."""
    prices = {}

    for plan in plans.values():
        if plan["plan_id"]:
            prices[plan["tier"]] = plan["plan_id"]

    return prices


def remove_user_subscription(user_id: str):
    """Remove user subscription record (when cancelled/expired)."""
    if not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
        raise ValueError("Invalid user_id")

    file = get_user_subscription_file(user_id)

    if file:
        delete_res = pinata_httpx.delete(
            f"{PNT_BASE_URL}/files/{PNT_NETWORK}/{file['id']}"
        )
        dbg_stripe("Removed user subscription record", delete_res.status_code)

    # Update user data
    #
    user_hash = salt_wallet_address(user_id)
    (user, old_user_file_id) = get_user(user_hash)

    user_defaults = create_new_user()
    user["tier"] = user_defaults["tier"]
    user["period_begin_time"] = user_defaults["period_begin_time"]
    user["usd_spent_in_period"] = user_defaults["usd_spent_in_period"]
    user["spent_on_model"] = user_defaults["spent_on_model"]
    user["requests_by_model"] = user_defaults["requests_by_model"]

    dbg_stripe("Saving updated user (stripping subscription)", user)
    save_user(user, user_hash, old_user_file_id)


def purge_all_user_subscriptions() -> dict:
    """Purge all subscription files in Pinata and reset associated users.

    Returns a summary dict with counts of affected users and orphan files deleted.
    """
    try:
        res = pinata_httpx.get(
            f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
            params={
                "limit": 999,
                "group": current_app.config["PNT_USER_SUBSCRIPTIONS_GROUP_ID"],
                "order": "DESC",
            },
        )
        files = res.json().get("data", {}).get("files", [])
    except Exception as e:
        dbg_stripe(f"❌ Failed to list subscription files: {e}")
        raise

    seen_user_ids: set[str] = set()
    orphan_deleted = 0

    # First, gather unique user_ids from file keyvalues
    for file in files:
        keyvalues = file.get("keyvalues") or {}
        user_id = keyvalues.get("user_id")
        if user_id and isinstance(user_id, str) and len(user_id) >= MIN_USER_ID_LENGTH:
            seen_user_ids.add(user_id)

    # Reset each user's subscription (also deletes the subscription file if present)
    for user_id in seen_user_ids:
        try:
            remove_user_subscription(user_id)
        except Exception as e:
            dbg_stripe(f"⚠️ Failed to remove subscription for {user_id}: {e}")

    # Delete any remaining files (e.g., without keyvalues or duplicates)
    try:
        res = pinata_httpx.get(
            f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
            params={
                "limit": 999,
                "group": current_app.config["PNT_USER_SUBSCRIPTIONS_GROUP_ID"],
                "order": "DESC",
            },
        )
        remaining_files = res.json().get("data", {}).get("files", [])
    except Exception as e:
        dbg_stripe(f"❌ Failed to re-list subscription files: {e}")
        remaining_files = []

    for file in remaining_files:
        try:
            delete_res = pinata_httpx.delete(
                f"{PNT_BASE_URL}/files/{PNT_NETWORK}/{file['id']}"
            )
            dbg_stripe("Deleted orphan subscription file", delete_res.status_code)
            orphan_deleted += 1
        except Exception as e:
            dbg_stripe(f"⚠️ Failed to delete orphan file {file.get('id')}: {e}")

    summary = {
        "users_reset": len(seen_user_ids),
        "orphan_files_deleted": orphan_deleted,
    }
    dbg_stripe("✅ Purge subscriptions summary", summary)
    return summary


def verify_webhook_signature(payload: bytes | str, signature: str) -> bool:
    """Verify Stripe webhook signature.

    - Accepts raw request body as bytes or str.
    - Supports multiple secrets in STRIPE_WEBHOOK_SECRET (comma-separated) to ease
      rotation and local CLI vs. production differences.
    - Returns False (rather than raising) when misconfigured, so callers can
      handle uniformly and log appropriately.
    """
    webhook_secret_env = STRIPE_WEBHOOK_SECRET
    if not webhook_secret_env:
        dbg_stripe("⚠️ STRIPE_WEBHOOK_SECRET not configured; verification will fail")
        return False

    # Normalize payload to both raw bytes and text (Stripe helper expects str)
    try:
        if isinstance(payload, (bytes, bytearray)):
            payload_bytes = bytes(payload)
            payload_text = payload_bytes.decode("utf-8")
        else:
            payload_text = str(payload)
            payload_bytes = payload_text.encode("utf-8")
    except Exception:
        payload_bytes = b""
        payload_text = ""

    # Allow multiple secrets (e.g., rotating or separate dev/prod) separated by commas
    # Use the env value verbatim as a single secret
    secrets: list[str] = [webhook_secret_env]

    import stripe

    # stripe.api_key is not required for signature verification

    for secret in secrets:
        try:
            # Will raise on invalid signature or malformed payload
            # Stripe Python SDK expects payload as str
            stripe.Webhook.construct_event(payload_text, signature, secret)
            return True
        except stripe.error.SignatureVerificationError as e:
            # Extra diagnostics: compute expected signature tail for this secret
            try:
                # Parse header: t=..., v1=...
                parts = dict(p.split("=", 1) for p in signature.split(",") if "=" in p)
                t = parts.get("t", "")
                v1_list = [p.split("=", 1)[1] for p in signature.split(",") if p.startswith("v1=")]
                base = (str(t).encode("ascii") + b"." + payload_bytes)
                expected = hmac.new(secret.encode("utf-8"), base, hashlib.sha256).hexdigest()
                payload_sha = hashlib.sha256(payload_bytes).hexdigest()
                # Detect trailing newline or carriage return characters in secret
                has_trailing_nl = secret.endswith("\n") or secret.endswith("\r")
                dbg_stripe(
                    "🔴 Signature verification failed for a provided secret",
                    {
                        "reason": str(e),
                        "secret_tail": (secret[-6:] if isinstance(secret, str) and len(secret) >= 6 else ""),
                        "secret_length": len(secret),
                        "secret_last_char_code": ord(secret[-1]) if secret else None,
                        "secret_has_trailing_newline": has_trailing_nl,
                        "timestamp": t,
                        "provided_v1_tails": [s[-6:] for s in v1_list],
                        "provided_v1": v1_list,
                        "expected_v1_tail": expected[-6:],
                        "expected_v1": expected,
                        "payload_len": len(payload_bytes),
                        "payload_sha256_prefix": payload_sha[:12],
                    },
                )
            except Exception:
                dbg_stripe("🔴 Signature verification failed (diagnostics error)")
            continue
        except ValueError as e:
            dbg_stripe("🔴 Signature verification value error", str(e))
            continue

    return False


# =============================================================================
# region User
# =============================================================================


def get_user(user_id: str) -> tuple[User, str | None]:
    validate_user_id(user_id)

    file = get_user_file(user_id)

    if file is None:
        dbg("No previous user data found, returning new user.")
        return (create_new_user(), None)

    try:
        user: User = get_json_from_cid(file["cid"])
    except Exception as e:
        dbg(f"get_user transport error: {e}")
        # Gracefully fall back to a new user to avoid 500s on transient errors
        return (create_new_user(), None)

    return (user, file["id"])


def get_user_file(user_id: str):
    validate_user_id(user_id)

    try:
        res = pinata_httpx.get(
            f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
            params={
                "group": current_app.config["PNT_USERS"],
                "keyvalues[user_id]": user_id,
                "order": "DESC",
            },
        )
    except Exception as e:
        dbg(f"get_user_file transport error: {e}")
        return None

    files = res.json()["data"]["files"]

    if len(files) == 0:
        return None

    if len(files) > 1:
        dbg(f"There should not be more than one file for user, found {len(files)}")

    file = files[0]
    return file


def save_user(user: User, user_id: str, old_file_id: str = None):
    validate_user(user)
    validate_user_id(user_id)

    if not current_app.config.get("PNT_USERS"):
        if not ensure_pinata_groups_initialized():
            dbg("Pinata not configured; skipping save_user")
            return old_file_id

    dbg(f"Replacing user file on IPFS")

    return replace_json(
        json_data=user,
        form_data={
            "network": PNT_NETWORK,
            "group_id": current_app.config["PNT_USERS"],
            "keyvalues": json.dumps({"user_id": user_id}),
            "name": PNT_USER_FILE_NAME,
        },
        old_file_id=old_file_id,
    )


def delete_user(user_id: str):
    validate_user_id(user_id)

    file = get_user_file(user_id)

    if file is None:
        return

    delete_res = pinata_httpx.delete(f"{PNT_BASE_URL}/files/{PNT_NETWORK}/{file['id']}")
    dbg("Delete user", delete_res.status_code)


# =============================================================================
# region Logs
# =============================================================================


def elog_on_pinata(
    endpoint: str,
    data: dict[str, any],
    keyvalues: dict[str, str] = None,
):
    data = data or {}
    data = data | {"endpoint": endpoint}
    keyvalues = keyvalues or {}
    keyvalues = keyvalues | {"endpoint": endpoint}
    try:
        group_id = current_app.config.get("PNT_ERROR_LOGS")
        if not group_id:
            dbg("Skipping elog_on_pinata: PNT_ERROR_LOGS not set", data)
            return
        save_json(
            data,
            form_data={
                "network": PNT_NETWORK,
                "group_id": group_id,
                "keyvalues": json.dumps(keyvalues),
                "name": PNT_ERROR_LOG_FILE_NAME,
            },
        )
    except Exception as e:
        dbg("elog_on_pinata failed", e)


# =============================================================================
# region Core
# =============================================================================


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

    res = pinata_httpx.post(f"{PNT_BASE_URL}/files/private/download_link", json=payload)
    url = res.json()["data"]

    return url


def get_json_from_cid(cid: str):
    t0 = time.time()
    dl_url = create_file_access_link(cid)
    t1 = time.time()
    res = pinata_httpx.get(dl_url)
    t2 = time.time()
    try:
        dbg("pinata.get_link_ms", int((t1 - t0) * 1000))
        dbg("pinata.get_json_ms", int((t2 - t1) * 1000))
    except Exception:
        pass
    return res.json()


def save_json(json_data: dict, form_data: dict):
    file_name = form_data["name"] or "data.json"
    json_bytes = json.dumps(json_data).encode("utf-8")
    files = {"file": (file_name, io.BytesIO(json_bytes), "application/json")}
    t0 = time.time()
    res = pinata_httpx.post(
        f"{PNT_UPLOADS_BASE_URL}/files",
        data=form_data,
        files=files,
    )
    t1 = time.time()
    try:
        dbg("pinata.save_json_ms", int((t1 - t0) * 1000))
    except Exception:
        pass
    return res


def replace_json(json_data: dict, form_data: dict, old_file_id: str = None):
    save_file_id = None

    # Upload the new JSON
    if json_data:  # Upload only non-empty JSONs
        t0 = time.time()
        save_res = save_json(json_data=json_data, form_data=form_data)
        save_file_id: str = save_res.json()["data"]["id"]
        dbg(f"Save new json", save_res.status_code)
        try:
            dbg("pinata.replace_upload_ms", int((time.time() - t0) * 1000))
        except Exception:
            pass

    # If the following were to be true, then that means new file and old file
    # contents are completely same, therefore do not proceed with deletion
    # (would delete the only file that is on IPFS of this content).
    if save_file_id and save_file_id == old_file_id:
        return save_file_id

    # Delete the old JSON
    if (not json_data or save_res.status_code == 200) and old_file_id:
        tdel0 = time.time()
        delete_res = pinata_httpx.delete(
            f"{PNT_BASE_URL}/files/{PNT_NETWORK}/{old_file_id}"
        )
        dbg(f"Delete old json", delete_res.status_code)
        try:
            dbg("pinata.replace_delete_ms", int((time.time() - tdel0) * 1000))
        except Exception:
            pass

    return save_file_id


def remove_older_subscription_files(user_id: str, keep_file_id: str | None = None):
    """Delete older subscription files for user, keeping the newest/keep_file_id."""
    try:
        res = pinata_httpx.get(
            f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
            params={
                "group": current_app.config["PNT_USER_SUBSCRIPTIONS_GROUP_ID"],
                "keyvalues[user_id]": user_id,
                "order": "DESC",
            },
        )
        files = res.json().get("data", {}).get("files", [])
        # Keep the first (newest) and optionally the explicitly provided keep_file_id
        keep_ids = set()
        if files:
            keep_ids.add(files[0].get("id"))
        if keep_file_id:
            keep_ids.add(keep_file_id)
        for f in files:
            fid = f.get("id")
            if fid and fid not in keep_ids:
                try:
                    pinata_httpx.delete(f"{PNT_BASE_URL}/files/{PNT_NETWORK}/{fid}")
                except Exception:
                    continue
    except Exception:
        pass


# ============================================================================
# region Dev
# ============================================================================


def get_all_files(group_name: str = None):
    """DEV"""
    return  # INVOKE SELECTIVELY (REASON: EXPOSES ALL FILE METADATA)

    res = pinata_httpx.get(
        f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
        params={
            "limit": 999,
            "group": current_app.config[group_name] if group_name else None,
        },
    )

    data = res.json()["data"]["files"]
    return data


def delete_all_files():
    """DEV"""
    return  # INVOKE SELECTIVELY (REASON: DELETES ALL FILES)

    files = get_all_files()
    nr = 1

    for file in files:
        delete_res = pinata_httpx.delete(
            f"{PNT_BASE_URL}/files/{PNT_NETWORK}/{file['id']}"
        )
        dbg(f"Delete file #{nr}", delete_res.status_code)
        nr += 1


def delete_all_groups():
    """DEV"""
    return  # INVOKE SELECTIVELY (REASON: DELETES ALL GROUPS, BUT NOT FILES THEREIN)

    res = pinata_httpx.get(f"{PNT_BASE_URL}/groups/{PNT_NETWORK}")
    data = res.json()["data"]

    for group in data["groups"]:
        pinata_httpx.delete(f"{PNT_BASE_URL}/groups/{PNT_NETWORK}/{group['id']}")
