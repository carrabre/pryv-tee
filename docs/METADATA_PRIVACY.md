# Metadata privacy

What the server and the services around it learn besides the content of a message.

## What providers get

- **Model providers** see the server's address, not the user's. The clients send no forwarded addresses, cookies or tracking headers, check certificates and follow no redirects.
- OpenAI, Google and xAI calls set `store: false`, so these providers do not keep prompts and answers for later use. xAI is also asked for its reasoning in encrypted form, because it would otherwise keep that. What each provider still keeps, mostly for abuse checks, is [listed by provider](SUPPORTED_MODELS.md#what-each-provider-keeps).
- **Pictures and PDFs** are new files made from the pixels only. No EXIF, GPS, XMP, ICC, comment, thumbnail, hidden text, attachment or erased transparent area of the original is copied. What a picture shows is not metadata: see [what is missed](IMAGE_PII_REDACTION_README.md#what-is-missed).
- **File names never reach providers.** PDFs are named `document-1.pdf`, `document-2.pdf` and so on, and a table is sent without its name.
- **Links** in `urls` go to Google only if [redaction hid nothing in them](TEXT_PII_REDACTION_README.md#links). Google then opens the link itself, so the website sees Google's request, not the user's.
- **Private values are not put back into link or picture addresses** in an answer, so showing an answer does not send them to the address.

## What storage holds (Pinata)

- **Encrypted chats:** ciphertext, plus what is needed to find it: the account id, chat ids, revisions, sizes and times.
- **Older plaintext chats:** readable JSON with the original text.
- **Account records:** the plan, use of the month by model, API key records (hashes, limits, last use), the credit ledger with time, model and price of every call, and prompt job records with ids, times and output sizes rounded up to 1 KiB.
- **Account ids** are SHA-256 hashes of the wallet address with a secret salt (`WALLET_HASH_SALT`). Whoever has the salt can recompute them. Users of the mobile app have no wallet: a hash of their Clerk user id takes its place.
- **Machine payments (MPP)** and the API keys bought with them hold the payer's salted account id, not the wallet, which only the gateway's own database keeps. Their payment reference is a Tempo channel id, which anyone can look up on the chain.
- **Older payment and subscription records,** from before December 2026, can still name the wallet.
- **Error records** hold the hashed account id, ids of the chat, request and payment, and a short reason, never prompts.
- **After an account is deleted** a marker with the account id and the time stays, which keeps late payment webhooks from creating it again, and billing records. The record of a plan that is still billed also keeps how much of the month's cap was used (see [the account deletion guide](guides/ACCOUNT_DELETION_GUIDE.md)).

## Addresses and logs

- **The app writes no log.** Its log functions do nothing. Messages of its libraries are printed only from `WARNING` up, whatever `LOG_LEVEL` says: below that they hold request addresses with user ids and signed download links, prompts and detected values. The enclave discards all output.
- **IP addresses.** The app neither limits by address nor stores one, and in the enclave it sees every client as 127.0.0.1. The parent's HAProxy keeps addresses in memory for a minute to limit connections, and its template writes no connection log. AWS, the network, and any proxy in front (such as the web app's server) see addresses and may log them.
- **Signatures in addresses.** Older clients send wallet signatures as query parameters. A proxy may log them. Use the headers.
- **On `/v1/chat/completions` and MCP chat** the error messages of providers are not passed on, because they can quote the prompt. Clients get `502 upstream_error` with the provider's status code.

## What the parent and the network see

TLS ends inside the enclave, so the parent sees the size and time of requests, not their content. The [sealed channel](SEALED_INFERENCE.md) pads requests to 4 KiB and answers to 1 KiB steps every 100 ms, so that word lengths do not show.

In a strict release with the default settings, the connection to Pinata's API is the only TLS connection of the app without post-quantum key exchange. It carries the storage token, ids, file names, sizes and times, never contents. Someone who records it and has a quantum computer later can read these. [The full list, and why the token has to be replaced regularly](NITRO_DEPLOYMENT.md#pinatas-api).

## Do not claim

- that no metadata can leave an enclave;
- that storage or a provider cannot tell when and how much an account uses the service;
- that the logs of the infrastructure around it are free of addresses.

Operators have to document and review their own proxies, logs and retention.
