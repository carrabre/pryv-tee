import json
import os
import time
import uuid

from flask import Flask, Response, request, send_file, stream_with_context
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
from utils import (
    DEBUG,
    MAX_TEXT_PROMPT_LENGTH,
    MIN_USER_ID_LENGTH,
    MIN_CHAT_ID_LENGTH,
    multireplace,
    swap_dict_keys_values,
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
                <small>Network hardening implemented as per <a href="/network-hardening-playbook.md">network-hardening-playbook.md</a></small>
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

    @app.post("/prompt")
    def prompt():
        json_data = request.get_json(silent=True) or {}

        if (
            "prompt" not in json_data
            or "userId" not in json_data
            or "chatId" not in json_data
        ):
            return {"error": "Missing parameters."}, 400

        prompt = json_data["prompt"]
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

        # if (
        #     "id" not in json_data
        #     or "message" not in json_data
        #     or "selectedChatModel" not in json_data
        #     or "selectedVisibilityType" not in json_data
        #     or "content" not in json_data["message"]
        # ):
        #     abort(400)
        #
        # prompt = json_data["message"]["content"]

        def ndjson_response():
            analysis = anonymize_prompt(prompt)
            yield json.dumps({"analysis": analysis}) + "\n"

            user_prompt = prompt if no_pii_redaction else analysis["clean_prompt"]

            message_parts = []

            # Stream AI response using secure client (implements network hardening)
            for words in stream_ai_response(user_prompt):
                message_parts.extend(words)
                yield json.dumps({"w": words}) + "\n"

            # Make of clean AI response, the complete message with PII
            message = " ".join(message_parts)
            message_with_pii = multireplace(
                text=message,
                rep=swap_dict_keys_values(analysis["text_replacements"]),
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
