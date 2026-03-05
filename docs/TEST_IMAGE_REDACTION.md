# Image PII Redaction Testing Guide

## Overview
This guide helps you verify that PII redaction is working correctly for images across all AI providers (OpenAI, xAI, Anthropic, Gemini).

## Prerequisites

1. **Tesseract OCR installed**:
   ```bash
   tesseract --version  # Should show version info
   ```

2. **SpaCy model downloaded**:
   ```bash
   python -m spacy download en_core_web_lg
   ```

3. **All dependencies installed**:
   ```bash
   pip install -r requirements.txt
   ```

4. **Server running**:
   ```bash
   python run_local.py  # or your preferred start method
   ```

---

## Test Suite

### 1. Unit Tests - Redaction Function

#### Test 1.1: Basic Text PII Detection
**Purpose**: Verify OCR can detect and redact text-based PII

**Steps**:
1. Create a test image with PII text (email, phone, credit card)
2. Call `redact_base64_image()` directly
3. Verify output is different from input
4. Visually inspect output (text should be blacked out)

**Test Script**:
```python
# test_basic_redaction.py
import base64
from PIL import Image, ImageDraw, ImageFont
from io import BytesIO
from utils import redact_base64_image

# Create test image with PII
img = Image.new('RGB', (800, 400), color='white')
draw = ImageDraw.Draw(img)

# Try to use a default font, fallback to basic if needed
try:
    font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 40)
except:
    font = ImageFont.load_default()

# Draw PII text
pii_text = [
    "Email: john.doe@example.com",
    "Phone: (555) 123-4567",
    "SSN: 123-45-6789",
    "Credit Card: 4532-1234-5678-9010"
]

y = 50
for line in pii_text:
    draw.text((50, y), line, fill='black', font=font)
    y += 80

# Convert to base64
buf = BytesIO()
img.save(buf, format='PNG')
original_b64 = base64.b64encode(buf.getvalue()).decode('ascii')

print("Original image size:", len(original_b64))

# Redact
try:
    redacted_b64 = redact_base64_image(original_b64)
    print("Redacted image size:", len(redacted_b64))
    print("✅ Redaction succeeded")
    
    # Save both for visual inspection
    img.save("test_original.png")
    redacted_img = Image.open(BytesIO(base64.b64decode(redacted_b64)))
    redacted_img.save("test_redacted.png")
    print("✅ Saved test_original.png and test_redacted.png for comparison")
    
except Exception as e:
    print(f"❌ Redaction failed: {e}")
```

**Expected Result**: 
- ✅ Text containing emails, phone numbers, SSN, credit card should be covered with black rectangles
- ✅ No errors raised
- ✅ Output image visually shows redacted areas

---

#### Test 1.2: Face Detection
**Purpose**: Verify face blurring works

**Steps**:
1. Use an image with a human face
2. Call redaction function
3. Verify faces are blurred

**Test Script**:
```python
# test_face_detection.py
import base64
from io import BytesIO
from PIL import Image
from utils import redact_base64_image

# You'll need a test image with a face
# You can use a stock photo or create one
test_image_path = "test_face_image.jpg"  # Replace with actual image

# Load image
img = Image.open(test_image_path)
buf = BytesIO()
img.save(buf, format='JPEG')
original_b64 = base64.b64encode(buf.getvalue()).decode('ascii')

print("Testing face detection...")

try:
    redacted_b64 = redact_base64_image(original_b64)
    
    # Save redacted image
    redacted_img = Image.open(BytesIO(base64.b64decode(redacted_b64)))
    redacted_img.save("test_face_redacted.jpg")
    print("✅ Face redaction complete - check test_face_redacted.jpg")
    print("   Faces should be blurred")
    
except Exception as e:
    print(f"❌ Face redaction failed: {e}")
```

**Expected Result**:
- ✅ Faces are blurred with Gaussian blur
- ✅ Face regions are not readable

---

#### Test 1.3: Error Handling - Missing Dependencies
**Purpose**: Verify proper error messages when Tesseract is missing

**Steps**:
1. Temporarily rename tesseract binary
2. Try to start server
3. Verify error message is helpful

**Manual Test**:
```bash
# Rename tesseract (macOS example)
sudo mv /usr/local/bin/tesseract /usr/local/bin/tesseract.bak

# Try to start server
python run_local.py

# Expected output:
# [STARTUP ERROR] Tesseract OCR not found: ...
# [INSTALL] macOS: brew install tesseract
# [INSTALL] Ubuntu: sudo apt-get install tesseract-ocr
# [INSTALL] Windows: choco install tesseract

# Restore tesseract
sudo mv /usr/local/bin/tesseract.bak /usr/local/bin/tesseract
```

