"""The build and the deployment of docs/NITRO_DEPLOYMENT.md, run offline with the guide's own commands.

A clean commit of this checkout goes through the real release scripts. Stand-ins (nitro_stand_ins.py)
replace only AWS, Docker, Go, the Nitro CLI, syft, SSH and the parent's system directories. The signatures
are real, `docker build` applies .dockerignore, and the parent is a new Amazon Linux 2023 server."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KEYS = {name: f"arn:aws:kms:us-east-1:123456789012:key/{'-'.join(digit * n for n in (8, 4, 4, 4, 12))}"
        for name, digit in (("recipient", "1"), ("eif", "2"), ("manifest", "3"))}
ROLES = {name: f"arn:aws:iam::123456789012:role/{role}" for name, role in (
    ("build", "pryv-isolated-eif-builder"), ("deploy", "pryv-deploy"), ("enclave", "pryv-enclave"), ("admin", "kms-admin"))}
SITE = "https://www.example.com"


def missing_tools() -> list[str]:
    missing = [tool for tool in ("bash", "file", "git", "jq", "openssl") if not shutil.which(tool)]
    if "openssl" not in missing:
        version = subprocess.check_output(["openssl", "version"], text=True).split()
        if version[0] != "OpenSSL" or tuple(map(int, version[1].split(".")[:2])) < (3, 5):
            missing.append("openssl 3.5 (ML-DSA)")
    return missing


def guide(repo: Path, section: str, language: str) -> list[str]:
    text = (repo / "docs/NITRO_DEPLOYMENT.md").read_text(encoding="utf-8")
    [body] = [part for part in re.split(r"\n## ", text) if part.startswith(f"{section}. ")]
    return re.findall(rf"```{language}\n(.*?)```", body, re.S)


class Release:
    environment: dict[str, str] = {}  # further variables for the guide's commands

    def __init__(self, state: Path, *, apple_root: bytes) -> None:
        self.state, self.repo = state, state / "repo"
        for directory in ("input/apple-root-certs", "bin", "parent/bin", "parent/etc/systemd/system", "parent/dev", "parent/tmp",
                          "parent-tools", "parent-packages"):
            (state / directory).mkdir(parents=True)
        self._commit()
        self._stand_ins()
        self._keys()
        (state / "input/apple-root-certs/AppleRootCA-G3.cer").write_bytes(apple_root)

    def _commit(self) -> None:
        files = subprocess.check_output(
            ["git", "-C", str(ROOT), "ls-files", "-z", "--cached", "--others", "--exclude-standard"], text=True)
        for name in filter(None, files.split("\0")):
            if (ROOT / name).is_file():
                (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / name, self.repo / name)
        self._kernel()
        git = ["git", "-C", str(self.repo), "-c", "user.name=test", "-c", "user.email=test@localhost"]
        for command in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "release"]):
            subprocess.run([*git, *command], check=True)

    def _kernel(self) -> None:
        """Made-up files in the place of AWS's kernel, and their hashes in the release's list."""
        blobs, listed = self.state / "input/enclaves-blobs/build-X64/x86_64", self.repo / "deployment/nitro/enclave-kernel.sha256"
        blobs.mkdir(parents=True)
        lines = []
        for name in re.findall(r"  x86_64/(.+)", listed.read_text()):
            (blobs / name).write_text(f"made-up {name}")
            lines.append(f"{hashlib.sha256((blobs / name).read_bytes()).hexdigest()}  {os.uname().machine}/{name}\n")
        listed.write_text("".join(lines))

    def _stand_ins(self) -> None:
        def install(directory: str, tool: str, command: str) -> None:
            path = self.state / directory / tool
            path.write_text(f"#!/bin/sh\n{command}\n")
            path.chmod(0o755)

        def stand_in(tool: str) -> str:
            return f'exec "{sys.executable}" "{ROOT}/tests/nitro_stand_ins.py" {tool} "$@"'

        for tool in ("aws", "docker", "go", "nitro-cli", "ssh", "scp", "syft"):
            install("bin", tool, stand_in(tool))
        if sys.platform == "darwin":  # the scripts use the GNU versions
            install("bin", "sha256sum", 'exec shasum -a 256 "$@"')
            install("bin", "sha384sum", 'exec shasum -a 384 "$@"')
            install("bin", "stat", 'exec /usr/bin/stat -f %z "$3"')
        # docker is here so that the installer's `docker system prune` cannot reach the real one.
        for tool in ("chown", "curl", "dnf", "docker", "sleep", "systemctl", "usermod"):
            install("parent-tools", tool, stand_in(tool))
        for tool in ("jq", "openssl", "python3"):  # part of Amazon Linux 2023
            (self.state / "parent-tools" / tool).symlink_to(shutil.which(tool))
        for tool in ("haproxy", "nitro-cli", "socat", "vsock-proxy"):  # only after dnf installs them
            install("parent-packages", tool, stand_in(tool))
        (self.state / "parent/dev/nitro_enclaves").touch()
        (self.state / "parent/etc/os-release").write_text('ID="amzn"\nVERSION_ID="2023"\n')

    def _keys(self) -> None:
        def openssl(*arguments: str) -> None:
            subprocess.run(["openssl", *arguments], cwd=self.state, check=True, capture_output=True)

        openssl("genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-384", "-out", "eif.pem")
        openssl("genpkey", "-algorithm", "ML-DSA-65", "-out", "manifest.pem")
        openssl("req", "-x509", "-key", "eif.pem", "-subj", "/CN=eif", "-days", "365", "-out", "input/eif-signing-cert.pem")
        openssl("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-days", "90",
                "-subj", "/CN=api.example.com", "-addext", "subjectAltName=DNS:api.example.com",
                "-keyout", "input/private-key.pem", "-out", "input/fullchain.pem")
        openssl("genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256", "-out", "input/apple_iap_key.p8")
        # Any 64-bit Linux ELF header: the scripts check the format and the architecture.
        header = b"\x7fELF\x02\x01\x01" + bytes(9) + b"\x02\x00\x3e\x00\x01\x00\x00\x00" + bytes(40)
        for name in ("kmstool_enclave_cli", "libnsm.so"):
            (self.state / "input" / name).write_bytes(header)
        (self.state / "keys.json").write_text(json.dumps({
            KEYS["recipient"]: {"spec": "SYMMETRIC_DEFAULT", "policy": "policy-recipient.json"},
            KEYS["eif"]: {"spec": "ECC_NIST_P384", "file": str(self.state / "eif.pem"), "policy": "policy-signing.json"},
            KEYS["manifest"]: {"spec": "ML_DSA_65", "file": str(self.state / "manifest.pem"), "policy": "policy-signing.json"},
        }))

    def _run(self, section: str, role: str, **values: str) -> str:
        """The section's first shell block as written, with the example inputs in place of the examples."""
        script = guide(self.repo, section, "bash")[0]
        script = script.replace("/secure/", f"{self.state}/")
        for name, value in values.items():
            script, count = re.subn(rf"(?m)^export {name}=.*$", lambda _match: f"export {name}='{value}'", script)
            assert count == 1, f"the guide does not set {name}"
        environment = {
            "PATH": f"{self.state}/bin:{os.environ['PATH']}", "HOME": os.environ["HOME"], "TMPDIR": str(self.state),
            "SIM_STATE": str(self.state), "SIM_ROLE": ROLES[role], "DEPLOY_PYTHON": sys.executable,
            "LANG": "en_US.UTF-8", "TAR_OPTIONS": "--no-same-permissions",  # as for a builder that is not root
            **self.environment,
        }
        result = subprocess.run(["bash", "-Eeuo", "pipefail", "-c", script], cwd=self.repo, env=environment,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=1800)
        assert result.returncode == 0, f"step {section} of the guide stopped:\n{result.stdout[-3000:]}"
        return result.stdout

    def build(self, *, base_image: str = "python:3.12-slim-trixie@sha256:" + "a" * 64,
              settings: dict[str, str] = {"PII_LOCAL_MODEL": "off"}) -> None:
        # A test machine does not hold the local text models, so by default the image works with the rules alone.
        settings = json.loads(guide(self.repo, "3", "json")[0]) | settings
        (self.state / "input/enclave-settings.json").write_text(json.dumps(settings))
        self._run("3", "build", PYTHON_BASE_IMAGE=base_image, TLS_SPKI_PIN_SHA256=self.pin())

    def approve_and_deploy(self, *, secrets: dict[str, str] = {}) -> str:
        manifest = json.loads((self.state / "output/pryv-nitro/release-manifest.json").read_text())
        values = {f"__{name}__": value for name, value in manifest["measurements"].items()}
        values |= {"__KMS_ADMIN_ROLE_ARN__": ROLES["admin"], "__DEPLOY_ROLE_ARN__": ROLES["deploy"],
                   "__BUILD_ROLE_ARN__": ROLES["build"], "__ENCLAVE_INSTANCE_ROLE_ARN__": ROLES["enclave"],
                   "__ENCLAVE_CONFIG_KMS_KEY_ARN__": KEYS["recipient"]}
        for template, target in (("kms/enclave-recipient-key-policy", "policy-recipient"),
                                 ("kms/artifact-signing-key-policy", "policy-signing"),
                                 ("iam/enclave-instance-role-policy", "policy-role")):
            text = (self.repo / f"deployment/nitro/{template}.json.tmpl").read_text()
            for placeholder, value in values.items():
                text = text.replace(placeholder, value)
            (self.state / f"{target}.json").write_text(text)
        bundle, apple = map(json.loads, guide(self.repo, "2", "json"))
        bundle["files"] |= apple
        bundle["env"] |= secrets
        for spec in bundle["files"].values():
            content = (self.state / "input" / Path(spec["path"]).name).read_bytes()
            spec["content"] = base64.b64encode(content).decode()
        (self.state / "input/bundle.json").write_text(json.dumps(bundle))
        return self._run("5", "deploy", EXPECTED_RELEASE_SECURITY_EPOCH=manifest["release"]["securityEpoch"],
                         SSH_IDENTITY_FILE=str(self.state / "input/private-key.pem"))

    def pin(self) -> str:
        """The guide's own command for the pin that clients check."""
        command = next(block for block in guide(self.repo, "2", "bash") if block.startswith("pin="))
        return subprocess.check_output(["bash", "-c", f'{command}\nprintf %s "$pin"'], cwd=self.state / "input", text=True)

    def calls(self) -> str:
        return (self.state / "calls.log").read_text()
