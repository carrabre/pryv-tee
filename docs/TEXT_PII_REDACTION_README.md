# Text redaction

What the server hides in text, tables and links before a model sees them, how well that works, and what it misses. Pictures and PDFs have guides of their own: [pictures](IMAGE_PII_REDACTION_README.md), [PDFs](PDF_PII_REDACTION_README.md).

- [How it works](#how-it-works)
- [Types](#types)
- [Measured accuracy](#measured-accuracy)
- [Often missed](#often-missed)
- [Options of a request](#options-of-a-request)
- [Labels in answers](#labels-in-answers)
- [Links](#links)
- [Tables](#tables)
- [JSON documents](#json-documents)
- [Time limits, memory and reuse](#time-limits-memory-and-reuse)
- [Recommended production settings](#recommended-production-settings)
- [Nym, an optional local model](#nym-an-optional-local-model)
- [GLiNER, an optional engine](#gliner-an-optional-engine)
- [Check it yourself](#check-it-yourself)

## How it works

Every route that can reach a model uses the same code: `/prompt`, `/pii/preview`, `/v1/chat/completions`, `/v1/pii/preview`, `/v1/pii/redact` and the internal MCP and MPP routes.

1. **Search.** Rules (Microsoft Presidio's and Pryv's own in `pii_recognizers.py`) look for numbers, codes, addresses and credentials. spaCy's English model finds names, places and dates. They read the message, the earlier messages (`context`), tables and links.
2. **Three forms of the text.** The original, its Unicode-normalized form, and a form in which typographic dashes, Markdown marks and line breaks inside a number read as ordinary separators. What is found in any of them is hidden in the original.
3. **Replace.** `ada@example.com` becomes `<EMAIL_ADDRESS_1>`. Equal values get the same label. A label that already stands in the request keeps its meaning, and new values get higher numbers.
4. **Send.** The model gets the text with labels. If any step fails, the request fails, and nothing is sent.

It cannot be switched off by a request. It is not perfect either: **about 1 in 16 private values in our test prompts stayed visible.** Show people the preview, and do not promise that nothing personal can reach a model.

## Types

**The default** hides 29 types:

| Group | Types |
| --- | --- |
| People and contact | `PERSON`, `EMAIL_ADDRESS`, `PHONE_NUMBER`, `ADDRESS`, `LOCATION`, `USERNAME`, `NRP` (nationality, religion, politics) |
| Dates and links | `DATE`, `DATE_TIME`, `URL` |
| Money | `CREDIT_CARD`, `CREDIT_CARD_LAST4`, `IBAN_CODE`, `US_BANK_NUMBER`, `CRYPTO`, `RECEIPT_NUMBER` |
| Official numbers | `US_SSN`, `US_ITIN`, `US_EIN`, `US_PASSPORT`, `US_DRIVER_LICENSE`, `UK_NHS`, `UK_NINO`, `MEDICAL_LICENSE`, `NATIONAL_ID` (other countries), `VEHICLE_PLATE` |
| Technical | `IP_ADDRESS`, `MAC_ADDRESS`, `SECRET` (API keys, tokens, private keys, passwords next to their label or in a link) |

**The short list** applies to older plaintext chats (`/prompt` and `/pii/preview` without `privacyMode: "confidential_compute"`) that send no `piiEntities`: cards, bank and wallet numbers, emails, phones, IP addresses, street addresses, receipt numbers, `SECRET`, and the US and UK numbers above. **It hides no names, places, dates, links or other countries' numbers.** In 575 test documents it hid 44% of the values.

**On request:** `ORGANIZATION`, and 20 national formats such as `ES_NIF`, `IT_FISCAL_CODE`, `IN_AADHAAR` and `AU_TFN`. The default covers most of them as `NATIONAL_ID`; name them to get the exact label.

`GET /v1/chat/completions/capabilities` lists all 50. Each has a detector. Any other name is refused with `400 UNSUPPORTED_PII_ENTITY`, because a silently ignored name would leave the value visible.

Weekdays, durations, clock times, bare years, "US", "UK" and well-known product names are not hidden.

## Measured accuracy

**Plan with the first table.** A reviewer who had not seen the rules wrote 441 short, informal prompts by hand, in 21 languages and mixes of them, often in lower case, with single first names, towns, code, tables and chat logs. On such text the default detector misses about one value in four or five. Nym makes the difference, not more rules.

| Detector | Values hidden | Prompts with a visible part | Clean prompts changed | Prompts about public people and places changed |
| --- | --- | --- | --- | --- |
| Default: rules and the English model | 456 of 584 (78.1%) | 95 of 286 (33.2%) | 9 of 125 (7.2%) | 21 of 30 |
| Rules and [Nym](#nym-an-optional-local-model) | 560 of 584 (95.9%) | 20 of 286 (7.0%) | 9 of 125 (7.2%) | 22 of 30 |

The rules for credentials in sentences were completed after the first run, which hid 432 (74.0%) and 556 (95.2%) values. By default, 14 of 28 English first names, 6 of 16 names in lower case or capitals and 29 of 43 towns were hidden.

**Tidier, made-up prompts give better figures.** Measured in December 2026 on 501 made-up prompts in 15 languages. Their templates were written before the rules were changed, and their misses were never used to improve the rules. "Hidden" means every letter and digit.

| Detector | Private values hidden | Prompts with a visible part | Credentials hidden | Clean prompts changed | CPU per prompt |
| --- | --- | --- | --- | --- | --- |
| Default: rules and the English model | 679 of 724 (93.8%) | 40 of 346 (11.6%) | 40 of 44 | 6 of 123 (4.9%) | about 5 ms |
| Rules and [Nym](#nym-an-optional-local-model) | 708 of 724 (97.8%) | 16 of 346 (4.6%) | 44 of 44 | 13 of 123 (10.6%) | about 145 ms |

- **Too much is hidden as well.** Something was changed in 31% of 928 passages from English articles and business texts, but only 2% of their characters: mostly calendar dates, countries and product names that look like people. In 206 pieces of source code it was 10% (0.4% of the characters).
- **Long texts:** 8,537 of 9,176 values hidden (93.0%) in 67 made-up texts with 1.2 million characters together. In 61 of the 67 at least one value stayed visible: the longer a text, the more likely something is left.
- **Tables:** 1,105 of 1,111 private cells hidden in 13 made-up tables that were not used during development, and 1 of 1,054 cells changed in tables without private data.
- **Limits of these figures.** Made-up prompts are tidier than real ones. The figures compare versions of the detector. They do not promise a rate for your text.

**Cost.** Measured on 22 December 2026 on an Apple M1 Pro that was busy with other work. An enclave's processor will need other times. The accuracy rows cover 1,346 prompts: the 501 above, and 845 that were in view while the rules were written, so they are optimistic.

| | Default | Rules and Nym |
| --- | --- | --- |
| Values and credentials hidden (2,353 in 988 prompts) | 2,258 (96.0%) | 2,326 (98.9%) |
| Prompts with a visible part | 90 of 988 (9.1%) | 27 of 988 (2.7%) |
| Clean prompts changed | 16 of 358 (4.5%) | 32 of 358 (8.9%) |
| CPU for one prompt of about 100 characters | 4 ms | 145 ms |
| CPU for 4,000 new characters | 0.06 to 0.3 s | 4.5 s |
| CPU for 100,000 new characters | 1.7 s for ordinary answers, 8 s for a list of dates | over the time limit; the next attempt continues |
| CPU for a chat of 30 turns, each previewed and sent (59,000 characters of history) | 3 s | 72 s |
| Memory of one worker after its start | 0.5 GB | 1.0 GB |
| The same at most, with 8 photos of 12 megapixels sent at once | 1.0 GB, and 0.3 GB for Tesseract | 1.5 GB, and 0.3 GB for Tesseract |

A chat of 50 turns with 100,000 characters of history costs 6 CPU seconds with one worker, 9 with two and 13 with four, because each worker has to read a history once.

## Often missed

By default:

- a single first name or a city in a language other than English, without a title, greeting or label next to it ("Thomas hat angerufen", "J'habite à Lyon"). English is the only language model; other languages rely on the rules
- a plain user name without a digit, a dot or `@` ("my username is sparrowhawk")
- names inside file names and identifiers (`Ann_Lee_tax.pdf`), and some names in capitals
- numbers spelled out in words, and codes of an unusual shape without a label
- a private key whose end is missing, inside a JSON document that writes line breaks as `\n`
- details that identify someone only through their meaning, such as a job title at a named company

A later mention of a person can get a label of its own: "John Smith" and "Smith" become `<PERSON_1>` and `<PERSON_2>`. The model then cannot tell that both are the same person.

## Options of a request

Names may be camelCase or snake_case on every route.

| Option | Effect |
| --- | --- |
| `piiEntities` | Replaces the default list. Missing or empty: the default. Used exactly as sent, with one exception: a list that holds all 24 default types from before December 2026 stands for the default and also gets the five newer ones (`SECRET`, `USERNAME`, `NATIONAL_ID`, `VEHICLE_PLATE`, `MAC_ADDRESS`), because released apps send the types of their own version by name |
| `piiConfig.text.engine` | `presidio` or [`model`](#gliner-an-optional-engine) |
| `piiConfig.text.scoreThreshold` | For the `model` engine only. The rules for text have fixed scores |
| `piiConfig.jsonMode.enabled`, `.scoreThreshold` | See [JSON documents](#json-documents) |
| `piiConfig.csv.maxRowsPreview`, `.maxColumnsPreview` | Shorten the copy of a table in the preview, never what is sent |
| `piiConfig.preview.includeRedactedMedia` | `true` puts redacted pictures, PDFs and tables into the preview of `/pii/preview`. Without it they are left out |

A `scoreThreshold` must be between 0 and 1: the lower, the stricter. Values above 0.5 count as 0.5, so a request cannot switch redaction off this way. Anything else is refused with `400 INVALID_REDACTION_THRESHOLD`, or `INVALID_PDF_REDACTION_CONFIG` for PDFs. `skipPiiRedaction` and `noPiiRedaction` are refused.

## Labels in answers

`/prompt`, `/v1/chat/completions`, MPP and MCP put the original values back into the answer, whether or not it is streamed. (In the stream of `/prompt` the single words still hold labels; the last line has the restored answer.) One place is left out on purpose: a label inside a link or picture address, in Markdown, HTML or a bare address, stays a label. Many apps load a picture as soon as they show it, so an answer such as `![x](https://example.com/?q=<EMAIL_ADDRESS_1>)` would otherwise send the value to that address. The visible text of a link is restored.

## Links

`urls` lets Google open links for Gemini models. Other models never get the list, and Pryv does not open links itself. The server removes a link

- if redaction hid it in the text. The default types contain `URL`, so with them no link that also stands in the message is opened. To have one opened, send `piiEntities` without `URL`;
- if it contains a value that redaction hid (`/in/ann-lee` after "Ann Lee");
- if the detector finds a value or a credential in the link itself;
- if it is longer than 2,048 characters, or comes after the twentieth.

Previews return the list that is left.

## Tables

A table is read one column at a time, each cell together with its column title. A bare "219099999" under "SSN" is recognized that way. The table keeps its rows, columns and delimiter, and equal cells get equal labels.

- **Every provider gets the redacted table as text.** The file name is not sent.
- **Size limit:** all tables of a request together may hold `PII_CSV_MAX_CHARS` characters, 200,000 by default and 10,000 with Nym. Whole rows beyond it are left out. The preview then contains `sentRowCount` next to `rowCount`, and the model is told how many rows it got. `/v1/pii/redact` returns the table itself, so it answers `413 CSV_TOO_LARGE` instead of a part of it.
- **Time limit:** all tables of a request together get `PII_CSV_TIMEOUT_S`, 30 seconds by default, and each part of a table also has the limit of a text. Longer gets `503 PII_REDACTION_TIMEOUT`. 200,000 characters take about 7 CPU seconds.

## JSON documents

With `piiConfig.jsonMode.enabled: true`, or `PII_JSON_MODE=1` on the server, a prompt that is a JSON document keeps its structure. Strings, numbers and keys are searched, each value together with its key, so `{"ssn": 219099999}` is recognized.

Values become plain labels such as `[NAME]`, `[EMAIL]` or `[PII]`, which cannot be put back into the answer. A number that is hidden becomes a string. Prompts that are not valid JSON go through the ordinary text path. The `model` engine ignores this mode.

## Time limits, memory and reuse

- **Long texts are read in overlapping parts** of up to 4,000 characters, so time and memory grow with the length and not with its square. Private keys, tokens and links can be longer than two parts overlap. Their rules read the whole text.
- **The time limit stops the work, too.** After `PII_TEXT_REDACTION_TIMEOUT_MS` (8 seconds, 30 with Nym) the request fails with `503 PII_REDACTION_TIMEOUT` and its thread is free for others.
- **Results are reused within one account, until an hour after their last use.** A preview, its send and every later turn hold the same text. Each worker keeps the results of its last 2,000 parts, 8,192 Nym windows and 500 pictures or PDF pages: positions and types under a digest with a random key, never text or pictures. A request that timed out continues where the last one stopped. Accounts never share results, because a faster answer would tell one of them what another one sent. MPP and MCP requests reuse nothing.
- **No cache keeps what people type.** spaCy, the regular expressions and the Nym tokenizer would otherwise hold names, addresses and passwords until the worker restarts. Freed memory is not wiped.
- **Each worker works on two pictures and two PDFs at a time** and runs one Nym inference at a time. The others wait.

## Recommended production settings

These are starting points. No enclave was measured: repeat the figures above on the real image and processor.

| Setting | Recommendation |
| --- | --- |
| Detector | Rules and Nym, once the three model files and `requirements-nym.txt` are in the measured image. Until then the default |
| Gunicorn | 2 workers with 16 threads. Each worker loads its own models and keeps its own results, so 4 workers need twice the memory and reuse half as much. `Dockerfile.nitro` starts 4 |
| Enclave memory for the workers | 2 workers: 3 GB, or 4 GB with Nym. 4 workers: 6 GB, or 8 GB with Nym. Add the unpacked image and the uploads. For a first try with Nym and 2 workers, plan 8 GB for the whole enclave and measure. The default of `ENCLAVE_MEMORY_MIB` is 5,908 MiB |
| `PII_TEXT_REDACTION_TIMEOUT_MS`, `PII_CSV_TIMEOUT_S` | Leave unset. Raise them if `503 PII_REDACTION_TIMEOUT` appears for ordinary chats. The web app waits 45 seconds |
| `PROMPT_FETCH_WORKERS` | Leave unset: 16, as many as the threads of a worker |
| Health check | `GET /health/presidio` must answer 200. It answers 503 with `"textRedaction": false` when the detector cannot run |

## Nym, an optional local model

Nym is a multilingual model that runs locally on the CPU. With it, the rules find numbers and codes, and Nym finds names, places and dates. The English spaCy names are not used: adding them hid 4 more of the 724 values in the test above and changed 3 more of the 123 clean prompts. It is off by default.

1. Install `requirements-nym.txt` with the existing dependencies.
2. Set `PII_NYM_DIRECTORY` to a trusted absolute directory with the exact `tokenizer.json`, `model_q4.onnx` and `model_q4.onnx_data` pinned in `nym_redaction.py`. Use a read-only directory separate from untrusted uploads.
3. Keep `PII_TEXT_REDACTION_ENGINE=presidio`, and restart the workers after a change.

- **Coverage:** prompt text, earlier messages, tables and JSON documents. Pictures and PDFs are read without Nym.
- **Entity list:** the operator's setting wins. A request with fewer `piiEntities` still gets the whole default set.
- **Speed:** long text is read in windows of 254 tokens, about 650 tokens a second with the model's two threads on an Apple M1 Pro. Each worker reuses the windows that the same account sent before, so only the new part of a conversation is read. An English conversation of 16,000 characters took 7 seconds the first time and 0.2 seconds with the next message. One of 60,000 took 26 seconds and 0.9. Chinese and Japanese take about twice as long.
- **Memory:** about 400 MB more per worker.
- **Int8 is off:** ONNX Runtime can multiply the same 4-bit weights in int8, which needs less than half of the CPU time. But a few values that the present arithmetic hides became visible, and the result depends on the processor.
- **Failures:** missing or altered files, unexpected output and a conflicting engine stop the request. So does text that cannot be read within the time limit. A retry continues where the first attempt stopped.
- **Over-redaction:** about twice as many clean prompts are changed as without Nym. Keep the review step.

The secret bundle of the enclave cannot switch Nym on, and `requirements-enclave.txt` does not contain its packages. It needs an image that was built with the reviewed files, the packages and this setting. No hosted deployment has run it.

## GLiNER, an optional engine

A second engine reads text with a GLiNER model of the operator's choice and a list of more than 1,000 labels (`pii_model_redaction.py`). It is off by default and needs `requirements-pii-model.txt` (`gliner`, `torch`). It was not part of the measurements above, so evaluate your checkpoint before you use it.

```bash
PII_TEXT_REDACTION_ENGINE=model
PII_MODEL_NAME=/opt/models/approved-gliner
PII_MODEL_SHA256='<approved-directory-digest>'
```

One request can also ask for it, with `{"piiConfig": {"text": {"engine": "model", "scoreThreshold": 0.5}}}`. `piiEntities` then narrows the label set and may hold any label, unless the request has pictures or PDFs: those always use the rules and their types. It cannot be combined with Nym.

- **The checkpoint** is a read-only local directory with safetensors weights at its root. Symlinks, Python files and pickle formats are rejected. The service checks its digest on first load, does not go online and runs no code from it. Compute the digest at build time and approve it independently:

  ```bash
  python -c 'from pathlib import Path; from pii_model_redaction import model_directory_digest; print(model_directory_digest(Path("/opt/models/approved-gliner")))'
  ```

- **Failures** to load the model or to run it stop the request.
- **Known weaknesses:** short values without context (a single first name, "Jr."), unusual account and serial formats, and neighbouring labels mixed up. Repeated values are also replaced inside longer words.
- **Evaluate** with `python scripts/dev/pii_model_redaction_workbench.py eval` (other commands: `taxonomy`, `build-dataset`, `train-loop`). A case fails if a value stays visible or cannot be put back exactly.
- **New labels:** add the plain name to `_CORE_PII_LABELS`, a realistic sample to `sample_value_for_pii_label()`, and a test to `tests/test_pii_model_redaction.py`.

## Check it yourself

See what a text becomes, on a running server:

```bash
curl -sS "$PRYV_API/v1/pii/redact" \
  -H "Authorization: Bearer $PRYV_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"text": "Ann Lee, ann@example.com, card 4111 1111 1111 1111", "includePiiParameters": true}'
```

Run the tests:

```bash
python -m pytest tests/test_pii_redaction.py tests/test_pii_restoration.py tests/test_csv_redaction.py tests/test_nym_redaction.py
python -m pytest tests/test_redaction_requests.py tests/test_redaction_efficiency.py tests/test_redaction_cannot_be_switched_off.py
```

With the chat repository checked out next to this one, a harness evaluates 36 synthetic documents in six languages offline:

```sh
.venv/bin/python -B ../pryv-chat-ui/tests/local/pii-assurance.py --require-no-leaks
```

It exits with an error if a labelled value stays visible. With the default detector it does so at present, because 3 of the 36 documents still show something. With `--nym <directory>` it passes. Omit the flag for a report only. A pass cannot establish that other documents are safe.
