"""What the worker process may touch: files, programs, the network (REVIEW_ACTIONS 128).

Every other layer works inside Python or inside an interpreter: the validator,
the boundary, the process and evaluation gates, the Maxima and GAP refusals
(item 127). Sage also starts interpreters as separate processes it drives with
text (gp, Singular, Maxima through pexpect), and C code below Python can open
files and start programs without an audit hook seeing it. Linux's Landlock
confines a process and everything it starts, from the kernel, whatever code
asks.

So once the worker has started Sage, it confines itself (`confine`), in the
worker process only, and the processes it starts inherit it:

- it may read and run what is installed (the system directories, Python's and
  Sage's prefixes, `sys.path`, the locations `sage.env` resolves and where the
  programs on `PATH` really are), but no rule covers the home directory or a
  directory holding it;
- it may read the system's configuration and `/sys`, its own `/proc` entry
  and the system-wide `/proc` files programs read (not another process's
  entry, its command line included), and the devices it uses, and nothing
  else in the home directory: not `~/.ssh`, not cloud credentials, not your
  projects;
- it may write only in its own directory, which the server makes for it and
  removes, holding its home (because what Sage keeps in `DOT_SAGE` runs in
  every later Sage) and its temporary files, and in an `MPLCONFIGDIR` an
  operator set, never where code is, and run nothing it wrote; in
  `/dev/shm` it may make and remove the files POSIX semaphores are (Singular
  needs them), but not list the directory, which holds every process's;
- it may open no TCP connection and bind no TCP port (from Landlock ABI 4),
  create no UNIX socket (a seccomp filter: Landlock does not cover the
  session bus, through which `systemd-run --user` runs anything), and send no
  signal to and reach no abstract socket of a process outside it (from ABI
  6); every thread is confined where the kernel can (ABI 8), and what stayed
  outside is reported.

Landlock is Linux only (kernel 5.13 and later, and a container must let its
system calls through, as Docker's and containerd's default profiles do). Where
it is unavailable the worker runs as before and says so once in its log and in
`check_sage_health`; `SAGEMATH_MCP_SECURITY_REQUIRE_LANDLOCK=1` makes it a
startup error instead. The published container image sets it.
"""

from __future__ import annotations

import ctypes
import os
import platform
import re
import stat
import sys
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

# System calls, the same number on every architecture Linux has numbered
# since 5.13 (the unified table).
_CREATE_RULESET = 444
_ADD_RULE = 445
_RESTRICT_SELF = 446
_CREATE_RULESET_VERSION = 1
_RULE_PATH_BENEATH = 1
_PR_SET_NO_NEW_PRIVS = 38
# landlock_restrict_self's flag for every thread of the process (ABI 8)
_RESTRICT_SELF_TSYNC = 1 << 3

# File-system rights (linux/landlock.h).
EXECUTE = 1 << 0
WRITE_FILE = 1 << 1
READ_FILE = 1 << 2
READ_DIR = 1 << 3
REMOVE_DIR = 1 << 4
REMOVE_FILE = 1 << 5
MAKE_CHAR = 1 << 6
MAKE_DIR = 1 << 7
MAKE_REG = 1 << 8
MAKE_SOCK = 1 << 9
MAKE_FIFO = 1 << 10
MAKE_BLOCK = 1 << 11
MAKE_SYM = 1 << 12
REFER = 1 << 13  # ABI 2
TRUNCATE = 1 << 14  # ABI 3
IOCTL_DEV = 1 << 15  # ABI 5
# Network rights (ABI 4) and scopes (ABI 6).
NET_BIND_TCP = 1 << 0
NET_CONNECT_TCP = 1 << 1
SCOPE_ABSTRACT_UNIX_SOCKET = 1 << 0
SCOPE_SIGNAL = 1 << 1

