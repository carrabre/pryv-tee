#!/usr/bin/env python3
"""
Visual Comparison Test
Creates a comprehensive side-by-side comparison of original vs redacted images.
"""
import base64
from PIL import Image, ImageDraw, ImageFont
from io import BytesIO
from utils import redact_base64_image

def main():
    print("=" * 60)
    print("Test: Visual Side-by-Side Comparison")
    print("=" * 60)
    
    # Create comprehensive PII test image
    img = Image.new('RGB', (1000, 800), color='white')
    draw = ImageDraw.Draw(img)

    try:
        font_large = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 36)
        font_small = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 24)
    except:
        try:
            font_large = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 36)
            font_small = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 24)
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
        ("Medical Lic:", "MD-987654"),
        ("Bank Account:", "123456789012"),
    ]

    y = 120
    for label, value in pii_items:
        draw.text((100, y), f"{label}", fill='blue', font=font_small)
        draw.text((350, y), value, fill='black', font=font_small)
        y += 60

    print(f"✓ Created test image with {len(pii_items)} PII types")

    # Convert to base64
    buf = BytesIO()
    img.save(buf, format='PNG')
    original_b64 = base64.b64encode(buf.getvalue()).decode('ascii')

    # Save original
    img.save("visual_test_original.png")
    print("✓ Saved visual_test_original.png")

    # Redact
    try:
        print("\n⏳ Running redaction (this may take a few seconds)...")
        redacted_b64 = redact_base64_image(original_b64)
        
        # Save redacted
        redacted_img = Image.open(BytesIO(base64.b64decode(redacted_b64)))
        redacted_img.save("visual_test_redacted.png")
        print("✓ Saved visual_test_redacted.png")
        
        # Create side-by-side comparison
        combined = Image.new('RGB', (2000, 800), color='lightgray')
        combined.paste(img, (0, 0))
        combined.paste(redacted_img, (1000, 0))
        combined.save("visual_test_comparison.png")
        print("✓ Saved visual_test_comparison.png (side-by-side)")
        
        print("\n" + "=" * 60)
        print("✅ TEST COMPLETE")
        print("=" * 60)
        print("\n👀 MANUAL VERIFICATION REQUIRED:")
        print("   Open: visual_test_comparison.png")
        print("   Left side  = Original (PII visible)")
        print("   Right side = Redacted (PII covered with black boxes)")
        print("\n   Verify that:")
        print("   ✓ All PII values (right column) are black rectangles")
        print("   ✓ Labels (left column) are still visible")
        print("   ✓ No partial redactions")
        print("   ✓ Redactions cover entire text")
        print("\n" + "=" * 60)
        return True
        
    except Exception as e:
        print(f"\n❌ Redaction failed: {e}")
        import traceback
        traceback.print_exc()
        print("\n" + "=" * 60)
        return False

if __name__ == "__main__":
    success = main()
    exit(0 if success else 1)

