import io
import json
import os
import time

from flask import current_app

from secure_openai_client import SecureHTTPXClient
from utils import MIN_CHAT_ID_LENGTH, MIN_CID_LENGTH, MIN_USER_ID_LENGTH, dbg

PNT_BASE_URL = "https://api.pinata.cloud/v3"
PNT_UPLOADS_BASE_URL = "https://uploads.pinata.cloud/v3"
PNT_GATEWAY_HOST = os.environ.get("PNT_GATEWAY_HOST", "test-gateway.example.com")
PNT_JWT = os.environ.get("PNT_JWT", "test-jwt-token")
PNT_NETWORK = "private"  # "private" or "public"

# Stripe configuration
STRIPE_SECRET_KEY = os.environ.get("STRIPE_SECRET_KEY")
STRIPE_API_BASE = "https://api.stripe.com/v1"
STRIPE_BASIC_PRICE_ID = os.environ.get("STRIPE_BASIC_PRICE_ID")
STRIPE_PRO_PRICE_ID = os.environ.get("STRIPE_PRO_PRICE_ID")

# Validate Stripe configuration
if not STRIPE_SECRET_KEY:
    print("WARNING: STRIPE_SECRET_KEY not configured - Stripe functionality will be disabled")
if not STRIPE_BASIC_PRICE_ID:
    print("WARNING: STRIPE_BASIC_PRICE_ID not configured - Basic pricing will be unavailable")

secure_httpx = SecureHTTPXClient(
    timeout=30.0,
    verify=True,  # Always verify SSL certificates
    follow_redirects=False,  # Don't follow redirects automatically
)

secure_httpx.headers.update({"Authorization": f"Bearer {PNT_JWT}"})

# Separate Stripe HTTP client
stripe_httpx = SecureHTTPXClient(
    timeout=30.0,
    verify=True,
    follow_redirects=False,
)

if STRIPE_SECRET_KEY:
    stripe_httpx.headers.update({
        "Authorization": f"Bearer {STRIPE_SECRET_KEY}",
        "Content-Type": "application/x-www-form-urlencoded"
    })


def setup_pinata():
    groups_to_ensure = {
        "PNT_CHAT_MSGS_GROUP_ID": "chat_msgs",
        "PNT_CHAT_HISTORIES_GROUP_ID": "chat_histories",
        "PNT_USER_SUBSCRIPTIONS_GROUP_ID": "user_subscriptions",
    }

    # Skip Pinata setup if not properly configured
    if PNT_JWT == "test-jwt-token":
        print("WARNING: Using test JWT - Pinata functionality disabled")
        current_app.config.update(groups_to_ensure)
        return

    try:
        # Get existing groups
        res = secure_httpx.get(f"{PNT_BASE_URL}/groups/{PNT_NETWORK}")
        if res.status_code != 200:
            print(f"WARNING: Pinata API error {res.status_code} - Using test configuration")
            current_app.config.update(groups_to_ensure)
            return
            
        response_data = res.json()
        if "data" not in response_data:
            print(f"WARNING: Unexpected Pinata response - Using test configuration")
            current_app.config.update(groups_to_ensure)
            return
            
        data = response_data["data"]
        groups = data["groups"]
    except Exception as e:
        print(f"WARNING: Pinata setup failed - {e}. Using test configuration")
        current_app.config.update(groups_to_ensure)
        return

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
        or not isinstance(user_id, str)
        or not isinstance(chat_id, str)
        or len(user_id) < MIN_USER_ID_LENGTH
        or len(chat_id) < MIN_CHAT_ID_LENGTH
    ):
        raise ValueError("")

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
        or len(chat_id) < MIN_CHAT_ID_LENGTH
    ):
        raise ValueError("")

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
    if not isinstance(chat_id, str) or len(chat_id) < MIN_CHAT_ID_LENGTH:
        raise ValueError("")

    # Get all files associated with chat
    get_res = secure_httpx.get(
        f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
        params={
            "keyvalues[chat_id]": chat_id,
        },
    )
    files = get_res.json()["data"]["files"]

    dbg(f"Found {len(files)} files for deletion.")

    # Delete all files associated with chat
    for file in files:
        file_id = file["id"]
        res = secure_httpx.delete(f"{PNT_BASE_URL}/files/{PNT_NETWORK}/{file_id}")
        dbg("File deletion", res.status_code)


