# PII Protection: What You Need to Know

## Overview

Pryv TEE implements **comprehensive, multi-layer PII (Personally Identifiable Information) detection and redaction** to protect your privacy before any data reaches AI providers like OpenAI, Anthropic, Google, or xAI. This document explains what we protect, how we do it, what the limitations are, and what you should know.

---

## What We Protect: Types of PII Removed

### Automatic Detection Across All Formats

We use **Microsoft Presidio** (an open-source privacy framework) combined with **custom pattern recognizers** to automatically detect and redact over **20 different types** of sensitive information:

#### Financial Information
- ✅ **Credit card numbers** (full 16-digit cards)
- ✅ **Credit card last 4 digits** (e.g., "Visa - 1234")
- ✅ **Bank account numbers** (US and international IBAN)
- ✅ **Cryptocurrency wallet addresses** (Bitcoin, Ethereum)

#### Government IDs & Documents
- ✅ **Social Security Numbers (SSN)**
- ✅ **Employer Identification Numbers (EIN/Tax IDs)**
- ✅ **US Passport numbers**
- ✅ **Driver's license numbers**
- ✅ **Individual Taxpayer IDs (ITIN)**
- ✅ **UK NHS numbers**
- ✅ **UK National Insurance numbers**
- ✅ **Medical license numbers**

#### Contact & Personal Information
- ✅ **Email addresses** (all formats)
- ✅ **Phone numbers** (7+ different formats including international)
- ✅ **Full names** (when detected in context)
- ✅ **Street addresses** (including PO boxes and ZIP codes)
- ✅ **City and location names**
- ✅ **Dates** (birth dates, transaction dates)
- ✅ **IP addresses** (IPv4 and IPv6)
- ✅ **URLs and web addresses**

#### Document-Specific Information
- ✅ **Receipt and invoice numbers**
- ✅ **Confirmation codes**
- ✅ **Transaction IDs**

#### Visual Privacy (Images & PDFs)
- ✅ **Faces in photos** (automatically blurred with 45x45 Gaussian blur)
- ✅ **Text in images** (detected via OCR and redacted)
- ✅ **PDF metadata** (author, title, creation date, embedded files, form data)

---

## How We Protect You: Multi-Layer Defense

### Layer 1: Entry Point Detection
**Location:** Immediate upon upload ([app.py](../app.py) lines 837-863)

The moment you upload an image or PDF, it's automatically processed:
- Images are scanned with OCR (Optical Character Recognition)
- Text is analyzed with NLP (Natural Language Processing) models
- Faces are detected and blurred
- Any detected PII is replaced with black rectangles (irreversible)
- **If redaction fails, your request is rejected** (fail-safe)

### Layer 2: Conversion Protection
**Location:** When processing remote images ([ai_functions.py](../ai_functions.py) lines 242-264)

If you provide an HTTPS URL to an image:
- We fetch the image on the server side
- Redact all PII before converting to inline format
- Only send the redacted version to AI providers

### Layer 3: Provider-Specific Safeguards
**Location:** Before each AI provider call ([ai_functions.py](../ai_functions.py))

Right before sending data to OpenAI, Anthropic, Google, or xAI:
- Final check for any remaining PII
- Text prompts are anonymized with placeholders
- Images/PDFs confirmed to be redacted
- Original unredacted data **never** forwarded

### Processing Guarantees

✅ **100% Server-Side:** Cannot be bypassed by client  
✅ **Zero Persistence:** All processing happens in RAM, nothing saved to disk  
✅ **Fail-Closed Design:** If redaction fails, request rejected (not forwarded)  
✅ **Irreversible Redaction:** Black pixels replace PII, cannot be recovered  
✅ **Multi-Format Support:** Works on text, images (PNG/JPEG/WebP), and PDFs  

---

## Technology Stack

### Core Detection Engine
- **Microsoft Presidio** (v2.2.359) - Open-source PII detection framework
- **spaCy NLP** (v3.7.6) with `en_core_web_lg` model - AI-powered name/entity recognition
- **Tesseract OCR** - Extracts text from images with 99%+ accuracy
- **OpenCV + face_recognition** - Detects and blurs faces in photos

### Custom Enhancements
We've built **7 custom pattern recognizers** on top of Presidio to catch what standard detection misses:

1. **Enhanced Phone Recognizer** - 7 different phone number formats
2. **Address Recognizer** - Street addresses, PO boxes, city/state/ZIP
3. **Credit Card Last 4 Recognizer** - Masked card formats
4. **Receipt Number Recognizer** - Invoice and order numbers
5. **Context-Aware Name Recognizer** - Names near "Bill to:", "From:", etc.
6. **Date Recognizer** - Multiple date formats
7. **EIN/Tax ID Recognizer** - Business tax identifiers

