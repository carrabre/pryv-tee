# Contributing

Thanks for helping improve Pryv TEE.

## Before opening a change

- Search existing issues and pull requests.
- Keep changes focused and explain their user or operator impact.
- For security vulnerabilities, follow [SECURITY.md](SECURITY.md) instead of opening a public issue.
- Do not commit credentials, private keys, customer identifiers, production incident data, or non-redistributable fixtures.

## Local setup

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt -r requirements-dev.txt
```

Install ExifTool, FFmpeg and Tesseract separately. On macOS use `brew install exiftool ffmpeg tesseract`; on Debian or Ubuntu use `sudo apt-get install libimage-exiftool-perl ffmpeg tesseract-ocr`. Only tests use Tesseract: it checks as a second reader what is still legible. Then `python pii_model_files.py --pictures` gets the models that read pictures.

To try a change, start `python scripts/dev/sealed_local_server.py --stub-providers`: it needs no accounts or keys. Copy `.env.example` to `.env` only when you need the real integrations. Use test or sandbox credentials and keep the file local.

## Checks

Before submitting a pull request, run:

```bash
python -m compileall -q -x 'venv|\.venv|node_modules' .
python scripts/check_docs.py
python -m pytest -q
cd mpp-gateway
npm ci
npm audit --omit=dev
node --check src/server.mjs
node --test test/start.test.mjs
```

Tests should not call live providers or production services. Add regression coverage for behavior changes, especially around authentication, payment state, PII handling, and persistence.

## Pull requests

Describe the problem, the chosen approach, security or privacy implications, and how the change was verified. Update the documentation when behavior or configuration changes: a new route belongs into `docs/PRYV_TEE_API.md`, a new setting into `docs/CONFIGURATION.md` and, if people set it locally, into `.env.example`. Change `requirements-enclave.lock` only with `scripts/nitro/lock_requirements.py`.

By contributing, you agree that your contribution is licensed under the repository's MIT License.
