"""Opens one picture or PDF that somebody sent, in a process of its own that holds nothing else.

    media_decoder.py picture FORMATS MAX_PIXELS MAX_RESULT_PIXELS    a picture as a viewer shows it
    media_decoder.py page-count                                      the number of pages of a PDF
    media_decoder.py page INDEX DPI MAX_RESULT_PIXELS                one page of a PDF, drawn

The file comes from standard input. Standard output gets a number, or a picture: width and height (4 bytes
each, little-endian) and the RGB pixels. Without an answer the exit status is not 0. utils.media_output()
starts this script and does not trust its answers: a crafted file may have taken it over.
"""
import io
import resource
import struct
import sys

TOO_MANY_PIXELS = 3  # exit status
MAX_MEMORY_BYTES = 1536 * 1024 * 1024


def picture(data: bytes, formats: str, max_pixels: str, max_result_pixels: str) -> bytes:
    """The picture as a viewer shows it: turned upright, and white where it is transparent."""
    from PIL import Image, ImageOps, TiffImagePlugin, WebPImagePlugin  # noqa: F401 (these two register formats)

    Image.MAX_IMAGE_PIXELS = None  # max_pixels is lower
    image = Image.open(io.BytesIO(data), formats=formats.split(","))
    pixels = image.width * image.height
    if pixels > int(max_pixels):
        sys.exit(TOO_MANY_PIXELS)
    scale = min(1.0, (int(max_result_pixels) / pixels) ** 0.5)
    image.draft("RGB", (int(image.width * scale), int(image.height * scale)))  # saves memory for JPEGs
    # The metadata scrub drops the orientation tag, so this must read the picture as it was sent.
    ImageOps.exif_transpose(image, in_place=True)
    if image.has_transparency_data:  # erased parts keep their colours under the transparency
        image = image.convert("RGBA")
        image = Image.alpha_composite(Image.new("RGBA", image.size, "white"), image)
    image = image.convert("RGB")
    if image.width * image.height > int(max_result_pixels):
        scale = (int(max_result_pixels) / (image.width * image.height)) ** 0.5
        image = image.resize((max(1, int(image.width * scale)), max(1, int(image.height * scale))), Image.Resampling.LANCZOS)
    return _packed(image)


def page_count(data: bytes) -> bytes:
    import pypdfium2
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data), strict=True)
    if reader.is_encrypted:
        sys.exit("encrypted or password-protected")
    count = len(reader.pages)
    if len(pypdfium2.PdfDocument(data)) != count:
        sys.exit("the parsers disagree on the page count")
    return b"%d" % count


def page(data: bytes, index: str, dpi: str, max_result_pixels: str) -> bytes:
    import pypdfium2

    document = pypdfium2.PdfDocument(data)
    document.init_forms()  # without this, answers typed into a form are not drawn
    source = document[int(index)]
    width, height = source.get_size()
    # A few bytes can describe a page of any size.
    scale = min(int(dpi) / 72.0, (int(max_result_pixels) / max(1.0, width * height)) ** 0.5)
    return _packed(source.render(scale=scale).to_pil().convert("RGB"))


def _packed(image) -> bytes:
    return struct.pack("<II", *image.size) + image.tobytes()


if __name__ == "__main__":
    if sys.platform == "linux":
        resource.setrlimit(resource.RLIMIT_AS, (MAX_MEMORY_BYTES, MAX_MEMORY_BYTES))
    read = {"picture": picture, "page-count": page_count, "page": page}[sys.argv[1]]
    sys.stdout.buffer.write(read(sys.stdin.buffer.read(), *sys.argv[2:]))
