# Test fixtures

Tracked fixtures must be synthetic, redistributable, and free of real personal or customer data.

The repository currently tracks `test_data/encrypted_chat_e2e_fixture.json`, a deterministic encrypted-chat contract fixture generated from synthetic Ada Lovelace example data. Its generator and shared constants live in `scripts/generate_encrypted_chat_fixture.mjs` and `scripts/encrypted_chat_fixture_common.mjs`.

Most PII tests construct text and media payloads in memory. Local benchmark scripts require callers to provide their own fixture path so personal receipts, screenshots, movie images, and other unlicensed material do not enter the repository.

When adding a fixture:

- use synthetic names, addresses, account numbers, and identifiers
- document the source and license for third-party media
- keep generated outputs outside Git
- confirm that no metadata contains author, device, location, or customer information
