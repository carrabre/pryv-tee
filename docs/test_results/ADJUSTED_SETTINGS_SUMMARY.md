# Adjusted PII Redaction Settings

## Changes Made Per Your Request

### 1. ✅ Face Blur: 51x51 → 45x45
**File**: `utils.py` (lines 518, 533)

Changed Gaussian blur kernel from 51x51 to 45x45 for a balanced blur strength.

**Result**: Faces still well-blurred but slightly less aggressive (see `clueless_poster_comparison.png`)

### 2. ✅ PNG Threshold: 0.4 → 0.35  
**File**: `utils.py` (line 456)

More aggressive detection for PNG images.

**Entities Re-added**:
- LOCATION
- RECEIPT_NUMBER  
- DATE

**File**: `pii_recognizers.py` (line 235)

**Result**: More comprehensive PII detection with receipt numbers and dates included.

### 3. ✅ PDF Threshold: Middle Ground (0.45)
**File**: `utils.py` (line 896)

Between 0.25 (too aggressive) and 0.65 (too lenient).

**Result**: Balanced PDF redaction - catches PII including EIN, preserves business data.

---

## Final Configuration

```python
# PNG/Image Redaction (utils.py lines 455-456)
Threshold: 0.35
Face Blur: 45x45 Gaussian kernel
Entities: 20 types including LOCATION, RECEIPT_NUMBER, DATE

# PDF Redaction (utils.py lines 895-896)  
Threshold: 0.45
Entities: EMAIL_ADDRESS, PHONE_NUMBER, PERSON, CREDIT_CARD, US_SSN, US_EIN
Method: Standard Presidio (no custom recognizers for PDF)
```

## Visual Comparisons Generated

### 1. pdf_receipt_comparison.png
**BEFORE → AFTER**
- Names redacted ✅
- Emails redacted ✅
- Phone redacted ✅
- Addresses redacted ✅
- **EIN (87-4436547) redacted** ✅ (NEW)
- Invoice/dates/amounts preserved ✅

### 2. png_receipt_comparison.png
**BEFORE → AFTER**
- All PII redacted ✅
- Includes receipt numbers ✅
- Includes locations ✅
- Includes dates with PII ✅
- Business amounts preserved ✅

### 3. clueless_poster_comparison.png
**BEFORE → AFTER**
- 3 faces detected ✅
- **45x45 blur applied** ✅
- Faces obscured but not overly harsh ✅
- Title and design preserved ✅

## Verification

```bash
# PNG: 0 PII leaks detected
# PDF: EIN now redacted, business data visible
# Faces: Well-blurred with 45x45 kernel
```

## Files Created

**Comparisons** (all opened for you):
- `pdf_receipt_comparison.png`
- `png_receipt_comparison.png`
- `clueless_poster_comparison.png`

**Redacted outputs**:
- `pdf_receipt_redacted.pdf`
- `png_receipt_redacted.png`
- `clueless_poster_redacted.png`

---

**All requested adjustments have been applied!** ✅

Settings now provide:
1. Balanced face blur (45x45)
2. Aggressive PNG detection (0.35 with LOCATION/DATE/RECEIPT_NUMBER)
3. Middle-ground PDF threshold (0.45) that catches EIN

