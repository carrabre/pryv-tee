import json
import os

from flask import Flask, Response, request, send_file, stream_with_context
from flask_cors import CORS

from ai_functions import anonymize_prompt, stream_ai_response
from pinata import (
    delete_chat,
    delete_chat_history,
    get_chat,
    get_chat_history,
    remove_from_chat_history,
    save_chat_message,
    setup_pinata,
    update_chat_history,
)
from utils import (
    DEBUG,
    MAX_TEXT_PROMPT_LENGTH,
    MIN_CREATION_TIME,
    MIN_USER_ID_LENGTH,
    MIN_UUID_LENGTH,
    camelize_dict,
    dbg,
    generate_uuid,
    multireplace,
    now,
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
            "message" not in json_data
            or "modelId" not in json_data
            or "userId" not in json_data
            or "chatId" not in json_data
        ):
            return {"error": "Missing parameters."}, 400

        user_message = json_data["message"]

        if (
            not isinstance(user_message, dict)
            or "id" not in user_message
            or "content" not in user_message
            or "role" not in user_message
            or "createdAt" not in user_message
        ):
            return {"error": 'Missing parameters in "message".'}, 400

        user_message_id = user_message["id"]
        user_message_content = user_message["content"]
        user_message_role = user_message["role"]
        user_message_created_at = user_message["createdAt"]
        #
        model_id = json_data["modelId"]
        user_id = json_data["userId"]
        chat_id = json_data["chatId"]

        if (
            not isinstance(user_message_id, str)
            or not isinstance(user_message_content, str)
            or not isinstance(user_message_role, str)
            or not isinstance(user_message_created_at, int)
            or len(user_message_id) < MIN_UUID_LENGTH
            or len(user_message_content) > MAX_TEXT_PROMPT_LENGTH
            or not user_message_role in ("user", "assistant")
            or user_message_created_at < MIN_CREATION_TIME
            #
            or not isinstance(user_id, str)
            or not isinstance(chat_id, str)
            or len(user_id) < MIN_USER_ID_LENGTH
            or len(chat_id) < MIN_UUID_LENGTH
        ):
            return {"error": "Invalid parameters."}, 400

        # Testing variables
        no_save = json_data.get("noSave", False)
        no_pii_redaction = json_data.get("noPiiRedaction", False)

        # Save user message
        if not no_save:
            save_chat_message(
                user_message,
                user_id,
                chat_id,
            )

        def ndjson_response():
            assistant_message_id = generate_uuid()
            analysis = anonymize_prompt(user_message_content)
            yield json.dumps(
                {
                    "analysis": camelize_dict(analysis),
                    "assistantMessageId": assistant_message_id,
                }
            ) + "\n"

            clean_prompt = analysis["clean_prompt"]
            user_prompt = user_message_content if no_pii_redaction else clean_prompt
            pii_replacements = analysis["pii_replacements"]

            message_parts = []

            # Stream AI response using secure client (implements network hardening)
            for words in stream_ai_response(user_prompt, model_id):
                message_parts.extend(words)
                yield json.dumps({"w": words}) + "\n"

            # Make of clean AI response, the complete message with PII
            message = " ".join(message_parts)
            message_with_pii = multireplace(
                text=message,
                rep=pii_replacements,
            )

            assistant_message = {
                "id": assistant_message_id,
                "content": message_with_pii,
                "role": "assistant",
                "createdAt": now(),
            }

            # Save the new message onto IPFS
            if not no_save:
                save_chat_message(
                    assistant_message,
                    user_id,
                    chat_id,
                )

            # Make or update a chat history entry
            update_chat_history(
                user_id,
                chat_id,
                clean_context=clean_prompt,
                pii_replacements=pii_replacements,
            )

            yield json.dumps(
                {
                    "complete": True,
                    "assistantMessage": assistant_message,
                }
            ) + "\n"

        return Response(
            stream_with_context(ndjson_response()),
            mimetype="application/x-ndjson",
        )

    @app.get("/chat")
    def get_c():
        user_id = request.args.get("userId")
        chat_id = request.args.get("chatId")
        return get_chat(user_id, chat_id)

    @app.post("/chat")
    def post_c():
        # Practically, all of this endpoint is already done via POST /prompt

        json_data = request.get_json(silent=True) or {}
        message = json_data["message"]
        user_id = json_data["userId"]
        chat_id = json_data["chatId"]
        save_chat_message(
            message,
            user_id,
            chat_id,
        )
        return "", 204

    @app.delete("/chat")
    def delete_c():
        json_data = request.get_json(silent=True) or {}
        user_id = json_data["userId"]
        chat_id = json_data["chatId"]

        if (
            not isinstance(user_id, str)
            or not isinstance(chat_id, str)
            or len(user_id) < MIN_USER_ID_LENGTH
            or len(chat_id) < MIN_UUID_LENGTH
        ):
            return {"error": "Invalid parameters."}, 400

        delete_chat(chat_id)
        remove_from_chat_history(user_id, chat_id)

        return "", 204

    @app.get("/chat-history")
    def get_ch():
        user_id = request.args.get("userId")
        return get_chat_history(user_id)

    @app.patch("/chat-history")
    def patch_ch():
        # Practically, this endpoint is already fulfilled
        # in POST /prompt and DELETE /chat

        json_data = request.get_json(silent=True) or {}
        user_id = json_data["userId"]
        chat_id = json_data["chatId"]
        action = json_data["action"]

        if action not in ("add", "remove"):
            raise ValueError("action must be 'add' or 'remove'")

        if action == "add":
            update_chat_history(user_id, chat_id)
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
        # data = save_chat_message()
        # data = get_chat(user_id, chat_id)
        # data = get_all_files()
        # delete_chat(chat_id)
        # add_to_chat_history(user_id, chat_id)
        # remove_chat_from_history(user_id, chat_id)
        # data = get_chat_history(user_id)
        # data = get_all_files()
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
