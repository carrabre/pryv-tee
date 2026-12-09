# Third-party notices

Pryv TEE depends on third-party packages installed from the Python and npm
registries. Those packages are not vendored in this repository and remain
subject to their own licenses.

The direct dependency set is primarily available under permissive licenses,
including Apache-2.0, BSD-2-Clause, BSD-3-Clause, ISC, MIT, MPL-2.0, PSF, and
Python-2.0 terms. Notable runtime components include:

| Component | License family |
| --- | --- |
| Flask, httpx, pypdf | BSD |
| boto3, OpenAI SDK, requests, cryptography, pytesseract, OpenCV | Apache or Apache/BSD |
| Microsoft Presidio, MCP SDK, Stripe SDK, web3.py, spaCy, Anthropic SDK | MIT |
| Pillow | HPND |
| pypdfium2 | Apache-2.0 or BSD-3-Clause, plus bundled PDFium dependency licenses |
| Express, better-sqlite3, mppx, ox, viem, Noble Ciphers, panva hkdf | MIT |

Binary distributions of pypdfium2 include PDFium and third-party license texts.
Redistributors must preserve the license material shipped with the selected
wheel or build.

Before distributing a release artifact, regenerate and review complete
dependency reports:

```bash
pip-licenses --format=markdown --with-urls
cd mpp-gateway
npm query ':root > *' --json
```

The Apple root CA certificates in `apple-secrets/root_certs/` are Apple Inc.'s
published certificates, included for App Store transaction verification. They
are not covered by this repository's MIT License. Nitro deployment binaries are
operator-supplied and are not distributed by this repository.
