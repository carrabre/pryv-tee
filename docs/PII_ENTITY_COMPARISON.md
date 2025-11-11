# PII Entity Comparison: Text vs Image vs PDF

## Quick Answer

**No, they are NOT the same.** Each redaction type uses different entity lists optimized for that format:

- **Text**: Uses ALL available Presidio entities (most comprehensive)
- **Image**: Uses 20+ entities including custom recognizers (aggressive)
- **PDF**: Uses only 6 core entities (conservative, to avoid over-redaction)

---

## Detailed Comparison

### Text Redaction (`anonymize_text_with_presidio`)

**Location**: `utils.py` lines 255-321  
**Default Entities**: `None` (uses ALL Presidio built-in entities)  
**Threshold**: 0.35  
**Method**: NLP + regex patterns (no OCR needed)

**Entity List**: When `entities=None` (default), Presidio detects ALL of:
```
EMAIL_ADDRESS, PHONE_NUMBER, PERSON, LOCATION, 
CREDIT_CARD, CRYPTO, DATE_TIME, IBAN_CODE, 
IP_ADDRESS, NRP, MEDICAL_LICENSE, URL,
US_BANK_NUMBER, US_DRIVER_LICENSE, US_ITIN,
US_PASSPORT, US_SSN, UK_NHS, SG_NRIC_FIN,
AU_ABN, AU_ACN, AU_TFN, AU_MEDICARE,
IN_PAN, IN_AADHAAR, ES_NIF, IT_FISCAL_CODE,
IT_DRIVER_LICENSE, IT_VAT_CODE, IT_PASSPORT,
IT_IDENTITY_CARD, SG_NRIC_FIN, ...and more
```

**Redaction Style**: 
- Replaces with placeholders: `[EMAIL]`, `[NAME]`, `[PHONE]`
- Text remains, PII masked with labels
- Example: "Contact john@example.com" → "Contact [EMAIL]"

---

### Image Redaction (`redact_base64_image`)

**Location**: `utils.py` lines 399-553  
**Default Entities**: 20 types (or from `get_aggressive_entities()`)  
**Threshold**: 0.35  
**Method**: OCR (Tesseract) + Presidio + custom recognizers

**Entity List**:
```python
entities = [
    # Standard Presidio
    "EMAIL_ADDRESS", "PHONE_NUMBER", "CREDIT_CARD", "US_SSN",
    "IBAN_CODE", "IP_ADDRESS", "LOCATION", "MEDICAL_LICENSE",
    "US_BANK_NUMBER", "US_DRIVER_LICENSE", "US_ITIN", "US_PASSPORT",
    "UK_NHS", "UK_NINO", "NRP", "PERSON", "DATE_TIME", "URL",
    
    # Custom entities (from pii_recognizers.py)
    "ADDRESS", "CREDIT_CARD_LAST4", "US_EIN", 
    "LOCATION", "RECEIPT_NUMBER", "DATE"
]
```

**Plus 7 Custom Pattern Recognizers**:
1. Enhanced phone patterns (7 formats)
2. Street addresses, PO boxes, ZIP codes
3. Credit card last 4 digits
4. Receipt/invoice numbers
5. Context-aware names
6. EIN/Tax IDs
7. Date patterns

**Redaction Style**:
- Replaces with **black rectangles** (pixels destroyed)
- Text completely removed, irreversible
- Example: "john@example.com" → ████████ (black box)

---

### PDF Redaction (`redact_pdf_base64`)

**Location**: `utils.py` lines 833-1054  
**Default Entities**: 6 core types only (conservative)  
**Threshold**: 0.45  
**Method**: Text extraction (PyMuPDF) + Presidio (no custom recognizers)

**Entity List**:
```python
entities = [
    "EMAIL_ADDRESS",
    "PHONE_NUMBER",
    "PERSON",
    "CREDIT_CARD",
    "US_SSN",
    "US_EIN"
]
```

**Why fewer entities?**
- PDFs have clean text extraction (no OCR errors)
- Higher precision, less false positives
- Prevents over-redaction of business documents
- Still catches critical PII