# The rights a rule on a file, rather than a directory, may carry.
FILE_RIGHTS = EXECUTE | WRITE_FILE | READ_FILE | TRUNCATE | IOCTL_DEV
READ = READ_FILE | READ_DIR
READ_EXEC = READ | EXECUTE
WRITE = (
    READ | WRITE_FILE | REMOVE_DIR | REMOVE_FILE | MAKE_DIR | MAKE_REG | MAKE_SOCK
    | MAKE_FIFO | MAKE_SYM | REFER | TRUNCATE
)
DEVICE = READ_FILE | WRITE_FILE | IOCTL_DEV
# What a POSIX semaphore or shared memory object takes (glibc creates it under
# a temporary name, links it into place and unlinks it): not listing the
# directory, which holds every process's objects, nor making directories,
# links, sockets or FIFOs there.
SHARED_MEMORY = READ_FILE | WRITE_FILE | MAKE_REG | REMOVE_FILE | TRUNCATE

REQUIRE_VARIABLE = "SAGEMATH_MCP_SECURITY_REQUIRE_LANDLOCK"


def handled_fs(abi: int) -> int:
    """The file-system rights a kernel offering *abi* can confine."""
    rights = (1 << 13) - 1
    if abi >= 2:
        rights |= REFER
    if abi >= 3:
        rights |= TRUNCATE
    if abi >= 5:
        rights |= IOCTL_DEV
    return rights


class _RulesetAttr(ctypes.Structure):
    _fields_ = [
        ("handled_access_fs", ctypes.c_uint64),
        ("handled_access_net", ctypes.c_uint64),
        ("scoped", ctypes.c_uint64),
    ]


class _PathBeneathAttr(ctypes.Structure):
    # The kernel's struct is packed: 12 bytes, `parent_fd` at offset 8. `_pack_`
    # gives that with ctypes' MSVC-style layout, which Python 3.14 wants named
    # (an implicit one is deprecated, an error from 3.19); 3.12 and 3.13 ignore
    # `_layout_` and lay it out the same.
    _pack_ = 1
    _layout_ = "ms"
    _fields_ = [
        ("allowed_access", ctypes.c_uint64),
        ("parent_fd", ctypes.c_int32),
    ]


class _SockFilter(ctypes.Structure):
    _fields_ = [
        ("code", ctypes.c_uint16), ("jt", ctypes.c_uint8), ("jf", ctypes.c_uint8),
        ("k", ctypes.c_uint32),
    ]


class _SockFprog(ctypes.Structure):
    _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.POINTER(_SockFilter))]


# Per architecture: its audit number, socket(2)'s numbers (x86-64's x32 one
# too) and seccomp(2)'s.
_SYSCALLS = {
    "x86_64": (0xC000003E, (41, 41 | 0x40000000), 317),
    "aarch64": (0xC00000B7, (198, 198), 277),
}
_SECCOMP_SET_MODE_FILTER = 1
_SECCOMP_FILTER_FLAG_TSYNC = 1


def unix_socket_filter(machine: str) -> list[tuple[int, int, int, int]] | None:
    """A seccomp program refusing `socket(AF_UNIX, ...)` with EACCES, and
    every system call of another architecture (none of Sage's programs uses
    one, and a filter that let them through could be stepped around).

    Landlock does not cover connecting to a pathname UNIX socket, and the
    user's session bus is one (`/run/user/<uid>/bus`): through it
    `systemd-run --user` runs anything, unconfined. A connected pair
    (`socketpair`, which Python's multiprocessing uses) reaches nothing
    outside and stays offered."""
    known = _SYSCALLS.get(machine)
    if known is None:
        return None
    arch, (socket_call, other_socket_call), _ = known
    load, equal, ret = 0x20, 0x15, 0x06
    allow, refuse = 0x7FFF0000, 0x00050000 | 13  # SECCOMP_RET_ERRNO | EACCES
    return [
        (load, 0, 0, 4),                 # the architecture
        (equal, 1, 0, arch),
        (ret, 0, 0, refuse),
        (load, 0, 0, 0),                 # the system call
        (equal, 2, 0, socket_call),
        (equal, 1, 0, other_socket_call),
        (ret, 0, 0, allow),
        (load, 0, 0, 16),                # socket's first argument, the domain
        (equal, 0, 1, 1),                # AF_UNIX
        (ret, 0, 0, refuse),
        (ret, 0, 0, allow),
    ]