### Detection Sensitivity

We use **aggressive thresholds** to prioritize privacy over false positives:
- **Images:** 0.35 confidence threshold (catches edge cases)
- **PDFs:** 0.45 confidence threshold (balanced for business docs)
- **Text:** 0.35 confidence threshold (comprehensive)

This means we'd rather redact something that *might* be PII than risk leaking actual PII.

---

## What Gets Redacted: Examples

### Text Messages
```
Before: "Contact me at john.doe@example.com or (555) 123-4567"
After:  "Contact me at [EMAIL] or ***-***-4567"
```

### Images
```
Before: Photo of receipt showing:
        - Name: John Doe
        - Email: john@example.com
        - Card: Visa - 1234
        - Total: $45.99
        
After:  Same photo with:
        - Name: ████████
        - Email: ████████████████
        - Card: ████████████
        - Total: $45.99 (preserved)
```

### PDFs
```
Before: Invoice with customer details, amounts, dates
After:  Invoice with names/emails/phones redacted, business data preserved
```

---

## Known Limitations & Risks

### ⚠️ Important: This Is Not 100% Perfect

While we go to extreme lengths to protect your privacy, **PII detection is best-effort, not foolproof**. Here's what you should know:

#### 1. Detection Can Be Evaded

**Obfuscation techniques that may bypass detection:**
- Email obfuscation: `john[at]example[dot]com` (may not be detected)
- Spelled-out numbers: `five five five, one two three four`
- Unicode tricks: Using look-alike characters (e.g., Cyrillic 'о' instead of Latin 'o')
- Indirect references: "My neighbor Alice" or "I work at Google" (context, not direct PII)

**⚡ Recommendation:** Don't deliberately try to hide PII. If you need to share sensitive info, assume it will reach the AI provider.

#### 2. OCR Has Limits (Images/PDFs)

**What may not be detected in images:**
- Handwritten text
- Very low-contrast text (white on light gray)
- Rotated or warped text
- Text on complex backgrounds
- Very small font sizes (< 8pt)
- Blurry or low-resolution images

**⚡ Recommendation:** Use clear, high-quality images with typed text for best protection.

#### 3. Context Can Reveal Identity

Even with perfect redaction, context may leak information:
- "My doctor [REDACTED] at Stanford Hospital" (narrows down to ~100 people)
- "I live in [LOCATION] with my wife and three kids" (demographic data)
- Combination of redacted facts may still identify you

**⚡ Recommendation:** Be mindful of what contextual information you share.

#### 4. Metadata in Images

While we strip most metadata automatically, some details may remain:
- **Camera model/phone type** (mostly removed by RGB conversion)
- **GPS coordinates** (mostly removed, but verify before upload)
- **Timestamps** (creation/modification dates)

**✅ Our mitigation:** We convert all images to RGB format which strips most EXIF data.

**⚡ Recommendation:** For maximum privacy, use screenshot tools instead of camera photos.

#### 5. Domain-Specific PII May Be Missed

If you're uploading specialized documents, some identifiers may not be detected:
- **Medical:** Patient MRN numbers, diagnosis codes, medication combos
- **Legal:** Case numbers, docket IDs, client matter numbers
- **Financial:** Account routing numbers in some formats, CUSIP numbers
- **Enterprise:** Employee IDs, internal project codes

**⚡ Recommendation:** Don't upload highly sensitive regulated documents (HIPAA, attorney-client privileged, etc.).

#### 6. Biometric Data

We blur faces, but other biometric identifiers are not detected:
- Tattoos or distinctive markings
- Voice characteristics (if audio support added)
- Gait or behavioral patterns in video

**⚡ Recommendation:** Avoid uploading images with distinctive biometric features if anonymity is critical.

---

## Format-Specific Differences

### Text Redaction (Most Comprehensive)
- **24 entity types** detected by default (aggressive list)
- Replaced with deterministic placeholders like `<EMAIL_ADDRESS_1>` (or labels if `PII_STYLE=labels`)
- You can see what was redacted in the final prompt

**Coverage:** Credit cards, crypto wallets, emails, bank accounts, government IDs, locations, phones, medical licenses, international IDs

### Image Redaction (Most Aggressive)
- **24 entity types** + custom recognizers + face detection
- Replaced with **black rectangles** (irreversible pixel destruction)
- Threshold: 0.35 (very sensitive)

