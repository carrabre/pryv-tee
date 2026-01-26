#!/usr/bin/env python3
"""
Extract a fixed number of frames from a video at evenly spaced intervals.

Example:
    python scripts/dev/extract_video_frames.py --input /path/to/video.mp4 --count 50
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Extract evenly spaced frames from a video."
    )
    parser.add_argument(
        "--input",
        "-i",
        required=True,
        help="Path to the input video file.",
    )
    parser.add_argument(
        "--count",
        "-n",
        type=int,
        default=50,
        help="Number of frames to extract (default: 50).",
    )
    parser.add_argument(
        "--output-dir",
        "-o",
        default=None,
        help="Directory to write images (default: <input>_frames).",
    )
    parser.add_argument(
        "--prefix",
        default="frame_",
        help="Filename prefix for output images (default: frame_).",
    )
    parser.add_argument(
        "--ext",
        default="jpg",
        help="Output image extension (default: jpg).",
    )
    parser.add_argument(
        "--quality",
        type=int,
        default=2,
        help="JPEG quality (2=best, 31=worst). Ignored for non-JPEG.",
    )
    parser.add_argument(
        "--width",
        type=int,
        default=None,
        help="Optional width to scale to while preserving aspect ratio.",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Overwrite existing files.",
    )
    return parser.parse_args()


def require_executable(name: str) -> None:
    if shutil.which(name) is None:
        print(f"Missing required executable: {name}", file=sys.stderr)
        sys.exit(1)


def run_ffprobe(input_path: Path) -> dict:
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_streams",
        "-show_format",
        str(input_path),
    ]
    result = subprocess.run(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False
    )
    if result.returncode != 0:
        print(result.stderr.strip() or "ffprobe failed", file=sys.stderr)
        sys.exit(1)
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        print(f"Failed to parse ffprobe output: {exc}", file=sys.stderr)
        sys.exit(1)


def get_duration_seconds(probe: dict) -> float:
    duration = probe.get("format", {}).get("duration")
    if not duration:
        for stream in probe.get("streams", []):
            if stream.get("codec_type") == "video" and stream.get("duration"):
                duration = stream["duration"]
                break
    if not duration:
        print("Could not determine video duration.", file=sys.stderr)
        sys.exit(1)
    try:
        duration_seconds = float(duration)
    except ValueError:
        print("Video duration is not a valid number.", file=sys.stderr)
        sys.exit(1)
    if duration_seconds <= 0:
        print("Video duration must be positive.", file=sys.stderr)
        sys.exit(1)
    return duration_seconds


def build_timestamps(duration: float, count: int) -> list[float]:
    step = duration / count
    return [(i + 0.5) * step for i in range(count)]


def build_output_path(
    output_dir: Path, prefix: str, idx: int, digits: int, ext: str
) -> Path:
    filename = f"{prefix}{idx:0{digits}d}.{ext}"
    return output_dir / filename


def run_ffmpeg(
    input_path: Path,
    output_path: Path,
    timestamp: float,
    width: int | None,
    quality: int,
    overwrite: bool,
) -> None:
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{timestamp:.3f}",
        "-i",
        str(input_path),
        "-frames:v",
        "1",
    ]
    if width:
        cmd.extend(["-vf", f"scale={width}:-1"])
    if output_path.suffix.lower() in {".jpg", ".jpeg"}:
        cmd.extend(["-q:v", str(quality)])
    cmd.append(str(output_path))
    if overwrite:
        cmd.insert(1, "-y")
    else:
        cmd.insert(1, "-n")

    result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if result.returncode != 0:
        print(result.stderr.strip() or "ffmpeg failed", file=sys.stderr)
        sys.exit(1)


def main() -> None:
    args = parse_args()

    require_executable("ffprobe")
    require_executable("ffmpeg")

    input_path = Path(args.input).expanduser().resolve()
    if not input_path.exists():
        print(f"Input file does not exist: {input_path}", file=sys.stderr)
        sys.exit(1)

    if args.count <= 0:
        print("Count must be a positive integer.", file=sys.stderr)
        sys.exit(1)

    output_dir = (
        Path(args.output_dir).expanduser().resolve()
        if args.output_dir
        else input_path.with_suffix("").with_name(f"{input_path.stem}_frames")
    )
    output_dir.mkdir(parents=True, exist_ok=True)

    ext = args.ext.lstrip(".") or "jpg"
    digits = max(3, len(str(args.count)))

    if not args.overwrite:
        for idx in range(1, args.count + 1):
            output_path = build_output_path(output_dir, args.prefix, idx, digits, ext)
            if output_path.exists():
                print(
                    f"Output file exists (use --overwrite to replace): {output_path}",
                    file=sys.stderr,
                )
                sys.exit(1)

    probe = run_ffprobe(input_path)
    duration = get_duration_seconds(probe)
    timestamps = build_timestamps(duration, args.count)

    for idx, ts in enumerate(timestamps, start=1):
        output_path = build_output_path(output_dir, args.prefix, idx, digits, ext)
        run_ffmpeg(
            input_path=input_path,
            output_path=output_path,
            timestamp=ts,
            width=args.width,
            quality=args.quality,
            overwrite=args.overwrite,
        )

    print(f"Wrote {args.count} frames to {output_dir}")


if __name__ == "__main__":
    main()
