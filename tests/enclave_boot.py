"""The release of docs/NITRO_DEPLOYMENT.md, built, deployed and started as an enclave on one Linux machine.

    python3 tests/enclave_boot.py <directory with AWS's kmstool_enclave_cli, libnsm.so and enclaves-blobs>

.github/workflows/enclave-boot.yml prepares the machine and explains what is real. It is builder, operator and
parent in one: deploy.sh installs the release on it as root, so use only a machine that is thrown away. This file
also stands in for what only AWS has: `enclave_boot.py <nitro-cli | kms | metadata | egress> <arguments>`."""

import base64
import contextlib
import gzip
import hashlib
import hmac
import http.client
import http.server
import io
import json
import os
import re
import shutil
import socket
import socketserver
import ssl
import subprocess
import sys
import tempfile
import time
from pathlib import Path

STATE = Path("/srv/enclave-boot")  # the parent's services cannot see /home and /tmp
CONSOLE, EVENTS, OVERLAY = STATE / "console.log", STATE / "events.jsonl", STATE / "overlay.cpio.gz"
POLICY = STATE / "policy-recipient.json"
DOMAIN, KMS_HOST = "api.example.com", "kms.us-east-1.amazonaws.com"
READY_PORT, QUESTIONS_PORT = 9000, 9100
TRACE = "/sys/kernel/tracing"
STAND_IN = "/usr/bin/python3 /usr/local/lib/enclave_boot.py"  # this file, where the parent's services can see it
MPP_SECRET = "made-up-secret-of-this-test"
PYTHON = "python:3.12-slim-trixie@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14"
REGISTRY = "registry:3@sha256:5632e29d4a6e320ed59c1a137df0eb5180f5902d27f737f7ff0e337b5c4efa04"
failures = []


def check(what: str, holds, detail="") -> None:
    print(f"{'ok    ' if holds else 'FAILED'} {what}{f': {detail}' if detail else ''}", flush=True)
    if not holds:
        failures.append(what)


def note(**event) -> None:
    with EVENTS.open("a") as events:
        events.write(json.dumps({"time": time.time(), **event}) + "\n")


def noted(kind: str, since: float = 0) -> list[dict]:
    lines = EVENTS.read_text().splitlines() if EVENTS.exists() else []
    return [event for event in map(json.loads, lines) if event["kind"] == kind and event["time"] >= since]


def wait_for(kind: str, since: float) -> dict:
    while not (events := noted(kind, since)):
        assert time.time() < since + 240, f"no {kind} in four minutes"
        time.sleep(1)
    return events[0]


def root(*command, **options) -> subprocess.CompletedProcess:
    return subprocess.run(["sudo", *map(str, command)], check=True, **options)


def vsock_listener(port: int) -> socket.socket:
    server = socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM)
    server.bind((socket.VMADDR_CID_ANY, port))
    server.listen()
    return server


def attested(document: bytes) -> dict:
    """What an attestation document says. Its signature is not checked: the emulated module has none."""
    def item(stream):
        head = stream.read(1)[0]
        kind, size = head >> 5, head & 31
        if kind == 7:
            return None
        if size > 23:
            size = int.from_bytes(stream.read(1 << size - 24), "big")
        if kind in (2, 3):
            data = stream.read(size)
            return data if kind == 2 else data.decode()
        if kind == 4:
            return [item(stream) for _ in range(size)]
        if kind == 5:
            return dict((item(stream), item(stream)) for _ in range(size))
        return item(stream) if kind == 6 else size if kind == 0 else -1 - size

    _header, _unprotected, payload, signature = item(io.BytesIO(document))
    return item(io.BytesIO(payload)) | {"signature": signature}


# --- What only AWS has -------------------------------------------------------------------------------------------