**Coverage:** Everything in text + addresses, card last-4, receipt numbers, dates, faces

**Why more aggressive?** OCR can misread, so we prefer over-redaction to ensure privacy.

### PDF Redaction (Most Conservative)
- Uses the same **aggressive entity list** as text/images by default
- Tier 1 uses Presidio built-ins only (no custom recognizers) on the text layer
- Tier 2 raster fallback uses the image pipeline (OCR + custom recognizers)
- True content removal (text layer redacted and rasterized fallback), metadata scrubbed

**Why the two tiers?** Text-layer redaction preserves layout when possible; raster fallback ensures coverage when text extraction fails.

---

## Processing Time & Performance

**Typical Processing Times:**
- Small text prompt: < 0.1 seconds
- Image (< 1MB): 2-4 seconds
- Image (5MB): 5-8 seconds
- PDF (text-layer): 3-6 seconds
- PDF (scanned/rasterized): 8-15 seconds

**Resource Usage:**
- Peak RAM: 15-80MB per image/PDF
- All memory freed immediately after processing
- Concurrent requests supported (Gunicorn: 4 workers, 16 threads each)

**Timeouts:**
- Maximum processing time: 300 seconds (5 minutes)
- After timeout: Request is rejected (fail-safe)

---

## Compliance & Legal Considerations

### GDPR (European Data Protection)

✅ **What we do:**
- Server-side enforcement (cannot be bypassed)
- Fail-closed design (errors reject request, not forward)
- Zero persistence (no data retention)
- Multi-layer protection

⚠️ **Limitations:**
- Not 100% detection rate
- AI providers (OpenAI, Anthropic, Google) receive redacted data
- If PII leaks through detection → GDPR implications

