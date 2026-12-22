"""The enclave image holds exactly the packages of requirements-enclave.lock."""

from __future__ import annotations

import ast
import importlib.metadata
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
# Detectors that an operator has to add to the image on purpose; the code works without them.
OPTIONAL = {"face_recognition", "gliner", "onnxruntime", "tokenizers", "torch", "transformers", "huggingface_hub"}


def _name(value: str) -> str:
    return re.sub(r"[-_.]+", "-", value).lower()


def _lock() -> dict[str, tuple[str, list[str]]]:
    text = re.sub(r"\\\n", " ", (ROOT / "requirements-enclave.lock").read_text(encoding="utf-8"))
    lines = [line for line in text.splitlines() if line and not line.startswith("#")]
    return {_name(re.split(r"==| @ ", line)[0]): (re.split(r"==| @ ", line)[1].split()[0], re.findall(r"--hash=sha256:([0-9a-f]{64})(?:\s|$)", line))
            for line in lines}


def importable_without_the_image() -> set[str]:
    """Modules of this environment that come only from packages the image does not have."""
    lock = {*_lock(), "pip"} | ({"opencv-python"} if "opencv-python-headless" in _lock() else set())
    return {module for module, packages in importlib.metadata.packages_distributions().items()
            if not {_name(package) for package in packages} & lock}


def test_the_image_installs_only_the_reviewed_wheels():
    dockerfile = (ROOT / "Dockerfile.nitro").read_text(encoding="utf-8").replace("\\\n", " ")
    installs = re.findall(r"pip3? (?:install|download)[^&\n]*", dockerfile)
    assert len(installs) == 1
    assert {"--require-hashes", "--no-deps", "--only-binary=:all:", "requirements-enclave.lock"} <= set(installs[0].split())
    assert all(hashes for _version, hashes in _lock().values())


def test_the_lock_is_up_to_date():
    lock = _lock()
    for line in (ROOT / "requirements-enclave.txt").read_text(encoding="utf-8").splitlines():
        if " @ " in line:
            name, address = line.split(" @ ")
            assert lock[_name(name)] == (address.split("#")[0], [address.split("#sha256=")[1]])
        elif line and not line.startswith("#"):
            name, version = line.split("==")
            assert lock[_name(name)][0] == version, "run scripts/nitro/lock_requirements.py"


def test_the_image_has_every_package_that_the_app_imports():
    local = {path.stem for path in ROOT.glob("*.py")} | {"scripts"}
    missing = importable_without_the_image() - OPTIONAL
    known = set(importlib.metadata.packages_distributions())
    for path in [*ROOT.glob("*.py"), *(ROOT / "scripts/nitro").glob("*.py")]:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = [alias.name for alias in node.names] if isinstance(node, ast.Import) else (
                [node.module] if isinstance(node, ast.ImportFrom) and node.module and not node.level else [])
            for module in {name.split(".")[0] for name in names} - local - set(sys.stdlib_module_names) - OPTIONAL:
                assert module in known and module not in missing, f"{path.name} imports {module}, which the image does not have"
