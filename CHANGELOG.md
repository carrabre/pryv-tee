# Changelog

## Unreleased: December 2026

This round follows an internal review of security, accuracy, billing and documentation. Many entries correct faults, not only add features. Clients and server have to be released together: see "What you have to change".

### What you have to change

**Clients**

- Chat and history writes, branch, pin, unpin, activation, account keys, storage epochs and the `/v2` deletions also sign the request body. Pin and unpin have actions of their own (`chat_history_pin`, `chat_history_unpin`).
- The signed text must match one of the documented forms exactly. Nonces hold only letters, digits and `-`.
- API keys work on `/v1/*` only.
- Encrypted prompts need the digest and the receipt of their preview.
- Unknown names in `piiEntities` and thresholds outside 0 to 1 are refused, because they would leave values visible.
- Storage trouble is `503`, not an empty chat, a `404` or a success. `429` and `503` ask for a retry.
- `DELETE /account` returns `remaining`: deleting an account does not cancel a subscription.
- A second subscription is refused with `409 ALREADY_SUBSCRIBED`.

**Operators**

- Run `python pii_model_files.py` once on a server of your own: it downloads the two [text models](docs/TEXT_PII_REDACTION_README.md#the-local-text-models), about 1 GB, and the models that read pictures, 105 MB. The server does not start without the latter. An enclave image already contains all of them.
- `SKIP_TESSERACT_CHECK` is now `SKIP_PICTURE_CHECK`, and `GET /health/presidio` reports `pictureModels` instead of `tesseract`.
- An enclave needs 10 GB of memory (`ENCLAVE_MEMORY_MIB`, before 8 GB) and starts two workers with 32 threads each. Each worker takes about 1.4 GB, and the Nitro CLI starts no enclave with less than four times the size of its image, which has about 2.3 GB.
- The release builder needs AWS's newer kernel for enclaves, Linux 6.6.79 ([where to get it](docs/NITRO_DEPLOYMENT.md#the-enclaves-kernel)), and takes no other. Before, an enclave ran the Linux 4.14.256 of January 2022 that comes with the Nitro CLI.
- The release builder needs the web app's address and origins, and Apple's root certificates if Apple purchases are on. `deploy.sh` refuses key policies that others may replace.
- Outgoing connections use TLS 1.3. `PRYV_OUTBOUND_MIN_TLS_VERSION=TLSv1.2` allows an old server, but never in a strict release.
- A strict release needs hybrid key exchange from every server except Pinata's API, which does not have it yet and never carries contents ([details](docs/NITRO_DEPLOYMENT.md#pinatas-api)). Replace the storage token regularly. Run `scripts/pqtls/check_dependencies.py` before each release: it finds servers that a strict release could not reach.
- The parent's HAProxy limits every address to 32 open connections. List the addresses of servers that speak for many users.
- The release policy is signed only if every added and removed release is named.
- Release the MCP sidecar and the payment gateway together with the backend: they sign more than before.
- Customers whose Apple subscription has ended lose access with this version. Tell them before you release it.

### Redaction

- Names that the whole world knows stay visible, so that "What are the best Taylor Swift songs?" keeps its meaning, unless the text says that somebody in it has the name. A client can also name the model's own earlier words and values that the user decided to show. ["Names that stay visible"](docs/TEXT_PII_REDACTION_README.md#names-that-stay-visible).
- Two small multilingual models read every text next to the rules, on this server and without network. The reports that their library, ONNX Runtime, sends to Microsoft are switched off. In 250 prompts that nobody had seen before, 97 of 100 private values are hidden, and 70 without the models. Earlier versions hid about 66 in a comparable test. [Figures and their limits](docs/TEXT_PII_REDACTION_README.md#measured-accuracy), [what is still missed](docs/TEXT_PII_REDACTION_README.md#often-missed).
- New default types: `SECRET`, `USERNAME`, `NATIONAL_ID`, `VEHICLE_PLATE` and `MAC_ADDRESS`. Every advertised type has a detector.
- Tables reach every provider in full, up to `PII_CSV_MAX_CHARS`, and are read column by column.
- Pictures and PDF pages have a new reader, PP-OCR instead of Tesseract. It reads the Latin alphabets with their accents, Chinese, Japanese, Cyrillic, Greek, Arabic, Devanagari, Thai, Korean, Tamil and Telugu, and handwriting better. **What it cannot read for certain is covered.** On 202 real photographs 13% of the printed words pass without being read or covered, before 51%. On 37 new pages in 12 languages with other scripts all 234 private values are hidden, before 59%. [Figures and cost](docs/IMAGE_PII_REDACTION_README.md#measured-accuracy).
- Pictures and PDF pages are searched with the two local text models as well.
- Pictures: sideways, skewed, small and faint text is read or covered, faces are filled with one colour, and QR codes and barcodes are covered. PDF form answers are kept and redacted. New limits for pixels and time.
- Links that redaction hides are no longer given to Gemini, and private values are not put back into link or picture addresses of an answer.
- If redaction cannot run, the request fails, now also for JSON documents.
- Titles and summaries ask no model any more, and video frames go only to the provider that the user chose.
- Long conversations cost far less time and memory, and one user's long text no longer delays others. Text that people typed does not stay in the detector's caches.
- The optional Nym model is gone. A server that still sets `PII_NYM_DIRECTORY` refuses to work and says why.

### Accounts, storage and deletion

- New: sign-in with Clerk for the mobile app, account keys with a recovery key, storage epochs, paged exports, and the attested sealed channel for previews and prompts.
- Every signed request counts once across all worker processes.
- Deleting a chat or an account also deletes prompt records, drafts and API keys. A prompt or payment message that is still under way cannot bring data back. `scripts/ops/clean_prompt_jobs.py` finds answers that earlier versions kept.
- A revoked API key stays revoked, in every worker.
- A failed read is never taken for "nothing there", so it cannot overwrite a chat, a balance or a profile.
- Payment records and logs no longer name wallets or addresses.

### Models

- GPT models that ChatGPT has dropped: GPT-5.6 Sol and Terra, GPT-5.5, GPT-5.1, GPT-4.1 and GPT-4o. OpenAI's API still has them ([until when](docs/SUPPORTED_MODELS.md#models)). `PRYV_FREE_OLDER_ANSWERS` gives accounts without a plan some answers from them.
- New: Claude Opus 5.6 and Sonnet 5.6, Gemini Helium and Gemini 3.5 Flash-Lite. Prices and levels are compared with the providers' own pages, and a test pins them.
- Levels are those the provider has: `max` for all OpenAI models, `minimal` for Gemini Helium and Flash-Lite. `none` is no longer listed, because most models then think at `medium` or `high`. It is still accepted.
- [Older ids](docs/SUPPORTED_MODELS.md#older-ids) no longer lead to more expensive models: `gpt-5.4` becomes GPT-6.2 Sol, and older Gemini ids Helium or Flash-Lite.
- Google and xAI are told not to keep prompts, answers and reasoning for later use. [What each provider still keeps](docs/SUPPORTED_MODELS.md#what-each-provider-keeps) is documented.
- Grok gets pictures and PDF pages in the form that its API documents. A Claude answer has room for the thinking before it, a refusal is an error instead of an empty answer, and Gemini may think for longer than a minute.

### Billing

- Earlier messages of a chat that OpenAI has read before count with its lower price for cached input.
- An enclave counts the tokens of OpenAI and xAI models with OpenAI's own table, which is now part of its image. It could only estimate them before, because it cannot reach the server that publishes the table.
- Long requests count at the provider's higher price: Claude Haiku 5.5 above 100,000 tokens and Grok from 200,000.
- Balances, monthly use and purchases stay exact when many requests, workers or repeated payment events arrive at once.
- A call without an answer costs nothing. When credits run out, the answer ends and what was paid for is delivered.
- MCP and video count towards the monthly cap. The sandbox never asks a real model.
- `/v1/chat/completions` reports estimated token `usage`, accepts `reasoning_effort` and `stream_options.include_usage`, restores values in streams, and answers `502 upstream_error` when a provider fails.
- An Apple subscription ends when Apple says so, and an event about another subscription cannot take a running plan away.

### MCP and payment gateway

- The approval page names who receives the access, and subscribers can end it at `/oauth/connections`. Codes and sessions are stored as hashes.
- The payment gateway says why it does not start. It is [not ready for real payments](docs/MPP_README.md#not-ready-for-real-payments).
- The enclave deployment runs neither.

### Enclave

- An enclave that is built by the guide starts, serves the web app and verifies Apple purchases. One test follows the guide with stand-ins. Another one builds the real image, deploys it and starts it with AWS's kernel in an emulator. It has not been run on real Nitro hardware.
- The enclave can fetch its secrets. AWS's `kmstool_enclave_cli` works only as root, and the bootstrap had already given that up, so no enclave of this version could have started on Nitro hardware.
- The release builder also works for a user other than root. Before, the image could open no picture or PDF then, and the builder's own check stopped the release.
- `deploy.sh` stops before it uploads anything if the enclave would get less memory than the Nitro CLI demands.
- An enclave asks only for the servers that it needs ([the list](docs/NITRO_DEPLOYMENT.md#outgoing-connections)). Before, a library could reach every public server, and one of them tried.
- A strict release refuses TLS 1.2 in both directions. A stopped enclave is started again, and answers may stream for longer than five minutes.
- Python packages come from a lock file with hashes. Debian packages are still chosen on the day of the build.
- Slow, huge and oddly shaped requests are cut before they can hold memory or threads.
- Pictures and PDFs are opened and read by processes of their own (`media_decoder.py` and `picture_reader.py`), each as a separate user in the sandbox that ExifTool and FFmpeg already had. A crafted file that takes one of them over no longer reaches keys, memory, network or other requests. CI builds the image and tries. An image of your own needs the users and `NITRO_MEDIA_GROUP` of `Dockerfile.nitro` instead of `NITRO_MEDIA_USER`.
- That sandbox allows only the system calls that the parsers need, about 80. Before, it refused seven and allowed all others.
- Videos are read only in the usual formats. Before, a "video" could be a playlist that made ffmpeg open other files in the sandbox, or use one of its rare decoders.
- `GET /health/presidio` says as `mediaIsolated` whether that sandbox is in place.
- Several pictures or PDFs at once no longer block each other. Before, four at the same moment were mostly refused after 45 seconds, on four processors.
- `GET /health/presidio` answers `503` when text redaction cannot run.

### Documentation

- New: a reference of all routes with their signatures, limits and errors; one table of all settings, compared with the code; runnable examples.
- Shorter guides. Requests that the server refuses, tests that did not exist and claims that were not true are gone.

### Known limits

- Redaction still misses values, above all small or slanted writing on photographs, and does not cover PDF417, Aztec and Data Matrix codes.
- A customer who pays for two plans at once is shown one of them.
- Charges and monthly use are estimates made from the text, not the provider's own numbers.

## Before: the open-source tree

- Prepared a privacy-preserving initial open-source tree.
- Removed private deployment material, incident notes, personal fixtures, non-redistributable brand assets, and generated artifacts.
- Changed local defaults to loopback-only, placeholder-only configuration.
- Made PII redaction and payment verification fail closed.
- Replaced the strong-copyleft PDF runtime with permissively licensed PDF parsing and rendering dependencies.
- Added public contribution, conduct, security, support, architecture, configuration, and release documentation.
