#!/usr/bin/env python3
"""
Performance Test
Measures image redaction speed.
"""
import base64
import time
from PIL import Image, ImageDraw, ImageFont
from io import BytesIO
from utils import redact_base64_image

def create_test_image():
    """Create a test image with some PII."""
    img = Image.new('RGB', (800, 600), color='white')
    draw = ImageDraw.Draw(img)
    
    try:
        font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 30)
    except:
        try:
            font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 30)
        except:
            font = ImageFont.load_default()
    
    draw.text((100, 100), "Email: test@example.com", fill='black', font=font)
    draw.text((100, 200), "Phone: (555) 123-4567", fill='black', font=font)
    draw.text((100, 300), "SSN: 123-45-6789", fill='black', font=font)
    
    buf = BytesIO()
    img.save(buf, format='PNG')
    return base64.b64encode(buf.getvalue()).decode('ascii')

def main():
    print("=" * 60)
    print("Performance Test: Image Redaction Speed")
    print("=" * 60)
    
    iterations = 5
    print(f"\nRunning {iterations} iterations...")
    print("(First iteration may be slower due to model loading)")
    
    times = []
    for i in range(iterations):
        b64_img = create_test_image()
        
        start = time.time()
        try:
            redact_base64_image(b64_img)
            elapsed = time.time() - start
            times.append(elapsed)
            print(f"  Iteration {i+1}/{iterations}: {elapsed:.3f}s")
        except Exception as e:
            print(f"  Iteration {i+1}/{iterations}: ❌ FAILED - {e}")
            return False
    
    # Statistics
    avg_time = sum(times) / len(times)
    min_time = min(times)
    max_time = max(times)
    
    print("\n" + "=" * 60)
    print("RESULTS:")
    print("=" * 60)
    print(f"  Average:  {avg_time:.3f}s per image")
    print(f"  Minimum:  {min_time:.3f}s")
    print(f"  Maximum:  {max_time:.3f}s")
    
    # Excluding first iteration (warmup)
    if len(times) > 1:
        warmup_avg = sum(times[1:]) / len(times[1:])
        print(f"  Average (excluding warmup): {warmup_avg:.3f}s")
    
    # Performance assessment
    print("\n" + "=" * 60)
    print("ASSESSMENT:")
    print("=" * 60)
    
    if avg_time < 1.0:
        print("  ✅ EXCELLENT: < 1s per image")
    elif avg_time < 2.0:
        print("  ✅ GOOD: 1-2s per image")
    elif avg_time < 5.0:
        print("  ⚠️  ACCEPTABLE: 2-5s per image")
    else:
        print("  ❌ SLOW: > 5s per image")
        print("     Consider:")
        print("     - Using smaller images")
        print("     - Checking system resources")
        print("     - Optimizing OCR settings")
    
    print("\n" + "=" * 60)
    return True

if __name__ == "__main__":
    success = main()
    exit(0 if success else 1)

