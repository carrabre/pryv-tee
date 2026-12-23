"""Only media_decoder.py opens the pictures and PDFs that people send, and the app does not trust its answers.

That it cannot get out of its sandbox is tested in test_media_isolation.py."""
from __future__ import annotations

import base64
import contextlib
import io
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pypdfium2
import pytest
from PIL import Image, ImageDraw, ImageFont

import ai_functions
import image_ocr
import media_decoder
import utils
from test_redaction_requests import service  # noqa: F401 (a fixture)

ROOT = Path(__file__).resolve().parents[1]
ALL_FORMATS = "PNG,JPEG,WEBP,GIF,BMP,TIFF"


def _picture(size=(240, 90)) -> Image.Image:
    image = Image.new("RGB", size, "white")
    ImageDraw.Draw(image).text((10, 30), "ann.lee@example.com", font=ImageFont.load_default(20), fill="black")
    return image


def _file(image: Image.Image, fmt: str = "PNG", **options) -> bytes:
    output = io.BytesIO()
    image.save(output, fmt, **options)
    return output.getvalue()


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


PNG, PDF = _file(_picture()), _file(_picture(), "PDF", resolution=144)


def test_no_other_module_opens_pictures_or_pdfs():
    opens = re.compile(r"\bImage\.open\(|PdfDocument\(|PdfReader\(|cv2\.(?:imread|imdecode|VideoCapture)\(")
    found = {path.name: opens.findall(path.read_text(encoding="utf-8")) for path in ROOT.glob("*.py")}
    assert {name: calls for name, calls in found.items() if calls} == {
        "media_decoder.py": ["Image.open(", "PdfReader(", "PdfDocument(", "PdfDocument("],
        "utils.py": ["PdfReader("],  # checks the PDF that it has just built
    }


def test_a_request_is_answered_without_opening_a_file_in_the_app(service, monkeypatch):  # noqa: F811
    def refuse(*_args, **_kwargs):
        pytest.fail("the app opened a file itself")

    monkeypatch.setattr(Image, "open", refuse)
    monkeypatch.setattr(pypdfium2, "PdfDocument", refuse)
    gif = f"data:image/gif;base64,{_b64(_file(_picture(), 'GIF'))}"
    response = service.post("/v1/pii/redact", images=[{"url": gif}], pdfs=[{"base64": _b64(PDF)}])
    assert response.status_code == 200, response.get_data(as_text=True)
    redacted = response.get_json()["redacted"]

    # What happens to video frames and, for models that read no PDFs, to pages
    small = utils.shrink_image_data_url(redacted["images"][0]["url"], 120, 80)
    assert small.startswith("data:image/jpeg;base64,/9j/")
    assert len(ai_functions._pdf_pages_for_xai(redacted["pdfs"][0]["base64"])) == 1


