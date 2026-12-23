"""Stand-ins for the tools that the release scripts call: `nitro_stand_ins.py <tool> <arguments>`.

tests/nitro_release_sim.py puts them on the PATH. They keep their state in $SIM_STATE and refuse any
call that the real tool would not take from these scripts."""

import base64
import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

STATE = Path(os.environ["SIM_STATE"])
PARENT = STATE / "parent"
STAGING = "/tmp/pryv-nitro"
PARENT_PACKAGES = {"aws-nitro-enclaves-cli": ("nitro-cli", "vsock-proxy"), "haproxy": ("haproxy",), "socat": ("socat",)}


def log(tool, args):
    with open(STATE / "calls.log", "a", encoding="utf-8") as calls:
        calls.write(f"{tool} {' '.join(args)}\n")


def option(args, name):
    return args[args.index(name) + 1]


def content_of(argument):
    return str(Path(argument.removeprefix("fileb://")))


def aws(args):
    """KMS signs with real local keys, so every signature of the release is really checked."""
    keys = json.loads((STATE / "keys.json").read_text())
    call = " ".join(args[:2])
    if call == "sts get-caller-identity":
        arn = os.environ["SIM_ROLE"].replace(":iam:", ":sts:").replace(":role/", ":assumed-role/") + "/session"
        print(json.dumps({"Account": arn.split(":")[4], "Arn": arn}))
    elif args[0] == "kms" and call != "kms encrypt":
        key = keys[option(args, "--key-id")]
        digest = ["-digest", "sha384"] if key["spec"] == "ECC_NIST_P384" else []
        if call == "kms describe-key":
            symmetric = key["spec"] == "SYMMETRIC_DEFAULT"
            print(json.dumps({"KeyMetadata": {
                "Arn": option(args, "--key-id"), "Enabled": True, "KeySpec": key["spec"], "Origin": "AWS_KMS",
                "KeyUsage": "ENCRYPT_DECRYPT" if symmetric else "SIGN_VERIFY", "MultiRegion": False}}))
        elif call == "kms sign":
            signature = subprocess.check_output(
                ["openssl", "pkeyutl", "-sign", "-inkey", key["file"], "-rawin", *digest,
                 "-in", content_of(option(args, "--message"))])
            print(base64.b64encode(signature).decode())
        elif call == "kms get-public-key":
            public = subprocess.check_output(["openssl", "pkey", "-in", key["file"], "-pubout", "-outform", "DER"])
            print(base64.b64encode(public).decode())
        elif call == "kms verify":
            subprocess.run(
                ["openssl", "pkeyutl", "-verify", "-inkey", key["file"], "-rawin", *digest,
                 "-in", content_of(option(args, "--message")), "-sigfile", content_of(option(args, "--signature"))],
                check=True, stdout=subprocess.DEVNULL)
            print("True")
        elif call == "kms get-key-policy":
            print((STATE / key["policy"]).read_text())
        elif call == "kms list-grants":
            print('{"Grants": []}')
        else:
            sys.exit(f"aws stand-in: {call}")
    elif call == "kms encrypt":
        data_key = Path(content_of(option(args, "--plaintext"))).read_bytes()
        (STATE / "data-key.bin").write_bytes(data_key)
        print(base64.b64encode(b"encrypted" + hashlib.sha256(data_key).digest()).decode())
    elif call == "secretsmanager get-secret-value":
        print((STATE / "input/bundle.json").read_text())
    elif call == "iam list-role-policies":
        print("0")
    elif call == "iam list-attached-role-policies":
        print("1" if "length" in option(args, "--query") else os.environ["ENCLAVE_INSTANCE_ROLE_POLICY_ARN"])
    elif call == "iam get-policy":
        print("v1")
    elif call == "iam get-policy-version":
        print((STATE / "policy-role.json").read_text())
    elif args != ["login"]:
        sys.exit(f"aws stand-in: {call}")


def excluded(path, rules):
    """.dockerignore: the last rule that matches the file or one of its directories decides."""
    parts, result = path.split("/"), False
    for keep, pattern in rules:
        for depth in range(1, len(parts) + 1):
            wanted = pattern.split("/")
            if wanted[-1] == "**":
                matches = depth >= len(wanted) and parts[: len(wanted) - 1] == wanted[:-1]
            else:
                matches = depth == len(wanted) and all(map(fnmatch.fnmatchcase, parts[:depth], wanted))
            if matches:
                result = not keep
                break
    return result