class Kernel:
    """Landlock's three system calls, `no_new_privs` and seccomp, through libc."""

    def __init__(self, libc: Any = None) -> None:
        self._libc = libc if libc is not None else ctypes.CDLL(None, use_errno=True)

    def _call(self, number: int, *args: Any) -> int:
        result = int(self._libc.syscall(number, *args))
        if result < 0:
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code))
        return result

    def abi(self) -> int:
        """The Landlock ABI this kernel offers, or 0."""
        try:
            return self._call(
                _CREATE_RULESET, None, ctypes.c_size_t(0), ctypes.c_uint32(_CREATE_RULESET_VERSION)
            )
        except OSError:
            return 0

    def create_ruleset(self, fs: int, net: int, scoped: int) -> int:
        attr = _RulesetAttr(fs, net, scoped)
        return self._call(
            _CREATE_RULESET, ctypes.byref(attr), ctypes.c_size_t(ctypes.sizeof(attr)),
            ctypes.c_uint32(0),
        )

    def add_path(self, ruleset: int, allowed: int, fd: int) -> None:
        attr = _PathBeneathAttr(allowed, fd)
        self._call(
            _ADD_RULE, ctypes.c_int(ruleset), ctypes.c_int(_RULE_PATH_BENEATH),
            ctypes.byref(attr), ctypes.c_uint32(0),
        )

    def restrict(self, ruleset: int, every_thread: bool = False) -> None:
        if int(self._libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0)) != 0:
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code))
        flags = _RESTRICT_SELF_TSYNC if every_thread else 0
        self._call(_RESTRICT_SELF, ctypes.c_int(ruleset), ctypes.c_uint32(flags))

    def filter_system_calls(self, machine: str, program: list[tuple[int, int, int, int]]) -> None:
        """Install a seccomp *program* on every thread (needs `no_new_privs`)."""
        instructions = (_SockFilter * len(program))(*(_SockFilter(*entry) for entry in program))
        fprog = _SockFprog(len(program), instructions)
        self._call(
            _SYSCALLS[machine][2], ctypes.c_uint(_SECCOMP_SET_MODE_FILTER),
            ctypes.c_uint(_SECCOMP_FILTER_FLAG_TSYNC), ctypes.byref(fprog),
        )


@dataclass(frozen=True)
class Confinement:
    """What `confine` did: the ABI it used, or why it confined nothing."""

    abi: int
    reason: str = ""
    # what confined less than the whole process, when something did
    gaps: tuple[str, ...] = ()

    @property
    def confined(self) -> bool:
        return self.abi > 0

    def describe(self) -> str:
        if not self.confined:
            return f"none: {self.reason}"
        gaps = f"; {'; '.join(self.gaps)}" if self.gaps else ""
        return f"landlock (ABI {self.abi}{gaps})"


@dataclass
class Rules:
    """Paths and the rights beneath each; missing paths are skipped."""

    entries: list[tuple[str, int]] = field(default_factory=list)

    def add(self, rights: int, paths: Iterable[str | os.PathLike[str] | None]) -> None:
        for path in paths:
            if path:
                self.entries.append((os.fspath(path), rights))

    def keeping_out(self, protected: Iterable[str]) -> Rules:
        """These rules without a rule on a *protected* directory or a directory
        holding one (the home directory, reached through a `sys.path` entry for
        the directory the server was started in, or `/`), and without a write
        rule on a directory that holds code or lies within code: a worker must
        not change what a later, unconfined process runs (uvx installs the
        server into `~/.cache/uv`)."""
        kept_out = [os.path.realpath(path) for path in protected]
        resolved = [(path, rights, os.path.realpath(path)) for path, rights in self.entries]
        outside = [
            entry for entry in resolved if not any(_within(inner, entry[2]) for inner in kept_out)
        ]
        code = [real for _, rights, real in outside if rights & EXECUTE]
        kept = Rules()
        kept.entries = [
            (path, rights) for path, rights, real in outside
            if not (rights & WRITE_FILE
                    and any(_within(real, root) or _within(root, real) for root in code))
        ]
        return kept


