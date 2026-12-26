# Picture redaction

What the server hides in pictures before a model sees them. All image-capable models (OpenAI, Anthropic, Gemini, xAI) get the same redacted file. [PDF pages](PDF_PII_REDACTION_README.md) go through the same steps. The types that count as private, and how they are chosen, are in the [text guide](TEXT_PII_REDACTION_README.md#types); pictures without `piiEntities` always use the 29 default types.

## What happens to a picture

1. Check number, address, size and type. Pictures on Pinata gateways are fetched by the server.
2. Run `exiftool`. If it is missing or fails, the request stops with `METADATA_SCRUB_FAILED`.
3. Decode the picture in a process of its own, `media_decoder.py`, as a viewer shows it: turned upright, with transparent parts on white, so that erased parts stay erased. Pictures above 9.4 megapixels are scaled down to that size. The app gets only the pixels.
4. Search the pixels in a second process of its own, `picture_reader.py`:
   - A small model finds writing, in any script and direction, first in the whole picture and then enlarged wherever strokes are left that this look does not explain.
   - Each line is cut out level and read by a second, very small model. A larger one reads the lines again of which that one is not sure, turned by 180 degrees too. Both know the Latin alphabets, Chinese and Japanese. Others know Cyrillic, Greek, Arabic, Devanagari, Thai, Korean, Tamil and Telugu.
   - Faces (OpenCV YuNet, with Haar fallback), QR codes, 1D barcodes and 2D barcodes (PDF417, Aztec, Data Matrix via `zxing-cpp`) are found.
5. Find private values, and black out every word a value touches. The text is searched twice: as running text with the rules, and with lines and columns kept apart with the rules and the two [local text models](TEXT_PII_REDACTION_README.md#the-local-text-models). A server without the text models uses the rules and the small English model for both.
6. **Black out what could not be read**: lines and words of which the readers are not sure, and writing in a script that none of them knows, such as Hebrew or Bengali. Nobody can say what stands there, so no model gets it.
7. Cover faces with their average colour, and codes with black.
8. Write a new file from the pixels: PNG, or JPEG above 5 MB. No metadata of the original survives.

The code is in `utils.py` (`redact_base64_image`), `image_ocr.py`, `picture_reader.py` and `media_decoder.py`. If a step fails, the request fails, and nothing is sent.

## Crafted files

A picture can be made to take over the program that opens or reads it. So the app, which holds keys and everybody's requests, does neither itself. In the enclave every picture is opened and read by a user of its own in a sandbox without network and without access to the app. What comes back has to be exactly as many pixels as announced, and then a list of words and places in a fixed form. [Media parsers](SEALED_INFERENCE.md#media-parsers) describes the sandbox, how CI tests it, and what remains. Elsewhere the programs run as processes of their own, but with the rights of whoever started the app; `mediaIsolated` in `GET /health/presidio` says which of the two it is.

## Measured accuracy

Measured on 23 December 2026 with the image's own programs. "Before" is the reader that this one replaced, Tesseract with its English data.

### Photographs

Two samples that nobody had used for development: 202 photos with writing from the test part of [HierText](https://github.com/google-research-datasets/hiertext) and 240 photos without any from [COCO](https://cocodataset.org). The people who labelled HierText marked every word that they could read. What the server makes of these words:

| A word that a person can read is | Print: 13,941 words | Handwriting: 4,807 words |
| --- | --- | --- |
| read correctly, and then searched for private values | **74.4%**. Before 49.5% | **48.1%**. Before 26.5% |
| not read for certain, and covered | **12.9%**. Before none | **41.2%**. Before none |
| neither: misread for certain, or not found | **12.8%**. Before 50.5% | **10.7%**. Before 73.5% |

- **Plan with the last row.** One word in eight on a photo can pass without having been searched, more often if it is small: 19% of print with letters below 8 pixels, 9% above.
- **On the 240 photos without writing** 0.5% of the area is covered on average and 6% at most. 152 of them stay as they are. What gets covered there is mostly patterns that look like letters.

### Pages

Synthetic pages with invented people. A value counts as hidden only if black covers at least 90% of its letters. The last column is the share of harmless words that were covered too.

| Pages | Private values hidden | Pages that still show something | Harmless words covered |
| --- | --- | --- | --- |
| **37 in Russian, Ukrainian, Bulgarian, Greek, Arabic, Persian, Hebrew, Hindi, Chinese, Japanese, Korean and Thai** | **234 of 234**. Before 137 (58.5%) | 0. Before 34 | 10%. Before 16% |
| 29 in 15 languages with Latin letters | 218 of 219 (99.5%). Before 217 | 1. Before 2 | 2%. Before 3% |
| 41 more, among them phone photos of a page and chalkboards | 252 of 252. Before 251 | 0. Before 1 | 7%. Before 9% |
| 87 used during development | 621 of 621. Before 612 | 0. Before 6 | 14%. Before 16% |

- **The first row counts most.** Those pages were written and frozen before the new reader existed, and measured once. Hebrew has no reader, so its lines are covered whole. The second and third row were looked at while the reader was built.
- **The one value that stayed visible** is "cauã nogueira" in a chat in small letters. It was read, but not recognized as a name.
- **As pages of a PDF** the same pages gave the same result, except for one value in the first row.
- **Limits of these figures.** The pages are made up, and cleaner than what people photograph: that is what the first table is for. Neither promises a rate for your pictures.

### Cost

The 194 pages one after the other, on four processors of a GitHub runner, with the local text models:

| For one picture | Median | 95 of 100 stay below | Longest |
| --- | --- | --- | --- |
| Time | 1.5 s. Before 1.1 s | 4.7 s | 7.4 s |
| Processor time | 2.4 s. Before 1.5 s | 6.0 s | 8.9 s |

A process that reads a picture needs 350 to 600 MB of memory, and keeps to one processor, so that several pictures at once do not block each other. A page full of text costs 9 to 17% more time than with the reader before ([PDF guide](PDF_PII_REDACTION_README.md#accuracy)).

## What is missed

- **Small, slanted and decorative writing on photos.** See the first table. What the finder does not find, nothing covers.
- **Letters read wrongly but with certainty.** A name with a wrong letter can look like an ordinary word.
- **Faces.** YuNet (`static/models/face_detection_yunet_2023mar.onnx`, MIT) detects frontal, tilted, sideways, upside-down, dark, masked/sunglasses and small background faces (down to ~15 px via a 1.5× pass). It was tested on variants of one public-domain portrait, not on a diverse photo benchmark. Bodies, tattoos, clothes and places are not covered.
- **Codes:** QR codes, 1D barcodes, PDF417 (boarding passes, driver licences), Aztec and Data Matrix codes are detected via `zxing-cpp` and OpenCV, though damaged or heavily skewed codes can still be missed.
- **Meaning:** a house front, a uniform or a screen without names can still identify someone.

**What is covered without need:** handwriting and small print that the readers are not sure of. Whoever wants an answer about a handwritten page can type the text instead.

Show people the redacted picture before it is sent.

## Limits

| What | Limit | Answer |
| --- | --- | --- |
| Address | `data:`, or `https://` on a Pinata gateway | other schemes `400 UNSUPPORTED_IMAGE_URL_SCHEME`, other hosts a plain `500` |
| Number | 5 per request (`MAX_IMAGES_PER_REQUEST`) | `400 TOO_MANY_IMAGES` |
| Size | 1.5 MiB (1,572,864 bytes) per `data:` address, for every provider, and 20 MiB on a Pinata gateway | `413 IMAGE_TOO_LARGE` |
| Pixels | 40 megapixels, checked before decoding, because a small file can describe a picture of any size | `413 IMAGE_TOO_LARGE` |
| Type | PNG, JPEG, WebP, GIF, BMP and TIFF. A GIF, BMP or TIFF becomes a PNG of its first frame | `400 UNSUPPORTED_IMAGE_TYPE` |
| Time | 45 seconds for reading one picture (`PII_IMAGE_TIMEOUT_S`) | `503 IMAGE_REDACTION_TIMEOUT` |
| At once | Two pictures per worker, because a large photo needs up to 450 MB. One that waits longer than the time limit gets the same `503` | `503 IMAGE_REDACTION_TIMEOUT` |

Other failures: `500 IMAGE_REDACTION_FAILED` (also when the decoder crashes or needs more than 1.5 GiB of memory), `500 METADATA_SCRUB_FAILED` (also for a damaged file), and in the enclave `503 MEDIA_UNAVAILABLE`.

**Reuse.** The send of a picture that the same account previewed does not read it again if it reaches the same worker within an hour. The worker keeps where the black boxes go, not the picture.

## Options

| Option | Effect |
| --- | --- |
| `piiEntities` | Replaces the default types |
| `piiConfig.image.scoreThreshold` | 0 to 1; the lower, the stricter. Default 0.35 (`PII_SCORE_THRESHOLD`). Values above 0.5 count as 0.5. It applies to the rules: what the local text models find is always hidden |
| `piiConfig.image.faces.blur` | `false` leaves faces visible. Text and codes are still covered |
| `piiConfig.image.faces.detectionStrength` | 0 to 1: a higher value finds more faces and more false ones |

`blurStrength` and the other blur settings are accepted for older clients but change nothing. A blurred face can still be recognized, so every face that is found is filled with one colour. `attachmentIds` are refused, because the server cannot look into a file that it only gets the name of.

## Video

A video can be sent only to `/prompt`, for older plaintext chats, and cannot be previewed. The server takes up to 24 frames (6 for xAI models), redacts each at up to 1,920 pixels wide, makes them smaller only afterwards, and lets the chosen model describe them. The description then goes along with the prompt as text. Sound is not used. The plan is checked before any frame is processed.

MP4, MOV, WebM, Matroska, AVI, MPEG, FLV, Ogg, WMV and GIF files with the usual codecs are read (`_VIDEO_INPUT` in `app.py`). ffmpeg knows hundreds more, among them playlists that open other files. Those are refused.

## What it needs

The eleven picture models (105 MB, `python pii_model_files.py --pictures`), checked by SHA-256 when the server starts, OpenCV and ONNX Runtime (both in `requirements.txt`), `exiftool` (Debian: `libimage-exiftool-perl`) and, for video, `ffmpeg`. The server does not start without the models. Without `exiftool` every request with a picture fails, although the health check looks fine. The models are [PP-OCR](../THIRD_PARTY_NOTICES.md#python-packages-named-in-the-requirements-files) by PaddlePaddle and run on the server's processor. No picture leaves it before it is redacted.

## Tests

```bash
python -m pytest tests/test_image_redaction.py tests/test_media_decoder.py tests/test_pii_preview_image_timing.py
```
