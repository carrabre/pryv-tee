# Image PII Redaction - Quick Test Guide

## 🚀 Quick Start

### Step 1: Install Dependencies (if not already done)

```bash
# Install Python packages
pip install -r requirements.txt

# Download SpaCy model
python -m spacy download en_core_web_lg

# Install Tesseract OCR (OS-specific)
# macOS:
brew install tesseract

# Ubuntu/Debian:
sudo apt-get install tesseract-ocr

# Windows:
choco install tesseract
```

### Step 2: Verify Installation

```bash
# Check Tesseract
tesseract --version

# Check Python packages
python -c "from presidio_image_redactor import ImageRedactorEngine; print('✓ Presidio OK')"
python -c "import cv2; print('✓ OpenCV OK')"
```

### Step 3: Run Tests

#### Test 1: Basic Functionality ⭐ START HERE
```bash
python tests/test_basic_redaction.py
```
**What it does**: Creates a test image with PII, redacts it, and saves both versions  
**Output**: `test_original.png` and `test_redacted.png`  
**Time**: ~2-3 seconds  
**Success criteria**: Black rectangles cover email, phone, SSN, credit card

---

#### Test 2: Visual Comparison
```bash
python tests/test_visual_comparison.py
```
**What it does**: Creates comprehensive side-by-side comparison  
**Output**: `visual_test_comparison.png`  
**Time**: ~3-4 seconds  
**Success criteria**: Right side shows all PII redacted with black boxes

---

#### Test 3: Performance Check
```bash
python tests/test_performance.py
```
**What it does**: Measures redaction speed (5 iterations)  
**Output**: Console timing stats  
**Time**: ~10-15 seconds  
**Success criteria**: Average < 2 seconds per image

---

#### Test 4: API Integration (requires server running)
```bash
# In one terminal, start the server:
python run_local.py

# In another terminal, run the test:
python tests/test_api_integration.py
```
**What it does**: Tests redaction through the actual /prompt endpoint  
**Output**: Console results for all 4 AI providers  
**Time**: ~20-30 seconds  
**Success criteria**: All providers return 200 OK

---

## 📋 Quick Test Checklist

Run these tests in order:

- [ ] ✅ Test 1: Basic redaction works
- [ ] ✅ Test 2: Visual quality is good
- [ ] ✅ Test 3: Performance is acceptable
- [ ] ✅ Test 4: API integration works for all providers

---

## 🔍 What to Look For

### In `test_redacted.png`:
- ✅ Email address is completely covered with black rectangle
- ✅ Phone number is completely covered with black rectangle
- ✅ SSN is completely covered with black rectangle
- ✅ Credit card is completely covered with black rectangle
- ❌ No partial redactions (text partially visible)
- ❌ No missed PII

### In `visual_test_comparison.png`:
- ✅ Left side: All PII clearly visible
- ✅ Right side: All PII values covered with black boxes
- ✅ Labels (left column) still visible on both sides
- ✅ Clean, full-coverage redaction

---

## ⚠️ Troubleshooting

### "Tesseract OCR not found"
```bash
# Check if installed:
tesseract --version

# If not installed, install it:
brew install tesseract           # macOS
sudo apt-get install tesseract-ocr  # Ubuntu
```

### "ImportError: No module named 'presidio_image_redactor'"
```bash
pip install presidio-image-redactor
```

### "No module named 'cv2'"
```bash
pip install opencv-python
```

### Redaction is slow (> 5s per image)
- ✅ Normal on first run (model loading)
- ✅ Should be faster on subsequent runs
- ⚠️ If consistently slow, try smaller images

### No PII is being redacted
```bash
# Test OCR directly:
tesseract test_original.png stdout

# Check if text is detected
# If no text appears, OCR may need tuning
```

---

## 📊 Expected Results

### Test 1: Basic Redaction
```
✓ Created test image with 4 PII items
  Original image size: XXXXX bytes (base64)

⏳ Running redaction...
✅ Redaction succeeded!
  Redacted image size: XXXXX bytes (base64)

📁 Saved files:
  - test_original.png (original with visible PII)
  - test_redacted.png (PII should be black rectangles)
```

### Test 2: Visual Comparison
```
✓ Created test image with 10 PII types
✓ Saved visual_test_original.png
⏳ Running redaction (this may take a few seconds)...
✓ Saved visual_test_redacted.png
✓ Saved visual_test_comparison.png (side-by-side)

✅ TEST COMPLETE
```

### Test 3: Performance
```
Running 5 iterations...
  Iteration 1/5: 2.345s
  Iteration 2/5: 1.234s
  Iteration 3/5: 1.198s
  Iteration 4/5: 1.221s
  Iteration 5/5: 1.209s

RESULTS:
  Average:  1.441s per image
  Minimum:  1.198s
  Maximum:  2.345s

ASSESSMENT:
  ✅ GOOD: 1-2s per image
```

### Test 4: API Integration
```
Test 1: Image Redaction via API (data: URL)
✓ Created test image with PII (email)
⏳ Sending request to /prompt endpoint...
✅ Request accepted (200 OK)

Test 2: Multi-Provider Image Redaction
  ✅ OpenAI: Redaction successful
  ✅ xAI: Redaction successful
  ✅ Anthropic: Redaction successful
  ✅ Google Gemini: Redaction successful

🎉 All API integration tests passed!
```

---

## 🎯 Success Criteria Summary

Your implementation is working correctly if:

1. ✅ All 4 test scripts complete without errors
2. ✅ Visual inspection shows complete PII coverage (no partial redactions)
3. ✅ Performance is < 2s average per image
4. ✅ All AI providers (OpenAI, xAI, Anthropic, Gemini) accept redacted images
5. ✅ Server logs show no IMAGE_REDACTION_FAILED errors

---

## 📖 Full Documentation

For comprehensive testing details, see: `TEST_IMAGE_REDACTION.md`

---

## 🆘 Need Help?

If tests are failing:
1. Check prerequisites are installed (Tesseract, SpaCy model)
2. Check server logs for detailed error messages
3. Try running tests individually to isolate issues
4. Review `TEST_IMAGE_REDACTION.md` for detailed troubleshooting

---

**Next Steps After Testing:**
- ✅ Verify production environment has Tesseract installed
- ✅ Test with real-world images from your application
- ✅ Monitor server logs for any redaction errors
- ✅ Consider adding automated tests to CI/CD pipeline