def add_to_chat_history(user_id: str, chat_id: str):
    if (
        not isinstance(user_id, str)
        or not isinstance(chat_id, str)
        or len(user_id) < MIN_USER_ID_LENGTH
        or len(chat_id) < MIN_CHAT_ID_LENGTH
    ):
        raise ValueError("")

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
        save_res = save_json(
            [chat_id],
            form_data=form_data,
        )
        dbg("Create new chat history", save_res.status_code)
    else:
        # Transform chat history object
        chat_history = get_json_from_cid(file["cid"])

        if chat_id not in chat_history:
            chat_history.append(chat_id)

            replace_json(
                chat_history,
                form_data=form_data,
                file_id=file["id"],
            )


def get_chat_history(user_id: str):
    if not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
        raise ValueError("")

    file = get_chat_history_file(user_id)

    if file is None:
        dbg("No chat history saved, returning empty.")
        return []

    chat_history: list = get_json_from_cid(file["cid"])

    return chat_history


def get_chat_history_file(user_id: str):
    if not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
        raise ValueError("")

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
        or len(chat_id) < MIN_CHAT_ID_LENGTH
    ):
        raise ValueError("")

    file = get_chat_history_file(user_id)
    chat_history = get_json_from_cid(file["cid"])

    if chat_id in chat_history:
        chat_history.remove(chat_id)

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
        raise ValueError("")

    file = get_chat_history_file(user_id)

    if file is None:
        return

    delete_res = secure_httpx.delete(f"{PNT_BASE_URL}/files/{PNT_NETWORK}/{file["id"]}")
    dbg("Delete chat history", delete_res.status_code)


def create_file_access_link(cid: str, expires=1800):
    """
    Uses JWT to sign and allow accessing actual data behind a file.
    Default expiration is 1800 (30 seconds).
    """
    if not isinstance(cid, str) or len(cid) < MIN_CID_LENGTH:
        raise ValueError("")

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
    # Upload the new json
    save_res = save_json(json_data=json_data, form_data=form_data)
    dbg(f"Save new json", save_res.status_code)

    # Delete the old json
    if save_res.status_code == 200:
        delete_res = secure_httpx.delete(
            f"{PNT_BASE_URL}/files/{PNT_NETWORK}/{file_id}"
        )
        dbg(f"Delete old json", delete_res.status_code)

    return save_res


# ============================================================================
# STRIPE SUBSCRIPTION TRACKING FUNCTIONS
# ============================================================================

def save_user_subscription(user_id: str, subscription_id: str, status: str, webhook_data: dict = None):
    """Save/update user subscription mapping on IPFS."""
    if not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
        raise ValueError("Invalid user_id")
    
    if not isinstance(subscription_id, str) or not subscription_id.startswith("sub_"):
        raise ValueError("Invalid subscription_id")

    subscription_record = {
        "subscription_id": subscription_id,
        "status": status,
        "updated_at": int(time.time() * 1000),
    }
    
    # Add webhook data if provided
    if webhook_data:
        subscription_record.update({
            "current_period_start": webhook_data.get("current_period_start"),
            "current_period_end": webhook_data.get("current_period_end"),
            "plan_id": webhook_data.get("items", {}).get("data", [{}])[0].get("price", {}).get("id") if webhook_data.get("items", {}).get("data") else None,
        })

    dbg("Saving user subscription", {"user_id": user_id, "subscription_id": subscription_id})

    # Check if user already has a subscription record
    existing_file = get_user_subscription_file(user_id)
    
    if existing_file:
        # Update existing record
        replace_json(
            subscription_record,
            form_data={
                "network": PNT_NETWORK,
                "group_id": current_app.config["PNT_USER_SUBSCRIPTIONS_GROUP_ID"],
                "keyvalues": json.dumps({"user_id": user_id}),
                "name": "subscription.json",
            },
            file_id=existing_file["id"],
        )
    else:
        # Create new record
        save_json(
            subscription_record,
            form_data={
                "network": PNT_NETWORK,
                "group_id": current_app.config["PNT_USER_SUBSCRIPTIONS_GROUP_ID"],
                "keyvalues": json.dumps({"user_id": user_id}),
                "name": "subscription.json",
            },
        )

    return subscription_record


def get_user_subscription(user_id: str):
    """Get user's subscription from IPFS."""
    print(f"[DEBUG] 🔍 get_user_subscription called with: {user_id}")
    
    if not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
        print(f"[DEBUG] ❌ Invalid user_id in get_user_subscription")
        raise ValueError("Invalid user_id")

    print(f"[DEBUG] 📁 Looking for subscription file...")
    file = get_user_subscription_file(user_id)
    print(f"[DEBUG] 📁 get_user_subscription_file returned: {file}")
    
    if file is None:
        print(f"[DEBUG] 📭 No subscription file found")
        return None
    
    print(f"[DEBUG] 📋 Fetching JSON from CID: {file.get('cid')}")
    subscription_data = get_json_from_cid(file["cid"])
    print(f"[DEBUG] 📋 Subscription data from IPFS: {subscription_data}")
    return subscription_data


