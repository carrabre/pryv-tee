#!/usr/bin/env python3
"""
Prove face detectionStrength affects detection by sweeping values and recording debug meta.

Why downscale?
  detectionStrength influences derived min_face_size_px. On a large face photo, all settings
  may still detect the same face. Downscaling makes faces smaller so low detectionStrength
  can filter them out while high detectionStrength still catches them, creating a visible diff.

Inputs:
  - test_data/clueless.jpg

Outputs:
  - test_data/redaction_outputs/face_sweep_<timestamp>/
    - images for multiple detectionStrength values at multiple scales
    - sweep_report.json with params + debug meta per run
"""

from __future__ import annotations

import base64
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List


def _b64encode_bytes(b: bytes) -> str:
    return base64.b64encode(b).decode("ascii")


def _b64decode_to_bytes(s: str) -> bytes:
    return base64.b64decode(s)


def main() -> int:
    repo_root = Path(__file__).resolve().parents[1]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))

    from utils import redact_image_with_style  # local import (needs repo on sys.path)

    src = repo_root / "test_data" / "clueless.jpg"
    if not src.exists():
        raise SystemExit(f"Missing input: {src}")

    out_base = repo_root / "test_data" / "redaction_outputs"
    ts = time.strftime("%Y%m%d-%H%M%S")
    out_dir = out_base / f"face_sweep_{ts}"
    out_dir.mkdir(parents=True, exist_ok=True)

    # We force OpenCV to keep behavior stable across machines.
    # Keep blurStrength constant so we're only testing detectionStrength.
    detection_strength_values = [0.0, 0.2, 0.4, 0.6, 0.8, 1.0]
    blur_strength = 0.75

    # Scales: include aggressive downscales to make min_face_size_px matter.
    scales = [1.0, 0.5, 0.25]

    # Image PII OCR threshold kept strict-ish to reduce OCR noise in debug.
    image_score_threshold = 0.60

    from PIL import Image
    from io import BytesIO

    original = Image.open(src).convert("RGB")

    report: Dict[str, Any] = {
        "created_at": ts,
        "input": str(src),
        "output_dir": str(out_dir),
        "fixed": {
            "method": "opencv",
            "blur_strength": blur_strength,
            "image_score_threshold": image_score_threshold,
            "scales": scales,
            "detection_strength_values": detection_strength_values,
        },
        "runs": [],
    }

    for scale in scales:
        if scale == 1.0:
            img = original
        else:
            w, h = original.size
            img = original.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)

        buf = BytesIO()
        # Use PNG to avoid JPEG artifacts affecting OpenCV.
        img.save(buf, format="PNG")
        img_b64 = _b64encode_bytes(buf.getvalue())

        for ds in detection_strength_values:
            debug_meta: Dict[str, Any] = {}
            faces_cfg = {
                "blur": True,
                "method": "opencv",
                "detection_strength": float(ds),
                "blur_strength": float(blur_strength),
            }

            out_b64 = redact_image_with_style(
                img_b64,
                style="enforced",
                entities=None,
                score_threshold=float(image_score_threshold),
                faces_cfg=faces_cfg,
                debug=True,
                debug_meta=debug_meta,
            )

            out_bytes = _b64decode_to_bytes(out_b64)
            out_path = out_dir / (
                f"clueless_scale{scale:.2f}__det{ds:.2f}__blur{blur_strength:.2f}__opencv.png"
            )
            out_path.write_bytes(out_bytes)

            faces_meta = debug_meta.get("faces") if isinstance(debug_meta, dict) else None
            report["runs"].append(
                {
                    "scale": scale,
                    "faces_cfg": faces_cfg,
                    "output": str(out_path),
                    "output_bytes": out_path.stat().st_size,
                    "faces_debug": faces_meta,
                }
            )

    report_path = out_dir / "sweep_report.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

    print(f"[done] wrote outputs to: {out_dir}")
    print(f"[done] report: {report_path}")
    print(f"[done] runs: {len(report['runs'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

