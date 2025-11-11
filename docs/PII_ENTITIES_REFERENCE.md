# Complete PII Entities Reference

## Entity Lists by Redaction Type

---

## Text Redaction (Most Comprehensive)

**Function**: `anonymize_prompt()` in `ai_functions.py`  
**Location**: `ai_functions.py` lines 38-158  
**Default**: Explicit list (14 entities)  
**Threshold**: 0.35

### Entities Used (14 types)

| Entity | Description | Example |
|--------|-------------|---------|
| **CREDIT_CARD** | Credit card number (12-19 digits) | 4532-1234-5678-9010 |
| **CRYPTO** | Crypto wallet (Bitcoin) | 1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa |
| **EMAIL_ADDRESS** | Email address | john.doe@example.com |
| **IBAN_CODE** | International Bank Account Number | GB82 WEST 1234 5698 7654 32 |
| **IP_ADDRESS** | IPv4 or IPv6 address | 192.168.1.1 |
| **NRP** | Nationality, religious, political group | "Jewish community" |
| **LOCATION** | Cities, countries, regions | New York, California |
| **PHONE_NUMBER** | Telephone number | (555) 123-4567 |
| **MEDICAL_LICENSE** | Medical license number | MD-123456 |
| **US_BANK_NUMBER** | US bank account (8-17 digits) | 123456789012 |
| **US_DRIVER_LICENSE** | US driver's license | D1234567 (state-specific) |
| **US_ITIN** | US Individual Taxpayer ID | 9XX-XX-XXXX |
| **US_PASSPORT** | US passport number (9 digits) | 123456789 |
| **US_SSN** | US Social Security Number | 123-45-6789 |
| **UK_NHS** | UK National Health Service number | XXX XXX XXXX |
| **UK_NINO** | UK National Insurance Number | AB 12 34 56 C |

**Note**: `DATE_TIME`, `PERSON`, `URL` are commented out in the code (not used by default)

### Redaction Style

Text is replaced with placeholders:
- Emails → `[EMAIL]`
- Names → `[NAME]`
- Phones → `***-***-4567` (masked)
- Cards → `[CARD]`
- Others → `[PII]`

**Example**:
```
Input:  "Contact John at john@example.com or call (555) 123-4567"
Output: "Contact [NAME] at [EMAIL] or call ***-***-4567"
```

---

## Image Redaction (Most Aggressive)

**Function**: `redact_base64_image()` in `utils.py`  
**Location**: `utils.py` lines 399-553  
**Default**: 19 built-in + custom recognizers  
**Threshold**: 0.35

### Standard Presidio Entities (19 types)

| Entity | Description |
|--------|-------------|
| **EMAIL_ADDRESS** | Email addresses |
| **PHONE_NUMBER** | Phone numbers (all formats) |
| **CREDIT_CARD** | Full credit card numbers |
| **US_SSN** | Social Security Numbers |
| **IBAN_CODE** | International bank accounts |
| **IP_ADDRESS** | IP addresses |
| **LOCATION** | Cities, states, countries |
| **MEDICAL_LICENSE** | Medical licenses |
| **US_BANK_NUMBER** | Bank account numbers |
| **US_DRIVER_LICENSE** | Driver's licenses |
| **US_ITIN** | Tax IDs |
| **US_PASSPORT** | Passport numbers |
| **UK_NHS** | UK health numbers |
| **UK_NINO** | UK insurance numbers |
| **NRP** | Nationality/religion/politics |
| **PERSON** | Personal names |
| **DATE_TIME** | Dates and times |
| **URL** | Web addresses |

### Custom Entities (7 types via `pii_recognizers.py`)

When `get_aggressive_entities()` is called, adds:

| Entity | Description | Pattern Examples |
|--------|-------------|------------------|
| **ADDRESS** | Street addresses | "123 Main Street", "PO Box 456" |
| **CREDIT_CARD_LAST4** | Last 4 of credit card | "Mastercard - 4242", "****1234" |
| **US_EIN** | Employer ID Number | "87-4436547", "US EIN 12-3456789" |
| **LOCATION** | Geographic locations | Cities, states |
| **RECEIPT_NUMBER** | Invoice/receipt numbers | "1234-5678", "Order #ABC123" |
| **DATE** | Date patterns | "November 4, 2025", "11/04/2025" |

