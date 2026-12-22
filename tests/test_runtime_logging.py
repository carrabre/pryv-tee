from __future__ import annotations

from utils import sanitize_for_logging


def test_sanitize_for_logging_preserves_request_ids_and_error_messages():
    payload = sanitize_for_logging(
        {
            "request_id": "req-123",
            "upstream_request_id": "upstream-456",
            "message": "Unsupported reasoning effort",
            "content": "secret prompt",
        }
    )

    assert payload["request_id"] == "req-123"
    assert payload["upstream_request_id"] == "upstream-456"
    assert payload["message"] == "Unsupported reasoning effort"
    assert payload["content"] == "[REDACTED]"


def test_preview_credentials_and_history_never_appear_in_structured_logs():
    marker = "private@example.test"
    for key in ("previewReceipt", "preview_receipt", "chatPiiParameters", "pii_parameters", "context"):
        assert marker not in str(sanitize_for_logging({key: {"nested": marker}}))
    assert sanitize_for_logging("error v1.preview.123." + "a" * 64) == "[REDACTED]"
