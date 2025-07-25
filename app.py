import json
import os

from flask import Flask, Response, abort, request, send_file, stream_with_context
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
)
from utils import config

MAX_TEXT_PROMPT_LENGTH = 4096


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

            # Save the new message onto IPFS
            # ... TODO
            # save_chat_message()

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
        save_chat_message(message, user_id, chat_id)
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

    # TEMP ROUTE
    @app.route("/vars")
    def vars():
        return dict(os.environ)

    # TEMP ROUTE
    @app.route("/temp")
    def temp():
        data = None
        user_id = "0xa9sd80i2kd90w"
        chat_id = "ash98as-as9d0asj-asd9a0sn"
        # populate_with_chat_msgs()
        # data = save_chat_message(
        #     {"content": "Hello there!", "created_at": int(time.time() * 1000)},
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
