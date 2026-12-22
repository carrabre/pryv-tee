#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from pii_model_redaction import (  # noqa: E402
    RECOMMENDED_PII_MODEL_ID,
    anonymize_prompt_with_model,
    build_model_pii_eval_cases,
    get_model_pii_labels,
    model_pii_taxonomy_metadata,
)


DEFAULT_MIXED_EVAL_CASES = [
    {
        "text": "The office VPN saw 203.0.113.44 from Taylor Jordan.",
        "entities": [{"text": "203.0.113.44", "label": "ip address"}, {"text": "Taylor Jordan", "label": "full legal name"}],
    },
    {
        "text": "Home IP history: 198.51.100.10, 198.51.100.11.",
        "entities": [{"text": "198.51.100.10", "label": "home ip address history"}, {"text": "198.51.100.11", "label": "home ip address history"}],
    },
    {
        "text": "Device serial number C02ZK1ABMD6T belongs to Casey Quinn.",
        "entities": [{"text": "C02ZK1ABMD6T", "label": "device serial number"}, {"text": "Casey Quinn", "label": "full legal name"}],
    },
    {
        "text": "Legal name: Morgan Lee Jr.; previous legal name: Morgan Chen; maiden name: Morgan Patel.",
        "entities": [
            {"text": "Morgan Lee Jr.", "label": "full legal name"},
            {"text": "Jr.", "label": "suffix"},
            {"text": "Morgan Chen", "label": "previous legal name"},
            {"text": "Morgan Patel", "label": "maiden name"},
        ],
    },
    {
        "text": "First name Riley, middle name James, last name Stone.",
        "entities": [
            {"text": "Riley", "label": "first name"},
            {"text": "James", "label": "middle name"},
            {"text": "Stone", "label": "last name"},
        ],
    },
]


def _load_cases(path: str | None) -> list[dict]:
    if not path:
        return [*build_model_pii_eval_cases(), *DEFAULT_MIXED_EVAL_CASES]
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, list):
        raise ValueError("Cases file must be a JSON array")
    return data


def _tokenize_with_offsets(text: str) -> tuple[list[str], list[tuple[int, int]]]:
    tokens: list[str] = []
    offsets: list[tuple[int, int]] = []
    index = 0
    for raw_token in text.split():
        start = text.index(raw_token, index)
        end = start + len(raw_token)
        tokens.append(raw_token)
        offsets.append((start, end))
        index = end
    return tokens, offsets


def _entity_token_span(offsets: list[tuple[int, int]], start: int, end: int) -> tuple[int, int] | None:
    token_indexes = [
        idx
        for idx, (token_start, token_end) in enumerate(offsets)
        if token_start < end and token_end > start
    ]
    if not token_indexes:
        return None
    return token_indexes[0], token_indexes[-1]


def build_training_records(cases: list[dict]) -> list[dict]:
    records: list[dict] = []
    for case in cases:
        text = str(case.get("text") or "")
        tokens, offsets = _tokenize_with_offsets(text)
        ner: list[list[object]] = []
        for entity in case.get("entities") or []:
            value = str(entity.get("text") or "")
            label = str(entity.get("label") or "pii")
            if not value:
                continue
            start = text.find(value)
            if start < 0:
                continue
            token_span = _entity_token_span(offsets, start, start + len(value))
            if token_span is None:
                continue
            ner.append([token_span[0], token_span[1], label])
        records.append({"tokenized_text": tokens, "ner": ner})
    return records


def _restore_text(clean_text: str, pii_parameters: dict[str, str]) -> str:
    restored = clean_text
    for placeholder, value in pii_parameters.items():
        restored = restored.replace(placeholder, value)
    return restored


