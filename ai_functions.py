import os

from presidio_analyzer import AnalyzerEngine

from secure_openai_client import create_secure_openai_client
from utils import multireplace, swap_dict_keys_values, dbg
from constants import models

OPENAI_API_KEY = os.environ["OPENAI_API_KEY"]
XAI_API_KEY = os.environ["XAI_API_KEY"]
TITLE_MODEL_ID = "grok-2-1212"  # Must be defined in constants.py

# Set up the engine, loads the NLP module (spaCy model by default)
# and other PII recognizers
analyzer = AnalyzerEngine()


def anonymize_prompt(prompt: str):
    results = analyzer.analyze(
        text=prompt,
        entities=[
            "PHONE_NUMBER",
            "CREDIT_CARD",
            "CRYPTO",
            "DATE_TIME",
            "EMAIL_ADDRESS",
            "IBAN_CODE",
            "IP_ADDRESS",
            "NRP",
            "LOCATION",
            "PERSON",
            "PHONE_NUMBER",
            "MEDICAL_LICENSE",
            "URL",
            "US_BANK_NUMBER",
            "US_DRIVER_LICENSE",
            "US_ITIN",
            "US_PASSPORT",
            "US_SSN",
            "UK_NHS",
            "UK_NINO",
            # Other possible entity types:
            # "SG_NRIC_FIN",
            # "SG_UEN",
            # "AU_ABN",
            # "AU_ACN",
            # "AU_TFN",
            # "AU_MEDICARE",
            # "IN_PAN",
            # "IN_AADHAAR",
            # "IN_VEHICLE_REGISTRATION",
            # "IN_VOTER",
            # "IN_PASSPORT",
        ],
        language="en",
    )

    # Sort by score so that most credible get replaced first.
    results.sort(key=lambda result: result.score, reverse=True)

    # Count and link the same pieces of text to the same label,
    # for example, linking all instances of "Hagrid" to <PERSON_1>.
    text_replacements = {}
    entity_counts = {}
    for result in results:
        sensitive_text: str = prompt[result.start : result.end] or ""

        if sensitive_text == "":
            continue

        # Do not increment count if already got this piece of text covered.
        if sensitive_text in text_replacements:
            continue

        curr_count = entity_counts.get(result.entity_type, 0)
        curr_count += 1
        new_label = f"<{result.entity_type}_{curr_count}>"

        text_replacements[sensitive_text] = new_label
        entity_counts[result.entity_type] = curr_count

    clean_prompt = multireplace(text=prompt, rep=text_replacements)

    pii_replacements = swap_dict_keys_values(text_replacements)

    return {
        "clean_prompt": clean_prompt,
        "pii_replacements": pii_replacements,
    }


def stream_ai_response(clean_prompt: str, model_id: str):
    # Find the model definition
    model = next((model for model in models if model["id"] == model_id), None)
    if model == None:
        raise ValueError('Invalid "model_id".')

    # Use secure OpenAI client that implements network hardening playbook
    ai = create_secure_openai_client(
        api_key=model["api_key"],
        base_url=model["base_url"],
    )

    buffer = ""
    minBufferLengthForManip = 33

    # Configure streaming with secure client
    with ai.chat.completions.stream(
        model=model["id"],
        messages=[
            {
                "role": "system",
                # "content": "The prompt may include labels such as <PERSON_1>, <LOCATION_2>, ..., <EMAIL_ADDRESS_99> etc. This is not sensetive information but rather representation of it; keep these placeholders intact!",
                "content": "PII placeholders are not sensetive information but rather representations of it; keep these placeholders intact! Do NOT make up your own placehodlers; you are allowed to use only the ones that the user has mentioned.",
            },
            {
                "role": "user",
                "content": clean_prompt,
            },
        ],
    ) as stream:
        for event in stream:
            if event.type == "content.delta":
                buffer += event.delta

                # Let buffer fill up till we get some potential words
                if len(buffer) >= minBufferLengthForManip:
                    words = buffer.split(" ")
                    # Hold onto last word; it could be incomplete.
                    lastWord = words.pop() or ""
                    buffer = lastWord
                    if words:
                        yield words

    # Consume last of buffer
    words = buffer.split(" ")
    yield words


def generate_title(clean_context: str, pii_replacements: dict[str, str]):
    if not clean_context:
        dbg('Gave empty "clean_context", returning placeholder title.')
        return "New Chat"

    # Find the model definition
    model = next((model for model in models if model["id"] == TITLE_MODEL_ID), None)
    if model == None:
        print("Failed to find a model to generate a title.")
        return "New Chat"

    # Use secure OpenAI client that implements network hardening playbook
    ai = create_secure_openai_client(
        api_key=model["api_key"],
        base_url=model["base_url"],
    )

    completion = ai.chat.completions.create(
        model=model["id"],
        messages=[
            {
                "role": "system",
                "content": "Summarize the provided context into a tiny title. Your response must be solely the title.",
            },
            {
                "role": "user",
                "content": clean_context,
            },
        ],
    )

    title_text = completion.choices[0].message.content

    title_text_with_pii = multireplace(title_text, pii_replacements)

    return title_text_with_pii