def docker(args):
    if args[0] == "build":
        context, app = Path(args[-1]), STATE / "image/app"
        lines = [line.strip() for line in (context / ".dockerignore").read_text().splitlines()]
        rules = [(line.startswith("!"), line.lstrip("!").strip("/")) for line in lines if line and line[0] != "#"]
        for source in sorted(context.rglob("*")):
            path = source.relative_to(context).as_posix()
            if source.is_file() and not excluded(path, rules):
                (app / path).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, app / path)
        for binary in ("kmstool_enclave_cli", "libnsm.so"):
            assert (app / "deployment/nitro/release" / binary).read_bytes()[:4] == b"\x7fELF"
        assert (app / "media_decoder.py").stat().st_mode & 0o004, "the media users could not start the decoder"
    elif args[:2] == ["image", "inspect"]:
        print("sha256:" + "ab" * 32)
    elif args[0] == "run" and args[-1] == "/app/scripts/nitro/check_detector.py":
        assert (STATE / "image" / args[-1].lstrip("/")).is_file()  # needs the image's packages; tests/test_pii_local_model.py
    elif args[0] == "run" and args[-1] == "/tests/media_isolation.py":
        pass  # needs the image's users; .github/workflows/enclave-image.yml runs it
    elif args[0] == "run" and "/app/" in args[-1]:
        exec(args[-1].replace("/app/", f"{STATE}/image/app/"))
    elif args[0] == "run" and "-c" in args:
        print(json.dumps({"python": "3.12.13", "openssl": "OpenSSL 3.5.7"}))
    elif args[0] != "run" and args[:2] != ["image", "rm"]:
        sys.exit(f"docker stand-in: {args}")


def nitro_cli(args):
    if args[0] == "build-enclave":
        assert (Path(os.environ["NITRO_CLI_BLOBS"]) / "bzImage").is_file()
        Path(option(args, "--output-file")).write_bytes(b"EIF" + os.urandom(64))
    elif args[0] == "describe-eif":
        eif = Path(option(args, "--eif-path")).read_bytes()
        pcrs = {f"PCR{n}": hashlib.sha384(eif + bytes([n])).hexdigest() for n in (0, 1, 2, 8)}
        print(json.dumps({"IsSigned": True, "Measurements": pcrs}))
    elif args[0] == "run-enclave":
        print(json.dumps({"EnclaveID": "i-0-enc0", "EnclaveCID": 16}))
    elif args[0] != "sign-eif":
        sys.exit(f"nitro-cli stand-in: {args}")


def syft(args):
    Path(next(arg for arg in args if arg.startswith("cyclonedx-json=")).split("=", 1)[1]).write_text("{}")


def go(args):
    """The TLS probe of scripts/pqtls has its own tests. Here it reports success, because the enclave of
    this test starts later."""
    probe = Path(option(args, "-o"))
    probe.write_text("#!/bin/sh\nexit 0\n")
    probe.chmod(0o755)


def without_options(args):
    while args[0] in ("-o", "-i"):
        args = args[2:]
    return args


def scp(args):
    *files, target = without_options(args)
    for name in files:
        shutil.copy2(name, f"{PARENT}{target.split(':', 1)[1]}")


def ssh(args):
    command = " ".join(without_options(args)[1:])
    if command == "uname -m":
        print("x86_64")
    elif "remote_deploy.sh" in command:
        sys.exit(run_installer())
    else:
        sys.exit(subprocess.run(["bash", "-c", command.replace(STAGING, f"{PARENT}{STAGING}")]).returncode)


def run_installer():
    """remote_deploy.sh as root on a new parent: the same scripts with every system path moved below PARENT."""
    [staging] = PARENT.glob("tmp/pryv-nitro.*")
    for name in ("remote_deploy.sh", "bootstrap_parent.sh"):
        script = staging / "runtime/scripts/nitro" / name
        text = script.read_text().replace('"${EUID}"', '"0"')
        for path in ("/etc/", "/opt/pryv-tee", "/run/pryv-tee", "/var/lib/caddy", "/dev/nitro_enclaves", STAGING):
            text = text.replace(path, f"{PARENT}{path}")
        left = re.findall(r"[\s\"'=](/(?:etc|opt|run|var|dev|tmp)/[\w./-]+)", text.replace(str(PARENT), "@"))
        assert set(left) <= {"/dev/null"}, f"{name} would touch this machine: {left}"
        script.write_text(text)
    deployment = staging / "deployment.json"
    deployment.write_text(deployment.read_text().replace("/opt/pryv-tee", f"{PARENT}/opt/pryv-tee"))
    path = f"{PARENT}/bin:{STATE}/parent-tools:/usr/bin:/bin:/usr/sbin:/sbin"
    return subprocess.run(["bash", staging / "runtime/scripts/nitro/remote_deploy.sh", "--staging-dir", staging],
                          env={**os.environ, "PATH": path}).returncode


def dnf(args):
    packages = args[2:]
    if "curl" in packages:
        sys.exit("Error: package curl-minimal conflicts with curl")
    for package, tools in PARENT_PACKAGES.items():
        if package in packages:
            for tool in tools:
                shutil.copy2(STATE / "parent-packages" / tool, PARENT / "bin" / tool)


def curl(args):
    print("token" if args[-1] != "" and "-X" in args else "pryv-enclave")


def systemctl(args):
    if args[0] == "is-active":
        sys.exit(3)


def quiet(args):
    """Nothing to do here: chown, usermod, sleep, haproxy -c, and docker, which must not touch this machine."""


TOOLS = {"aws": aws, "docker": docker, "go": go, "nitro-cli": nitro_cli, "syft": syft, "ssh": ssh, "scp": scp,
         "dnf": dnf, "curl": curl, "systemctl": systemctl}

if __name__ == "__main__":
    log(sys.argv[1], sys.argv[2:])
    TOOLS.get(sys.argv[1], quiet)(sys.argv[2:])
