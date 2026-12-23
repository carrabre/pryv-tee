#!/usr/local/bin/python3 -IS
"""Runs one command as a media user, with only the system calls that the parsers need (enclave).
Installed root-owned and executable as /usr/local/lib/pryv-media-sandbox, the only command the sudo
rule lets the app user run as a media user (utils.media_command):  pryv-media-sandbox PROGRAM [ARG ...]

Before PROGRAM starts, it and everything it runs (timeout(1), the parser, its children) get
RLIMIT_NPROC = MAX_TASKS, RLIMIT_FSIZE = MAX_FILE_BYTES, RLIMIT_AS = MAX_MEMORY_BYTES, no core
dumps, the first place in line when memory runs out (so the kernel ends a parser and not the app),
no_new_privs (setuid and file capabilities no longer raise privileges) and a seccomp filter that
allows the calls below. Every other one fails with ENOSYS, as if the kernel did not have it. So a
parser that a crafted file has taken over has no socket, and thus no egress or KMS proxy, local port
or vsock to the parent; no access to another process; no attestation document, even if /dev/nsm could
be opened; and most of the kernel is out of its reach when it looks for a flaw there: namespaces,
mounts, BPF, performance counters, keys, io_uring, terminals. A call for another kind of machine
(i386, 32-bit Arm) ends the process. Standard library only; -I -S load nothing else.
"""

import ctypes
import os
import resource
import sys

MAX_TASKS = 256  # processes and threads of a media user; ffmpeg starts a few dozen
MAX_FILE_BYTES = 64 * 1024 * 1024  # largest file a parser may write
MAX_MEMORY_BYTES = 2 * 1024 * 1024 * 1024  # address space of one process
# seccomp_data.arch, and the column below
_MACHINES = {"x86_64": (0xC000003E, 0), "aarch64": (0xC00000B7, 1)}
# The numbers of the calls on both machines. strace saw the parsers make these on many kinds of files. The clock
# and waiting calls were added: the C library makes them where it cannot read the clock without the kernel. Linux
# 4.14, the enclave's kernel, has all of them. For newer ones, such as clone3, the C library has a way without.
_CALLS = {
    # files
    "read": (0, 63), "write": (1, 64), "writev": (20, 66), "pread64": (17, 67), "lseek": (8, 62), "openat": (257, 56),
    "close": (3, 57), "fcntl": (72, 25), "ioctl": (16, 29), "stat": (4, None), "lstat": (6, None), "fstat": (5, 80),
    "newfstatat": (262, 79), "access": (21, None), "faccessat": (269, 48), "readlink": (89, None), "readlinkat": (267, 78),
    "getdents64": (217, 61), "getcwd": (79, 17), "fchdir": (81, 50), "statfs": (137, 43), "fstatfs": (138, 44),
    "mkdir": (83, None), "mkdirat": (258, 34), "unlink": (87, None), "unlinkat": (263, 35), "rename": (82, None),
    "renameat": (264, 38), "chmod": (90, None), "fchmodat": (268, 53),
    # memory
    "mmap": (9, 222), "munmap": (11, 215), "mremap": (25, 216), "mprotect": (10, 226), "madvise": (28, 233), "brk": (12, 214),
    # processes and threads
    "execve": (59, 221), "clone": (56, 220), "exit": (60, 93), "exit_group": (231, 94), "wait4": (61, 260), "kill": (62, 129),
    "tgkill": (234, 131), "setpgid": (109, 154), "getpid": (39, 172), "gettid": (186, 178), "getuid": (102, 174),
    "geteuid": (107, 175), "getgid": (104, 176), "getegid": (108, 177), "set_tid_address": (218, 96),
    "set_robust_list": (273, 99), "arch_prctl": (158, None), "prctl": (157, 167), "futex": (202, 98),
    "sched_yield": (24, 124), "sched_getaffinity": (204, 123), "sched_setaffinity": (203, 122), "prlimit64": (302, 261),
    "getrusage": (98, 165),
    # signals and time
    "rt_sigaction": (13, 134), "rt_sigprocmask": (14, 135), "rt_sigreturn": (15, 139), "rt_sigsuspend": (130, 133),
    "sigaltstack": (131, 132), "restart_syscall": (219, 128), "timer_create": (222, 107), "timer_settime": (223, 110),
    "time": (201, None), "gettimeofday": (96, 169), "clock_gettime": (228, 113), "clock_getres": (229, 114),
    "nanosleep": (35, 101), "clock_nanosleep": (230, 115), "poll": (7, None), "ppoll": (271, 73), "select": (23, None),
    "pselect6": (270, 72),
    # the machine
    "uname": (63, 160), "sysinfo": (99, 179), "getcpu": (309, 168), "getrandom": (318, 278),
}
# Of these three only some commands: whether a file is a terminal, and closing it before another program starts;
_IOCTL = (0x5401, 0x5451)  # TCGETS, FIOCLEX
# core dumps off, the name of a thread, and questions about the process and the processor;
_PRCTL = (3, 4, 15, 16, 23, 51, 64)  # GET_/SET_DUMPABLE, SET_/GET_NAME, CAPBSET_READ, SVE_GET_VL, SME_GET_VL
_TIMER_CLOCKS = (0,)  # and CLOCK_REALTIME for timeout(1), but no timer on processor time
_NEW_NAMESPACES = 0x7E020000  # flags of clone(), CLONE_NEW...: a process has to stay in those of the enclave
_ALLOW, _REFUSE, _KILL = 0x7FFF0000, 0x00050000 | 38, 0x80000000  # 38 is ENOSYS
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
    """Classic BPF over struct seccomp_data: the number of the call at offset 0, the machine at 4, and
    the low 32 bits of its first two arguments at 16 and 24, on these little-endian machines. The
    kernel, too, reads only 32 bits of the arguments that are compared here."""
    arch, column = _MACHINES[machine]
    calls = {name: numbers[column] for name, numbers in _CALLS.items() if numbers[column] is not None}
    looked_at = {calls.pop(name): name for name in ("clone", "ioctl", "prctl", "timer_create")}

    def one_of(values) -> list[tuple]:
        *others, last = values
        return [*(("equal", value, "allow", None) for value in others), ("equal", last, "allow", "refuse")]

    # Names of places, and instructions: a value, and where to go if it holds and if not (None: to the next one)
    code = [
        ("load", 4), ("equal", arch, None, "kill"),
        ("load", 0), *(("equal", number, name, None) for number, name in looked_at.items()), *one_of(calls.values()),
        "clone", ("load", 16), ("any bit", _NEW_NAMESPACES, "refuse", "allow"),
        "ioctl", ("load", 24), *one_of(_IOCTL),
        "prctl", ("load", 16), *one_of(_PRCTL),
        "timer_create", ("load", 16), *one_of(_TIMER_CLOCKS),
        "refuse", ("return", _REFUSE), "allow", ("return", _ALLOW), "kill", ("return", _KILL),
    ]
    places, instructions = {}, []
    for line in code:
        if isinstance(line, str):
            places[line] = len(instructions)
        else:
            instructions.append(line)
    # BPF_LD | BPF_W | BPF_ABS, BPF_RET | BPF_K, and BPF_JMP | BPF_K with BPF_JEQ and with BPF_JSET
    operations = {"load": 0x20, "return": 0x06, "equal": 0x15, "any bit": 0x45}
    program = []
    for index, (operation, value, *targets) in enumerate(instructions):
        jumps = [0 if target is None else places[target] - index - 1 for target in targets] or [0, 0]
        program.append((operations[operation], *jumps, value))
    return program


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
