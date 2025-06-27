import json

from flask import Flask, Response, abort, request, stream_with_context
from flask_cors import CORS

from functions import anonymize_prompt, stream_ai_response
from utils import config

MAX_TEXT_PROMPT_LENGTH = 4096

app = Flask(__name__)
CORS(app)  # TEMP TODO Change this later to allowing only app origin


@app.route("/")
def index():
    return """
        <p style='font-family: "San Francisco", "Helvetica Neue", "Segoe UI", Calibri, Ubuntu, "Liberation Sans", sans-serif;'>Secure server running in a TEE enclave.</p>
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

    def ndjson_response():
        analysis = anonymize_prompt(prompt)
        yield json.dumps({"analysis": analysis}) + "\n"

        for words in stream_ai_response(analysis["clean_prompt"]):
            yield json.dumps({"words": words}) + "\n"

    return Response(
        stream_with_context(ndjson_response()),
        mimetype="application/x-ndjson",
    )


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
