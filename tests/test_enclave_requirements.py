"""The enclave image holds exactly the packages of requirements-enclave.lock."""

from __future__ import annotations

import ast
import importlib.metadata
from pathlib import Path
import re
import sys

from scripts.nitro import lock_requirements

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


def test_the_lock_script_takes_new_versions_from_the_requirements(tmp_path, monkeypatch):
    """The old lock must not hold back a package whose version was just changed."""
    source, lock = tmp_path / "requirements-enclave.txt", tmp_path / "requirements-enclave.lock"
    source.write_text("Named_Package==2.0\n")
    lock.write_text(f"named-package==1.0 \\\n    --hash=sha256:{'0' * 64}\nindirect==1.5 \\\n    --hash=sha256:{'b' * 64}\n")
    constraints = []

    def resolve(_machine, _requirements, constraint):
        constraints.append(constraint.read_text().splitlines())
        return {"named-package": ("2.0", "a" * 64), "indirect": ("1.5", "b" * 64)}

    monkeypatch.setattr(lock_requirements, "SOURCE", source)
    monkeypatch.setattr(lock_requirements, "LOCK", lock)
    monkeypatch.setattr(lock_requirements, "resolve", resolve)
    monkeypatch.setattr(lock_requirements, "wheel_hashes", lambda name, _version: ["a" * 64 if name == "named-package" else "b" * 64])
    monkeypatch.setattr(sys, "argv", ["lock_requirements.py"])
    lock_requirements.main()
    assert constraints == [["indirect==1.5"]] * 2
    assert "named-package==2.0" in lock.read_text() and "indirect==1.5" in lock.read_text()


def test_nothing_uses_the_pillow_module_with_an_open_advisory():
    """CI accepts CVE-2026-137940, which has no fixed release: it needs PIL.ImageMath, and only Pillow itself has that word."""
    installed = Path(importlib.metadata.distribution("Pillow").locate_file(""))
    sources = [*ROOT.glob("*.py"), *(ROOT / "scripts").rglob("*.py"), *installed.rglob("*.py")]
    assert [path.name for path in sources if b"ImageMath" in path.read_bytes()] == ["ImageMath.py"]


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
