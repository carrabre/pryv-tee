#!/usr/bin/env python3
"""
Local development server for testing Stripe subscriptions
"""

import os

# Ensure debug mode is off by default for stability (no auto-reloader)
os.environ.setdefault("FLASK_DEBUG", "1")

from dotenv import load_dotenv

# Load environment variables from .env file BEFORE importing app (which reads env on import)
load_dotenv()

from app import create_app

# Debug: Check if variables are loaded
print(f"DEBUG: STRIPE_SECRET_KEY loaded: {'✓' if os.environ.get('STRIPE_SECRET_KEY') else '✗'}")
print(f"DEBUG: PNT_JWT loaded: {'✓' if os.environ.get('PNT_JWT') else '✗'}")
print(f"DEBUG: FLASK_DEBUG set to: {os.environ.get('FLASK_DEBUG')}")

if __name__ == "__main__":
    app = create_app()

    # Run without debug and without reloader to avoid restarts on file changes
    app.run(host="0.0.0.0", port=8000, debug=True, use_reloader=False)