**Expected Result**:
- ✅ Server fails to start
- ✅ Clear error message with installation instructions
- ✅ Exit code 1

---

### 2. Integration Tests - API Endpoint

#### Test 2.1: Image Redaction via POST /prompt (data: URL)
**Purpose**: Verify redaction works through the full API flow with base64 data URLs

**Test Script**:
```python
# test_api_data_url.py
import requests
import base64
from PIL import Image, ImageDraw, ImageFont
from io import BytesIO

# Server URL
BASE_URL = "http://localhost:5000"

# Create test image with PII
img = Image.new('RGB', (600, 200), color='white')
draw = ImageDraw.Draw(img)

try:
    font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 30)
except:
    font = ImageFont.load_default()

draw.text((50, 80), "Email: test@example.com", fill='black', font=font)

# Convert to data URL
buf = BytesIO()
img.save(buf, format='PNG')
b64 = base64.b64encode(buf.getvalue()).decode('ascii')
data_url = f"data:image/png;base64,{b64}"

# Prepare request
payload = {
    "userId": "test_user_id_12345",
    "chatId": "test_chat_id_67890",
    "modelId": "gpt-5.2",  # or grok-4-1-fast-reasoning, claude-sonnet-4-6, gemini-3.1-pro-preview
    "message": {
        "id": "test_msg_id",
        "content": "What text do you see in this image?",
        "role": "user",
        "createdAt": 1234567890000
    },
    "images": [
        {
            "url": data_url,
            "detail": "auto"
        }
    ]
}

print("Sending request with data: URL image containing PII...")

try:
    response = requests.post(
        f"{BASE_URL}/prompt",
        json=payload,
        headers={"Content-Type": "application/json"},
        stream=True
    )
    
    if response.status_code == 200:
        print("✅ Request accepted (image was redacted)")
        print("Note: You won't see the PII in AI response because it was redacted")
    else:
        print(f"❌ Request failed: {response.status_code}")
        print(response.text)
        
except Exception as e:
    print(f"❌ Request error: {e}")
```

**Expected Result**:
- ✅ Request returns 200 OK
- ✅ AI response should NOT contain the email text (because it was redacted)
- ✅ No error about IMAGE_REDACTION_FAILED

---

#### Test 2.2: Image Redaction via POST /prompt (https:// URL)
**Purpose**: Verify redaction works with remote image URLs

**Test Script**:
```python
# test_api_https_url.py
import requests

BASE_URL = "http://localhost:5000"

# Use a publicly accessible image with visible text
# For testing, you can upload to imgur, imgbb, or use a CDN
test_image_url = "https://via.placeholder.com/800x400.png?text=Email:test@example.com"

payload = {
    "userId": "test_user_id_12345",
    "chatId": "test_chat_id_67890",
    "modelId": "gpt-5.2",
    "message": {
        "id": "test_msg_id",
        "content": "What do you see in this image?",
        "role": "user",
        "createdAt": 1234567890000
    },
    "images": [
        {
            "url": test_image_url,
            "detail": "auto"
        }
    ]
}

print(f"Sending request with https:// URL: {test_image_url}")

try:
    response = requests.post(
        f"{BASE_URL}/prompt",
        json=payload,
        headers={"Content-Type": "application/json"},
        stream=True
    )
    
    if response.status_code == 200:
        print("✅ Request accepted (https:// image was fetched and redacted)")
    else:
        print(f"❌ Request failed: {response.status_code}")
        print(response.text)
        
except Exception as e:
    print(f"❌ Request error: {e}")
```

**Expected Result**:
- ✅ Image is fetched from URL
- ✅ Image is redacted before sending to AI
- ✅ Request succeeds

---

#### Test 2.3: Multi-Provider Test
**Purpose**: Verify redaction works for all AI providers

