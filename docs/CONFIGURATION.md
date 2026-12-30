# Configuration

Every environment variable that the code reads, with its default and what happens without it. Never commit an `.env` file, private key, certificate, database or production export.

- [Where settings come from](#where-settings-come-from)
- [Needed in production](#needed-in-production)
- [Start-up and addresses](#start-up-and-addresses)
- [Sign-in](#sign-in)
- [Models and requests](#models-and-requests)
- [Redaction](#redaction)
- [Storage and state](#storage-and-state)
- [Plans, Stripe, Apple and API credits](#plans-stripe-apple-and-api-credits)
- [Prompts, streams and video](#prompts-streams-and-video)
- [Network](#network)
- [MCP sidecar](#mcp-sidecar)
- [Payment gateway](#payment-gateway)
- [Building and deploying an enclave](#building-and-deploying-an-enclave)
- [Set by the enclave itself](#set-by-the-enclave-itself)
- [Development tools](#development-tools)

## Where settings come from

**On your computer.** Copy `.env.example` to `.env`. `flask run` and Docker Compose read that file. Gunicorn started by hand does not: export the settings first (`set -a; source .env; set +a`). Every setting has a default for local use, and features without credentials stay off.

**In the enclave.** Nothing on the parent host can change a setting. The last column of the tables says where the enclave gets it:

| Column says | Meaning |
| --- | --- |
| **settings** | Measured. Put it into the settings file of the release build (`ENCLAVE_SETTINGS_FILE`). It becomes part of the image and its PCRs, and it is public. Without it the default applies |
| **build** | Measured. A variable of the build script itself |
| **secret** | From the encrypted secret bundle. Not measured, so the bundle accepts only the names marked this way |
| **fixed** | Measured. Set by `Dockerfile.nitro` or the start-up code. Leave it alone |
| **refused** | The build or the start of the enclave stops if it is set |
| **no** | Not used by the enclave app |

The builder refuses a setting whose name contains `SECRET`, starts with `NITRO_`, `AWS_`, `LD_`, `PYTHON`, `SSL_` or `OPENSSL_`, or is one of the secrets, and any `*_URL` that is not `https://`. Changing a measured setting gives new PCRs, which you have to approve again. See the [deployment guide](NITRO_DEPLOYMENT.md#3-build-in-isolated-ci).

## Needed in production

With `PRYV_ENV=production` or in an enclave the app does not start without these. Use random values of at least 32 bytes, different ones for every purpose and environment.

| Variable | Purpose | If it changes | Enclave |
| --- | --- | --- | --- |
| `PNT_GATEWAY_HOST` | Pinata gateway of the storage account | | build |
| `STORAGE_BASE_URL` | [A server of your own](../storage/cloudflare/README.md) that speaks Pinata's API, such as `https://pryv-store.example.workers.dev`. Set `PNT_GATEWAY_HOST` to its host name and `PNT_JWT` to its token | Pinata | settings |
| `PNT_JWT` | Access to storage. Locally without it nothing is stored, and routes that need storage answer `503` or find nothing. [Limit what it may do and replace it regularly](NITRO_DEPLOYMENT.md#pinatas-api) | | secret |
| `WALLET_HASH_SALT` | Turns wallet addresses into account ids | Every account loses its data: ids no longer match. Plan a migration | secret |
| `PII_APPROVAL_HMAC_SECRET` | Signs preview receipts and approvals. Locally without it, previews fail | Open previews have to be repeated | secret |
| `API_KEY_INDEX_PEPPER` | Finds API keys by their hash | All API keys stop working | secret |

The enclave also needs `OPENAI_API_KEY`, `XAI_API_KEY`, `CLAUDE_API_KEY`, `GOOGLE_API_KEY`, `STRIPE_WEBHOOK_SECRET` and, unless [Payment Links](STRIPE_BILLING_FRONTEND.md#without-a-stripe-key) sell the plans, `STRIPE_SECRET_KEY` in its bundle, and the settings marked "required" below.

## Start-up and addresses

| Variable | Default | Effect | Enclave |
| --- | --- | --- | --- |
| `PRYV_ENV` | `development` | `production` demands the settings above and forbids the two `SKIP_*_CHECK` | settings |
| `DOMAIN_NAME` | empty | Public host name. Used for links back to the server, and as the name that a sealed request sees | build, required |
| `PUBLIC_WEB_APP_URL` (older: `PRYV_WEB_APP_URL`) | `http://127.0.0.1:8743` | The web app. Pages after a purchase or the billing portal link to it. Ignored unless its origin is also in `PRYV_ALLOWED_REDIRECT_ORIGINS` | settings, required |
| `PRYV_ALLOWED_REDIRECT_ORIGINS` | `http://127.0.0.1:8743` and `http://localhost:8743`, always allowed | Origins that a payment may return to, separated by commas. Exact origins without a path; an entry that is wrong is ignored | settings, required |
| `PRYV_ALLOWED_CORS_ORIGINS` | local origins on ports 8743, 8473 and 1147, always allowed | Origins whose pages may call the server from a browser | settings, required |
| `PUBLIC_API_BASE_URL` (older: `PRYV_API_BASE_URL`) | `https://` and `DOMAIN_NAME` | Address of this server in links after a purchase | settings |
| `LOG_LEVEL` | `WARNING` | Least severe message of a library that is printed. Never below `WARNING`: those lines hold request addresses with signed download links, and at `DEBUG` prompts and detected values. The app itself logs nothing | settings |
| `FLASK_DEBUG` | `0` | `1` shows errors with source code in the browser. Only on your own computer | settings. Leave it out |
| `SKIP_PICTURE_CHECK`, `SKIP_FFMPEG_CHECK` | `0` | `1` starts without the picture models, or tries video without FFmpeg. In production the app does not start with the first, and refuses video with the second | settings. Leave them out |
| `PORT`, `BIND_ADDRESS` | `5000`, `127.0.0.1` | Host port and address that Docker Compose publishes. Flask and Gunicorn ignore them: use `--host` and `--port` | no |

## Sign-in

| Variable | Default | Effect | Enclave |
| --- | --- | --- | --- |
| `CLERK_ISSUER`, `CLERK_JWT_PUBLIC_KEY` | empty | Address of the Clerk instance and its public key (PEM, in double quotes, with `\n` for line breaks). Needed for sign-in in Pryv's mobile app. Without them only wallet signatures work. If Clerk's key is replaced, mobile sign-in stops until a release with the new key is approved | settings |
| `RPC_URL` | empty | Ethereum RPC server for contract wallets (EIP-1271). Without it only ordinary wallets can sign in. Whoever controls it can sign in as any user, so [choose one that you trust with every account](SEALED_INFERENCE.md#measured-configuration) | settings |

## Models and requests

| Variable | Default | Effect | Enclave |
| --- | --- | --- | --- |
| `PRYV_CLOSED_PROVIDERS` | empty | Takes the models of these providers out of the catalogue, separated by commas: `openai`, `anthropic`, `google`, `xai`. For an account without credit, or on terms that let the provider keep prompts. `openai` must stay open, because the default model is one of its own | settings |
| `OPENAI_API_KEY`, `CLAUDE_API_KEY`, `GOOGLE_API_KEY`, `XAI_API_KEY` | empty | Without a key the models of that provider fail. The others work | secret |
| `PRYV_REQUIRE_VERIFIED_INFERENCE` | `false` | Any other value: previews and prompts only through the [attested channel](SEALED_INFERENCE.md#enforcement) | build |
| `PRYV_REQUIRE_PREVIEW` | `false` | Any other value: older chats, the public API, MPP and MCP also need a reviewed preview. Previews of the public API cost money, and older encrypted clients have to be updated first | build |
| `SYSTEM_PROMPT` | a few sentences about labels | Replaces the instructions that tell models to keep the labels. The date is always added, and without search a sentence that nothing can be looked up | settings |
| `MAX_CONTEXT_LENGTH` | `1000000` | Characters of earlier messages that a request may carry | settings |
| `CONTEXT_TOKEN_BUDGET` | `240000` | Tokens of earlier messages that are sent on. Of a longer history only the end is sent, without a message | settings |
| `MAX_IMAGES_PER_REQUEST` | `5` | Pictures of one request | settings |
| `MODEL_PROXY_REQUIRED` (older: `AGENT_MODEL_PROXY_REQUIRED`) | on in the enclave, else off | MCP chat and agent calls stop with `503` when no outgoing proxy is set | settings |
| `AGENT_COMMAND_MAX_FILE_CHARS`, `AGENT_COMMAND_MAX_TOTAL_FILE_CHARS` | `24000`, `64000` | Longer files of an MCP agent call are cut, and marked as cut | settings |
| `OPENAI_CONNECT_TIMEOUT_S`, `OPENAI_READ_TIMEOUT_S`, `OPENAI_WRITE_TIMEOUT_S`, `OPENAI_POOL_TIMEOUT_S` | `10`, `600`, `120`, `60` | Time limits of the client for OpenAI and xAI | settings |

## Redaction

The [text](TEXT_PII_REDACTION_README.md), [picture](IMAGE_PII_REDACTION_README.md) and [PDF](PDF_PII_REDACTION_README.md) guides explain what happens at each limit. When one is reached, the request fails and nothing is sent.

| Variable | Default | Effect | Enclave |
| --- | --- | --- | --- |
| `PII_LOCAL_MODEL` | `pii-models/` next to the code if it exists, else `off` | Directory of the [local text models](TEXT_PII_REDACTION_README.md#the-local-text-models), or `off` for the rules and an English model alone. With a named directory that does not hold them, every request fails and an enclave does not start | fixed: `/opt/pii-models`. Settings can only say `off` |
| `PII_TEXT_REDACTION_TIMEOUT_MS` | `30000` with the local models, `8000` without | Time for one text | settings |
| `PII_CSV_MAX_CHARS` | `25000` with the local models, `200000` without | Characters of all tables of a request. Whole rows beyond it are left out and counted | settings |
| `PII_CSV_TIMEOUT_S` | `30` | Time for all tables of a request | settings |
| `PII_IMAGE_TIMEOUT_S` | `45` | Time for reading one picture | settings |
| `PII_PDF_MAX_PAGES` | `20` | Pages of one PDF | settings |
| `PII_PDF_TIMEOUT_S` | `240` | Time for one PDF | settings |
| `PII_PDF_MAX_BYTES` | `36700160` (35 MiB) | Size of one PDF | settings |
| `PII_PDF_REDACTION_DPI` | `144` | Resolution at which pages are drawn, 72 to 300 | settings |
| `PII_PDF_MAX_SCORE_THRESHOLD` | `0.5` | The loosest threshold a request can choose for PDFs | settings |
| `PII_SCORE_THRESHOLD` | `0.35` for pictures and JSON documents, `0.45` for PDFs | Threshold if the request names none. The lower, the stricter | settings |
| `PII_ENTITIES` | empty: the default types | Types for pictures, PDFs and JSON documents if the request names none, separated by commas | settings |
| `PII_JSON_MODE` | `0` | `1`: prompts that are JSON documents keep their structure | settings |
| `PII_TEXT_REDACTION_ENGINE` | `presidio` | `presidio`: the rules, with the local models or the English model. `model`: a GLiNER model of your own | settings |
| `PII_MODEL_NAME`, `PII_MODEL_SHA256` | empty | Directory of the GLiNER model and its approved digest. Without both, the `model` engine fails | settings. The image also needs its files and packages, and `PII_LOCAL_MODEL` must be `off` |
| `PII_MODEL_SCORE_THRESHOLD`, `PII_MODEL_LABEL_BATCH_SIZE`, `PII_MODEL_LABEL_LIMIT` | `0.5`, `1200`, `0` (all) | Tuning of the GLiNER engine | settings |
| `PII_DRAFT_TTL_MS` | `600000` (10 minutes) | How long a preview can be approved. For older chats the draft holds the original values that long | settings |
| `SPACY_MODEL_NAME` | the first of `en_core_web_lg`, `_md` and `_sm` that is installed | English model for names, places and dates where the local models are off. Beside them it finds nationalities, organizations and names in links | fixed: `en_core_web_md` |
| `SPACY_VERIFY_LOAD` | `0` | `1` loads the model at start to check it | settings |
| `PII_STYLE` | `placeholders` | No effect any more. Private text is always blacked out | settings |

## Storage and state

| Variable | Default | Effect | Enclave |
| --- | --- | --- | --- |
| `RATE_LIMIT_DB_PATH` | unset | SQLite file for the limits of API keys, MCP and MPP. Without it each worker counts on its own, so N workers allow N times the limit | fixed |
| `PRYV_WALLET_AUTH_STATE_DIR` | `pryv-wallet-auth` in the temp directory | Used nonces, shared by all workers. If it cannot be written, signed requests get `503` | settings |
| `PRYV_STORAGE_LOCK_DIR` | `pryv-storage-locks` in the temp directory | Locks for writes, shared by all workers of one instance. Several instances for the same users need sticky routing | settings |
| `PII_DRAFT_DB_PATH` | `/tmp/nitro/runtime/pii_drafts.sqlite3` | Previews of older chats that wait for approval | settings |
| `PNT_SANDBOX_STORAGE_ENABLED` | `false` | `true` gives some hosts storage of their own and Stripe's test mode. Purchases there are free, so these hosts answer every prompt with a fixed sentence and never ask a model | refused |
| `PNT_SANDBOX_HOSTS` | `dev.example.com`, `test.example.com`, `api-sandbox.example.com` | Those hosts. Names that start with `api-sandbox.` always count | refused |
| `PNT_ALLOW_CLIENT_SANDBOX_HEADER` | `false` | `true` lets a request choose the sandbox with a header | refused |
| `PNT_SANDBOX_GROUP_PREFIX` | `sandbox_` | Prefix of the sandbox's storage groups | no |
| `CHAT_OVERLAY_TTL_MS` | `1800000` | How long a worker shows an answer that could not be stored yet | settings |
| `MAX_LOG_STRING_LENGTH`, `MAX_LOG_LIST_ITEMS` | `256`, `10` | Length of texts and lists in stored error records | settings |
| `PINATA_ACCOUNT_DIAGNOSTIC_LOGS_ENABLED` | `0` | `1` stores a record of every sign-in and subscription check. For debugging only | settings. Leave it out |
| `SECURE_HTTPX_TRACE_ALL` | `0` | No effect, because the app logs nothing | settings |

## Plans, Stripe, Apple and API credits

| Variable | Default | Effect | Enclave |
| --- | --- | --- | --- |
| `PLAN_MAX_USD_SPENT_BASIC`, `PLAN_MAX_USD_SPENT_PRO` | `0` | What the models may cost in a month under each plan, in USD. `0` blocks every prompt. An answer counts with the tokens that OpenAI or xAI reports, so also with hidden reasoning, files and earlier messages (at OpenAI’s lower price for input it has read before), plus $0.01 per search. For xAI it counts with the cost that xAI reports | build, required |
| `PLAN_MAX_USD_SPENT_FREE` | | Not read by the app: without a plan the limit is always 0. The build still demands a value | build, required |
| `PRYV_FREE_ANSWERS` | `0` | Answers from GPT 6.2 Sol or Grok 4.3 that an account without a plan gets in 30 days: text only, at low effort, without search, after at most 40,000 characters of earlier messages. Each ends when it has cost $0.01 | settings |
| `PRYV_FREE_ANSWERS_A_DAY` | `0` | How many of them all accounts together get a day. Anybody can make new accounts, so this is what limits the cost | settings |
| `PRYV_FREE_ASTRA_ANSWERS` | `0` | Answers from GPT 6.3 Astra that an account without a plan gets in 30 days, with the same rules. Each ends when it has cost $0.05 | settings |
| `PRYV_FREE_ASTRA_ANSWERS_A_DAY` | `0` | How many of those all accounts together get a day | settings |
| `PRYV_FREE_OLDER_ANSWERS` | `0` | Answers from the models that ChatGPT has dropped (GPT 5.6 Sol, 5.1, 4.1 and 4o) that an account without a plan gets in 30 days, with the same rules. Each ends when it has cost $0.04 | settings |
| `PRYV_FREE_OLDER_ANSWERS_A_DAY` | `0` | How many of those all accounts together get a day | settings |
| `PRYV_FREE_LUNA_ANSWERS` | `0` | Answers from GPT 6 Luna that an account without a plan gets every day, with the same rules. Each ends when it has cost $0.002 | settings |
| `PRYV_FREE_LUNA_ANSWERS_A_DAY` | `0` | How many of those all accounts together get a day | settings |
| `STRIPE_SECRET_KEY` | empty | Without it, and without `STRIPE_PAYMENT_LINKS`, prices, checkout, the portal and subscription checks fail | secret |
| `STRIPE_PAYMENT_LINKS` | empty | Sells the plans without a Stripe key, through Payment Links: `{"basic": {"id": "plink_…", "url": "https://…", "unit_amount": 1000}, "pro": {…}}`, with the monthly price in US cents. Ignored when `STRIPE_SECRET_KEY` is set. [How it works](STRIPE_BILLING_FRONTEND.md#without-a-stripe-key) | settings |
| `STRIPE_PORTAL_LOGIN_URL` | empty | Stripe's sign-in page of the customer portal, for plans sold through Payment Links | settings, required with them |
| `STRIPE_WEBHOOK_SECRET` | empty | Without it every Stripe event is refused, so purchases never arrive. Several values, separated by commas, are allowed. Must have the same mode (live or test) as the key | secret |
| `STRIPE_PRICE_ID_BASIC`, `STRIPE_PRICE_ID_PRO` | empty | A plan without a price id is not offered | build, required |
| `STRIPE_PRODUCT_ID_BASIC`, `STRIPE_PRODUCT_ID_PRO` | empty | Kept with the plan. Nothing depends on them today | settings |
| `STRIPE_SANDBOX_SECRET_KEY`, `STRIPE_SANDBOX_WEBHOOK_SECRET` (older: `STRIPE_TEST_SECRET_KEY`, `STRIPE_TEST_WEBHOOK_SECRET`) | empty | The same for sandbox hosts | secret, without use there |
| `STRIPE_SANDBOX_PRICE_ID_BASIC`, `STRIPE_SANDBOX_PRICE_ID_PRO` (older: `STRIPE_TEST_PRICE_ID_BASIC`, `STRIPE_TEST_PRICE_ID_PRO`) | empty | The same for sandbox hosts | settings, without use there |
| `APPLE_IAP_ENABLED` | `false` | `true` accepts Apple purchases, and demands the settings below: with one missing the app does not start | settings |
| `APPLE_BUNDLE_ID`, `APPLE_ISSUER_ID`, `APPLE_KEY_ID`, `APPLE_APP_ID` (older: `APPLE_APP_BUNDLE_ID`, `APPLE_IAP_ISSUER_ID`, `APPLE_IAP_KEY_ID`, `APPLE_APPLE_ID`) | empty | The app and the App Store Connect key | settings |
| `APPLE_IAP_PRIVATE_KEY` or `APPLE_IAP_PRIVATE_KEY_PATH` (older: `APPLE_PRIVATE_KEY_PATH`) | empty | That key itself, or its file | secret: the file `apple_iap_private_key`, or the first name |
| `APPLE_ROOT_CERT_DIR` | `/run/secrets/apple/root_certs` | Directory with [Apple's root certificates](../apple-secrets/README.md) | build: `APPLE_ROOT_CERTS_PATH` |
| `APPLE_ENV_DEFAULT` | `Production` | Environment of a purchase that names none | settings |
| `APPLE_ALLOW_SANDBOX_VERIFY` | unset: refused | `1` accepts Sandbox and TestFlight purchases, but never under the production host name | settings |
| `APPLE_IAP_PRODUCTION_HOST` | `DOMAIN_NAME` | That host name | settings |
| `APPLE_NOTIFICATIONS_PRODUCTION_ENABLED`, `APPLE_NOTIFICATIONS_SANDBOX_ENABLED` | `true` | `false` ignores Apple's notifications of that environment | settings |
| `APPLE_IAP_ENABLE_ONLINE_CHECKS` | `true` | `false` skips the question whether Apple revoked a certificate | settings |
| `APPLE_IAP_NOTIFICATION_SECRET` | empty | No effect any more: Apple signs its notifications | no |
| `API_PRICE_MARGIN_MULTIPLIER` | `1.25` | Price of the public API relative to the provider's price | settings |
| `API_CREDIT_MIN_USD`, `API_CREDIT_MAX_USD` | `1.00`, `1000000.00` | Smallest and largest purchase of credits | settings |
| `API_CREDIT_PACKS_JSON` | empty | Credit packs: `[{"id": "pack_10", "stripe_price_id": "price_...", "credit_microusd": 10000000}]` | settings |
| `API_CREDIT_PRICE_ID_10`, `API_CREDIT_PRICE_ID_50`, `API_CREDIT_PRICE_ID_200` | empty | Stripe prices of the three packs that exist without `API_CREDIT_PACKS_JSON`. A pack without a price is not offered | settings |
| `MAX_API_KEY_RPM`, `MAX_API_KEY_TPM` | `300`, `1000000` | Highest limits that a key can have | settings |
| `API_KEY_BCRYPT_ROUNDS` | `12` | Cost of the second hash of a new key | settings |

Stripe is asked in the format of its API version `2025-02-24.acacia`, whatever the account's default is. Webhook events are read in that format and in the one since `2025-03-31`.

## Prompts, streams and video

The defaults are right for almost everybody.

| Variable | Default | Effect | Enclave |
| --- | --- | --- | --- |
| `PROMPT_JOB_WORKERS`, `PROMPT_FETCH_WORKERS`, `PROMPT_POST_WORKERS` | `8`, `16`, `2` | Threads of a worker process for answers, for redaction and storage reads, and for work after an answer | settings. The image sets `16`, `32`, `4` for its two workers |
| `PROMPT_JOB_MAX_RUNTIME_MS`, `PROMPT_JOB_PERSIST_SLACK_MS` | `420000`, `15000` | Longest time for an answer, and how much of it is kept for saving | settings |
| `PROMPT_JOB_QUEUE_MAXSIZE` | `1024` | Lines that wait for a slow reader before its stream ends | settings |
| `PROMPT_JOB_CANCEL_POLL_MS` | `2000` | How often another worker's cancel request is looked up | settings |
| `PROMPT_JOB_PROGRESS_FLUSH_MS` | `2000` | How often an asynchronous prompt updates its job record | settings |
| `PROMPT_JOB_STORE_OUTPUT_PREVIEW`, `PROMPT_JOB_EXPOSE_OUTPUT_PREVIEW` | `0` | `1` stores the beginning of an answer of older plaintext chats in the job record, and shows it in the job's state | settings. Leave them out |
| `PROMPT_JOB_PERSIST_PARTIAL_ON_ERROR` | `0` | `1` stores what arrived of an answer that failed, in older plaintext chats | settings |
| `PROMPT_STREAM_KEEPALIVE_INTERVAL_MS`, `PROMPT_STREAM_STILL_WORKING_AFTER_MS` | `5000`, `10000` | When a silent stream sends an empty line, and when "still working" | settings |
| `STREAM_MIN_BUFFER_CHARS`, `STREAM_FLUSH_MS`, `STREAM_EAGER_FIRST_CHUNK` | `24`, `40`, `1` | Size and pace of the pieces of an answer | settings |
| `FAST_STREAM_CLOSE_SSE` | `1` | `0` books the last charge of a streamed `/v1` answer before its last event instead of right after it | settings |
| `ASYNC_CHAT_PERSIST` | `1` | `0` does not try again in the background when an answer of an older plaintext chat could not be stored | settings |
| `FAST_STREAM_CLOSE` | `1` | No effect any more | no |
| `VIDEO_MAX_MB` | `100` | Size of a video. It also sets the largest request: 5 MiB more | settings |
| `VIDEO_MIN_FRAMES`, `VIDEO_MAX_FRAMES`, `VIDEO_MAX_FRAMES_HARD_CAP`, `VIDEO_SECONDS_PER_FRAME` | `10`, `24`, `30`, `3` | How many frames are taken | settings |
| `VIDEO_FRAME_WIDTH`, `VIDEO_FRAME_QUALITY`, `VIDEO_FRAME_MAX_BYTES`, `VIDEO_FRAME_CHUNK_SIZE` | `640`, `6`, `1500000`, `5` | Size of a frame after redaction, and frames per model call | settings |

## Network

| Variable | Default | Effect | Enclave |
| --- | --- | --- | --- |
| `PRYV_OUTBOUND_MIN_TLS_VERSION` | `TLSv1.3` | `TLSv1.2` allows an old server for the model, storage and Stripe clients. Has no effect in a strict release, which never uses TLS 1.2 | settings |
| `PRYV_CLASSICAL_TLS_HOSTS` | `api.pinata.cloud` | Strict release only: hosts that may fall back to classical key exchange, separated by commas. An empty value exempts none. Only `api.pinata.cloud` and `api.stripe.com` are accepted. See [Pinata's API](NITRO_DEPLOYMENT.md#pinatas-api) | settings |
| `HTTPS_PROXY`, `HTTP_PROXY` (also in lower case), `NO_PROXY` | unset | Proxy for outgoing connections | fixed: the parent's proxy |
| `OPENSSL_CONF` | the system's | OpenSSL profile. The Docker image sets the one that prefers hybrid key exchange | fixed by `NITRO_TLS_PROFILE` |
| `TIKTOKEN_CACHE_DIR` (or `DATA_GYM_CACHE_DIR`) | the temp directory | Where the tokenizer tables of OpenAI models are kept. They are downloaded on first use. The enclave image contains the one that current models need | fixed: `/opt/tiktoken` |
| `TIKTOKEN_OFFLINE` | unset | `1` never downloads them. Token counts are then estimates, unless the tables are already in `TIKTOKEN_CACHE_DIR`. A strict release never downloads them either, because their server has no hybrid key exchange | settings |
| `VSOCK_SOCKET_TIMEOUT_S`, `VSOCK_CONNECT_TIMEOUT_S` | `660`, `15` | Forwarder between parent and enclave: closes a connection after this many seconds without a byte in either direction, or gives up connecting | settings |

`HF_HUB_OFFLINE` and `TRANSFORMERS_OFFLINE` are set to `1` by the GLiNER engine, so that it never goes online.

## MCP sidecar

Only for the [MCP sidecar](MCP_REMOTE_SIDECAR.md), which the enclave deployment does not run. The backend reads the first four rows.

| Variable | Default | Effect | Enclave |
| --- | --- | --- | --- |
| `MCP_INTERNAL_SHARED_SECRET` | empty | Signs the calls between sidecar and backend. Without it `/internal/mcp/*` answers `500` | secret, optional |
| `MCP_INTERNAL_MAX_SKEW_MS` | `300000` | How old such a call may be. At most five minutes | settings |
| `MCP_DEFAULT_RPM`, `MCP_DEFAULT_TPM` | the `MPP_*` values below, else `60` and `100000` | Requests and tokens per minute of one user | settings |
| `PARENT_PROXY_PORT` | `5000` | Local port on which sidecar and gateway reach the backend | no |
| `MCP_HOST`, `MCP_PORT` | `127.0.0.1`, `3002` | Where the sidecar listens | no |
| `MCP_DOMAIN_NAME`, `MCP_PUBLIC_BASE_URL`, `MCP_ISSUER_URL`, `MCP_RESOURCE_SERVER_URL` | derived from `DOMAIN_NAME`; locally `http://127.0.0.1:3002` | Public addresses of the sidecar | no |
| `MCP_WEB_APP_BASE_URL` | `http://127.0.0.1:8743` | The web app that signs the user in | no |
| `PRYV_AUTH_SHARED_SECRET` (or `AUTH_SECRET`, `NEXTAUTH_SECRET`) | empty | Checks the web app's sign-in cookie. Without it only the fallback below can sign anybody in | no |
| `MCP_ENABLE_WALLET_LOGIN_FALLBACK` | `false` | `true` lets people sign in with a wallet on the sidecar itself | no |
| `MCP_SQLITE_PATH` | `/tmp/pryv-mcp.db` | Registrations, approvals and hashes of tokens. Use a lasting private file | no |
| `MCP_JWT_PRIVATE_KEY_PEM` or `MCP_JWT_PRIVATE_KEY_PATH` | `/var/lib/pryv/mcp/es256-private-key.pem` | Key for access tokens. The file is created on first start | no |
| `MCP_COOKIE_SECRET` | derived from that key | Signs the browser session | no |
| `MCP_COOKIE_NAME`, `MCP_COOKIE_SECURE` | `pryv_mcp_session`, `true` | Its cookie. `false` only for local HTTP | no |
| `MCP_ACCESS_TOKEN_TTL_SEC`, `MCP_REFRESH_TOKEN_TTL_SEC`, `MCP_AUTH_REQUEST_TTL_SEC`, `MCP_BROWSER_SESSION_TTL_SEC` | `900`, `2592000`, `600`, `86400` | Lifetimes in seconds | no |
| `MCP_REQUIRED_SCOPE` | `pryv:mcp` | Scope that a token must have | no |
| `MCP_SERVICE_DOCUMENTATION_URL`, `MCP_SUBSCRIPTION_URL` | empty | Links shown to clients and users | no |

## Payment gateway

Only for the [payment gateway](MPP_README.md), which is not ready for real payments and which the enclave deployment does not run. The backend reads the first three rows.

| Variable | Default | Effect | Enclave |
| --- | --- | --- | --- |
| `MPP_INTERNAL_SHARED_SECRET` | empty | Signs the calls between gateway and backend. Without it `/internal/mpp/*` answers `500`, and the gateway does not start | secret, optional |
| `MPP_INTERNAL_MAX_SKEW_MS` | `300000` | How old such a call may be. At most five minutes | settings |
| `MPP_DEFAULT_RPM`, `MPP_DEFAULT_TPM` | `60`, `100000` | Requests and tokens per minute of one payer | settings |
| `MPP_SECRET_KEY`, `MPP_STRIPE_NETWORK_ID` | empty | Without them, or without `STRIPE_SECRET_KEY`, the gateway does not start | no |
| `MPP_GATEWAY_PORT`, `MPP_REALM`, `MPP_BODY_LIMIT` | `3001`, `localhost`, `10mb` | Port, name in payment requests, largest body | no |
| `MPP_SQLITE_PATH` | `/var/lib/pryv/mpp/mpp.db` | Its database, with the wallets of payers | no |
| `MPP_INTERNAL_FETCH_TIMEOUT_MS`, `MPP_SETTLEMENT_INTERVAL_MS` | `45000`, `30000` | Time limit for the backend, and pace of settlements | no |
| `PRYV_TLS_MODE` | `prefer` | `require` refuses servers without hybrid key exchange, and needs Node 24. Both use TLS 1.3 only | no |
| `NODE_TLS_REJECT_UNAUTHORIZED` | unset | With `0` the gateway does not start: certificates are always checked | no |
| `MPP_TEMPO_RECIPIENT`, `MPP_TEMPO_CURRENCY`, `MPP_TEMPO_SETTLER_PRIVATE_KEY` | empty | With one of them set the gateway does not start: Tempo payments are switched off | no |
| `MPP_TEMPO_RPC_URL`, `MPP_TEMPO_SUGGESTED_DEPOSIT`, `MPP_TEMPO_SUGGESTED_DEPOSIT_MICROUSD` | empty, `0.01`, `10000` | Belong to Tempo payments, so they have no effect | no |

## Building and deploying an enclave

The [deployment guide](NITRO_DEPLOYMENT.md) shows them in use. They are read on the isolated builder and by the operator, not by the app.

**Build** (`scripts/nitro/build_release_artifacts.sh`). Without a default, the script stops if the value is missing.

| Variable | Default | Effect |
| --- | --- | --- |
| `PRYV_TRUSTED_BUILDER` | must be `1` | Confirms that this is the isolated builder |
| `PRYV_DEPLOY_PARENT` | `0` | `1` marks a deployment parent, on which a build is refused |
| `PYTHON_BASE_IMAGE` | none | Base image with its digest |
| `NITRO_TLS_PROFILE` | `strict` | `strict` or `compatibility`. Measured |
| `ENCLAVE_SETTINGS_FILE` | none | JSON file with the measured settings |
| `APPLE_ROOT_CERTS_PATH` | none, needed with `APPLE_IAP_ENABLED` | Directory with Apple's root certificates. Measured |
| `TLS_SPKI_PIN_SHA256`, `RELEASE_SECURITY_EPOCH` | none | Pin of the TLS key, and the release's own id. Measured |
| `KMSTOOL_ENCLAVE_CLI_PATH`, `LIBNSM_SO_PATH` | none | Two binaries from AWS. Measured |
| `NITRO_CLI_BLOBS` | none | Directory with AWS's [kernel for enclaves](NITRO_DEPLOYMENT.md#the-enclaves-kernel). Measured |
| `EIF_SIGNING_CERT_PATH`, `EIF_SIGNING_KMS_KEY_ARN`, `PQ_MANIFEST_SIGNING_KMS_KEY_ARN`, `ENCLAVE_CONFIG_KMS_KEY_ARN`, `EIF_BUILD_ROLE_ARN` | none | Signing certificate, KMS keys and build role |
| `BUILD_IDENTITY`, `BUILD_WORKFLOW_URI`, `SOURCE_REPOSITORY` | from GitHub Actions and Git (`GITHUB_WORKFLOW_REF`, `GITHUB_SERVER_URL`, `GITHUB_REPOSITORY`, `GITHUB_RUN_ID`) | Origin named in the manifest |
| `ARTIFACT_OUTPUT_DIR`, `DOCKER_IMAGE_NAME` | `artifacts/nitro`, `pryv-tee-nitro-builder` | Where the results go, and the name of the image |

**Deploy** (`deploy.sh`). It also reads the `.env` of the checkout, or the file in `PRYV_DOTENV_PATH`. A value in that file, even an empty one, wins over an exported one, so deploy from a checkout without a development `.env`.

| Variable | Default | Effect |
| --- | --- | --- |
| `EC2_HOST` or `EC2_INSTANCE_ID` | none | The parent |
| `SSH_USER`, `SSH_PORT`, `SSH_IDENTITY_FILE` | `ec2-user`, SSH's own, SSH's own | How to reach it |
| `ENCLAVE_SECRET_ID` | none | The secret bundle in Secrets Manager |
| `ENCLAVE_INSTANCE_ROLE_ARN`, `ENCLAVE_INSTANCE_ROLE_POLICY_ARN` | none | Role of the parent and its only policy |
| `EXPECTED_RELEASE_SECURITY_EPOCH`, `EXPECTED_NITRO_TLS_PROFILE` | none, `strict` | What the approved release must say |
| `EIF_ARTIFACT_PATH`, `EIF_MANIFEST_PATH`, `EIF_MANIFEST_SIGNATURE_PATH`, `EIF_DESCRIBE_PATH`, `EIF_SBOM_PATH` | none | Files of the release |
| `PRYV_DEDICATED_HOST` | must be `1` | Confirms that the parent may be cleaned of older installations |
| `ENCLAVE_MEMORY_MIB`, `ENCLAVE_CPU_COUNT` (on the parent also `ALLOCATOR_MEMORY_MIB`, `ALLOCATOR_CPU_COUNT`) | `10240`, `4` | Size of the enclave. Its memory holds the unpacked image, about 2.3 GB, and two workers of up to 1.4 GB each. The Nitro CLI wants at least four times the size of the EIF, and `deploy.sh` checks that |
| `ENCLAVE_NAME`, `ENCLAVE_CID` | `pryv-tee`, `16` | Name and vsock address |
| `LIVE_HEALTHCHECK_URL` | `https://<DOMAIN_NAME>/health/presidio` | Address that is tested after the cutover |
| `REMOTE_BASE_DIR`, `REMOTE_RELEASE_NAME`, `DEPLOY_PYTHON` | `/opt/pryv-tee`, time and commit, `.venv/bin/python` | Paths on the parent and the operator's Python |

**Both** read `AWS_REGION` (`us-east-1`), `EIF_OUTPUT_NAME` (`pryv-tee.eif`), and the ports `APP_PORT` (`5000`), `PARENT_EGRESS_PROXY_PORT` (`3128`), `PARENT_CREDENTIALS_VSOCK_PORT` (`7000`), `PARENT_SECRET_BUNDLE_VSOCK_PORT` (`7001`) and `KMS_PROXY_PORT` (`8000`). The ports are measured, so build and deployment must use the same.

## Set by the enclave itself

Set by the image, the build or the start-up code. Do not set them: the builder refuses names that start with `NITRO_` and `AWS_`.

- **Mode:** `NITRO_ENCLAVE_MODE`, `NITRO_REQUIRE_ATTESTED_KMS`, `NITRO_REQUIRE_ENCLAVE_TLS`, `NITRO_APP_USER`, `NITRO_MEDIA_GROUP`. The first three must be `1`, or the enclave does not start.
- **Release:** `PRYV_BUILD_COMMIT`, `PRYV_RELEASE_SECURITY_EPOCH`, `EXPECTED_TLS_SPKI_SHA256`.
- **Files:** `NITRO_RUNTIME_CONFIG_PATH`, `NITRO_SECRET_ROOT`, `NITRO_SECRET_CIPHERTEXT_PATH`, `NITRO_SECRET_PLAINTEXT_PATH`, `NITRO_TLS_CERT_PATH`, `NITRO_TLS_KEY_PATH`, `NITRO_SEALED_BOOT_ID`, `KMSTOOL_ENCLAVE_CLI_BIN`.
- **Connections to the parent:** `APP_VSOCK_PORT`, `PARENT_VSOCK_CID`, and the short-lived AWS credentials `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_SESSION_TOKEN`, `AWS_CREDENTIAL_EXPIRATION`, `AWS_ROLE_NAME`.
- **Patience at boot:** `NITRO_CREDENTIAL_FETCH_ATTEMPTS`, `NITRO_CREDENTIAL_FETCH_DELAY_SEC`, `NITRO_CIPHERTEXT_FETCH_ATTEMPTS`, `NITRO_CIPHERTEXT_FETCH_DELAY_SEC`, `NITRO_DECRYPT_ATTEMPTS`, `NITRO_DECRYPT_DELAY_SEC`, `NITRO_PROXY_READY_TIMEOUT_SEC`, `NITRO_FORWARDER_READY_TIMEOUT_SEC`, `NITRO_FORWARDER_STARTUP_DELAY_SEC`, `NITRO_FORWARDER_WATCHDOG_SEC`.
- **On the parent** (`/etc/pryv-tee/nitro.env`, written by the installer; `PRYV_NITRO_ENV_FILE` names another file): `EIF_PATH`, `RUN_ENCLAVE_CONFIG_PATH`, `ENCLAVE_ID_FILE`, `ENCLAVE_INSTANCE_ROLE_NAME`, `ENCLAVE_SECRET_CIPHERTEXT_PATH`, `PARENT_EGRESS_VSOCK_PORT`, `PRYV_DEPLOY_USER`.

## Development tools

| Variable | Read by |
| --- | --- |
| `ENCRYPTED_CHAT_E2E_BASE_URL` | `scripts/test_encrypted_chat_e2e.mjs`: server to test, `http://127.0.0.1:5001` by default |
| `MPP_SMOKE_URL`, `MPP_SMOKE_PRIVATE_KEY` (or `MPPX_PRIVATE_KEY`), `MPP_SMOKE_MODEL`, `MPP_SMOKE_PROMPT`, `MPP_SMOKE_MAX_DEPOSIT`, `MPP_SMOKE_PII_ENTITIES`, `MPP_SMOKE_PII_CONFIG` | `mpp-gateway/scripts/session-smoke.mjs`, which needs Tempo payments and so cannot run today |
| `PRYV_BENCHMARK_PYTHON` | `scripts/nitro/benchmark_live_preview.sh`: Python with the dependencies |

Variables that start with `NEXT_PUBLIC_` or `EXPO_PUBLIC_` belong to the web and mobile apps and are public by design. This server reads none of them.
