"""Landlock for the worker (REVIEW_ACTIONS 128), with a stand-in kernel.

Landlock cannot be undone, so it is never applied in this process: the system
calls go to a fake libc or a fake kernel here. A real worker applies it to
itself (`test_diagnostics` reports it), and the integration suite checks what
a confined worker can and cannot do.
"""

from __future__ import annotations

import ctypes
import os
import sys
from typing import Any

import pytest

from sagemath_mcp import landlock


class _Libc:
    """Records syscall and prctl arguments; returns what it is told."""

    def __init__(self, results: list[int], prctl: int = 0) -> None:
        self.results = results
        self.prctl_result = prctl
        self.calls: list[tuple[Any, ...]] = []

    def syscall(self, *args: Any) -> int:
        self.calls.append(args)
        return self.results.pop(0)

    def prctl(self, *args: Any) -> int:
        self.calls.append(("prctl", *args))
        return self.prctl_result


def test_the_kernel_asks_the_abi_and_reads_a_refusal_as_none() -> None:
    assert landlock.Kernel(_Libc([5])).abi() == 5
    assert landlock.Kernel(_Libc([-1])).abi() == 0


def test_the_kernel_packs_the_ruleset_and_rules() -> None:
    libc = _Libc([7, 0, 0])
    kernel = landlock.Kernel(libc)
    assert kernel.create_ruleset(3, 2, 1) == 7
    number, attr, size, flags = libc.calls[0]
    assert number == 444 and size.value == 24 and flags.value == 0
    packed = ctypes.cast(attr, ctypes.POINTER(landlock._RulesetAttr)).contents
    assert (packed.handled_access_fs, packed.handled_access_net, packed.scoped) == (3, 2, 1)
    kernel.add_path(7, landlock.READ, 9)
    number, ruleset, rule_type, attr, flags = libc.calls[1]
    assert (number, ruleset.value, rule_type.value) == (445, 7, 1)
    rule = ctypes.cast(attr, ctypes.POINTER(landlock._PathBeneathAttr)).contents
    assert (rule.allowed_access, rule.parent_fd) == (landlock.READ, 9)
    assert ctypes.sizeof(landlock._PathBeneathAttr) == 12  # packed, as the kernel wants
    assert landlock._PathBeneathAttr.parent_fd.offset == 8
    assert landlock._PathBeneathAttr._layout_ == "ms"  # named, as Python 3.14 asks
    kernel.restrict(7)
    assert libc.calls[2] == ("prctl", 38, 1, 0, 0, 0)
    assert libc.calls[3][0] == 446 and libc.calls[3][1].value == 7
    assert libc.calls[3][2].value == 0  # this thread only


def test_the_kernel_restricts_every_thread_and_filters_system_calls() -> None:
    """Review of #371: every thread (LANDLOCK_RESTRICT_SELF_TSYNC), and a
    seccomp program installed on every thread (SECCOMP_FILTER_FLAG_TSYNC)."""
    libc = _Libc([0, 0])
    kernel = landlock.Kernel(libc)
    kernel.restrict(7, every_thread=True)
    assert libc.calls[1][0] == 446 and libc.calls[1][2].value == 1 << 3
    program = landlock.unix_socket_filter("x86_64")
    assert program is not None
    kernel.filter_system_calls("x86_64", program)
    number, mode, flags, fprog = libc.calls[2]
    assert (number, mode.value, flags.value) == (317, 1, 1)
    packed = ctypes.cast(fprog, ctypes.POINTER(landlock._SockFprog)).contents
    assert packed.len == len(program)
    assert [(packed.filter[i].code, packed.filter[i].jt, packed.filter[i].jf, packed.filter[i].k)
            for i in range(packed.len)] == program


def _run_filter(program: list[tuple[int, int, int, int]], arch: int, nr: int, domain: int) -> int:
    """Run a seccomp program the way the kernel does, on one system call."""
    data = {0: nr, 4: arch, 16: domain}
    accumulator, pc = 0, 0
    while True:
        code, jt, jf, k = program[pc]
        if code == 0x20:
            accumulator = data[k]
            pc += 1
        elif code == 0x15:
            pc += 1 + (jt if accumulator == k else jf)
        else:
            assert code == 0x06
            return k


