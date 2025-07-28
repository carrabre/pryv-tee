import os

from presidio_analyzer import AnalyzerEngine

from example import example_response_1
from secure_openai_client import create_secure_openai_client
from utils import multireplace, swap_dict_keys_values

OPENAI_API_KEY = os.environ["OPENAI_API_KEY"]
XAI_API_KEY = os.environ["XAI_API_KEY"]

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

    # formatted_result = multireplace(
    #     text=example_response_1,
    #     rep=swap_dict_keys_values(text_replacements),
    # )

    return {
        "clean_prompt": clean_prompt,
        "text_replacements": text_replacements,
        # "formatted_result": formatted_result,
        "example": example_response_1,
    }


def stream_ai_response(clean_prompt: str):
    # Use secure OpenAI client that implements network hardening playbook
    ai = create_secure_openai_client(
        # TEMP TODO ability to model switch
        api_key=OPENAI_API_KEY,
        # api_key=XAI_API_KEY,
        # base_url="https://api.x.ai/v1",
    )

    buffer = ""
    minBufferLengthBeforeManip = 33

    # Configure streaming with secure client
    with ai.chat.completions.stream(
        # TEMP TODO ability to model switch
        # model="gpt-4.1-nano",
        model="gpt-4.1-mini",
        # model="grok-3-mini",
        messages=[
            {
                "role": "system",
                "content": "The prompt may include labels such as <PERSON_1>, <LOCATION_2>, ..., <EMAIL_ADDRESS_99> etc. This is not sensetive information but rather representation of it; keep these placeholders intact!",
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
                if len(buffer) >= minBufferLengthBeforeManip:
                    words = buffer.split(" ")
                    # Hold onto last word; it could be incomplete.
                    lastWord = words.pop() or ""
                    buffer = lastWord
                    if words:
                        yield words

    # Consume last of buffer
    words = buffer.split(" ")
    yield words