**Redaction Style**:
- **Tier 1** (preferred): True content removal from text layer
- **Tier 2** (fallback): Converts to images, applies black rectangles
- Metadata fully scrubbed
- Example: Text layer destroyed, cannot copy-paste PII

---

## Side-by-Side Comparison

| Feature | Text | Image | PDF |
|---------|------|-------|-----|
| **Entity Count** | ALL (~50+) | 20+ | 6 |
| **Threshold** | 0.35 | 0.35 | 0.45 |
| **Custom Recognizers** | No | Yes (7 types) | No |
| **Redaction Style** | Placeholders | Black rectangles | Content removal |
| **Output** | "Contact [EMAIL]" | "Contact ████" | "Contact ████" |
| **OCR Required** | No | Yes | No |
| **Face Detection** | No | Yes (45x45 blur) | No |
| **Metadata Scrubbing** | N/A | N/A | Yes |

---

## Why Different Entity Lists?

### Text Redaction: Comprehensive (ALL entities)

**Reasoning**:
- Text is direct input, high accuracy
- No OCR errors to cause false positives
- Can afford to be aggressive
- Placeholders preserve context
- User can see what was redacted

**Example**:
```
Input:  "Email me at john@example.com or call (555) 123-4567"
Output: "Email me at [EMAIL] or call [PHONE]"
```

### Image Redaction: Aggressive (20+ entities)

**Reasoning**:
- OCR can be noisy (false positives)
- Custom recognizers catch patterns NLP misses
- Visual redaction is irreversible (black boxes)
- Better safe than sorry for images
- Includes face detection (unique to images)

**Example**:
```
Input:  Receipt with "John Doe, john@example.com, 555-1234"
Output: Receipt with ████████, ████████████████, ████████ (black rectangles)
```

### PDF Redaction: Conservative (6 core types)

**Reasoning**:
- Clean text extraction (no OCR noise)
- Business documents have lots of non-PII text
- Avoid redacting invoice numbers, dates, amounts
- High precision targeting
- Still catches critical PII

**Example**:
```
Input:  Invoice with "Bill to: John Doe, Email: john@example.com, Invoice: #12345, Amount: $100"
Output: Invoice with "Bill to: ████████, Email: ████████████, Invoice: #12345, Amount: $100"
        (Only names/emails redacted, invoice/amount preserved)
```

---

## Entity Details

### Common to All 3 Formats

These are detected in text, images, AND PDFs:

- ✅ `EMAIL_ADDRESS` - email@example.com
- ✅ `PHONE_NUMBER` - All phone formats
- ✅ `PERSON` - Personal names
- ✅ `CREDIT_CARD` - Full card numbers
- ✅ `US_SSN` - Social Security Numbers

### Image-Only Entities

Additional entities for image redaction:

- `LOCATION` - Cities, states, countries
- `DATE_TIME` / `DATE` - Various date formats
- `URL` - Website URLs
- `IP_ADDRESS` - IP addresses
- `MEDICAL_LICENSE` - Medical IDs
- `US_BANK_NUMBER` - Bank account numbers
- `US_DRIVER_LICENSE` - Driver's license
- `US_ITIN` - Tax identification
- `US_PASSPORT` - Passport numbers
- `UK_NHS`, `UK_NINO` - UK identifiers
- `NRP` - Nationality/Religion/Politics
- `IBAN_CODE` - International bank codes

**Plus Custom**:
- `ADDRESS` - Street addresses
- `CREDIT_CARD_LAST4` - Last 4 digits
- `US_EIN` - Employer IDs
- `RECEIPT_NUMBER` - Invoice/order numbers

### PDF-Only Entities

Additional for PDFs (beyond the 6 core):

- `US_EIN` - Tax IDs (added specifically for business documents)

### Text-Only Features

Text redaction uses ALL Presidio entities, including:
- International formats (AU, IN, ES, IT, SG, etc.)
- VAT codes
- Crypto wallet addresses
- And 30+ more entity types

---

## Configuration

### Override Entity Lists

You can customize entities for each type:

