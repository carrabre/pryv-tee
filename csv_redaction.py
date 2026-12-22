"""Redact CSV tables a column at a time, so that the header tells the detector what the cells are."""
from __future__ import annotations

import csv
import io
import re
from collections.abc import Callable

_LABEL = re.compile(r"(<\w+_\d+>)")
# Characters read at once. The detector's time grows faster than its input, and below this size the
# cost of each call takes over.
_BATCH_CHARS = 3_000


def parse_table(text: str) -> tuple[list[list[str]], str]:
    """The rows and the delimiter. Spreadsheets also export semicolons and tabs."""
    first_line = text.lstrip("\ufeff\r\n").split("\n", 1)[0]
    delimiter = max(",;\t|", key=first_line.count)
    return list(csv.reader(io.StringIO(text), delimiter=delimiter)), delimiter


def write_table(rows: list[list[str]], delimiter: str) -> str:
    out = io.StringIO()
    csv.writer(out, delimiter=delimiter, lineterminator="\n").writerows(rows)
    return out.getvalue().rstrip("\n")


def rows_within(rows: list[list[str]], max_chars: int) -> tuple[list[list[str]], int]:
    """The rows that fit, and their size."""
    size = 0
    for index, row in enumerate(rows):
        row_size = sum(map(len, row)) + len(row)
        if size + row_size > max_chars:
            return rows[:index], size
        size += row_size
    return rows, size


def redact_rows(
    rows: list[list[str]],
    *,
    anonymize: Callable[[str], dict],
    merge_placeholder_mapping: Callable[[str, dict[str, str]], str],
) -> list[list[str]]:
    """The same rows and columns with placeholders. Equal cells of a column are read once."""
    header = rows[0] if rows else []
    titles = [" ".join(cell.split())[:60] for cell in header]

    def key(row: list[str], column: int) -> tuple[str, str]:
        return (titles[column] if row is not header and column < len(titles) else "", row[column])

    hidden: dict[tuple[str, str], list[tuple[int, int, str]]] = {}
    # The first row is read by itself: it holds titles, or data when the table has none.
    for group in (rows[:1], rows[1:]):
        batch, size = [], 0
        for column in range(max(map(len, group), default=0)):
            for row in group:
                if column >= len(row) or not row[column].strip() or key(row, column) in hidden:
                    continue
                title, cell = key(row, column)
                if batch and size + len(title) + len(cell) > _BATCH_CHARS:
                    _find_hidden_parts(batch, hidden, anonymize)
                    batch, size = [], 0
                hidden[title, cell] = []
                batch.append((title, cell))
                size += len(title) + len(cell) + 3
        if batch:
            _find_hidden_parts(batch, hidden, anonymize)

    labels: dict[str, str] = {}
    counts: dict[str, int] = {}
    for row in rows:
        for column, cell in enumerate(row):
            for start, end, entity in hidden.get(key(row, column), ()):
                if cell[start:end] not in labels:
                    counts[entity] = counts.get(entity, 0) + 1
                    labels[cell[start:end]] = f"<{entity}_{counts[entity]}>"
    if labels:
        merged = merge_placeholder_mapping(" ".join(labels.values()), {label: value for value, label in labels.items()})
        labels = dict(zip(labels, merged.split(" "), strict=True))

    redacted = []
    for row in rows:
        new_row = []
        for column, cell in enumerate(row):
            pieces, copied = [], 0
            for start, end, _ in hidden.get(key(row, column), ()):
                pieces += [cell[copied:start], labels[cell[start:end]]]
                copied = end
            new_row.append("".join(pieces) + cell[copied:])
        redacted.append(new_row)
    return redacted


def _find_hidden_parts(batch: list[tuple[str, str]], hidden: dict, anonymize: Callable[[str], dict]) -> None:
    """Read the cells as lines of "title: cell" and map what was hidden back to each cell."""
    parts, ranges, position = [], [], 0
    for title, cell in batch:
        before = f"{title}: " if title else ""
        position += len(before)
        ranges.append((position, position + len(cell)))
        position += len(cell) + 1
        parts += [before, cell, "\n"]
    text = "".join(parts)
    result = anonymize(text)

    spans, position = [], 0
    for part in _LABEL.split(result["clean_prompt"]):
        value = result["pii_parameters"].get(part)
        original = part if value is None else value
        if not text.startswith(original, position):
            raise ValueError("Redacted text does not match the table")
        if value is not None:
            spans.append((position, position + len(value), part[1:part.rindex("_")]))
        position += len(original)
    if position != len(text):
        raise ValueError("Redacted text does not match the table")

    first = 0
    for cell, (start, end) in zip(batch, ranges, strict=True):
        while first < len(spans) and spans[first][1] <= start:
            first += 1
        for a, b, entity in spans[first:first + len(cell[1])]:
            if a >= end:
                break
            hidden[cell].append((max(a, start) - start, min(b, end) - start, entity))
