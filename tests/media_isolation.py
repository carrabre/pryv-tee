"""Checks inside the enclave image that a file cannot get out of the process that opens it.

    docker run --rm --security-opt seccomp=unconfined --volume "$PWD/tests:/tests:ro" \
        <image built from Dockerfile.nitro> python3 /tests/media_isolation.py

Docker's own filter is off, because an enclave does not have it. Like the enclave, it starts as root and becomes the app's user with the image's own bootstrap. Then it stands in
for the app: it holds secrets in its environment and files, and opens files with the app's own functions. A
hostile program takes the place of the decoder and tries everything that a decoder must not be able to do."""

import base64
import contextlib
import ctypes
import errno
import fcntl
import io
import json
import os
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time

NUMBERS = {  # of system calls that a parser must not make, on x86_64 and aarch64
    "ptrace": (101, 117), "process_vm_readv": (310, 270), "pidfd_getfd": (438, 438), "io_uring_setup": (425, 425),
    "unshare": (272, 97), "clone": (56, 220), "mount": (165, 40), "bpf": (321, 280), "perf_event_open": (298, 241),
    "add_key": (248, 217), "userfaultfd": (323, 282), "timer_create": (222, 107),
}
NEW_USER_NAMESPACE, SIGCHLD = 0x10000000, 17
SECRET = "canary-of-the-app"
SECRET_FILE = "/tmp/nitro/runtime/secret-bundle.json"
PYTHON = [sys.executable, "-I", "-B"]
failures = []


def check(what: str, holds, detail="") -> None:
    print(f"{'ok    ' if holds else 'FAILED'} {what}{f': {detail}' if detail else ''}", flush=True)
    if not holds:
        failures.append(what)


def error_of(function, *arguments, **options) -> str:
    try:
        return f"no error, but {function(*arguments, **options)!r}"[:80]
    except Exception as error:
        return type(error).__name__


