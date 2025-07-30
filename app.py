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
    dbg,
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
        
        print(f"[DEBUG] 🔍 Subscription status check for: {user_id}")
        
        if not user_id:
            print(f"[DEBUG] ❌ No userId provided")
            return {"error": "userId is required."}, 400
        
        try:
            status = check_user_has_active_subscription(user_id)
            print(f"[DEBUG] ✅ Status result: {status}")
            return status, 200
        except Exception as e:
            print(f"[DEBUG] ❌ Status check error: {str(e)}")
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
        
        # Force debug logging to see what's happening
        print(f"[DEBUG] 🛒 Creating checkout session for user: {json_data.get('userId')}, price: {json_data.get('priceId')}")
        
        if "userId" not in json_data or "priceId" not in json_data:
            print(f"[DEBUG] ❌ Missing required fields: {json_data}")
            return {"error": "userId and priceId are required."}, 400
        
        try:
            # Create checkout session with Stripe - LOCALHOST SUCCESS FIRST
            session_data = {
                'payment_method_types[0]': 'card',
                'line_items[0][price]': json_data["priceId"],
                'line_items[0][quantity]': '1',
                'mode': 'subscription',
                'success_url': f'{request.host_url}success?session_id={{CHECKOUT_SESSION_ID}}',
                'cancel_url': 'https://pryv.xyz/chat?payment=cancelled',
                'metadata[user_id]': json_data["userId"]
            }
            
            print(f"[DEBUG] 📤 Sending request to Stripe with redirects to pryv.xyz")
            
            response = stripe_httpx.post(
                f"{STRIPE_API_BASE}/checkout/sessions",
                data=session_data
            )
            
            print(f"[DEBUG] 📥 Stripe response: {response.status_code}")
            
            if response.status_code == 200:
                session = response.json()
                print(f"[DEBUG] ✅ Session created: {session.get('id')}")
                return {"sessionId": session["id"], "url": session["url"]}, 200
            else:
                print(f"[DEBUG] ❌ Stripe error: {response.status_code} - {response.text}")
                return {"error": "Failed to create checkout session", "details": response.text}, 400
                
        except Exception as e:
            print(f"[DEBUG] ❌ Exception: {str(e)}")
            return {"error": str(e)}, 400

    @app.get("/success")
    def checkout_success():
        """Enhanced checkout success page that auto-stores subscription"""
        session_id = request.args.get('session_id')
        
        # Force debug logging regardless of DEBUG setting
        print(f"[DEBUG] 🎉 SUCCESS PAGE HIT - Session ID: {session_id}")
        print(f"[DEBUG] 🔍 DEBUG mode: {DEBUG}")
        print(f"[DEBUG] 🔍 Environment FLASK_DEBUG: {os.environ.get('FLASK_DEBUG', 'NOT_SET')}")
        
        # Auto-store subscription for localhost testing
        if session_id:
            print(f"[DEBUG] 🔄 Attempting auto-storage for session: {session_id}")
            try:
                from pinata import stripe_httpx, STRIPE_API_BASE, save_user_subscription, get_subscription_from_stripe
                
                print(f"[DEBUG] 📤 Fetching session from Stripe...")
                response = stripe_httpx.get(f"{STRIPE_API_BASE}/checkout/sessions/{session_id}")
                
                print(f"[DEBUG] 📥 Session fetch response: {response.status_code}")
                
                if response.status_code == 200:
                    session = response.json()
                    user_id = session["metadata"].get("user_id")
                    subscription_id = session.get("subscription")
                    
                    print(f"[DEBUG] 📋 Session data - User: {user_id}, Subscription: {subscription_id}")
                    
                    if user_id and subscription_id:
                        print(f"[DEBUG] 💾 Fetching subscription details from Stripe...")
                        
                        subscription_details = get_subscription_from_stripe(subscription_id)
                        print(f"[DEBUG] 📋 Subscription details: {subscription_details.get('status') if subscription_details else 'FAILED'}")
                        
                        if subscription_details:
                            print(f"[DEBUG] 💾 Saving to IPFS...")
                            result = save_user_subscription(
                                user_id=user_id,
                                subscription_id=subscription_id,
                                status=subscription_details["status"],
                                webhook_data=subscription_details
                            )
                            print(f"[DEBUG] ✅ IPFS save result: {result}")
                        else:
                            print(f"[DEBUG] ❌ Could not get subscription details")
                    else:
                        print(f"[DEBUG] ⚠️ Missing data - User: {bool(user_id)}, Sub: {bool(subscription_id)}")
                else:
                    print(f"[DEBUG] ❌ Session fetch failed: {response.status_code}")
                    
            except Exception as e:
                print(f"[DEBUG] ❌ Auto-storage error: {str(e)}")
                import traceback
                print(f"[DEBUG] 🔍 Full traceback: {traceback.format_exc()}")
        else:
            print(f"[DEBUG] ⚠️ No session_id provided")
        
        return f"""
            <html>
                <head>
                    <title>Payment Successful</title>
                    <script>
                        // Auto redirect to pryv.xyz after 3 seconds
                        setTimeout(function() {{
                            window.location.href = 'https://pryv.xyz/chat?payment=success&session_id={session_id}';
                        }}, 3000);
                    </script>
                </head>
                <body style='font-family: sans-serif; max-width: 600px; margin: 50px auto; text-align: center;'>
                    <h1>✅ Payment Successful!</h1>
                    <p>Your subscription has been activated.</p>
                    <p><small>Session ID: {session_id}</small></p>
                    <p>Redirecting to chat in 3 seconds...</p>
                    <a href="https://pryv.xyz/chat?payment=success&session_id={session_id}">Continue to Chat →</a>
                </body>
            </html>
        """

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
            dbg("Webhook rejected: Missing Stripe signature")
            return {"error": "Missing Stripe signature."}, 400
        
        # Skip signature verification in development mode for testing
        if not DEBUG and not verify_webhook_signature(payload, signature):
            dbg("Webhook rejected: Invalid signature")
            return {"error": "Invalid signature."}, 400
        
        try:
            event = json.loads(payload)
            event_type = event["type"]
            dbg("🔔 Received Stripe webhook", {"type": event_type, "id": event.get("id")})
            
            # Handle checkout completion - fires immediately when payment succeeds
            if event_type == "checkout.session.completed":
                session = event["data"]["object"]
                user_id = session["metadata"].get("user_id")
                
                if user_id and session["mode"] == "subscription":
                    dbg("💳 Processing completed checkout for subscription", {"user_id": user_id, "session_id": session["id"]})
                    
                    # Get the subscription ID from the session
                    subscription_id = session.get("subscription")
                    if subscription_id:
                        # Fetch subscription details from Stripe to store complete data
                        try:
                            subscription_details = get_subscription_from_stripe(subscription_id)
                            save_user_subscription(
                                user_id=user_id,
                                subscription_id=subscription_id,
                                status=subscription_details["status"],
                                webhook_data=subscription_details
                            )
                            dbg("✅ Subscription immediately saved to IPFS", {"user_id": user_id, "subscription_id": subscription_id})
                        except Exception as e:
                            dbg("⚠️ Failed to fetch subscription details, will save when subscription.created fires", str(e))
            
            # Handle subscription creation - backup in case checkout.session.completed missed it
            elif event_type == "customer.subscription.created":
                subscription = event["data"]["object"]
                user_id = subscription["metadata"].get("user_id")
                
                if user_id:
                    dbg("📝 Processing subscription creation", {"user_id": user_id, "subscription_id": subscription["id"]})
                    save_user_subscription(
                        user_id=user_id,
                        subscription_id=subscription["id"],
                        status=subscription["status"],
                        webhook_data=subscription
                    )
                    dbg("✅ Subscription creation saved to IPFS", {"user_id": user_id, "subscription_id": subscription["id"]})
            
            # Handle subscription updates (status changes, renewals, etc.)
            elif event_type == "customer.subscription.updated":
                subscription = event["data"]["object"]
                user_id = subscription["metadata"].get("user_id")
                
                if user_id:
                    dbg("🔄 Processing subscription update", {"user_id": user_id, "subscription_id": subscription["id"], "status": subscription["status"]})
                    save_user_subscription(
                        user_id=user_id,
                        subscription_id=subscription["id"],
                        status=subscription["status"],
                        webhook_data=subscription
                    )
                    dbg("✅ Subscription update saved to IPFS", {"user_id": user_id, "status": subscription["status"]})
            
            # Handle subscription cancellation/deletion
            elif event_type == "customer.subscription.deleted":
                subscription = event["data"]["object"]
                user_id = subscription["metadata"].get("user_id")
                
                if user_id:
                    dbg("🗑️ Processing subscription deletion", {"user_id": user_id, "subscription_id": subscription["id"]})
                    remove_user_subscription(user_id)
                    dbg("✅ Subscription removed from IPFS", {"user_id": user_id})
            
            # Handle invoice payment events (for recurring payments)
            elif event_type == "invoice.payment_succeeded":
                invoice = event["data"]["object"]
                subscription_id = invoice.get("subscription")
                
                if subscription_id:
                    # Update subscription status to ensure it's marked as active
                    try:
                        subscription_details = get_subscription_from_stripe(subscription_id)
                        user_id = subscription_details["metadata"].get("user_id")
                        
                        if user_id:
                            dbg("💰 Processing successful payment for subscription", {"user_id": user_id, "subscription_id": subscription_id})
                            save_user_subscription(
                                user_id=user_id,
                                subscription_id=subscription_id,
                                status=subscription_details["status"],
                                webhook_data=subscription_details
                            )
                            dbg("✅ Payment success updated in IPFS", {"user_id": user_id})
                    except Exception as e:
                        dbg("⚠️ Failed to process payment success", str(e))
            
            # Handle failed payments
            elif event_type == "invoice.payment_failed":
                invoice = event["data"]["object"]
                subscription_id = invoice.get("subscription")
                
                if subscription_id:
                    try:
                        subscription_details = get_subscription_from_stripe(subscription_id)
                        user_id = subscription_details["metadata"].get("user_id")
                        
                        if user_id:
                            dbg("❌ Processing failed payment for subscription", {"user_id": user_id, "subscription_id": subscription_id})
                            save_user_subscription(
                                user_id=user_id,
                                subscription_id=subscription_id,
                                status=subscription_details["status"],
                                webhook_data=subscription_details
                            )
                            dbg("✅ Payment failure updated in IPFS", {"user_id": user_id})
                    except Exception as e:
                        dbg("⚠️ Failed to process payment failure", str(e))
            
            else:
                dbg("ℹ️ Unhandled webhook event type", event_type)
            
            return {"status": "success", "event_type": event_type}, 200
            
        except json.JSONDecodeError as e:
            dbg("❌ Webhook JSON decode error", str(e))
            return {"error": "Invalid JSON payload"}, 400
        except Exception as e:
            dbg("❌ Webhook processing error", str(e))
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
                    "customer": f"cus_test_{int(time.time())}"
                }
            }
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
                    "data": [{
                        "price": {
                            "id": "price_1RnaLJ1N0mY0y9UX6w1QmANL"
                        }
                    }]
                }
            }
            
            save_user_subscription(
                user_id=user_id,
                subscription_id=subscription_id,
                status="active",
                webhook_data=mock_subscription
            )
            
            dbg("🧪 Test webhook processed successfully", {"user_id": user_id, "subscription_id": subscription_id})
            
            return {
                "status": "success",
                "message": "Test subscription created and saved to IPFS",
                "user_id": user_id,
                "subscription_id": subscription_id
            }, 200
            
        except Exception as e:
            dbg("❌ Test webhook error", str(e))
            return {"error": str(e)}, 500

    @app.get("/stripe/user-data/<user_id>")
    def get_user_stripe_data(user_id):
        """Get complete Stripe data for a user from IPFS."""
        print(f"[DEBUG] 🔍 Getting user data for: {user_id}")
        
        try:
            subscription_data = get_user_subscription(user_id)
            print(f"[DEBUG] 📋 Retrieved data: {subscription_data}")
            
            result = {
                "user_id": user_id,
                "subscription": subscription_data,
                "has_active_subscription": bool(subscription_data and subscription_data.get("status") in ["active", "trialing"])
            }
            
            return result, 200
        except Exception as e:
            print(f"[DEBUG] ❌ User data error: {str(e)}")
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
