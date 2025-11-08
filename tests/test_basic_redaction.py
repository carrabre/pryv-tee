#!/usr/bin/env python3
"""
Basic Image Redaction Test
Tests the core redaction function with various PII types.
"""
import base64
from PIL import Image, ImageDraw, ImageFont
from io import BytesIO
from utils import redact_base64_image

def main():
    print("=" * 60)
    print("Test 1: Basic Text PII Redaction")
    print("=" * 60)
    
    # Create test image with PII
    img = Image.new('RGB', (800, 400), color='white')
    draw = ImageDraw.Draw(img)

    # Try to use a system font, fallback to basic if needed
    try:
        font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 40)
    except:
        try:
            font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 40)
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

    print(f"✓ Created test image with {len(pii_text)} PII items")
    print(f"  Original image size: {len(original_b64)} bytes (base64)")

    # Redact
    try:
        print("\n⏳ Running redaction...")
        redacted_b64 = redact_base64_image(original_b64)
        print(f"✅ Redaction succeeded!")
        print(f"  Redacted image size: {len(redacted_b64)} bytes (base64)")
        
        # Save both for visual inspection
        img.save("test_original.png")
        redacted_img = Image.open(BytesIO(base64.b64decode(redacted_b64)))
        redacted_img.save("test_redacted.png")
        
        print("\n📁 Saved files:")
        print("  - test_original.png (original with visible PII)")
        print("  - test_redacted.png (PII should be black rectangles)")
        print("\n👀 MANUAL VERIFICATION REQUIRED:")
        print("   Open both images and verify PII is redacted")
        print("\n" + "=" * 60)
        return True
        
    except Exception as e:
        print(f"\n❌ Redaction failed: {e}")
        print("\nPossible causes:")
        print("  - Tesseract OCR not installed")
        print("  - presidio-image-redactor not installed")
        print("  - SpaCy model not downloaded")
        print("\n" + "=" * 60)
        return False

if __name__ == "__main__":
    success = main()
    exit(0 if success else 1)

