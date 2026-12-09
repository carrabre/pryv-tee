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
python -m spacy download en_core_web_md
```

Install Tesseract OCR, ExifTool, and FFmpeg separately. On macOS use `brew install tesseract exiftool ffmpeg`; on Debian or Ubuntu use `sudo apt-get install tesseract-ocr libimage-exiftool-perl ffmpeg`.

Copy `.env.example` to `.env` only when you need to run the service. Use test or sandbox credentials and keep the file local.

## Checks

Before submitting a pull request, run the same checks as CI:

```bash
python -m compileall -q -x 'venv|\.venv|node_modules' .
python scripts/check_docs.py
python -m pytest -q
cd mpp-gateway
npm ci
npm audit --omit=dev --audit-level=high
node --check src/server.mjs
```

Tests should not call live providers or production services. Add regression coverage for behavior changes, especially around authentication, payment state, PII handling, and persistence.

## Pull requests

Describe the problem, the chosen approach, security or privacy implications, and how the change was verified. Update public documentation and `.env.example` when behavior or configuration changes.

By contributing, you agree that your contribution is licensed under the repository's MIT License.
