# Third-party notices

Pryv TEE uses packages from the Python and npm registries and programs from the operating system. None of them is part of this repository, and each keeps its own license. This list was checked against the package metadata on 22 December 2026.

## Python packages named in the requirements files

| License | Packages |
| --- | --- |
| Apache-2.0 | anthropic, bcrypt, boto3, openai, OpenCV (`opencv-python`, `opencv-python-headless`), PyNaCl, pytesseract, requests, pip-audit (development) |
| Apache-2.0 or BSD-3-Clause | cryptography |
| BSD-3-Clause | Flask, httpx, pypdf, python-dotenv, uvicorn (MCP sidecar) |
| BSD-3-Clause and Apache-2.0, plus the licenses of PDFium's own dependencies | pypdfium2 |
| MIT | app-store-server-library, flask-cors, Gunicorn, mcp (MCP sidecar), presidio-analyzer, presidio-anonymizer, pydash, PyJWT, spaCy, stripe, tiktoken, web3, the spaCy model `en_core_web_md`, pytest (development) |
| MIT-CMU (HPND) | Pillow |

`requirements-enclave.lock` lists all 118 packages of the enclave image. The ones they bring along have permissive licenses too, except certifi and tqdm (MPL-2.0).

**Bundled libraries.** The wheels of pypdfium2 contain PDFium. The wheels of OpenCV contain FFmpeg (LGPL-2.1) and more, and those of `opencv-python`, which `requirements.txt` installs, also Qt (LGPL-3.0); the enclave uses the `headless` variant without Qt. The full list is in `LICENSE-3RD-PARTY.txt` of the wheel. Whoever passes on an image has to keep these files.

**Optional.** `requirements-nym.txt` (ONNX Runtime, tokenizers, FlatBuffers) and `requirements-pii-model.txt` (GLiNER, PyTorch, Transformers, sentence-transformers) are not installed by default. The model files have licenses of their own: check them when you choose a checkpoint.

## Node packages of `mpp-gateway/`

better-sqlite3, express, mppx, ox, viem, `@noble/ciphers` and `@panva/hkdf`: MIT.

## Programs in the container images

The images install FFmpeg, ExifTool (`libimage-exiftool-perl`), Tesseract with its English data, OpenSSL and further Debian packages. Their licenses are in `/usr/share/doc/<package>/copyright` of the image. FFmpeg is LGPL or GPL, depending on how Debian builds it.

## Changed in December 2026

- `presidio_image_redactor` and the packages that only it needed are gone.
- The enclave's packages come from a lock file with hashes.
- `mcp`, `PyJWT` and `cryptography` of the MCP sidecar were updated.

## Before you publish an image

Create and review complete reports:

```bash
python -m pip install pip-licenses
pip-licenses --format=markdown --with-urls
cd mpp-gateway
npm query ':root > *' --json
```

Apple's root certificates and the binaries for Nitro (`kmstool_enclave_cli`, `libnsm.so`) come from the operator and are not distributed here.
