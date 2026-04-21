from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any


ENCRYPTED_CHAT_E2E_FIXTURE_PATH = Path(__file__).resolve().parent / "test_data" / "encrypted_chat_e2e_fixture.json"


def load_encrypted_chat_e2e_fixture() -> dict[str, Any]:
    with ENCRYPTED_CHAT_E2E_FIXTURE_PATH.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def clone_encrypted_chat_e2e_fixture() -> dict[str, Any]:
    return copy.deepcopy(load_encrypted_chat_e2e_fixture())