def nitro_cli(arguments: list[str]) -> None:
    """The real Nitro CLI, except that QEMU runs the enclave and a local key replaces the one in KMS."""
    if arguments[0] == "run-enclave":
        config = json.loads(Path(arguments[arguments.index("--config") + 1]).read_text())
        memory, eif = config["memory_mib"], config["eif_path"]
        assert not config["debug_mode"] and 4 * os.path.getsize(eif) <= memory << 20, "the real Nitro CLI refuses this"
        enclave = f"i-0123456789abcdef0-enc{os.urandom(8).hex()}"
        overlay = f"-initrd {OVERLAY}" if OVERLAY.exists() else ""
        with vsock_listener(READY_PORT) as parent:
            note(kind="start", enclave=enclave, changed=bool(overlay))
            subprocess.run([
                "podman", "run", "--detach", "--rm", "--name", enclave, "--label", "enclave", "--privileged",
                "--sdnotify", "ignore",  # or systemd would take Podman for the service, instead of run_enclave.sh
                "--network", "host", "--volume", f"{STATE}:{STATE}", "--volume", "/opt:/opt:ro", "nitro-qemu", "sh", "-c",
                f"vhost-device-vsock --vm guest-cid=16,forward-cid=1,forward-listen=5000,socket=/tmp/vsock & "
                f"while [ ! -S /tmp/vsock ]; do sleep 0.1; done; qemu-system-x86_64 -M nitro-enclave,vsock=v,id={enclave} "
                f"-chardev socket,id=v,path=/tmp/vsock -enable-kvm -cpu host -smp {config['cpu_count']} -m {memory} "
                # AWS's kernels restart through a keyboard controller (reboot=k). QEMU's machine has none by itself.
                f"-bios qboot-3g.bin -kernel {eif} {overlay} -device i8042,mouse-irq=13 -nographic -no-reboot >> {CONSOLE} 2>&1; "
                f"""date +'{{"time": %s.%N, "kind": "end"}}' >> {EVENTS}""",
            ], check=True, stdout=subprocess.DEVNULL)
            parent.settimeout(120)
            init, _address = parent.accept()
            with init:
                assert init.recv(1) == b"\xb7"
                init.sendall(b"\xb7")
        note(kind="ready", enclave=enclave)
        print(json.dumps({"EnclaveID": enclave, "EnclaveCID": config["enclave_cid"]}))
    elif arguments[0] in ("describe-enclaves", "terminate-enclave"):
        running = subprocess.check_output(["podman", "ps", "--filter", "label=enclave", "--format", "{{.Names}}"], text=True).split()
        if arguments[0] == "describe-enclaves":
            print(json.dumps([{"EnclaveID": enclave, "State": "RUNNING"} for enclave in running]))
        elif arguments[-1] in running:
            subprocess.run(["podman", "rm", "--force", "--time", "0", arguments[-1]], check=True, stdout=subprocess.DEVNULL)
        else:
            sys.exit(11)  # as the real one, when the enclave is gone
    else:
        keys = json.loads((STATE / "keys.json").read_text())
        arguments = [keys[argument]["file"] if argument in keys else argument for argument in arguments]
        os.execv("/usr/bin/nitro-cli", ["nitro-cli", *arguments])


class Answers(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def answer(self, body: str, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, *_arguments) -> None:
        pass


class Metadata(Answers):
    """The instance metadata service, which gives the parent the credentials of its role."""

    def do_PUT(self) -> None:
        self.answer("token")

    def do_GET(self) -> None:
        names = ("AccessKeyId", "SecretAccessKey", "Token", "Expiration")
        self.answer(json.dumps({name: "made-up" for name in names}) if self.path.endswith("/pryv-enclave") else "pryv-enclave")


class Kms(Answers):
    """KMS behind the parent's vsock-proxy. It gives out the data key as the key's live policy says: only to an
    enclave with these measurements, and encrypted for the key in its attestation document."""

    def setup(self) -> None:
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(STATE / "kms.pem", STATE / "kms.key")
        self.request = tls.wrap_socket(self.request, server_side=True)
        super().setup()

    def do_POST(self) -> None:
        question = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        document = attested(base64.b64decode(question["Recipient"]["AttestationDocument"]))
        seen = {f"PCR{index}": document["pcrs"][index].hex() for index in (0, 1, 2, 8)}
        data_key = (STATE / "data-key.bin").read_bytes()
        [decrypt] = [rule for rule in json.loads(POLICY.read_text())["Statement"] if rule["Action"] == "kms:Decrypt"]
        wanted = {name.rsplit(":", 1)[1]: value for name, value in next(iter(decrypt["Condition"].values())).items()}
        allowed = (wanted == {"ImageSha384": seen["PCR0"], **seen}
                   and base64.b64decode(question["CiphertextBlob"]) == b"encrypted" + hashlib.sha256(data_key).digest())
        note(kind="kms", target=self.headers["X-Amz-Target"], allowed=allowed, measurements=seen)
        if not allowed:
            return self.answer('{"__type": "AccessDeniedException"}', 400)
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "enclave.der").write_bytes(document["public_key"])
            subprocess.run(["openssl", "x509", "-new", "-force_pubkey", "enclave.der", "-subj", "/CN=enclave",
                            "-key", STATE / "kms.key", "-out", "enclave.pem"], cwd=folder, check=True, stderr=subprocess.DEVNULL)
            envelope = subprocess.run(  # -stream leaves the lengths open, as KMS does: kmstool reads nothing else
                ["openssl", "cms", "-encrypt", "-stream", "-binary", "-outform", "DER", "-aes-256-cbc", "-keyid",
                 "-recip", "enclave.pem", "-keyopt", "rsa_padding_mode:oaep", "-keyopt", "rsa_oaep_md:sha256"],
                cwd=folder, input=data_key, check=True, stdout=subprocess.PIPE).stdout
        self.answer(json.dumps({"KeyId": "the recipient key", "EncryptionAlgorithm": "SYMMETRIC_DEFAULT",
                                "CiphertextForRecipient": base64.b64encode(envelope).decode()}))


