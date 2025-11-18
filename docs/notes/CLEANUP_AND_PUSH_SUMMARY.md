# File Structure Cleanup & GitHub Push Summary

## Reorganization Summary

- Created `docs/notes/` to hold long-term reference material, moving `COMPLETE_SUMMARY.md`, `CLEANUP_AND_PUSH_SUMMARY.md`, and `deployment_info.txt` into the new folder so the top level stays focused on code.
- Grouped minting-specific documentation under `docs/guides/minting/` (`FRONTEND_MINTING_INTEGRATION.md` and `MINTING_ENV_VARIABLES.md`) for easier discovery.
- Centralized testing guidance in `docs/guides/testing/` with `RUN_PII_TESTS.md`, keeping the broader `docs/guides/` hierarchy consistent.

## Files Moved from Root

- `docs/notes/COMPLETE_SUMMARY.md`
- `docs/notes/CLEANUP_AND_PUSH_SUMMARY.md`
- `docs/notes/deployment_info.txt`
- `docs/guides/minting/FRONTEND_MINTING_INTEGRATION.md`
- `docs/guides/minting/MINTING_ENV_VARIABLES.md`
- `docs/guides/testing/RUN_PII_TESTS.md`

## Reminder

Update any bookmarks or references that pointed to the former root locations. The documentation now lives under `docs/notes/` and `docs/guides/` so the repo root stays cleaner while the descriptive content remains easy to find.
