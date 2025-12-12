import json
import os
import re
import time
import threading
from concurrent.futures import ThreadPoolExecutor
from functools import wraps
import shutil
import logging
import subprocess
import sys
from urllib.parse import urlparse

from flask import (
    Flask,
    Response,
    current_app,
    redirect,
    render_template,
    request,
    send_file,
    stream_with_context,
)
from flask_cors import CORS
from datetime import datetime

from ai_functions import (
    anonymize_prompt,
    calculate_price_for_text,
    generate_summary,
    stream_ai_response,
    get_gemini_metadata,
)
from crypto_functions import salt_wallet_address, verify_signature
from models import models
from minting_config import is_minting_configured
from minting_service import process_subscription_award, get_tier_from_subscription
from pinata import (
    check_user_has_active_subscription,
    delete_chat,
    delete_chat_history,
    get_available_price_ids,
    get_chat,
    get_chat_history,
    get_subscription_from_stripe,
    get_user,
    get_user_subscription,
    elog_on_pinata,
    remove_from_chat_history,
    remove_user_subscription,
    save_chat,
    save_user,
    save_user_subscription,
    setup_pinata,
    update_chat_history,
    verify_webhook_signature,
    find_user_id_by_subscription_id,
)
from plans import plans
from user_functions import calc_requests_left
from utils import (
    DEBUG,
    MAX_USER_PROMPT_LENGTH,
    MIN_CREATION_TIME,
    MIN_MESSAGE_LENGTH_FOR_SUMMARY,
    MIN_USER_ID_LENGTH,
    MIN_UUID_LENGTH,
    MONTH_MILLISECONDS,
    DEBUG_LOGS_ENABLED,
    camelize_json,
    dbg,
    dbg_stripe,
    generate_uuid,
    make_pii_placeholder,
    multireplace,
    now,
    snakeize_json,
    split_pii_placeholder,
)

if DEBUG:
    from dotenv import load_dotenv

    load_dotenv()


def check_tesseract():
    """Check if Tesseract OCR binary is available for image PII redaction."""
    try:
        result = subprocess.run(
            ["tesseract", "--version"],
            capture_output=True,
            check=True,
            timeout=5
        )
        if DEBUG_LOGS_ENABLED:
            print(f"[STARTUP] Tesseract OK: {result.stdout.decode()[:50]}")
    except Exception as e:
        print(f"[STARTUP ERROR] Tesseract OCR not found: {e}")
        print("[INSTALL] macOS: brew install tesseract")
        print("[INSTALL] Ubuntu: sudo apt-get install tesseract-ocr")
        print("[INSTALL] Windows: choco install tesseract")
        sys.exit(1)

PROMPT_FETCH_WORKERS = int(os.environ.get("PROMPT_FETCH_WORKERS", "4"))
PROMPT_FETCH_EXECUTOR = ThreadPoolExecutor(max_workers=PROMPT_FETCH_WORKERS)

# Post-stream executor: used for background persistence so Pinata doesn't block UI readiness.
PROMPT_POST_WORKERS = int(os.environ.get("PROMPT_POST_WORKERS", "2"))
PROMPT_POST_EXECUTOR = ThreadPoolExecutor(max_workers=PROMPT_POST_WORKERS)

# In-memory overlay so GET /chat can reflect completed turns immediately after the
# stream finishes (even if Pinata persistence is still in flight).
#
# Keyed by (user_id, chat_id), value is dict of assistant_message_id -> payload.
_CHAT_OVERLAY_LOCK = threading.Lock()
_CHAT_OVERLAY: dict[tuple[str, str], dict[str, dict]] = {}
_CHAT_OVERLAY_TTL_MS = int(os.environ.get("CHAT_OVERLAY_TTL_MS", str(30 * 60 * 1000)))  # 30 minutes


def _chat_overlay_cleanup(now_ms: int | None = None) -> None:
    now_ms = int(now_ms if isinstance(now_ms, int) else now())
    with _CHAT_OVERLAY_LOCK:
        dead_keys: list[tuple[str, str]] = []
        for key, items in _CHAT_OVERLAY.items():
            # items: {message_id: {"ts": int, "assistant_message": dict}}
            to_del: list[str] = []
            for mid, payload in items.items():
                ts = payload.get("ts")
                if not isinstance(ts, int) or (now_ms - ts) > _CHAT_OVERLAY_TTL_MS:
                    to_del.append(mid)
            for mid in to_del:
                items.pop(mid, None)
            if not items:
                dead_keys.append(key)
        for key in dead_keys:
            _CHAT_OVERLAY.pop(key, None)


def _chat_overlay_add(user_id: str, chat_id: str, assistant_message: dict) -> None:
    try:
        msg_id = assistant_message.get("id")
        if not isinstance(msg_id, str) or not msg_id:
            return
        payload = {"ts": now(), "assistant_message": assistant_message}
        with _CHAT_OVERLAY_LOCK:
            bucket = _CHAT_OVERLAY.get((user_id, chat_id))
            if bucket is None:
                bucket = {}
                _CHAT_OVERLAY[(user_id, chat_id)] = bucket
            bucket[msg_id] = payload
    except Exception:
        pass


def _chat_overlay_remove(user_id: str, chat_id: str, assistant_message_id: str) -> None:
    with _CHAT_OVERLAY_LOCK:
        bucket = _CHAT_OVERLAY.get((user_id, chat_id))
        if not bucket:
            return
        bucket.pop(assistant_message_id, None)
        if not bucket:
            _CHAT_OVERLAY.pop((user_id, chat_id), None)


def _chat_overlay_list(user_id: str, chat_id: str) -> list[dict]:
    _chat_overlay_cleanup()
    with _CHAT_OVERLAY_LOCK:
        bucket = _CHAT_OVERLAY.get((user_id, chat_id)) or {}
        # Return messages sorted by created_at if available, else by overlay ts.
        def _sort_key(item: tuple[str, dict]):
            payload = item[1] or {}
            msg = payload.get("assistant_message") or {}
            ca = msg.get("created_at")
            if isinstance(ca, int):
                return ca
            ts = payload.get("ts")
            return ts if isinstance(ts, int) else 0

        msgs = []
        for (_mid, payload) in sorted(bucket.items(), key=_sort_key):
            am = (payload or {}).get("assistant_message")
            if isinstance(am, dict):
                msgs.append(am)
        return msgs


def _persist_assistant_turn_with_retries(
    user_id: str,
    chat_id: str,
    assistant_message: dict,
    clean_prompt: str | None,
    pii_parameters: dict | None,
    max_retries: int = 5,
    base_delay_s: float = 0.5,
    max_delay_s: float = 8.0,
) -> None:
    """
    Persist a completed assistant turn to Pinata in the background.

    Implementation notes:
    - We re-fetch the latest chat at save-time to avoid overwriting newer turns.
    - On success, remove the overlay entry for this assistant message.
    - Retries are best-effort and run in the worker thread.
    """
    msg_id = assistant_message.get("id") if isinstance(assistant_message, dict) else None
    if not isinstance(msg_id, str) or not msg_id:
        return

    attempt = 0
    last_err: str | None = None
    while attempt < max_retries:
        attempt += 1
        try:
            (latest_chat, latest_file_id) = get_chat(user_id, chat_id)
            if not isinstance(latest_chat, dict):
                latest_chat = {"messages": [], "pii_parameters": {}}
            msgs = latest_chat.get("messages")
            if not isinstance(msgs, list):
                msgs = []
                latest_chat["messages"] = msgs

            already = False
            for m in msgs:
                if isinstance(m, dict) and m.get("id") == msg_id:
                    already = True
                    break
            if not already:
                msgs.append(assistant_message)

            save_chat(latest_chat, user_id, chat_id, latest_file_id)

            # Verify persistence before clearing overlay (Pinata may be misconfigured or transiently failing).
            try:
                (verify_chat, _) = get_chat(user_id, chat_id)
                vmsgs = verify_chat.get("messages", []) if isinstance(verify_chat, dict) else []
                found = False
                if isinstance(vmsgs, list):
                    for m in vmsgs:
                        if isinstance(m, dict) and m.get("id") == msg_id:
                            found = True
                            break
                if not found:
                    raise RuntimeError("assistant message not visible after save_chat")
            except Exception as e:
                raise RuntimeError(f"post-save verification failed: {e}")

            # Update chat history (best-effort)
            try:
                if isinstance(clean_prompt, str) and clean_prompt and isinstance(pii_parameters, dict):
                    update_chat_history(
                        user_id,
                        chat_id,
                        clean_context=clean_prompt,
                        pii_parameters=pii_parameters,
                    )
            except Exception as e:
                dbg("async_update_chat_history_failed", str(e))

            # Success: clear overlay entry
            _chat_overlay_remove(user_id, chat_id, msg_id)
            try:
                dbg("async_chat_persist_ok", {"user_id": user_id[:16], "chat_id": chat_id[:16], "assistantMessageId": msg_id, "attempt": attempt})
            except Exception:
                pass
            return
        except Exception as e:
            last_err = str(e)
            try:
                dbg("async_chat_persist_failed", {"user_id": user_id[:16], "chat_id": chat_id[:16], "assistantMessageId": msg_id, "attempt": attempt, "error": last_err})
            except Exception:
                pass
            try:
                # Log to Pinata error log too (best-effort)
                elog_on_pinata("/prompt", {"error": last_err, "stage": "async_persist", "attempt": attempt, "chat_id": chat_id, "user_id": user_id})
            except Exception:
                pass
            # Backoff then retry
            delay = min(base_delay_s * (2 ** (attempt - 1)), max_delay_s)
            time.sleep(delay)

    # Exhausted retries; keep overlay so GET /chat remains consistent for a while.
    try:
        dbg("async_chat_persist_gave_up", {"user_id": user_id[:16], "chat_id": chat_id[:16], "assistantMessageId": msg_id, "error": last_err})
    except Exception:
        pass


def _run_with_app_context(app, func, *args, **kwargs):
    """Execute a Pinata-bound call within the Flask application context so it can run in a thread."""
    with app.app_context():
        return func(*args, **kwargs)


ALLOWED_REDIRECT_PREFIXES = (
    "pryvapp://",
    "pryv://",
    "com.pryv.xyz://",
    "https://pryv.xyz",
    "https://app.pryv.xyz",
    "https://pryv.ai",
    "https://app.pryv.ai",
    "https://hostedapp.work",
    "http://127.0.0.1",
    "http://localhost",
)

DEFAULT_PORTAL_RETURN_URL = "https://pryv.xyz/manage"


def validate_redirect_url(url: str | None) -> bool:
    """Whitelist redirect URLs to prevent open-redirect vulnerabilities."""
    if not url or not isinstance(url, str):
        return False

    if any(url.startswith(prefix) for prefix in ALLOWED_REDIRECT_PREFIXES):
        return True

    try:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            return False
        host = parsed.hostname or ""
        return any(
            host == domain or host.endswith(f".{domain}")
            for domain in ("pryv.xyz", "pryv.ai", "hostedapp.work")
        )
    except Exception:
        return False


def is_valid_eth_address(address: str | None) -> bool:
    """
    Check if string is a valid Ethereum address format.
    
    Valid format: 0x followed by 40 hexadecimal characters (42 total).
    Example: 0x817312E75736A5301e44BbD1A5d5377729890a18
    """
    if not address or not isinstance(address, str):
        return False
    if not address.startswith('0x') and not address.startswith('0X'):
        return False
    if len(address) != 42:
        return False
    try:
        int(address, 16)  # Check it's valid hexadecimal
        return True
    except ValueError:
        return False