### Total: 20+ Entity Types

Plus **7 custom pattern recognizers** that enhance detection:
1. Enhanced phone recognizer (7 format patterns)
2. Address recognizer (street, PO box, ZIP)
3. Card last 4 recognizer
4. Receipt number recognizer
5. Context-aware name recognizer
6. Date recognizer
7. EIN/Tax ID recognizer

### Redaction Style

Visual redaction with **black rectangles** (pixel destruction):
- All detected PII → ████████ (black box)
- Faces → Blurred (45x45 Gaussian)
- Irreversible (cannot recover original)

**Example**:
```
Input:  Image with "John Doe, john@example.com, 555-1234"
Output: Image with ████████, ████████████████, ████████
```

---

## PDF Redaction (Most Conservative)

**Function**: `redact_pdf_base64()` in `utils.py`  
**Location**: `utils.py` lines 833-1054  
**Default**: 6 core entities only  
**Threshold**: 0.45

### Entities Used (6 types)

| Entity | Description | Example |
|--------|-------------|---------|
| **EMAIL_ADDRESS** | Email addresses | john@example.com |
| **PHONE_NUMBER** | Phone numbers | +1-555-123-4567 |
| **PERSON** | Personal names | John Doe |
| **CREDIT_CARD** | Credit card numbers | 4532-1234-5678-9010 |
| **US_SSN** | Social Security Numbers | 123-45-6789 |
| **US_EIN** | Employer ID Numbers | 87-4436547 |

### Why Only 6 Types?

