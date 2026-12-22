#!/usr/bin/env python3
"""Write requirements-enclave.lock: every package of the enclave image with its version and hashes.

Run it after changing requirements-enclave.txt, then review the difference like code:

    python3 scripts/nitro/lock_requirements.py

It keeps the versions of the current lock for the packages that requirements-enclave.txt does not name
(--constraint names another list), asks pip which packages Python 3.12 needs on both Linux architectures,
and takes the hashes of their wheels from PyPI. It reads package metadata only and installs nothing. pip
judges conditions such as "only on Linux" for the machine it runs on, so run this on Linux, or let
`pip check` in the image build find a missing package.
The language model is not on PyPI, so its line,
address and hash included, is copied from requirements-enclave.txt."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE, LOCK = ROOT / "requirements-enclave.txt", ROOT / "requirements-enclave.lock"
MACHINES = ("x86_64", "aarch64")
# What Debian 13 with Python 3.12 can install. Pure Python wheels end in none-any.
WHEEL = re.compile(r"-(cp312-cp312|cp3\d+-abi3|py3-none|py2\.py3-none|cp312-none)-(any|[\w.]*manylinux[\w.]*_(?:x86_64|aarch64))\.whl$")


def normalized(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def resolve(machine: str, requirements: Path, constraint: Path) -> dict[str, tuple[str, str]]:
    """Package -> version and the hash of the wheel that pip would install on this machine."""
    platforms = [f"--platform=manylinux_{glibc}_{machine}" for glibc in ("2_41", "2_39", "2_35", "2_34", "2_31", "2_28", "2_27", "2_24", "2_17")]
    with tempfile.TemporaryDirectory() as directory:
        report = Path(directory) / "report.json"
        subprocess.run(
            [sys.executable, "-m", "pip", "--isolated", "--disable-pip-version-check", "install", "--quiet", "--dry-run",
             "--ignore-installed", "--only-binary=:all:", "--python-version=3.12", "--implementation=cp", "--abi=cp312",
             "--abi=abi3", "--abi=none", *platforms, f"--platform=manylinux2014_{machine}", "--target", directory,
             "--report", str(report), "--constraint", str(constraint), "--requirement", str(requirements)],
            check=True,
        )
        packages = json.loads(report.read_text())["install"]
    return {
        normalized(package["metadata"]["name"]):
            (package["metadata"]["version"], package["download_info"]["archive_info"]["hashes"]["sha256"])
        for package in packages
    }


def wheel_hashes(name: str, version: str) -> list[str]:
    with urllib.request.urlopen(f"https://pypi.org/pypi/{name}/{version}/json", timeout=30) as answer:
        files = json.load(answer)["urls"]
    return sorted({file["digests"]["sha256"] for file in files if WHEEL.search(file["filename"]) and not file["yanked"]})


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--constraint", type=Path, help="requirements file with the versions to keep")
    arguments = parser.parse_args()
    source = [line for line in SOURCE.read_text().splitlines() if line and not line.startswith("#")]
    models = {line.split(" @ ")[0].lower(): line for line in source if " @ " in line}
    keep = arguments.constraint or LOCK
    named = {normalized(re.split(r"==| @ ", line)[0]) for line in source}
    versions = [version for version in re.findall(r"^[\w.-]+==[\w.!+-]+", keep.read_text() if keep.exists() else "", re.M)
                if normalized(version.split("==")[0]) not in named]
    with tempfile.TemporaryDirectory() as directory:
        requirements, constraint = Path(directory) / "requirements.txt", Path(directory) / "constraint.txt"
        requirements.write_text("\n".join(line for line in source if line not in models.values()))
        constraint.write_text("\n".join(versions))
        x86, arm = (resolve(machine, requirements, constraint) for machine in MACHINES)
    versions = {name: version for name, (version, _) in x86.items()}
    if versions != {name: version for name, (version, _) in arm.items()}:
        raise SystemExit("The two architectures need different packages.")

    lines = ["# Written by scripts/nitro/lock_requirements.py from requirements-enclave.txt. Do not edit by hand."]
    for name, version in sorted({**versions, **dict.fromkeys(models, "")}.items()):
        if name in models:
            address, digest = models[name].split("#sha256=")
            lines.append(f"{address} \\\n    --hash=sha256:{digest}")
            continue
        hashes = wheel_hashes(name, version)
        if not {x86[name][1], arm[name][1]} <= set(hashes):
            raise SystemExit(f"{name}=={version}: pip would install a wheel that is not in the list of PyPI.")
        lines.append(" \\\n    ".join([f"{name}=={version}", *(f"--hash=sha256:{value}" for value in hashes)]))
    LOCK.write_text("\n".join(lines) + "\n")
    print(f"{LOCK.name}: {len(lines) - 1} packages")


if __name__ == "__main__":
    main()