def evaluate_cases(cases: list[dict], *, model_name: str | None = None) -> dict[str, object]:
    labels = get_model_pii_labels()
    failures: list[dict] = []
    for index, case in enumerate(cases):
        text = str(case.get("text") or "")
        result = anonymize_prompt_with_model(text, labels=labels, model_name=model_name)
        clean_text = str(result.get("clean_prompt") or "")
        pii_parameters = result.get("pii_parameters") if isinstance(result.get("pii_parameters"), dict) else {}

        leaked = []
        for entity in case.get("entities") or []:
            value = str(entity.get("text") or "")
            if value and value in clean_text:
                leaked.append(value)
        restored = _restore_text(clean_text, pii_parameters)
        if leaked or restored != text:
            failures.append(
                {
                    "case": index,
                    "leaked": leaked,
                    "restored": restored == text,
                    "detectedCount": len(pii_parameters),
                }
            )

    return {
        "ok": not failures,
        "caseCount": len(cases),
        "failures": failures,
        "taxonomy": model_pii_taxonomy_metadata(),
        "model": model_name or os.environ.get("PII_MODEL_NAME") or RECOMMENDED_PII_MODEL_ID,
    }


def command_taxonomy(args: argparse.Namespace) -> int:
    labels = get_model_pii_labels()
    payload = {"metadata": model_pii_taxonomy_metadata(), "labels": labels}
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 0


def command_build_dataset(args: argparse.Namespace) -> int:
    cases = _load_cases(args.cases)
    records = build_training_records(cases)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with open(output, "w", encoding="utf-8") as fh:
        json.dump(records, fh, indent=2)
    print(json.dumps({"output": str(output), "records": len(records)}, indent=2))
    return 0


def command_eval(args: argparse.Namespace) -> int:
    cases = _load_cases(args.cases)
    report = evaluate_cases(cases, model_name=args.model)
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["ok"] else 1


def command_train_loop(args: argparse.Namespace) -> int:
    cases = _load_cases(args.cases)
    train_command = shlex.split(args.train_command) if args.train_command else []
    for round_index in range(max(1, args.max_rounds)):
        report = evaluate_cases(cases, model_name=args.model)
        print(json.dumps({"round": round_index, **report}, indent=2, sort_keys=True))
        if report["ok"]:
            return 0
        if not train_command:
            print("Evaluation failed and no --train-command was provided.", file=sys.stderr)
            return 1
        subprocess.run(train_command, cwd=REPO_ROOT, check=True)
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PII model redaction taxonomy, dataset, eval, and train loop")
    subparsers = parser.add_subparsers(dest="command", required=True)

    taxonomy_parser = subparsers.add_parser("taxonomy", help="Print the 1000+ label PII taxonomy")
    taxonomy_parser.set_defaults(func=command_taxonomy)

    dataset_parser = subparsers.add_parser("build-dataset", help="Write GLiNER token-span training data")
    dataset_parser.add_argument("--cases", help="JSON cases file. Defaults to generated 1000+ PII cases plus mixed seed cases.")
    dataset_parser.add_argument("--output", default="data/pii_model_training/data.json")
    dataset_parser.set_defaults(func=command_build_dataset)

    eval_parser = subparsers.add_parser("eval", help="Evaluate model redaction and reinsertion")
    eval_parser.add_argument("--cases", help="JSON cases file. Defaults to generated 1000+ PII cases plus mixed seed cases.")
    eval_parser.add_argument("--model", help="Absolute local checkpoint path. Defaults to PII_MODEL_NAME and requires PII_MODEL_SHA256.")
    eval_parser.set_defaults(func=command_eval)

    loop_parser = subparsers.add_parser("train-loop", help="Evaluate, train, and repeat until all tested PII passes")
    loop_parser.add_argument("--cases", help="JSON cases file. Defaults to generated 1000+ PII cases plus mixed seed cases.")
    loop_parser.add_argument("--model", help="Absolute local checkpoint path. Defaults to PII_MODEL_NAME and requires PII_MODEL_SHA256.")
    loop_parser.add_argument("--train-command", help="Command to run after a failed evaluation round")
    loop_parser.add_argument("--max-rounds", type=int, default=3)
    loop_parser.set_defaults(func=command_train_loop)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
