# Image PII Redaction with Presidio Image Redactor

## Overview

This system uses [Microsoft Presidio Image Redactor](https://microsoft.github.io/presidio/image-redactor/) with Tesseract OCR to automatically detect and redact Personally Identifiable Information (PII) from images before sending them to AI models. Additionally, OpenCV is used to detect and blur human faces for comprehensive privacy protection.

**Key Features:**
- 🔍 OCR-based text PII detection (emails, phone numbers, SSNs, etc.)
- 👤 Automatic face detection and blurring
- 🎨 Irreversible pixel-level redaction (black rectangles + blur)
- 🔒 Server-side enforcement (always applied)
- 🌐 Multi-provider support (OpenAI, xAI, Anthropic, Gemini)

## 🔒 What Gets Redacted

### 1. Text-Based PII (OCR Detection)

All text in images is extracted via Tesseract OCR and analyzed for these entity types:

#### Financial Information
- **Email addresses**: Text appears as black rectangle
- **Credit cards**: Numbers covered with black box
- **IBAN codes**: Bank codes completely obscured
- **Bank account numbers**: Masked with black rectangle

#### Personal Identifiers
- **Phone numbers**: All formats (US, international)
- **US Social Security Numbers**: XXX-XX-XXXX format
- **US ITIN**: Individual tax IDs
- **US Passports**: 9-digit passport numbers

#### Government IDs
- **US Driver Licenses**: State-specific formats
- **Medical Licenses**: Healthcare professional licenses
- **UK NHS Numbers**: UK health service numbers
- **UK National Insurance**: UK NI numbers

#### Other Sensitive Data
- **IP Addresses**: IPv4 and IPv6
- **Locations**: City names, addresses, geographic info
- **NRP**: Nationality, religious, political group identifiers

**Default: 24 entity types** (same as text redaction)

### 2. Biometric Data (Face Detection)

- **Human faces** detected automatically
- **Gaussian blur** applied (31x31 kernel, irreversible)
- **Minimum size**: 40x40 pixels
- **Detection methods**: 
  - OpenCV Haar Cascades (fast, always available)
  - face_recognition library (more accurate, optional)

## 🎯 How It Works

### Architecture Overview

```
┌─────────────┐
│   Image     │
│  (base64)   │
└──────┬──────┘
       │
       ▼
┌─────────────────────────────┐
│  1. Tesseract OCR           │
│     Extract text from image │
└──────┬──────────────────────┘
       │
       ▼
┌─────────────────────────────┐
│  2. Presidio Analyzer       │
│     Detect PII entities     │
└──────┬──────────────────────┘
       │
       ▼
┌─────────────────────────────┐
│  3. Draw Black Rectangles   │
│     Cover detected PII      │
└──────┬──────────────────────┘
       │
       ▼
┌─────────────────────────────┐
│  4. OpenCV Face Detection   │
│     Find faces in image     │
└──────┬──────────────────────┘
       │
       ▼
┌─────────────────────────────┐
│  5. Gaussian Blur Faces     │
│     Irreversible blur       │
└──────┬──────────────────────┘
       │
       ▼
┌─────────────────────────────┐
│  6. Re-encode as PNG        │
│     Lossless format         │
└──────┬──────────────────────┘
       │
       ▼
┌─────────────┐
│  Redacted   │
│ Image (b64) │
└─────────────┘
```

### Code Flow

```python
# In utils.py - redact_base64_image()

# 1. Decode image
img_bytes = base64.b64decode(b64_img)
image = Image.open(BytesIO(img_bytes)).convert("RGB")

# 2. Build Presidio engines
analyzer = AnalyzerEngine()
ia_engine = ImageAnalyzerEngine(analyzer_engine=analyzer, ocr=TesseractOCR())
redactor = ImageRedactorEngine(image_analyzer_engine=ia_engine)

# 3. Redact text PII
redacted = redactor.redact(
    image,
    fill=(0, 0, 0),  # Black rectangles
    entities=entities,
    score_threshold=0.6,
    ocr_kwargs={"ocr_threshold": 60, "config": "--psm 6", "lang": "eng"},
    language="en"
)

# 4. Detect and blur faces
arr = np.array(redacted)
cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
faces = cascade.detectMultiScale(arr, 1.1, 5, minSize=(40, 40))
for (x, y, w, h) in faces:
    roi = arr[y:y+h, x:x+w]
    roi = cv2.GaussianBlur(roi, (31, 31), 0)
    arr[y:y+h, x:x+w] = roi

# 5. Re-encode
redacted_img = Image.fromarray(arr)
buf = BytesIO()
redacted_img.save(buf, format="PNG")
return base64.b64encode(buf.getvalue()).decode("ascii")
```

## 🛡️ Multi-Layer Protection

Images are redacted at **multiple points** to ensure no unredacted images reach AI providers:

### Layer 1: Entry Point (app.py)
- Images uploaded by users are redacted immediately
- Both `data:` URLs and `https://` URLs processed
- **Location**: `app.py` lines 807-841

### Layer 2: Generic HTTPS Conversion (ai_functions.py)
- When converting remote URLs to inline base64
- Applies to ALL providers
- **Location**: `ai_functions.py` line 254

### Layer 3: Provider-Specific Handlers

**Anthropic** (ai_functions.py lines 491-498)
- Redacts images for Claude models
- Handles both `data:` and `https://` URLs

**Google Gemini** (ai_functions.py lines 605-620)
- Redacts images for Gemini models  
- Handles both `data:` and `https://` URLs

**OpenAI & xAI**
- Protected by Layer 1 and Layer 2

### Coverage Matrix

| Provider | Layer 1 | Layer 2 | Layer 3 | Total |
|----------|---------|---------|---------|-------|
| OpenAI   | ✅      | ✅      | -       | 2x    |
| xAI      | ✅      | ✅      | -       | 2x    |
| Anthropic| ✅      | ✅      | ✅      | 3x    |
| Gemini   | ✅      | ✅      | ✅      | 3x    |

**Result**: No image can bypass redaction for any provider.

## 🔧 Installation & Setup

### 1. Install Tesseract OCR (Required)

**macOS:**
```bash
brew install tesseract
```

**Ubuntu/Debian:**
```bash
sudo apt-get update
sudo apt-get install tesseract-ocr
```

**Windows:**
```bash
choco install tesseract
# Or download from: https://github.com/UB-Mannheim/tesseract/wiki
```

**Verify installation:**
```bash
tesseract --version
# Should show: tesseract 5.x.x
```

### 2. Install Python Dependencies

```bash
pip install -r requirements.txt
```

**Key packages installed:**
- `presidio-image-redactor==0.0.66`
- `presidio-analyzer==2.2.359`
- `pytesseract==0.3.13`
- `opencv-python==4.10.0.84`
- `Pillow==10.4.0`
- `spacy==3.7.6`

### 3. Download SpaCy Model

```bash
python -m spacy download en_core_web_lg
```

### 4. Optional: Enhanced Face Detection

For better face detection accuracy:

```bash
pip install face_recognition
```

**Note**: Requires additional system libraries (dlib). If installation fails, face detection will fall back to OpenCV Haar Cascades.

### 5. Start Server

The server will automatically check for Tesseract at startup:

```bash
python run_local.py
```

**Expected output:**
```
[STARTUP] Tesseract OK: tesseract 5.3.0
 * Running on http://127.0.0.1:5000
```

**If Tesseract is missing:**
```
[STARTUP ERROR] Tesseract OCR not found: ...
[INSTALL] macOS: brew install tesseract
[INSTALL] Ubuntu: sudo apt-get install tesseract-ocr
[INSTALL] Windows: choco install tesseract
```

## ⚙️ Configuration

### Environment Variables

```bash
# PII entity types to detect (comma-separated)
export PII_ENTITIES="EMAIL_ADDRESS,PHONE_NUMBER,CREDIT_CARD,US_SSN,IBAN_CODE,IP_ADDRESS,LOCATION,MEDICAL_LICENSE,US_BANK_NUMBER,US_DRIVER_LICENSE,US_ITIN,US_PASSPORT,UK_NHS,UK_NINO,NRP"

# Detection confidence threshold (0.0 to 1.0)
# Lower = more sensitive (catches more PII, potential false positives)
# Higher = less sensitive (fewer false positives, may miss some PII)
export PII_SCORE_THRESHOLD="0.6"  # default

# Enable debug logging
export FLASK_DEBUG="1"
```

### OCR Configuration

**Built-in settings** (in `utils.py`):

```python
ocr_kwargs={
    "ocr_threshold": 60,      # Minimum OCR confidence (0-100)
    "config": "--psm 6",      # Page Segmentation Mode 6 (uniform text block)
    "lang": "eng"             # Language (English)
}
```

**PSM (Page Segmentation Mode) options:**
- `0` = Orientation and script detection only
- `3` = Fully automatic page segmentation (default)
- `6` = Uniform block of text (best for documents/screenshots)
- `11` = Sparse text (best for images with minimal text)

**To use different PSM mode**, modify `utils.py` line 467:
```python
"config": "--psm 11"  # For sparse text
```

### Face Detection Configuration

**Minimum face size** (line 495):
```python
faces = cascade.detectMultiScale(gray, 1.1, 5, minSize=(40, 40))
                                                    # ^^^^ Change this
```

**Blur intensity** (line 498):
```python
roi = cv2.GaussianBlur(roi, (31, 31), 0)
                          # ^^^^^^^ Larger = more blur
```

## 📋 Examples

### Example 1: Business Card Image

**Original Image Text:**
```
John Smith
CEO, Acme Corp
john.smith@acme.com
(555) 123-4567
```

**After Redaction:**
- Email → Black rectangle
- Phone → Black rectangle
- Face (if present) → Blurred
- Name/Title → Unchanged (PERSON not in default list)

### Example 2: Screenshot with Code

**Original Image Text:**
```
# Database config
DB_HOST = "192.168.1.100"
ADMIN_EMAIL = "admin@server.com"
API_KEY = "sk-1234567890"
```

**After Redaction:**
- IP address → Black rectangle
- Email → Black rectangle
- API_KEY → Unchanged (custom pattern, not in default entities)

### Example 3: Medical Form

**Original Image Text:**
```
Patient: Jane Doe
SSN: 123-45-6789
Phone: (555) 867-5309
NHS: 123 456 7890
```

**After Redaction:**
- SSN → Black rectangle
- Phone → Black rectangle
- NHS number → Black rectangle
- Name → Black rectangle (PERSON enabled by default)

### Example 4: Photo with Face

**Original Image:**
- Person's face clearly visible
- Text: "Contact: user@example.com"

**After Redaction:**
- Face → Gaussian blur (irreversible)
- Email → Black rectangle

## 🧪 Testing

### Quick Test

```bash
# Run basic redaction test
python tests/test_basic_redaction.py

# Opens two images:
# - test_original.png (PII visible)
# - test_redacted.png (PII covered with black boxes)
```

### Visual Comparison Test

```bash
# Run comprehensive visual test
python tests/test_visual_comparison.py

# Creates side-by-side comparison:
# - visual_test_comparison.png
#   Left: Original with PII
#   Right: Redacted (black boxes)
```

### Performance Test

```bash
# Measure redaction speed
python tests/test_performance.py

# Output:
# Average: 1.5s per image
# Min: 1.2s
# Max: 2.1s
```

### API Integration Test

```bash
# Start server first
python run_local.py

# In another terminal:
python tests/test_api_integration.py

# Tests all 4 providers:
# ✅ OpenAI: Image redacted
# ✅ xAI: Image redacted
# ✅ Anthropic: Image redacted
# ✅ Gemini: Image redacted
```

**See `TESTING_QUICKSTART.md` for detailed testing guide.**

## 🐛 Troubleshooting

### Issue: Text PII Not Detected

**Possible causes:**
1. OCR not reading text correctly
2. Entity type not in enabled list
3. Confidence threshold too high
4. Text orientation/quality issues

**Solutions:**
```bash
# Test OCR directly on your image
tesseract your_image.png stdout

# If text appears, check entity list
export PII_ENTITIES="EMAIL_ADDRESS,PHONE_NUMBER,..."  # Add missing types

# Lower confidence threshold
export PII_SCORE_THRESHOLD="0.4"  # More sensitive

# Try different PSM mode (edit utils.py)
"config": "--psm 11"  # For sparse text
```

### Issue: Faces Not Blurred

**Possible causes:**
1. OpenCV not installed
2. Face too small (< 40x40 pixels)
3. Face at angle/partially obscured
4. Low image quality

**Solutions:**
```bash
# Check OpenCV installation
python -c "import cv2; print(cv2.__version__)"

# Lower minimum face size (edit utils.py line 495)
faces = cascade.detectMultiScale(gray, 1.1, 5, minSize=(30, 30))

# Install face_recognition for better accuracy
pip install face_recognition
```

### Issue: Redaction Too Slow

**Symptoms:**
- Processing > 5 seconds per image
- High CPU usage

**Solutions:**
1. **Reduce image resolution** before sending:
   ```python
   from PIL import Image
   img = Image.open("large.jpg")
   img.thumbnail((1024, 1024))  # Resize to max 1024px
   ```

2. **Reduce entity types**:
   ```bash
   # Only check critical types
   export PII_ENTITIES="EMAIL_ADDRESS,PHONE_NUMBER,US_SSN"
   ```

3. **Increase confidence threshold**:
   ```bash
   export PII_SCORE_THRESHOLD="0.7"  # Faster, fewer checks
   ```

4. **Disable face detection** (edit utils.py):
   ```python
   # Comment out face detection section (lines 474-503)
   ```

### Issue: Request Rejected with IMAGE_REDACTION_FAILED

**Meaning**: Redaction encountered an error and request was blocked for privacy.

**Common causes:**
```json
{
  "error": "Image PII redaction failed: Failed to decode image",
  "code": "IMAGE_REDACTION_FAILED"
}
```

**Solutions:**
1. **Invalid base64**: Check image encoding
   ```python
   # Valid base64 check
   import base64
   try:
       base64.b64decode(your_b64_string, validate=True)
   except:
       print("Invalid base64")
   ```

2. **Corrupted image**: Verify image format
   ```python
   from PIL import Image
   from io import BytesIO
   Image.open(BytesIO(image_bytes))  # Should not raise
   ```

3. **Missing Tesseract**: Server startup should catch this
   ```bash
   tesseract --version  # Must work
   ```

4. **Unsupported format**: Convert to PNG/JPEG
   ```python
   img.save(buf, format='PNG')  # Force PNG
   ```

### Issue: Over-Redaction

**Symptom**: Too much text is blacked out (false positives)

**Solution**: Increase confidence threshold
```bash
export PII_SCORE_THRESHOLD="0.75"  # Stricter matching
```

**Or**: Remove overly broad entity types
```bash
# Remove LOCATION if causing issues
export PII_ENTITIES="EMAIL_ADDRESS,PHONE_NUMBER,CREDIT_CARD,US_SSN"
```

### Issue: Under-Redaction

**Symptom**: Some PII is not being redacted

**Solution**: Lower confidence threshold
```bash
export PII_SCORE_THRESHOLD="0.4"  # More sensitive
```

**Or**: Add more entity types
```bash
export PII_ENTITIES="EMAIL_ADDRESS,PHONE_NUMBER,CREDIT_CARD,US_SSN,PERSON,DATE_TIME"
```

## 📊 Performance Benchmarks

### Typical Performance

| Image Type | Size | Resolution | Time | Faces | Text PII |
|------------|------|------------|------|-------|----------|
| Screenshot | 100KB | 800x600 | 1.2s | 0 | 3 emails |
| Photo | 500KB | 1920x1080 | 2.5s | 2 | 0 |
| Business Card | 200KB | 600x400 | 1.5s | 1 | 5 items |
| Document Scan | 1MB | 2480x3508 | 4.2s | 0 | 15 items |

**Hardware**: MacBook Pro M1, 16GB RAM  
**Settings**: Default configuration

### Optimization Tips

1. **Resize large images**:
   ```python
   # Before sending, resize to reasonable size
   max_dimension = 1920
   if img.width > max_dimension or img.height > max_dimension:
       img.thumbnail((max_dimension, max_dimension))
   ```

2. **Reduce entity types** for faster processing:
   ```bash
   # Financial only
   export PII_ENTITIES="CREDIT_CARD,US_BANK_NUMBER,IBAN_CODE,US_SSN"
   ```

3. **Skip face detection** if not needed (edit code)

4. **Use faster OCR settings** (edit utils.py):
   ```python
   "ocr_threshold": 70,  # Higher = faster (less text checked)
   ```

## 🔒 Security & Privacy

### Privacy Guarantees

✅ **Server-side enforcement**: Always applied, no opt-out  
✅ **Multi-layer protection**: Redundant redaction at multiple points  
✅ **Pixel-level destruction**: Black rectangles destroy original pixels  
✅ **Irreversible blur**: Gaussian blur cannot be undone  
✅ **Lossless format**: PNG preserves redactions  
✅ **Error handling**: Rejects request if redaction fails  

### What Happens on Failure

If redaction fails for any reason:
```json
{
  "error": "Image PII redaction failed: <reason>",
  "code": "IMAGE_REDACTION_FAILED"
}
```

**Request is rejected** - no unredacted image is sent to AI.

### Limitations

❌ **Handwritten text**: OCR accuracy varies  
❌ **Low quality images**: May miss text  
❌ **Artistic text**: Stylized fonts may not be detected  
❌ **Encrypted data**: Cannot detect encrypted PII  
❌ **Embedded metadata**: EXIF data not redacted (only pixels)  

### Best Practices

1. **Test with real data**: Verify detection accuracy for your use case
2. **Monitor logs**: Check what's being detected
3. **Adjust thresholds**: Balance false positives vs missed PII
4. **Combine with text redaction**: Use both image and text redaction
5. **Regular audits**: Review redaction quality periodically

## 📚 Technical Details

### Presidio Image Redactor Architecture

```
ImageRedactorEngine
    ├── ImageAnalyzerEngine
    │   ├── AnalyzerEngine (text PII detection)
    │   └── TesseractOCR (text extraction)
    └── redact() method
        ├── OCR → Extract text with coordinates
        ├── Analyze → Detect PII in text
        ├── Map → Map PII to bounding boxes
        └── Redact → Draw black rectangles
```

### OCR Process

1. **Image preprocessing** (automatic):
   - Convert to grayscale
   - Binarization (if needed)
   - Noise reduction

2. **Text extraction** (Tesseract):
   - PSM mode determines segmentation
   - OCR confidence per word
   - Bounding box coordinates returned

3. **PII detection** (Presidio):
   - Extracted text analyzed
   - Entity positions mapped
   - Confidence scores calculated

4. **Redaction** (PIL):
   - Draw black rectangles at coordinates
   - Pixel values set to (0, 0, 0)
   - Original pixels destroyed

### Face Detection Process

1. **Grayscale conversion**:
   ```python
   gray = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)
   ```

2. **Haar Cascade detection**:
   ```python
   cascade = cv2.CascadeClassifier(...)
   faces = cascade.detectMultiScale(gray, 1.1, 5, minSize=(40, 40))
   ```

3. **Gaussian blur** (irreversible):
   ```python
   roi = cv2.GaussianBlur(roi, (31, 31), 0)
   ```

4. **Paste back**:
   ```python
   arr[y:y+h, x:x+w] = roi
   ```

## 📖 Related Documentation

- `TEXT_PII_REDACTION_README.md` - Text PII redaction guide
- `TEST_IMAGE_REDACTION.md` - Comprehensive testing guide
- `TESTING_QUICKSTART.md` - Quick testing guide
- [Presidio Image Redactor Docs](https://microsoft.github.io/presidio/image-redactor/)
- [Tesseract Documentation](https://tesseract-ocr.github.io/)
- [OpenCV Face Detection](https://docs.opencv.org/master/db/d28/tutorial_cascade_classifier.html)

## 🆘 Support

### Common Questions

**Q: Does this work on PDFs?**  
A: PDFs have separate redaction in `utils.py` (lines 481-651). Images extracted from PDFs are also redacted.

**Q: Can I disable image redaction?**  
A: No. It's enforced server-side for privacy. Removing the code would require modifying 4+ files.

**Q: How accurate is the OCR?**  
A: Tesseract 5.x has ~95% accuracy on clear text. Lower for handwriting, artistic fonts, or low quality images.

**Q: Can I redact only faces, not text?**  
A: Not recommended. You'd need to modify `redact_base64_image()` to skip OCR redaction.

**Q: Does this work in production/Docker?**  
A: Yes, but ensure Tesseract is installed in your container:
```dockerfile
RUN apt-get update && apt-get install -y tesseract-ocr
```

**Q: What's the maximum image size?**  
A: Limited by `MAX_CONTENT_LENGTH` in `app.py` (40 MiB). Recommend < 5 MB for performance.

---

**Implementation Files:**
- `utils.py` lines 399-520: Core redaction function
- `app.py` lines 807-841: Entry point redaction
- `ai_functions.py` lines 240-264, 471-503, 578-627: Provider-specific redaction

**Version**: Presidio Image Redactor 0.0.66, Tesseract 5.x, OpenCV 4.10.0