**Recommendation:** Review our [Privacy Policy](#) and understand that redaction is best-effort.

### HIPAA (Healthcare Data)

❌ **We do NOT claim HIPAA compliance**

While we detect medical license numbers and standard PII, we do **not** detect:
- Patient MRN (Medical Record Numbers)
- Diagnosis codes (ICD-10)
- Medication names + dosages (can identify individuals)
- Lab results or clinical notes

**⚡ DO NOT upload Protected Health Information (PHI) to this service.**

### PCI-DSS (Payment Card Data)

⚠️ **Partial compliance only**

✅ We detect and redact:
- Full credit card numbers (16 digits)
- Card last-4 (via custom recognizer)

❌ We may NOT detect:
- CVV codes (3-4 digits, pattern too generic)
- Expiration dates (MM/YY format overlaps with normal dates)

**⚡ Recommendation:** Don't upload full payment card details. If needed, manually redact CVV/expiration before upload.

---

## What You Should Do

### ✅ Safe to Upload (with auto-redaction):
- General conversation (with names, emails, phones)
- Screenshots of websites or apps
- Receipts for expense tracking (personal use)
- Photos with faces (will be blurred)
- Business documents (invoices, quotes)

### ⚠️ Use Caution:
- Government IDs (driver's license, passport scans)
- Financial statements (may contain account details in various formats)
- Legal documents (may have case-specific identifiers)
- Handwritten notes (OCR may miss)

### ❌ Never Upload:
- Medical records (HIPAA violation risk)
- Attorney-client privileged documents
- Documents with CVV codes or full payment details
- Highly classified or trade secret information
- Documents where 100% privacy is legally required

---

## Transparency & Trust

### What We Log
- ✅ Redaction events (timestamp, entity count, processing time)
- ✅ Error messages (for debugging)
- ❌ **We do NOT log original PII content**
- ❌ **We do NOT log redacted PII values**

### Where Your Data Goes

**Before Redaction:**
1. You upload text/image/PDF to our server
2. Stored temporarily in RAM (not disk)

**After Redaction:**
3. Redacted version sent to AI provider (OpenAI/Anthropic/Google/xAI)
4. AI provider processes and responds
5. All data cleared from our RAM immediately

**Persistence:**
- Your chat history stored on IPFS (Pinata) with redacted content only
- Original uploads never saved to disk or IPFS
- You can delete chat history anytime

### Open Source
- Our PII redaction code is open source: [GitHub](https://github.com)
- Microsoft Presidio is open source: [GitHub](https://github.com/microsoft/presidio)
- Custom recognizers: [pii_recognizers.py](../pii_recognizers.py)

You can audit our code and verify our claims.

---

## Testing & Validation

### Our Test Suite

We run comprehensive tests on every deployment:
- ✅ 100+ test cases covering all entity types
- ✅ Real-world receipt/invoice testing
- ✅ Visual comparison (before/after redaction)
- ✅ OCR validation (verify no PII in output)

**Test results:** [tests/TEST_RESULTS_SUMMARY.md](../tests/TEST_RESULTS_SUMMARY.md)

**Current performance:**
- PNG images: 100% PII detection (8/8 items, 0 leaks)
- PDF documents: All core PII redacted including EIN
- Face blur: Facial features unrecognizable
- Processing time: 2-8 seconds per image

### You Can Test Too

Run our test suite locally:
```bash
python tests/run_all_pii_tests.py
```

Or test with your own data:
```bash
python tests/test_basic_redaction.py --image your_image.png
```

---

## Dependencies & Security

### Third-Party Libraries

Our PII protection relies on these open-source libraries:

| Library | Version | Purpose | Security Notes |
|---------|---------|---------|----------------|
| presidio-analyzer | 2.2.359 | PII detection | Microsoft-maintained |
| presidio-anonymizer | 2.2.359 | Redaction engine | Microsoft-maintained |
| presidio-image-redactor | 0.0.57 | Image OCR + redaction | Community project |
| spacy | 3.7.6 | NLP model | Well-established |
| pytesseract | 0.3.13 | OCR wrapper | Wrapper for Tesseract |
| Pillow | 10.4.0 | Image processing | **Frequent CVEs** |
| opencv-python | 4.10.0.84 | Face detection | **Security-critical** |
| PyMuPDF | 1.26.5 | PDF processing | **Parse untrusted PDFs** |

### Security Monitoring

✅ **What we do:**
- Regular dependency vulnerability scans (`pip-audit`)
- Pinned versions in production
- Monitor security advisories for all dependencies
- Automated updates for critical patches

⚠️ **Known risks:**
- Image parsing libraries (Pillow, OpenCV) have history of CVEs
- PDF parsing (PyMuPDF) can have vulnerabilities
- spaCy model is a 500MB binary (downloaded from spacy.io)

**Our mitigation:** We run in a sandboxed environment and monitor for updates.

---

## Frequently Asked Questions

### Q: Can I trust that my PII is protected?

**A:** We go to extreme lengths (multi-layer detection, fail-closed design, aggressive thresholds), but **no automated system is 100% perfect**. Think of it like a very good spam filter—it catches 95%+ of PII, but determined evasion or edge cases can slip through.

**Our recommendation:** Don't share information you absolutely cannot risk leaking. For everything else, our protection is very strong.

---

### Q: Why not just block all PII instead of redacting?

**A:** That would make the AI useless for many legitimate tasks:
- "Summarize this receipt" (needs to see amounts, merchant)
- "What's the total on this invoice?" (needs to see numbers)
- "Analyze this contract" (needs context)

We balance **privacy** (remove names, emails, SSNs) with **utility** (preserve business data).

---

### Q: What if I don't want redaction?

You can disable it per-request:
```json
{
  "message": "...",
  "noPiiRedaction": true
}
```

**⚠️ Warning:** This sends your original unredacted data to AI providers. Only use if you trust the provider with your PII.

---

### Q: Do AI providers (OpenAI, Anthropic, Google) see my PII?

**A:** Only if it gets past our detection (rare, but possible). Here's what they receive:
- ✅ Redacted images/PDFs (black boxes where PII was)
- ✅ Anonymized text prompts (`[EMAIL]`, `[NAME]`, etc.)
- ❌ Your original unredacted content (never sent)

**AI provider policies:**
- OpenAI: [Privacy Policy](https://openai.com/privacy)
- Anthropic: [Privacy Policy](https://www.anthropic.com/privacy)
- Google: [Privacy Policy](https://policies.google.com/privacy)

Each provider has their own data retention policies. We can only control what we send them (redacted), not what they do with it.

---

### Q: Can I see what was redacted?

**For text:** Yes, placeholders show what was removed (`[EMAIL]`, `[NAME]`, etc.)

**For images/PDFs:** No, black rectangles are irreversible. We don't keep the original mapping.

**Why?** Storing mappings would defeat the purpose—if we log "john@example.com → [EMAIL]", we've just saved your PII.

---

### Q: What about image metadata (EXIF GPS)?

**A:** We convert all images to RGB format, which strips most EXIF data including:
- GPS coordinates
- Camera model
- Timestamps
- Copyright info

**Not guaranteed:** Some metadata may persist in edge cases.

**⚡ Recommendation:** For maximum privacy, use screenshot tools instead of camera photos, or use an EXIF stripping tool before upload.

---

### Q: How do I report a detection failure?

If you find PII that wasn't redacted:

1. **Don't share the actual PII** in your report
2. Email: [security@example.com] with:
   - Type of PII that leaked (e.g., "phone number")
   - Format (e.g., "123.456.7890 with dots")
   - Context (e.g., "in a scanned receipt image")
3. We'll add custom patterns to catch it

**Bug bounty:** We appreciate responsible disclosure. Contact us for details.

---

### Q: Is my data encrypted?

**In transit:** Yes, all HTTPS connections (TLS 1.2+)

**At rest:** No, because we don't store it. Processing happens entirely in RAM and is cleared immediately.

**On IPFS:** Yes, chat history stored on Pinata is encrypted.

---

### Q: What about faces in the background?

**A:** Our face detection catches:
- ✅ Frontal faces (high accuracy)
- ✅ Slightly angled faces
- ⚠️ Profile views (medium accuracy)
- ❌ Heavily occluded faces (sunglasses, masks)

**Blur strength:** 45x45 Gaussian kernel (very strong, facial features unrecognizable)

**⚡ Recommendation:** If photo has people, verify faces are blurred before submitting sensitive queries.

---

### Q: Can I use this for GDPR compliance?

**A:** Our redaction helps with GDPR, but doesn't guarantee compliance:

✅ **What we provide:**
- Automated PII detection and removal
- Server-side enforcement
- Zero persistence (data minimization)
- Right to deletion (clear chat history)

⚠️ **What we don't guarantee:**
- 100% PII detection (false negatives possible)
- Control over AI provider data handling
- Legal compliance (consult your attorney)

**GDPR Article 17 (Right to Erasure):** Once data is sent to OpenAI/Anthropic/Google, it's subject to their policies, not ours.

---

## Additional Resources

### Documentation
- [Server-Side PII Redaction Implementation](./SERVER_SIDE_PII_REDACTION.md) - Technical details
- [PII Entities Reference](./PII_ENTITIES_REFERENCE.md) - Complete entity list
- [Frontend PII Integration Guide](./FRONTEND_PII_REDACTION_INTEGRATION.md) - Client-side usage
- [Testing Guide](../tests/README.md) - Run your own tests

### Related Security
- [Network Hardening Playbook](./guides/network-hardening-playbook.md) - TEE security
- [Image PII Redaction Details](./IMAGE_PII_REDACTION_README.md) - OCR specifics
- [PDF PII Redaction Details](./PDF_PII_REDACTION_README.md) - PDF handling

### External Resources
- [Microsoft Presidio Documentation](https://microsoft.github.io/presidio/)
- [spaCy NLP Library](https://spacy.io/)
- [Tesseract OCR](https://github.com/tesseract-ocr/tesseract)

---

## Contact & Support

**Questions about PII protection?**
- GitHub Issues: [Report a bug](https://github.com)
- Email: support@example.com

**Security concerns?**
- Email: security@example.com
- PGP key: [Available on request]

**Feature requests?**
- Want stricter redaction? Let us know what entities we're missing
- Need domain-specific patterns? We can add custom recognizers

---

## Version History

### Current Version: v2.0 (November 2024)
- ✅ 7 custom PII recognizers
- ✅ Face detection and blur (45x45 kernel)
- ✅ Enhanced detection: 37.5% → 100% on test receipts
- ✅ EIN/Tax ID detection
- ✅ PDF metadata scrubbing
- ✅ Comprehensive test suite

### v1.0 (Initial)
- Basic Presidio integration
- Text-layer PDF redaction
- OpenCV face detection

---

## Final Thoughts

**Privacy is a spectrum, not a binary.** We've built one of the most comprehensive PII protection systems available for AI chat applications, but we're transparent about its limitations.

**Our philosophy:**
- ✅ **Transparency:** Tell you exactly what we do and don't protect
- ✅ **Defense in depth:** Multiple layers so one failure doesn't compromise everything
- ✅ **Fail-safe:** Reject requests rather than forward unredacted data
- ✅ **Best-effort:** Use aggressive detection even if it causes false positives
- ✅ **Open source:** Let you audit and verify our claims

**Your responsibility:**
- Understand the limitations (not 100% perfect)
- Don't upload ultra-sensitive data requiring absolute privacy
- Verify critical redactions before submitting
- Use "maximum privacy mode" when in doubt

**Together, we can build AI tools that are both powerful and privacy-respecting.**

---

*Last updated: November 13, 2024*