class KmsServer(http.server.ThreadingHTTPServer):
    address_family = socket.AF_VSOCK
    server_bind = socketserver.TCPServer.server_bind  # HTTPServer would look up a host name

    def handle_error(self, *arguments) -> None:
        if not isinstance(sys.exception(), ssl.SSLEOFError):  # the bootstrap first only tries whether anybody answers
            super().handle_error(*arguments)


def kms(arguments: list[str]) -> None:
    assert arguments[1:] == [KMS_HOST, "443"], arguments
    KmsServer((socket.VMADDR_CID_ANY, int(arguments[0])), Kms).serve_forever()


def egress(arguments: list[str]) -> None:
    """The parent's real outbound proxy, but no connection leaves this machine: the targets are written down."""
    sys.path.insert(0, "/opt/pryv-tee/current")
    from scripts.nitro import http_connect_proxy

    def connect(host: str, port: int):
        note(kind="outbound", target=f"{host}:{port}")
        raise OSError("no outside server in this test")

    http_connect_proxy.connect_public_target = connect
    sys.argv[1:] = arguments
    http_connect_proxy.main()


# --- A look inside -----------------------------------------------------------------------------------------------

# Runs as root beside the release's own start command: fetches Python programs from the parent, returns their output.
AGENT = f"""
import os, socket, subprocess, sys, time
if os.fork():
    os.execv(sys.argv[1], sys.argv[1:])
while True:
    try:
        with socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM) as parent:
            parent.connect((3, {QUESTIONS_PORT}))
            stream = parent.makefile("rwb")
            program = stream.read(int(stream.readline()))
            stream.write(subprocess.run([sys.executable, "-c", program], stdout=subprocess.PIPE, stderr=subprocess.STDOUT).stdout)
            stream.flush()
    except (OSError, ValueError):  # nobody asks, or the parent hung up before it did
        time.sleep(1)
"""

# What listens, who runs as root, and what the enclave's memory holds (MiB).
INSIDE = """
import errno, json, os, re, socket, subprocess
from pathlib import Path

def rows(table):
    return [line.split() for line in Path("/proc/net", table).read_text().splitlines()[1:]]

def taken(port):
    with socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM) as probe:
        try:
            probe.bind((socket.VMADDR_CID_ANY, port))
        except OSError as error:
            return error.errno == errno.EADDRINUSE

def status(pid, field):
    return re.search(rf"^{field}:(.*)$", Path("/proc", pid, "status").read_text(), re.M).group(1).split()

memory = {line.split(":")[0]: int(line.split()[1]) >> 10 for line in open("/proc/meminfo")}
disk = os.statvfs("/")
commands = {pid: Path("/proc", pid, "cmdline").read_bytes().replace(b"\\0", b" ").decode().strip()
            for pid in os.listdir("/proc") if pid.isdigit() and int(pid) != os.getpid()}
print(json.dumps({
    "nsm": subprocess.check_output(["ls", "-l", "/dev/nsm"], text=True).split()[:4],
    "tcp": sorted(int(row[1].split(":")[1], 16) for row in rows("tcp") if row[3] == "0A" and row[1].startswith("0100007F")),
    "elsewhere": [row[1] for table in ("tcp", "tcp6", "udp", "udp6", "raw") for row in rows(table)
                  if table != "tcp" or row[3] == "0A" and not row[1].startswith("0100007F")],
    "vsock": [port for port in range(65536) if taken(port)],
    "interfaces": os.listdir("/sys/class/net"),
    "root": sorted(command for pid, command in commands.items() if command and "0" in status(pid, "Uid")),  # also as saved user
    "kernel": os.uname().release,
    "memory": {"total": memory["MemTotal"], "available": memory["MemAvailable"],
               "gunicorn": [int(status(pid, "VmRSS")[0]) >> 10 for pid, command in commands.items()
                            if " /usr/local/bin/gunicorn " in command[:60]],
               "image": (disk.f_blocks - disk.f_bfree) * disk.f_frsize >> 20, "limit": disk.f_blocks * disk.f_frsize >> 20},
}))
"""


