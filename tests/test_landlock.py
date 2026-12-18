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
    kernel.restrict(7)
    assert libc.calls[2] == ("prctl", 38, 1, 0, 0, 0)
    assert libc.calls[3][0] == 446 and libc.calls[3][1].value == 7


def test_the_kernel_raises_on_failures() -> None:
    with pytest.raises(OSError):
        landlock.Kernel(_Libc([-1])).create_ruleset(1, 0, 0)
    with pytest.raises(OSError):
        landlock.Kernel(_Libc([], prctl=-1)).restrict(3)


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
    def __init__(self, abi: int, fail: bool = False) -> None:
        self._abi = abi
        self.fail = fail
        self.ruleset: tuple[int, int, int] | None = None
        self.rules: list[int] = []
        self.restricted = False

    def abi(self) -> int:
        return self._abi

    def create_ruleset(self, fs: int, net: int, scoped: int) -> int:
        if self.fail:
            raise OSError(1, "refused")
        self.ruleset = (fs, net, scoped)
        return os.open(os.devnull, os.O_RDONLY)

    def add_path(self, ruleset: int, allowed: int, fd: int) -> None:
        self.rules.append(allowed)

    def restrict(self, ruleset: int) -> None:
        self.restricted = True


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="O_PATH is Linux only")
def test_confine_adds_the_rules_it_can_and_restricts(tmp_path) -> None:
    file = tmp_path / "file"
    file.write_text("")
    rules = landlock.Rules()
    rules.add(landlock.WRITE, [tmp_path, file, tmp_path / "absent", None])
    kernel = _Kernel(6)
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
    assert kernel.restricted

    old = _Kernel(3)
    rules = landlock.Rules()
    rules.add(landlock.READ_DIR, [file])  # no file right left: no rule
    landlock.confine(rules, old)  # type: ignore[arg-type]
    assert old.ruleset == (landlock.handled_fs(3), 0, 0) and old.rules == []


def test_confine_reports_why_it_confined_nothing(monkeypatch) -> None:
    unavailable = landlock.confine(landlock.Rules(), _Kernel(0))  # type: ignore[arg-type]
    assert not unavailable.confined and "does not offer Landlock" in unavailable.describe()
    refused = landlock.confine(landlock.Rules(), _Kernel(4, fail=True))  # type: ignore[arg-type]
    assert refused.describe() == "none: Landlock refused the rules: [Errno 1] refused"
    monkeypatch.setattr(landlock.sys, "platform", "darwin")
    assert landlock.confine(landlock.Rules()).reason == "Landlock is Linux only"


def test_the_worker_rules_keep_the_home_directory_out(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("DOT_SAGE", raising=False)
    monkeypatch.setenv("MPLCONFIGDIR", str(tmp_path / "mpl"))
    rules = dict(landlock.worker_rules(["/work"]).entries)
    assert rules["/work"] == landlock.WRITE
    assert rules[str(tmp_path / ".sage")] == landlock.WRITE
    assert rules[str(tmp_path / ".cache")] == landlock.WRITE
    assert rules[str(tmp_path / ".maxima")] == landlock.WRITE
    assert rules[str(tmp_path / "mpl")] == landlock.WRITE
    assert rules[str(tmp_path / ".gap")] == landlock.READ
    assert rules["/usr"] == landlock.READ_EXEC and rules[sys.prefix] == landlock.READ_EXEC
    assert str(tmp_path) not in rules  # the home directory itself
    monkeypatch.setenv("DOT_SAGE", "/elsewhere/.sage")
    assert "/elsewhere/.sage" in dict(landlock.worker_rules([]).entries)


def test_the_worker_rules_include_sages_directories(monkeypatch) -> None:
    fake_sage = type(sys)("sage")
    fake_env = type(sys)("sage.env")
    fake_env.SAGE_LOCAL = "/opt/sage/local"  # type: ignore[attr-defined]
    fake_env.SAGE_ROOT = None  # type: ignore[attr-defined]
    fake_sage.env = fake_env  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sage", fake_sage)
    monkeypatch.setitem(sys.modules, "sage.env", fake_env)
    assert landlock._sage_directories() == ["/opt/sage/local"]
    monkeypatch.setitem(sys.modules, "sage", None)  # no Sage: ImportError
    assert landlock._sage_directories() == []


def test_required_reads_the_switch(monkeypatch) -> None:
    monkeypatch.delenv(landlock.REQUIRE_VARIABLE, raising=False)
    assert not landlock.required()
    for value, expected in (("1", True), ("true", True), ("0", False), ("", False)):
        monkeypatch.setenv(landlock.REQUIRE_VARIABLE, value)
        assert landlock.required() is expected