def test_a_media_parser_gets_the_file_and_nothing_else(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENAI_API_KEY", "canary")
    report = "import json, os, sys; print(json.dumps([dict(os.environ), os.listdir('/dev/fd'), sys.stdin.read()]))"
    with open(tmp_path / "open", "w") as open_file:
        os.set_inheritable(open_file.fileno(), True)
        output = utils.media_output([sys.executable, "-I", "-c", report], b"the file", timeout=30)
    environment, descriptors, content = json.loads(output)
    assert content == "the file"
    assert set(environment) <= {"PATH", "LD_LIBRARY_PATH", "LC_CTYPE", "__CF_USER_TEXT_ENCODING"}
    assert {"0", "1", "2"} <= set(descriptors) and len(descriptors) <= 4  # and the listing itself


# A decoder that a crafted file has taken over can say anything


def _take_over(monkeypatch, tmp_path, code: str) -> None:
    script = tmp_path / "decoder.py"
    script.write_text("import os, signal, struct, sys, time\nsay = sys.stdout.buffer.write\n" + code)
    monkeypatch.setattr(media_decoder, "__file__", str(script))


@pytest.mark.parametrize("answer", [
    "pass",
    "say(b'12')",
    "say(struct.pack('<II', 0, 20))",
    "say(struct.pack('<II', 2**31, 2**31) + bytes(12))",
    "say(struct.pack('<II', 3100, 3100) + bytes(3 * 3100 * 3100))",  # as it says, but larger than allowed
    "say(struct.pack('<II', 20, 20) + bytes(1199))",
    "say(struct.pack('<II', 20, 20) + bytes(1201))",
    "say(struct.pack('<II', 20, 20) + bytes(1200)); sys.stdout.flush(); sys.exit(1)",
    "say(struct.pack('<II', 20, 20) + bytes(1200)); sys.stdout.flush(); os.kill(os.getpid(), signal.SIGKILL)",
    "for _ in range(65): say(bytes(2**20))",
])
def test_an_answer_that_is_not_exactly_a_picture_stops_the_request(service, monkeypatch, tmp_path, answer):  # noqa: F811
    monkeypatch.setattr(image_ocr, "read_picture", lambda *_: pytest.fail("went on with a picture that is none"))
    _take_over(monkeypatch, tmp_path, answer)

    with pytest.raises(RuntimeError):
        utils.redact_base64_image(_b64(PNG))
    with pytest.raises(ValueError):
        utils.convert_image_to_png_base64(_b64(PNG))
    response = service.post("/v1/pii/redact", images=[{"url": f"data:image/png;base64,{_b64(PNG)}"}])
    assert (response.status_code, response.get_json()["error"]["code"]) == (500, "IMAGE_REDACTION_FAILED")


@pytest.mark.parametrize("count", ["", "0", "-1", "1.5", "1 ", "99999999", "a page", "1' + '0' * 9_000_000 + '"])
def test_a_page_count_that_is_none_stops_the_request(service, monkeypatch, tmp_path, count):  # noqa: F811
    _take_over(monkeypatch, tmp_path, f"say(('{count}').encode())")
    response = service.post("/v1/pii/redact", pdfs=[{"base64": _b64(PDF)}])
    assert (response.status_code, response.get_json()["error"]["code"]) == (500, "PDF_REDACTION_FAILED")


def test_a_wrong_page_count_gives_no_part_of_the_document(monkeypatch, tmp_path):
    one_page = "say(struct.pack('<II', 20, 20) + bytes(1200))"
    monkeypatch.setattr(utils, "_redact_image", lambda page, *_: page)
    _take_over(monkeypatch, tmp_path, f"say(b'3') if sys.argv[1] == 'page-count' else {one_page} if sys.argv[2] == '0' else sys.exit(1)")
    with pytest.raises(utils.PDFRedactionError):
        utils.redact_pdf_base64(_b64(PDF))
    _take_over(monkeypatch, tmp_path, "say(b'21')")
    with pytest.raises(utils.PDFPageLimitError):
        utils.redact_pdf_base64(_b64(PDF))


def test_a_decoder_that_never_ends_is_stopped(service, monkeypatch, tmp_path):  # noqa: F811
    pids = tmp_path / "pids"
    _take_over(monkeypatch, tmp_path, f"open({str(pids)!r}, 'a').write(f'{{os.getpid()}} ')\nwhile True: pass")
    monkeypatch.setenv("PII_IMAGE_TIMEOUT_S", "1")
    monkeypatch.setenv("PII_PDF_TIMEOUT_S", "1")

    picture = service.post("/v1/pii/redact", images=[{"url": f"data:image/png;base64,{_b64(PNG)}"}])
    pdf = service.post("/v1/pii/redact", pdfs=[{"base64": _b64(PDF)}])

    assert (picture.status_code, picture.get_json()["error"]["code"]) == (503, "IMAGE_REDACTION_TIMEOUT")
    assert (pdf.status_code, pdf.get_json()["error"]["code"]) == (503, "PDF_REDACTION_TIMEOUT")
    for pid in pids.read_text().split():
        with pytest.raises(ProcessLookupError):
            os.kill(int(pid), 0)


def test_files_are_refused_for_now_while_no_sandbox_is_free(service, monkeypatch):  # noqa: F811
    @contextlib.contextmanager
    def busy(*_directories):
        raise utils.MediaUnavailable("media parsers are busy")
        yield

    monkeypatch.setattr(utils, "media_job", busy)
    monkeypatch.setattr(utils, "scrub_file_metadata_with_exiftool", lambda data, **_: data)
    gif = f"data:image/gif;base64,{_b64(_file(_picture(), 'GIF'))}"
    for files in ({"images": [{"url": gif}]}, {"images": [{"url": f"data:image/png;base64,{_b64(PNG)}"}]}, {"pdfs": [{"base64": _b64(PDF)}]}):
        response = service.post("/v1/pii/redact", **files)
        assert (response.status_code, response.get_json()["error"]["code"]) == (503, "MEDIA_UNAVAILABLE")


def test_a_gif_with_too_many_pixels_gets_the_same_answer_as_other_pictures(service):  # noqa: F811
    gif = _file(Image.new("P", (6400, 6400)), "GIF")
    response = service.post("/v1/pii/redact", images=[{"url": f"data:image/gif;base64,{_b64(gif)}"}])
    assert (response.status_code, response.get_json()["error"]["code"]) == (413, "IMAGE_TOO_LARGE")


# So can the libraries of picture_reader.py

CORNERS = [[10, 30], [190, 30], [190, 50], [10, 50]]


def _answer(**changes) -> str:
    return json.dumps({"faces": [[10, 10, 60, 60]], "codes": [CORNERS], "words": [["", "Ann", CORNERS]], "unread": [CORNERS]} | changes)


@pytest.mark.parametrize("answer", [
    "", "[]", "{}", "no JSON",
    _answer()[:-1],
    _answer(faces=[[10, 10, 60]]),
    _answer(faces=[[10, 10, 60, "here"]]),
    _answer(codes=[CORNERS[:3]]),
    _answer(unread=[[[10, 30], [190, 30], [190, 50], [10]]]),
    _answer(unread=[[[10, 30], [190, 30], [190, 50], [10, float("nan")]]]),
    _answer(codes=[[[10, 30], [190, 30], [190, 50], [10, 1e300]]]),
    _answer(words=[["; ", "Ann", CORNERS]]),
    _answer(words=[["", 536228841, CORNERS]]),
    _answer(words=[["", "Ann"]]),
    _answer(words=[["", "Ann" * 1000, CORNERS]] * 3000),
])
def test_an_answer_of_the_picture_reader_that_does_not_fit_stops_the_request(monkeypatch, tmp_path, answer):
    (tmp_path / "answer").write_text(answer)
    reader = tmp_path / "reader.py"
    reader.write_text(f"print(open({str(tmp_path / 'answer')!r}).read())")
    monkeypatch.setattr(image_ocr, "_READER", str(reader))
    with pytest.raises(RuntimeError, match="PII redaction failed"):
        utils.redact_base64_image(_b64(PNG))

    (tmp_path / "answer").write_text(_answer())
    assert image_ocr.read_picture(_picture(), None, 30)["words"] == [["", "Ann", CORNERS]]
    reader.write_text(reader.read_text() + "; import sys; sys.exit(1)")
    with pytest.raises(subprocess.CalledProcessError):
        image_ocr.read_picture(_picture(), None, 30)


# Damaged files


def _damaged(data: bytes) -> list[bytes]:
    rng, results = random.Random(7), [data[:len(data) // 2], data[:30], data[len(data) // 3:], data + data]
    for changes in (1, 1, 5, 40):
        copy = bytearray(data)
        for _ in range(changes):
            copy[rng.randrange(len(copy))] = rng.randrange(256)
        results.append(bytes(copy))
    return results


@pytest.mark.parametrize("fmt", ALL_FORMATS.split(","))
def test_a_damaged_picture_is_an_error_and_disturbs_nobody(fmt):
    def open_damaged(data: bytes) -> bool:
        try:
            return utils.open_image(data, ALL_FORMATS).mode == "RGB"
        except (subprocess.CalledProcessError, utils.ImageLimitError):
            return True

    expected = _picture().tobytes()
    with ThreadPoolExecutor(4) as pool:
        damaged = [pool.submit(open_damaged, data) for data in _damaged(_file(_picture(), fmt))]
        healthy = [pool.submit(utils.open_image, PNG) for _ in range(4)]
    assert all(job.result() for job in damaged)
    assert all(job.result().tobytes() == expected for job in healthy)


def test_a_damaged_pdf_is_an_error_or_drawn_in_full(monkeypatch):
    monkeypatch.setattr(utils, "_redact_image", lambda page, *_: page)
    pdf = _file(_picture(), "PDF", save_all=True, append_images=[_picture()])
    started = time.monotonic()
    for data in _damaged(pdf):
        try:
            result = utils.redact_pdf_base64(_b64(data))
        except utils.PDFRedactionError:
            continue
        assert base64.b64decode(result).startswith(b"%PDF-")
    assert time.monotonic() - started < 120


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_a_video_is_a_video_and_no_list_of_other_files():
    import app as app_module

    def frame(path: Path) -> str:
        return app_module._extract_frame_data_url(
            video_path=str(path), timestamp=0, output_path=str(path.with_suffix(".jpg")), width=320, quality=5, max_bytes=utils.MAX_IMAGE_BYTES)

    codecs = {  # of picture and sound. MXF and raw pictures stand for the formats and decoders that nobody needs here
        "a.mp4": ("mpeg4", "aac"), "a.ts": ("mpeg2video", "mp2"), "a.avi": ("mjpeg", "adpcm_ms"), "a.mkv": ("mpeg4", "flac"),
        "a.mxf": ("mpeg2video", "pcm_s16le"), "raw.avi": ("rawvideo", "pcm_s16le"),
    }
    with tempfile.TemporaryDirectory() as directory:
        folder = Path(directory)
        for name, (picture, sound) in codecs.items():
            source = ["-f", "lavfi", "-i", "testsrc2=duration=1:size=320x240:rate=25", "-f", "lavfi", "-i", "sine=duration=1:sample_rate=48000"]
            codec = ["-pix_fmt", "yuvj420p" if picture == "mjpeg" else "yuv420p", "-c:v", picture, "-c:a", sound]
            subprocess.run(["ffmpeg", "-loglevel", "error", *source, *codec, str(folder / name)], check=True)
        for name in ("a.mp4", "a.ts", "a.avi", "a.mkv"):
            assert {stream["codec_type"] for stream in app_module._run_ffprobe_json(str(folder / name))["streams"]} == {"video", "audio"}
            assert frame(folder / name).startswith("data:image/jpeg;base64,")
        (folder / "hls.mp4").write_text("#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\na.ts\n#EXT-X-ENDLIST\n")
        (folder / "concat.mp4").write_text("ffconcat version 1.0\nfile a.mp4\n")
        for name in ("hls.mp4", "concat.mp4", "a.mxf", "raw.avi"):
            for read in (frame, lambda path: app_module._run_ffprobe_json(str(path))):
                with pytest.raises(app_module._VideoProcessingError):
                    read(folder / name)