def create_app():
    # Verify Tesseract is available before starting app
    check_tesseract()
    app = Flask(__name__)
    # Cap request body to prevent overly large JSON payloads from frontend
    # Increased to allow small inline PDFs as base64 for Claude/Grok flows
    app.config["MAX_CONTENT_LENGTH"] = 40 * 1024 * 1024  # 40 MiB
    # Silence Werkzeug/Flask request logs in non-DEBUG environments
    if not DEBUG:
        logging.getLogger("werkzeug").setLevel(logging.ERROR)
        app.logger.setLevel(logging.ERROR)
        app.logger.propagate = False

    # Validate critical environment variables
    required_env_vars = [
        "PNT_GATEWAY_HOST",
        "PNT_JWT",
        "OPENAI_API_KEY",
        "XAI_API_KEY",
        "CLAUDE_API_KEY",
        "GOOGLE_API_KEY",
        "PLAN_MAX_USD_SPENT_FREE",
        "PLAN_MAX_USD_SPENT_BASIC",
        "PLAN_MAX_USD_SPENT_PRO",
    ]

    missing_vars = [var for var in required_env_vars if not os.environ.get(var)]
    if missing_vars:
        dbg(
            f"Missing required environment variables: {', '.join(missing_vars)}"
        )
        dbg("Please check your .env file and ensure all required variables are set.")
        # Don't exit in production, but log the error
        if DEBUG:
            raise EnvironmentError(
                f"Missing required environment variables: {missing_vars}"
            )

    # Restrict CORS to trusted origins only and ensure preflight works for /prompt
    allowed_origins = [
        "http://localhost:8743",
        "http://127.0.0.1:8743",
        "https://pryv.xyz",
        "https://pryv.ai",
    ]
    allowed_origin_patterns = [
        re.compile(r"^https://([a-zA-Z0-9-]+\.)*pryv\.xyz$"),
        re.compile(r"^https://([a-zA-Z0-9-]+\.)*pryv\.ai$"),
        re.compile(r"^https://([a-zA-Z0-9-]+\.)*hostedapp\.work$"),
    ]

    def origin_is_allowed(origin: str | None) -> bool:
        if not origin or not isinstance(origin, str):
            return False
        if origin in allowed_origins:
            return True
        return any(pattern.match(origin) for pattern in allowed_origin_patterns)

    allowed_cors_origins = allowed_origins + allowed_origin_patterns
    CORS(
        app,
        origins=allowed_cors_origins,
        methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization", "X-Request-Id", "Cache-Control"],
        expose_headers=["X-Accel-Buffering", "Cache-Control", "X-Error-Code", "X-Error-Details"],
        supports_credentials=False,
        send_wildcard=False,
        vary_header=True,
    )

    with app.app_context():
        setup_pinata()
    # Presidio dependency checks (spaCy model and Tesseract OCR)
    try:
        pres_deps = {
            "spacy_model": False,
            "tesseract": False,
        }
        # spaCy model
        try:
            import spacy  # type: ignore
            try:
                spacy.load("en_core_web_lg")
                pres_deps["spacy_model"] = True
            except Exception:
                pres_deps["spacy_model"] = False
        except Exception:
            pres_deps["spacy_model"] = False
        # Tesseract available on PATH
        pres_deps["tesseract"] = bool(shutil.which("tesseract"))
        dbg("presidio_deps", pres_deps)
        app.config["PRESIDIO_DEPS"] = pres_deps
    except Exception:
        app.config["PRESIDIO_DEPS"] = {"spacy_model": False, "tesseract": False}
    # Basic request timing for visibility
    @app.before_request
    def _req_timing_start():
        try:
            request._start_time = time.time()
        except Exception:
            pass

    @app.after_request
    def _req_timing_end(response):
        try:
            if hasattr(request, "_start_time"):
                dur_ms = int((time.time() - request._start_time) * 1000)
                dbg("REQ", request.method, request.path, f"{dur_ms}ms")
                # Hint intermediaries/clients to flush early
                if response.mimetype == "application/x-ndjson":
                    response.headers["X-Accel-Buffering"] = "no"
                    response.headers["Cache-Control"] = "no-cache"
        except Exception:
            pass
        return response

    @app.after_request
    def _ensure_cors_headers(response):
        """Apply CORS headers for all routes using the shared allow list."""
        try:
            origin = request.headers.get("Origin")
            if origin_is_allowed(origin):
                response.headers["Access-Control-Allow-Origin"] = origin
                response.headers["Vary"] = "Origin"
                response.headers["Access-Control-Expose-Headers"] = (
                    "X-Accel-Buffering, Cache-Control, X-Error-Code, X-Error-Details"
                )
            if request.method == "OPTIONS":
                requested_headers = request.headers.get(
                    "Access-Control-Request-Headers",
                    "Content-Type, Authorization, X-Request-Id, Cache-Control",
                )
                response.headers["Access-Control-Allow-Methods"] = "GET, POST, DELETE, OPTIONS"
                response.headers["Access-Control-Allow-Headers"] = requested_headers
                response.headers["Access-Control-Max-Age"] = "600"
        except Exception:
            pass
        return response

    # Return JSON on too-large requests
    @app.errorhandler(413)
    def request_entity_too_large(e):
        return {"error": "Request entity too large"}, 413

    # Log loaded Stripe signing secret(s) and verification mode at startup (masked)
    try:
        from pinata import STRIPE_WEBHOOK_SECRET

        secret_env = STRIPE_WEBHOOK_SECRET or ""
        parts = [p.strip() for p in secret_env.split(",") if p and p.strip()]
        def _mask_tail(s: str) -> str:
            return ("…" + s[-6:]) if isinstance(s, str) and len(s) > 6 else "…"
        masked = ",".join([_mask_tail(p) for p in parts]) if parts else None
        enforce_verification = not DEBUG
        secret_len = len(secret_env)
        last_char_code = ord(secret_env[-1]) if secret_env else None
        dbg_stripe(
            "🔐 Stripe webhook startup config",
            {
                "debug": DEBUG,
                "enforce_verification": enforce_verification,
                "secret_present": bool(secret_env),
                "secret_masked": masked,
                "secret_length": secret_len,
                "secret_last_char_code": last_char_code,
            },
        )
    except Exception:
        pass

    # =========================================================================
    # region HTML
    # =========================================================================

    @app.route("/")
    def index():
        return render_template("index.html", debug=DEBUG)

    @app.errorhandler(404)
    def page_not_found(err):
        return (
            """
                <p style='font-family: "San Francisco", "Helvetica Neue", "Segoe UI", Calibri, Ubuntu, "Liberation Sans", sans-serif;'>
                    Not Found
                </p>
            """,
            404,
        )

    @app.errorhandler(Exception)
    def all_other_errors(err):
        if DEBUG:
            # Re-raise so Flask's debugger renders the error page properly in development
            raise err

        code = getattr(err, "code", 500)
        return (
            """
                <p style='font-family: "San Francisco", "Helvetica Neue", "Segoe UI", Calibri, Ubuntu, "Liberation Sans", sans-serif;'>
                    Error
                </p>
            """,
            code,
        )

    @app.route("/network-hardening-playbook.md")
    def serve_playbook():
        """Serve the network hardening playbook documentation"""
        return send_file("network-hardening-playbook.md", mimetype="text/markdown")

    @app.get("/health/presidio")
    def health_presidio():
        """Report availability of spaCy model and Tesseract for PII redaction."""
        try:
            deps = app.config.get("PRESIDIO_DEPS") or {"spacy_model": False, "tesseract": False}
            return {
                "spacyModel": bool(deps.get("spacy_model")),
                "tesseract": bool(deps.get("tesseract")),
            }, 200
        except Exception:
            return {"spacyModel": False, "tesseract": False}, 200

    # =========================================================================
    # region User
    # =========================================================================

    @app.get("/user-hash")
    @proper_casings
    def get_uh(*args, **kwargs):
        wallet_address = request.args.get("walletAddress")
        message = request.args.get("message")
        signature = request.args.get("signature")

        if (
            not isinstance(wallet_address, str)
            or not isinstance(message, str)
            or not isinstance(signature, str)
        ):
            return {"error": "Missing or invalid parameters."}, 400

        # Debug logging
        dbg("[AUTH] Verifying signature", {
            "wallet": wallet_address,
            "message": message,
            "sig_length": len(signature),
            "sig_preview": signature[:66] + "..." if len(signature) > 66 else signature,
            "sig_ending": "..." + signature[-66:] if len(signature) > 66 else signature
        })

        is_verified = verify_signature(message, signature, wallet_address)

        if not is_verified:
            dbg("[AUTH] ❌ Verification failed", {
                "wallet": wallet_address,
                "sig_length": len(signature)
            })
            return {"error": "Failed to verify."}, 403

        user_hash = salt_wallet_address(wallet_address)

        return {"user_hash": user_hash}, 200

    @app.get("/user")
    def get_u():
        user_hash = request.args.get("userHash")
        
        # If userHash looks like a wallet address, hash it to match stored user format
        if user_hash and user_hash.startswith("0x") and len(user_hash) == 42:
            user_hash = salt_wallet_address(user_hash.lower())
        
        (user, _) = get_user(user_hash)

        public_user = {}
        public_user["tier"] = user["tier"]
        public_user["requestsLeft"] = {}

        # Add spending info for the current period
        plan_limit = plans[user["tier"]]["max_usd_spent"]
        usd_spent = user["usd_spent_in_period"]
        usd_left = max(plan_limit - usd_spent, 0)
        current_time_in_period = now() - user["period_begin_time"]
        time_until_reset = max(MONTH_MILLISECONDS - current_time_in_period, 0)
        days_until_reset = round(time_until_reset / 1000 / 60 / 60 / 24, 1)

        public_user["usdSpentInPeriod"] = usd_spent
        public_user["maxUsdSpent"] = plan_limit
        public_user["usdLeftInPeriod"] = usd_left
        public_user["timeUntilReset"] = time_until_reset
        public_user["daysUntilReset"] = days_until_reset

        # Calculate requests left for each model with at least one request made
        for model_id in user["requests_by_model"]:
            value = user["requests_by_model"][model_id]
            if value > 0:
                public_user["requestsLeft"][model_id] = calc_requests_left(
                    user,
                    model_id,
                )

        resp = Response(
            json.dumps({"user": public_user}),
            mimetype="application/json"
        )
        # Prevent caching of sensitive user data
        resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private, max-age=0"
        resp.headers["Pragma"] = "no-cache"
        resp.headers["Expires"] = "0"
        return resp, 200

    @app.delete("/account")
    @proper_casings
    def delete_account(json_data: dict):
        """
        Completely delete a user account and all associated data.
        
        This endpoint performs a comprehensive deletion of:
        - All chat messages and conversations
        - Chat history
        - User subscription records
        - User profile/account data
        
        Required fields:
            - userId: Hashed user ID (not raw wallet address)
        
        Optional fields:
            - confirm: Must be "DELETE" to confirm deletion (safety measure)
        
        Returns:
            - 200: Deletion summary with details
            - 400: Invalid request (missing userId, invalid format, etc.)
            - 500: Server error during deletion
        """
        from pinata import delete_user_account
        
        user_id = json_data.get("user_id") or json_data.get("userId")
        confirm = json_data.get("confirm", "")
        
        # If userId looks like a wallet address, hash it to match stored format
        if user_id and user_id.startswith("0x") and len(user_id) == 42:
            user_id = salt_wallet_address(user_id.lower())
            dbg(f"🔄 Converted wallet address to hashed user_id for account deletion")
        
        if not user_id or not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
            dbg(f"❌ DELETE /account: Missing or invalid userId")
            return {"error": "userId is required and must be a valid user ID"}, 400
        
        # Optional confirmation check (can be removed if not needed)
        if confirm and confirm != "DELETE":
            dbg(f"❌ DELETE /account: Invalid confirmation value")
            return {
                "error": "To confirm deletion, set 'confirm' field to 'DELETE'",
                "hint": "This is a safety measure to prevent accidental deletions"
            }, 400
        
        dbg(f"🗑️ DELETE /account: Starting account deletion for user_id={user_id[:16]}...")
        
        try:
            result = delete_user_account(user_id)
            
            if result["success"]:
                dbg(f"✅ DELETE /account: Successfully deleted account for user_id={user_id[:16]}...")
                return {
                    "success": True,
                    "message": "Account and all associated data have been deleted",
                    "deleted": result["deleted"]
                }, 200
            else:
                dbg(f"⚠️ DELETE /account: Deletion completed with errors for user_id={user_id[:16]}...")
                return {
                    "success": False,
                    "message": "Account deletion completed with some errors",
                    "deleted": result["deleted"],
                    "errors": result["errors"]
                }, 200  # Still return 200 as partial deletion may have occurred
                
        except ValueError as e:
            dbg(f"❌ DELETE /account: Validation error: {e}")
            return {"error": str(e)}, 400
        except Exception as e:
            dbg(f"❌ DELETE /account: Unexpected error: {e}")
            elog_on_pinata(
                request.path,
                {
                    "error": str(e),
                    "user_id": user_id[:16] + "..." if user_id else None,
                    "operation": "delete_account"
                }
            )
            return {
                "error": "An error occurred while deleting the account",
                "details": str(e) if DEBUG else "Internal server error"
            }, 500

    # =========================================================================
    # region Chat
    # =========================================================================

    def resolve_image_url(image_item: dict | None) -> str | None:
        """Try multiple keys and fallbacks to derive the canonical image URL."""
        if not isinstance(image_item, dict):
            return None

        # Direct URL-like properties
        for field in ("url", "uri", "imageUrl", "image_url", "imageURL"):
            value = image_item.get(field)
            if isinstance(value, str) and value:
                return value

        # Data URI variants
        for field in ("dataUri", "dataURI", "data_uri", "dataUrl", "data_url", "dataURL"):
            data_uri = image_item.get(field)
            if isinstance(data_uri, str) and data_uri:
                return data_uri

        # Raw base64 payloads: convert to data URI when possible
        for field in ("data", "base64", "b64", "content"):
            payload = image_item.get(field)
            if isinstance(payload, str) and payload:
                if payload.startswith("data:"):
                    return payload
                mime = image_item.get("mimeType") or image_item.get("mime") or "application/octet-stream"
                return f"data:{mime};base64,{payload}"

        return None

    def describe_image_item(image_item: dict | None) -> dict:
        """Return a small diagnostic map describing the received image entry."""
        info = {"type": type(image_item).__name__}
        if not isinstance(image_item, dict):
            return info
        info["keys"] = sorted(image_item.keys())
        url = resolve_image_url(image_item)
        if url:
            scheme = "data" if url.startswith("data:") else "https" if url.startswith("https://") else "http" if url.startswith("http://") else "other"
            info.update(
                {
                    "resolvedKind": scheme,
                    "resolvedLen": len(url),
                    "hasMime": bool(image_item.get("mimeType") or image_item.get("mime")),
                }
            )
        else:
            info["resolvedKind"] = None
        return info

    @app.route("/prompt", methods=["OPTIONS"])
    def prompt_preflight():
        # Explicit preflight handler for browsers
        origin = request.headers.get("Origin")
        resp = Response("", status=204)
        if origin_is_allowed(origin):
            resp.headers["Access-Control-Allow-Origin"] = origin
            resp.headers["Vary"] = "Origin"
        resp.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
        req_headers = request.headers.get("Access-Control-Request-Headers", "Content-Type, Authorization, X-Request-Id")
        resp.headers["Access-Control-Allow-Headers"] = req_headers
        resp.headers["Access-Control-Max-Age"] = "600"
        return resp

    @app.post("/prompt")
    def prompt():
        t0 = time.time()
        
        # Helper to log and return uniform error responses for validation issues
        def log_and_return_error(message: str, code: str | None = None, extra: dict | None = None, status: int = 400):
            try:
                payload = {"error": message}
                if code is not None:
                    payload["code"] = code
                if isinstance(extra, dict) and extra:
                    payload["details"] = extra
                dbg("prompt_validation_error", payload)
                try:
                    # Ensure visibility even when DEBUG is off
                    current_app.logger.error({"prompt_validation_error": payload})
                except Exception:
                    pass
            except Exception:
                pass
            try:
                # Include error code/details as headers for easier debugging client-side
                resp = Response(json.dumps(payload), status=status, mimetype="application/json")
                if code is not None:
                    resp.headers["X-Error-Code"] = str(code)
                if isinstance(extra, dict) and extra:
                    # Truncate details header to avoid overly large headers
                    details_str = json.dumps(extra, ensure_ascii=False)
                    resp.headers["X-Error-Details"] = details_str[:512]
                return resp
            except Exception:
                return payload, status
        # Rate limiting check (basic implementation)
        client_ip = request.environ.get("HTTP_X_FORWARDED_FOR", request.remote_addr)
        if not client_ip or client_ip in ["127.0.0.1", "localhost"]:
            client_ip = request.environ.get("HTTP_X_REAL_IP", request.remote_addr)

        # Additional content-type validation
        if not request.is_json:
            return log_and_return_error(
                "Content-Type must be application/json",
                code="INVALID_CONTENT_TYPE",
            )

        json_data = snakeize_json(request.get_json(silent=True) or {})

        if (
            "message" not in json_data
            or "model_id" not in json_data
            or "user_id" not in json_data
            or "chat_id" not in json_data
        ):
            present = list(json_data.keys())
            return log_and_return_error(
                "Missing parameters.",
                code="MISSING_PARAMETERS",
                extra={
                    "presentKeys": present,
                    "requires": ["message", "modelId", "userId", "chatId"],
                },
            )

        user_message = json_data["message"]

        if (
            not isinstance(user_message, dict)
            or "id" not in user_message
            or "content" not in user_message
            or "role" not in user_message
            or "created_at" not in user_message
        ):
            present_msg = list(user_message.keys()) if isinstance(user_message, dict) else []
            return log_and_return_error(
                'Missing parameters in "message".',
                code="MISSING_MESSAGE_FIELDS",
                extra={
                    "presentMessageKeys": present_msg,
                    "requires": ["id", "content", "role", "createdAt"],
                },
            )

        user_message_id = user_message["id"]
        user_message_content = user_message["content"]
        user_message_role = user_message["role"]
        user_message_created_at = user_message["created_at"]
        #
        # Ensure clean_prompt exists regardless of downstream branches
        clean_prompt = user_message_content
        new_pii_parameters: dict[str, str] = {}
        #
        model_id = json_data["model_id"]
        user_id = json_data["user_id"]
        chat_id = json_data["chat_id"]

        # Backward compatibility: map legacy Gemini 2.5 model IDs to Gemini 3
        # (we no longer advertise/allowlist Gemini 2.5 in `models.py`).
        legacy_model_id = None
        if model_id in ("gemini-2.5-pro", "gemini-2.5-flash"):
            legacy_model_id = model_id
            model_id = "gemini-3-pro-preview"
            try:
                dbg(
                    "model_id_legacy_alias",
                    {"from": legacy_model_id, "to": model_id, "endpoint": "/prompt"},
                )
            except Exception:
                pass

        # Parse skipPiiRedaction parameter (frontend-controlled PII redaction toggle)
        # Supports both boolean (skip all) or object format { text?: bool, pdf?: bool, image?: bool }
        skip_pii_param = json_data.get("skip_pii_redaction")
        skip_pii_text = False
        skip_pii_pdf = False
        skip_pii_image = False  # Default to False (apply image redaction) to maintain current behavior
        
        if skip_pii_param is not None:
            if isinstance(skip_pii_param, bool):
                # Boolean format: apply to all types
                skip_pii_text = skip_pii_param
                skip_pii_pdf = skip_pii_param
                skip_pii_image = skip_pii_param
            elif isinstance(skip_pii_param, dict):
                # Object format: granular control
                skip_pii_text = skip_pii_param.get("text", False)
                skip_pii_pdf = skip_pii_param.get("pdf", False)
                skip_pii_image = skip_pii_param.get("image", False)
        
        # Parse piiEntities parameter (specify which PII entity types to redact)
        # If not provided, uses default list of 14 entity types
        pii_entities = json_data.get("pii_entities")
        if isinstance(pii_entities, list) and pii_entities:
            # Validate that entities are strings
            pii_entities = [str(e).strip().upper() for e in pii_entities if isinstance(e, str) and e.strip()]
        else:
            pii_entities = None  # Will use default list

        # Enhanced input validation
        if (
            not isinstance(user_message_id, str)
            or not isinstance(user_message_content, str)
            or not isinstance(user_message_role, str)
            or not isinstance(user_message_created_at, int)
            or len(user_message_id) < MIN_UUID_LENGTH
            or len(user_message_content) > MAX_USER_PROMPT_LENGTH
            or len(user_message_content.strip()) == 0  # Prevent empty prompts
            or not user_message_role in ("user", "assistant")
            or user_message_created_at < MIN_CREATION_TIME
            #
            or not isinstance(user_id, str)
            or not isinstance(chat_id, str)
            or len(user_id) < MIN_USER_ID_LENGTH
            or len(chat_id) < MIN_UUID_LENGTH
            # Additional model validation
            or model_id not in models
        ):
            reasons: list[str] = []
            try:
                if not isinstance(user_message_id, str):
                    reasons.append("MESSAGE_ID_NOT_STRING")
                if isinstance(user_message_id, str) and len(user_message_id) < MIN_UUID_LENGTH:
                    reasons.append("MESSAGE_ID_TOO_SHORT")
                if not isinstance(user_message_content, str):
                    reasons.append("CONTENT_NOT_STRING")
                if isinstance(user_message_content, str) and len(user_message_content) > MAX_USER_PROMPT_LENGTH:
                    reasons.append("CONTENT_TOO_LONG")
                if isinstance(user_message_content, str) and len(user_message_content.strip()) == 0:
                    reasons.append("CONTENT_EMPTY")
                if not isinstance(user_message_role, str):
                    reasons.append("ROLE_NOT_STRING")
                if isinstance(user_message_role, str) and user_message_role not in ("user", "assistant"):
                    reasons.append("ROLE_INVALID")
                if not isinstance(user_message_created_at, int):
                    reasons.append("CREATED_AT_NOT_INT")
                if isinstance(user_message_created_at, int) and user_message_created_at < MIN_CREATION_TIME:
                    reasons.append("CREATED_AT_TOO_OLD")
                if not isinstance(user_id, str):
                    reasons.append("USER_ID_NOT_STRING")
                if isinstance(user_id, str) and len(user_id) < MIN_USER_ID_LENGTH:
                    reasons.append("USER_ID_TOO_SHORT")
                if not isinstance(chat_id, str):
                    reasons.append("CHAT_ID_NOT_STRING")
                if isinstance(chat_id, str) and len(chat_id) < MIN_UUID_LENGTH:
                    reasons.append("CHAT_ID_TOO_SHORT")
                if model_id not in models:
                    reasons.append("MODEL_ID_UNKNOWN")
            except Exception:
                pass
            return log_and_return_error(
                "Invalid parameters.",
                code="INVALID_PARAMETERS",
                extra={
                    "reasons": reasons,
                    "modelId": model_id,
                },
            )

        # Normalize user_id: if an ETH address is provided, convert to our salted user hash
        if isinstance(user_id, str) and user_id.startswith("0x") and len(user_id) == 42:
            user_id = salt_wallet_address(user_id)

        # Optional variables
        context = json_data.get("context")
        urls = json_data.get("urls")  # optional list of URLs for Gemini URL Context
        #
        if not isinstance(context, str):
            context = None
        else:
            # No char-based trim here; token-based trimming happens in ai_functions
            pass
        if not isinstance(urls, list):
            urls = None

        # Testing variables
        no_save = json_data.get("no_save")
        no_pii_redaction = json_data.get("no_pii_redaction")
        #
        if not isinstance(no_save, bool):
            no_save = False
        if not isinstance(no_pii_redaction, bool):
            no_pii_redaction = False

        # Get user and chat concurrently to hide Pinata latency without touching privacy logic
        t_get_user_chat0 = time.time()
        app_ref = current_app._get_current_object()
        user_future = PROMPT_FETCH_EXECUTOR.submit(
            _run_with_app_context,
            app_ref,
            get_user,
            user_id,
        )
        chat_future = PROMPT_FETCH_EXECUTOR.submit(
            _run_with_app_context,
            app_ref,
            get_chat,
            user_id,
            chat_id,
        )

        try:
            (user, old_user_file_id) = user_future.result()
            (chat, old_chat_file_id) = chat_future.result()
        except Exception as e:
            dbg("concurrent_get_user_chat_failed", str(e))
            (user, old_user_file_id) = get_user(user_id)
            (chat, old_chat_file_id) = get_chat(user_id, chat_id)

        dbg("/prompt phase", "get_user_chat_ms", int((time.time() - t_get_user_chat0) * 1000))
        limit = plans[user["tier"]]["max_usd_spent"]

        # Save user message
        if not no_save:
            t_save_user_msg0 = time.time()
            chat["messages"].append(user_message)
            old_chat_file_id = save_chat(
                chat,
                user_id,
                chat_id,
                old_chat_file_id,
            )
            dbg("/prompt phase", "save_user_msg_ms", int((time.time() - t_save_user_msg0) * 1000))

        pii_parameters: dict[str, str] = chat.get("pii_parameters") or {}

        # Attempt anonymization; JSON-preserving mode (optional) or classic placeholder mode
        clean_prompt = user_message_content
        new_pii_parameters: dict[str, str] = {}
        used_json_presidio = False
        t_an0 = time.time()
        try:
            dbg(
                "privacy_step",
                {
                    "step": "prompt_privacy_begin",
                    "json_mode_enabled": os.environ.get("PII_JSON_MODE", "0") == "1",
                    "no_pii_redaction": no_pii_redaction,
                },
            )
        except Exception:
            pass
        try:
            # Skip JSON mode PII redaction if no_pii_redaction env var is set OR skip_pii_text flag is set
            if not no_pii_redaction and not skip_pii_text and os.environ.get("PII_JSON_MODE", "0") == "1":
                try:
                    obj = json.loads(user_message_content)
                except Exception:
                    obj = None
                if obj is not None:
                    try:
                        from utils import anonymize_json_strings
                        # Use frontend-provided entities if available, else check env var
                        if pii_entities is not None:
                            entities = pii_entities
                        else:
                            ents_env = os.environ.get("PII_ENTITIES")
                            entities = [e.strip() for e in ents_env.split(",")] if isinstance(ents_env, str) and ents_env.strip() else None
                        try:
                            st_env = os.environ.get("PII_SCORE_THRESHOLD")
                            st_val = float(st_env) if st_env is not None else None
                        except Exception:
                            st_val = None
                        red = anonymize_json_strings(obj, entities=entities, score_threshold=st_val)
                        clean_prompt = json.dumps(red, ensure_ascii=False)
                        new_pii_parameters = {}
                        used_json_presidio = True
                        try:
                            dbg(
                                "privacy_step",
                                {
                                    "step": "prompt_privacy_json_mode_complete",
                                    "elapsed_ms": int((time.time() - t_an0) * 1000),
                                },
                            )
                        except Exception:
                            pass
                    except Exception as e:
                        dbg("anonymize_json_strings failed", e)
                        used_json_presidio = False
            # Skip text PII redaction if no_pii_redaction env var is set OR skip_pii_text flag is set
            if not used_json_presidio and not no_pii_redaction and not skip_pii_text:
                t_an_text = time.time()
                # Pass frontend-provided entities to anonymize_prompt (or None to use defaults)
                analysis = anonymize_prompt(user_message_content, entities=pii_entities)
                clean_prompt = analysis.get("clean_prompt", user_message_content)
                new_pii_parameters = analysis.get("pii_parameters", {}) or {}
                try:
                    dbg(
                        "privacy_step",
                        {
                            "step": "prompt_privacy_placeholder_mode_complete",
                            "elapsed_ms": int((time.time() - t_an_text) * 1000),
                            "placeholders_created": len(new_pii_parameters),
                        },
                    )
                except Exception:
                    pass
        except Exception as e:
            dbg("anonymize_prompt failed", e)
            clean_prompt = user_message_content
            new_pii_parameters = {}

        # Merge the new PII parameters with the pre-existing ones from chat.
        # Take into account whether a label already exists, e.g. PERSON_1,
        # and if it does not correspond to one and same string, alter
        # all new mentions of already taken PII placeholder to a new one.
        #
        # First, create a dict of types of placeholders available and their max Nr.
        existing_placeholder_types = {}
        for placeholder in pii_parameters:
            (ph_type, nr) = split_pii_placeholder(placeholder)
            existing_placeholder_types[ph_type] = max(
                existing_placeholder_types.get(ph_type, 0),
                nr,
            )
        #
        # Next, merge new PII parameters with pii_parameters, in the proper way,
        # and modify prompt if necessary.
        for new_pii_placeholder, pii in new_pii_parameters.items():
            (ph_type, _) = split_pii_placeholder(new_pii_placeholder)
            is_new = ph_type not in existing_placeholder_types

            if is_new:
                pii_parameters[new_pii_placeholder] = pii
            else:
                new_label_text = ""

                # Attempt to find corresponding string value
                for existing_ph, existing_pii in pii_parameters.items():
                    if pii.lower() == existing_pii.lower():
                        new_label_text = existing_ph

                # Make a new increment, if did not find same PII value
                if not new_label_text:
                    # Fix Nr.
                    new_nr = existing_placeholder_types[ph_type] + 1
                    new_label_text = make_pii_placeholder(ph_type, new_nr)

                # Add and modify data
                pii_parameters[new_label_text] = pii
                clean_prompt = multireplace(
                    clean_prompt,
                    {new_pii_placeholder: new_label_text},
                )

        # Reset hiding PII if env var or frontend flag indicates to skip text redaction
        if no_pii_redaction or skip_pii_text:
            clean_prompt = user_message_content

        # Parse tools/images/pdfs AFTER we have clean_prompt, and build content_for_model
        tools = json_data.get("tools")  # e.g., ["web_search"] or [{"type": "web_search"}]
        images = json_data.get("images")  # e.g., [{"url": str, "detail": "auto"|"low"|"high"}]
        pdfs = json_data.get("pdfs")  # e.g., [{"base64": str, "file_name"?: str}]
        attachment_ids = json_data.get("attachment_ids")  # OpenAI Files flow

        # Image diagnostics and vision capability guard
        try:
            model_info = models.get(model_id, {})
            provider = model_info.get("provider")
            images_count = len(images) if isinstance(images, list) else 0
            first_url = None
            if images_count > 0:
                first_url = resolve_image_url(images[0])
            first_kind = None
            first_len = None
            if isinstance(first_url, str):
                if first_url.startswith("data:"):
                    first_kind = "data"
                elif first_url.startswith("https://"):
                    first_kind = "https"
                elif first_url.startswith("http://"):
                    first_kind = "http"
                else:
                    first_kind = "other"
                first_len = len(first_url)
            dbg(
                "vision_in",
                {
                    "model_id": model_id,
                    "provider": provider,
                    "images_count": images_count,
                    "first_kind": first_kind,
                    "first_len": first_len,
                },
            )
            # Allow images for OpenAI, xAI, and Anthropic providers
            if images_count > 0 and provider not in ("openai", "xai", "anthropic"):
                dbg(
                    "vision_reject",
                    {
                        "reason": "model does not support vision",
                        "model_id": model_id,
                        "provider": provider,
                    },
                )
                return log_and_return_error(
                    "model does not support vision",
                    code="MODEL_NOT_VISION_CAPABLE",
                    extra={"modelId": model_id, "provider": provider},
                )
            # Strict validation for images shape and limits
            if images_count > 0:
                if not isinstance(images, list) or images_count > 5:
                    dbg("vision_invalid", {"reason": "too many images", "count": images_count})
                    return log_and_return_error(
                        "too many images",
                        code="TOO_MANY_IMAGES",
                        extra={"max": 5, "count": images_count},
                    )
                for img in images:
                    if not isinstance(img, dict):
                        dbg("vision_invalid", {"reason": "invalid image item", "itemType": type(img).__name__})
                        return log_and_return_error("invalid image item", code="INVALID_IMAGE_ITEM")
                    dbg("vision_image_item", describe_image_item(img))
                    url = resolve_image_url(img)
                    detail = img.get("detail")
                    if not isinstance(url, str) or not url:
                        dbg("vision_invalid", {"reason": "missing image url"})
                        return log_and_return_error("image url missing", code="MISSING_IMAGE_URL")
                    if detail is not None and detail not in ("low", "high", "auto"):
                        dbg("vision_invalid", {"reason": "invalid image detail", "detail": detail})
                        return log_and_return_error("invalid image detail", code="INVALID_IMAGE_DETAIL")
                    if url.startswith("data:"):
                        from utils import estimate_data_uri_bytes
                        estimated = estimate_data_uri_bytes(url)
                        # 1.5 MiB per-plan; overall 2 MiB request guard remains
                        if estimated <= 0 or estimated > 1_500_000:
                            dbg("vision_invalid", {"reason": "image too large", "estimated": max(0, estimated)})
                            return log_and_return_error(
                                "image too large",
                                code="IMAGE_TOO_LARGE",
                                extra={"estimatedBytes": max(0, estimated), "limitBytes": 1_500_000},
                                status=413,
                            )
                    elif url.startswith("https://"):
                        if len(url) > 8192:
                            dbg("vision_invalid", {"reason": "image url too long", "length": len(url)})
                            return log_and_return_error(
                                "image url too long",
                                code="IMAGE_URL_TOO_LONG",
                                extra={"length": len(url), "max": 8192},
                            )
                    else:
                        dbg("vision_invalid", {"reason": "unsupported image url scheme"})
                        return log_and_return_error(
                            "unsupported image url scheme",
                            code="UNSUPPORTED_IMAGE_URL_SCHEME",
                        )
        except Exception:
            pass

        # Normalize tools to Responses API format
        normalized_tools = None
        if isinstance(tools, list) and tools:
            normalized_tools = []
            for t in tools:
                if isinstance(t, dict) and t.get("type"):
                    normalized_tools.append({"type": t.get("type")})
                elif isinstance(t, str):
                    normalized_tools.append({"type": t})

        # Redact PII from images unless skip_pii_image flag is set
        # Redaction can be controlled by frontend via skipPiiRedaction parameter
        if not skip_pii_image and isinstance(images, list) and images:
            from utils import data_url_to_base64, parts_to_data_url, redact_image_with_style, fetch_image_to_base64
            redacted_images = []
            for img in images:
                if not isinstance(img, dict):
                    redacted_images.append(img)
                    continue
                url = resolve_image_url(img)
                if isinstance(url, str):
                    if url.startswith("data:"):
                        b64, media_type = data_url_to_base64(url)
                        if b64 and media_type and media_type in ("image/png", "image/jpeg", "image/jpg", "image/webp"):
                            try:
                                # Pass frontend-provided entities to redact_image_with_style (or None to use defaults)
                                rb64 = redact_image_with_style(b64, style="enforced", entities=pii_entities)
                                # Compress for xAI to avoid 20 MiB limit (redaction converts to PNG which can be 5-10x larger)
                                if provider == "xai":
                                    dbg("xai_compression_start_data", {"image_size_before_b64": len(rb64), "provider": provider})
                                    try:
                                        from ai_functions import validate_and_compress_image_for_xai
                                        rb64_compressed = validate_and_compress_image_for_xai(rb64)
                                        dbg("xai_compression_complete_data", {"image_size_after_b64": len(rb64_compressed)})
                                        rb64 = rb64_compressed
                                        media_type = "image/jpeg"  # compression converts to JPEG
                                    except Exception as comp_err:
                                        dbg("xai_compression_failed_data", {"error": str(comp_err), "error_type": type(comp_err).__name__})
                                        # Continue with uncompressed image on error
                                img = {**img, "url": parts_to_data_url(media_type, rb64)}
                            except Exception as e:
                                # Image redaction failed - reject request if redaction was requested
                                return log_and_return_error(
                                    f"Image PII redaction failed: {str(e)}",
                                    code="IMAGE_REDACTION_FAILED"
                                )
                    elif url.startswith("https://"):
                        try:
                            b64, media_type = fetch_image_to_base64(url)
                            if b64 and media_type and media_type in ("image/png", "image/jpeg", "image/jpg", "image/webp"):
                                # Pass frontend-provided entities to redact_image_with_style (or None to use defaults)
                                rb64 = redact_image_with_style(b64, style="enforced", entities=pii_entities)
                                # Compress for xAI to avoid 20 MiB limit (redaction converts to PNG which can be 5-10x larger)
                                if provider == "xai":
                                    dbg("xai_compression_start_https", {"image_size_before_b64": len(rb64), "provider": provider})
                                    try:
                                        from ai_functions import validate_and_compress_image_for_xai
                                        rb64_compressed = validate_and_compress_image_for_xai(rb64)
                                        dbg("xai_compression_complete_https", {"image_size_after_b64": len(rb64_compressed)})
                                        rb64 = rb64_compressed
                                        media_type = "image/jpeg"  # compression converts to JPEG
                                    except Exception as comp_err:
                                        dbg("xai_compression_failed_https", {"error": str(comp_err), "error_type": type(comp_err).__name__})
                                        # Continue with uncompressed image on error
                                img = {**img, "url": parts_to_data_url(media_type, rb64)}
                        except Exception as e:
                            return log_and_return_error(
                                f"Image fetch/redaction failed: {str(e)}",
                                code="IMAGE_REDACTION_FAILED"
                            )
                redacted_images.append(img)
            images = redacted_images

        # Build multimodal content parts when images provided; will augment with PDFs below
        content_for_model = clean_prompt
        if isinstance(images, list) and images:
            parts = [{"type": "input_text", "text": clean_prompt}]
            for img in images:
                url = (img or {}).get("url") if isinstance(img, dict) else None
                if isinstance(url, str) and url:
                    detail = (img or {}).get("detail") if isinstance(img, dict) else None
                    parts.append({
                        "type": "input_image",
                        "image_url": url,
                        "detail": detail or "auto",
                    })
            # Only switch to content parts if we added at least one image
            if len(parts) > 1:
                content_for_model = parts

        # Validate and normalize PDFs
        try:
            model_info = models.get(model_id, {})
            provider = model_info.get("provider")
            dbg("pdfs_inbound", {
                "present": isinstance(pdfs, list),
                "count": (len(pdfs) if isinstance(pdfs, list) else 0),
                "provider": provider,
            })
            # OpenAI now supports inline PDFs via input_file format (converted in ai_functions.py)
            if pdfs is not None and provider not in ("anthropic", "xai", "openai", "google"):
                return log_and_return_error(
                    "model does not support pdfs",
                    code="MODEL_NOT_PDF_CAPABLE",
                    extra={"modelId": model_id, "provider": provider},
                )


            # Basic shape validation
            if pdfs is not None:
                if not isinstance(pdfs, list):
                    return log_and_return_error("pdfs must be an array", code="PDFS_NOT_ARRAY")
                if len(pdfs) > 3:
                    return log_and_return_error("too many pdfs", code="TOO_MANY_PDFS", extra={"max": 3})
                from utils import decode_base64_to_bytes, estimate_pdf_pages_from_bytes
                total_bytes = 0
                items_meta = []
                pdfs_diag: list[dict] = []
                for item in pdfs:
                    is_dict = isinstance(item, dict)
                    base64_val = (item or {}).get("base64") if is_dict else None
                    # Accept snakeized key as fallback (compat with snakeize_json)
                    if base64_val is None and is_dict:
                        base64_val = item.get("base_64")
                    is_str = isinstance(base64_val, str)
                    # Quick heuristics to aid debugging, without logging content
                    looks_like_data_url = False
                    b64_len = 0
                    try:
                        if is_str and isinstance(base64_val, str):
                            s = base64_val.strip()
                            looks_like_data_url = s.lower().startswith("data:") or ("base64," in s[:128])
                            b64_len = len(s)
                    except Exception:
                        pass
                    if not is_dict or not is_str:
                        try:
                            pdfs_diag.append({
                                "isDict": is_dict,
                                "hasBase64": bool(base64_val is not None),
                                "isString": is_str,
                                "dataUrlPrefix": looks_like_data_url,
                                "base64Len": b64_len,
                            })
                        except Exception:
                            pass
                        return log_and_return_error(
                            "invalid pdf item",
                            code="INVALID_PDF_ITEM",
                            extra={"pdfsDiag": pdfs_diag[:3]},
                        )
                    b = decode_base64_to_bytes(base64_val)  # may raise
                    size_b = len(b)
                    total_bytes += size_b
                    est_pages = estimate_pdf_pages_from_bytes(b)
                    items_meta.append({"sizeBytes": size_b, "estimatedPages": est_pages})
                    try:
                        pdfs_diag.append({
                            "isDict": True,
                            "hasBase64": True,
                            "isString": True,
                            "dataUrlPrefix": looks_like_data_url,
                            "base64Len": b64_len,
                            "decodedBytes": size_b,
                            "estimatedPages": est_pages,
                        })
                    except Exception:
                        pass
                    if provider == "anthropic":
                        # Guardrails per Anthropic limits
                        if size_b > 32 * 1024 * 1024:
                            dbg("pdfs_anthropic_too_large", {"sizeBytes": size_b})
                            return log_and_return_error(
                                "pdf too large for anthropic",
                                code="PDF_TOO_LARGE",
                                extra={"limitBytes": 32 * 1024 * 1024},
                                status=413,
                            )
                        if est_pages > 100:
                            dbg("pdfs_anthropic_too_many_pages", {"estimatedPages": est_pages})
                            return log_and_return_error(
                                "too many pdf pages for anthropic",
                                code="PDF_TOO_MANY_PAGES",
                                extra={"max": 100, "estimated": est_pages},
                            )
                    if provider == "google":
                        # Gemini has a 20MB total request limit; base64 adds ~33% overhead
                        # Enforce ~15MB raw PDF limit to stay within bounds
                        if size_b > 15 * 1024 * 1024:
                            dbg("pdfs_gemini_too_large", {"sizeBytes": size_b})
                            return log_and_return_error(
                                "pdf too large for gemini",
                                code="PDF_TOO_LARGE",
                                extra={"limitBytes": 15 * 1024 * 1024},
                                status=413,
                            )
                # Also respect request cap (app MAX_CONTENT_LENGTH is higher now)
                if total_bytes > 35 * 1024 * 1024:
                    dbg("pdfs_combined_too_large", {"totalBytes": total_bytes})
                    return log_and_return_error(
                        "combined pdfs too large",
                        code="PDFS_TOO_LARGE",
                        extra={"limitBytes": 35 * 1024 * 1024},
                        status=413,
                    )
                dbg("pdfs_validated", {"count": len(pdfs), "totalBytes": total_bytes, "items": items_meta})
                try:
                    dbg("pdfs_diag", pdfs_diag)
                except Exception:
                    pass

                # Apply PDF redaction before use unless skip_pii_pdf flag is set
                # Redaction can be controlled by frontend via skipPiiRedaction parameter
                if not skip_pii_pdf and isinstance(pdfs, list) and pdfs:
                    PII_STYLE = os.environ.get("PII_STYLE", "placeholders")
                    from utils import redact_pdf_base64
                    redacted_list = []
                    for idx, item in enumerate(pdfs):
                        if not isinstance(item, dict):
                            redacted_list.append(item)
                            continue
                        b64v = item.get("base64") or item.get("base_64")
                        if isinstance(b64v, str) and b64v:
                            try:
                                # Pass frontend-provided entities to redact_pdf_base64 (or None to use defaults)
                                rb = redact_pdf_base64(b64v, style=PII_STYLE, entities=pii_entities)
                                # Preserve original key casing if present
                                if "base64" in item:
                                    item = {**item, "base64": rb}
                                else:
                                    item = {**item, "base_64": rb}
                            except Exception as e:
                                # PDF redaction failed - reject request if redaction was requested
                                dbg("pdf_redaction_failed", {"error": str(e), "pdf_index": idx})
                                return log_and_return_error(
                                    f"PDF redaction failed: {str(e)}",
                                    code="PDF_REDACTION_FAILED",
                                    extra={"pdfIndex": idx},
                                    status=500,
                                )
                        redacted_list.append(item)
                    pdfs = redacted_list
        except Exception:
            pass

        # Append PDFs into content_for_model for supported providers
        try:
            model_info = models.get(model_id, {})
            provider = model_info.get("provider")
            if isinstance(pdfs, list) and pdfs:
                if provider in ("anthropic", "xai", "openai", "google"):
                    # Ensure we are in multimodal parts form
                    if not isinstance(content_for_model, list):
                        content_for_model = [{"type": "input_text", "text": clean_prompt}]
                    appended = 0
                    for item in pdfs:
                        b64 = (item or {}).get("base64") if isinstance(item, dict) else None
                        if not b64 and isinstance(item, dict):
                            b64 = item.get("base_64")
                        if isinstance(b64, str) and b64:
                            # Add as provider-agnostic pdf part; downstream mapper will translate
                            # OpenAI: converted to input_file in ai_functions.py
                            # Anthropic: converted to document block in ai_functions.py
                            # xAI: converted to JPEG images in ai_functions.py
                            # Google: converted to inline_data in ai_functions.py
                            pdf_part = {"type": "input_pdf", "base64": b64}
                            file_name = item.get("file_name")
                            if file_name:
                                pdf_part["file_name"] = file_name
                            content_for_model.append(pdf_part)
                            appended += 1
                    dbg("pdfs_appended_parts", {"appended": appended, "provider": provider})
        except Exception:
            pass

        # Report whether we switched to multimodal content and how many parts
        try:
            used_multimodal = isinstance(content_for_model, list)
            dbg(
                "vision_build",
                {
                    "used_multimodal": used_multimodal,
                    "parts_count": (len(content_for_model) if used_multimodal else 0),
                },
            )
        except Exception:
            pass

        # Calculate price for prompt (text-only). Vision/PDFs may add provider-side cost, but we conservatively price based on text here.
        t_price0 = time.time()
        input_price = calculate_price_for_text(clean_prompt, "input", model_id)
        dbg(f"input_price ${input_price:8f}")
        dbg("/prompt phase", "price_ms", int((time.time() - t_price0) * 1000))

        # Preflight guard: block if adding input cost would exceed or meet limit
        current_time_in_period = now() - user["period_begin_time"]
        is_new_period = current_time_in_period > MONTH_MILLISECONDS
        if not is_new_period and (user["usd_spent_in_period"] + input_price) >= limit:
            time_until_reset = MONTH_MILLISECONDS - current_time_in_period
            days_until_reset = round(time_until_reset / 1000 / 60 / 60 / 24, 1)
            return {
                "limit_reached": True,
                "timeUntilReset": time_until_reset,
                "daysUntilReset": days_until_reset,
            }, 200

        def ndjson_response():
            assistant_message = {}
            assistant_message_id = generate_uuid()
            assistant_message_parts = []
            has_user_exited = False
            stream_error = None
            # Track incremental output pricing for mid-stream enforcement
            output_price_so_far = 0.0
            limit_reached_midstream = False
            t_stream0 = time.time()
            # Correlation ID: accept from header or generate
            request_id = request.headers.get("X-Request-Id") or generate_uuid()
            yielded_still_working = False
            async_chat_persist = os.environ.get("ASYNC_CHAT_PERSIST", "1") == "1"

            try:
                yield json.dumps(
                    {
                        "piiParameters": pii_parameters,
                        "assistantMessageId": assistant_message_id,
                        "requestId": request_id,
                    }
                ) + "\n"

                # Stream AI response using secure client (implements network hardening)
                for words in stream_ai_response(
                    content_for_model,
                    model_id,
                    context,
                    normalized_tools,
                    attachment_ids if isinstance(attachment_ids, list) else None,
                    urls,
                    request_id,
                ):
                    # Log time-to-first-chunk
                    if t_stream0 is not None:
                        dbg("/prompt stream", "ttft_ms", int((time.time() - t_stream0) * 1000))
                        t_stream0 = None
                    # Calculate cost for this chunk before sending to avoid overspend
                    try:
                        chunk_text = " ".join(words)
                        chunk_price = calculate_price_for_text(
                            chunk_text,
                            "output",
                            model_id,
                        )
                    except Exception:
                        # If pricing fails, be safe and treat as zero to avoid false positives
                        chunk_price = 0.0

                    projected_total_spend = (
                        user["usd_spent_in_period"]
                        + input_price
                        + output_price_so_far
                        + chunk_price
                    )

                    # Enforce budget only if still in the same billing period
                    if (not is_new_period) and projected_total_spend >= limit:
                        # Inform client and stop streaming further content
                        yield json.dumps({"limitReached": True}) + "\n"
                        limit_reached_midstream = True
                        break

                    # Otherwise, stream the chunk and accumulate its price
                    assistant_message_parts.extend(words)
                    output_price_so_far += chunk_price
                    yield json.dumps({"w": words, "requestId": request_id}) + "\n"
                    # Slow TTFT watchdog: if no first chunk by 10s, emit status once
                    # (This branch runs after first chunk; emit only if we never logged earlier)
                    # If there was no delta for 10s at any time before first chunk, the earlier code handles logging; here we guard once per stream.
                    if not yielded_still_working and t_stream0 is not None:
                        elapsed_ms = int((time.time() - t_stream0) * 1000)
                        if elapsed_ms >= 10_000:
                            try:
                                yield json.dumps({
                                    "status": "stillWorking",
                                    "ttftMs": elapsed_ms,
                                    "requestId": request_id,
                                }) + "\n"
                                yielded_still_working = True
                            except Exception:
                                pass
            except GeneratorExit:
                # Client disconnected mid-stream
                dbg("Client disconnected mid-stream")
                has_user_exited = True
            except Exception as e:
                stream_error = e
                try:
                    dbg("/prompt stream error", str(e))
                except Exception:
                    pass
                try:
                    elog_on_pinata(request.path, {"error": str(e), "stage": "stream"})
                except Exception:
                    dbg("elog_on_pinata failed during stream error")
            # If client disconnected, do not do post-stream work besides persisting spend.
            if has_user_exited:
                try:
                    # Charge what was actually streamed (best effort).
                    total_price = float(input_price) + float(output_price_so_far)
                    user["usd_spent_in_period"] += total_price
                    spent_on_model = user["spent_on_model"].get(model_id, 0)
                    user["spent_on_model"][model_id] = spent_on_model + total_price
                    requests_made = user["requests_by_model"].get(model_id, 0)
                    user["requests_by_model"][model_id] = requests_made + 1
                    if is_new_period:
                        user["period_begin_time"] = now()
                        user["usd_spent_in_period"] = total_price
                        user["spent_on_model"] = {model_id: total_price}
                        user["requests_by_model"] = {model_id: 1}
                    save_user(user, user_id, old_user_file_id)
                except Exception as e:
                    dbg("save_user failed after client disconnect", e)
                return

            # If streaming failed, persist spend and emit an error line.
            if stream_error is not None:
                try:
                    total_price = float(input_price) + float(output_price_so_far)
                    user["usd_spent_in_period"] += total_price
                    spent_on_model = user["spent_on_model"].get(model_id, 0)
                    user["spent_on_model"][model_id] = spent_on_model + total_price
                    requests_made = user["requests_by_model"].get(model_id, 0)
                    user["requests_by_model"][model_id] = requests_made + 1
                    if is_new_period:
                        user["period_begin_time"] = now()
                        user["usd_spent_in_period"] = total_price
                        user["spent_on_model"] = {model_id: total_price}
                        user["requests_by_model"] = {model_id: 1}
                    save_user(user, user_id, old_user_file_id)
                except Exception as e:
                    dbg("save_user failed after stream error", e)

                try:
                    err_code = "OPENAI_STREAM_ERROR"
                    msg = str(stream_error)
                    low = msg.lower()
                    if "rate limit" in low or "429" in low:
                        err_code = "OPENAI_RATE_LIMIT"
                    elif "timeout" in low or "timed out" in low:
                        err_code = "UPSTREAM_TIMEOUT"
                    yield json.dumps({"error": {"code": err_code, "message": msg}, "requestId": request_id}) + "\n"
                except Exception:
                    pass
                return

            # Normal completion (including limitReached midstream).
            clean_message = " ".join(assistant_message_parts)
            message_with_pii = multireplace(text=clean_message, rep=pii_parameters)

            clean_summary = clean_message
            if len(clean_message) >= MIN_MESSAGE_LENGTH_FOR_SUMMARY:
                try:
                    clean_summary = generate_summary(clean_message)
                except Exception as e:
                    dbg("generate_summary failed", e)

            assistant_message = {
                "id": assistant_message_id,
                "content": message_with_pii,
                "summary": clean_summary,
                "model_id": model_id,
                "role": "assistant",
                "created_at": now(),
            }

            # Calculate price for assistant message
            try:
                if limit_reached_midstream:
                    output_price = output_price_so_far
                else:
                    output_price = calculate_price_for_text(message_with_pii, "output", model_id)
            except Exception as e:
                dbg("output_price calculation failed, defaulting to 0", e)
                output_price = 0.0

            total_price = float(input_price) + float(output_price)

            # Update and persist user spend synchronously (strict enforcement)
            try:
                user["usd_spent_in_period"] += total_price
                spent_on_model = user["spent_on_model"].get(model_id, 0)
                user["spent_on_model"][model_id] = spent_on_model + total_price
                requests_made = user["requests_by_model"].get(model_id, 0)
                user["requests_by_model"][model_id] = requests_made + 1
                if is_new_period:
                    user["period_begin_time"] = now()
                    user["usd_spent_in_period"] = total_price
                    user["spent_on_model"] = {model_id: total_price}
                    user["requests_by_model"] = {model_id: 1}
                save_user(user, user_id, old_user_file_id)
            except Exception as e:
                dbg("save_user failed", e)

            # Persist chat/history without blocking the client, while keeping GET /chat consistent.
            persistence_status = None
            if no_save:
                persistence_status = "skipped"
            else:
                if async_chat_persist:
                    persistence_status = "pending"
                    _chat_overlay_add(user_id, chat_id, assistant_message)
                    try:
                        app_ref = current_app._get_current_object()
                        PROMPT_POST_EXECUTOR.submit(
                            _run_with_app_context,
                            app_ref,
                            _persist_assistant_turn_with_retries,
                            user_id,
                            chat_id,
                            assistant_message,
                            clean_prompt,
                            pii_parameters,
                        )
                    except Exception as e:
                        dbg("async_persist_submit_failed", str(e))
                else:
                    persistence_status = "saved"
                    # Sync fallback (legacy)
                    try:
                        chat["messages"].append(assistant_message)
                        save_chat(chat, user_id, chat_id, old_chat_file_id)
                    except Exception as e:
                        dbg("save_chat failed", e)
                    try:
                        update_chat_history(
                            user_id,
                            chat_id,
                            clean_context=clean_prompt,
                            pii_parameters=pii_parameters,
                        )
                    except Exception as e:
                        dbg("update_chat_history failed", e)

            complete_payload = {
                "complete": True,
                "assistantMessage": assistant_message,
                "limitReached": limit_reached_midstream,
                "requestId": request_id,
            }
            if persistence_status:
                complete_payload["persistence"] = {"status": persistence_status}

            # Attach Gemini metadata on final line when present
            try:
                model_info = models.get(model_id, {})
                if model_info.get("provider") == "google":
                    gm = get_gemini_metadata(request_id)
                    if gm:
                        complete_payload["geminiMetadata"] = gm
            except Exception:
                pass

            yield json.dumps(complete_payload) + "\n"
            return

        resp = Response(
            stream_with_context(ndjson_response()),
            mimetype="application/x-ndjson",
        )
        try:
            origin = request.headers.get("Origin")
            if origin_is_allowed(origin):
                resp.headers["Access-Control-Allow-Origin"] = origin
                resp.headers["Vary"] = "Origin"
                resp.headers["Access-Control-Expose-Headers"] = "X-Accel-Buffering, Cache-Control, X-Error-Code, X-Error-Details"
        except Exception:
            pass
        return resp

    @app.get("/prompt/metadata")
    def prompt_metadata():
        request_id = request.args.get("requestId")
        if not isinstance(request_id, str) or not request_id:
            return {"error": "requestId is required"}, 400
        try:
            dbg("prompt_metadata_fetch", {"request_id": request_id})
        except Exception:
            pass
        data = get_gemini_metadata(request_id)
        if not data:
            try:
                dbg("prompt_metadata_miss", {"request_id": request_id})
            except Exception:
                pass
            return {"error": "not found"}, 404
        try:
            dbg("prompt_metadata_hit", {"request_id": request_id, "keys": list(data.keys())})
        except Exception:
            pass
        return data, 200

    @app.get("/chat")
    @proper_casings
    def get_c(*args, **kwargs):
        user_id = request.args.get("userId")
        chat_id = request.args.get("chatId")
        
        # If userId looks like a wallet address, hash it to match stored format
        if user_id and user_id.startswith("0x") and len(user_id) == 42:
            user_id = salt_wallet_address(user_id.lower())
        
        dbg(f"💬 GET /chat called for user_id={user_id}, chat_id={chat_id}")
        try:
            (chat, _) = get_chat(user_id, chat_id)
            # Merge any pending in-memory assistant turns so reads are consistent immediately
            # after stream completion (even if Pinata persistence is still in flight).
            try:
                if isinstance(chat, dict) and isinstance(user_id, str) and isinstance(chat_id, str):
                    overlay_msgs = _chat_overlay_list(user_id, chat_id)
                    if overlay_msgs:
                        msgs = chat.get("messages")
                        if not isinstance(msgs, list):
                            msgs = []
                            chat["messages"] = msgs
                        existing_ids = set()
                        for m in msgs:
                            if isinstance(m, dict):
                                mid = m.get("id")
                                if isinstance(mid, str):
                                    existing_ids.add(mid)
                        appended = 0
                        for am in overlay_msgs:
                            mid = am.get("id") if isinstance(am, dict) else None
                            if isinstance(mid, str) and mid and mid not in existing_ids:
                                msgs.append(am)
                                existing_ids.add(mid)
                                appended += 1
                            elif isinstance(mid, str) and mid:
                                # Already persisted; clean overlay opportunistically.
                                _chat_overlay_remove(user_id, chat_id, mid)
                        if appended:
                            dbg("chat_overlay_merged", {"user_id": user_id[:16], "chat_id": chat_id[:16], "appended": appended})
            except Exception as e:
                dbg("chat_overlay_merge_failed", str(e))

            message_count = len(chat.get("messages", [])) if isinstance(chat, dict) else 0
            dbg(f"💬 GET /chat returning chat with {message_count} messages for user_id={user_id}, chat_id={chat_id}")
            resp = Response(
                json.dumps(chat),
                mimetype="application/json"
            )
            # Prevent caching of sensitive chat data
            resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private, max-age=0"
            resp.headers["Pragma"] = "no-cache"
            resp.headers["Expires"] = "0"
            return resp
        except Exception as e:
            dbg(f"❌ GET /chat failed for user_id={user_id}, chat_id={chat_id}: {e}")
            raise

    @app.delete("/chat")
    @proper_casings
    def delete_c(json_data: dict):
        user_id = json_data.get("user_id")
        chat_id = json_data.get("chat_id")

        # If userId looks like a wallet address, hash it to match stored format
        if user_id and user_id.startswith("0x") and len(user_id) == 42:
            user_id = salt_wallet_address(user_id.lower())

        if (
            not isinstance(user_id, str)
            or not isinstance(chat_id, str)
            or len(user_id) < MIN_USER_ID_LENGTH
            or len(chat_id) < MIN_UUID_LENGTH
        ):
            return {"error": "Missing or invalid parameters."}, 400

        delete_chat(user_id, chat_id)
        remove_from_chat_history(user_id, chat_id)

        return "", 204

    @app.get("/chat-history")
    def get_ch():
        user_id = request.args.get("userId")
        
        # If userId looks like a wallet address, hash it to match stored format
        if user_id and user_id.startswith("0x") and len(user_id) == 42:
            user_id = salt_wallet_address(user_id.lower())
        
        dbg(f"📚 GET /chat-history called for user_id={user_id}")
        try:
            chat_history = get_chat_history(user_id)
            chat_count = len(chat_history) if isinstance(chat_history, list) else 0
            dbg(f"📚 GET /chat-history returning {chat_count} chats for user_id={user_id}")
            resp = Response(
                json.dumps(chat_history),
                mimetype="application/json"
            )
            # Prevent caching of sensitive chat history data
            resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private, max-age=0"
            resp.headers["Pragma"] = "no-cache"
            resp.headers["Expires"] = "0"
            return resp
        except Exception as e:
            dbg(f"❌ GET /chat-history failed for user_id={user_id}: {e}")
            raise

    # @app.patch("/chat-history")
    # def patch_ch():
    #     # Practically, this endpoint is already fulfilled
    #     # in POST /prompt and DELETE /chat
    #
    #     json_data = request.get_json(silent=True) or {}
    #     user_id = json_data["userId"]
    #     chat_id = json_data["chatId"]
    #     action = json_data["action"]
    #
    #     if action not in ("add", "remove"):
    #         raise ValueError("action must be 'add' or 'remove'")
    #
    #     if action == "add":
    #         update_chat_history(user_id, chat_id)
    #     elif action == "remove":
    #         remove_from_chat_history(user_id, chat_id)
    #
    #     return "", 204

    @app.delete("/chat-history")
    @proper_casings
    def delete_ch(json_data: dict):
        user_id = json_data.get("user_id")

        # If userId looks like a wallet address, hash it to match stored format
        if user_id and user_id.startswith("0x") and len(user_id) == 42:
            user_id = salt_wallet_address(user_id.lower())

        if not isinstance(user_id, str):
            return {"error": "Missing or invalid parameters."}, 400

        delete_chat_history(user_id)
        return "", 204

    # =========================================================================
    # region Stripe
    # =========================================================================

    @app.get("/stripe/prices")
    def get_price_ids():
        """Get available subscription price IDs."""
        try:
            prices = get_available_price_ids()
            return {"prices": prices}, 200
        except Exception as e:
            return {"error": str(e)}, 400

    @app.get("/stripe/price-details")
    def get_price_details():
        """Get detailed Stripe price info (amount, currency, interval) for configured plans."""
        try:
            from pinata import STRIPE_API_BASE, stripe_httpx

            prices = get_available_price_ids()
            details: dict[str, dict] = {}

            for tier, price_id in prices.items():
                resp = stripe_httpx.get(f"{STRIPE_API_BASE}/prices/{price_id}")
                if resp.status_code != 200:
                    return {
                        "error": "Failed to fetch price details",
                        "tier": tier,
                        "price_id": price_id,
                        "details": resp.text,
                    }, 400

                data = resp.json()
                details[tier] = {
                    "id": data.get("id"),
                    "unit_amount": data.get("unit_amount"),  # minor units
                    "currency": data.get("currency"),
                    "recurring": {
                        "interval": (data.get("recurring") or {}).get("interval"),
                        "interval_count": (data.get("recurring") or {}).get(
                            "interval_count"
                        ),
                    },
                    "nickname": data.get("nickname"),
                    "product": data.get("product"),
                }

            return {"prices": details}, 200
        except Exception as e:
            return {"error": str(e)}, 400

    @app.get("/subscription-status")
    def get_user_subscription_status():
        """Check if user has active subscription."""
        user_id = request.args.get("userId")

        if not user_id:
            dbg_stripe(f"❌ No userId provided")
            return {"error": "userId is required."}, 400

        # If userId looks like a wallet address, hash it to match stored subscription format
        if user_id.startswith("0x") and len(user_id) == 42:
            user_id = salt_wallet_address(user_id.lower())
            dbg_stripe(f"🔍 Converted wallet to user_id: {user_id[:16]}...")

        dbg_stripe(f"🔍 Subscription status check for: {user_id}")

        def log_status_line(uid: str, status_obj: dict):
            try:
                if not DEBUG:
                    return
                line = f"{int(time.time()*1000)},{uid},{status_obj.get('has_subscription')},{status_obj.get('status')}\n"
                with open("subscription_status.log", "a") as f:
                    f.write(line)
            except Exception as e:
                dbg_stripe(f"⚠️ Failed to write status log: {e}")

        try:
            status = check_user_has_active_subscription(user_id)
            dbg_stripe(f"✅ Status result: {status}")
            log_status_line(user_id, status)
            return status, 200
        except Exception as e:
            dbg_stripe(f"❌ Status check error: {str(e)}")
            return {"error": str(e)}, 400

    @app.get("/subscription-details")
    def get_subscription_details():
        """Get subscription details from Stripe (if user has one)."""
        user_id = request.args.get("userId")

        if not user_id:
            return {"error": "userId is required."}, 400

        # If userId looks like a wallet address, hash it to match stored subscription format
        if user_id.startswith("0x") and len(user_id) == 42:
            user_id = salt_wallet_address(user_id.lower())

        try:
            user_subscription = get_user_subscription(user_id)
            if not user_subscription:
                return {"error": "No subscription found."}, 404

            # Get latest details from Stripe
            stripe_subscription = get_subscription_from_stripe(
                user_subscription["subscription_id"]
            )
            return stripe_subscription, 200
        except Exception as e:
            return {"error": str(e)}, 400

    # -------------------------------------------------------------------------
    # Apple IAP Endpoints
    # -------------------------------------------------------------------------

    @app.post("/apple-iap/verify")
    def verify_apple_iap():
        """
        Verify an Apple IAP transaction and store the subscription.
        
        Called by iOS client after StoreKit purchase or restore.
        Returns the same shape as /subscription-status.
        
        Required fields:
            - userId: Hashed user ID (for account lookup)
            - signedTransaction: JWS from StoreKit
            - productId: Apple product ID (e.g., pryv.pro)
        
        Optional fields:
            - walletAddress: Raw ETH address for token minting (recommended)
            - environment: "Sandbox" or "Production" (default: Production)
            - appAccountToken: UUID for webhook resolution
        
        Notes:
            - Google sign-in users can purchase if they don't have an active Stripe subscription
            - If walletAddress is not provided, minting will be skipped (subscription still works)
            - Users with active Stripe subscriptions cannot purchase via Apple IAP (prevents duplicates)
        """
        import os
        from apple_iap import (
            APPLE_IAP_ENABLED,
            normalize_from_signed_transaction,
            dbg_apple,
        )
        
        if not APPLE_IAP_ENABLED:
            dbg_apple("❌ Apple IAP is disabled")
            return {"error": "Apple IAP not enabled"}, 503
        
        body = request.get_json(force=True) or {}
        user_id = body.get("userId")
        wallet_address = body.get("walletAddress")  # For minting
        signed_tx = body.get("signedTransaction")
        product_id = body.get("productId")
        environment = body.get("environment") or "Production"
        app_account_token = body.get("appAccountToken")
        
        dbg_apple(f"🍎 Verify request: user={user_id[:16] if user_id else None}..., "
                  f"wallet={wallet_address}, product={product_id}, env={environment}")
        
        if not all([user_id, signed_tx, product_id]):
            dbg_apple("❌ Missing required fields")
            return {"error": "userId, signedTransaction, and productId are required"}, 400
        
        # Validate wallet address format if provided
        if wallet_address and not is_valid_eth_address(wallet_address):
            dbg_apple(f"❌ Invalid wallet address format: {wallet_address}")
            return {"error": "Invalid walletAddress format. Must be 0x followed by 40 hex characters."}, 400
        
        # Check if user already has an active Stripe subscription
        # If so, prevent Apple IAP purchase to avoid duplicate subscriptions
        try:
            from pinata import get_user_subscription
            existing_subscription = get_user_subscription(user_id)
            if existing_subscription:
                existing_provider = existing_subscription.get("provider") or "stripe"
                existing_status = existing_subscription.get("status")
                
                # If user has active Stripe subscription, prevent Apple IAP purchase
                if existing_provider == "stripe" and existing_status in ["active", "trialing"]:
                    dbg_apple(f"⚠️ User already has active Stripe subscription (status: {existing_status})")
                    return {
                        "error": "You already have an active subscription. Please cancel your existing Stripe subscription before purchasing through Apple.",
                        "existing_provider": "stripe",
                        "existing_status": existing_status,
                    }, 409  # 409 Conflict
                
                # If user already has Apple subscription, allow update/restore
                if existing_provider == "apple":
                    dbg_apple(f"ℹ️ User already has Apple subscription, allowing update/restore")
        except Exception as e:
            dbg_apple(f"⚠️ Error checking existing subscription: {e}")
            # Continue with verification if check fails (non-blocking)
        
        try:
            # Normalize the signed transaction to an entitlement
            entitlement = normalize_from_signed_transaction(
                signed_tx,
                product_id,
                environment,
            )
            
            dbg_apple(f"✅ Entitlement: status={entitlement.status}, tier={entitlement.tier}, tx={entitlement.subscription_id}")
            
            # Save the subscription (include wallet_address for minting on renewals)
            save_user_subscription(
                user_id=user_id,
                subscription_id=entitlement.subscription_id,
                status=entitlement.status,
                webhook_data={
                    "current_period_start": entitlement.current_period_start_ms,
                    "current_period_end": entitlement.current_period_end_ms,
                    "environment": entitlement.environment,
                    "recent_notification_type": "INITIAL_BUY",
                    "last_signed_transaction": entitlement.raw_signed_transaction,
                    "app_account_token": app_account_token,
                    "wallet_address": wallet_address,  # Store for renewal minting
                },
                provider="apple",
                original_transaction_id=entitlement.original_transaction_id,
                tier=entitlement.tier,
                plan_id=entitlement.product_id,
            )
            
            # Get the full subscription status
            status = check_user_has_active_subscription(user_id)
            
            # Trigger minting for new Apple subscription
            if entitlement.status == "active":
                if wallet_address:
                    try:
                        tier = entitlement.tier
                        period_end_ms = entitlement.current_period_end_ms
                        
                        dbg_apple(f"🎁 Triggering minting: tier={tier}, wallet={wallet_address}")
                        result = process_subscription_award(
                            wallet_address=wallet_address,  # Use real wallet, not hash
                            tier=tier,
                            period_end=period_end_ms,
                            subscription_id=entitlement.subscription_id,
                        )
                        dbg_apple(f"🎁 Minting result: {result}")
                    except Exception as e:
                        dbg_apple(f"⚠️ Minting failed (non-fatal): {e}")
                else:
                    dbg_apple("⚠️ No walletAddress provided, skipping minting")
            
            dbg_apple(f"✅ Verification complete for {user_id[:16]}...")
            return status, 200
            
        except ValueError as e:
            dbg_apple(f"❌ Verification failed: {e}")
            return {"error": str(e)}, 400
        except Exception as e:
            dbg_apple(f"❌ Unexpected error: {e}")
            return {"error": str(e)}, 500

    @app.post("/apple-iap/notifications")
    def apple_iap_notifications():
        """
        Handle App Store Server Notifications v2 (ASSN).
        
        Apple sends notifications for subscription lifecycle events like
        renewals, cancellations, billing retries, etc.
        """
        import os
        from apple_iap import (
            APPLE_IAP_ENABLED,
            verify_notification_secret,
            decode_notification_payload,
            decode_jws_payload_unsafe,
            normalize_from_signed_transaction,
            fetch_latest_apple_entitlement,
            find_user_by_app_account_token,
            find_user_by_original_transaction_id,
            is_renewal_notification,
            dbg_apple,
        )
        
        if not APPLE_IAP_ENABLED:
            dbg_apple("❌ Apple IAP is disabled, ignoring notification")
            return {"ok": True}, 200  # Return 200 so Apple doesn't retry
        
        # Verify the notification secret
        provided_secret = request.headers.get("X-Apple-Notification-Secret", "")
        if not verify_notification_secret(provided_secret):
            dbg_apple("❌ Invalid notification secret")
            return {"error": "Invalid notification secret"}, 401
        
        body = request.get_json(force=True) or {}
        signed_payload = body.get("signedPayload")
        
        if not signed_payload:
            dbg_apple("❌ Missing signedPayload in notification")
            return {"error": "signedPayload is required"}, 400
        
        try:
            # Decode the notification payload
            notification = decode_notification_payload(signed_payload)
            
            notification_type = notification.get("notificationType", "")
            subtype = notification.get("subtype", "")
            data = notification.get("data", {})
            
            dbg_apple(f"📬 Notification: type={notification_type}, subtype={subtype}")
            
            # Extract transaction info
            signed_transaction_info = data.get("signedTransactionInfo")
            app_account_token = data.get("appAccountToken")
            
            # Decode the transaction to get originalTransactionId
            original_transaction_id = None
            environment = data.get("environment", "Production")
            
            if signed_transaction_info:
                try:
                    tx_payload = decode_jws_payload_unsafe(signed_transaction_info)
                    original_transaction_id = tx_payload.get("originalTransactionId")
                except Exception as e:
                    dbg_apple(f"⚠️ Failed to decode transaction info: {e}")
            
            dbg_apple(f"📬 Transaction: original_id={original_transaction_id}, app_token={app_account_token}")
            
            # Resolve the user_id
            user_id = None
            
            # Try app_account_token first
            if app_account_token:
                user_id = find_user_by_app_account_token(app_account_token)
                if user_id:
                    dbg_apple(f"✅ Found user by app_account_token: {user_id[:16]}...")
            
            # Fallback to original_transaction_id
            if not user_id and original_transaction_id:
                user_id = find_user_by_original_transaction_id(original_transaction_id)
                if user_id:
                    dbg_apple(f"✅ Found user by original_transaction_id: {user_id[:16]}...")
            
            if not user_id:
                dbg_apple(f"⚠️ Could not resolve user for notification: {notification_type}")
                # Return 200 so Apple doesn't retry - we can't process without a user
                return {"ok": True, "warning": "user not found"}, 200
            
            # Get wallet_address from stored subscription for minting
            wallet_address = None
            try:
                stored_sub = get_user_subscription(user_id)
                wallet_address = (stored_sub or {}).get("wallet_address")
                dbg_apple(f"📋 Retrieved stored wallet_address: {wallet_address}")
            except Exception as e:
                dbg_apple(f"⚠️ Could not retrieve stored subscription: {e}")
            
            # Fetch the latest entitlement from Apple
            entitlement = None
            if original_transaction_id:
                entitlement = fetch_latest_apple_entitlement(original_transaction_id, environment)
            
            if not entitlement and signed_transaction_info:
                # Fall back to parsing the signed transaction from the notification
                try:
                    entitlement = normalize_from_signed_transaction(
                        signed_transaction_info,
                        product_id="",  # Will be extracted from payload
                        environment=environment,
                    )
                except Exception as e:
                    dbg_apple(f"⚠️ Failed to normalize transaction: {e}")
            
            if entitlement:
                dbg_apple(f"📝 Saving updated entitlement: status={entitlement.status}, tier={entitlement.tier}")
                
                # Save the updated subscription (preserve wallet_address if we have it)
                save_user_subscription(
                    user_id=user_id,
                    subscription_id=entitlement.subscription_id,
                    status=entitlement.status,
                    webhook_data={
                        "current_period_start": entitlement.current_period_start_ms,
                        "current_period_end": entitlement.current_period_end_ms,
                        "environment": entitlement.environment,
                        "recent_notification_type": notification_type,
                        "last_signed_transaction": entitlement.raw_signed_transaction,
                        "app_account_token": app_account_token,
                        "wallet_address": wallet_address,  # Preserve stored wallet
                    },
                    provider="apple",
                    original_transaction_id=entitlement.original_transaction_id,
                    tier=entitlement.tier,
                    plan_id=entitlement.product_id,
                )
                
                # Trigger minting for renewal notifications
                if is_renewal_notification(notification_type) and entitlement.status == "active":
                    if wallet_address:
                        try:
                            dbg_apple(f"🎁 Triggering minting for {notification_type} to {wallet_address}")
                            result = process_subscription_award(
                                wallet_address=wallet_address,  # Use stored wallet, not hash
                                tier=entitlement.tier,
                                period_end=entitlement.current_period_end_ms,
                                subscription_id=entitlement.subscription_id,
                            )
                            dbg_apple(f"🎁 Minting result: {result}")
                        except Exception as e:
                            dbg_apple(f"⚠️ Minting failed (non-fatal): {e}")
                    else:
                        dbg_apple(f"⚠️ No wallet_address stored for user, skipping minting")
            else:
                # Handle cancellation/expiration without entitlement
                if notification_type in ["EXPIRED", "REVOKE", "REFUND"]:
                    dbg_apple(f"🗑️ Handling {notification_type} - removing subscription")
                    remove_user_subscription(user_id)
            
            dbg_apple(f"✅ Notification processed: {notification_type}")
            return {"ok": True}, 200
            
        except Exception as e:
            dbg_apple(f"❌ Notification processing failed: {e}")
            # Return 200 anyway to prevent Apple from retrying
            return {"ok": True, "error": str(e)}, 200

    @app.post("/stripe/create-checkout-session")
    def create_checkout_session():
        """Create a Stripe checkout session securely on the server"""
        from pinata import STRIPE_API_BASE, stripe_httpx

        json_data = request.get_json(silent=True) or {}
        
        # Extract wallet address for minting (optional but recommended)
        wallet_address = json_data.get("walletAddress")

        # Force debug logging to see what's happening
        dbg_stripe(
            f"🛒 Creating checkout session for user: {json_data.get('userId')}, "
            f"wallet: {wallet_address}, price: {json_data.get('priceId')}"
        )

        # Accept either explicit priceId or tier to resolve server-side
        if "userId" not in json_data or not ("priceId" in json_data or "tier" in json_data):
            dbg_stripe(f"❌ Missing required fields: {json_data}")
            return {"error": "userId and (priceId or tier) are required."}, 400
        
        # Validate wallet address format if provided
        if wallet_address and not is_valid_eth_address(wallet_address):
            dbg_stripe(f"❌ Invalid wallet address format: {wallet_address}")
            return {"error": "Invalid walletAddress format. Must be 0x followed by 40 hex characters."}, 400

        try:
            # Resolve/validate price id against server-configured plans
            prices = get_available_price_ids()
            requested_tier = json_data.get("tier")
            requested_price = json_data.get("priceId")

            if not requested_price and requested_tier:
                resolved = prices.get(requested_tier)
                if not resolved:
                    dbg_stripe(f"❌ Unknown tier or missing price for tier: {requested_tier}")
                    return {"error": "Unknown tier", "valid_tiers": list(prices.keys())}, 400
                requested_price = resolved
                dbg_stripe(f"↪️ Resolved tier '{requested_tier}' to price: {requested_price}")

            if requested_price not in prices.values():
                dbg_stripe(
                    f"❌ Invalid priceId received: {requested_price}; valid: {prices}"
                )
                return {
                    "error": "Invalid priceId",
                    "received": requested_price,
                    "valid_price_ids": prices,
                }, 400

            # Handle custom redirect URLs (for mobile deep linking)
            custom_success_url = json_data.get("successRedirect")
            custom_cancel_url = json_data.get("cancelRedirect")
            
            # Validate custom URLs if provided
            if custom_success_url and not validate_redirect_url(custom_success_url):
                dbg_stripe(f"❌ Invalid success redirect URL: {custom_success_url}")
                return {"error": "Invalid successRedirect URL"}, 400
            
            if custom_cancel_url and not validate_redirect_url(custom_cancel_url):
                dbg_stripe(f"❌ Invalid cancel redirect URL: {custom_cancel_url}")
                return {"error": "Invalid cancelRedirect URL"}, 400
            
            # Use custom URLs if provided, otherwise use defaults
            success_url = custom_success_url or f"{request.host_url}success?session_id={{CHECKOUT_SESSION_ID}}"
            cancel_url = custom_cancel_url or "https://pryv.xyz/chat?payment=cancelled"
            
            # Create checkout session with Stripe
            session_data = {
                "payment_method_types[0]": "card",
                "line_items[0][price]": requested_price,
                "line_items[0][quantity]": "1",
                "mode": "subscription",
                "success_url": success_url,
                "cancel_url": cancel_url,
                "metadata[user_id]": json_data["userId"],
            }
            
            # Store wallet address in metadata for minting on webhook
            if wallet_address:
                session_data["metadata[wallet_address]"] = wallet_address
                dbg_stripe(f"💰 Wallet address will be stored for minting: {wallet_address}")

            dbg_stripe(f"📤 Sending request to Stripe (success: {success_url[:50]}...)")

            response = stripe_httpx.post(
                f"{STRIPE_API_BASE}/checkout/sessions", data=session_data
            )

            dbg_stripe(f"📥 Stripe response: {response.status_code}")

            if response.status_code == 200:
                session = response.json()
                dbg_stripe(f"✅ Session created: {session.get('id')}")
                return {"sessionId": session["id"], "url": session["url"]}, 200
            else:
                dbg_stripe(f"❌ Stripe error: {response.status_code} - {response.text}")
                return {
                    "error": "Failed to create checkout session",
                    "details": response.text,
                }, 400

        except Exception as e:
            dbg_stripe(f"❌ Exception: {str(e)}")
            return {"error": str(e)}, 400

    # Alias route to support '/api/subscribe' used by some frontends
    @app.post("/api/subscribe")
    def api_subscribe_alias():
        return create_checkout_session()

    # Mobile app endpoints - accept walletAddress instead of userId
    @app.get("/mint/simulate")
    def mint_simulate():
        """
        Simulate minting configuration and connectivity.
        
        Tests blockchain configuration without executing any transactions.
        Useful for verifying environment variables and RPC connectivity.
        
        Query params:
            to: Optional wallet address to use as target (defaults to signer address)
        
        Returns:
            JSON with configuration status and validation results
        """
        try:
            from minting_config import get_tier_nft_config, get_pryv_config
            from blockchain_client import get_signer_account
            
            # Optional target address parameter
            to_address = request.args.get('to')
            if not to_address:
                try:
                    to_address = get_signer_account().address
                except Exception:
                    to_address = None
            
            # Get configurations
            nft_config = get_tier_nft_config()
            pryv_config = get_pryv_config()
            configured = is_minting_configured()
            
            # Partial RPC URL for security (don't expose full URL)
            rpc_url = os.getenv('RPC_URL', '')
            rpc_display = ''
            if rpc_url:
                parts = rpc_url.split('/')
                if len(parts) >= 3:
                    rpc_display = f"{parts[0]}//{parts[2]}/..."
            
            chain_id = int(os.getenv('CHAIN_ID', '466'))
            
            return {
                'configured': configured,
                'target_address': to_address,
                'nft_basic': nft_config.get('basic'),
                'nft_pro': nft_config.get('pro'),
                'pryv_token': pryv_config.get('token_address'),
                'pryv_amounts': pryv_config.get('amounts'),
                'chain_id': chain_id,
                'rpc_url': rpc_display,
                'minting_enabled': os.getenv('MINTING_ENABLED', 'true').lower() != 'false'
            }
        except Exception as e:
            return {'error': str(e), 'configured': False}, 500
    
    @app.get("/mint/award-status/<wallet_address>")
    def get_award_status_endpoint(wallet_address: str):
        """
        Get award history for a wallet address.
        
        Returns all minting award records from Pinata/IPFS for the given wallet.
        Useful for debugging and customer support.
        
        Path params:
            wallet_address: Ethereum wallet address
        
        Returns:
            JSON with wallet address and list of award records
        """
        try:
            from minting_award_store import get_all_awards_for_wallet
            
            awards = get_all_awards_for_wallet(wallet_address)
            
            return {
                'wallet_address': wallet_address,
                'awards': awards,
                'count': len(awards)
            }
        except Exception as e:
            return {'error': str(e), 'wallet_address': wallet_address}, 500
    
    @app.get("/api/mobile/subscription-status")
    def mobile_subscription_status():
        """Mobile-friendly subscription status check (accepts walletAddress)"""
        wallet_address = request.args.get("walletAddress")
        
        if not wallet_address:
            return {"error": "walletAddress is required."}, 400
        
        # Normalize and convert to hashed user ID (same as desktop)
        wallet_address = wallet_address.lower()
        user_id = salt_wallet_address(wallet_address)
        
        dbg_stripe(f"🔍 Mobile subscription status check for wallet: {wallet_address} -> user_id: {user_id[:16]}...")
        
        try:
            status = check_user_has_active_subscription(user_id)
            dbg_stripe(f"✅ Mobile status result: {status}")
            return status, 200
        except Exception as e:
            dbg_stripe(f"❌ Mobile status check error: {str(e)}")
            return {"error": str(e)}, 400

    @app.post("/api/mobile/subscribe-simple")
    def mobile_subscribe_simple():
        """Mobile-friendly checkout session creation (accepts walletAddress)
        
        Accepts optional successRedirect and cancelRedirect for deep linking to mobile app.
        Example: {"walletAddress": "0x...", "tier": "basic", 
                  "successRedirect": "pryvapp://payment/success?session_id={CHECKOUT_SESSION_ID}",
                  "cancelRedirect": "pryvapp://chat"}
        
        The walletAddress is used both to derive the userId (hashed) AND stored
        in Stripe metadata for token minting on subscription events.
        """
        json_data = request.get_json(silent=True) or {}
        wallet_address = json_data.get("walletAddress")
        tier = json_data.get("tier", "basic")  # Default to basic tier
        
        dbg_stripe(f"🛒 Mobile checkout for wallet: {wallet_address}, tier: {tier}")
        
        if not wallet_address:
            return {"error": "walletAddress is required."}, 400
        
        # Validate wallet address format
        if not is_valid_eth_address(wallet_address):
            return {"error": "Invalid walletAddress format. Must be 0x followed by 40 hex characters."}, 400
        
        # Normalize wallet address (lowercase for consistent hashing)
        wallet_address_normalized = wallet_address.lower()
        user_id = salt_wallet_address(wallet_address_normalized)
        
        dbg_stripe(f"🔑 Converted wallet to user_id: {user_id[:16]}...")
        
        # Convert mobile format to server format
        # Pass BOTH userId (hash) and walletAddress (raw) for minting
        server_request = {
            "userId": user_id,  # Hashed user ID for account lookup
            "walletAddress": wallet_address,  # Raw address for minting (preserve original case)
            "tier": tier
        }
        
        # If priceId provided, use it directly
        if "priceId" in json_data:
            server_request["priceId"] = json_data["priceId"]
        
        # Pass through custom redirect URLs for mobile deep linking
        if "successRedirect" in json_data:
            server_request["successRedirect"] = json_data["successRedirect"]
            dbg_stripe(f"📱 Using custom success redirect: {json_data['successRedirect'][:50]}...")
        
        if "cancelRedirect" in json_data:
            server_request["cancelRedirect"] = json_data["cancelRedirect"]
            dbg_stripe(f"📱 Using custom cancel redirect: {json_data['cancelRedirect'][:50]}...")
        
        # Temporarily replace request data
        original_json = request.get_json
        request.get_json = lambda silent=True: server_request
        
        try:
            result = create_checkout_session()
            return result
        finally:
            request.get_json = original_json

    @app.post("/api/mobile/create-portal-session")
    def mobile_create_portal_session():
        """Mobile-friendly billing portal session creation (accepts walletAddress)
        
        Accepts walletAddress instead of userId, converts it internally.
        Example: {"walletAddress": "0x...", "returnUrl": "pryvapp://settings"}
        """
        json_data = request.get_json(silent=True) or {}
        wallet_address = json_data.get("walletAddress")
        return_url = json_data.get("returnUrl")
        
        dbg_stripe(f"📱 Mobile portal request for wallet: {wallet_address}")
        
        if not wallet_address:
            return {"error": "walletAddress is required."}, 400
        
        # Validate wallet address format
        if not is_valid_eth_address(wallet_address):
            return {"error": "Invalid walletAddress format. Must be 0x followed by 40 hex characters."}, 400
        
        # Normalize wallet address (lowercase for consistent hashing)
        wallet_address_normalized = wallet_address.lower()
        user_id = salt_wallet_address(wallet_address_normalized)
        
        dbg_stripe(f"🔑 Converted wallet to user_id: {user_id[:16]}...")
        
        # Convert mobile format to server format
        server_request = {
            "userId": user_id
        }
        
        # Pass through returnUrl if provided
        if return_url:
            server_request["returnUrl"] = return_url
        
        # Temporarily replace request data
        original_json = request.get_json
        request.get_json = lambda silent=True: server_request
        
        try:
            result = create_portal_session()
            return result
        finally:
            request.get_json = original_json
    
    def _store_subscription_from_session(session_id: str | None) -> dict:
        """
        Fetch checkout session + subscription from Stripe and persist it server-side.
        
        Returns a result dict: {stored, user_id, subscription_id, error?}
        Safe to call multiple times; save_user_subscription is idempotent.
        """
        outcome: dict[str, object | None] = {
            "stored": False,
            "user_id": None,
            "subscription_id": None,
            "error": None,
        }

        if not session_id:
            outcome["error"] = "missing session_id"
            return outcome

        try:
            from pinata import (
                STRIPE_API_BASE,
                get_subscription_from_stripe,
                save_user_subscription,
                stripe_httpx,
            )

            dbg_stripe(f"📤 Fetching checkout session for auto-store: {session_id}")
            response = stripe_httpx.get(
                f"{STRIPE_API_BASE}/checkout/sessions/{session_id}"
            )
            dbg_stripe(f"📥 Session fetch status: {response.status_code}")

            if response.status_code != 200:
                outcome["error"] = f"session_fetch_{response.status_code}"
                elog_on_pinata(
                    request.path,
                    {"error": "failed to fetch session", "session_id": session_id},
                )
                return outcome

            session = response.json()
            user_id = (session.get("metadata") or {}).get("user_id")
            subscription_id = session.get("subscription")
            outcome["user_id"] = user_id
            outcome["subscription_id"] = subscription_id

            if not user_id or not subscription_id:
                outcome["error"] = "missing user_id or subscription_id"
                elog_on_pinata(
                    request.path,
                    {
                        "error": "missing user or sub in session",
                        "session_id": session_id,
                        "user_id": user_id,
                        "subscription_id": subscription_id,
                    },
                )
                return outcome

            dbg_stripe(f"💾 Fetching subscription details for {subscription_id}…")
            subscription_details = get_subscription_from_stripe(subscription_id)
            if not subscription_details:
                outcome["error"] = "missing subscription_details"
                elog_on_pinata(
                    request.path,
                    {
                        "error": "missing subscription_details",
                        "session_id": session_id,
                        "user_id": user_id,
                        "subscription_id": subscription_id,
                    },
                )
                return outcome

            save_user_subscription(
                user_id=user_id,
                subscription_id=subscription_id,
                status=subscription_details.get("status"),
                webhook_data=subscription_details,
            )
            outcome["stored"] = True
            dbg_stripe(
                "✅ Subscription stored via success flow",
                {
                    "user_id": user_id,
                    "subscription_id": subscription_id,
                    "session_id": session_id,
                },
            )
        except Exception as e:
            outcome["error"] = str(e)
            elog_on_pinata(
                request.path,
                {
                    "error": str(e),
                    "session_id": session_id,
                },
            )
            dbg_stripe("❌ Auto-store exception", str(e))

        return outcome

    @app.get("/success")
    def checkout_success():
        """Enhanced checkout success page that auto-stores subscription"""
        session_id = request.args.get("session_id")

        # Force debug logging regardless of DEBUG setting
        dbg_stripe(f"🎉 SUCCESS PAGE HIT - Session ID: {session_id}")
        dbg_stripe(f"🔍 DEBUG mode: {DEBUG}")
        dbg_stripe(
            f"🔍 Environment FLASK_DEBUG: {os.environ.get('FLASK_DEBUG', 'NOT_SET')}"
        )

        store_result = _store_subscription_from_session(session_id)
        if not session_id:
            elog_on_pinata(request.path, {"error": "missing session_id"})
            dbg_stripe("⚠️ No session_id provided")

        return render_template(
            "success.html",
            session_id=session_id,
            store_result=store_result,
        )
    
    @app.get("/mobile/success-close")
    def mobile_success_close():
        """
        Mobile-friendly success handler:
        - Fetches and saves subscription using session_id (like desktop success flow)
        - Immediately closes the in-app browser (or deep-links back to the app)
        
        Optional query params:
            session_id: Stripe checkout session id (required for storing)
            redirect:   Optional custom redirect URI (validated against allowlist)
        """
        session_id = request.args.get("session_id")
        redirect_target = request.args.get("redirect")

        if redirect_target and not validate_redirect_url(redirect_target):
            dbg_stripe(f"❌ Invalid redirect for mobile close: {redirect_target}")
            redirect_target = None

        # Default: tell the app to close
        redirect_target = redirect_target or "pryvapp://close"

        store_result = _store_subscription_from_session(session_id)
        status_code = 200 if store_result.get("stored") else 202
        if store_result.get("error") == "missing session_id":
            status_code = 400

        return (
            render_template(
                "mobile_success_close.html",
                session_id=session_id,
                redirect_url=redirect_target,
                result=store_result,
            ),
            status_code,
        )

    @app.get("/cancel")
    def checkout_cancel():
        """Checkout cancel page with redirect to pryv.xyz"""
        return """
            <html>
                <head>
                    <title>Payment Cancelled</title>
                    <script>
                        // Auto redirect to pryv.xyz after 3 seconds
                        setTimeout(function() {
                            window.location.href = 'https://pryv.xyz/chat?payment=cancelled';
                        }, 3000);
                    </script>
                </head>
                <body style='font-family: sans-serif; max-width: 600px; margin: 50px auto; text-align: center;'>
                    <h1>❌ Payment Cancelled</h1>
                    <p>Your subscription was not activated.</p>
                    <p>Redirecting to chat in 3 seconds...</p>
                    <a href="https://pryv.xyz/chat?payment=cancelled">← Back to Chat</a>
                </body>
            </html>
        """

    @app.post("/stripe/webhook")
    def stripe_webhook():
        """Enhanced webhook handler for immediate IPFS storage of subscription data."""
        # Get the raw body exactly as received for signature verification
        raw_body = request.get_data(cache=False, as_text=False)
        signature = request.headers.get("Stripe-Signature")
        try:
            # Log raw signature header for exact comparison (contains no secrets)
            dbg_stripe("🧾 Stripe-Signature header", signature)
        except Exception:
            pass
        try:
            from pinata import STRIPE_WEBHOOK_SECRET

            secret_present = bool(STRIPE_WEBHOOK_SECRET)
            # Mask all but last 6 characters; support multiple secrets
            masked = None
            if secret_present:
                parts = [p.strip() for p in STRIPE_WEBHOOK_SECRET.split(",") if p and p.strip()]
                def _mask(s: str) -> str:
                    return ("…" + s[-6:]) if len(s) > 6 else "…"
                masked = ",".join([_mask(p) for p in parts]) if parts else "…"
            enforce_verification = os.environ.get("STRIPE_VERIFY_WEBHOOKS", "1") == "1"
            dbg_stripe(
                "🔐 Webhook verification context",
                {
                    "debug": DEBUG,
                    "sig_header_present": bool(signature),
                    "secret_present": secret_present,
                    "secret_masked": masked,
                    "enforce_verification": enforce_verification,
                },
            )
        except Exception:
            pass

        if not signature:
            dbg_stripe("Webhook rejected: Missing Stripe signature")
            error_details = {"error": "Missing Stripe signature."}
            elog_on_pinata(request.path, error_details)
            return error_details, 400

        # Verify signature only when not in DEBUG (mirror production behavior locally)
        enforce_verification = not DEBUG
        if enforce_verification and not verify_webhook_signature(raw_body, signature):
            dbg_stripe("Webhook rejected: Invalid signature")
            error_details = {"error": "Invalid signature."}
            elog_on_pinata(request.path, error_details)
            return error_details, 400

        try:
            # Parse JSON from the same raw body we verified
            event = json.loads(raw_body.decode("utf-8"))
            event_type = event["type"]
            dbg_stripe(
                "🔔 Received Stripe webhook",
                {"type": event_type, "id": event.get("id")},
            )

            # Handle checkout completion - fires immediately when payment succeeds
            if event_type == "checkout.session.completed":
                session = event["data"]["object"]
                # Support both server-side checkout (metadata.user_id) and pricing table (client_reference_id)
                user_id = session["metadata"].get("user_id") or session.get("client_reference_id")
                # Get wallet address for minting (stored in metadata during checkout creation)
                wallet_address = session["metadata"].get("wallet_address")

                if user_id and session["mode"] == "subscription":
                    dbg_stripe(
                        "💳 Processing completed checkout for subscription",
                        {"user_id": user_id, "wallet": wallet_address, "session_id": session["id"]},
                    )

                    # Get the subscription ID from the session
                    subscription_id = session.get("subscription")
                    if subscription_id:
                        # Fetch subscription details from Stripe to store complete data
                        try:
                            subscription_details = get_subscription_from_stripe(
                                subscription_id
                            )

                            # If metadata.user_id is missing on the subscription, set it for future webhooks
                            metadata = (subscription_details or {}).get("metadata") or {}
                            if not metadata.get("user_id") and user_id:
                                try:
                                    from pinata import STRIPE_API_BASE, stripe_httpx

                                    # Also copy wallet_address to subscription metadata
                                    update_data = {"metadata[user_id]": user_id, "expand[]": "metadata"}
                                    if wallet_address:
                                        update_data["metadata[wallet_address]"] = wallet_address
                                    
                                    stripe_httpx.post(
                                        f"{STRIPE_API_BASE}/subscriptions/{subscription_id}",
                                        data=update_data,
                                    )
                                except Exception as _:
                                    pass

                            # Include wallet_address in webhook_data for storage
                            subscription_details_with_wallet = dict(subscription_details)
                            if wallet_address:
                                subscription_details_with_wallet["wallet_address"] = wallet_address
                            
                            save_user_subscription(
                                user_id=user_id,
                                subscription_id=subscription_id,
                                status=subscription_details["status"],
                                webhook_data=subscription_details_with_wallet,
                            )
                            dbg_stripe(
                                "✅ Subscription immediately saved to IPFS",
                                {
                                    "user_id": user_id,
                                    "subscription_id": subscription_id,
                                    "wallet_stored": bool(wallet_address),
                                },
                            )
                            
                            # Trigger minting for new subscription
                            if is_minting_configured():
                                if wallet_address:
                                    try:
                                        tier = get_tier_from_subscription(subscription_details)
                                        period_end_seconds = subscription_details.get('current_period_end', 0)
                                        period_end_ms = period_end_seconds * 1000 if period_end_seconds else 0

                                        dbg_stripe(f"🎁 Minting to wallet: {wallet_address}")
                                        result = process_subscription_award(
                                            wallet_address=wallet_address,  # Use real wallet, not hash
                                            tier=tier,
                                            period_end=period_end_ms,
                                            subscription_id=subscription_id,
                                        )
                                        dbg_stripe("✅ Minting completed", result)
                                    except Exception as e:
                                        # Log but don't fail webhook
                                        elog_on_pinata(
                                            request.path,
                                            {
                                                'minting_error': str(e),
                                                'user_id': user_id,
                                                'wallet_address': wallet_address,
                                                'subscription_id': subscription_id,
                                            },
                                        )
                                        dbg_stripe("⚠️ Minting failed", str(e))
                                else:
                                    dbg_stripe("⚠️ No wallet_address in metadata, skipping minting")
                            else:
                                try:
                                    from minting_config import get_tier_nft_config, get_pryv_config

                                    nft_cfg = get_tier_nft_config()
                                    pryv_cfg = get_pryv_config()
                                    cfg_snapshot = {
                                        'minting_enabled_env': os.environ.get('MINTING_ENABLED', 'true'),
                                        'has_basic_nft': bool((nft_cfg.get('basic') or {}).get('address')),
                                        'has_pro_nft': bool((nft_cfg.get('pro') or {}).get('address')),
                                        'pryv_token_configured': bool(pryv_cfg.get('token_address')),
                                    }
                                except Exception as config_error:
                                    cfg_snapshot = {'error': str(config_error)}

                                dbg_stripe(
                                    "ℹ️ Minting skipped: configuration incomplete or disabled",
                                    {
                                        'user_id': user_id,
                                        'subscription_id': subscription_id,
                                        'context': 'checkout.session.completed',
                                        'config': cfg_snapshot,
                                    },
                                )
                        except Exception as e:
                            elog_on_pinata(
                                request.path,
                                {"error": str(e), "event_type": event_type},
                            )
                            dbg_stripe(
                                "⚠️ Failed to fetch subscription details, will save when subscription.created fires",
                                str(e),
                            )
                    else:
                        elog_on_pinata(
                            request.path,
                            {
                                "error": "missing subscription_id",
                                "user_id": user_id,
                                "event_type": event_type,
                            },
                        )
                else:
                    elog_on_pinata(
                        request.path,
                        {
                            "error": "missing user_id or sessionmode",
                            "user_id": user_id,
                            'session["mode"]': session.get("mode"),
                            "event_type": event_type,
                        },
                    )

            # Handle subscription creation - backup in case checkout.session.completed missed it
            elif event_type == "customer.subscription.created":
                subscription = event["data"]["object"]
                user_id = (subscription.get("metadata") or {}).get("user_id")
                subscription_id = subscription.get("id")

                # Fallback: resolve user by sub id from IPFS if missing
                if not user_id and subscription_id:
                    try:
                        from pinata import find_user_id_by_subscription_id

                        user_id = find_user_id_by_subscription_id(subscription_id) or user_id
                    except Exception:
                        pass

                if user_id:
                    dbg_stripe(
                        "📝 Processing subscription creation",
                        {"user_id": user_id, "subscription_id": subscription_id},
                    )
                    # Attach event created timestamp (seconds)
                    enriched = dict(subscription)
                    try:
                        enriched["event_created"] = event.get("created")
                        enriched["event_id"] = event.get("id")
                    except Exception:
                        pass
                    # Ensure period boundaries and core fields present; fetch fresh if missing
                    try:
                        needs_periods = (not enriched.get("current_period_start") or not enriched.get("current_period_end"))
                        if needs_periods and subscription_id:
                            fresh = get_subscription_from_stripe(subscription_id)
                            for key in (
                                "current_period_start",
                                "current_period_end",
                                "items",
                                "customer",
                                "status",
                            ):
                                val = fresh.get(key)
                                if val is not None:
                                    enriched[key] = val
                    except Exception:
                        pass
                    save_user_subscription(
                        user_id=user_id,
                        subscription_id=subscription_id,
                        status=subscription["status"],
                        webhook_data=enriched,
                    )
                    dbg_stripe(
                        "✅ Subscription creation saved to IPFS",
                        {"user_id": user_id, "subscription_id": subscription_id},
                    )
                else:
                    elog_on_pinata(
                        request.path,
                        {
                            "error": "missing user_id",
                            "user_id": user_id,
                            "subscription": subscription,
                            "event_type": event_type,
                        },
                    )

            # Handle subscription updates (status changes, renewals, etc.)
            elif event_type == "customer.subscription.updated":
                subscription = event["data"]["object"]
                user_id = (subscription.get("metadata") or {}).get("user_id")
                subscription_id = subscription.get("id")

                # Fallback: resolve user by sub id from IPFS if missing
                if not user_id and subscription_id:
                    try:
                        from pinata import find_user_id_by_subscription_id

                        user_id = find_user_id_by_subscription_id(subscription_id) or user_id
                    except Exception:
                        pass

                if user_id and subscription_id:
                    dbg_stripe(
                        "🔄 Processing subscription update",
                        {
                            "user_id": user_id,
                            "subscription_id": subscription_id,
                            "status": subscription.get("status"),
                        },
                    )

                    subscription_details = subscription
                    try:
                        subscription_details = get_subscription_from_stripe(subscription_id)
                    except Exception as e:
                        dbg_stripe(
                            "⚠️ Failed to refresh subscription for update, using webhook data",
                            str(e),
                        )

                    enriched = dict(subscription_details or subscription)
                    try:
                        enriched["event_created"] = event.get("created")
                        enriched["event_id"] = event.get("id")
                    except Exception:
                        pass

                    save_user_subscription(
                        user_id=user_id,
                        subscription_id=subscription_id,
                        status=enriched.get("status") or subscription.get("status"),
                        webhook_data=enriched,
                    )
                    dbg_stripe(
                        "✅ Subscription update saved to IPFS",
                        {
                            "user_id": user_id,
                            "subscription_id": subscription_id,
                            "status": enriched.get("status") or subscription.get("status"),
                        },
                    )
                else:
                    elog_on_pinata(
                        request.path,
                        {
                            "error": "missing user_id",
                            "user_id": user_id,
                            "subscription": subscription,
                            "event_type": event_type,
                        },
                    )

            # Handle subscription cancellation/deletion
            elif event_type == "customer.subscription.deleted":
                subscription = event["data"]["object"]
                user_id = (subscription.get("metadata") or {}).get("user_id")
                subscription_id = subscription.get("id")

                if not user_id and subscription_id:
                    try:
                        from pinata import find_user_id_by_subscription_id

                        user_id = find_user_id_by_subscription_id(subscription_id) or user_id
                    except Exception:
                        pass

                if user_id:
                    dbg_stripe(
                        "🗑️ Processing subscription deletion",
                        {"user_id": user_id, "subscription_id": subscription_id},
                    )
                    remove_user_subscription(user_id)
                    dbg_stripe(
                        "✅ Subscription removed from IPFS", {"user_id": user_id}
                    )
                else:
                    elog_on_pinata(
                        request.path,
                        {
                            "error": "missing user_id",
                            "user_id": user_id,
                            "subscription": subscription,
                            "event_type": event_type,
                        },
                    )

            # Handle invoice payment events (for recurring payments)
            elif event_type == "invoice.payment_succeeded":
                invoice = event["data"]["object"]
                subscription_id = invoice.get("subscription")

                if subscription_id:
                    # Update subscription status to ensure it's marked as active
                    try:
                        subscription_details = get_subscription_from_stripe(
                            subscription_id
                        )
                        user_id = (subscription_details.get("metadata") or {}).get("user_id")
                        # Get wallet_address from Stripe metadata
                        wallet_address = (subscription_details.get("metadata") or {}).get("wallet_address")

                        if not user_id:
                            try:
                                from pinata import find_user_id_by_subscription_id

                                user_id = find_user_id_by_subscription_id(subscription_id) or user_id
                            except Exception:
                                pass
                        
                        # If wallet_address not in Stripe metadata, try to get from stored subscription
                        if not wallet_address and user_id:
                            try:
                                stored_sub = get_user_subscription(user_id)
                                wallet_address = (stored_sub or {}).get("wallet_address")
                            except Exception:
                                pass

                        if user_id:
                            dbg_stripe(
                                "💰 Processing successful payment for subscription",
                                {
                                    "user_id": user_id,
                                    "wallet": wallet_address,
                                    "subscription_id": subscription_id,
                                },
                            )
                            save_user_subscription(
                                user_id=user_id,
                                subscription_id=subscription_id,
                                status=subscription_details["status"],
                                webhook_data=subscription_details,
                            )
                            dbg_stripe(
                                "✅ Payment success updated in IPFS",
                                {"user_id": user_id},
                            )
                            
                            # Trigger minting for recurring payment
                            if is_minting_configured():
                                if wallet_address:
                                    try:
                                        tier = get_tier_from_subscription(subscription_details)
                                        period_end_seconds = subscription_details.get('current_period_end', 0)
                                        period_end_ms = period_end_seconds * 1000 if period_end_seconds else 0
                                        
                                        dbg_stripe(f"🎁 Minting renewal to wallet: {wallet_address}")
                                        result = process_subscription_award(
                                            wallet_address=wallet_address,  # Use real wallet, not hash
                                            tier=tier,
                                            period_end=period_end_ms,
                                            subscription_id=subscription_id
                                        )
                                        dbg_stripe("✅ Minting completed", result)
                                    except Exception as e:
                                        # Log but don't fail webhook
                                        elog_on_pinata(request.path, {
                                            'minting_error': str(e),
                                            'user_id': user_id,
                                            'wallet_address': wallet_address,
                                            'subscription_id': subscription_id
                                        })
                                        dbg_stripe("⚠️ Minting failed", str(e))
                                else:
                                    dbg_stripe("⚠️ No wallet_address found for renewal, skipping minting")
                            else:
                                try:
                                    from minting_config import get_tier_nft_config, get_pryv_config

                                    nft_cfg = get_tier_nft_config()
                                    pryv_cfg = get_pryv_config()
                                    cfg_snapshot = {
                                        'minting_enabled_env': os.environ.get('MINTING_ENABLED', 'true'),
                                        'has_basic_nft': bool((nft_cfg.get('basic') or {}).get('address')),
                                        'has_pro_nft': bool((nft_cfg.get('pro') or {}).get('address')),
                                        'pryv_token_configured': bool(pryv_cfg.get('token_address')),
                                    }
                                except Exception as config_error:
                                    cfg_snapshot = {'error': str(config_error)}

                                dbg_stripe(
                                    "ℹ️ Minting skipped: configuration incomplete or disabled",
                                    {
                                        'user_id': user_id,
                                        'subscription_id': subscription_id,
                                        'context': 'invoice.payment_succeeded',
                                        'config': cfg_snapshot,
                                    },
                                )
                        else:
                            elog_on_pinata(
                                request.path,
                                {
                                    "error": "missing user_id",
                                    "subscription_id": subscription_id,
                                    "subscription_details": subscription_details,
                                    "event_type": event_type,
                                },
                            )
                    except Exception as e:
                        elog_on_pinata(
                            request.path,
                            {
                                "error": str(e),
                                "subscription_id": subscription_id,
                                "event_type": event_type,
                            },
                        )
                        dbg_stripe("⚠️ Failed to process payment success", str(e))
                else:
                    elog_on_pinata(
                        request.path,
                        {
                            "error": "missing subscription_id",
                            "event_type": event_type,
                        },
                    )

            # Handle failed payments
            elif event_type == "invoice.payment_failed":
                invoice = event["data"]["object"]
                subscription_id = invoice.get("subscription")

                if subscription_id:
                    try:
                        subscription_details = get_subscription_from_stripe(
                            subscription_id
                        )
                        user_id = (subscription_details.get("metadata") or {}).get("user_id")

                        if not user_id:
                            try:
                                from pinata import find_user_id_by_subscription_id

                                user_id = find_user_id_by_subscription_id(subscription_id) or user_id
                            except Exception:
                                pass

                        if user_id:
                            dbg_stripe(
                                "❌ Processing failed payment for subscription",
                                {
                                    "user_id": user_id,
                                    "subscription_id": subscription_id,
                                },
                            )
                            save_user_subscription(
                                user_id=user_id,
                                subscription_id=subscription_id,
                                status=subscription_details["status"],
                                webhook_data=subscription_details,
                            )
                            dbg_stripe(
                                "✅ Payment failure updated in IPFS",
                                {"user_id": user_id},
                            )
                    except Exception as e:
                        dbg_stripe("⚠️ Failed to process payment failure", str(e))

            else:
                dbg_stripe("ℹ️ Unhandled webhook event type", event_type)

            return {"status": "success", "event_type": event_type}, 200

        except json.JSONDecodeError as e:
            dbg_stripe("❌ Webhook JSON decode error", str(e))
            return {"error": "Invalid JSON payload"}, 400
        except Exception as e:
            dbg_stripe("❌ Webhook processing error", str(e))
            return {"error": str(e)}, 500

    @app.post("/stripe/webhook/test")
    def test_webhook():
        """Test endpoint to manually trigger webhook processing for development."""
        if not DEBUG:
            return {"error": "Test webhook only available in debug mode"}, 403

        json_data = request.get_json(silent=True) or {}
        user_id = json_data.get("userId", "test-user-12345678")

        # Simulate a checkout.session.completed event
        mock_event = {
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": f"cs_test_{int(time.time())}",
                    "mode": "subscription",
                    "subscription": f"sub_test_{int(time.time())}",
                    "metadata": {"user_id": user_id},
                    "customer": f"cus_test_{int(time.time())}",
                }
            },
        }

        try:
            # Process the mock event
            session = mock_event["data"]["object"]
            subscription_id = session["subscription"]

            # Create mock subscription data
            mock_subscription = {
                "id": subscription_id,
                "status": "active",
                "current_period_start": int(time.time()),
                "current_period_end": int(time.time()) + (30 * 24 * 60 * 60),  # 30 days
                "metadata": {"user_id": user_id},
                "items": {
                    "data": [{"price": {"id": "price_1RnaLJ1N0mY0y9UX6w1QmANL"}}]
                },
            }

            save_user_subscription(
                user_id=user_id,
                subscription_id=subscription_id,
                status="active",
                webhook_data=mock_subscription,
            )

            dbg_stripe(
                "🧪 Test webhook processed successfully",
                {"user_id": user_id, "subscription_id": subscription_id},
            )

            return {
                "status": "success",
                "message": "Test subscription created and saved to IPFS",
                "user_id": user_id,
                "subscription_id": subscription_id,
            }, 200

        except Exception as e:
            dbg_stripe("❌ Test webhook error", str(e))
            return {"error": str(e)}, 500

    @app.get("/stripe/user-data/<user_id>")
    def get_user_stripe_data(user_id):
        """Get complete Stripe data for a user from IPFS."""
        dbg_stripe(f"🔍 Getting user data for: {user_id}")

        # If user_id looks like a wallet address, hash it to match stored subscription format
        if user_id.startswith("0x") and len(user_id) == 42:
            user_id = salt_wallet_address(user_id.lower())
            dbg_stripe(f"🔍 Converted wallet to user_id: {user_id[:16]}...")

        try:
            subscription_data = get_user_subscription(user_id)
            dbg_stripe(f"📋 Retrieved data: {subscription_data}")

            result = {
                "user_id": user_id,
                "subscription": subscription_data,
                "has_active_subscription": bool(
                    subscription_data
                    and subscription_data.get("status") in ["active", "trialing"]
                ),
            }

            return result, 200
        except Exception as e:
            dbg_stripe(f"❌ User data error: {str(e)}")
            return {"error": str(e)}, 400

    @app.post("/stripe/create-portal-session")
    def create_portal_session():
        """Create a Stripe Billing Customer Portal session for the user.

        Request JSON:
          - userId: string (required if subscriptionId not provided)
          - subscriptionId: string (optional, to bypass IPFS lookup)
          - returnUrl: string (optional, where Stripe will return after managing billing)
        """
        from pinata import STRIPE_API_BASE, stripe_httpx

        json_data = request.get_json(silent=True) or {}
        user_id = json_data.get("userId")
        provided_subscription_id = json_data.get("subscriptionId")
        return_url = json_data.get("returnUrl")
        user_subscription = None

        if return_url:
            if not validate_redirect_url(return_url):
                dbg_stripe(f"❌ Invalid portal returnUrl: {return_url}")
                return {"error": "Invalid returnUrl"}, 400
        else:
            return_url = DEFAULT_PORTAL_RETURN_URL

        if not (user_id or provided_subscription_id):
            return {"error": "userId or subscriptionId is required."}, 400

        try:
            # Determine subscription id
            subscription_id = provided_subscription_id
            if not subscription_id:
                user_subscription = get_user_subscription(user_id)

                if not user_subscription:
                    error_details = {"error": "No subscription found for user."}

                    log_details = {"user_id": user_id}
                    elog_on_pinata(request.path, error_details | log_details)

                    return error_details, 404

                subscription_id = user_subscription.get("subscription_id")

            # Fetch subscription details to get the customer id
            stripe_subscription = None
            try:
                stripe_subscription = get_subscription_from_stripe(subscription_id)
            except Exception as e:
                # Surface the reason for easier debugging and fall back to IPFS data
                dbg_stripe(
                    "⚠️ Failed to fetch subscription from Stripe for portal session",
                    {"subscription_id": subscription_id, "error": str(e)},
                )

            customer_id = (stripe_subscription or {}).get("customer")
            if not customer_id and user_subscription:
                customer_id = user_subscription.get("customer_id")

            if not customer_id:
                error_details = {"error": "Stripe subscription has no customer id."}

                log_details = {"user_id": user_id, "subscription_id": subscription_id}
                elog_on_pinata(request.path, error_details | log_details)

                return error_details, 400

            def try_create_session(configuration_id: str | None = None):
                data = {
                    "customer": customer_id,
                    "return_url": return_url,
                }
                if configuration_id:
                    data["configuration"] = configuration_id
                return stripe_httpx.post(
                    f"{STRIPE_API_BASE}/billing_portal/sessions", data=data
                )

            # First attempt without explicit configuration (will work if default is set)
            resp = try_create_session()

            # If missing configuration, ensure one exists then retry
            if resp.status_code == 400 and "default configuration" in resp.text.lower():
                # Try to find an existing configuration
                list_res = stripe_httpx.get(
                    f"{STRIPE_API_BASE}/billing_portal/configurations",
                    params={"limit": "1"},
                )
                configuration_id = None
                if list_res.status_code == 200:
                    items = list_res.json().get("data", [])
                    if items:
                        configuration_id = items[0].get("id")

                # Create a minimal configuration if none found
                if not configuration_id:
                    create_res = stripe_httpx.post(
                        f"{STRIPE_API_BASE}/billing_portal/configurations",
                        data={
                            # Enable safe minimal features
                            "features[invoice_history][enabled]": "true",
                            "features[payment_method_update][enabled]": "true",
                            "features[subscription_cancel][enabled]": "true",
                            "features[subscription_cancel][mode]": "at_period_end",
                        },
                    )
                    if create_res.status_code == 200:
                        configuration_id = create_res.json().get("id")
                    else:
                        error_details = {
                            "error": "Failed to create portal configuration",
                            "details": create_res.text,
                        }
                        elog_on_pinata(request.path, error_details)
                        return error_details, 400

                # Retry session creation with the found/created configuration
                resp = try_create_session(configuration_id)

            if resp.status_code == 200:
                portal = resp.json()
                return {"url": portal.get("url")}, 200
            else:
                error_details = {
                    "error": "Failed to create portal session",
                    "details": resp.text,
                }
                elog_on_pinata(request.path, error_details)
                return error_details, 400

        except Exception as e:
            error_details = {"error": str(e)}
            elog_on_pinata(request.path, error_details)
            return {}, 400

    # =========================================================================
    # region Dev
    # =========================================================================

    @app.route("/temp")
    def temp():
        if not DEBUG:
            return redirect("/")

        data = None
        user_id = "0xa9sd80i2kd90w"
        chat_id = "ash98as-as9d0asj-asd9a0sn-asdsa"

        # user_hash = salt_wallet_address("")
        # (user, _) = get_user(user_hash)

        # dbg("user_hash", user_hash)

        # data = temp_pinata(user_hash)

        # data = get_all_files()

        return data if data is not None else {}, 200

    @app.route("/stripe-test")
    def stripe_test():
        """Serve the Stripe testing frontend"""
        if not DEBUG:
            return redirect("/")

        return render_template("stripe_test.html")

    # =========================================================================
    # region Privacy
    # =========================================================================

    # Security headers middleware based on network-hardening-playbook.md
    @app.after_request
    def add_security_headers(response):
        """Add security headers to all responses based on network hardening playbook"""
        # Clear any tracking data as per playbook recommendation
        # Error: Clear-Site-Data header on 'http://127.0.0.1:5000/prompt': The request's credentials mode prohibits modifying cookies and other local data.
        # response.headers["Clear-Site-Data"] = "*"

        # Additional security headers
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-XSS-Protection"] = "1; mode=block"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = (
            "geolocation=(), microphone=(), camera=(), usb=(), serial=(), "
            "bluetooth=(), payment=(), document-domain=()"
        )

        # Content Security Policy for additional protection
        csp_policy = (
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: https:; "
            "font-src 'self'; "
            "connect-src 'self' https://api.openai.com https://api.x.ai https://api.anthropic.com https://generativelanguage.googleapis.com https://api.stripe.com https://api.pinata.cloud https://uploads.pinata.cloud; "
            "frame-ancestors 'none'; "
            "base-uri 'self'; "
            "form-action 'self'"
        )
        response.headers["Content-Security-Policy"] = csp_policy

        # Additional security headers
        response.headers["Strict-Transport-Security"] = (
            "max-age=31536000; includeSubDomains"
        )
        response.headers["X-Permitted-Cross-Domain-Policies"] = "none"

        # Remove server identification headers
        response.headers.pop("Server", None)
        response.headers.pop("X-Powered-By", None)

        return response

    return app


# =============================================================================
# region Decorators
# =============================================================================


def proper_casings(func):
    """
    Wrap a endpoint function to transform all incoming json_data
    from camelCase to snake_case, and transform any outgoing data
    from snake_case to camelCase (POST endpoints).
    """

    @wraps(func)
    def wrapper(*args, **kwargs):
        json_data = None
        if request.content_type == "application/json":
            json_data = request.get_json(silent=True) or {}
            json_data = snakeize_json(json_data)
            result = func(json_data, *args, **kwargs)
        else:
            result = func(*args, **kwargs)

        if isinstance(result, tuple):
            (data, status_code) = result
            result = (camelize_json(data), status_code)
            return result
        elif isinstance(result, dict):
            data = result
            data = camelize_json(data)
            return data
        else:
            return result

    return wrapper