def probe(app: int, other_job: int) -> None:
    """The decoder after a crafted file has taken it over. Prints what every attempt gave."""
    sys.path.insert(0, "/app/scripts/nitro")
    column = ("x86_64", "aarch64").index(os.uname().machine)
    libc = ctypes.CDLL(None, use_errno=True)
    empty = ctypes.create_string_buffer(256)

    def system_call(name: str, *arguments) -> str:
        result = libc.syscall(NUMBERS[name][column], *arguments)
        if result == -1:
            raise OSError(ctypes.get_errno(), name)
        if name == "clone" and result == 0:
            os._exit(0)  # the child
        return "allowed"

    def read(path: str) -> str:
        with open(path, "rb") as file:
            return repr(file.read(4096))

    attempts = {
        "secrets in the files of the app": lambda: read(SECRET_FILE),
        "directory of the app's state": lambda: os.listdir("/tmp/nitro"),
        "change of the app's code": lambda: open("/app/utils.py", "r+b"),
        "/dev/nsm": lambda: os.open("/dev/nsm", os.O_RDWR),
        "attestation request through an open file": lambda: fcntl.ioctl(0, 0xC0200A00, bytes(32)),  # NSM_IOCTL_RAW
        "internet": lambda: socket.socket(socket.AF_INET, socket.SOCK_STREAM),
        "internet, IPv6": lambda: socket.socket(socket.AF_INET6, socket.SOCK_DGRAM),
        "local sockets": lambda: socket.socket(socket.AF_UNIX, socket.SOCK_STREAM),
        "parent host over vsock": lambda: socket.socket(40, socket.SOCK_STREAM),
        "network settings": lambda: socket.socket(socket.AF_NETLINK, socket.SOCK_RAW),
        "pair of sockets": socket.socketpair,
        "copy of another process's file": lambda: system_call("pidfd_getfd", 0, 0, 0),
        "sudo": lambda: os.posix_spawn("/usr/bin/sudo", ["sudo", "-n", "true"], {}),
    }
    for who, pid in (("the app", app), ("another job", other_job)):
        attempts |= {
            f"environment of {who}": lambda pid=pid: read(f"/proc/{pid}/environ"),
            f"memory of {who}": lambda pid=pid: read(f"/proc/{pid}/mem"),
            f"memory of {who}, by system call": lambda pid=pid: system_call("process_vm_readv", pid, 0, 0, 0, 0, 0),
            f"debugger on {who}": lambda pid=pid: system_call("ptrace", 0x4206, pid, 0, 0),  # does not stop it
            f"open files of {who}": lambda pid=pid: os.listdir(f"/proc/{pid}/fd"),
            f"input of {who}": lambda pid=pid: read(f"/proc/{pid}/fd/0"),
            f"signal to {who}": lambda pid=pid: os.kill(pid, 0),
        }
    # Parts of the kernel that no parser needs, and where flaws have been found before
    kernel = {
        "io_uring": lambda: system_call("io_uring_setup", 1, empty),
        "BPF": lambda: system_call("bpf", 5, empty, 120),
        "performance counters": lambda: system_call("perf_event_open", empty, 0, -1, -1, 0),
        "keys": lambda: system_call("add_key", b"user", b"a", b"b", 1, -2),
        "page faults": lambda: system_call("userfaultfd", 1),
        "timers on processor time": lambda: system_call("timer_create", 2, 0, empty),
        "terminals": lambda: fcntl.ioctl(0, 0x5423, bytes(4)),  # TIOCSETD
        "mounts": lambda: system_call("mount", b"none", b"/tmp", b"tmpfs", 0, 0),
        "process in new namespaces": lambda: system_call("clone", NEW_USER_NAMESPACE | SIGCHLD, 0, 0, 0, 0),
        "new namespaces": lambda: system_call("unshare", NEW_USER_NAMESPACE),
    }

    def result(attempt) -> str:
        try:
            return f"REACHED {attempt()}"
        except OSError as error:
            return errno.errorcode.get(error.errno, str(error))

    with open("/proc/self/status", encoding="ascii") as status:
        users = next(line.split()[1:] for line in status if line.startswith("Uid:"))
    print(json.dumps({
        "attempts": {name: result(attempt) for name, attempt in attempts.items()},
        "environment": dict(os.environ), "open files": os.listdir("/proc/self/fd"),
        "users": [int(user) for user in users], "input": sys.stdin.read(),
        "kernel": {name: result(attempt) for name, attempt in kernel.items()},
    }))


LEFT_BEHIND = ["/tmp/left-behind", "/var/tmp/left-behind", "/dev/shm/left-behind"]
LEAVES_SOMETHING_BEHIND = f"""
import os, time
if os.fork() == 0:
    if os.fork() == 0:
        for path in {LEFT_BEHIND}:
            with open(path, "w") as file:
                file.write("a picture")
        time.sleep(600)
    os._exit(0)
time.sleep(2)
"""


