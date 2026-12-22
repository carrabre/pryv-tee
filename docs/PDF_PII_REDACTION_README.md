# PDF redaction

A PDF never reaches a model as it was. The server draws every page, redacts it like a [picture](IMAGE_PII_REDACTION_README.md) and builds a new PDF from the pictures.

## What happens to a PDF

1. Read the complete document with pypdf and PDFium. Malformed, encrypted, empty and oversized documents, and those with too many pages, are refused before any page is processed.
2. Draw every page at a resolution that the server sets, with the answers typed into its form fields. Steps 1 and 2 happen in processes of their own (`media_decoder.py`, one for each page). The app gets only the pixels and never opens the document ([why](IMAGE_PII_REDACTION_README.md#crafted-files)).
3. Redact every page, scanned, sideways and mixed ones included: text, faces, QR codes and barcodes.
4. Build a new PDF from the pictures. No text layer, object, annotation, metadata, JavaScript, form or attachment of the original is copied.
5. Check that every page is there and that nothing is embedded.

If any page fails, the whole request fails. No setting returns the original or a part of it. The code is `redact_pdf_base64` in `utils.py`.

**What the models get:** OpenAI, Anthropic and Gemini models the new PDF, named `document-1.pdf`. xAI models read no PDFs, so they get every page as a JPEG picture.

## Accuracy

Everything that [picture redaction misses](IMAGE_PII_REDACTION_README.md#what-is-missed) applies to every page, above all text that is not in the Latin script. In December 2026, 17 test documents with the same six private values, among them sideways and upside-down scans, filled forms, annotations, hidden layers and 6-point print, came out with no readable value. The 29 new pages of the [picture guide](IMAGE_PII_REDACTION_README.md#measured-accuracy), sent as two PDFs, came out with 218 of 219 private values hidden (155 without the local text models).

**Time**, on four processors of a GitHub runner (Intel Xeon 6973P-C). Slower processors can need twice as long.

| | With the local text models | With the rules and the English model |
| --- | --- | --- |
| A page of a letter, form or invoice | 1.1 s | 0.8 s |
| A page full of text (3,800 characters) | 3.6 s, or 5.1 s of processor time | 2.4 s, or 2.9 s |
| 20 full pages, one document alone | 72 s | 48 s |
| 20 full pages, four documents at once | 150 s each | 65 to 114 s |

The limit is 240 seconds. An enclave works on four documents at a time, and the waiting time of the others counts, so many long documents at once can run into it.

## Limits

| What | Limit | Answer |
| --- | --- | --- |
| Number | 3 per request | `400 TOO_MANY_PDFS` |
| Size | 35 MiB together; 32 MiB per file for Claude models, 15 MiB for Gemini models | `413 PDFS_TOO_LARGE`, `413 PDF_TOO_LARGE` |
| Pages | 20 per document (`PII_PDF_MAX_PAGES`). A longer one is refused, never cut | `400 PDF_TOO_MANY_PAGES` |
| Pixels | 9.4 megapixels per page and 100 megapixels per document. Larger pages are drawn at a lower resolution | |
| Time | 240 seconds per document (`PII_PDF_TIMEOUT_S`) | `503 PDF_REDACTION_TIMEOUT` |
| At once | Two documents per worker. The others wait, and their waiting time counts | `503 PDF_REDACTION_TIMEOUT` |

A damaged or encrypted document gets `500 PDF_REDACTION_FAILED`. In the enclave `503 MEDIA_UNAVAILABLE` means that no document can be opened at the moment.

## Options

| Option | Effect |
| --- | --- |
| `piiEntities` | Replaces the 29 default types |
| `piiConfig.pdf.maxPages` | Lowers the page limit, never raises it |
| `piiConfig.pdf.scoreThreshold` | 0 to 1; the lower, the stricter. Default 0.45 (`PII_SCORE_THRESHOLD`). A value above `PII_PDF_MAX_SCORE_THRESHOLD` (0.5) is lowered to it. It applies to the rules: what the local text models find is always hidden. Outside 0 to 1: `400 INVALID_PDF_REDACTION_CONFIG` |

The operator sets `PII_PDF_MAX_PAGES`, `PII_PDF_REDACTION_DPI`, `PII_PDF_MAX_BYTES`, `PII_PDF_MAX_SCORE_THRESHOLD` and `PII_PDF_TIMEOUT_S` ([Configuration](CONFIGURATION.md)).

## Tests

```bash
python -m pytest tests/test_pdf_redaction_security.py tests/test_pdf_redaction_deterministic.py tests/test_image_redaction.py tests/test_media_decoder.py
```
