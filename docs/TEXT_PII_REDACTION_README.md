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
- [The local text models](#the-local-text-models)
- [GLiNER, an optional engine](#gliner-an-optional-engine)
- [Check it yourself](#check-it-yourself)

## How it works

Every route that can reach a model uses the same code: `/prompt`, `/pii/preview`, `/v1/chat/completions`, `/v1/pii/preview`, `/v1/pii/redact` and the internal MCP and MPP routes.

1. **Search.** Rules (Microsoft Presidio's and Pryv's own in `pii_recognizers.py`) look for numbers, codes, addresses and credentials. Two small multilingual [models](#the-local-text-models) find names, places, dates and whatever the rules do not know. They run on this server; nothing is sent anywhere. A server without them uses spaCy's English model instead. All of them read the message, the earlier messages (`context`), tables and links.
2. **Three forms of the text.** The original, its Unicode-normalized form, and a form in which typographic dashes, Markdown marks and line breaks inside a number read as ordinary separators. What is found in any of them is hidden in the original.
3. **Replace.** `ada@example.com` becomes `<EMAIL_ADDRESS_1>`. Equal values get the same label. A label that already stands in the request keeps its meaning, and new values get higher numbers.
4. **Send.** The model gets the text with labels. If any step fails, the request fails, and nothing is sent.

It cannot be switched off by a request. It is not perfect either: **in test prompts that nobody had seen before, about 1 in 30 private values stayed visible, and 3 in 10 on a server without the models.** Show people the preview, and do not promise that nothing personal can reach a model.

## Types

**The default** hides 29 types:

| Group | Types |
| --- | --- |
| People and contact | `PERSON`, `EMAIL_ADDRESS`, `PHONE_NUMBER`, `ADDRESS`, `LOCATION`, `USERNAME`, `NRP` (nationality, religion, politics) |
| Dates and links | `DATE`, `DATE_TIME`, `URL` |
| Money | `CREDIT_CARD`, `CREDIT_CARD_LAST4`, `IBAN_CODE`, `US_BANK_NUMBER`, `CRYPTO`, `RECEIPT_NUMBER` |
| Official numbers | `US_SSN`, `US_ITIN`, `US_EIN`, `US_PASSPORT`, `US_DRIVER_LICENSE`, `UK_NHS`, `UK_NINO`, `MEDICAL_LICENSE`, `NATIONAL_ID` (other countries), `VEHICLE_PLATE` |
| Technical | `IP_ADDRESS`, `MAC_ADDRESS`, `SECRET` (API keys, tokens, private keys, passwords next to their label or in a link) |

**The short list** applies only on a server without the local models, to older plaintext chats (`/prompt` and `/pii/preview` without `privacyMode: "confidential_compute"`) that send no `piiEntities`: cards, bank and wallet numbers, emails, phones, IP addresses, street addresses, receipt numbers, `SECRET`, and the US and UK numbers above. **It hides no names, places, dates, links or other countries' numbers.** In 575 test documents it hid 44% of the values.

**On request:** `ORGANIZATION`, and 20 national formats such as `ES_NIF`, `IT_FISCAL_CODE`, `IN_AADHAAR` and `AU_TFN`. The default covers most of them as `NATIONAL_ID`; name them to get the exact label.

`GET /v1/chat/completions/capabilities` lists all 50. Each has a detector. Any other name is refused with `400 UNSUPPORTED_PII_ENTITY`, because a silently ignored name would leave the value visible.

Weekdays, durations, clock times, bare years, "US", "UK" and well-known product names are not hidden. Neither are ages, job titles, amounts of money and illnesses, although the models recognize them: an answer needs them, and they rarely identify somebody alone.

## Measured accuracy

**Follow-up measurements, 23 December 2026 UTC.** Each set was written independently and scored with both local models before the developers saw the results.

| Backend revision | Fully hidden values | Prompts with a visible part | Clean prompts changed |
| --- | --- | --- | --- |
| `ac0227a` | 389 of 395 (98.5%) | 5 of 170 | 10 of 80 |
| `c5057c0` | 146 of 149 (98.0%) | 3 of 70 | 4 of 30 |

The sets contain different prompts, so the percentages do not measure improvement between versions. The second run missed two seat assignments and a Bengali PIN. A subsequent change added Bengali PIN and one-time code labels. That change has regression tests but no new independent score. A clean prompt counts as changed even if only one word was hidden. Always review the preview before sending.

**Original audit measurements.** The first unseen set below was scored at `61d3493` before later rules were developed using its misses. It contains 250 synthetic prompts in 23 languages and mixtures of languages. The prompts of the first three sets are short and informal: often in lower case, with single first names, towns, code, tables, forms and chat logs. A value counts as hidden only if none of its letters and digits is left.

| Test set | Detector | Values hidden | Prompts with a visible part | Clean prompts changed |
| --- | --- | --- | --- | --- |
| **Unseen set** | Rules and local models | **382 of 395 (96.7%)** | 11 of 170 (6.5%) | 8 of 80 (10.0%) |
| **Unseen set** | Rules and the English model | 278 of 395 (70.4%) | 83 of 170 (48.8%) | 12 of 80 (15.0%) |
| First hand-written set | Rules and local models | 580 of 584 (99.3%) | 4 of 286 (1.4%) | 7 of 125 (5.6%) |
| Second hand-written set | Rules and local models | 305 of 311 (98.1%) | 6 of 141 (4.3%) | 5 of 79 (6.3%) |
| First hand-written set | Rules and the English model | 468 of 584 (80.1%) | 87 of 286 (30.4%) | 9 of 125 (7.2%) |
| Second hand-written set | Rules and the English model | 216 of 311 (69.5%) | 68 of 141 (48.2%) | 6 of 79 (7.6%) |
| Passwords and codes in sentences | Rules and local models | 55 of 55 | 0 of 53 | 3 of 40 (7.5%) |
| Tidier, generated prompts in 15 languages | Rules and local models | 765 of 768 (99.6%) | 3 of 378 (0.8%) | 14 of 123 (11.4%) |
| Tidier, generated prompts in 15 languages | Rules and the English model | 719 of 768 (93.6%) | 44 of 378 (11.6%) | 6 of 123 (4.9%) |

- **In the unseen set,** every email, phone number, card, bank account, national, tax and health number, password, API key, user name and postcode was hidden, and 124 of 127 names. 13 values stayed visible, some only in part: 3 of 5 staff numbers, 3 of 34 dates, 3 names, and one town, order number, PIN and address each. English and the other languages do equally well: 155 of 159 and 227 of 236 values.
- **The two older hand-written sets flatter the result.** The models and their threshold were chosen on them, and a few rules were added after their misses were read: file numbers, logins in addresses, phone numbers in words. Before those rules, the same models hid 98.1% and 97.1% of the values, and 96.4% of the passwords and codes.
- **How the models were chosen.** On the same prompts and with the same rules, the 4-bit Nym model that this project offered before hid 94.5% to 96.0% of the values, depending on its threshold, and changed more clean prompts. Each of the two models alone hid 92% to 97%. Together they miss least, because different teams made them from different texts.
- **Too much is hidden as well.** Something was changed in 84 of 200 (3.2% of the characters) passages from English articles and business texts and in 32 of 206 (1.0% of the characters) pieces of source code: mostly calendar dates, countries, and product names that look like people. Prompts about public people and places are changed in 22 of 30 cases.
- **Limits of these figures.** The prompts are made up. The figures compare detectors. They do not promise a rate for your text.

**Cost.** Measured on two processors of GitHub's free runners, AMD EPYC 9V74 (first figure) and 7763 (second), two threads. An enclave's processor will need other times; `scripts/nitro/check_detector.py` prints them for a built image.

| | Rules and local models | Rules and the English model |
| --- | --- | --- |
| Processor time for one short prompt, on average | 70 to 150 ms | 5 ms |
| Processor time for 1,000 new characters | 0.5 to 1.2 s | 0.02 to 0.03 s |
| Memory of one worker after its start | 1.4 GB | 0.5 GB |

Only new text costs time. In a conversation, each worker reuses what it has read before for the same account.

## Often missed

With the local models:

- the second half of an unusual name in lower case, or a name that is also an ordinary word
- staff numbers and other codes of a single organization, and dates without a year
- codes and numbers of an unusual shape without a label. The rules ignore a bare number of up to five digits on purpose
- names inside file names and identifiers (`Ann_Lee_tax.pdf`)
- a private key whose end is missing, inside a JSON document that writes line breaks as `\n`
- details that identify someone only through their meaning, such as a job title at a named company

On a server without the models also:

- a single first name or a city in a language other than English, without a title, greeting or label next to it ("Thomas hat angerufen", "J'habite à Lyon")
- many English names and towns in lower case

A later mention of a person can get a label of its own: "John Smith" and "Smith" become `<PERSON_1>` and `<PERSON_2>`. The model then cannot tell that both are the same person.

## Names that stay visible

Hiding "Taylor Swift" in "What are the best Taylor Swift songs?" protects nobody and leaves no question. [public_names.txt](../public_names.txt) lists names that the detectors may leave alone: people known in many countries, their works, characters, bands, shops and brands.

- **Only names that hardly any private person has.** Wikidata counts 102 people called Thomas Müller, so that name is hidden although one of them is famous. A single word is on the list only if it is no first name.
- **Not where the text says whose name it is.** After "My name is", "Dear", "Patient:" or "my boss", and beside an email address with the same name, a listed name is hidden like any other. So is "Maria Schiller", although "Schiller" alone is the poet.
- **Only for names.** A password "Einstein" is still a password.
- **Everywhere** that text is searched: messages, tables, pictures and PDF pages.

The first part of the file is written by hand, and `python scripts/dev/public_names.py` writes the second one from Wikidata. Run it again when new names matter. In 188 everyday questions about famous people, books and shops in eleven languages, the detectors hide something in 73 without the list and in 3 with it. Of 500 private details in 287 other messages in 24 languages, 487 are hidden (2026-12-30). The 13 others are first names in lower case.

On `/prompt` and `/pii/preview`, the client can also name texts without anything to hide, in the field `visible`. A detected value that stands in one of them as a whole word stays visible. Two things belong there: **what the model wrote itself** earlier in the chat, with its labels (after three restaurants with their addresses, "the second one" must still mean something), and **values that the user decided to show**. A value that `chatPiiParameters` names stays hidden all the same. The preview shows the result, and its digest covers it.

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
- **Size limit:** all tables of a request together may hold `PII_CSV_MAX_CHARS` characters, 25,000 by default and 200,000 on a server without the local models. Whole rows beyond it are left out. The preview then contains `sentRowCount` next to `rowCount`, and the model is told how many rows it got. `/v1/pii/redact` returns the table itself, so it answers `413 CSV_TOO_LARGE` instead of a part of it.
- **Time limit:** all tables of a request together get `PII_CSV_TIMEOUT_S`, 30 seconds by default, and each part of a table also has the limit of a text. Longer gets `503 PII_REDACTION_TIMEOUT`. Without the models, 200,000 characters take about 7 CPU seconds.

## JSON documents

With `piiConfig.jsonMode.enabled: true`, or `PII_JSON_MODE=1` on the server, a prompt that is a JSON document keeps its structure. Strings, numbers and keys are searched, each value together with its key, so `{"ssn": 219099999}` is recognized.

Values become plain labels such as `[NAME]`, `[EMAIL]` or `[PII]`, which cannot be put back into the answer. A number that is hidden becomes a string. Prompts that are not valid JSON go through the ordinary text path. The `model` engine ignores this mode.

## Time limits, memory and reuse

- **Long texts are read in overlapping parts** of up to 4,000 characters, so time and memory grow with the length and not with its square. Private keys, tokens and links can be longer than two parts overlap. Their rules read the whole text.
- **The time limit stops the work, too.** After `PII_TEXT_REDACTION_TIMEOUT_MS` (30 seconds, 8 without the local models) the request fails with `503 PII_REDACTION_TIMEOUT` and its thread is free for others.
- **Results are reused within one account, until an hour after their last use.** A preview, its send and every later turn hold the same text. Each worker keeps the results of its last 2,000 parts, 8,192 windows of the local models and 500 pictures or PDF pages: positions and types under a digest with a random key, never text or pictures. A request that timed out continues where the last one stopped. Accounts never share results, because a faster answer would tell one of them what another one sent. MPP and MCP requests reuse nothing.
- **No cache keeps what people type.** spaCy, the regular expressions and the models' tokenizer would otherwise hold names, addresses and passwords until the worker restarts. Freed memory is not wiped.
- **Each worker works on two pictures and two PDFs at a time** and runs one inference of the local models at a time. The others wait.

## Recommended production settings

These are starting points. No enclave was measured: repeat the figures above on the real image and processor.

| Setting | Recommendation |
| --- | --- |
| Detector | Rules and local models. An enclave release has them, and does not start without them. On a server of your own, run `python pii_model_files.py` once |
| Gunicorn | 2 workers with 32 threads, as `Dockerfile.nitro` starts them. Each worker loads its own models and keeps its own results, so more workers need more memory and reuse less |
| Enclave memory | 1.4 GB for each worker, up to 0.6 GB for each picture or PDF page that is being read at the moment (at most eight with two workers), plus the unpacked image. The default of `ENCLAVE_MEMORY_MIB`, 10,240 MiB, has room for all of this |
| `PII_TEXT_REDACTION_TIMEOUT_MS`, `PII_CSV_TIMEOUT_S` | Leave unset. Raise them if `503 PII_REDACTION_TIMEOUT` appears for ordinary chats. The web app waits 45 seconds |
| `PROMPT_FETCH_WORKERS` | As many as the threads of a worker. The image sets 32 |
| Health check | `GET /health/presidio` must answer 200 and say `"textDetector": "rules-and-local-models"`. It answers 503 with `"textRedaction": false` when the detector cannot run |

## The local text models

| Model | Size here | License |
| --- | --- | --- |
| [Horizon-Labs/pii-redactor-base](https://huggingface.co/Horizon-Labs/pii-redactor-base), converted to 8 bits | 313 MB | Apache-2.0 |
| [bardsai/eu-pii-anonimization-multilang-v3](https://huggingface.co/bardsai/eu-pii-anonimization-multilang-v3), in 8 bits as published | 309 MB | Apache-2.0 |

Both came out of mmBERT, know more than 20 languages well and run on the processor. `pii_model_files.py` names the exact revision and SHA-256 of every file. What they were trained on is in [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md). ONNX Runtime, the library that runs them, would tell Microsoft how often and how long they work. `pii_local_model.py` switches that off.

```bash
python pii_model_files.py    # about 1 GB of downloads and 2 GB of memory, once
```

The files land in `pii-models/`, and the server uses them from its next start. `PII_LOCAL_MODEL` names another directory, or says `off`.

- **How they decide.** Each model gives every piece of a word a chance to be nothing personal. It stays visible only if the average of both is at least 85%. A hit always covers the whole word.
- **What they read:** prompts, earlier messages, tables, JSON documents, and the text of pictures and PDF pages.
- **What they never do:** go online, or run code from the model files. An altered or missing file stops every request, and an enclave does not start.
- **Types:** the models follow `piiEntities` like the rules do. They do not hide a bare number of up to five digits unless another hidden value stands beside it: "15% of 86400" is no address.
- **Long text** is read in windows of 254 pieces that end at a line break or overlap. A text that cannot be read within the time limit is refused; the next attempt continues where it stopped.
- **Newer releases:** change the revision and the digests in `pii_model_files.py`, then measure again on prompts that nobody used for the choice.

### Nym FT4 Q4

Set `PII_LOCAL_MODEL` to the absolute path of a directory named `nym-ft4-q4` to use the fine-tuned Nym checkpoint in place of Horizon and Bards. Supply `model_q4.onnx`, `model_q4.onnx_data` and `tokenizer.json` together, outside the repository. The weights are distributed separately. The loader checks all three SHA-256 digests in `pii_local_model.py` before inference and refuses missing or modified files. Mount the directory read-only in containers.

Nym runs on CPU alongside the structured rules. The full default entity set includes its additional predictions, such as ages and medical conditions, under `<PII_1>` and similar labels. Narrower entity selections only get matching product types. Nym uses calibrated class scores and can hide short numbers on their own. Run `python scripts/nitro/check_detector.py` with the same environment to test the checkpoint locally.

## GLiNER, an optional engine

A second engine reads text with a GLiNER model of the operator's choice and a list of more than 1,000 labels (`pii_model_redaction.py`). It is off by default and needs `requirements-pii-model.txt` (`gliner`, `torch`). It was not part of the measurements above, so evaluate your checkpoint before you use it.

```bash
PII_TEXT_REDACTION_ENGINE=model
PII_MODEL_NAME=/opt/models/approved-gliner
PII_MODEL_SHA256='<approved-directory-digest>'
```

One request can also ask for it, with `{"piiConfig": {"text": {"engine": "model", "scoreThreshold": 0.5}}}`. `piiEntities` then narrows the label set and may hold any label, unless the request has pictures or PDFs: those always use the rules and their types. It cannot be combined with the local text models: set `PII_LOCAL_MODEL=off`.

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
python -m pytest tests/test_pii_redaction.py tests/test_pii_restoration.py tests/test_csv_redaction.py tests/test_pii_local_model.py
python -m pytest tests/test_redaction_requests.py tests/test_redaction_efficiency.py tests/test_redaction_cannot_be_switched_off.py
```

With the chat repository checked out next to this one, a harness evaluates 36 synthetic documents in six languages offline:

```sh
.venv/bin/python -B ../pryv-chat-ui/tests/local/pii-assurance.py --require-no-leaks
```

It exits with an error if a labelled value stays visible. With the default detector it does so at present, because 3 of the 36 documents still show something. With `--nym <directory>` it passes. Omit the flag for a report only. A pass cannot establish that other documents are safe.