def get_user_subscription_file(user_id: str):
    """Get the IPFS file containing user's subscription."""
    if not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
        raise ValueError("Invalid user_id")

    res = secure_httpx.get(
        f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
        params={
            "group": current_app.config["PNT_USER_SUBSCRIPTIONS_GROUP_ID"],
            "keyvalues[user_id]": user_id,
        },
    )

    files = res.json()["data"]["files"]

    if len(files) == 0:
        return None

    if len(files) > 1:
        dbg(f"Multiple subscription files found for user {user_id}, using latest")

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
    print(f"[DEBUG] 🔍 check_user_has_active_subscription called with: {user_id}")
    print(f"[DEBUG] 📏 User ID length: {len(user_id) if isinstance(user_id, str) else 'not_string'}")
    print(f"[DEBUG] 📏 MIN_USER_ID_LENGTH: {MIN_USER_ID_LENGTH}")
    
    if not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
        print(f"[DEBUG] ❌ Invalid user_id validation failed")
        raise ValueError("Invalid user_id")

    user_subscription = get_user_subscription(user_id)
    print(f"[DEBUG] 📋 get_user_subscription returned: {user_subscription}")
    
    if not user_subscription:
        print(f"[DEBUG] 📭 No subscription found, returning false")
        return {"has_subscription": False, "status": None}
    
    # Check if status indicates active subscription
    status = user_subscription.get("status")
    is_active = status in ["active", "trialing"]
    
    result = {
        "has_subscription": is_active,
        "status": status,
        "subscription_id": user_subscription.get("subscription_id"),
        "expires_at": user_subscription.get("current_period_end")
    }
    
    print(f"[DEBUG] ✅ Final subscription check result: {result}")
    return result


def get_available_price_ids():
    """Get the configured price IDs."""
    prices = {}
    
    if STRIPE_BASIC_PRICE_ID:
        prices["basic"] = STRIPE_BASIC_PRICE_ID
    
    if STRIPE_PRO_PRICE_ID:
        prices["pro"] = STRIPE_PRO_PRICE_ID
    
    return prices


def remove_user_subscription(user_id: str):
    """Remove user subscription record (when cancelled/expired)."""
    if not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
        raise ValueError("Invalid user_id")

    file = get_user_subscription_file(user_id)
    
    if file:
        delete_res = secure_httpx.delete(f"{PNT_BASE_URL}/files/{PNT_NETWORK}/{file['id']}")
        dbg("Removed user subscription record", delete_res.status_code)


def verify_webhook_signature(payload: bytes, signature: str) -> bool:
    """Verify Stripe webhook signature."""
    webhook_secret = os.environ.get("STRIPE_WEBHOOK_SECRET")
    if not webhook_secret:
        raise ValueError("STRIPE_WEBHOOK_SECRET not configured")
    
    import stripe
    stripe.api_key = STRIPE_SECRET_KEY
    
    try:
        stripe.Webhook.construct_event(payload, signature, webhook_secret)
        return True
    except (stripe.error.SignatureVerificationError, ValueError):
        return False


def get_all_files():
    """DEV"""
    return  # INVOKE SELECTIVELY (REASON: COULD EXPOSE ALL FILE METADATA)
    res = secure_httpx.get(f"{PNT_BASE_URL}/files/{PNT_NETWORK}")
    data = res.json()["data"]
    return data


def delete_all_groups():
    """DEV"""
    return  # INVOKE SELECTIVELY (REASON: COULD DELETE ALL GROUPS)
    res = secure_httpx.get(f"{PNT_BASE_URL}/groups/{PNT_NETWORK}")
    data = res.json()["data"]

    for group in data["groups"]:
        secure_httpx.delete(f"{PNT_BASE_URL}/groups/{PNT_NETWORK}/{group["id"]}")


def populate_with_chat_msgs():
    """DEV"""
    user_id = "0xa9sd80i2kd90w"
    chat_id = "ash98as-as9d0asj-asd9a0sn"
    # save_chat_message({"content": "Hi"}, user_id, chat_id)
    # save_chat_message({"content": "Hey"}, user_id, chat_id)
    # save_chat_message({"content": "Hello"}, user_id, chat_id)