@pytest.mark.parametrize(
    ("machine", "arch", "socket_calls"),
    [("x86_64", 0xC000003E, (41, 41 | 0x40000000)), ("aarch64", 0xC00000B7, (198,))],
)
def test_the_filter_refuses_unix_sockets_and_nothing_else(machine, arch, socket_calls) -> None:
    """Review of #371: the session bus is a pathname UNIX socket, which
    Landlock does not cover, and through it `systemd-run --user` runs anything."""
    program = landlock.unix_socket_filter(machine)
    assert program is not None
    allow, refuse = 0x7FFF0000, 0x00050000 | 13
    for call in socket_calls:
        assert _run_filter(program, arch, call, 1) == refuse  # AF_UNIX
        assert _run_filter(program, arch, call, 2) == allow  # AF_INET: Landlock's
    assert _run_filter(program, arch, 0, 1) == allow  # read(2), with a 1 in the first argument
    assert _run_filter(program, 0x40000003, 102, 1) == refuse  # i386's socketcall
    assert landlock.unix_socket_filter("riscv64") is None


def test_the_kernel_raises_on_failures() -> None:
    with pytest.raises(OSError):
        landlock.Kernel(_Libc([-1])).create_ruleset(1, 0, 0)
    with pytest.raises(OSError):
        landlock.Kernel(_Libc([], prctl=-1)).restrict(3)
    with pytest.raises(OSError):
        landlock.Kernel(_Libc([-1])).filter_system_calls("aarch64", [(6, 0, 0, 0)])


def test_the_kernel_defaults_to_this_processs_libc() -> None:
    assert landlock.Kernel()._libc is not None


def test_the_rights_follow_the_abi() -> None:
    assert landlock.handled_fs(1) == (1 << 13) - 1
    assert landlock.handled_fs(2) & landlock.REFER
    assert not landlock.handled_fs(2) & landlock.TRUNCATE
    assert landlock.handled_fs(3) & landlock.TRUNCATE
    assert not landlock.handled_fs(4) & landlock.IOCTL_DEV
    assert landlock.handled_fs(5) & landlock.IOCTL_DEV
    assert not landlock.WRITE & landlock.EXECUTE  # nothing written may run


class _Kernel:
    def __init__(self, abi: int, fail: bool = False, tsync: bool = True,
                 seccomp: bool = True) -> None:
        self._abi = abi
        self.fail = fail
        self.tsync = tsync
        self.seccomp = seccomp
        self.ruleset: tuple[int, int, int] | None = None
        self.rules: list[int] = []
        self.restricted: bool | str = False
        self.filtered: str | None = None

    def abi(self) -> int:
        return self._abi

    def create_ruleset(self, fs: int, net: int, scoped: int) -> int:
        if self.fail:
            raise OSError(1, "refused")
        self.ruleset = (fs, net, scoped)
        return os.open(os.devnull, os.O_RDONLY)

    def add_path(self, ruleset: int, allowed: int, fd: int) -> None:
        self.rules.append(allowed)

    def restrict(self, ruleset: int, every_thread: bool = False) -> None:
        if every_thread and not self.tsync:
            raise OSError(22, "Invalid argument")
        self.restricted = "every thread" if every_thread else True

    def filter_system_calls(self, machine: str, program: list[tuple[int, int, int, int]]) -> None:
        if not self.seccomp:
            raise OSError(1, "Operation not permitted")
        self.filtered = machine


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="procfs is Linux only")
def test_a_rule_on_a_procfs_entry_keeps_its_descriptor(monkeypatch, tmp_path) -> None:
    """Review of #382: procfs makes a fresh inode for an entry looked up again
    once its dentry is reclaimed, and the rule is on the inode; the open
    descriptor keeps the dentry, for the process's life. Other rules close
    theirs."""
    monkeypatch.setattr(landlock, "_PINNED", [])
    kernel = _Kernel(6)
    landlock._add(kernel, 3, "/proc/self", landlock.READ)
    landlock._add(kernel, 3, "/proc/cpuinfo", landlock.READ)
    landlock._add(kernel, 3, str(tmp_path), landlock.READ)
    pinned = list(landlock._PINNED)
    try:
        assert len(pinned) == 2 and len(kernel.rules) == 3
        assert os.readlink(f"/proc/self/fd/{pinned[0]}") == f"/proc/{os.getpid()}"
        assert all(os.get_inheritable(fd) is False for fd in pinned)
    finally:
        for fd in pinned:
            os.close(fd)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="O_PATH is Linux only")
