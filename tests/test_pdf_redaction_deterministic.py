import base64
import io
import time

from PIL import Image

import utils


def test_a_redacted_pdf_is_identical_when_rebuilt_later(monkeypatch):
    """A stateless send rebuilds the request and compares its digest with the previewed one."""
    monkeypatch.setattr(utils, "redact_image_with_style", lambda image, **_kwargs: image)
    source = io.BytesIO()
    Image.new("RGB", (60, 60), "white").save(source, format="PDF")
    encoded = base64.b64encode(source.getvalue()).decode()

    previewed = utils.redact_pdf_base64(encoded, entities=["PERSON"])
    now = time.gmtime(time.time() + 90)
    monkeypatch.setattr(time, "gmtime", lambda *_args: now)
    assert utils.redact_pdf_base64(encoded, entities=["PERSON"]) == previewed
    assert b"Date" not in base64.b64decode(previewed)