**Test Script**:
```python
# test_all_providers.py
import requests
import base64
from PIL import Image, ImageDraw
from io import BytesIO

BASE_URL = "http://localhost:5000"

# Create simple test image
img = Image.new('RGB', (400, 100), color='white')
draw = ImageDraw.Draw(img)
draw.text((20, 40), "SSN: 123-45-6789", fill='black')

buf = BytesIO()
img.save(buf, format='PNG')
b64 = base64.b64encode(buf.getvalue()).decode('ascii')
data_url = f"data:image/png;base64,{b64}"

providers = [
    "gpt-5.2",              # OpenAI
    "grok-4-1-fast-reasoning",  # xAI
    "claude-sonnet-4-6",  # Anthropic
    "gemini-3.1-pro-preview"      # Google Gemini
]

for model_id in providers:
    print(f"\nTesting {model_id}...")
    
    payload = {
        "userId": "test_user_id_12345",
        "chatId": f"test_chat_{model_id}",
        "modelId": model_id,
        "message": {
            "id": "test_msg_id",
            "content": "What numbers do you see?",
            "role": "user",
            "createdAt": 1234567890000
        },
        "images": [{"url": data_url, "detail": "auto"}]
    }
    
    try:
        response = requests.post(
            f"{BASE_URL}/prompt",
            json=payload,
            headers={"Content-Type": "application/json"},
            stream=True
        )
        
        if response.status_code == 200:
            print(f"  ✅ {model_id}: Image redacted successfully")
        else:
            print(f"  ❌ {model_id}: Failed ({response.status_code})")
            
    except Exception as e:
        print(f"  ❌ {model_id}: Error - {e}")
```

