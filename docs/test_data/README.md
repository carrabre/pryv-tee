# Test fixtures

Tracked fixtures must be synthetic, redistributable, and free of real personal or customer data.

The repository tracks two fixtures in `test_data/`:

- `encrypted_chat_e2e_fixture.json`: a deterministic encrypted-chat contract fixture generated from synthetic Ada Lovelace example data. Its generator and shared constants live in `scripts/generate_encrypted_chat_fixture.mjs` and `scripts/encrypted_chat_fixture_common.mjs`.
- `archive_v3_recovery.json`: a public synthetic archive v3 recovery vector used by `tests/test_archive_v3_vector.py` and `scripts/test_archive_v3.mjs`.

Most PII tests construct text and media payloads in memory. Local benchmark scripts require callers to provide their own fixture path, so personal receipts, screenshots, movie images, and other unlicensed material stay out of the repository.

When adding a fixture:

- use synthetic names, addresses, account numbers, and identifiers
- document the source and license for third-party media
- keep generated outputs outside Git
- confirm that no metadata contains author, device, location, or customer information
- update `docs/tests/README.md` so the test surface stays discoverable
