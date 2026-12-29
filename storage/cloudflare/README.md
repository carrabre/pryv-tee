# Storage on Cloudflare

A Worker with one Durable Object that offers the part of Pinata's v3 API that `pinata.py` uses: groups, uploads with keyvalues, listings, downloads and deletions. Use it instead of a Pinata account.

| | Pinata | This Worker |
| --- | --- | --- |
| Listings after a write | can lag behind | always show the last write |
| Post-quantum key exchange | not at `api.pinata.cloud` | on every connection |
| Downloads | links that open a file for 30 minutes | need the token, like everything else |
| Going back in time | no second copy | [any minute of the last 30 days](https://developers.cloudflare.com/durable-objects/api/sqlite-storage-api/#pitr-point-in-time-recovery-api) |
| Limits | by plan | 10 GB in total, 25 MiB per file |

Cloudflare can read what the enclave stores, as Pinata could: account records and older plaintext chats. Encrypted chats stay encrypted.

## Set it up

You need a Cloudflare account with Workers Paid.

```bash
cd storage/cloudflare
npx wrangler@4 deploy
openssl rand -hex 32 | tee /dev/stderr | npx wrangler@4 secret put STORE_TOKEN
```

Then give the backend three values:

- `STORAGE_BASE_URL`: the address that `deploy` printed, a measured setting
- `PNT_GATEWAY_HOST`: its host name, also measured
- `PNT_JWT`: the token, in the secret bundle

**The token opens everything in storage.** Replace it with every release: put the new one into the bundle, set it with `wrangler secret put`, and deploy the enclave right away, because the old enclave cannot store anything from then on.

Test with `node --test storage/cloudflare/worker.test.mjs` (Node 24).
