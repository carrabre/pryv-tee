# Picture redaction

What the server hides in pictures before a model sees them. All image-capable models (OpenAI, Anthropic, Gemini, xAI) get the same redacted file. [PDF pages](PDF_PII_REDACTION_README.md) go through the same steps. The types that count as private, and how they are chosen, are in the [text guide](TEXT_PII_REDACTION_README.md#types); pictures without `piiEntities` always use the 29 default types.

## What happens to a picture

1. Check number, address, size and type. Pictures on Pinata gateways are fetched by the server.
2. Run `exiftool`. If it is missing or fails, the request stops with `METADATA_SCRUB_FAILED`.
3. Decode the picture in a process of its own, `media_decoder.py`, as a viewer shows it: turned upright, with transparent parts on white, so that erased parts stay erased. Pictures above 9.4 megapixels are scaled down to that size. The app gets only the pixels.
4. Cover faces with their average colour.
5. Read the text with Tesseract, also a separate process. Skewed lines are straightened first. If little can be read, the picture is also read turned by 90, 180 and 270 degrees. Small, faint and coloured parts get a second look.
6. Find private values, and black out every word a value touches. The text is searched twice: as running text with the rules, and with lines and columns kept apart with the rules and the two [local text models](TEXT_PII_REDACTION_README.md#the-local-text-models). A server without the models uses the rules and the small English model for both.
7. Black out QR codes and one-dimensional barcodes.
8. Write a new file from the pixels: PNG, or JPEG above 5 MB. No metadata of the original survives.

The code is in `utils.py` (`redact_base64_image`, `apply_face_blur`), `image_ocr.py` and `media_decoder.py`. If a step fails, the request fails, and nothing is sent.

## Crafted files

A picture can be made to take over the program that opens it. So the app, which holds keys and everybody's requests, never opens one itself. In the enclave every picture is opened by a user of its own in a sandbox without network and without access to the app, and what comes back has to be exactly as many pixels as announced. [Media parsers](SEALED_INFERENCE.md#media-parsers) describes the sandbox, how CI tests it, and what remains. Elsewhere the programs run as processes of their own, but with the rights of whoever started the app; `mediaIsolated` in `GET /health/presidio` says which of the two it is.

## Measured accuracy

Measured on 22 December 2026 in the enclave image (Tesseract 5.5) on synthetic pictures with invented people. A value counts as hidden only if black covers at least 90% of its letters: a covered street with the town still visible beside it counts as visible. The last column is the share of harmless words that Apple's text recognition, a second and stronger reader, could read before and still can.

| Pictures | Detector | Private values hidden | Pictures that still show something | Harmless words still readable |
| --- | --- | --- | --- | --- |
| **29 new pages in 15 languages** | Rules and local models | 217 of 219 (99.1%) | 2 of 29 | 96% |
| **29 new pages in 15 languages** | Rules and the English model | 161 of 219 (73.5%) | 26 of 29 | 86% |
| 41 more that the picture reader was not developed on | Rules and local models | 251 of 252 (99.6%) | 1 of 41 | 93% |
| 41 more that the picture reader was not developed on | Rules and the English model | 239 of 252 (94.8%) | 10 of 41 | 91% |
| 87 used during development | Rules and local models | 611 of 621 (98.4%) | 7 of 87 | 82% |
| 87 used during development | Rules and the English model | 607 of 621 (97.7%) | 8 of 87 | 88% |

- **The 29 new pages** are letters, CVs, invoices, forms, minutes and chats in lower case, three of them as phone photos, in Czech, Danish, Dutch, English, Finnish, French, German, Indonesian, Italian, Polish, Portuguese, Romanian, Spanish, Swedish and Turkish. They were written and frozen before any detector had seen them. Two names in chats stayed visible: "solveig" and half of "cauã nogueira".
- **The second reader agrees.** It could read 213 of these 219 values before redaction. Afterwards it could still read 1 in full, and 29 without the local models.
- **How the detectors are combined** was chosen from seven ways on these pictures. That does not flatter the first figure: every way that uses the models hid 217 of the 219 values. They differed in how many harmless words they covered.
- **Lost accents do little harm.** Tesseract has only its English data and reads "Población" as "Poblacién". The models still recognize the names and addresses around such errors.
- **Too much is covered as well:** calendar dates, places, names of medicines, a time after "Today". The 87 pictures repeat one receipt and one chat with such words a dozen times.
- **Limits of these figures.** The pictures are made up. The figures compare detectors. They do not promise a rate for your pictures.

**Cost.** Measured on four processors of a GitHub runner (Intel Xeon 6973P-C), sandbox included. Slower processors can need twice as long.

| 157 pictures | Rules and local models | Rules and the English model |
| --- | --- | --- |
| Time for one picture | 0.9 s (median), 4.6 s at most | 0.7 s, 3.0 s at most |
| Processor time for one picture | 1.2 s (median), 6.2 s at most | 0.9 s, 4.2 s at most |

The sandbox accounts for about 0.15 s of that. Tesseract uses one processor for each picture. More would find the same words for more than twice the processor time, and several pictures at once would block each other.

## What is missed

- **Other scripts.** Only Tesseract's English data is installed. Chinese, Japanese, Korean, Cyrillic, Thai and other non-Latin text is mostly not read. Names in it stay visible, and numbers next to it can too.
- **Hard text:** real handwriting, text on busy photos, and very faint or blurred text.
- **Faces.** The detector is made for frontal faces. It also finds tilted, sideways and upside-down ones, but can miss profiles, masks, very small faces (below about 2.4% of the longer side of the picture) and faces in the dark. It was tested on variants of one public-domain portrait, not on a set of different people. Bodies, tattoos, clothes and places are not covered.
- **Codes:** PDF417 (boarding passes, driver licences), Aztec and Data Matrix codes stay scannable.
- **Meaning:** a house front, a uniform or a screen without names can still identify someone.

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

## What it needs

Tesseract 5 with its English data (`tesseract-ocr`), `exiftool` (Debian: `libimage-exiftool-perl`) and, for video, `ffmpeg`. Without `exiftool` every request with a picture fails, although the health check looks fine.

## Tests

```bash
python -m pytest tests/test_image_redaction.py tests/test_media_decoder.py tests/test_pii_preview_image_timing.py
```
