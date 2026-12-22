from __future__ import annotations

import csv
import io

import pytest

from ai_functions import anonymize_prompt
from csv_redaction import parse_table, redact_rows, write_table
from pii_recognizers import get_aggressive_entities
from utils import multireplace


def _redact(rows, anonymize=None):
    values = {}

    def merge(text, mapping):
        values.update(mapping)
        return text

    anonymize = anonymize or (lambda text: anonymize_prompt(text, get_aggressive_entities()))
    redacted = redact_rows(rows, anonymize=anonymize, merge_placeholder_mapping=merge)
    assert [[multireplace(cell, values) for cell in row] for row in redacted] == rows
    return redacted


def test_the_header_tells_the_detector_what_a_cell_is():
    rows = [
        ["First Name", "Last Name", "Zip", "Password", "Ward", "Units"],
        ["Grace", "Price", "90210", "hunter2!", "B", "20048"],
        ["Mark", "Young", "10001", "s3same-open", "A", "12"],
    ]
    redacted = _redact(rows)

    assert redacted[0] == rows[0]
    for row, original in zip(redacted[1:], rows[1:]):
        assert all(cell.startswith("<") and cell.endswith(">") for cell in row[:4]), row
        assert row[4:] == original[4:]


def test_a_table_without_a_header_hides_its_first_row_too():
    redacted = _redact([["Ann Lee", "ann@example.com", "415-555-0134"], ["Bo Diaz", "bo@example.com", "415-555-0177"]])
    assert redacted == [
        ["<PERSON_1>", "<EMAIL_ADDRESS_1>", "<PHONE_NUMBER_1>"], ["<PERSON_2>", "<EMAIL_ADDRESS_2>", "<PHONE_NUMBER_2>"],
    ]


def test_tables_without_personal_data_are_left_alone():
    rows = [["order_id", "units", "revenue", "sku", "status"]]
    rows += [[str(4800 + i), str(i), f"{i * 13.7:.2f}", f"WH-{i:03d}", "shipped"] for i in range(60)]
    assert _redact(rows) == rows


@pytest.mark.parametrize("delimiter", [",", ";", "\t"])
def test_the_shape_of_the_table_is_exact(delimiter):
    rows = [
        ["Name", "Note", "", "Email"],
        ["Ann Lee", f'said "call{delimiter} later"\nthen left', "", "ann@example.com"],
        [],
        ["Bo Diaz"],
        ["", " ", "x", "bo@example.com", "extra", ""],
        ["Ann Lee", "again", "", "ann@example.com"],
    ]
    source = io.StringIO()
    csv.writer(source, delimiter=delimiter, lineterminator="\n").writerows(rows)

    parsed, found = parse_table(source.getvalue())
    assert (parsed, found) == (rows, delimiter)
    redacted = _redact(parsed)
    assert parse_table(write_table(redacted, delimiter))[0] == redacted
    assert [len(row) for row in redacted] == [len(row) for row in rows]
    assert redacted[1][0] == redacted[5][0] == "<PERSON_1>"
    assert redacted[1][1] == rows[1][1]


def test_equal_cells_are_read_once_and_a_find_across_two_cells_stays_in_both():
    reads = []

    def anonymize(text):
        reads.append(text)
        return {"clean_prompt": text.replace("Lee\nCity: Rome", "<PII_1>"), "pii_parameters": {"<PII_1>": "Lee\nCity: Rome"}}

    rows = [["City"], *[["Ann Lee"]] * 40, *[["Rome"]] * 40]
    assert _redact(rows, anonymize) == [["City"], *[["Ann <PII_1>"]] * 40, *[["<PII_2>"]] * 40]
    assert reads == ["City\n", "City: Ann Lee\nCity: Rome\n"]


def test_a_detector_that_changes_other_text_is_not_trusted():
    with pytest.raises(ValueError, match="does not match"):
        _redact([["Name"], ["Ann Lee"]], lambda text: {"clean_prompt": text.upper(), "pii_parameters": {}})
