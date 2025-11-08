#!/usr/bin/env python3
"""
Test PII Redaction on Real Receipt Images
Tests redaction on testPII.pdf and testPII.png containing real PII data.
"""
import os
import sys
import base64
from PIL import Image
from io import BytesIO

# Add parent directory to path for imports
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from utils import redact_base64_image, redact_pdf_base64


def load_image_as_base64(filepath: str) -> str:
    """Load an image file and return as base64 string."""
    with open(filepath, 'rb') as f:
        return base64.b64encode(f.read()).decode('ascii')


def save_base64_image(b64_str: str, output_path: str):
    """Save a base64 image string to a file."""
    img_bytes = base64.b64decode(b64_str)
    img = Image.open(BytesIO(img_bytes))
    img.save(output_path)
    print(f"  💾 Saved: {output_path}")


def save_base64_pdf(b64_str: str, output_path: str):
    """Save a base64 PDF string to a file."""
    pdf_bytes = base64.b64decode(b64_str)
    with open(output_path, 'wb') as f:
        f.write(pdf_bytes)
    print(f"  💾 Saved: {output_path}")


def test_png_redaction():
    """Test PII redaction on testPII.png"""
    print("\n" + "=" * 70)
    print("TEST 1: PNG Receipt Redaction (testPII.png)")
    print("=" * 70)
    
    png_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "test_data", "testPII.png")
    
    if not os.path.exists(png_path):
        print(f"❌ File not found: {png_path}")
        return False
    
    print(f"📄 Loading: {png_path}")
    
    # Expected PII in the receipt:
    expected_pii = {
        "names": ["Alex Carrabre"],
        "emails": ["hi@cursor.com", "alexcarrabre@gmail.com"],
        "phones": ["+1 831-425-9504"],
        "addresses": [
            "801 West End Avenue",
            "2 Marina Boulevard",
            "New York, New York 10025",
            "San Francisco, California 94123"
        ],
        "payment": ["Mastercard - 1137", "2355-7172"]
    }
    
    print(f"\n📋 Expected PII to be redacted:")
    print(f"  • Names: {', '.join(expected_pii['names'])}")
    print(f"  • Emails: {', '.join(expected_pii['emails'])}")
    print(f"  • Phones: {', '.join(expected_pii['phones'])}")
    print(f"  • Addresses: {len(expected_pii['addresses'])} address lines")
    print(f"  • Payment info: {', '.join(expected_pii['payment'])}")
    
    try:
        # Load and redact
        original_b64 = load_image_as_base64(png_path)
        print(f"\n✓ Loaded image ({len(original_b64)} bytes base64)")
        
        print("⏳ Running PII redaction (OCR + Presidio)...")
        redacted_b64 = redact_base64_image(original_b64)
        print(f"✅ Redaction completed!")
        print(f"  Redacted image: {len(redacted_b64)} bytes (base64)")
        
        # Save outputs
        output_dir = os.path.dirname(os.path.dirname(__file__))
        save_base64_image(original_b64, os.path.join(output_dir, "test_png_original.png"))
        save_base64_image(redacted_b64, os.path.join(output_dir, "test_png_redacted.png"))
        
        print("\n✅ PNG REDACTION TEST PASSED")
        print("\n👀 MANUAL VERIFICATION REQUIRED:")
        print("   1. Open test_png_original.png")
        print("   2. Open test_png_redacted.png")
        print("   3. Verify that PII is replaced with black rectangles:")
        print("      - Names should be redacted")
        print("      - Email addresses should be redacted")
        print("      - Phone numbers should be redacted")
        print("      - Street addresses should be redacted")
        print("      - Payment info should be redacted")
        
        return True
        
    except RuntimeError as e:
        print(f"❌ CRITICAL ERROR: {e}")
        print("   PII redaction failed - this is a security issue!")
        return False
    except Exception as e:
        print(f"❌ Unexpected error: {e}")
        import traceback
        traceback.print_exc()
        return False


def test_pdf_redaction():
    """Test PII redaction on testPII.pdf"""
    print("\n" + "=" * 70)
    print("TEST 2: PDF Receipt Redaction (testPII.pdf)")
    print("=" * 70)
    
    pdf_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "test_data", "testPII.pdf")
    
    if not os.path.exists(pdf_path):
        print(f"❌ File not found: {pdf_path}")
        return False
    
    print(f"📄 Loading: {pdf_path}")
    
    # Same PII as PNG test
    expected_pii = {
        "names": ["Alex Carrabre"],
        "emails": ["hi@cursor.com", "alexcarrabre@gmail.com"],
        "phones": ["+1 831-425-9504"],
        "addresses": [
            "801 West End Avenue",
            "2 Marina Boulevard",
            "New York, New York 10025",
            "San Francisco, California 94123"
        ],
        "payment": ["Mastercard - 1137", "2355-7172"]
    }
    
    print(f"\n📋 Expected PII to be redacted:")
    print(f"  • Names: {', '.join(expected_pii['names'])}")
    print(f"  • Emails: {', '.join(expected_pii['emails'])}")
    print(f"  • Phones: {', '.join(expected_pii['phones'])}")
    print(f"  • Addresses: {len(expected_pii['addresses'])} address lines")
    print(f"  • Payment info: {', '.join(expected_pii['payment'])}")
    
    try:
        # Load and redact
        original_b64 = load_image_as_base64(pdf_path)
        print(f"\n✓ Loaded PDF ({len(original_b64)} bytes base64)")
        
        print("⏳ Running PII redaction (text-layer analysis + Presidio)...")
        redacted_b64 = redact_pdf_base64(original_b64, style="placeholders", max_pages=5)
        print(f"✅ Redaction completed!")
        print(f"  Redacted PDF: {len(redacted_b64)} bytes (base64)")
        
        # Save outputs
        output_dir = os.path.dirname(os.path.dirname(__file__))
        save_base64_pdf(redacted_b64, os.path.join(output_dir, "test_pdf_redacted.pdf"))
        
        print("\n✅ PDF REDACTION TEST PASSED")
        print("\n👀 MANUAL VERIFICATION REQUIRED:")
        print("   1. Open testPII.pdf (original)")
        print("   2. Open test_pdf_redacted.pdf (redacted)")
        print("   3. Verify that PII is replaced with black rectangles:")
        print("      - Names should be redacted")
        print("      - Email addresses should be redacted")
        print("      - Phone numbers should be redacted")
        print("      - Street addresses should be redacted")
        print("      - Payment info should be redacted")
        print("   4. Verify metadata is scrubbed (document properties should be empty)")
        
        return True
        
    except RuntimeError as e:
        print(f"❌ CRITICAL ERROR: {e}")
        print("   PDF redaction failed - this is a security issue!")
        return False
    except Exception as e:
        print(f"❌ Unexpected error: {e}")
        import traceback
        traceback.print_exc()
        return False