def test_confine_adds_the_rules_it_can_and_restricts(monkeypatch, tmp_path) -> None:
    file = tmp_path / "file"
    file.write_text("")
    rules = landlock.Rules()
    rules.add(landlock.WRITE, [tmp_path, file, tmp_path / "absent", None])
    kernel = _Kernel(6)
    monkeypatch.setattr(landlock, "_threads", lambda: 1)
    monkeypatch.setattr(landlock.platform, "machine", lambda: "x86_64")
    result = landlock.confine(rules, kernel)  # type: ignore[arg-type]
    assert result == landlock.Confinement(6) and result.confined
    assert result.describe() == "landlock (ABI 6)"
    assert kernel.ruleset == (
        landlock.handled_fs(6),
        landlock.NET_BIND_TCP | landlock.NET_CONNECT_TCP,
        landlock.SCOPE_ABSTRACT_UNIX_SOCKET | landlock.SCOPE_SIGNAL,
    )
    # the directory gets every right asked, the file only file rights, the
    # missing path nothing
    assert kernel.rules == [landlock.WRITE, landlock.WRITE & landlock.FILE_RIGHTS]
    assert kernel.restricted is True and kernel.filtered == "x86_64"

    old = _Kernel(3)
    rules = landlock.Rules()
    rules.add(landlock.READ_DIR, [file])  # no file right left: no rule
    landlock.confine(rules, old)  # type: ignore[arg-type]
    assert old.ruleset == (landlock.handled_fs(3), 0, 0) and old.rules == []


def test_confine_reports_what_it_left_outside(monkeypatch) -> None:
    """Review of #371: Sage's import starts threads (OpenBLAS), which
    `landlock_restrict_self` leaves outside unless told otherwise (ABI 8);
    and where no UNIX-socket filter goes on, the report says so."""
    monkeypatch.setattr(landlock, "_threads", lambda: 4)
    monkeypatch.setattr(landlock.platform, "machine", lambda: "x86_64")
    every = _Kernel(8)
    assert landlock.confine(landlock.Rules(), every).gaps == ()  # type: ignore[arg-type]
    assert every.restricted == "every thread"
    older = landlock.confine(landlock.Rules(), _Kernel(6))  # type: ignore[arg-type]
    assert older.describe() == "landlock (ABI 6; 3 earlier threads unconfined)"
    # what an older kernel cannot confine is said too (final review of #371)
    monkeypatch.setattr(landlock, "_threads", lambda: 1)
    oldest = landlock.confine(landlock.Rules(), _Kernel(3))  # type: ignore[arg-type]
    assert oldest.gaps == (
        "TCP not confined (ABI below 4)",
        "signals and abstract sockets not scoped (ABI below 6)",
    )
    five = landlock.confine(landlock.Rules(), _Kernel(5))  # type: ignore[arg-type]
    assert five.gaps == ("signals and abstract sockets not scoped (ABI below 6)",)
    monkeypatch.setattr(landlock, "_threads", lambda: 4)
    refusing = landlock.confine(landlock.Rules(), _Kernel(8, tsync=False))  # type: ignore[arg-type]
    assert refusing.gaps == ("3 earlier threads unconfined",)
    unfiltered = landlock.confine(  # type: ignore[arg-type]
        landlock.Rules(), _Kernel(8, seccomp=False)
    )
    assert unfiltered.gaps == ("UNIX sockets not refused: [Errno 1] Operation not permitted",)
    monkeypatch.setattr(landlock.platform, "machine", lambda: "riscv64")
    elsewhere = landlock.confine(landlock.Rules(), _Kernel(8))  # type: ignore[arg-type]
    assert elsewhere.gaps == ("UNIX sockets not refused on riscv64",)
    assert elsewhere.confined


def _raise_os_error(path: str) -> list[str]:
    raise OSError(2, "No such file or directory")


def test_counting_threads_without_proc(monkeypatch) -> None:
    monkeypatch.setattr(landlock.os, "listdir", _raise_os_error)
    assert landlock._threads() == 1


