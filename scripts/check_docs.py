#!/usr/bin/env python3
"""Fail when a Markdown file links to a missing local path."""

from __future__ import annotations

import re
import sys
from pathlib import Path
from urllib.parse import unquote


ROOT = Path(__file__).resolve().parents[1]
MARKDOWN_LINK = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
REMOTE_SCHEMES = ("http://", "https://", "mailto:", "tel:", "data:")
IGNORED_DIRS = {".git", ".venv", "node_modules"}


def markdown_files() -> list[Path]:
    return sorted(
        path
        for path in ROOT.rglob("*.md")
        if not any(part in IGNORED_DIRS for part in path.relative_to(ROOT).parts)
    )


def local_target(raw_target: str) -> str | None:
    target = raw_target.strip()
    if target.startswith("<") and target.endswith(">"):
        target = target[1:-1]
    target = target.split(maxsplit=1)[0]
    if not target or target.startswith("#") or target.startswith(REMOTE_SCHEMES):
        return None
    return unquote(target.split("#", 1)[0])


def main() -> int:
    errors: list[str] = []
    for document in markdown_files():
        text = document.read_text(encoding="utf-8")
        for line_number, line in enumerate(text.splitlines(), start=1):
            for match in MARKDOWN_LINK.finditer(line):
                target = local_target(match.group(1))
                if target is None:
                    continue
                resolved = (ROOT / target.lstrip("/")) if target.startswith("/") else (document.parent / target)
                if not resolved.resolve().exists():
                    relative_document = document.relative_to(ROOT)
                    errors.append(f"{relative_document}:{line_number}: missing local link: {target}")

    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1

    print(f"Checked {len(markdown_files())} Markdown files; local links are valid.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
