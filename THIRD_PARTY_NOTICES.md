# Third-party notices

Pryv TEE uses packages from the Python and npm registries and programs from the operating system. None of them is part of this repository, and each keeps its own license. This list was checked against the package metadata on 22 December 2026.

## Python packages named in the requirements files

| License | Packages |
| --- | --- |
| Apache-2.0 | tokenizers, anthropic, bcrypt, boto3, openai, OpenCV (`opencv-python`, `opencv-python-headless`), PyNaCl, requests, `zxing-cpp`, pip-audit and pytesseract (development) |
| Apache-2.0 or BSD-3-Clause | cryptography |
| BSD-3-Clause | Flask, httpx, pypdf, python-dotenv, uvicorn (MCP sidecar) |
| BSD-3-Clause and Apache-2.0, plus the licenses of PDFium's own dependencies | pypdfium2 |
| MIT | app-store-server-library, flask-cors, Gunicorn, mcp (MCP sidecar), ONNX Runtime, presidio-analyzer, presidio-anonymizer, pydash, PyJWT, spaCy, stripe, tiktoken, web3, the spaCy model `en_core_web_md`, pytest (development) |
| MIT-CMU (HPND) | Pillow |

`requirements-enclave.lock` lists all 125 packages of the enclave image. The ones they bring along have permissive licenses too, except certifi and tqdm (MPL-2.0).

**Bundled libraries.** The wheels of pypdfium2 contain PDFium. The wheels of OpenCV contain FFmpeg (LGPL-2.1) and more, and those of `opencv-python`, which `requirements.txt` installs, also Qt (LGPL-3.0); the enclave uses the `headless` variant without Qt. The full list is in `LICENSE-3RD-PARTY.txt` of the wheel. Whoever passes on an image has to keep these files.

**Text models.** `pii_model_files.py` downloads them, and the enclave image contains them:

| Model | License | Trained on |
| --- | --- | --- |
| [Horizon-Labs/pii-redactor-base](https://huggingface.co/Horizon-Labs/pii-redactor-base), here converted to 8 bits | Apache-2.0 | OpenPII 1.5M (ai4privacy) and Nemotron-PII (NVIDIA), both CC-BY-4.0, and Gretel PII Masking EN v1 (Apache-2.0) |
| [bardsai/eu-pii-anonimization-multilang-v3](https://huggingface.co/bardsai/eu-pii-anonimization-multilang-v3), unchanged, and its tokenizer | Apache-2.0 | OpenPII 1M (ai4privacy), Nemotron-PII (NVIDIA) and MAPA EUR-LEX, all CC-BY-4.0; Gretel PII Masking EN v1 (Apache-2.0); privy (MIT); FineWeb (ODC-By) |

Both were made from [mmBERT-base](https://huggingface.co/jhu-clsp/mmBERT-base) (MIT). Whoever passes on an image with these models has to keep this notice.

**Optional Nym checkpoint.** Pryv's FT4 Q4 fine-tune is based on [Wismut/nym-pii-multilingual](https://huggingface.co/Wismut/nym-pii-multilingual) (revision `0ed0242`, MIT). Its weights are supplied separately. Retain the original copyright and license notices when distributing them.

**Picture models.** The same script downloads eleven models that find and read writing in pictures, unchanged: [PP-OCRv6](https://huggingface.co/PaddlePaddle/PP-OCRv6_small_rec_onnx) (the finder `small`, and the readers `small` and `tiny` for Latin, Chinese and Japanese) and [PP-OCRv5](https://huggingface.co/PaddlePaddle/cyrillic_PP-OCRv5_mobile_rec_onnx) (`mobile`: the readers for eight other scripts). By the PaddlePaddle authors, Apache-2.0. Face detection bundles OpenCV Zoo's [YuNet](https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet) (`static/models/face_detection_yunet_2023mar.onnx`, MIT, 227 KiB).

**Optional.** `requirements-pii-model.txt` (GLiNER, PyTorch, Transformers, sentence-transformers) is not installed by default. The checkpoint has a license of its own: check it when you choose one.

## Data

The second part of `public_names.txt` comes from [Wikidata](https://www.wikidata.org/wiki/Wikidata:Licensing), which is in the public domain (CC0 1.0).

## Node packages of `mpp-gateway/`

better-sqlite3, express, mppx, ox, viem, `@noble/ciphers` and `@panva/hkdf`: MIT.

## Programs in the container images

The images install FFmpeg, ExifTool (`libimage-exiftool-perl`), OpenSSL and further Debian packages. Tests also use Tesseract. Their licenses are in `/usr/share/doc/<package>/copyright` of the image. FFmpeg is LGPL or GPL, depending on how Debian builds it.

## Changed in December 2026

- ONNX Runtime, tokenizers, two text models and eleven picture models were added. Tesseract is no longer part of the images.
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
