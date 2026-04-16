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
