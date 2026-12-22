# What a model provider receives

A short account for reviewers. It names OpenAI because that is the default provider; the same holds for Anthropic, Google and xAI unless noted.

| Part of a request | What the provider gets |
| --- | --- |
| Message and earlier messages | The text with [labels](TEXT_PII_REDACTION_README.md) in place of what was found |
| Tables | The redacted table as text, without its file name |
| Pictures | A [new picture](IMAGE_PII_REDACTION_README.md) with private text, faces, QR codes and barcodes covered. Never the address of the original |
| PDFs | A [new PDF](PDF_PII_REDACTION_README.md) made of redacted pictures of the pages. xAI gets the pictures |
| `urls` | Only Google gets them, and only links in which redaction found nothing |
| Web search | If the user turns it on, the provider searches with words from the redacted text |
| File names, wallet, account id, IP address | Nothing |

The key to the labels (`piiParameters`) stays in the server and goes back to the user. Requests use TLS with certificate checks, no cookies and no forwarded addresses (`secure_openai_client.py`, `secure_anthropic_client.py`), and each client can reach only its own provider's host. OpenAI, Google and xAI calls set `store: false` ([what each provider still keeps](SUPPORTED_MODELS.md#what-each-provider-keeps)).

`/pii/preview`, `/v1/pii/preview` and `/v1/pii/redact` ask no provider. Titles and summaries of chats are made without one.

## What this does not guarantee

- **Redaction misses values.** The guides give measured rates: about 1 in 30 private values in unseen test prompts, and 1 in 110 on test pages, stayed visible with the local text models.
- **A client can ask for less.** It can choose which types are hidden, and leave faces visible. It cannot switch redaction off.
- **Older plaintext chats without an entity list** use a [short list](TEXT_PII_REDACTION_README.md#types) that hides no names, places or dates.
- **Storage is a separate question.** Older plaintext chats are stored as readable JSON at Pinata. Encrypted chats are not readable there. See [Encrypted chat V2](ENCRYPTED_CHAT_V2.md).

## Wording

Good:

- "Pryv hides personal data it recognizes before a prompt reaches a model provider. You can check the result before you send."
- "If redaction fails, nothing is sent."

Not true, so do not use:

- "Personal data never reaches the model", "never leaves the enclave"
- "Chats are always stored encrypted"
- "All personal data is removed"

## Tests

```bash
python -m pytest tests/test_provider_request_privacy.py tests/test_redaction_requests.py tests/test_secure_openai_client.py
```
