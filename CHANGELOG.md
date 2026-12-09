# Changelog

## Unreleased

- Provider requests set `store: false` on OpenAI and xAI Responses API calls,
  never include attachment file names, refuse cookies, and drop the SDKs'
  `X-Stainless-*` host and version headers.
- PDF redaction uses pypdf and PDFium instead of PyMuPDF, and caps an
  out-of-range score threshold instead of rejecting it.
- Python and MPP gateway dependencies were upgraded to clear known
  vulnerability advisories.
- The MCP sidecar accepts request bodies up to 20 MiB.
- Test fixtures that were not synthetic or licensed were removed.
- Added license, security, contribution, support, third-party notice,
  architecture, and configuration documentation, and moved the metadata
  privacy notes to `docs/METADATA_PRIVACY.md`.
