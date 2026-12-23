"""Start the image that nitro_release_sim.py built, as the enclave would: `nitro_enclave_sim.py <state> <question file>`.

The image's own enclave_bootstrap.main() runs with the ENV and CMD of Dockerfile.nitro: measured settings,
envelope, bundle, TLS identity, Gunicorn with the measured TLS profile and its workers. Replaced are only
the parts a test machine lacks: vsock, the NSM device, dropping root, and kmstool. Once the app answers,
the questions run in a second process with the app's own environment; the answers are printed as JSON."""

import base64
import json
import os
import re
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
from pathlib import Path

state, questions = Path(sys.argv[1]), sys.argv[2]
image = state / "enclave"
shutil.copytree(state / "image/app", image)
port = sys.argv[3]

# The image's fixed paths, moved below the test's directory.
for path in image.rglob("*"):
    if path.suffix in (".py", ".json"):
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace("/tmp/nitro", f"{state}/tmp-nitro").replace('"/app/', f'"{image}/')
                        .replace('"/app"', f'"{image}"'), encoding="utf-8")
runtime = image / "deployment/nitro/release/enclave-runtime.json"
measured = json.loads(runtime.read_text())
measured["env"]["APP_PORT"] = port
measured["env"]["PARENT_EGRESS_PROXY_PORT"] = sys.argv[4]
runtime.write_text(json.dumps(measured))

dockerfile = (image / "Dockerfile.nitro").read_text()
environment = {name: os.environ[name] for name in ("PATH", "HOME", "TMPDIR", "LANG") if name in os.environ}
for block in re.findall(r"^ENV (.*?[^\\])$", dockerfile, re.M | re.S):
    environment.update(pair.split("=", 1) for pair in block.replace("\\\n", " ").split())
environment["RATE_LIMIT_DB_PATH"] = environment["RATE_LIMIT_DB_PATH"].replace("/tmp/nitro", f"{state}/tmp-nitro")
environment["PICTURE_MODELS"] = str(Path(__file__).resolve().parents[1] / "pii-models")  # of this machine
environment["PATH"] = f"{Path(sys.executable).parent}:{environment['PATH']}"
os.environ.clear()
os.environ.update(environment, NITRO_RUNTIME_CONFIG_PATH=str(runtime), OBJC_DISABLE_INITIALIZE_FORK_SAFETY="YES")
command = json.loads(re.search(r"^CMD (\[.*\])$", dockerfile, re.M).group(1))[2:]
command = [str(image) if part == "/app" else part.replace("/usr/local/bin/", "") for part in command]

sys.path.insert(0, str(image))
from scripts.nitro import enclave_bootstrap as bootstrap  # noqa: E402

[release] = (state / "parent/opt/pryv-tee/releases").iterdir()
envelope = (release / "enclave-secrets.envelope.json").read_text()


def fetch_ciphertext(path):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_text(envelope)


bootstrap.fetch_parent_ciphertext = fetch_ciphertext
bootstrap.fetch_parent_credentials = lambda: {"AccessKeyId": "a", "SecretAccessKey": "b", "Token": "c"}
for name in ("ensure_loopback_ready", "maybe_drop_privileges", "give_up_root"):
    setattr(bootstrap, name, lambda: None)
bootstrap.build_forwarder_specs = lambda: []
bootstrap.wait_for_local_tcp_listener = lambda **_kwargs: None
os.environ["KMSTOOL_ENCLAVE_CLI_BIN"] = str(state / "kmstool")
shutil.copy2(state / "input/kmstool_enclave_cli", state / "kmstool")
(state / "kmstool").chmod(0o755)

openssl = shutil.which("openssl")
# Only the packages of requirements-enclave.lock can be imported.
sys.path.append(str(Path(__file__).parent))
from test_enclave_requirements import importable_without_the_image  # noqa: E402

(state / "site").mkdir()
(state / "site/sitecustomize.py").write_text(f"""import sys
class NotInTheImage:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in {importable_without_the_image()!r}:
            raise ModuleNotFoundError(name + " is not in the enclave image", name=name)
sys.meta_path.insert(0, NotInTheImage())
""")
os.environ["PYTHONPATH"] = str(state / "site")

find_executable, run, popen = bootstrap.resolve_executable, subprocess.run, subprocess.Popen
bootstrap.resolve_executable = lambda name: openssl if name == "openssl" else find_executable(name)
app_log = open(state / "app.log", "wb")
app = {}


def run_or_decrypt(arguments, **kwargs):
    if arguments[0] == str(state / "kmstool"):
        data_key = base64.b64encode((state / "data-key.bin").read_bytes())
        return subprocess.CompletedProcess(arguments, 0, b"PLAINTEXT: " + data_key + b"\n", b"")
    return run(arguments, **kwargs)


def start(arguments, **kwargs):
    if "gunicorn" in str(arguments[0]):  # production sends this output to /dev/null
        arguments = ["-" if part == "/dev/null" else "error" if part == "critical" else part for part in arguments]
        app.update(environment=kwargs["env"], process=popen(arguments, **{**kwargs, "stdout": app_log, "stderr": app_log}))
        return app["process"]
    return popen(arguments, **kwargs)


bootstrap.subprocess.run, bootstrap.subprocess.Popen = run_or_decrypt, start


def ask():
    deadline = time.monotonic() + 90
    trust = ssl.create_default_context(cafile=str(state / "input/fullchain.pem"))
    while "process" not in app or app["process"].poll() is None:
        try:
            with trust.wrap_socket(socket.create_connection(("127.0.0.1", int(port)), 5), server_hostname="api.example.com") as peer:
                peer.sendall(b"GET /health/presidio HTTP/1.1\r\nHost: api.example.com\r\nConnection: close\r\n\r\n")
                if peer.recv(100).startswith(b"HTTP/1.1 200"):
                    break
        except OSError:
            pass
        if time.monotonic() > deadline:
            break
        time.sleep(0.5)
    if "process" in app and app["process"].poll() is None:
        answers = run([sys.executable, questions, str(image), str(state), port], env=app["environment"], cwd=image,
                      capture_output=True, text=True, timeout=120)
        print(answers.stdout, answers.stderr, flush=True)
        app["process"].send_signal(signal.SIGTERM)


threading.Thread(target=ask).start()
sys.argv = ["enclave_bootstrap.py", *command]
try:
    status = bootstrap.main()
except Exception as error:
    app["process"] = popen(["true"])
    status = f"{error} ({error.__cause__})"
print(json.dumps({"stopped": status}))