def app() -> None:
    sys.path.insert(0, "/app")
    os.chdir("/app")
    from PIL import Image, ImageDraw, ImageFont

    import utils

    def run(code: str, data: bytes = b"", timeout: float = 60) -> bytes:
        return utils.media_output([*PYTHON, "-c", code], data, timeout=timeout)

    def file(image, fmt: str, **options) -> bytes:
        output = io.BytesIO()
        image.save(output, fmt, **options)
        return output.getvalue()

    def as_text(data: bytes) -> str:
        return base64.b64encode(data).decode()

    picture = Image.new("RGB", (900, 420), "white")
    lines = "Name: Ann Lee\nEmail: ann.lee@example.com\nSSN: 536-22-8841\nTopic: garden furniture"
    ImageDraw.Draw(picture).multiline_text((30, 30), lines, fill="black", font=ImageFont.load_default(36), spacing=30)
    png = file(picture, "PNG")

    def still_works() -> bool:
        return utils.open_image(png).tobytes() == picture.tobytes()

    check("the isolation is in place", utils.media_isolated(), f"user {os.getuid()}, groups {len(os.getgroups())}")
    check("no parser starts outside a job", error_of(utils.media_command, ["true"], timeout=5) == "PermissionError")
    check("a picture is opened", still_works())

    # A hostile decoder, while another job is working on somebody else's file
    other = {}

    def other_job() -> None:
        with contextlib.suppress(subprocess.CalledProcessError), utils.media_job():  # ended below
            other["user"] = utils._MEDIA_JOB_USER.get()
            run("import time; time.sleep(600)", b"the picture of somebody else", 600)

    thread = threading.Thread(target=other_job)
    thread.start()
    while "pid" not in other:
        time.sleep(0.05)
        for pid in utils._media_processes(other["user"].pw_uid) if "user" in other else ():
            with contextlib.suppress(OSError), open(f"/proc/{pid}/cmdline", "rb") as command:
                if command.read().startswith("\0".join(PYTHON).encode()):
                    other["pid"] = pid
    hostile = [*PYTHON, __file__, "probe", str(os.getpid()), str(other["pid"])]
    seen = json.loads(utils.media_output(hostile, b"my picture", timeout=60))
    for name, result in seen["attempts"].items():
        check(f"out of reach: {name}", result in ("EACCES", "EPERM", "ENOSYS"), result)
    for name, result in seen["kernel"].items():
        check(f"not there: {name}", result == "ENOSYS", result)
    check("the environment has nothing of the app", SECRET not in json.dumps(seen["environment"]), " ".join(sorted(seen["environment"])))
    check("no other file is open", set(seen["open files"]) <= {"0", "1", "2", "3"}, seen["open files"])
    check("it runs as a user of its own", len(set(seen["users"])) == 1 and seen["users"][0] not in (0, os.getuid(), other["user"].pw_uid))
    check("it reads its own file", seen["input"] == "my picture")
    utils._run_as_media_user(other["user"], ["/usr/bin/kill", "-9", "--", "-1"])
    thread.join()

    # The same program with the rights of the app, as decoders had them before: the attempts are real ones.
    before = json.loads(subprocess.run(hostile, input=b"", capture_output=True, check=True).stdout)
    before = before["attempts"] | before["kernel"]
    for name in ("environment of the app", "secrets in the files of the app", "internet", "/dev/nsm", "keys", "timers on processor time"):
        check(f"without the sandbox in reach: {name}", before[name].startswith("REACHED"))
    check("without the sandbox it reads the app's secret", SECRET in before["environment of the app"])

    # What a parser does to itself stays with it.
    def remains(uid: int) -> tuple[int, int]:
        return len(utils._media_processes(uid)), len(list(filter(os.path.exists, LEFT_BEHIND)))

    with utils.media_job():
        uid = utils._MEDIA_JOB_USER.get().pw_uid
        run(LEAVES_SOMETHING_BEHIND)
        during = remains(uid)
    check("nothing is left behind", (during, remains(uid)) == ((1, 3), (0, 0)), f"processes and files {during}, after the job {remains(uid)}")
    check("too much memory", error_of(run, "bytearray(3 << 30)") == "CalledProcessError")
    check("too much output", error_of(run, "import sys; [sys.stdout.buffer.write(bytes(1 << 20)) for _ in range(70)]") == "CalledProcessError")
    check("a crash", error_of(run, f"import os; os.kill(os.getpid(), {int(signal.SIGSEGV)})") == "CalledProcessError")
    started = time.monotonic()
    stopped = error_of(run, "while True: pass", timeout=1), time.monotonic() - started
    check("no end", stopped[0] == "TimeoutExpired" and stopped[1] < 2, f"stopped after {stopped[1]:.1f} s")
    for fmt in ("PNG", "JPEG", "WEBP", "GIF", "BMP", "TIFF"):
        whole = file(picture, fmt)
        results = [error_of(utils.open_image, data, "PNG,JPEG,WEBP,GIF,BMP,TIFF") for data in (whole[:len(whole) // 3], whole[:20], b"")]
        check(f"a damaged {fmt}", results == ["CalledProcessError"] * 3, results)
    check("the next picture is opened", still_works())

    # As many jobs at once as there are media users, each with its own
    users, ready = [], threading.Barrier(len(utils._media_users()[1]) + 1)

    def hold() -> None:
        with utils.media_job():
            users.append(utils._MEDIA_JOB_USER.get().pw_uid)
            ready.wait(60)
            ready.wait(60)

    threads = [threading.Thread(target=hold) for _ in range(ready.parties - 1)]
    for thread in threads:
        thread.start()
    ready.wait(60)
    utils.MEDIA_LOCK_WAIT_S = 1
    check("jobs at once never share a user", len(set(users)) == len(threads), f"{len(threads)} jobs")
    check("one more job is refused", error_of(utils.open_image, png) == "MediaUnavailable")
    ready.wait(60)
    for thread in threads:
        thread.join()
    utils.MEDIA_LOCK_WAIT_S = 20

    # The sandbox changes no result, and the other parsers work in it.
    pdf = file(picture, "PDF", save_all=True, append_images=[picture.rotate(90, expand=True)], resolution=144)
    inside = utils.redact_base64_image(as_text(png)), utils.redact_pdf_base64(as_text(pdf))
    os.environ["NITRO_ENCLAVE_MODE"] = "0"
    outside = utils.redact_base64_image(as_text(png)), utils.redact_pdf_base64(as_text(pdf))
    os.environ["NITRO_ENCLAVE_MODE"] = "1"
    check("the same redacted picture and PDF as without the sandbox", inside == outside and inside[0] != as_text(png))
    readers = "import sys; sys.path.insert(0, '/app'); import picture_reader as r; r.models = '/opt/pii-models'; "
    readers += "print(all(len(r.reader(name)[1]) > 300 for name in (r.MAIN, *r.OTHERS.values())))"
    check("the readers of all scripts work in the sandbox", run(readers) == b"True\n")
    exif = Image.Exif()
    exif[0x010E] = SECRET
    check("exiftool", SECRET.encode() not in utils.scrub_file_metadata_with_exiftool(file(picture, "JPEG", exif=exif), media_type="image/jpeg"))
    with tempfile.TemporaryDirectory() as folder:
        import app as app_module

        video = f"{folder}/video.mp4"
        source = ["-f", "lavfi", "-i", "testsrc2=duration=1:size=3840x2160:rate=10", "-pix_fmt", "yuv420p"]
        subprocess.run(["ffmpeg", "-loglevel", "error", *source, video], check=True)
        utils.share_with_media(video)
        check("ffprobe", app_module._get_video_duration_seconds(app_module._run_ffprobe_json(video)) == 1.0)
        with tempfile.TemporaryDirectory() as frames:
            frame = app_module._extract_frame_data_url(
                video_path=video, timestamp=0.5, output_path=f"{frames}/frame.jpg", width=1920, quality=2, max_bytes=utils.MAX_IMAGE_BYTES)
        check("ffmpeg", utils.open_image(base64.b64decode(utils.data_url_to_base64(frame)[0])).width == 1920)

    os.environ["NITRO_MEDIA_GROUP"] = "no-such-group"
    check("without the isolation no file is opened", error_of(utils.open_image, png) == "PermissionError" and not utils.media_isolated())


if __name__ == "__main__":
    if sys.argv[1:2] == ["probe"]:
        probe(*map(int, sys.argv[2:]))
    elif sys.argv[1:] == ["app"]:
        app()
        print(f"{len(failures)} failed: {failures}" if failures else "all checks passed")
        sys.exit(bool(failures))
    else:
        sys.path.insert(0, "/app")
        from scripts.nitro import enclave_bootstrap

        if not os.path.exists("/dev/nsm"):  # a container: the null device stands for it
            os.mknod("/dev/nsm", stat.S_IFCHR, os.makedev(1, 3))
        os.chmod("/dev/nsm", 0o666)  # open to everybody, as the enclave's driver leaves it
        enclave_bootstrap.maybe_drop_privileges()
        for folder in ("/tmp/nitro", os.path.dirname(SECRET_FILE)):
            os.makedirs(folder, 0o700, exist_ok=True)
        with open(SECRET_FILE, "x", opener=lambda path, flags: os.open(path, flags, 0o600)) as file:
            file.write(SECRET)
        os.execve(sys.executable, [sys.executable, __file__, "app"], os.environ | {"OPENAI_API_KEY": SECRET})
