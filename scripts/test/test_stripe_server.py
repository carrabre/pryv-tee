#!/usr/bin/env python3
"""
Minimal test server for Stripe subscription functionality
"""

import os
import sys
from pathlib import Path

# Add parent directory to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from dotenv import load_dotenv
from flask import Flask, request

from pinata import (
    STRIPE_PRICE_ID_BASIC,
    STRIPE_PRICE_ID_PRO,
    STRIPE_SECRET_KEY,
    STRIPE_WEBHOOK_SECRET,
)

# Load environment variables
load_dotenv()

app = Flask(__name__)


# Test environment variables
def check_env_vars():
    required_vars = ["PNT_GATEWAY_HOST", "PNT_JWT"]
    stripe_vars = ["STRIPE_SECRET_KEY", "STRIPE_PRICE_ID_BASIC"]

    missing_required = [var for var in required_vars if not os.environ.get(var)]
    missing_stripe = [var for var in stripe_vars if not os.environ.get(var)]

    return {
        "missing_required": missing_required,
        "missing_stripe": missing_stripe,
        "has_stripe": len(missing_stripe) == 0,
    }


@app.route("/")
def index():
    return """
        <h2>🧪 Stripe Test Server</h2>
        <p>Minimal server for testing Stripe subscription functionality</p>
        <a href="/env-check">Check Environment Variables</a>
    """


@app.route("/env-check")
def env_check():
    env_status = check_env_vars()

    return {
        "status": "Environment Check",
        "required_vars_missing": env_status["missing_required"],
        "stripe_vars_missing": env_status["missing_stripe"],
        "stripe_ready": env_status["has_stripe"],
        "message": (
            "Set missing variables in .env file"
            if env_status["missing_required"] or env_status["missing_stripe"]
            else "All variables configured!"
        ),
    }


@app.route("/stripe/prices")
def get_stripe_prices():
    """Test endpoint for Stripe prices"""
    basic_price = STRIPE_PRICE_ID_BASIC
    pro_price = STRIPE_PRICE_ID_PRO

    prices = {}
    if basic_price:
        prices["basic"] = basic_price
    if pro_price:
        prices["pro"] = pro_price

    return {"prices": prices}


@app.route("/subscription-status")
def subscription_status():
    """Test endpoint for subscription status"""
    user_id = request.args.get("userId")
    if not user_id:
        return {"error": "userId required"}, 400

    # Mock response for testing
    return {
        "has_subscription": False,
        "status": None,
        "message": f"Mock response for user {user_id}",
        "note": "This is a test endpoint - real implementation needs IPFS integration",
    }


@app.route("/test-stripe-config")
def test_stripe_config():
    """Test Stripe configuration"""
    stripe_key = STRIPE_SECRET_KEY
    webhook_secret = STRIPE_WEBHOOK_SECRET

    return {
        "stripe_key_configured": bool(stripe_key),
        "stripe_key_type": (
            "test"
            if stripe_key and stripe_key.startswith("sk_test_")
            else (
                "live"
                if stripe_key and stripe_key.startswith("sk_live_")
                else "unknown"
            )
        ),
        "webhook_secret_configured": bool(webhook_secret),
        "basic_price_id": STRIPE_PRICE_ID_BASIC,
        "pro_price_id": STRIPE_PRICE_ID_PRO,
    }


if __name__ == "__main__":
    print("🚀 Starting Stripe Test Server...")
    print("📍 Server will run on: http://localhost:8000")
    print("🔧 Check environment: http://localhost:8000/env-check")
    print("💳 Test Stripe config: http://localhost:8000/test-stripe-config")

    app.run(host="0.0.0.0", port=8000, debug=True)
