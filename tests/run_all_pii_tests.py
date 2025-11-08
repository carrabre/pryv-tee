#!/usr/bin/env python3
"""
Master Test Runner for PII Redaction
Runs all PII redaction tests in sequence.
"""
import os
import sys
import subprocess

# Add parent directory to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def run_test(test_name: str, test_script: str) -> bool:
    """Run a test script and return success status."""
    print(f"\n{'=' * 70}")
    print(f"Running: {test_name}")
    print(f"{'=' * 70}")
    
    try:
        result = subprocess.run(
            [sys.executable, test_script],
            cwd=os.path.dirname(os.path.dirname(__file__)),
            capture_output=False,
            text=True
        )
        
        success = result.returncode == 0
        
        if success:
            print(f"\n✅ {test_name} PASSED")
        else:
            print(f"\n❌ {test_name} FAILED (exit code: {result.returncode})")
        
        return success
        
    except Exception as e:
        print(f"\n❌ {test_name} FAILED with exception: {e}")
        return False


def main():
    print("=" * 70)
    print("PII REDACTION TEST SUITE")
    print("=" * 70)
    print("\nThis test suite runs comprehensive tests on PII redaction:")
    print("  1. Basic redaction functionality")
    print("  2. Receipt redaction (testPII.png & testPII.pdf)")
    print("  3. PII leak validation (OCR-based)")
    print("  4. Visual comparison generation")
    
    print("\n⚙️  Prerequisites:")
    print("  • Python 3.x")
    print("  • Tesseract OCR installed")
    print("  • presidio-image-redactor")
    print("  • PyMuPDF (fitz)")
    print("  • pytesseract")
    print("  • opencv-python (optional, for face detection)")
    
    input("\nPress Enter to run all tests (or Ctrl+C to cancel)...")
    
    test_dir = os.path.dirname(__file__)
    
    tests = [
        ("Basic Redaction", os.path.join(test_dir, "test_basic_redaction.py")),
        ("Receipt Redaction (PNG & PDF)", os.path.join(test_dir, "test_pii_receipt_redaction.py")),
        ("PII Validation (OCR)", os.path.join(test_dir, "test_pii_validation.py")),
    ]
    
    results = {}
    
    for test_name, test_script in tests:
        if os.path.exists(test_script):
            results[test_name] = run_test(test_name, test_script)
        else:
            print(f"\n⚠️  Skipping {test_name} - file not found: {test_script}")
            results[test_name] = None
    
    # Final summary
    print("\n" + "=" * 70)
    print("FINAL TEST SUITE RESULTS")
    print("=" * 70)
    
    passed = sum(1 for r in results.values() if r is True)
    failed = sum(1 for r in results.values() if r is False)
    skipped = sum(1 for r in results.values() if r is None)
    total = len(results)
    
    for test_name, result in results.items():
        if result is True:
            status = "✅ PASS"
        elif result is False:
            status = "❌ FAIL"
        else:
            status = "⚠️  SKIP"
        
        print(f"  {status}: {test_name}")
    
    print(f"\n{'─' * 70}")
    print(f"  Total: {passed} passed, {failed} failed, {skipped} skipped (out of {total})")
    
    if failed > 0:
        print("\n❌ SOME TESTS FAILED!")
        print("   Review the output above for details.")
        print("   PII redaction may not be working correctly.")
    elif passed == total:
        print("\n🎉 ALL TESTS PASSED!")
        print("   PII redaction is working correctly.")
    else:
        print("\n⚠️  Some tests were skipped.")
    
    print("\n" + "=" * 70)
    
    return failed == 0


if __name__ == "__main__":
    try:
        success = main()
        exit(0 if success else 1)
    except KeyboardInterrupt:
        print("\n\n⚠️  Test suite cancelled by user")
        exit(1)
    except Exception as e:
        print(f"\n\n❌ Fatal error: {e}")
        import traceback
        traceback.print_exc()
        exit(1)