```bash
# For ALL types (text, image, PDF)
export PII_ENTITIES="EMAIL_ADDRESS,PHONE_NUMBER,PERSON,CREDIT_CARD,US_SSN"

# This will override defaults for all three redaction types
```

### Override Thresholds

```bash
# Same threshold for all types
export PII_SCORE_THRESHOLD=0.4

# Image: 0.4, PDF: 0.4, Text: 0.4
```

**Current Defaults**:
- Text: 0.35
- Image: 0.35
- PDF: 0.45

---

## Practical Implications

### For Frontend Integration

When sending data to `/prompt`:

| Data Type | What Gets Redacted | Threshold | Style |
|-----------|-------------------|-----------|-------|
| **Text in message.content** | ALL Presidio entities | 0.35 | Placeholders `[EMAIL]` |
| **Images (PNG/JPEG)** | 20+ types + faces | 0.35 | Black rectangles █████ |
| **PDFs** | 6 core types only | 0.45 | Content removed █████ |

### Example Request

```typescript
const payload = {
  userId: "user_123",
  chatId: "chat_456",
  modelId: "gpt-4-vision",
  message: {
    id: "msg_789",
    // Text content - uses ALL entities
    content: "My email is john@example.com and I live in New York",
    // Text redacted to: "My email is [EMAIL] and I live in [LOCATION]"
    role: "user",
    createdAt: Date.now()
  },
  images: [{
    // Image - uses 20+ entities + custom recognizers + face blur
    url: "data:image/png;base64,...",  
    // Emails, phones, names, addresses, faces all redacted with black rectangles
    detail: "auto"
  }],
  attachments: [{
    // PDF - uses 6 core entities only
    type: "application/pdf",
    base64: "JVBERi0...",
    // Only emails, phones, names, cards, SSN, EIN redacted
    // Invoice numbers, dates, amounts preserved
    name: "receipt.pdf"
  }]
};
```

**Result sent to AI**:
- Text: `"My email is [EMAIL] and I live in [LOCATION]"`
- Image: Shows black rectangles over PII, blurred faces
- PDF: Shows black rectangles over core PII only, preserves business data

---

## Recommendations

### When to Use Each Format

**Text Redaction**:
- ✅ Plain text messages
- ✅ Copy-pasted content
- ✅ User inputs
- ✅ Placeholders preserve context

**Image Redaction**:
- ✅ Screenshots with PII
- ✅ Photos with faces
- ✅ Scanned documents
- ✅ When you need aggressive protection

**PDF Redaction**:
- ✅ Business documents (invoices, contracts)
- ✅ When you want amounts/dates preserved
- ✅ When you need selective redaction
- ✅ When you want readable output

---

## Unified Configuration

If you want the SAME entities for all three types:

```bash
# Set explicit entity list (applies to all)
export PII_ENTITIES="EMAIL_ADDRESS,PHONE_NUMBER,PERSON,ADDRESS,CREDIT_CARD,US_SSN,US_EIN"

# Set same threshold
export PII_SCORE_THRESHOLD=0.4
```

This overrides the defaults and uses the same settings everywhere.

---

## Summary Table

| Redaction Type | Default Entities | Custom Recognizers | Threshold | Style |
|----------------|------------------|-------------------|-----------|-------|
| **Text** | ALL (~50+ types) | No | 0.35 | Placeholders |
| **Image** | 20+ types | Yes (7 patterns) | 0.35 | Black pixels |
| **PDF** | 6 core types | No | 0.45 | Content removal |

---

## Related Documentation

- [Text PII Redaction Details](./TEXT_PII_REDACTION_README.md)
- [Image PII Redaction Details](./IMAGE_PII_REDACTION_README.md)
- [PDF PII Redaction Details](./PDF_PII_REDACTION_README.md)
- [Server-Side Implementation](./SERVER_SIDE_PII_REDACTION.md)

---

**Bottom Line**: Text redaction is most comprehensive (ALL entities), image redaction is most aggressive (custom patterns + faces), PDF redaction is most selective (core PII only, preserves business data).

