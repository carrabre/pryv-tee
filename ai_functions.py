from typing import Iterable, Literal

import tiktoken
from openai.types.chat import ChatCompletionMessageParam
from presidio_analyzer import AnalyzerEngine

from models import XAI_API_KEY, ModelId, models
from secure_openai_client import SecureHTTPXClient, create_secure_openai_client
from utils import (
    SUMMARY_SYSTEM_PROMPT,
    SYSTEM_PROMPT,
    TITLE_SYSTEM_PROMPT,
    dbg,
    multireplace,
    swap_dict_keys_values,
)

TITLE_MODEL_ID: ModelId = "grok-2-1212"  # Must be defined in models.py
SUMMARY_MODEL_ID: ModelId = "gpt-4.1-mini"  # Must be defined in models.py

# Set up the engine, loads the NLP module (spaCy model by default)
# and other PII recognizers
analyzer = AnalyzerEngine()


ai_httpx = SecureHTTPXClient(
    timeout=30.0,
    verify=True,  # Always verify SSL certificates
    follow_redirects=False,  # Don't follow redirects automatically
)


def anonymize_prompt(prompt: str):
    results = analyzer.analyze(
        text=prompt,
        entities=[
            # fmt: off
            # The available entity types are taken from: https://microsoft.github.io/presidio/supported_entities/
            # ===================================================================================================
            # Global
            "CREDIT_CARD",                   # A credit card number is between 12 to 19 digits. https://en.wikipedia.org/wiki/Payment_card_number
            "CRYPTO",                        # A Crypto wallet number. Currently only Bitcoin address is supported
            # "DATE_TIME",                     # Absolute or relative dates or periods or times smaller than a day.
            "EMAIL_ADDRESS",                 # An email address identifies an email box to which email messages are delivered
            "IBAN_CODE",                     # The International Bank Account Number (IBAN) is an internationally agreed system of identifying bank accounts across national borders to facilitate the communication and processing of cross border transactions with a reduced risk of transcription errors.
            "IP_ADDRESS",                    # An Internet Protocol (IP) address (either IPv4 or IPv6).
            "NRP",                           # A person’s Nationality, religious or political group.
            "LOCATION",                      # Name of politically or geographically defined location (cities, provinces, countries, international regions, bodies of water, mountains
            # "PERSON",                        # A full person name, which can include first names, middle names or initials, and last names.
            "PHONE_NUMBER",                  # A telephone number
            "MEDICAL_LICENSE",               # Common medical license numbers.
            # "URL",                           # A URL (Uniform Resource Locator), unique identifier used to locate a resource on the Internet
            # USA
            "US_BANK_NUMBER",                # A US bank account number is between 8 to 17 digits.
            "US_DRIVER_LICENSE",             # A US driver license according to https://ntsi.com/drivers-license-format/
            "US_ITIN",                       # US Individual Taxpayer Identification Number (ITIN). Nine digits that start with a "9" and contain a "7" or "8" as the 4 digit.
            "US_PASSPORT",                   # A US passport number with 9 digits.
            "US_SSN",                        # A US Social Security Number (SSN) with 9 digits.
            # UK
            "UK_NHS",                        # A UK NHS number is 10 digits.
            "UK_NINO",                       # UK National Insurance Number is a unique identifier used in the administration of National Insurance and tax.
            # Spain
            # "ES_NIF",                        # A spanish NIF number (Personal tax ID) .
            # "ES_NIE",                        # A spanish NIE number (Foreigners ID card) .
            # Italy
            # "IT_FISCAL_CODE",                # An Italian personal identification code. https://en.wikipedia.org/wiki/Italian_fiscal_code
            # "IT_DRIVER_LICENSE",             # An Italian driver license number.
            # "IT_VAT_CODE",                   # An Italian VAT code number
            # "IT_PASSPORT",                   # An Italian passport number.
            # "IT_IDENTITY_CARD",              # An Italian identity card number. https://en.wikipedia.org/wiki/Italian_electronic_identity_card
            # Poland
            # "PL_PESEL",                      # Polish PESEL number
            # Singapore
            # "SG_NRIC_FIN",                   # A National Registration Identification Card
            # "SG_UEN",                        # A Unique Entity Number (UEN) is a standard identification number for entities registered in Singapore.
            # Australia
            # "AU_ABN",                        # The Australian Business Number (ABN) is a unique 11 digit identifier issued to all entities registered in the Australian Business Register (ABR).
            # "AU_ACN",                        # An Australian Company Number is a unique nine-digit number issued by the Australian Securities and Investments Commission to every company registered under the Commonwealth Corporations Act 2001 as an identifier.
            # "AU_TFN",                        # The tax file number (TFN) is a unique identifier issued by the Australian Taxation Office to each taxpaying entity
            # "AU_MEDICARE",                   # Medicare number is a unique identifier issued by Australian Government that enables the cardholder to receive a rebates of medical expenses under Australia's Medicare system
            # India
            # "IN_PAN",                        # The Indian Permanent Account Number (PAN) is a unique 12 character alphanumeric identifier issued to all business and individual entities registered as Tax Payers.
            # "IN_AADHAAR",                    # Indian government issued unique 12 digit individual identity number
            # "IN_VEHICLE_REGISTRATION",       # Indian government issued transport (govt, personal, diplomatic, defence) vehicle registration number
            # "IN_VOTER",                      # Indian Election Commission issued 10 digit alpha numeric voter id for all indian citizens (age 18 or above)
            # "IN_PASSPORT",                   # Indian Passport Number
            # Finland
            # "FI_PERSONAL_IDENTITY_CODE",     # The Finnish Personal Identity Code (Henkilötunnus) is a unique 11 character individual identity number.
            # Custom
            # Custom entity types can be added. More information: https://microsoft.github.io/presidio/analyzer/adding_recognizers/
            "",
            # fmt: on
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
        "pii_parameters": pii_replacements,
    }


def stream_ai_response(clean_prompt: str, model_id: ModelId, context: str | None):
    model = models[model_id]

    # Use secure OpenAI client that implements network hardening playbook
    ai = create_secure_openai_client(
        api_key=model["api_key"],
        base_url=model["base_url"],
    )

    buffer = ""
    min_buffer_length_for_manip = 256

    messages: Iterable[ChatCompletionMessageParam] = [
        {
            "role": "system",
            "content": SYSTEM_PROMPT,
        },
        {
            "role": "user",
            "content": clean_prompt,
        },
    ]

    if context:
        # Make sure context isn't too big
        context = context[-600:]  # Rough cutting it, last 600
        # Insert in between what was talked about before
        messages.insert(1, {"role": "assistant", "content": context})

    # Configure streaming with secure client
    if model["provider"] == "openai":
        # Responses API streaming
        with ai.responses.stream(
            model=model["id"],
            input=messages,
        ) as stream:
            for event in stream:
                # The Responses API emits semantic events. We accumulate text deltas.
                if getattr(event, "type", None) in ("response.output_text.delta", "output_text.delta"):
                    delta_text = getattr(event, "delta", "") or getattr(event, "output_text", "") or ""
                    buffer += delta_text

                    if len(buffer) >= min_buffer_length_for_manip:
                        words = buffer.split(" ")
                        last_word = words.pop() or ""
                        buffer = last_word
                        if words:
                            yield words
            # Ensure we read to completion for responses.stream
            try:
                stream.until_done()
            except Exception:
                pass
    else:
        # x.ai or other Chat Completions-compatible providers
        with ai.chat.completions.stream(
            model=model["id"],
            messages=messages,
        ) as stream:
            for event in stream:
                if event.type == "content.delta":
                    buffer += event.delta

                    # Let buffer fill up till we get some potential words
                    if len(buffer) >= min_buffer_length_for_manip:
                        words = buffer.split(" ")
                        # Hold onto last word; it could be incomplete.
                        last_word = words.pop() or ""
                        buffer = last_word
                        if words:
                            yield words

    # Consume last of buffer
    words = buffer.split(" ")
    yield words


def get_ai_response(
    model_id: ModelId,
    messages: Iterable[ChatCompletionMessageParam],
):
    model = models[model_id]

    # Use secure OpenAI client that implements network hardening playbook
    ai = create_secure_openai_client(
        api_key=model["api_key"],
        base_url=model["base_url"],
    )

    # Prefer Responses API for OpenAI provider; x.ai currently uses Chat Completions-compatible API
    if model["provider"] == "openai":
        # Convert messages to Responses API `input`
        # The Responses API accepts either a string or a list of messages/items.
        # We forward the messages array directly for compatibility.
        response = ai.responses.create(
            model=model["id"],
            input=list(messages),
        )
        # SDK helper to extract concatenated text
        response_text = getattr(response, "output_text", None) or ""
        if not response_text:
            # Fallback: try to read first output message text
            try:
                for item in getattr(response, "output", []) or []:
                    if getattr(item, "type", None) == "message":
                        for content in getattr(item, "content", []) or []:
                            if getattr(content, "type", None) == "output_text":
                                response_text = getattr(content, "text", "")
                                if response_text:
                                    break
                        if response_text:
                            break
            except Exception:
                pass
    else:
        completion = ai.chat.completions.create(
            model=model["id"],
            messages=messages,
        )
        response_text = completion.choices[0].message.content

    return response_text


def generate_title(clean_context: str, pii_parameters: dict[str, str]):
    if not clean_context:
        dbg('Gave empty "clean_context", returning placeholder title.')
        return "New Chat"

    title_text = get_ai_response(
        model_id=TITLE_MODEL_ID,
        messages=[
            {
                "role": "system",
                "content": TITLE_SYSTEM_PROMPT,
            },
            {
                "role": "user",
                "content": clean_context,
            },
        ],
    )

    title_text_with_pii = multireplace(title_text, pii_parameters)

    return title_text_with_pii


def generate_summary(clean_context: str):
    """Generate a summary of a longer piece of text, e.g. summarize AI response."""
    summary_text = get_ai_response(
        model_id=SUMMARY_MODEL_ID,
        messages=[
            {
                "role": "system",
                "content": SUMMARY_SYSTEM_PROMPT,
            },
            {
                "role": "user",
                "content": clean_context,
            },
        ],
    )

    return summary_text


def count_tokens(text: str, model_id: ModelId):
    if model_id == "gpt-5":
        dbg(
            "[count_tokens] Because of how new GPT-5 is, defaulting tokenizer to that of GPT-4o"
        )
        model_id = "gpt-4o"

    model = models[model_id]

    # OpenAI model tokens can be counted locally
    if model["provider"] == "openai":
        enc = tiktoken.encoding_for_model(model_id)
        return len(enc.encode(text))

    # xAI provides a way to count tokens via API
    if model["provider"] == "xai":
        try:
            res = ai_httpx.post(
                "https://api.x.ai/v1/tokenize-text",
                headers={"Authorization": f"Bearer {XAI_API_KEY}"},
                json={"text": text, "model": model_id},
            )
            return len(res.json()["token_ids"])
        except Exception as e:
            dbg("xAI tokenization failed, using heuristic", e)
            # Heuristic: ~4 chars per token
            return max(1, int(len(text) / 4))

    raise ValueError(f"No corresponding model found for model_id: {model_id}")


def calculate_price_for_text(
    text: str,
    type: Literal["input", "output"],
    model_id: ModelId,
):
    if type not in ("input", "output"):
        raise ValueError(f'Incorrect value given for "type": {type}')

    model = models[model_id]
    token_count = count_tokens(text, model_id)
    price = model["input_price" if type == "input" else "output_price"]

    # Price is per 1M tokens
    total_price = token_count / 1_000_000 * price

    return total_price