**Conservative approach for business documents**:
- ✅ Catches critical PII (names, emails, phones, payment)
- ✅ Preserves business data (invoice #, dates, amounts)
- ✅ Avoids over-redaction
- ✅ Higher threshold (0.45 vs 0.35) for precision

**Excluded from PDF** (but in Image):
- ❌ LOCATION (would redact city names in business docs)
- ❌ DATE / DATE_TIME (would redact invoice dates)
- ❌ RECEIPT_NUMBER (invoice numbers needed for accounting)
- ❌ ADDRESS (too aggressive for "Bill to" addresses in context)

### Redaction Style

**Tier 1** (Preferred): True content removal
- Text layer destroyed (cannot copy-paste)
- Black rectangles in visual rendering
- Metadata scrubbed

**Tier 2** (Fallback): Rasterization
- Convert to images
- Apply black rectangles
- Rebuild as image-based PDF

**Example**:
```
Input:  "Invoice #12345, Bill to: John Doe (john@example.com), Amount: $100, Date: Nov 4, 2025"
Output: "Invoice #12345, Bill to: ████████ (████████████), Amount: $100, Date: Nov 4, 2025"
```

---

## Complete Entity Matrix

| Entity Type | Text | Image | PDF | Notes |
|-------------|:----:|:-----:|:---:|-------|
| **EMAIL_ADDRESS** | ✅ | ✅ | ✅ | All formats |
| **PHONE_NUMBER** | ✅ | ✅ | ✅ | All formats |
| **PERSON** | ❌* | ✅ | ✅ | *Commented out in text |
| **CREDIT_CARD** | ✅ | ✅ | ✅ | Full numbers |
| **US_SSN** | ✅ | ✅ | ✅ | Social Security |
| **US_EIN** | ❌ | ✅ | ✅ | Tax IDs |
| **LOCATION** | ✅ | ✅ | ❌ | Cities, states |
| **DATE_TIME** | ❌* | ✅ | ❌ | *Commented out |
| **URL** | ❌* | ✅ | ❌ | *Commented out |
| **NRP** | ✅ | ✅ | ❌ | Nationality/religion |
| **IP_ADDRESS** | ✅ | ✅ | ❌ | IPv4/IPv6 |
| **IBAN_CODE** | ✅ | ✅ | ❌ | Bank accounts |
| **CRYPTO** | ✅ | ❌ | ❌ | Crypto wallets |
| **MEDICAL_LICENSE** | ✅ | ✅ | ❌ | Medical IDs |
| **US_BANK_NUMBER** | ✅ | ✅ | ❌ | Bank accounts |
| **US_DRIVER_LICENSE** | ✅ | ✅ | ❌ | Driver licenses |
| **US_ITIN** | ✅ | ✅ | ❌ | Tax IDs |
| **US_PASSPORT** | ✅ | ✅ | ❌ | Passports |
| **UK_NHS** | ✅ | ✅ | ❌ | UK health |
| **UK_NINO** | ✅ | ✅ | ❌ | UK insurance |
| **ADDRESS** | ❌ | ✅ | ❌ | Custom recognizer |
| **CREDIT_CARD_LAST4** | ❌ | ✅ | ❌ | Custom recognizer |
| **RECEIPT_NUMBER** | ❌ | ✅ | ❌ | Custom recognizer |
| **DATE** | ❌ | ✅ | ❌ | Custom recognizer |
| **Faces** | ❌ | ✅ | ❌ | Face detection only |

**Legend**:  
✅ = Detected and redacted  
❌ = Not detected/excluded  
*Commented = Available but disabled in code

---

## Custom Recognizers (Image Only)

These are pattern-based recognizers added via `pii_recognizers.py`:

### 1. Enhanced Phone Recognizer
**Patterns**:
- `\+\d{1,3}[\s\-]?\d{3}[\s\-]\d{3}[\s\-]\d{4}` - International: +1 123-456-7890
- `\(\d{3}\)[\s\-]?\d{3}[\s\-]?\d{4}` - Parentheses: (123) 456-7890
- `\d{3}\.\d{3}\.\d{4}` - Dots: 123.456.7890
- `\d{3}\-\d{3}\-\d{4}` - Dashes: 123-456-7890
- `\d{3}\s\d{3}\s\d{4}` - Spaces: 123 456 7890
- `\b\d{10}\b` - Continuous: 1234567890
- And more variations

### 2. Address Recognizer
**Patterns**:
- `\d{1,6}\s+(?:[A-Z][a-z]+\s+){1,5}(?:Street|Avenue|Boulevard|Road|...)` 
- Example: "801 West End Avenue"
- ZIP codes: `\b\d{5}(?:\-\d{4})?\b`
- City/State: `[A-Z][a-z]+,\s*[A-Z]{2}\s+\d{5}`

### 3. Credit Card Last 4 Recognizer
**Patterns**:
- `(?:Mastercard|Visa|Amex)[\s\-]+\d{4}` - Card type + last 4
- `\*{4}\s?\*{4}\s?\*{4}\s?\d{4}` - Masked format
- Example: "Mastercard - 4242"

### 4. Receipt Number Recognizer
**Patterns**:
- `\d{4}[A-Z]\d{3}\-\d{4}` - Invoice format: 1234A567-0025
- `(?:receipt|invoice)[\s#:]*\d{4}\-\d{4}` - Receipt: 1234-5678

### 5. EIN Recognizer
**Patterns**:
- `(?:US\s+)?EIN[\s:]+\d{2}\-\d{7}` - US EIN 87-4436547
- `\b\d{2}\-\d{7}\b` - Standalone: 87-4436547

### 6. Context-Aware Name Recognizer
**Patterns**:
- `(?:Bill\s+to|From|Name)\s*:?\s*([A-Z][a-z]+\s+[A-Z][a-z]+)`
- Example: "Bill to: John Doe"

### 7. Date Recognizer
**Patterns**:
- `\b\d{1,2}/\d{1,2}/\d{4}\b` - MM/DD/YYYY
- `(?:January|February|...)\s+\d{1,2},\s+\d{4}` - November 4, 2025

---

## Complete Comparison Table

### Text Redaction Entities

```python
entities = [
    "CREDIT_CARD",           # Credit cards
    "CRYPTO",                # Bitcoin addresses  
    "EMAIL_ADDRESS",         # Emails
    "IBAN_CODE",             # International bank accounts
    "IP_ADDRESS",            # IP addresses
    "NRP",                   # Nationality/religion/politics
    "LOCATION",              # Cities, countries
    "PHONE_NUMBER",          # Phone numbers
    "MEDICAL_LICENSE",       # Medical licenses
    "US_BANK_NUMBER",        # Bank accounts
    "US_DRIVER_LICENSE",     # Driver's licenses
    "US_ITIN",               # Taxpayer IDs
    "US_PASSPORT",           # Passports
    "US_SSN",                # Social Security
    "UK_NHS",                # UK health
    "UK_NINO"                # UK insurance
]

# Commented out (available but not used):
# "DATE_TIME", "PERSON", "URL"
# International: ES_NIF, IT_FISCAL_CODE, SG_NRIC_FIN, AU_ABN, IN_PAN, etc.
```

**Total**: 16 entities (14 active + 2 commented)

---

### Image Redaction Entities

```python
# From get_aggressive_entities() in pii_recognizers.py
entities = [
    # Standard Presidio (14 types)
    "EMAIL_ADDRESS",
    "PHONE_NUMBER",
    "CREDIT_CARD",
    "US_SSN",
    "IBAN_CODE",
    "IP_ADDRESS",
    "MEDICAL_LICENSE",
    "US_BANK_NUMBER",
    "US_DRIVER_LICENSE",
    "US_ITIN",
    "US_PASSPORT",
    "UK_NHS",
    "UK_NINO",
    "NRP",
    "PERSON",              # ✅ Enabled (unlike text)
    "URL",                 # ✅ Enabled (unlike text)
    
    # Custom entities (6 types)
    "ADDRESS",             # Street addresses (custom recognizer)
    "CREDIT_CARD_LAST4",   # Last 4 digits (custom recognizer)
    "US_EIN",              # Tax IDs (custom recognizer)
    "LOCATION",            # Geographic locations
    "RECEIPT_NUMBER",      # Invoice/order numbers (custom recognizer)
    "DATE"                 # Date patterns (custom recognizer)
]
```

**Total**: 20 entities + 7 custom pattern recognizers

**Plus**:
- ✅ Face detection (OpenCV + face_recognition)
- ✅ 45x45 Gaussian blur on faces

---

### PDF Redaction Entities

```python
# Conservative list from utils.py lines 905-911
entities = [
    "EMAIL_ADDRESS",       # Emails
    "PHONE_NUMBER",        # Phones
    "PERSON",              # Names
    "CREDIT_CARD",         # Card numbers
    "US_SSN",              # Social Security
    "US_EIN"               # Tax IDs (added for business docs)
]
```

**Total**: 6 entities only

**Explicitly Excluded**:
- ❌ ADDRESS (would redact business addresses)
- ❌ DATE / DATE_TIME (would redact invoice dates)
- ❌ LOCATION (would redact city names)
- ❌ RECEIPT_NUMBER (invoice numbers needed)
- ❌ All international IDs
- ❌ URLs, IPs, etc.

---

## Entity Coverage Venn Diagram

```
┌─────────────────────────────────────────────────────┐
│ TEXT (16 entities)                                  │
│  ├─ CRYPTO (unique to text)                         │
│  ├─ All in PDF/Image ✓                              │
│  └─ No PERSON, DATE_TIME, URL (commented out)       │
└─────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────┐
│ IMAGE (20+ entities + 7 custom)                     │
│  ├─ PERSON ✅ (enabled, unlike text)                │
│  ├─ URL ✅ (enabled, unlike text)                   │
│  ├─ ADDRESS, CREDIT_CARD_LAST4, EIN (custom)        │
│  ├─ RECEIPT_NUMBER, DATE, LOCATION (custom)         │
│  ├─ FACES (unique to images)                        │
│  └─ Most comprehensive                              │
└─────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────┐
│ PDF (6 core entities)                               │
│  ├─ EMAIL, PHONE, PERSON, CREDIT_CARD, SSN          │
│  ├─ US_EIN (unique addition)                        │
│  └─ Most selective (preserves business data)        │
└─────────────────────────────────────────────────────┘
```

---

## Why the Differences?

### Text: Broad Coverage, Low False Positives

- Direct text input (no OCR errors)
- High accuracy detection possible
- Can use ALL Presidio entities safely
- Placeholders preserve context
- User sees what was redacted (`[EMAIL]`)

### Image: Maximum Protection, Visual Format

- OCR can misread text (some false positives acceptable)
- Visual format allows irreversible redaction (black pixels)
- Custom patterns catch what NLP misses
- Includes face detection (privacy)
- Better to over-redact than leak PII

### PDF: Business-Focused, Selective

- Business documents have important non-PII
- Need invoice numbers, dates, amounts preserved
- High-quality text extraction (no OCR)
- Conservative approach prevents data loss
- Still catches all critical personal PII

---

## Overlap Analysis

### Common to All 3 Formats (5 entities)

These are ALWAYS detected regardless of format:

1. ✅ **EMAIL_ADDRESS**
2. ✅ **PHONE_NUMBER**
3. ✅ **CREDIT_CARD**
4. ✅ **US_SSN**
5. ✅ **PERSON** (text has it commented out, but available)

### Unique to Each Format

**Text Only**:
- CRYPTO (Bitcoin addresses)
- (Potentially: ES_NIF, IT codes, AU codes, IN codes - commented out)

**Image Only**:
- ADDRESS (custom pattern)
- CREDIT_CARD_LAST4 (custom pattern)
- RECEIPT_NUMBER (custom pattern)
- DATE (custom pattern)
- FACES (visual detection)

**PDF Only**:
- Nothing unique (subset of others)

---

## Configuration Examples

### Make All 3 Use Same Entities

```bash
# Set explicit list for consistency
export PII_ENTITIES="EMAIL_ADDRESS,PHONE_NUMBER,PERSON,CREDIT_CARD,US_SSN,US_EIN"

# This overrides defaults for all three types:
# - Text: Will use only these 6 (instead of 16)
# - Image: Will use only these 6 (instead of 20+)
# - PDF: Will use these 6 (same as default)
```

### Make Text More Aggressive

```python
# In ai_functions.py - uncomment lines 71, 77, 80
"DATE_TIME",   # Line 71
"PERSON",      # Line 77
"URL",         # Line 80
```

### Make PDF More Comprehensive

```bash
# Add more entities to PDF
export PII_ENTITIES="EMAIL_ADDRESS,PHONE_NUMBER,PERSON,CREDIT_CARD,US_SSN,US_EIN,LOCATION,DATE_TIME,ADDRESS"
```

---

## Practical Examples

### Scenario 1: User Sends Receipt Image

**Input**: Photo of receipt with name, email, phone, address, amount

**Processing**:
1. **Text prompt**: `"Summarize this receipt"` → No PII, unchanged
2. **Image**: All PII redacted with black boxes (20+ entities + custom + faces)
3. **Result**: AI sees amounts but not PII

### Scenario 2: User Sends PDF Invoice

**Input**: PDF with Bill To address, amounts, dates, vendor name

**Processing**:
1. **Text prompt**: `"What is the total?"` → No PII, unchanged
2. **PDF**: Only names/emails/phones redacted (6 core entities), amounts/dates preserved
3. **Result**: AI sees total amount but not customer name/email

### Scenario 3: User Sends Text with PII

**Input**: `"My email is john@example.com and I live at 123 Main St, New York"`

**Processing**:
1. **Text prompt**: Redacted to `"My email is [EMAIL] and I live at [LOCATION]"`
2. **No images/PDFs**: Text-only processing
3. **Result**: AI sees placeholders, PII protected

---

## Summary

| Format | Entities | Strategy | Best For |
|--------|----------|----------|----------|
| **Text** | 16 types | Comprehensive | Plain text inputs |
| **Image** | 20+ types + faces | Aggressive | Screenshots, photos, scans |
| **PDF** | 6 types | Selective | Business documents |

**Key Insight**: Each format is optimized for its use case. Text and images err on the side of privacy (more entities), while PDFs balance privacy with business data preservation.

---

## Related Files

- **Text redaction**: `ai_functions.py` lines 38-158, `utils.py` lines 255-388
- **Image redaction**: `utils.py` lines 399-553
- **PDF redaction**: `utils.py` lines 833-1054
- **Custom recognizers**: `pii_recognizers.py`

**Source Code**: https://github.com/carrabre/pryv-tee