def cpio(files: dict[str, bytes]) -> bytes:
    """An additional ramdisk. The enclave unpacks it over its own, and it changes PCR0 and PCR2."""
    archive = bytearray()
    for name, data in {**files, "TRAILER!!!": b""}.items():
        fields = (0, 0o100755, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(name) + 1, 0)
        for part in (b"070701" + b"".join(b"%08X" % field for field in fields) + name.encode() + b"\0", data):
            archive += part + bytes(-len(part) % 4)
    return gzip.compress(bytes(archive))


def ask(program: str, timeout: float = 600) -> str:
    with vsock_listener(QUESTIONS_PORT) as parent:
        parent.settimeout(timeout)
        enclave, _address = parent.accept()
        with enclave:
            enclave.settimeout(timeout)
            enclave.sendall(b"%d\n%b" % (len(program.encode()), program.encode()))
            return b"".join(iter(lambda: enclave.recv(65536), b"")).decode(errors="replace")


# --- The test ----------------------------------------------------------------------------------------------------


def request(method: str, path: str, body: bytes = b"", timeout: float = 120, **headers) -> tuple[int, bytes]:
    trust = ssl.create_default_context(cafile=str(STATE / "input/fullchain.pem"))
    trust.verify_flags &= ~ssl.VERIFY_X509_STRICT  # the test's certificate is its own authority
    connection = http.client.HTTPSConnection(DOMAIN, timeout=timeout, context=trust)
    connection.request(method, path, body, {name.replace("_", "-"): value for name, value in headers.items()})
    answer = connection.getresponse()
    return answer.status, answer.read()


def evidence(path: str, nonce: bytes) -> bytes:
    status, answer = request("POST", path, nonce, Content_Type="application/octet-stream")
    assert status == 200, (path, status, answer)
    return answer


def sealed_key(nonce: bytes) -> tuple[bytes, dict]:
    answer = json.loads(evidence("/.well-known/pryv-sealed-key", nonce))
    return base64.b64decode(answer["keyConfig"]), attested(base64.b64decode(answer["attestation"]))


def seconds_until_it_serves(since: float) -> int | None:
    while time.time() < since + 240:
        with contextlib.suppress(OSError, http.client.HTTPException):
            if request("GET", "/health/presidio", timeout=10)[0] == 200:
                return round(time.time() - since)
        time.sleep(1)
    return None


def redact(text: str) -> dict:
    body = json.dumps({"model": json.loads(request("GET", "/.well-known/pryv-models")[1])["models"][0]["id"],
                       "messages": [{"role": "user", "content": text}]}).encode()
    path, signed = "/internal/mpp/preview", {
        "Ts": str(int(time.time() * 1000)), "Nonce": os.urandom(16).hex(), "Body-Sha256": hashlib.sha256(body).hexdigest(),
        "Payer-Source": "test", "Payment-Method": "test", "Challenge-Id": "test"}
    message = "\n".join(["POST", path, *signed.values()]).encode()
    signed["Signature"] = hmac.new(MPP_SECRET.encode(), message, hashlib.sha256).hexdigest()
    status, answer = request("POST", path, body, Content_Type="application/json",
                             **{f"X_Pryv_Mpp_{name}": value for name, value in signed.items()})
    return {"status": status, **(json.loads(answer) if answer.startswith(b"{") else {"body": answer[:300]})}


def install(path: str, text: str, mode: str = "0644") -> None:
    root("install", "-D", "-m", mode, "/dev/stdin", path, input=text, text=True)