def test_confine_reports_why_it_confined_nothing(monkeypatch) -> None:
    unavailable = landlock.confine(landlock.Rules(), _Kernel(0))  # type: ignore[arg-type]
    assert not unavailable.confined and "does not offer Landlock" in unavailable.describe()
    refused = landlock.confine(landlock.Rules(), _Kernel(4, fail=True))  # type: ignore[arg-type]
    assert refused.describe() == "none: Landlock refused the rules: [Errno 1] refused"
    monkeypatch.setattr(landlock.sys, "platform", "darwin")
    assert landlock.confine(landlock.Rules()).reason == "Landlock is Linux only"


def test_the_worker_rules_keep_the_home_directory_out(monkeypatch, tmp_path) -> None:
    """Item 128 and its review: nothing of the real home is writable (the
    worker has a home of its own, which it is given in *writable*), and no
    rule covers the home directory itself or a directory holding it, as a
    `sys.path` entry for the directory the server started in, or `/`, would."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("MPLCONFIGDIR", str(tmp_path / "mpl"))
    monkeypatch.setattr(landlock.sys, "path", [str(home), "/", str(tmp_path), *sys.path])
    rules = dict(landlock.worker_rules(["/work", "/private-home"], [str(home)]).entries)
    assert rules["/work"] == landlock.WRITE and rules["/private-home"] == landlock.WRITE
    assert rules[str(tmp_path / "mpl")] == landlock.WRITE
    assert rules["/usr"] == landlock.READ_EXEC and rules[sys.prefix] == landlock.READ_EXEC
    assert str(home) not in rules and "/" not in rules and str(tmp_path) not in rules
    assert not [path for path in rules if path.startswith(str(home))]


def test_the_worker_lists_no_shared_memory_and_reads_its_own_proc_entry() -> None:
    """Follow-up to #371: /dev/shm holds the shared memory of every process
    of the user (a browser's, other workers'), and all of /proc every
    process's command line; the worker makes and removes its semaphores
    without listing /dev/shm, and reads its own /proc entry, the system-wide
    files programs read, and the devices it uses."""
    rules = dict(landlock.worker_rules([]).entries)
    assert "/dev" not in rules and "/proc" not in rules
    # a semaphore is made, linked into place and unlinked; nothing is listed
    assert rules["/dev/shm"] == landlock.SHARED_MEMORY
    assert not rules["/dev/shm"] & (landlock.READ_DIR | landlock.MAKE_DIR | landlock.MAKE_SYM)
    assert rules["/proc/self"] == landlock.READ
    assert all(rules[f"/proc/{name}"] == landlock.READ for name in ("cpuinfo", "meminfo", "sys"))
    assert rules["/dev/urandom"] == landlock.DEVICE and rules["/dev/null"] == landlock.DEVICE


def test_nothing_in_the_workers_own_directories_counts_as_installed(monkeypatch) -> None:
    """On passagemath a `sage.env` location in the worker's private home was
    taken for part of the installation, and the rule against writing where
    code is then dropped the write rules on the home and on /tmp."""
    monkeypatch.setattr(
        landlock, "_sage_directories", lambda: ["/tmp/private-home/.sage", "/opt/sage"]
    )
    rules = dict(landlock.worker_rules(["/tmp/private-home"]).entries)
    assert rules["/tmp/private-home"] == landlock.WRITE and rules["/opt/sage"] == landlock.READ_EXEC
    assert "/tmp/private-home/.sage" not in rules
    # review of #371: not the whole temporary directory, where other workers'
    # directories are
    assert landlock.tempfile.gettempdir() not in rules


def test_no_write_rule_reaches_code(tmp_path) -> None:
    """Review of item 128: uvx installs the server into `~/.cache/uv`, which
    `sys.prefix` and `sys.path` open; a write rule on `~/.cache` would let a
    worker change the code the next server runs unconfined. A write rule on a
    directory holding code, inside code or on code itself goes."""
    code = tmp_path / "cache" / "uv" / "env"
    code.mkdir(parents=True)
    other = tmp_path / "other"
    rules = landlock.Rules()
    rules.add(landlock.READ_EXEC, [code])
    rules.add(landlock.WRITE, [tmp_path / "cache", code / "lib", code, other])
    rules.add(landlock.READ, [tmp_path / "cache"])  # reading is not writing
    rules.add(landlock.DEVICE, ["/dev/null"])
    kept = rules.keeping_out([])
    assert kept.entries == [
        (str(code), landlock.READ_EXEC),
        (str(other), landlock.WRITE),
        (str(tmp_path / "cache"), landlock.READ),
        ("/dev/null", landlock.DEVICE),
    ]


def test_programs_are_run_where_they_really_are(monkeypatch, tmp_path) -> None:
    """Review of item 128: Nix, Guix and Homebrew on Linux link `PATH` into
    stores of their own, and Landlock judges the file a link resolves to."""
    store = tmp_path / "store" / "abc-pari" / "bin"
    store.mkdir(parents=True)
    profile = tmp_path / "profile"
    profile.symlink_to(store)
    home = tmp_path / "home"
    (home / ".local" / "bin").mkdir(parents=True)
    monkeypatch.setenv(
        "PATH", os.pathsep.join([str(profile), "relative/bin", "", str(home / ".local" / "bin")])
    )
    found = landlock._program_directories()
    assert found[:3] == ["/nix/store", "/gnu/store", "/home/linuxbrew/.linuxbrew"]
    assert str(store) in found and "relative/bin" not in found
    rules = dict(landlock.worker_rules([], [str(home)]).entries)
    assert rules[str(store)] == landlock.READ_EXEC
    assert str(home / ".local" / "bin") not in rules  # not into the home directory


def test_the_worker_rules_include_sages_directories(monkeypatch) -> None:
    """Every location `sage.env` resolves, so a data directory an operator
    moved (`GRAPHS_DATA_DIR`) is still read (review of item 128); not the
    worker's private `DOT_SAGE`."""
    fake_sage = type(sys)("sage")
    fake_env = type(sys)("sage.env")
    fake_env.SAGE_LOCAL = "/opt/sage/local"  # type: ignore[attr-defined]
    fake_env.GRAPHS_DATA_DIR = "/data/graphs"  # type: ignore[attr-defined]
    fake_env.SAGE_ROOT = None  # type: ignore[attr-defined]
    fake_env.HOSTNAME = "worker"  # type: ignore[attr-defined]
    fake_env.DOT_SAGE = "/tmp/home/.sage/"  # type: ignore[attr-defined]
    fake_env.SAGE_STARTUP_FILE = "/tmp/home/.sage/init.sage"  # type: ignore[attr-defined]
    fake_env.__file__ = "/opt/sage/env.py"
    # passagemath's sage.env keeps HOME, the worker's private home, in a
    # module variable: not a configuration name, and never installation
    fake_env.home_dir = "/tmp/home"  # type: ignore[attr-defined]
    fake_env.SAGE_DATA_PATH = "/data/one:/data/two"  # type: ignore[attr-defined]
    fake_sage.env = fake_env  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sage", fake_sage)
    monkeypatch.setitem(sys.modules, "sage.env", fake_env)
    assert landlock._sage_directories() == [
        "/data/graphs", "/data/one", "/data/two", "/opt/sage/local",
    ]
    monkeypatch.setitem(sys.modules, "sage", None)  # no Sage: ImportError
    assert landlock._sage_directories() == []


