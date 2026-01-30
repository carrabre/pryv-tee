#!/usr/bin/env python3
"""
Local development server for testing Stripe subscriptions
"""

import os
import socket

# Default to non-debug unless explicitly enabled.
os.environ.setdefault("FLASK_DEBUG", "0")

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

    # Resolve host/port with env override and free-port fallback
    host = os.environ.get("HOST", "0.0.0.0")
    try:
        base_port = int(
            os.environ.get("PORT")
            or os.environ.get("FLASK_RUN_PORT")
            or 8000
        )
    except ValueError:
        base_port = 8000

    def pick_available_port(bind_host: str, preferred_port: int) -> int:
        port_candidate = int(preferred_port)
        # Try a bounded range before falling back to an ephemeral port
        for _ in range(50):
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                try:
                    s.bind((bind_host, port_candidate))
                    return port_candidate
                except OSError:
                    port_candidate += 1
        # Ephemeral fallback
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind((bind_host, 0))
            return s.getsockname()[1]

    port = pick_available_port(host, base_port)
    if port != base_port:
        print(f"Port {base_port} is busy; using {port} instead")

    # Enable Flask debugger only when FLASK_DEBUG=1; keep reloader off.
    debug_enabled = os.environ.get("FLASK_DEBUG") == "1"
    app.run(host=host, port=port, debug=debug_enabled, use_reloader=False)
