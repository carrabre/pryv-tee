# Changelog

## Unreleased

- Provider requests set `store: false` on OpenAI and xAI Responses API calls,
  never include attachment file names, refuse cookies, and drop the SDKs'
  `X-Stainless-*` host and version headers.
- Images and PDFs lose their metadata even when a client skips PII
  redaction: PNG, JPEG, and WebP images keep only their orientation tag, and
  PDFs lose their document information, XMP metadata, private application
  data, and file identifier.
- Image redaction converts GIFs and other image types to PNG before
  redacting them, and rejects images it cannot decode, instead of sending
  them to the provider unredacted. A remote image is never forwarded by URL
  while redaction is on.
- PII redaction uses tldextract's bundled Public Suffix List instead of
  downloading it.
- PDF redaction uses pypdf and PDFium instead of PyMuPDF, and caps an
  out-of-range score threshold instead of rejecting it.
- Python and MPP gateway dependencies were upgraded to clear known
  vulnerability advisories.
- The MCP sidecar accepts request bodies up to 20 MiB.
- Test fixtures that were not synthetic or licensed were removed.
- Added license, security, contribution, support, third-party notice,
  architecture, and configuration documentation, and moved the metadata
  privacy notes to `docs/METADATA_PRIVACY.md`.