def test_required_reads_the_switch(monkeypatch) -> None:
    monkeypatch.delenv(landlock.REQUIRE_VARIABLE, raising=False)
    assert not landlock.required()
    for value, expected in (("1", True), ("true", True), ("0", False), ("", False)):
        monkeypatch.setenv(landlock.REQUIRE_VARIABLE, value)
        assert landlock.required() is expected


def test_an_operator_hears_at_startup_that_landlock_is_missing(monkeypatch) -> None:
    """Review of item 128: the published image requires Landlock, and on a
    host without it every call would be refused with no word before."""
    monkeypatch.delenv(landlock.REQUIRE_VARIABLE, raising=False)
    assert landlock.startup_problem(_Kernel(0)) is None  # type: ignore[arg-type]
    monkeypatch.setenv(landlock.REQUIRE_VARIABLE, "1")
    monkeypatch.setattr(landlock.sys, "platform", "linux")
    assert landlock.startup_problem(_Kernel(6)) is None  # type: ignore[arg-type]
    problem = landlock.startup_problem(_Kernel(0))  # type: ignore[arg-type]
    assert problem is not None and f"{landlock.REQUIRE_VARIABLE}=0" in problem
    monkeypatch.setattr(landlock.sys, "platform", "darwin")
    assert landlock.startup_problem() is not None