def _within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def _sage_directories() -> list[str]:
    """Where Sage is installed and where `sage.env` finds its data and
    programs (an operator can move `CREMONA_LARGE_DATA_DIR`, `GRAPHS_DATA_DIR`
    and the like anywhere): its configuration names, which are upper case.
    Not `DOT_SAGE` and the startup file in it, which are the worker's own
    private home, not part of the installation (nor passagemath's `home_dir`,
    which is `HOME`)."""
    try:
        from sage import env
    except ImportError:
        return []
    return [
        part for name, value in sorted(vars(env).items())
        if isinstance(value, str) and _CONFIGURATION.fullmatch(name)
        and name not in {"DOT_SAGE", "SAGE_STARTUP_FILE"}
        for part in value.split(os.pathsep) if os.path.isabs(part)  # SAGE_DATA_PATH is a list
    ]


_CONFIGURATION = re.compile(r"[A-Z][A-Z0-9_]*")


def _program_directories() -> list[str]:
    """Where the programs on `PATH` really are. Landlock judges the file a
    symbolic link resolves to, and Nix, Guix and Homebrew on Linux link from
    `PATH` into stores of their own."""
    stores = ["/nix/store", "/gnu/store", "/home/linuxbrew/.linuxbrew"]
    entries = os.environ.get("PATH", "").split(os.pathsep)
    return stores + [os.path.realpath(entry) for entry in entries if os.path.isabs(entry)]


# The system-wide files under /proc that programs read (CPU and memory
# counts, kernel settings, mounts); not the other processes' entries.
_PROC_FILES = ("cpuinfo", "meminfo", "stat", "loadavg", "uptime", "version", "filesystems",
               "mounts", "sys")


def worker_rules(writable: Iterable[str], protected: Iterable[str] = ()) -> Rules:
    """What a Sage worker needs. It writes only in *writable* (its own
    directory, which holds its home and its temporary directory, so no worker
    writes where another keeps anything) and in `MPLCONFIGDIR` if an operator
    set one, and reads nothing of the *protected* directories (the real home
    directory) beyond what is installed there."""
    writable = list(writable)
    rules = Rules()
    rules.add(READ_EXEC, ["/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32", "/opt"])
    rules.add(READ_EXEC, [sys.prefix, sys.exec_prefix, sys.base_prefix, sys.base_exec_prefix])
    rules.add(READ_EXEC, [os.path.dirname(os.path.realpath(sys.executable))])
    rules.add(READ_EXEC, [entry for entry in sys.path if entry and os.path.isdir(entry)])
    own = [os.path.realpath(path) for path in (*writable, tempfile.gettempdir())]
    rules.add(READ_EXEC, [path for path in _sage_directories()
                          if not any(_within(os.path.realpath(path), root) for root in own)])
    rules.add(READ_EXEC, [path for path in _program_directories()
                          if not any(_within(path, os.path.realpath(home)) for home in protected)])
    # Not all of /proc: every process's command line is there; the worker's
    # own entry (resolved now, as the rule is made) and the system-wide
    # files programs read are enough (their descriptors stay open: `_add`).
    # Not all of /dev: the devices the worker uses, and /dev/shm below
    # (follow-up to #371).
    rules.add(READ, ["/etc", "/sys", "/run/systemd/resolve", "/proc/self",
                     *(f"/proc/{name}" for name in _PROC_FILES)])
    rules.add(DEVICE, ["/dev/null", "/dev/zero", "/dev/full", "/dev/random", "/dev/urandom",
                       "/dev/tty", "/dev/ptmx"])
    rules.add(DEVICE | READ_DIR, ["/dev/pts"])
    # Singular's resources.lib, which its interface loads at start, and
    # multiprocessing's locks take POSIX semaphores (follow-up to #371)
    rules.add(SHARED_MEMORY, ["/dev/shm"])  # noqa: S108 - POSIX shared memory, not a temp file
    rules.add(WRITE, [os.environ.get("MPLCONFIGDIR")])
    rules.add(WRITE, writable)
    return rules.keeping_out(protected)