def prepare_machine() -> None:
    root("install", "-d", "-o", os.getuid(), STATE)
    root("modprobe", "vsock_loopback")
    event = f"{TRACE}/events/vsock/virtio_transport_alloc_pkt"  # writes down each connection (op 1) of the enclave
    root("sh", "-c", f"echo 'op == 1' > {event}/filter && echo 1 > {event}/enable")
    # What the installer finds on an Amazon Linux 2023 parent with Nitro Enclaves
    root("touch", "/dev/nitro_enclaves")
    (STATE / "os-release").write_text('ID="amzn"\nVERSION_ID="2023"\n')
    root("mount", "--bind", STATE / "os-release", "/etc/os-release")
    install("/usr/local/bin/dnf", "#!/bin/sh\n", "0755")
    root("install", __file__, STAND_IN.split()[1])
    for tool, role in (("nitro-cli", "nitro-cli"), ("vsock-proxy", "kms")):
        install(f"/usr/local/bin/{tool}", f'#!/bin/sh\nexec {STAND_IN} {role} "$@"\n', "0755")
    install("/etc/systemd/system/nitro-enclaves-allocator.service",
            "[Service]\nType=oneshot\nExecStart=/bin/true\nRemainAfterExit=yes\n")
    root("ip", "address", "add", "169.254.169.254/32", "dev", "lo")
    subprocess.Popen(["sudo", *STAND_IN.split(), "metadata"])
    install("/etc/systemd/system/pryv-egress-proxy.service.d/stand-in.conf",
            f"[Service]\nExecStart=\nExecStart={STAND_IN} egress --listen-port 3128\n")
    # On other addresses, ports 80 and 443 belong to the metadata above and on some machines to a service of GitHub's.
    install("/etc/systemd/system/haproxy.service.d/stand-in.conf",
            "[Service]\nExecStartPre=+/usr/bin/sed -i 's/bind :/bind 127.0.0.1:/' /etc/haproxy/haproxy.cfg\n")
    root("sed", "-i", f"$ a 127.0.0.1 {DOMAIN}", "/etc/hosts")
    # kmstool trusts the certificates of the image. Only for that, the image starts from one with one more. RSA, like AWS's.
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "90", "-subj", f"/CN={KMS_HOST}",
                    "-addext", f"subjectAltName=DNS:{KMS_HOST}", "-keyout", "kms.key", "-out", "kms.pem"],
                   cwd=STATE, check=True, stderr=subprocess.DEVNULL)


def base_image() -> str:
    """The digest of the guide's base image with the certificate of the KMS stand-in, from a registry on this machine."""
    image = "localhost:5001/python"
    subprocess.run(["docker", "run", "--detach", "--publish", "127.0.0.1:5001:5000", REGISTRY], check=True, stdout=subprocess.DEVNULL)
    recipe = f"FROM {PYTHON}\nCOPY kms.pem /usr/local/share/ca-certificates/kms.crt\nRUN update-ca-certificates\n"
    subprocess.run(["docker", "build", "--quiet", "--tag", image, "--file", "-", STATE], input=recipe, text=True, check=True)
    subprocess.run(["docker", "push", "--quiet", image], check=True)
    digests = json.loads(subprocess.check_output(["docker", "image", "inspect", "--format", "{{json .RepoDigests}}", image]))
    return next(digest for digest in digests if digest.startswith(image))


