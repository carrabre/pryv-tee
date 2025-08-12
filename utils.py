import os
import re
import pydash
import uuid
import time

DEBUG = os.environ.get("FLASK_DEBUG", "0") == "1"
DISABLE_STRIPE_LOGS = os.environ.get("DISABLE_STRIPE_LOGS", "0") == "1"

MAX_TEXT_PROMPT_LENGTH = 4096
MIN_USER_ID_LENGTH = 10
MIN_UUID_LENGTH = 10
MIN_CREATION_TIME = 1753700000000  # Jul 28 2025
MIN_CID_LENGTH = 20
MIN_MESSAGE_LENGTH_FOR_SUMMARY = 400


dbg = (lambda *a, **k: print("[DEBUG]", *a, **k)) if DEBUG else (lambda *a, **k: None)
dbg_stripe = dbg if not DISABLE_STRIPE_LOGS else (lambda *a, **k: None)


def now():
    """Returns a millisecond-timestamp of current time."""
    return int(time.time() * 1000)


def generate_uuid():
    return str(uuid.uuid4())


def swap_dict_keys_values(key_values_dict: dict[str, str]):
    return dict((v, k) for k, v in key_values_dict.items())


def camelize_dict(dict: dict[str, any]):
    new_dict = {}
    for [key, value] in dict.items():
        new_dict[pydash.camel_case(key)] = value
    return new_dict


def multireplace(text: str, rep: dict[str, str]):
    """
    See also:
        https://stackoverflow.com/a/6117124
    """

    if not rep:
        return text  # Return text without any string manipulation being done

    rep = dict((re.escape(k), v) for k, v in rep.items())
    pattern = re.compile("|".join(rep.keys()))
    return pattern.sub(lambda m: rep[re.escape(m.group(0))], text)


def split_pii_placeholder(pii_placehoder: str):
    parts = pii_placehoder[1:-1].split("_")
    nr = int(parts.pop())
    ph_type = "_".join(parts)
    return (ph_type, nr)


def make_pii_placeholder(ph_type: str, nr: int):
    return f"<{ph_type}_{nr}>"