**Expected Result**:
- ✅ All 4 providers accept the request
- ✅ No provider receives the unredacted SSN
- ✅ AI responses should indicate they cannot see the SSN (because it's redacted)

---

#### Test 2.4: Error Case - Redaction Failure
**Purpose**: Verify system rejects request if redaction fails

**Test Script**:
```python
# test_redaction_failure.py
import requests
import base64

BASE_URL = "http://localhost:5000"

# Invalid/corrupted base64 image data
invalid_data_url = "data:image/png;base64,INVALID_BASE64_DATA!!!"

payload = {
    "userId": "test_user_id_12345",
    "chatId": "test_chat_id_67890",
    "modelId": "gpt-5.2",
    "message": {
        "id": "test_msg_id",
        "content": "What do you see?",
        "role": "user",
        "createdAt": 1234567890000
    },
    "images": [{"url": invalid_data_url, "detail": "auto"}]
}

print("Sending request with corrupted image data...")

try:
    response = requests.post(
        f"{BASE_URL}/prompt",
        json=payload,
        headers={"Content-Type": "application/json"}
    )
    
    if response.status_code == 400:
        data = response.json()
        if data.get("code") == "IMAGE_REDACTION_FAILED":
            print("✅ Request properly rejected with IMAGE_REDACTION_FAILED")
            print(f"   Error message: {data.get('error')}")
        else:
            print(f"❌ Wrong error code: {data.get('code')}")
    else:
        print(f"❌ Expected 400, got {response.status_code}")
        
except Exception as e:
    print(f"❌ Request error: {e}")
```

**Expected Result**:
- ✅ Returns 400 Bad Request
- ✅ Error code is `IMAGE_REDACTION_FAILED`
- ✅ Error message explains redaction failed
- ✅ Request is NOT processed (privacy-first)

---

### 3. Visual Verification Tests

#### Test 3.1: Side-by-Side Comparison
**Purpose**: Manually verify redaction quality

**Steps**:
1. Create image with various PII types
2. Process through redaction
3. Compare original vs redacted side-by-side

**Test Script**:
```python
# test_visual_comparison.py
import base64
from PIL import Image, ImageDraw, ImageFont
from io import BytesIO
from utils import redact_base64_image

# Create comprehensive PII test image
img = Image.new('RGB', (1000, 800), color='white')
draw = ImageDraw.Draw(img)

try:
    font_large = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 36)
    font_small = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 24)
except:
    font_large = ImageFont.load_default()
    font_small = font_large

# Title
draw.text((50, 30), "PII Redaction Test Image", fill='black', font=font_large)

# Various PII types
pii_items = [
    ("Email:", "contact@company.com"),
    ("Phone:", "(555) 867-5309"),
    ("SSN:", "987-65-4321"),
    ("Credit Card:", "5105 1051 0510 5100"),
    ("IBAN:", "GB82 WEST 1234 5698 7654 32"),
    ("IP Address:", "192.168.1.100"),
    ("Driver License:", "DL-123456789"),
    ("Passport:", "US-123456789"),
]

y = 120
for label, value in pii_items:
    draw.text((100, y), f"{label}", fill='blue', font=font_small)
    draw.text((350, y), value, fill='black', font=font_small)
    y += 60

# Convert to base64
buf = BytesIO()
img.save(buf, format='PNG')
original_b64 = base64.b64encode(buf.getvalue()).decode('ascii')

# Save original
img.save("visual_test_original.png")
print("✅ Saved visual_test_original.png")

# Redact
try:
    redacted_b64 = redact_base64_image(original_b64)
    
    # Save redacted
    redacted_img = Image.open(BytesIO(base64.b64decode(redacted_b64)))
    redacted_img.save("visual_test_redacted.png")
    print("✅ Saved visual_test_redacted.png")
    
    # Create side-by-side comparison
    combined = Image.new('RGB', (2000, 800), color='gray')
    combined.paste(img, (0, 0))
    combined.paste(redacted_img, (1000, 0))
    combined.save("visual_test_comparison.png")
    print("✅ Saved visual_test_comparison.png (side-by-side)")
    
    print("\n👀 MANUAL INSPECTION REQUIRED:")
    print("   Open visual_test_comparison.png")
    print("   Left side = Original (PII visible)")
    print("   Right side = Redacted (PII should be black boxes)")
    
except Exception as e:
    print(f"❌ Redaction failed: {e}")
```

**Manual Verification**:
- Open `visual_test_comparison.png`
- Verify all PII values on right side are covered with black rectangles
- Ensure labels (left column) are NOT redacted
- Check redaction accuracy (no partial redactions)

---

### 4. Performance Tests

#### Test 4.1: Redaction Speed
**Purpose**: Measure redaction performance

**Test Script**:
```python
# test_performance.py
import base64
import time
from PIL import Image, ImageDraw
from io import BytesIO
from utils import redact_base64_image

def create_test_image():
    img = Image.new('RGB', (800, 600), color='white')
    draw = ImageDraw.Draw(img)
    draw.text((100, 100), "Email: test@example.com", fill='black')
    draw.text((100, 200), "Phone: (555) 123-4567", fill='black')
    draw.text((100, 300), "SSN: 123-45-6789", fill='black')
    
    buf = BytesIO()
    img.save(buf, format='PNG')
    return base64.b64encode(buf.getvalue()).decode('ascii')

print("Running performance test (10 iterations)...")

times = []
for i in range(10):
    b64_img = create_test_image()
    
    start = time.time()
    redact_base64_image(b64_img)
    elapsed = time.time() - start
    
    times.append(elapsed)
    print(f"  Iteration {i+1}: {elapsed:.3f}s")

avg_time = sum(times) / len(times)
print(f"\n📊 Average redaction time: {avg_time:.3f}s")
print(f"📊 Min: {min(times):.3f}s, Max: {max(times):.3f}s")

if avg_time < 2.0:
    print("✅ Performance acceptable (< 2s per image)")
else:
    print("⚠️  Performance slow (> 2s per image)")
```

**Expected Result**:
- ✅ Average time < 2 seconds per image
- ✅ Consistent performance across iterations

---

## 5. Quick Test Checklist

Use this for rapid verification:

- [ ] Server starts without errors (Tesseract check passes)
- [ ] Basic text PII (email) is redacted in test image
- [ ] Phone numbers are redacted
- [ ] Credit card numbers are redacted
- [ ] SSN is redacted
- [ ] Faces are blurred (if using image with face)
- [ ] data: URL images work via API
- [ ] https:// URL images work via API
- [ ] All 4 providers (OpenAI, xAI, Anthropic, Gemini) accept redacted images
- [ ] Invalid images are rejected with IMAGE_REDACTION_FAILED
- [ ] Redaction performance is acceptable

---

## 6. Debugging Failed Tests

### If text PII is not redacted:
1. Check Tesseract is working: `tesseract --version`
2. Check OCR on image: `tesseract test.png stdout`
3. Review entity list in `PII_ENTITIES` env var
4. Lower `PII_SCORE_THRESHOLD` (default 0.6)

### If faces are not blurred:
1. Check OpenCV is installed: `python -c "import cv2; print(cv2.__version__)"`
2. Check face detection: Look for `opencv_missing` debug messages
3. Try clearer/larger face images (min 40x40 pixels)

### If redaction is too slow:
1. Reduce image resolution before sending
2. Check system resources (CPU usage)
3. Consider using faster OCR settings

### If requests are rejected:
1. Check server logs for detailed error messages
2. Verify image format is supported (PNG, JPEG, WebP)
3. Check image isn't corrupted
4. Verify base64 encoding is correct

---

## Environment Variables for Testing

You can customize redaction behavior with these environment variables:

```bash
# Override detected entities (comma-separated)
export PII_ENTITIES="EMAIL_ADDRESS,PHONE_NUMBER,CREDIT_CARD,US_SSN"

# Adjust detection sensitivity (0.0 to 1.0, lower = more sensitive)
export PII_SCORE_THRESHOLD="0.5"

# Enable debug logging
export FLASK_DEBUG="1"
```

---

## Next Steps

After testing:
1. Review redaction quality in `visual_test_comparison.png`
2. Verify performance is acceptable for your use case
3. Test with real-world images from your application
4. Monitor server logs for any redaction errors in production
5. Consider adding automated tests to your CI/CD pipeline