def build_and_deploy(binaries: Path):
    import nitro_release_sim as sim

    def script(path: Path, text: str) -> None:
        path.write_text(f"#!/bin/sh\n{text}\n")
        path.chmod(0o755)

    class Release(sim.Release):
        environment = {"ENCLAVE_CID": "1"}  # the enclave's connections reach this machine through its own vsock address

        def _stand_ins(self) -> None:
            super()._stand_ins()
            for tool in ("docker", "go", "nitro-cli"):
                (self.state / "bin" / tool).unlink()
            script(self.state / "bin/ssh", 'while [ "$1" = -o ] || [ "$1" = -i ]; do shift 2; done; shift; exec bash -c "$*"')
            script(self.state / "bin/scp", 'while [ "$1" = -o ] || [ "$1" = -i ]; do shift 2; done; for to; do :; done\n'
                                           'while [ $# -gt 1 ]; do cp "$1" "${to#*:}"; shift; done')

        def _kernel(self) -> None:
            shutil.copytree(binaries / "enclaves-blobs", self.state / "input/enclaves-blobs")

        def _keys(self) -> None:
            super()._keys()
            for name in ("kmstool_enclave_cli", "libnsm.so"):
                (self.state / "input" / name).write_bytes((binaries / name).read_bytes())

    apple_root = subprocess.check_output(["openssl", "x509", "-in", STATE / "kms.pem", "-outform", "DER"])  # any certificate
    release = Release(STATE, apple_root=apple_root)
    root("cp", STATE / "input/fullchain.pem", "/usr/local/share/ca-certificates/api-example.crt")
    root("update-ca-certificates", stdout=subprocess.DEVNULL)
    started = time.time()
    release.build(settings={}, base_image=base_image())
    eif = STATE / "output/pryv-nitro/pryv-tee.eif"
    print(f"built in {time.time() - started:.0f} s, the EIF has {eif.stat().st_size >> 20} MiB", flush=True)
    started = time.time()
    log = release.approve_and_deploy(secrets={"MPP_INTERNAL_SHARED_SECRET": MPP_SECRET})
    print(f"deployed in {time.time() - started:.0f} s\n{log[-500:]}", flush=True)
    return json.loads((STATE / "output/pryv-nitro/release-manifest.json").read_text())


def look_from_outside(manifest: dict) -> None:
    [start], [ready], [secrets] = noted("start"), noted("ready"), noted("kms")
    check("the unchanged release got its secrets from KMS at the first attempt", secrets["allowed"] and not start["changed"])
    check("its measurements are those of the signed manifest", secrets["measurements"] == manifest["measurements"])
    print(f"after its start: init {ready['time'] - start['time']:.1f} s, secrets {secrets['time'] - start['time']:.1f} s")

    trace = root("cat", f"{TRACE}/trace", stdout=subprocess.PIPE, text=True).stdout
    ports = {int(port) for port in re.findall(r"vring_worker.* -> \d+:(\d+) ", trace)}  # QEMU's vsock device
    check("it connects only to the documented ports of the parent", ports == {READY_PORT, 7000, 7001, 8000, 3128}, sorted(ports))

    status, health = request("GET", "/health/presidio")
    health = json.loads(health)
    check("health", status == 200 and health["textRedaction"] and health["mediaIsolated"] and not health["mediaDisabled"], health)

    epoch, pin = manifest["release"]["securityEpoch"].encode(), manifest["transport"]["tlsSpkiSha256"]
    nonce = os.urandom(32)
    tls = attested(evidence("/.well-known/pryv-attestation", nonce))
    check("attestation of the TLS key", tls["nonce"] == nonce and tls["user_data"] == b"pryv.strict-tls.v1:" + epoch
          and pin == "sha256//" + base64.b64encode(hashlib.sha256(tls["public_key"]).digest()).decode())
    config, sealed = sealed_key(nonce)
    check("attestation of the sealed channel's key", sealed["nonce"] == nonce
          and sealed["user_data"] == b"pryv.sealed.v1:" + epoch and sealed["public_key"] == hashlib.sha256(config).digest())
    check("both name the release's measurements", all(
        {f"PCR{index}": seen["pcrs"][index].hex() for index in (0, 1, 2, 8)} == manifest["measurements"] for seen in (tls, sealed)))
    check("both are unsigned, so every client must refuse them",
          not any(tls["signature"] + tls["certificate"] + sealed["signature"] + sealed["certificate"]))

    answer = redact("schreib bitte lukas dass meine nummer 4111 1111 1111 1111 ist")
    text = answer.get("preview", {}).get("cleanPrompt", "")
    check("a name and a card number are hidden", text and "lukas" not in text and "4111" not in text, text or answer)


