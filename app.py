import json
import os

from flask import Flask, Response, abort, request, stream_with_context, send_file
from flask_cors import CORS

from functions import anonymize_prompt, stream_ai_response
from utils import config

MAX_TEXT_PROMPT_LENGTH = 4096


def create_app():
    app = Flask(__name__)
    CORS(app)  # TEMP TODO Change this later to allowing only app origin

    @app.route("/")
    def index():
        return """
            <p style='font-family: "San Francisco", "Helvetica Neue", "Segoe UI", Calibri, Ubuntu, "Liberation Sans", sans-serif;'>
                Secure server running in a TEE enclave.<br/>
                <small>Network hardening implemented as per <a href="/network-hardening-playbook.md">network-hardening-playbook.md</a></small>
            </p>
        """

    @app.post("/prompt")
    def prompt():
        # TEMP SECTION BEGIN For testing purposes
        for var in [
            "OPENAI_API_KEY",
            "XAI_API_KEY",
        ]:
            if config.get(var, "") == "":
                return {"message": "Failed to load environment variables."}, 500
        # TEMP SECTION END

        if not request.is_json or "prompt" not in request.json:
            abort(400)

        prompt = request.json["prompt"]

        if type(prompt) != str or len(prompt) > MAX_TEXT_PROMPT_LENGTH:
            abort(400)

        # if (
        #     not request.is_json
        #     or "id" not in request.json
        #     or "message" not in request.json
        #     or "selectedChatModel" not in request.json
        #     or "selectedVisibilityType" not in request.json
        #     or "content" not in request.json["message"]
        # ):
        #     abort(400)
        #
        # prompt = request.json["message"]["content"]

        def ndjson_response():
            analysis = anonymize_prompt(prompt)
            yield json.dumps({"analysis": analysis}) + "\n"

            # Stream AI response using secure client (implements network hardening)
            for words in stream_ai_response(analysis["clean_prompt"]):
                yield json.dumps({"w": words}) + "\n"

        return Response(
            stream_with_context(ndjson_response()),
            mimetype="application/x-ndjson",
        )

    @app.route("/network-hardening-playbook.md")
    def serve_playbook():
        """Serve the network hardening playbook documentation"""
        return send_file("network-hardening-playbook.md", mimetype="text/markdown")

    # TEMP ROUTE
    @app.route("/vars")
    def vars():
        return dict(os.environ)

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


# TEMP
# if __name__ == "__main__":
#     app = create_app()
#     app.run(host="0.0.0.0", port=5000)
