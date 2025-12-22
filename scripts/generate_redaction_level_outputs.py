#!/usr/bin/env python3
"""
Generate redaction outputs at multiple strictness levels for manual review.

Inputs (hardcoded for this repo convenience):
  - test_data/testPII.pdf
  - test_data/testPII.png
  - test_data/clueless.jpg

Outputs:
  - test_data/redaction_outputs/<timestamp>/...
  - manifest.json with exact parameters used per output
"""

from __future__ import annotations

import base64
import json
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional


@dataclass(frozen=True)
class FaceLevel:
    name: str
    method: str
    detection_strength: float
    blur_strength: float


@dataclass(frozen=True)
class ImageLevel:
    name: str
    score_threshold: float
    faces: FaceLevel


@dataclass(frozen=True)
class PdfLevel:
    name: str
    score_threshold: float
    max_pages: int


def _b64encode_bytes(b: bytes) -> str:
    return base64.b64encode(b).decode("ascii")


def _b64decode_to_bytes(s: str) -> bytes:
    return base64.b64decode(s)


def main() -> int:
    repo_root = Path(__file__).resolve().parents[1]
    # Ensure repo root is importable when executed from anywhere.
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    test_data = repo_root / "test_data"

    inputs = {
        "pdf": test_data / "testPII.pdf",
        "img_pii": test_data / "testPII.png",
        "img_face": test_data / "clueless.jpg",
    }

    for k, p in inputs.items():
        if not p.exists():
            raise SystemExit(f"Missing input {k}: {p}")

    # ---- Levels chosen for visible difference ----
    # NOTE: For Presidio thresholds, LOWER => more aggressive redaction.
    face_levels: List[FaceLevel] = [
        FaceLevel(name="faces_low", method="auto", detection_strength=0.30, blur_strength=0.35),
        FaceLevel(name="faces_med", method="auto", detection_strength=0.60, blur_strength=0.65),
        FaceLevel(name="faces_high", method="auto", detection_strength=0.90, blur_strength=0.90),
    ]

    image_levels: List[ImageLevel] = [
        ImageLevel(name="img_aggressive", score_threshold=0.25, faces=face_levels[2]),
        ImageLevel(name="img_defaultish", score_threshold=0.35, faces=face_levels[1]),
        ImageLevel(name="img_strict", score_threshold=0.60, faces=face_levels[0]),
    ]

    pdf_levels: List[PdfLevel] = [
        PdfLevel(name="pdf_aggressive", score_threshold=0.30, max_pages=20),
        PdfLevel(name="pdf_defaultish", score_threshold=0.45, max_pages=20),
        PdfLevel(name="pdf_strict", score_threshold=0.65, max_pages=20),
    ]

    # ---- Output directory ----
    ts = time.strftime("%Y%m%d-%H%M%S")
    out_dir = test_data / "redaction_outputs" / ts
    out_dir.mkdir(parents=True, exist_ok=True)

    # Import late so the script can be inspected without deps.
    from utils import redact_pdf_base64, redact_image_with_style

    manifest: Dict[str, Any] = {
        "created_at": ts,
        "output_dir": str(out_dir),
        "inputs": {k: str(v) for k, v in inputs.items()},
        "pdf_levels": [asdict(lvl) for lvl in pdf_levels],
        "image_levels": [
            {
                "name": lvl.name,
                "score_threshold": lvl.score_threshold,
                "faces": asdict(lvl.faces),
            }
            for lvl in image_levels
        ],
        "outputs": [],
    }

    # ---- PDFs ----
    pdf_bytes = inputs["pdf"].read_bytes()
    pdf_b64 = _b64encode_bytes(pdf_bytes)
    for lvl in pdf_levels:
        red_b64 = redact_pdf_base64(
            pdf_b64,
            style="placeholders",
            max_pages=int(lvl.max_pages),
            entities=None,
            score_threshold=float(lvl.score_threshold),
        )
        red_bytes = _b64decode_to_bytes(red_b64)
        out_path = out_dir / f"testPII__{lvl.name}__score{lvl.score_threshold:.2f}__maxpages{lvl.max_pages}.pdf"
        out_path.write_bytes(red_bytes)
        manifest["outputs"].append(
            {
                "kind": "pdf",
                "input": str(inputs["pdf"]),
                "level": asdict(lvl),
                "output": str(out_path),
                "output_bytes": out_path.stat().st_size,
            }
        )

    # ---- Images ----
    def _run_image(input_key: str, input_path: Path) -> None:
        img_bytes = input_path.read_bytes()
        img_b64 = _b64encode_bytes(img_bytes)
        for lvl in image_levels:
            faces_cfg = {
                "blur": True,
                "method": lvl.faces.method,
                "detection_strength": float(lvl.faces.detection_strength),
                "blur_strength": float(lvl.faces.blur_strength),
            }
            red_b64 = redact_image_with_style(
                img_b64,
                style="enforced",
                entities=None,
                score_threshold=float(lvl.score_threshold),
                faces_cfg=faces_cfg,
                debug=False,
                debug_meta=None,
            )
            red_bytes = _b64decode_to_bytes(red_b64)
            out_path = out_dir / (
                f"{input_path.stem}__{lvl.name}"
                f"__imgScore{lvl.score_threshold:.2f}"
                f"__faceDet{lvl.faces.detection_strength:.2f}"
                f"__faceBlur{lvl.faces.blur_strength:.2f}.png"
            )
            out_path.write_bytes(red_bytes)
            manifest["outputs"].append(
                {
                    "kind": "image",
                    "input": str(input_path),
                    "input_key": input_key,
                    "level": {
                        "name": lvl.name,
                        "score_threshold": lvl.score_threshold,
                        "faces_cfg": faces_cfg,
                    },
                    "output": str(out_path),
                    "output_bytes": out_path.stat().st_size,
                }
            )

    _run_image("img_pii", inputs["img_pii"])
    _run_image("img_face", inputs["img_face"])

    manifest_path = out_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=False), encoding="utf-8")

    print(f"[done] wrote outputs to: {out_dir}")
    print(f"[done] manifest: {manifest_path}")
    print(f"[done] total outputs: {len(manifest['outputs'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