def look_inside(manifest: dict) -> None:
    """The same EIF with a third ramdisk, which adds an agent. That is another enclave, and KMS must notice."""
    [command] = re.findall(r"^CMD (\[.*\])$", (STATE / "repo/Dockerfile.nitro").read_text(), re.M)
    OVERLAY.write_bytes(cpio({
        "cmd": "\n".join(["/usr/local/bin/python3", "/agent.py", *json.loads(command), ""]).encode(),
        "rootfs/agent.py": AGENT.encode(),
        "rootfs/media_isolation.py": (STATE / "repo/tests/media_isolation.py").read_bytes()}))
    started = time.time()
    root("systemctl", "restart", "pryv-enclave.service")
    refused, measured = wait_for("kms", started), manifest["measurements"]
    changed = {name for name, value in refused["measurements"].items() if value != measured[name]}
    check("a changed enclave gets no secrets", not refused["allowed"] and changed == {"PCR0", "PCR2"}, sorted(changed))
    policy = POLICY.read_text()  # approve it, as section 4 of the guide says
    for name in changed:
        policy = policy.replace(measured[name], refused["measurements"][name])
    POLICY.write_text(policy)
    check("after its approval it serves", took := seconds_until_it_serves(time.time()), f"{took} s later")

    answer = ask(INSIDE)
    print(answer)
    inside = json.loads(answer)
    check("only root and the app's group may use the security module", inside["nsm"] == ["crw-rw----", "1", "root", "appuser"])
    check("it listens only where the guide says", (inside["tcp"], inside["elsewhere"], inside["vsock"], inside["interfaces"])
          == ([3128, 5000, 8000], [], [5000], ["lo"]))
    check("only init and this test's agent are root", len(inside["root"]) == 2, inside["root"])
    answer = ask("""
import socket
for server in ("example.com:443", "api.stripe.com:443"):
    with socket.create_connection(("127.0.0.1", 3128), 30) as gate:
        gate.sendall(f"CONNECT {server} HTTP/1.1\\r\\n\\r\\n".encode())
        print(server, gate.recv(100).split(b" ")[1].decode())
""")  # the parent's proxy says 502 here, because nothing leaves this machine
    check("it asks the parent only for the servers on its list", answer.split() == ["example.com:443", "403", "api.stripe.com:443", "502"], answer)
    answer = ask("import runpy, sys; sys.argv = ['/media_isolation.py']; runpy.run_path('/media_isolation.py', run_name='__main__')")
    print(answer)
    check("the sandbox of the media parsers holds in the enclave", answer.rstrip().endswith("all checks passed"))
    print(ask(INSIDE))


def stop_the_app() -> None:
    (key, _attestation), console, killed = sealed_key(bytes(32)), CONSOLE.stat().st_size, time.time()
    with contextlib.suppress(OSError):  # the enclave may be gone before it answers
        ask("import subprocess; subprocess.run(['pkill', '-KILL', '-o', '-f', r'^\\S+ /usr/local/bin/gunicorn'])", 20)
    ended, started = (wait_for(kind, killed)["time"] for kind in ("end", "start"))
    check("the enclave ends with the app, and a new one starts and serves", took := seconds_until_it_serves(started),
          f"it ends after {ended - killed:.0f} s, the next one starts {started - ended:.0f} s later and serves {took} s after that")
    check("with a new key for the sealed channel", sealed_key(bytes(32))[0] != key)
    journal = root("journalctl", "-u", "pryv-enclave", "-o", "cat", stdout=subprocess.PIPE, text=True).stdout
    check("journal and console show the stop", "has stopped." in journal and b"Restarting system" in CONSOLE.read_bytes()[console:])


def main() -> None:
    prepare_machine()
    manifest = build_and_deploy(Path(sys.argv[1]))
    look_from_outside(manifest)
    look_inside(manifest)
    stop_the_app()
    targets = sorted({event["target"] for event in noted("outbound")})
    documented = {"api.pinata.cloud:443", "uploads.pinata.cloud:443", "api.stripe.com:443"}  # the last one by look_inside()
    check("it asked only for documented servers", set(targets) <= documented, targets)


if __name__ == "__main__":
    if sys.argv[1] == "metadata":
        http.server.ThreadingHTTPServer(("169.254.169.254", 80), Metadata).serve_forever()
    elif sys.argv[1] in ("nitro-cli", "kms", "egress"):
        {"nitro-cli": nitro_cli, "kms": kms, "egress": egress}[sys.argv[1]](sys.argv[2:])
    else:
        try:
            main()
        finally:
            print(f"--- the enclave's console\n{CONSOLE.read_text(errors='replace')[-6000:] if CONSOLE.exists() else ''}")
            print(f"--- events\n{EVENTS.read_text() if EVENTS.exists() else ''}")
            print("--- the parent's services", flush=True)
            subprocess.run("sudo journalctl --unit 'pryv-*' --unit haproxy --output cat | tail -40", shell=True)
        print(f"{len(failures)} failed: {failures}" if failures else "all checks passed")
        sys.exit(bool(failures))
