#!/usr/bin/env python3
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import statistics
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import requests
from eth_account import Account
from eth_account.messages import encode_defunct


DEFAULT_BASE_URL = "http://127.0.0.1:5001"
DEFAULT_MODEL_ID = "gpt-5.5"
DEFAULT_RUNS = 5
DEFAULT_TIMEOUT_SECONDS = 90
DEFAULT_SEED = "pryv-tee-preview-benchmark"
DEFAULT_ENTITIES = [
    "EMAIL_ADDRESS",
    "PHONE_NUMBER",
    "CREDIT_CARD",
    "US_SSN",
    "IBAN_CODE",
    "IP_ADDRESS",
    "MEDICAL_LICENSE",
    "US_BANK_NUMBER",
    "US_DRIVER_LICENSE",
    "US_ITIN",
    "US_PASSPORT",
    "UK_NHS",
    "UK_NINO",
    "NRP",
    "PERSON",
    "URL",
    "CRYPTO",
    "DATE_TIME",
    "ADDRESS",
    "CREDIT_CARD_LAST4",
    "US_EIN",
    "LOCATION",
    "RECEIPT_NUMBER",
    "DATE",
]


def deterministic_private_key(seed: str) -> str:
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()
    if int(digest, 16) == 0:
        digest = "1" * 64
    return f"0x{digest}"


def data_url_for_image(image_path: Path) -> str:
    raw = image_path.read_bytes()
    suffix = image_path.suffix.lower()
    media_type = "image/png" if suffix == ".png" else "image/jpeg"
    return f"data:{media_type};base64,{base64.b64encode(raw).decode('ascii')}"


def wallet_auth_fields(private_key: str) -> dict[str, str]:
    account = Account.from_key(private_key)
    message = (
        f"Pryv TEE | action=pii_preview | nonce={uuid.uuid4()} | "
        f"ts={datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')}"
    )
    signature = Account.sign_message(
        encode_defunct(text=message),
        private_key=private_key,
    ).signature.hex()
    return {
        "walletAddress": account.address,
        "authMessage": message,
        "signature": signature,
    }


def percentile(values: list[int], pct: int) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, ((pct * len(ordered) + 99) // 100) - 1))
    return ordered[index]


def build_payload(*, model_id: str, image_data_url: str, private_key: str) -> dict:
    auth = wallet_auth_fields(private_key)
    wallet_address = auth["walletAddress"]
    return {
        "userId": wallet_address,
        "chatId": str(uuid.uuid4()),
        "modelId": model_id,
        "provider": "openai",
        "message": {
            "id": str(uuid.uuid4()),
            "content": "Please preview the redacted receipt image before sending it to the model.",
            "role": "user",
            "createdAt": int(time.time() * 1000),
        },
        "images": [{"url": image_data_url, "detail": "auto"}],
        "noPiiRedaction": False,
        "skipPiiRedaction": {
            "text": False,
            "image": False,
            "pdf": False,
            "csv": False,
        },
        "piiEntities": DEFAULT_ENTITIES,
        "piiConfig": {
            "preview": {"includeRedactedMedia": True},
            "analysis": {"scoreThreshold": 0.35},
            "image": {
                "enabled": True,
                "entities": DEFAULT_ENTITIES,
                "scoreThreshold": 0.35,
                "faces": {"blur": True},
            },
        },
        **auth,
    }


def run_once(*, base_url: str, timeout_seconds: int, payload: dict) -> tuple[int, dict]:
    request_id = str(uuid.uuid4())
    started_at = time.monotonic()
    response = requests.post(
        f"{base_url.rstrip('/')}/pii/preview",
        headers={
            "Content-Type": "application/json",
            "X-Request-Id": request_id,
        },
        json=payload,
        timeout=timeout_seconds,
    )
    elapsed_ms = int((time.monotonic() - started_at) * 1000)
    body = response.json()
    if response.status_code != 200:
        raise RuntimeError(
            f"preview failed status={response.status_code} request_id={request_id} body={json.dumps(body)}"
        )
    return elapsed_ms, {
        "request_id": request_id,
        "draft_id": body.get("draftId") or body.get("draft_id"),
        "content_kind": "list"
        if isinstance(
            ((body.get("preview") or {}).get("contentForModel") or (body.get("preview") or {}).get("content_for_model")),
            list,
        )
        else "text",
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Benchmark Pryv TEE /pii/preview locally.")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--model-id", default=DEFAULT_MODEL_ID)
    parser.add_argument("--runs", type=int, default=DEFAULT_RUNS)
    parser.add_argument("--timeout-seconds", type=int, default=DEFAULT_TIMEOUT_SECONDS)
    parser.add_argument("--seed", default=DEFAULT_SEED)
    parser.add_argument("--private-key", default=None)
    parser.add_argument(
        "--image-path",
        required=True,
        help="Path to a local PNG or JPEG fixture that you have permission to use.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.runs <= 0:
        raise SystemExit("--runs must be > 0")

    image_path = Path(args.image_path).expanduser().resolve()
    if not image_path.exists():
        raise SystemExit(f"Image path does not exist: {image_path}")

    private_key = args.private_key or deterministic_private_key(args.seed)
    image_data_url = data_url_for_image(image_path)
    elapsed_values: list[int] = []

    print(
        f"[INFO] base_url={args.base_url} model_id={args.model_id} runs={args.runs} "
        f"image={image_path.name}"
    )

    for index in range(args.runs):
        payload = build_payload(
            model_id=args.model_id,
            image_data_url=image_data_url,
            private_key=private_key,
        )
        elapsed_ms, meta = run_once(
            base_url=args.base_url,
            timeout_seconds=args.timeout_seconds,
            payload=payload,
        )
        elapsed_values.append(elapsed_ms)
        print(
            f"[RUN] {index + 1}/{args.runs} elapsed_ms={elapsed_ms} "
            f"request_id={meta['request_id']} draft_id={meta['draft_id']} content_kind={meta['content_kind']}"
        )

    p50_ms = percentile(elapsed_values, 50)
    p95_ms = percentile(elapsed_values, 95)
    avg_ms = int(statistics.fmean(elapsed_values))

    print(
        f"[SUMMARY] min_ms={min(elapsed_values)} p50_ms={p50_ms} p95_ms={p95_ms} "
        f"avg_ms={avg_ms} max_ms={max(elapsed_values)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
