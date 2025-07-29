import json
import os
import time
import uuid

from flask import Flask, Response, request, send_file, stream_with_context, render_template
from flask_cors import CORS

from functions import anonymize_prompt, stream_ai_response
from pinata import (
    add_to_chat_history,
    delete_chat,
    delete_chat_history,
    get_chat,
    get_chat_history,
    remove_from_chat_history,
    save_chat_message,
    setup_pinata,
    save_user_subscription,
    get_user_subscription,
    check_user_has_active_subscription,
    get_available_price_ids,
    get_subscription_from_stripe,
    remove_user_subscription,
    verify_webhook_signature,
)
from utils import (
    DEBUG,
    MAX_TEXT_PROMPT_LENGTH,
    MIN_USER_ID_LENGTH,
    MIN_CHAT_ID_LENGTH,
    multireplace,
    swap_dict_keys_values,
    camelize_dict,
)

if DEBUG:
    from dotenv import load_dotenv

    load_dotenv()


def create_app():
    app = Flask(__name__)
    CORS(app)  # TEMP TODO Change this later to allowing only app origin

    with app.app_context():
        setup_pinata()

    @app.route("/")
    def index():
        return """
            <p style='font-family: "San Francisco", "Helvetica Neue", "Segoe UI", Calibri, Ubuntu, "Liberation Sans", sans-serif;'>
                Secure server running in a TEE enclave.<br/>
                <small>Network hardening implemented as per <a href="/network-hardening-playbook.md">network-hardening-playbook.md</a></small><br/>
                <a href="/stripe-test">🧪 Test Stripe Subscriptions</a>
            </p>
        """

    @app.route("/stripe-test")
    def stripe_test():
        """Serve the Stripe testing frontend"""
        return render_template("stripe_test.html")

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

    @app.post("/prompt")
    def prompt():
        json_data = request.get_json(silent=True) or {}

        if (
            "prompt" not in json_data
            or "modelId" not in json_data
            or "userId" not in json_data
            or "chatId" not in json_data
        ):
            return {"error": "Missing parameters."}, 400

        prompt = json_data["prompt"]
        model_id = json_data["modelId"]
        user_id = json_data["userId"]
        chat_id = json_data["chatId"]

        if (
            not isinstance(prompt, str)
            or not isinstance(user_id, str)
            or not isinstance(chat_id, str)
            or len(prompt) > MAX_TEXT_PROMPT_LENGTH
            or len(user_id) < MIN_USER_ID_LENGTH
            or len(chat_id) < MIN_CHAT_ID_LENGTH
        ):
            return {"error": "Invalid parameters."}, 400

        # Testing variables
        no_save = json_data.get("noSave", False)
        no_pii_redaction = json_data.get("noPiiRedaction", False)

        def ndjson_response():
            analysis = anonymize_prompt(prompt)
            yield json.dumps({"analysis": camelize_dict(analysis)}) + "\n"

            user_prompt = prompt if no_pii_redaction else analysis["clean_prompt"]

            message_parts = []

            # Stream AI response using secure client (implements network hardening)
            for words in stream_ai_response(user_prompt, model_id):
                message_parts.extend(words)
                yield json.dumps({"w": words}) + "\n"

            # Make of clean AI response, the complete message with PII
            message = " ".join(message_parts)
            message_with_pii = multireplace(
                text=message,
                rep=swap_dict_keys_values(analysis["pii_replacements"]),
            )

            # Save the new message onto IPFS
            if not no_save:
                save_chat_message(
                    {
                        "id": str(uuid.uuid4()),
                        "content": message_with_pii,
                        "role": "assistant",
                        "createdAt": int(time.time() * 1000),
                    },
                    user_id,
                    chat_id,
                )

            yield json.dumps({"complete": True}) + "\n"

        return Response(
            stream_with_context(ndjson_response()),
            mimetype="application/x-ndjson",
        )

    @app.get("/chat")
    def get_c():
        user_id = request.args.get("userId")
        chat_id = request.args.get("chatId")
        return get_chat(user_id, chat_id)

    @app.put("/chat")
    def put_c():
        data = request.get_json()
        message = data["message"]
        user_id = data["userId"]
        chat_id = data["chatId"]
        save_chat_message(
            {
                "id": str(uuid.uuid4()),
                "content": message,
                "role": "user",
                "createdAt": int(time.time() * 1000),
            },
            user_id,
            chat_id,
        )
        return "", 204

    @app.delete("/chat")
    def delete_c():
        chat_id = request.args.get("chatId")
        return delete_chat(chat_id)

    @app.get("/chat-history")
    def get_ch():
        user_id = request.args.get("userId")
        return get_chat_history(user_id)

    @app.patch("/chat-history")
    def patch_ch():
        data = request.get_json()
        user_id = data["userId"]
        chat_id = data["chatId"]
        action = data["action"]

        if action not in ["add", "remove"]:
            raise ValueError("action must be 'add' or 'remove'")

        if action == "add":
            add_to_chat_history(user_id, chat_id)
        elif action == "remove":
            remove_from_chat_history(user_id, chat_id)

        return "", 204

    @app.delete("/chat-history")
    def delete_ch():
        user_id = request.args.get("userId")
        delete_chat_history(user_id)
        return "", 204

    @app.route("/network-hardening-playbook.md")
    def serve_playbook():
        """Serve the network hardening playbook documentation"""
        return send_file("network-hardening-playbook.md", mimetype="text/markdown")

    # ============================================================================
    # STRIPE SUBSCRIPTION ENDPOINTS
    # ============================================================================

    @app.get("/stripe/prices")
    def get_price_ids():
        """Get available subscription price IDs."""
        try:
            prices = get_available_price_ids()
            return {"prices": prices}, 200
        except Exception as e:
            return {"error": str(e)}, 400

    @app.get("/subscription-status")
    def get_user_subscription_status():
        """Check if user has active subscription."""
        user_id = request.args.get("userId")
        
        if not user_id:
            return {"error": "userId is required."}, 400
        
        try:
            status = check_user_has_active_subscription(user_id)
            return status, 200
        except Exception as e:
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
            stripe_subscription = get_subscription_from_stripe(user_subscription["subscription_id"])
            return stripe_subscription, 200
        except Exception as e:
            return {"error": str(e)}, 400

    @app.post("/stripe/create-checkout-session")
    def create_checkout_session():
        """Create a Stripe checkout session securely on the server"""
        from pinata import stripe_httpx, STRIPE_API_BASE
        
        json_data = request.get_json(silent=True) or {}
        
        if "userId" not in json_data or "priceId" not in json_data:
            return {"error": "userId and priceId are required."}, 400
        
        try:
            # Create checkout session with Stripe
            session_data = {
                'payment_method_types[0]': 'card',
                'line_items[0][price]': json_data["priceId"],
                'line_items[0][quantity]': '1',
                'mode': 'subscription',
                'success_url': f'{request.host_url}success?session_id={{CHECKOUT_SESSION_ID}}',
                'cancel_url': f'{request.host_url}cancel',
                'metadata[user_id]': json_data["userId"]
            }
            
            response = stripe_httpx.post(
                f"{STRIPE_API_BASE}/checkout/sessions",
                data=session_data
            )
            
            if response.status_code == 200:
                session = response.json()
                return {"sessionId": session["id"], "url": session["url"]}, 200
            else:
                return {"error": "Failed to create checkout session", "details": response.text}, 400
                
        except Exception as e:
            return {"error": str(e)}, 400

    @app.get("/success")
    def checkout_success():
        """Checkout success page"""
        session_id = request.args.get('session_id')
        return f"""
            <html>
                <head><title>Payment Successful</title></head>
                <body style='font-family: sans-serif; max-width: 600px; margin: 50px auto; text-align: center;'>
                    <h1>✅ Payment Successful!</h1>
                    <p>Your subscription has been activated.</p>
                    <p><small>Session ID: {session_id}</small></p>
                    <a href="/stripe-test">← Back to Test Page</a>
                </body>
            </html>
        """

    @app.get("/cancel")
    def checkout_cancel():
        """Checkout cancel page"""
        return """
            <html>
                <head><title>Payment Cancelled</title></head>
                <body style='font-family: sans-serif; max-width: 600px; margin: 50px auto; text-align: center;'>
                    <h1>❌ Payment Cancelled</h1>
                    <p>Your subscription was not activated.</p>
                    <a href="/stripe-test">← Back to Test Page</a>
                </body>
            </html>
        """

    @app.post("/stripe/webhook")
    def stripe_webhook():
        """Handle Stripe webhooks to track subscription changes."""
        payload = request.get_data()
        signature = request.headers.get("Stripe-Signature")
        
        if not signature:
            return {"error": "Missing Stripe signature."}, 400
        
        if not verify_webhook_signature(payload, signature):
            return {"error": "Invalid signature."}, 400
        
        try:
            event = json.loads(payload)
            dbg("Received Stripe webhook", event["type"])
            
            if event["type"] == "customer.subscription.created":
                subscription = event["data"]["object"]
                user_id = subscription["metadata"].get("user_id")
                
                if user_id:
                    save_user_subscription(
                        user_id=user_id,
                        subscription_id=subscription["id"],
                        status=subscription["status"],
                        webhook_data=subscription
                    )
            
            elif event["type"] == "customer.subscription.updated":
                subscription = event["data"]["object"]
                user_id = subscription["metadata"].get("user_id")
                
                if user_id:
                    save_user_subscription(
                        user_id=user_id,
                        subscription_id=subscription["id"],
                        status=subscription["status"],
                        webhook_data=subscription
                    )
            
            elif event["type"] == "customer.subscription.deleted":
                subscription = event["data"]["object"]
                user_id = subscription["metadata"].get("user_id")
                
                if user_id:
                    remove_user_subscription(user_id)
            
            return {"status": "success"}, 200
        except Exception as e:
            dbg("Webhook error", str(e))
            return {"error": str(e)}, 400

    # TEMP ROUTE
    @app.route("/vars")
    def vars():
        return dict(os.environ)

    # TEMP ROUTE
    @app.route("/temp")
    def temp():
        data = None
        user_id = "0xa9sd80i2kd90w"
        chat_id = "ash98as-as9d0asj-asd9a0sn-asdsa"
        # populate_with_chat_msgs()
        # data = save_chat_message(
        #     {"content": "Hello there!", "createdAt": int(time.time() * 1000)},
        #     user_id=user_id,
        #     chat_id=chat_id,
        # )
        # data = get_chat(user_id, chat_id)
        # data = get_all_files()
        # delete_chat(chat_id)
        # add_to_chat_history(user_id, chat_id)
        # remove_chat_from_history(user_id, chat_id)
        # data = get_chat_history(user_id)
        return data if data is not None else {}, 200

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
            "geolocation=(), microphone=(), camera=()"
        )

        # Remove server identification headers
        response.headers.pop("Server", None)
        response.headers.pop("X-Powered-By", None)

        return response

    return app
