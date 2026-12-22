#!/usr/local/bin/python3 -IS
"""Runs one command as a media user with no network (enclave). Installed root-owned and
executable as /usr/local/lib/pryv-media-sandbox, the only command the sudo rule lets the app user
run as a media user (utils.media_command):  pryv-media-sandbox PROGRAM [ARG ...]

Before PROGRAM starts, it and everything it runs (timeout(1), the parser, its children) get
RLIMIT_NPROC = MAX_TASKS, RLIMIT_FSIZE = MAX_FILE_BYTES, RLIMIT_AS = MAX_MEMORY_BYTES, no core
dumps, the first place in line when memory runs out (so the kernel ends a parser and not the app),
no_new_privs (setuid and file capabilities no longer raise privileges) and a seccomp filter that
fails with EACCES:
socket(), socketpair() and io_uring_setup(), so no egress or KMS proxy, local port or vsock to
the parent; ptrace(), process_vm_readv/writev() and pidfd_getfd(), so no access to another
process; and the NSM ioctl, so no attestation document even if /dev/nsm could be opened. Any
other syscall ABI (i386, x32, 32-bit Arm) is refused. Standard library only; -I -S load nothing
else.
"""

import ctypes
import errno
import os
import resource
import sys

MAX_TASKS = 256  # processes and threads of a media user; ffmpeg starts a few dozen
MAX_FILE_BYTES = 64 * 1024 * 1024  # largest file a parser may write
MAX_MEMORY_BYTES = 2 * 1024 * 1024 * 1024  # address space of one process
NSM_IOCTL_RAW = 0xC0200A00  # _IOWR(0x0A, 0, struct nsm_raw), linux/nsm.h
# seccomp_data.arch, ioctl() and the denied syscalls on each machine.
_MACHINES = {
    "x86_64": (0xC000003E, 16, {
        "socket": 41, "socketpair": 53, "ptrace": 101, "process_vm_readv": 310,
        "process_vm_writev": 311, "io_uring_setup": 425, "pidfd_getfd": 438,
    }),
    "aarch64": (0xC00000B7, 29, {
        "socket": 198, "socketpair": 199, "ptrace": 117, "process_vm_readv": 270,
        "process_vm_writev": 271, "io_uring_setup": 425, "pidfd_getfd": 438,
    }),
}
_ALLOW, _DENY, _KILL = 0x7FFF0000, 0x00050000 | errno.EACCES, 0x80000000
_PR_SET_NO_NEW_PRIVS = 38
_PR_SET_SECCOMP = 22
_SECCOMP_MODE_FILTER = 2


class _SockFilter(ctypes.Structure):
    _fields_ = [
        ("code", ctypes.c_uint16),
        ("jt", ctypes.c_uint8),
        ("jf", ctypes.c_uint8),
        ("k", ctypes.c_uint32),
    ]


class _SockFprog(ctypes.Structure):
    _fields_ = [("len", ctypes.c_uint16), ("filter", ctypes.POINTER(_SockFilter))]


def seccomp_program(machine: str) -> list[tuple[int, int, int, int]]:
    """Classic BPF over struct seccomp_data: nr at offset 0, arch at 4, the low 32 bits of
    args[1] (the ioctl command, an unsigned int for the kernel) at 24 on these little-endian
    machines."""
    arch, ioctl_nr, denied = _MACHINES[machine]
    code = [("ld", 4), ("jeq", arch, None, "kill"), ("ld", 0), ("jge", 0x40000000, "deny", None)]
    code += [("jeq", nr, "deny", None) for nr in denied.values()]
    code += [("jeq", ioctl_nr, None, "allow"), ("ld", 24), ("jeq", NSM_IOCTL_RAW, "deny", "allow")]
    target = {"allow": len(code), "deny": len(code) + 1, "kill": len(code) + 2}
    program = []
    for index, (op, k, *labels) in enumerate(code):
        if op == "ld":
            program.append((0x20, 0, 0, k))  # BPF_LD | BPF_W | BPF_ABS
            continue
        jt, jf = (0 if label is None else target[label] - index - 1 for label in labels)
        program.append((0x15 if op == "jeq" else 0x35, jt, jf, k))  # BPF_JMP | BPF_JEQ/JGE | BPF_K
    return program + [(0x06, 0, 0, _ALLOW), (0x06, 0, 0, _DENY), (0x06, 0, 0, _KILL)]


def main(argv: list[str]) -> None:
    command = argv[1:]
    if not command:
        raise SystemExit("media_sandbox: no program")
    program = seccomp_program(os.uname().machine)  # KeyError on any other machine: nothing runs
    rules = (_SockFilter * len(program))(*(_SockFilter(*rule) for rule in program))
    fprog = _SockFprog(len(program), ctypes.cast(rules, ctypes.POINTER(_SockFilter)))
    resource.setrlimit(resource.RLIMIT_NPROC, (MAX_TASKS, MAX_TASKS))
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_FILE_BYTES, MAX_FILE_BYTES))
    resource.setrlimit(resource.RLIMIT_AS, (MAX_MEMORY_BYTES, MAX_MEMORY_BYTES))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    with open("/proc/self/oom_score_adj", "w", encoding="ascii") as score:
        score.write("1000")
    libc = ctypes.CDLL(None, use_errno=True)
    zero = ctypes.c_ulong(0)
    if libc.prctl(_PR_SET_NO_NEW_PRIVS, ctypes.c_ulong(1), zero, zero, zero) != 0 or libc.prctl(
        _PR_SET_SECCOMP, ctypes.c_ulong(_SECCOMP_MODE_FILTER), ctypes.byref(fprog), zero, zero
    ) != 0:
        raise SystemExit(f"media_sandbox: seccomp unavailable (errno {ctypes.get_errno()})")
    os.execvp(command[0], command)


if __name__ == "__main__":
    main(sys.argv)