def confine(rules: Rules, kernel: Kernel | None = None) -> Confinement:
    """Confine this process (this thread, and every process it starts) to
    *rules*. Irreversible; never call it in a process that must go on as it
    was, such as a test process."""
    if not sys.platform.startswith("linux"):
        return Confinement(0, "Landlock is Linux only")
    kernel = kernel if kernel is not None else Kernel()
    abi = kernel.abi()
    if abi < 1:
        return Confinement(0, "this kernel or container does not offer Landlock")
    fs = handled_fs(abi)
    net = NET_BIND_TCP | NET_CONNECT_TCP if abi >= 4 else 0
    scoped = SCOPE_ABSTRACT_UNIX_SOCKET | SCOPE_SIGNAL if abi >= 6 else 0
    # what this kernel cannot confine, said rather than reported as whole
    # (final review of #371)
    gaps: list[str] = []
    if not net:
        gaps.append("TCP not confined (ABI below 4)")
    if not scoped:
        gaps.append("signals and abstract sockets not scoped (ABI below 6)")
    try:
        ruleset = kernel.create_ruleset(fs, net, scoped)
        try:
            for path, rights in rules.entries:
                _add(kernel, ruleset, path, rights & fs)
            gaps += _restrict(kernel, ruleset, abi)
        finally:
            os.close(ruleset)
    except OSError as exc:
        return Confinement(0, f"Landlock refused the rules: {exc}")
    machine = platform.machine()
    program = unix_socket_filter(machine)
    if program is None:
        gaps.append(f"UNIX sockets not refused on {machine}")
    else:
        try:
            kernel.filter_system_calls(machine, program)
        except OSError as exc:
            gaps.append(f"UNIX sockets not refused: {exc}")
    return Confinement(abi, gaps=tuple(gaps))


def _restrict(kernel: Kernel, ruleset: int, abi: int) -> list[str]:
    """Restrict every thread: Sage's import has started some (OpenBLAS's), and
    `landlock_restrict_self` confines only the calling one unless told to
    (ABI 8). Without that, say how many stayed outside."""
    threads = _threads()
    if threads > 1 and abi >= 8:
        try:
            kernel.restrict(ruleset, every_thread=True)
            return []
        except OSError:
            pass
    kernel.restrict(ruleset)
    return [f"{threads - 1} earlier threads unconfined"] if threads > 1 else []


def _threads() -> int:
    try:
        return len(os.listdir("/proc/self/task"))
    except OSError:
        return 1


# The descriptors of the rules on procfs entries, held for the process's
# life. A Landlock rule is tied to an inode, and procfs makes a fresh one each
# time it looks an entry up again, once the kernel has reclaimed its dentry
# (memory pressure, `drop_caches`): the path would lead to an inode without
# the rule. An open descriptor keeps the dentry, and what lies below it is
# looked up under it (review of #382).
_PINNED: list[int] = []


def _add(kernel: Kernel, ruleset: int, path: str, rights: int) -> None:
    try:
        fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
    except OSError:
        return  # not on this system
    kept = False
    try:
        if not stat.S_ISDIR(os.fstat(fd).st_mode):
            rights &= FILE_RIGHTS
        if rights:
            kernel.add_path(ruleset, rights, fd)
            kept = path.startswith("/proc/")
    finally:
        if kept:
            _PINNED.append(fd)
        else:
            os.close(fd)


def required() -> bool:
    """Whether a worker without Landlock must refuse to run."""
    return os.environ.get(REQUIRE_VARIABLE, "").strip().lower() in {"1", "true", "yes", "on"}


def startup_problem(kernel: Kernel | None = None) -> str | None:
    """What an operator must hear when the server starts: Landlock is
    required here and this kernel or container does not offer it, so every
    evaluation will be refused (the published image requires it)."""
    if not required():
        return None
    if sys.platform.startswith("linux") and (kernel or Kernel()).abi() > 0:
        return None
    return (
        f"{REQUIRE_VARIABLE}=1, but this system offers no Landlock, so every evaluation will "
        f"be refused. Run on a Linux kernel 5.13 or later whose container lets Landlock's "
        f"system calls through, or set {REQUIRE_VARIABLE}=0 to run without it."
    )
