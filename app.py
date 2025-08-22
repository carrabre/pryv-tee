import json
import os
import time
from functools import wraps

from flask import (
    Flask,
    Response,
    redirect,
    render_template,
    request,
    send_file,
    stream_with_context,
)
from flask_cors import CORS

from ai_functions import (
    anonymize_prompt,
    calculate_price_for_text,
    generate_summary,
    stream_ai_response,
)
from crypto_functions import salt_wallet_address, verify_signature
from models import models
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
    purge_all_user_subscriptions,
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
from background import enqueue

if DEBUG:
    from dotenv import load_dotenv

    load_dotenv()


def create_app():
    app = Flask(__name__)

    # Validate critical environment variables
    required_env_vars = [
        "PNT_GATEWAY_HOST",
        "PNT_JWT",
        "OPENAI_API_KEY",
        "XAI_API_KEY",
        "PLAN_MAX_USD_SPENT_FREE",
        "PLAN_MAX_USD_SPENT_BASIC",
        "PLAN_MAX_USD_SPENT_PRO",
    ]

    missing_vars = [var for var in required_env_vars if not os.environ.get(var)]
    if missing_vars:
        print(
            f"ERROR: Missing required environment variables: {', '.join(missing_vars)}"
        )
        print("Please check your .env file and ensure all required variables are set.")
        # Don't exit in production, but log the error
        if DEBUG:
            raise EnvironmentError(
                f"Missing required environment variables: {missing_vars}"
            )

    # DISABLE REASON:
    # CORS is useful only in the context of browsers (which implement it),
    # and currently this seems to be blocking even valid requests.
    #
    # Restrict CORS to trusted origins only
    # CORS(
    #     app,
    #     origins=[
    #         "https://pryv.xyz",
    #         "https://*.pryv.xyz",
    #         "https://*.vercel.app",
    #         "https://*.hostedapp.work",  # Allow Oyster subdomains
    #         "http://localhost:3000",  # Local development
    #         "http://localhost:5000",  # Local Flask development
    #         "http://127.0.0.1:3000",  # Local development
    #         "http://127.0.0.1:5000",  # Local Flask development
    #         "http://localhost:8743",  # Local development
    #         "http://127.0.0.1:8743",  # Local development
    #     ],
    # )
    #
    CORS(app)

    with app.app_context():
        setup_pinata()

    # =========================================================================
    # region HTML
    # =========================================================================

    @app.route("/")
    def index():
        return f"""
            <p style='font-family: "San Francisco", "Helvetica Neue", "Segoe UI", Calibri, Ubuntu, "Liberation Sans", sans-serif;'>
                Secure server running in a TEE enclave.<br/>
                <small>Network hardening implemented as per <a href="/network-hardening-playbook.md">network-hardening-playbook.md</a></small><br/>
                {'<a href="/stripe-test">🧪 Test Stripe Subscriptions</a>' if DEBUG else ""}
            </p>
        """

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
            return  # Returns details about the error onto page in browser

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

    # =========================================================================
    # region User
    # =========================================================================

    @app.get("/user-hash")
    @proper_casings
    def get_uh():
        wallet_address = request.args.get("walletAddress")
        message = request.args.get("message")
        signature = request.args.get("signature")

        if (
            not isinstance(wallet_address, str)
            or not isinstance(message, str)
            or not isinstance(signature, str)
        ):
            return {"error": "Missing or invalid parameters."}, 400

        is_verified = verify_signature(message, signature, wallet_address)

        if not is_verified:
            return {"error": "Failed to verify."}, 403

        user_hash = salt_wallet_address(wallet_address)

        return {"user_hash": user_hash}, 200

    @app.get("/user")
    def get_u():
        user_hash = request.args.get("userHash")
        (user, _) = get_user(user_hash)

        public_user = {}
        public_user["tier"] = user["tier"]
        public_user["requestsLeft"] = {}

        # Calculate requests left for each model with at least one request made
        for model_id in user["requests_by_model"]:
            value = user["requests_by_model"][model_id]
            if value > 0:
                public_user["requestsLeft"][model_id] = calc_requests_left(
                    user,
                    model_id,
                )

        return {"user": public_user}, 200

    # =========================================================================
    # region Chat
    # =========================================================================

    @app.route("/prompt", methods=["OPTIONS"])
    def prompt_options():
        # Explicit CORS handling for preflight requests from http://localhost:8743
        allow_origin = "http://localhost:8743"
        resp = Response("", status=204)
        resp.headers["Access-Control-Allow-Origin"] = allow_origin
        resp.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
        resp.headers["Access-Control-Allow-Headers"] = "Content-Type, Accept"
        resp.headers["Vary"] = "Origin"
        # If using cookies: resp.headers["Access-Control-Allow-Credentials"] = "true"
        return resp

    @app.post("/prompt")
    def prompt():
        # Rate limiting check (basic implementation)
        client_ip = request.environ.get("HTTP_X_FORWARDED_FOR", request.remote_addr)
        if not client_ip or client_ip in ["127.0.0.1", "localhost"]:
            client_ip = request.environ.get("HTTP_X_REAL_IP", request.remote_addr)

        # Additional content-type validation
        if not request.is_json:
            return {"error": "Content-Type must be application/json"}, 400

        json_data = snakeize_json(request.get_json(silent=True) or {})

        if (
            "message" not in json_data
            or "model_id" not in json_data
            or "user_id" not in json_data
            or "chat_id" not in json_data
        ):
            return {"error": "Missing parameters."}, 400

        user_message = json_data["message"]

        if (
            not isinstance(user_message, dict)
            or "id" not in user_message
            or "content" not in user_message
            or "role" not in user_message
            or "created_at" not in user_message
        ):
            return {"error": 'Missing parameters in "message".'}, 400

        user_message_id = user_message["id"]
        user_message_content = user_message["content"]
        user_message_role = user_message["role"]
        user_message_created_at = user_message["created_at"]
        #
        model_id = json_data["model_id"]
        user_id = json_data["user_id"]
        chat_id = json_data["chat_id"]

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
            return {"error": "Invalid parameters."}, 400

        # Optional variables
        context = json_data.get("context")
        #
        if not isinstance(context, str):
            context = None

        # Testing variables
        no_save = json_data.get("no_save")
        no_pii_redaction = json_data.get("no_pii_redaction")
        #
        if not isinstance(no_save, bool):
            no_save = False
        if not isinstance(no_pii_redaction, bool):
            no_pii_redaction = False

        # Get user
        (user, old_user_file_id) = get_user(user_id)
        limit = plans[user["tier"]]["max_usd_spent"]

        # Ensure user has not reached their spending limit
        current_time_in_period = now() - user["period_begin_time"]
        is_new_period = current_time_in_period > MONTH_MILLISECONDS
        if not is_new_period and user["usd_spent_in_period"] > limit:
            time_until_reset = MONTH_MILLISECONDS - current_time_in_period
            days_until_reset = round(time_until_reset / 1000 / 60 / 60 / 24, 1)
            return {
                "limit_reached": True,
                "timeUntilReset": time_until_reset,
                "daysUntilReset": days_until_reset,
            }, 200

        # Get chat
        (chat, old_chat_file_id) = get_chat(user_id, chat_id)

        # Save user message (do not block stream)
        if not no_save:
            chat["messages"].append(user_message)
            def _save_user_msg():
                save_chat(
                    chat,
                    user_id,
                    chat_id,
                    old_chat_file_id,
                )
            enqueue(_save_user_msg)

        pii_parameters: dict[str, str] = chat["pii_parameters"]

        analysis = anonymize_prompt(user_message_content)
        clean_prompt: str = analysis["clean_prompt"]
        new_pii_parameters: dict[str, str] = analysis["pii_parameters"]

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

        if no_pii_redaction:  # Reset hiding PII, based on DEV parameter
            clean_prompt = user_message_content

        # Calculate price for prompt
        input_price = calculate_price_for_text(clean_prompt, "input", model_id)
        dbg(f"input_price ${input_price:8f}")

        def ndjson_response():
            assistant_message = {}
            assistant_message_id = generate_uuid()
            assistant_message_parts = []
            has_user_exited = False

            try:
                yield json.dumps(
                    {
                        "piiParameters": pii_parameters,
                        "assistantMessageId": assistant_message_id,
                    }
                ) + "\n"

                # Stream AI response using secure client (implements network hardening)
                for words in stream_ai_response(clean_prompt, model_id, context):
                    assistant_message_parts.extend(words)
                    yield json.dumps({"w": words}) + "\n"
            except GeneratorExit:
                # Client disconnected mid-stream
                dbg("Client disconnected mid-stream")
                has_user_exited = True
            except Exception as e:
                raise e
            finally:
                # Make the complete message with PII
                clean_message = " ".join(assistant_message_parts)
                message_with_pii = multireplace(
                    text=clean_message,
                    rep=pii_parameters,
                )

                clean_summary = clean_message
                if len(clean_message) >= MIN_MESSAGE_LENGTH_FOR_SUMMARY:
                    clean_summary = generate_summary(clean_message)

                assistant_message = {
                    "id": assistant_message_id,
                    "content": message_with_pii,
                    "summary": clean_summary,
                    "model_id": model_id,
                    "role": "assistant",
                    "created_at": now(),
                }

                # Persist in background
                if not no_save:
                    def _save_assistant():
                        # append and replace chat
                        chat["messages"].append(assistant_message)
                        save_chat(
                            chat,
                            user_id,
                            chat_id,
                            old_chat_file_id,
                        )
                        # update history
                        update_chat_history(
                            user_id,
                            chat_id,
                            clean_context=clean_prompt,
                            pii_parameters=pii_parameters,
                        )
                        # update user accounting
                        output_price = calculate_price_for_text(
                            message_with_pii, "output", model_id
                        )
                        total_price = input_price + output_price
                        user["usd_spent_in_period"] += total_price
                        spent_on_model = user["spent_on_model"].get(model_id, 0)
                        user["spent_on_model"][model_id] = spent_on_model + total_price
                        requests_made = user["requests_by_model"].get(model_id, 0)
                        user["requests_by_model"][model_id] = requests_made + 1
                        if is_new_period:
                            # Override values, starting from this very prompt request
                            user["period_begin_time"] = now()
                            user["usd_spent_in_period"] = total_price
                            user["spent_on_model"] = {model_id: total_price}
                            user["requests_by_model"] = {model_id: 1}

                        save_user(user, user_id, old_user_file_id)
                    enqueue(_save_assistant)

            if not has_user_exited:
                yield json.dumps(
                    {
                        "complete": True,
                        "assistantMessage": assistant_message,
                    }
                ) + "\n"

        # Explicit CORS for POST response
        allow_origin = "http://localhost:8743"
        resp = Response(
            stream_with_context(ndjson_response()),
            mimetype="application/x-ndjson",
        )
        resp.headers["Access-Control-Allow-Origin"] = allow_origin
        resp.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
        resp.headers["Access-Control-Allow-Headers"] = "Content-Type, Accept"
        resp.headers["Vary"] = "Origin"
        # If using cookies: resp.headers["Access-Control-Allow-Credentials"] = "true"
        return resp

    @app.get("/chat")
    @proper_casings
    def get_c():
        user_id = request.args.get("userId")
        chat_id = request.args.get("chatId")
        (chat, _) = get_chat(user_id, chat_id)
        return chat

    @app.get("/chat-with-history")
    @proper_casings
    def get_chat_with_history():
        user_id = request.args.get("userId")
        chat_id = request.args.get("chatId")
        (chat, _) = get_chat(user_id, chat_id)
        history = get_chat_history(user_id)
        return {"chat": chat, "chat_history": history}, 200

    @app.delete("/chat")
    @proper_casings
    def delete_c(json_data: dict):
        user_id = json_data.get("user_id")
        chat_id = json_data.get("chat_id")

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
    @proper_casings
    def get_ch():
        user_id = request.args.get("userId")
        return get_chat_history(user_id)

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

        dbg_stripe(f"🔍 Subscription status check for: {user_id}")

        if not user_id:
            dbg_stripe(f"❌ No userId provided")
            return {"error": "userId is required."}, 400

        def log_status_line(uid: str, status_obj: dict):
            try:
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

        try:
            user_subscription = get_user_subscription(user_id)
            if not user_subscription:
                return {"error": "No subscription found."}, 404

            # Get latest details from Stripe
            stripe_subscription = get_subscription_from_stripe(
                user_subscription["subscription_id"]
            )
            
            # Also include user tier information for UI consistency
            user_hash = salt_wallet_address(user_id)
            (user, _) = get_user(user_hash)
            
            # Add user tier to the response
            stripe_subscription["user_tier"] = user["tier"]
            
            return stripe_subscription, 200
        except Exception as e:
            return {"error": str(e)}, 400

    @app.get("/plan-status")
    def get_plan_status():
        """Get comprehensive plan status including user tier and subscription details."""
        user_id = request.args.get("userId")

        if not user_id:
            return {"error": "userId is required."}, 400

        try:
            # Get user tier from user data
            user_hash = salt_wallet_address(user_id)
            (user, _) = get_user(user_hash)
            
            # Get subscription status
            subscription_status = check_user_has_active_subscription(user_id)
            
            # Get subscription details if available
            subscription_details = None
            if subscription_status.get("has_subscription"):
                try:
                    user_subscription = get_user_subscription(user_id)
                    if user_subscription:
                        subscription_details = {
                            "subscription_id": user_subscription.get("subscription_id"),
                            "status": user_subscription.get("status"),
                            "plan_id": user_subscription.get("plan_id"),
                            "current_period_end": user_subscription.get("current_period_end"),
                            "cancel_at_period_end": user_subscription.get("cancel_at_period_end", False),
                            "canceled_at": user_subscription.get("canceled_at"),
                        }
                except Exception as e:
                    dbg_stripe(f"Failed to get subscription details: {e}")
            
            # Calculate time remaining for ending subscriptions
            time_remaining_info = None
            if subscription_status.get("is_ending"):
                expires_at = subscription_status.get("expires_at")
                if expires_at:
                    current_time = now()
                    time_remaining_ms = expires_at - current_time
                    days_remaining = max(0, int(time_remaining_ms / (24 * 60 * 60 * 1000)))
                    hours_remaining = max(0, int((time_remaining_ms % (24 * 60 * 60 * 1000)) / (60 * 60 * 1000)))
                    
                    time_remaining_info = {
                        "days_remaining": days_remaining,
                        "hours_remaining": hours_remaining,
                        "expires_at": expires_at,
                        "expires_at_formatted": None,  # Frontend can format this
                    }

            return {
                "user_tier": user["tier"],
                "subscription_status": subscription_status,
                "subscription_details": subscription_details,
                "plan_limits": plans[user["tier"]],
                "time_remaining": time_remaining_info,
            }, 200
            
        except Exception as e:
            return {"error": str(e)}, 400

    @app.post("/stripe/create-checkout-session")
    def create_checkout_session():
        """Create a Stripe checkout session securely on the server"""
        from pinata import STRIPE_API_BASE, stripe_httpx

        json_data = request.get_json(silent=True) or {}

        # Force debug logging to see what's happening
        dbg_stripe(
            f"🛒 Creating checkout session for user: {json_data.get('userId')}, price: {json_data.get('priceId')}"
        )

        if "userId" not in json_data or "priceId" not in json_data:
            dbg_stripe(f"❌ Missing required fields: {json_data}")
            return {"error": "userId and priceId are required."}, 400

        try:
            # Create checkout session with Stripe - LOCALHOST SUCCESS FIRST
            session_data = {
                "payment_method_types[0]": "card",
                "line_items[0][price]": json_data["priceId"],
                "line_items[0][quantity]": "1",
                "mode": "subscription",
                "success_url": f"{request.host_url}success?session_id={{CHECKOUT_SESSION_ID}}",
                "cancel_url": "https://pryv.xyz/chat?payment=cancelled",
                "metadata[user_id]": json_data["userId"],
            }

            dbg_stripe(f"📤 Sending request to Stripe with redirects to pryv.xyz")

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

    @app.get("/subscription-updated")
    def subscription_update_success():
        """Success page for subscription updates/changes."""
        session_id = request.args.get("session_id", "")
        user_id = request.args.get("user_id", "")
        
        # Get the updated user tier to show in the success message
        tier_display = "Premium"
        if user_id:
            try:
                user_hash = salt_wallet_address(user_id)
                (user, _) = get_user(user_hash)
                tier_name = user["tier"].capitalize()
                if tier_name == "Pro":
                    tier_display = "Pro"
                elif tier_name == "Basic":
                    tier_display = "Basic"
                else:
                    tier_display = "Premium"
            except:
                pass  # Use default if we can't get user tier

        return (
            f"""
            <html>
                <head>
                    <meta charset="utf-8">
                    <meta name="viewport" content="width=device-width, initial-scale=1">
                    <title>Subscription Updated · Pryv</title>
                    <style>
                        :root {{ --brand:#87CEEE; --brand-dark:#6bb9df; --bg:#f8fbff; --text:#0f2137; --muted:#4f6b8a; }}
                        * {{ box-sizing: border-box; }}
                        body {{ margin:0; font-family: -apple-system,BlinkMacSystemFont,Segoe UI,Roboto,Helvetica,Arial,sans-serif; color: var(--text); background: radial-gradient(1000px 600px at 50% -50%, rgba(135,206,238,.35), transparent), linear-gradient(180deg, #ffffff, var(--bg)); min-height:100vh; display:flex; align-items:center; justify-content:center; }}
                        .card {{ background:#fff; width:min(680px,92vw); border-radius:20px; padding:48px 40px; box-shadow: 0 20px 60px rgba(16,24,40,.12), 0 4px 12px rgba(16,24,40,.06); text-align:center; }}
                        .logo {{ width:84px; height:84px; margin:0 auto 16px; display:block; }}
                        h1 {{ font-size:32px; margin:10px 0 8px; }}
                        .lead {{ font-size:18px; color: var(--muted); margin:0 0 18px; }}
                        .badge {{ display:inline-flex; align-items:center; gap:8px; padding:8px 12px; background:rgba(135,206,238,.16); border:1px solid rgba(135,206,238,.35); color:#0f2137; border-radius:999px; font-weight:600; font-size:14px; margin-bottom:12px; }}
                        .cta {{ display:inline-block; margin-top:18px; background:var(--brand); color:#0b1f33; padding:12px 20px; border-radius:12px; font-weight:700; text-decoration:none; box-shadow: 0 8px 20px rgba(135,206,238,.45); transition: transform .06s ease, box-shadow .2s ease, background .2s ease; }}
                        .cta:hover {{ transform: translateY(-1px); background: var(--brand-dark); box-shadow: 0 10px 24px rgba(135,206,238,.55); }}
                        .meta {{ color:#6b7b93; font-size:12px; margin-top:16px; }}
                    </style>
                    <script>
                        setTimeout(function() {{
                            window.location.href = 'https://pryv.xyz/chat?subscription=updated&user_id={user_id}';
                        }}, 3000);
                    </script>
                </head>
                <body>
                    <div class="card">
                        <svg class="logo" viewBox="0 0 334 354" xmlns="http://www.w3.org/2000/svg" aria-label="Pryv">
                            <path d="M31.1261 168.335H178.242V353.645H31.1261V168.335Z" fill="white"/>
                            <path d="M0.000237099 167C0.000237099 145.069 4.31982 123.353 12.7123 103.092C21.1049 82.8304 33.406 64.4205 48.9134 48.9131C64.4207 33.4058 82.8307 21.1046 103.092 12.7121C123.353 4.31958 145.069 -9.58621e-07 167 0C188.931 9.58626e-07 210.647 4.31958 230.908 12.7121C251.17 21.1046 269.58 33.4058 285.087 48.9131C300.594 64.4205 312.895 82.8305 321.288 103.092C329.68 123.353 334 145.069 334 167H271.496C271.496 153.277 268.794 139.689 263.542 127.011C258.291 114.333 250.594 102.813 240.89 93.1098C231.187 83.4064 219.667 75.7093 206.989 70.4578C194.311 65.2064 180.723 62.5035 167 62.5035C153.277 62.5035 139.689 65.2064 127.011 70.4578C114.333 75.7093 102.813 83.4064 93.11 93.1098C83.4067 102.813 75.7095 114.333 70.4581 127.011C65.2066 139.689 62.5038 153.277 62.5038 167H0.000237099Z" fill="#87CEEE"/>
                            <path d="M0.000237099 167L62.5133 167V353.647H0L0.000237099 167Z" fill="#87CEEE"/>
                            <path d="M334 167L226.834 167L223.19 244.379L119.669 260.324V353.647H334V167Z" fill="#87CEEE"/>
                            <path d="M272.384 167.446C272.384 225.399 225.404 272.379 167.451 272.379C109.498 272.379 62.5184 225.399 62.5184 167.446C62.5184 109.493 109.498 62.513 167.451 62.513C225.404 62.513 272.384 109.493 272.384 167.446Z" fill="white"/>
                            <path d="M200.931 166.998C200.931 185.741 185.738 200.934 166.996 200.934C148.253 200.934 133.06 185.741 133.06 166.998C133.06 148.256 148.253 133.063 166.996 133.063C185.738 133.063 200.931 148.256 200.931 166.998Z" fill="#87CEEB"/>
                        </svg>
                        <div class="badge">✅ Subscription updated</div>
                        <h1>Your plan is now {tier_display}</h1>
                        <p class="lead">Your subscription changes have been applied successfully. Enjoy your updated plan benefits!</p>
                        <a class="cta" href="https://pryv.xyz/chat?subscription=updated&user_id={user_id}" aria-label="Continue to chat">Continue to chat →</a>
                        <div class="meta">You'll be redirected automatically in 3 seconds.</div>
                    </div>
                </body>
            </html>
            """
        ).replace("__SESSION_ID__", session_id)

    @app.get("/subscription-cancelled")
    def subscription_cancellation_success():
        """Success page for subscription cancellations."""
        user_id = request.args.get("user_id", "")
        
        # Get cancellation details
        days_remaining = 0
        if user_id:
            try:
                subscription_status = check_user_has_active_subscription(user_id)
                if subscription_status.get("is_ending"):
                    expires_at = subscription_status.get("expires_at")
                    if expires_at:
                        current_time = now()
                        time_remaining_ms = expires_at - current_time
                        days_remaining = max(0, int(time_remaining_ms / (24 * 60 * 60 * 1000)))
            except:
                pass

        return (
            f"""
            <html>
                <head>
                    <meta charset="utf-8">
                    <meta name="viewport" content="width=device-width, initial-scale=1">
                    <title>Subscription Cancelled · Pryv</title>
                    <style>
                        :root {{ --brand:#87CEEE; --brand-dark:#6bb9df; --bg:#f8fbff; --text:#0f2137; --muted:#4f6b8a; }}
                        * {{ box-sizing: border-box; }}
                        body {{ margin:0; font-family: -apple-system,BlinkMacSystemFont,Segoe UI,Roboto,Helvetica,Arial,sans-serif; color: var(--text); background: radial-gradient(1000px 600px at 50% -50%, rgba(135,206,238,.35), transparent), linear-gradient(180deg, #ffffff, var(--bg)); min-height:100vh; display:flex; align-items:center; justify-content:center; }}
                        .card {{ background:#fff; width:min(680px,92vw); border-radius:20px; padding:48px 40px; box-shadow: 0 20px 60px rgba(16,24,40,.12), 0 4px 12px rgba(16,24,40,.06); text-align:center; }}
                        .logo {{ width:84px; height:84px; margin:0 auto 16px; display:block; }}
                        h1 {{ font-size:32px; margin:10px 0 8px; }}
                        .lead {{ font-size:18px; color: var(--muted); margin:0 0 18px; }}
                        .badge {{ display:inline-flex; align-items:center; gap:8px; padding:8px 12px; background:rgba(255,193,7,.16); border:1px solid rgba(255,193,7,.35); color:#0f2137; border-radius:999px; font-weight:600; font-size:14px; margin-bottom:12px; }}
                        .cta {{ display:inline-block; margin-top:18px; background:var(--brand); color:#0b1f33; padding:12px 20px; border-radius:12px; font-weight:700; text-decoration:none; box-shadow: 0 8px 20px rgba(135,206,238,.45); transition: transform .06s ease, box-shadow .2s ease, background .2s ease; }}
                        .cta:hover {{ transform: translateY(-1px); background: var(--brand-dark); box-shadow: 0 10px 24px rgba(135,206,238,.55); }}
                        .meta {{ color:#6b7b93; font-size:12px; margin-top:16px; }}
                        .remaining {{ background:#f8f9fa; padding:16px; border-radius:8px; margin:16px 0; }}
                    </style>
                    <script>
                        setTimeout(function() {{
                            window.location.href = 'https://pryv.xyz/chat?subscription=cancelled&user_id={user_id}';
                        }}, 4000);
                    </script>
                </head>
                <body>
                    <div class="card">
                        <svg class="logo" viewBox="0 0 334 354" xmlns="http://www.w3.org/2000/svg" aria-label="Pryv">
                            <path d="M31.1261 168.335H178.242V353.645H31.1261V168.335Z" fill="white"/>
                            <path d="M0.000237099 167C0.000237099 145.069 4.31982 123.353 12.7123 103.092C21.1049 82.8304 33.406 64.4205 48.9134 48.9131C64.4207 33.4058 82.8307 21.1046 103.092 12.7121C123.353 4.31958 145.069 -9.58621e-07 167 0C188.931 9.58626e-07 210.647 4.31958 230.908 12.7121C251.17 21.1046 269.58 33.4058 285.087 48.9131C300.594 64.4205 312.895 82.8305 321.288 103.092C329.68 123.353 334 145.069 334 167H271.496C271.496 153.277 268.794 139.689 263.542 127.011C258.291 114.333 250.594 102.813 240.89 93.1098C231.187 83.4064 219.667 75.7093 206.989 70.4578C194.311 65.2064 180.723 62.5035 167 62.5035C153.277 62.5035 139.689 65.2064 127.011 70.4578C114.333 75.7093 102.813 83.4064 93.11 93.1098C83.4067 102.813 75.7095 114.333 70.4581 127.011C65.2066 139.689 62.5038 153.277 62.5038 167H0.000237099Z" fill="#87CEEE"/>
                            <path d="M0.000237099 167L62.5133 167V353.647H0L0.000237099 167Z" fill="#87CEEE"/>
                            <path d="M334 167L226.834 167L223.19 244.379L119.669 260.324V353.647H334V167Z" fill="#87CEEE"/>
                            <path d="M272.384 167.446C272.384 225.399 225.404 272.379 167.451 272.379C109.498 272.379 62.5184 225.399 62.5184 167.446C62.5184 109.493 109.498 62.513 167.451 62.513C225.404 62.513 272.384 109.493 272.384 167.446Z" fill="white"/>
                            <path d="M200.931 166.998C200.931 185.741 185.738 200.934 166.996 200.934C148.253 200.934 133.06 185.741 133.60 166.998C133.060 148.256 148.253 133.063 166.996 133.063C185.738 133.063 200.931 148.256 200.931 166.998Z" fill="#87CEEB"/>
                        </svg>
                        <div class="badge">⚠️ Subscription cancelled</div>
                        <h1>Your subscription has been cancelled</h1>
                        <p class="lead">Your subscription will remain active until the end of your current billing period.</p>
                        {f'<div class="remaining"><strong>You have {days_remaining} days remaining</strong> of premium access.</div>' if days_remaining > 0 else ''}
                        <a class="cta" href="https://pryv.xyz/chat?subscription=cancelled&user_id={user_id}" aria-label="Continue to chat">Continue to chat →</a>
                        <div class="meta">You'll be redirected automatically in 4 seconds.</div>
                        <div class="meta"><small>You can reactivate anytime before your plan expires.</small></div>
                    </div>
                </body>
            </html>
            """
        )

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

        # Auto-store subscription for localhost testing
        if session_id:
            dbg_stripe(f"🔄 Attempting auto-storage for session: {session_id}")
            try:
                from pinata import (
                    STRIPE_API_BASE,
                    get_subscription_from_stripe,
                    save_user_subscription,
                    stripe_httpx,
                )

                dbg_stripe(f"📤 Fetching session from Stripe...")
                response = stripe_httpx.get(
                    f"{STRIPE_API_BASE}/checkout/sessions/{session_id}"
                )

                dbg_stripe(f"📥 Session fetch response: {response.status_code}")

                if response.status_code == 200:
                    session = response.json()
                    user_id = session["metadata"].get("user_id")
                    subscription_id = session.get("subscription")

                    dbg_stripe(
                        f"📋 Session data - User: {user_id}, Subscription: {subscription_id}"
                    )

                    if user_id and subscription_id:
                        dbg_stripe(f"💾 Fetching subscription details from Stripe...")

                        subscription_details = get_subscription_from_stripe(
                            subscription_id
                        )
                        dbg_stripe(
                            f"📋 Subscription details: {subscription_details.get('status') if subscription_details else 'FAILED'}"
                        )

                        if subscription_details:
                            dbg_stripe(f"💾 Saving to IPFS...")
                            result = save_user_subscription(
                                user_id=user_id,
                                subscription_id=subscription_id,
                                status=subscription_details["status"],
                                webhook_data=subscription_details,
                            )
                            dbg_stripe(f"✅ IPFS save result: {result}")
                        else:
                            dbg_stripe(f"❌ Could not get subscription details")
                            elog_on_pinata(
                                request.path,
                                {
                                    "error": "missing subscription_details",
                                    "user_id": user_id,
                                    "subscription_id": subscription_id,
                                    "session_id": session_id,
                                },
                            )
                    else:
                        dbg_stripe(
                            f"⚠️ Missing data - User: {bool(user_id)}, Sub: {bool(subscription_id)}"
                        )
                        elog_on_pinata(
                            request.path,
                            {
                                "error": "missing user_id or subscription_id",
                                "user_id": user_id,
                                "subscription_id": subscription_id,
                                "session_id": session_id,
                            },
                        )
                else:
                    dbg_stripe(f"❌ Session fetch failed: {response.status_code}")
                    elog_on_pinata(
                        request.path,
                        {
                            "error": "failed to fetch session",
                            "session_id": session_id,
                        },
                    )
            except Exception as e:
                dbg_stripe(f"❌ Auto-storage error: {str(e)}")

                elog_on_pinata(
                    request.path,
                    {
                        "error": str(e),
                        "session_id": session_id,
                    },
                )

                if DEBUG:
                    import traceback

                    dbg_stripe(f"🔍 Full traceback: {traceback.format_exc()}")
        else:
            elog_on_pinata(request.path, {"error": "missing session_id"})
            dbg_stripe(f"⚠️ No session_id provided")

        return (
            """
            <html>
                <head>
                    <meta charset="utf-8">
                    <meta name="viewport" content="width=device-width, initial-scale=1">
                    <title>Payment Successful · Pryv</title>
                    <style>
                        :root { --brand:#87CEEE; --brand-dark:#6bb9df; --bg:#f8fbff; --text:#0f2137; --muted:#4f6b8a; }
                        * { box-sizing: border-box; }
                        body { margin:0; font-family: -apple-system,BlinkMacSystemFont,Segoe UI,Roboto,Helvetica,Arial,sans-serif; color: var(--text); background: radial-gradient(1000px 600px at 50% -50%, rgba(135,206,238,.35), transparent), linear-gradient(180deg, #ffffff, var(--bg)); min-height:100vh; display:flex; align-items:center; justify-content:center; }
                        .card { background:#fff; width:min(680px,92vw); border-radius:20px; padding:48px 40px; box-shadow: 0 20px 60px rgba(16,24,40,.12), 0 4px 12px rgba(16,24,40,.06); text-align:center; }
                        .logo { width:84px; height:84px; margin:0 auto 16px; display:block; }
                        h1 { font-size:32px; margin:10px 0 8px; }
                        .lead { font-size:18px; color: var(--muted); margin:0 0 18px; }
                        .badge { display:inline-flex; align-items:center; gap:8px; padding:8px 12px; background:rgba(135,206,238,.16); border:1px solid rgba(135,206,238,.35); color:#0f2137; border-radius:999px; font-weight:600; font-size:14px; margin-bottom:12px; }
                        .cta { display:inline-block; margin-top:18px; background:var(--brand); color:#0b1f33; padding:12px 20px; border-radius:12px; font-weight:700; text-decoration:none; box-shadow: 0 8px 20px rgba(135,206,238,.45); transition: transform .06s ease, box-shadow .2s ease, background .2s ease; }
                        .cta:hover { transform: translateY(-1px); background: var(--brand-dark); box-shadow: 0 10px 24px rgba(135,206,238,.55); }
                        .meta { color:#6b7b93; font-size:12px; margin-top:16px; }
                    </style>
                    <script>
                        setTimeout(function() {
                            window.location.href = 'https://pryv.xyz/chat?payment=success&session_id=__SESSION_ID__';
                        }, 3000);
                    </script>
                </head>
                <body>
                    <div class="card">
                        <svg class="logo" viewBox="0 0 334 354" xmlns="http://www.w3.org/2000/svg" aria-label="Pryv">
                            <path d="M31.1261 168.335H178.242V353.645H31.1261V168.335Z" fill="white"/>
                            <path d="M0.000237099 167C0.000237099 145.069 4.31982 123.353 12.7123 103.092C21.1049 82.8304 33.406 64.4205 48.9134 48.9131C64.4207 33.4058 82.8307 21.1046 103.092 12.7121C123.353 4.31958 145.069 -9.58621e-07 167 0C188.931 9.58626e-07 210.647 4.31958 230.908 12.7121C251.17 21.1046 269.58 33.4058 285.087 48.9131C300.594 64.4205 312.895 82.8305 321.288 103.092C329.68 123.353 334 145.069 334 167H271.496C271.496 153.277 268.794 139.689 263.542 127.011C258.291 114.333 250.594 102.813 240.89 93.1098C231.187 83.4064 219.667 75.7093 206.989 70.4578C194.311 65.2064 180.723 62.5035 167 62.5035C153.277 62.5035 139.689 65.2064 127.011 70.4578C114.333 75.7093 102.813 83.4064 93.11 93.1098C83.4067 102.813 75.7095 114.333 70.4581 127.011C65.2066 139.689 62.5038 153.277 62.5038 167H0.000237099Z" fill="#87CEEE"/>
                            <path d="M0.000237099 167L62.5133 167V353.647H0L0.000237099 167Z" fill="#87CEEE"/>
                            <path d="M334 167L226.834 167L223.19 244.379L119.669 260.324V353.647H334V167Z" fill="#87CEEE"/>
                            <path d="M272.384 167.446C272.384 225.399 225.404 272.379 167.451 272.379C109.498 272.379 62.5184 225.399 62.5184 167.446C62.5184 109.493 109.498 62.513 167.451 62.513C225.404 62.513 272.384 109.493 272.384 167.446Z" fill="white"/>
                            <path d="M200.931 166.998C200.931 185.741 185.738 200.934 166.996 200.934C148.253 200.934 133.06 185.741 133.06 166.998C133.06 148.256 148.253 133.063 166.996 133.063C185.738 133.063 200.931 148.256 200.931 166.998Z" fill="#87CEEE"/>
                        </svg>
                        <div class="badge">✅ Payment successful</div>
                        <h1>Welcome to Pryv Premium</h1>
                        <p class="lead">Your subscription is active. You now have priority access, higher limits, and faster responses in chat.</p>
                        <a class="cta" href="https://pryv.xyz/chat?payment=success&session_id=__SESSION_ID__" aria-label="Continue to chat">Continue to chat →</a>
                        <div class="meta">You'll be redirected automatically in 3 seconds.</div>
                        <div class="meta"><small>Session ID: __SESSION_ID__</small></div>
                    </div>
                </body>
            </html>
            """
        ).replace("__SESSION_ID__", session_id or "")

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
        payload = request.get_data()
        signature = request.headers.get("Stripe-Signature")

        if not signature:
            dbg_stripe("Webhook rejected: Missing Stripe signature")
            error_details = {"error": "Missing Stripe signature."}
            elog_on_pinata(request.path, error_details)
            return error_details, 400

        # Skip signature verification in development mode for testing
        if not DEBUG and not verify_webhook_signature(payload, signature):
            dbg_stripe("Webhook rejected: Invalid signature")
            error_details = {"error": "Invalid signature."}
            elog_on_pinata(request.path, error_details)
            return error_details, 400

        try:
            event = json.loads(payload)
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

                if user_id and session["mode"] == "subscription":
                    dbg_stripe(
                        "💳 Processing completed checkout for subscription",
                        {"user_id": user_id, "session_id": session["id"]},
                    )

                    # Get the subscription ID from the session
                    subscription_id = session.get("subscription")
                    if subscription_id:
                        # Fetch subscription details from Stripe to store complete data
                        try:
                            subscription_details = get_subscription_from_stripe(
                                subscription_id
                            )
                            save_user_subscription(
                                user_id=user_id,
                                subscription_id=subscription_id,
                                status=subscription_details["status"],
                                webhook_data=subscription_details,
                            )
                            dbg_stripe(
                                "✅ Subscription immediately saved to IPFS",
                                {
                                    "user_id": user_id,
                                    "subscription_id": subscription_id,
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
                user_id = subscription["metadata"].get("user_id")

                if user_id:
                    dbg_stripe(
                        "📝 Processing subscription creation",
                        {"user_id": user_id, "subscription_id": subscription["id"]},
                    )
                    save_user_subscription(
                        user_id=user_id,
                        subscription_id=subscription["id"],
                        status=subscription["status"],
                        webhook_data=subscription,
                    )
                    dbg_stripe(
                        "✅ Subscription creation saved to IPFS",
                        {"user_id": user_id, "subscription_id": subscription["id"]},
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
                user_id = subscription["metadata"].get("user_id")

                if user_id:
                    dbg_stripe(
                        "🔄 Processing subscription update",
                        {
                            "user_id": user_id,
                            "subscription_id": subscription["id"],
                            "status": subscription["status"],
                        },
                    )
                    save_user_subscription(
                        user_id=user_id,
                        subscription_id=subscription["id"],
                        status=subscription["status"],
                        webhook_data=subscription,
                    )
                    dbg_stripe(
                        "✅ Subscription update saved to IPFS",
                        {"user_id": user_id, "status": subscription["status"]},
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
                user_id = subscription["metadata"].get("user_id")

                if user_id:
                    dbg_stripe(
                        "🗑️ Processing subscription deletion",
                        {"user_id": user_id, "subscription_id": subscription["id"]},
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
                        user_id = subscription_details["metadata"].get("user_id")

                        if user_id:
                            dbg_stripe(
                                "💰 Processing successful payment for subscription",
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
                                "✅ Payment success updated in IPFS",
                                {"user_id": user_id},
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
                        user_id = subscription_details["metadata"].get("user_id")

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
        # Use custom success page for subscription updates, include user_id for personalization
        action = json_data.get("action", "update")  # "update" or "cancel"
        if action == "cancel":
            default_return_url = f"{request.host_url}subscription-cancelled?user_id={user_id}" if user_id else f"{request.host_url}subscription-cancelled"
        else:
            default_return_url = f"{request.host_url}subscription-updated?user_id={user_id}" if user_id else f"{request.host_url}subscription-updated"
        return_url = json_data.get("returnUrl") or default_return_url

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
            stripe_subscription = get_subscription_from_stripe(subscription_id)
            customer_id = stripe_subscription.get("customer")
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
                            # Enable comprehensive subscription management features
                            "features[invoice_history][enabled]": "true",
                            "features[payment_method_update][enabled]": "true",
                            "features[subscription_cancel][enabled]": "true",
                            "features[subscription_cancel][mode]": "at_period_end",
                            "features[subscription_update][enabled]": "true",
                            "features[subscription_update][default_allowed_updates][]": "price",
                            "features[subscription_update][proration_behavior]": "create_prorations",
                            # Include available products for upgrades/downgrades
                            "features[subscription_update][products][0][product]": os.environ.get("STRIPE_PRODUCT_ID_BASIC", ""),
                            "features[subscription_update][products][0][prices][]": os.environ.get("STRIPE_PRICE_ID_BASIC", ""),
                            "features[subscription_update][products][1][product]": os.environ.get("STRIPE_PRODUCT_ID_PRO", ""),
                            "features[subscription_update][products][1][prices][]": os.environ.get("STRIPE_PRICE_ID_PRO", ""),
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

    @app.post("/stripe/manage-subscription")
    def manage_subscription():
        """Simplified endpoint to manage subscription with automatic redirect setup."""
        json_data = request.get_json(silent=True) or {}
        user_id = json_data.get("userId")

        if not user_id:
            return {"error": "userId is required."}, 400

        try:
            from pinata import STRIPE_API_BASE, stripe_httpx
            
            # Get user subscription
            user_subscription = get_user_subscription(user_id)
            if not user_subscription:
                return {"error": "No subscription found for user."}, 404

            subscription_id = user_subscription.get("subscription_id")
            
            # Fetch subscription details to get the customer id
            stripe_subscription = get_subscription_from_stripe(subscription_id)
            customer_id = stripe_subscription.get("customer")
            
            if not customer_id:
                return {"error": "Stripe subscription has no customer id."}, 400

            # Create portal session with custom return URL
            return_url = f"{request.host_url}subscription-updated?user_id={user_id}"
            
            data = {
                "customer": customer_id,
                "return_url": return_url,
            }
            
            response = stripe_httpx.post(f"{STRIPE_API_BASE}/billing_portal/sessions", data=data)
            
            if response.status_code == 200:
                portal = response.json()
                return {
                    "success": True,
                    "portal_url": portal.get("url"),
                    "message": "Portal session created successfully"
                }, 200
            else:
                return {
                    "error": "Failed to create portal session",
                    "details": response.text,
                }, 400
                
        except Exception as e:
            return {"error": str(e)}, 400

    # =========================================================================
    # region Admin
    # =========================================================================

    @app.post("/admin/purge-subscriptions")
    def admin_purge_subscriptions():
        # Simple protection: require ADMIN_TOKEN or allow in DEBUG
        admin_token = request.headers.get("X-Admin-Token") or request.args.get("admin_token")
        expected = os.environ.get("ADMIN_TOKEN")
        if not (DEBUG or (expected and admin_token == expected)):
            return {"error": "unauthorized"}, 401

        try:
            summary = purge_all_user_subscriptions()
            return {"ok": True, **summary}, 200
        except Exception as e:
            elog_on_pinata(request.path, {"error": str(e)})
            return {"ok": False, "error": str(e)}, 500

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
            "connect-src 'self' https://api.openai.com https://api.x.ai https://api.stripe.com https://api.pinata.cloud https://uploads.pinata.cloud; "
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
    def wrapper():
        json_data = None
        if request.content_type == "application/json":
            json_data = request.get_json(silent=True) or {}
            json_data = snakeize_json(json_data)
            result = func(json_data)
        else:
            result = func()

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
