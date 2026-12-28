#!/usr/bin/env python3
"""Start-up test of the text detector, run in a built image: does it hide what this release promises to hide,
and what does it cost on this processor?

    docker run --rm --network none --entrypoint python3 <image> /app/scripts/nitro/check_detector.py"""

from __future__ import annotations

import os
import resource
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.nitro.enclave_bootstrap import load_static_runtime_env

load_static_runtime_env()
if not os.environ.get("PII_LOCAL_MODEL"):
    raise SystemExit("PII_LOCAL_MODEL is not set in this image")

from ai_functions import _get_tiktoken_encoding, anonymize_prompt  # noqa: E402  (after the measured settings)
from pii_local_model import is_nym, text_detector  # noqa: E402
from pii_recognizers import get_aggressive_entities  # noqa: E402

# The rules know the address and the card. A first name and a town in small letters need the local models.
HIDDEN = {
    "write to ann.lee@example.com about card 4111 1111 1111 1111": ["ann.lee@example.com", "4111 1111 1111 1111"],
    "schreib bitte lukas dass ich morgen nicht nach bamberg komme": ["lukas", "bamberg"],
    "ma soeur camille habite a grenoble": ["camille", "grenoble"],
}
if text_detector() == "rules":
    HIDDEN = dict(list(HIDDEN.items())[:1])
elif is_nym(os.environ["PII_LOCAL_MODEL"]):
    HIDDEN["I am 37 years old and I have asthma."] = ["37", "asthma"]

for text, values in HIDDEN.items():
    answer = anonymize_prompt(text, get_aggressive_entities())["clean_prompt"]
    if any(value in answer for value in values):
        raise SystemExit(f"Still visible: {answer}")

# Without the table that is part of the image, prices rest on a rough estimate of the tokens.
table = _get_tiktoken_encoding("o200k_base")
if table is None or len(table.encode("I moved to a new flat last month.")) != 9:
    raise SystemExit("The tokenizer table is missing or wrong")

message = ("I moved flats last month and the new landlord wants the deposit again, although the old agency never paid it back. "
           "Please write a friendly but firm letter that asks for the money within two weeks. ") * 5
costs = []
for turn in range(5):
    started = time.process_time()
    anonymize_prompt(f"{turn} {message}"[:1000], get_aggressive_entities())
    costs.append(time.process_time() - started)
memory = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024  # KiB on Linux
print(f"{text_detector()}: hidden as promised. 1,000 characters take {min(costs):.2f} s of processor time, the process needs {memory} MiB")