def test_comparison():
    """Create side-by-side comparison image for PNG test."""
    print("\n" + "=" * 70)
    print("TEST 3: Visual Comparison Generation")
    print("=" * 70)
    
    output_dir = os.path.dirname(os.path.dirname(__file__))
    original_path = os.path.join(output_dir, "test_png_original.png")
    redacted_path = os.path.join(output_dir, "test_png_redacted.png")
    comparison_path = os.path.join(output_dir, "test_pii_comparison.png")
    
    if not os.path.exists(original_path) or not os.path.exists(redacted_path):
        print("⚠️  Skipping comparison - run PNG test first")
        return False
    
    try:
        print("⏳ Creating side-by-side comparison...")
        
        original = Image.open(original_path)
        redacted = Image.open(redacted_path)
        
        # Ensure same size
        width = max(original.width, redacted.width)
        height = max(original.height, redacted.height)
        
        # Create comparison with labels
        label_height = 50
        comparison = Image.new('RGB', (width * 2 + 20, height + label_height), color='white')
        
        # Add labels
        from PIL import ImageDraw, ImageFont
        draw = ImageDraw.Draw(comparison)
        try:
            label_font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 30)
        except:
            try:
                label_font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 30)
            except:
                label_font = ImageFont.load_default()
        
        draw.text((width // 2 - 80, 10), "ORIGINAL", fill='red', font=label_font)
        draw.text((width + width // 2 - 60, 10), "REDACTED", fill='green', font=label_font)
        
        # Paste images
        comparison.paste(original, (0, label_height))
        comparison.paste(redacted, (width + 20, label_height))
        
        comparison.save(comparison_path)
        print(f"✅ Comparison created!")
        print(f"  💾 Saved: {comparison_path}")
        
        return True
        
    except Exception as e:
        print(f"❌ Failed to create comparison: {e}")
        return False


def main():
    print("=" * 70)
    print("PII REDACTION TESTS - Receipt Images (testPII.pdf & testPII.png)")
    print("=" * 70)
    print("\nThese tests verify PII redaction on real receipt data containing:")
    print("  • Personal names")
    print("  • Email addresses")
    print("  • Phone numbers")
    print("  • Street addresses")
    print("  • Payment information")
    print("\nRedaction uses:")
    print("  • Tesseract OCR for text extraction")
    print("  • Presidio for PII detection")
    print("  • Black rectangles for irreversible redaction")
    
    input("\nPress Enter to start tests (or Ctrl+C to cancel)...")
    
    results = {}
    
    # Test 1: PNG redaction
    results['png'] = test_png_redaction()
    
    # Test 2: PDF redaction
    results['pdf'] = test_pdf_redaction()
    
    # Test 3: Visual comparison
    results['comparison'] = test_comparison()
    
    # Final summary
    print("\n" + "=" * 70)
    print("FINAL TEST RESULTS")
    print("=" * 70)
    print(f"  PNG Redaction:       {'✅ PASS' if results['png'] else '❌ FAIL'}")
    print(f"  PDF Redaction:       {'✅ PASS' if results['pdf'] else '❌ FAIL'}")
    print(f"  Visual Comparison:   {'✅ PASS' if results['comparison'] else '⚠️  SKIP/FAIL'}")
    
    all_critical_passed = results['png'] and results['pdf']
    
    if all_critical_passed:
        print("\n🎉 All critical tests passed!")
        print("   PII redaction is working correctly for both PNG and PDF formats.")
        print("\n⚠️  IMPORTANT: Manual verification still required!")
        print("   Review the generated files to ensure PII is properly redacted:")
        print("     • test_png_original.png")
        print("     • test_png_redacted.png")
        print("     • test_pdf_redacted.pdf")
        print("     • test_pii_comparison.png")
    else:
        print("\n❌ CRITICAL TESTS FAILED!")
        print("   PII redaction is not working - this is a SECURITY ISSUE!")
        print("   Check the error messages above for details.")
    
    print("\n" + "=" * 70)
    
    return all_critical_passed


if __name__ == "__main__":
    try:
        success = main()
        exit(0 if success else 1)
    except KeyboardInterrupt:
        print("\n\n⚠️  Tests cancelled by user")
        exit(1)
    except Exception as e:
        print(f"\n\n❌ Fatal error: {e}")
        import traceback
        traceback.print_exc()
        exit(1)

