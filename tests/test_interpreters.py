"""The confinement of Maxima and GAP (REVIEW_ACTIONS 127), with stand-ins.

What the programs do inside real Maxima and GAP is the integration tests'
job (`test_maxima_and_gap_cannot_reach_files_programs_or_lisp`); here the
programs are checked as text and the installation as calls.
"""

from __future__ import annotations

import re
import sys
import types
from typing import Any

import pytest

from sagemath_mcp import conversions, interpreters


def test_the_lists_hold_plain_names_once() -> None:
    for names in (interpreters.MAXIMA_REFUSED, interpreters.MAXIMA_WHILE_LOADING):
        assert len(set(names)) == len(names)
        assert all(re.fullmatch(r"\$[a-z][a-z0-9_]*", name) for name in names)
    assert not set(interpreters.MAXIMA_REFUSED) & set(interpreters.MAXIMA_WHILE_LOADING)
    packages = interpreters.MAXIMA_PACKAGES
    assert len(set(packages)) == len(packages)
    assert all(re.fullmatch(r"[a-z][a-z0-9_-]*", name) for name in packages)
    nested = interpreters.MAXIMA_NESTED
    assert len(set(nested)) == len(nested) and not set(nested) & set(packages)
    assert all(re.fullmatch(r"[a-z][a-z0-9_-]*", name) for name in nested)
    # the packages that touch files, gnuplot or Lisp are not among either
    assert not {"numericalio", "draw", "visualization", "tocl"} & (set(packages) | set(nested))
    gap = interpreters.GAP_REFUSED
    assert len(set(gap)) == len(gap)
    assert all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) for name in gap)
    # library functions that print to string streams are left alone; reads
    # are guarded, not refused
    assert not {"PrintTo", "AppendTo", "LogTo", "OutputTextFile", "Read", "READ"} & set(gap)
    assert {"ACTIVATE_PROFILING", "ContentsLVars", "LOAD_DYN", "DumpWorkspace"} <= set(gap)
    # no kernel module loads (a package's binds primitives no list can name),
    # and the probe answers false, so LoadPackage skips rather than fails
    # (third and fourth reviews of #370)
    guarded = interpreters.GAP_GUARDED
    assert {name: kind for name, kind in guarded.items()
            if kind not in ("probe", "resolve", "fid")} == {
        "INPUT_TEXT_FILE": "path", "READ": "path", "READ_AS_FUNC": "path", "LIST_DIR": "path",
        # each opens the name itself, `*stdin*` included (review of #380)
        "GAP_CRC": "path", "READ_NORECOVERY": "path",
        "IS_LOADABLE_DYN": "absent", "LoadKernelExtension": "absent",
        "READ_GAP_ROOT": "relative",
    }
    # what tells whether a path exists, and what works on GAP's standard
    # streams by file id, the worker's protocol (follow-up to #370)
    assert {name for name, kind in guarded.items() if kind == "probe"} == {
        "IS_DIR", "IsExistingFile", "IsReadableFile", "IsWritableFile", "IsExecutableFile",
        "IsDirectoryPathString"}
    assert {name for name, kind in guarded.items() if kind == "resolve"} == {"GAP_realpath"}
    assert {name for name, kind in guarded.items() if kind == "fid"} == {
        "READ_LINE_FILE", "READ_BYTE_FILE", "READ_ALL_FILE", "READ_STRING_FILE",
        "WRITE_BYTE_FILE", "CLOSE_FILE", "SEEK_POSITION_FILE", "POSITION_FILE",
        "IS_END_OF_FILE", "FD_OF_FILE"}
    assert interpreters.GAP_FIRST_FILE == 4
    assert not set(guarded) & set(gap)


def test_the_maxima_program_names_every_symbol_in_maximas_package() -> None:
    program = interpreters.maxima_program()
    assert "@" not in program
    assert program.count("(") == program.count(")")
    for name in interpreters.MAXIMA_REFUSED + interpreters.MAXIMA_WHILE_LOADING:
        assert f"maxima::{name.upper()} " in program or f"maxima::{name.upper()})" in program
    for name in interpreters.MAXIMA_PACKAGES + interpreters.MAXIMA_NESTED:
        assert f'"{name}"' in program
    # trust follows the file the parser reads, inside Maxima's installation
    assert "maxima::*parse-stream*" in program and "maxima::*maxima-sharedir*" in program
    # loads search the lists as they were, not as a caller set them
    assert "maxima::*sagemcp-search*" in program
    # Maxima declares `name` special: no Lisp variable may be called that
    assert not re.search(r"\((?:let\*?\s*\(\(|lambda\s*\()name\b", program)
    # the parser's door to Lisp, and the loaders
    for symbol in ("scan-lisp-token", "scan-keyword-token", "scan-lisp-string", "$load",
                   "$aload_mac", "aload", "$debugmode 'maxima::assign"):
        assert f"maxima::{symbol}" in program


def test_the_gap_program_names_its_refusals() -> None:
    program = interpreters.gap_program()
    assert "@" not in program
    assert f'"{interpreters.GAP_REFUSAL_PREFIX}"' in program
    assert f'"{interpreters.GAP_GUARD_PREFIX}"' in program
    assert "GAPInfo.RootPaths" in program and "GAPInfo.UserGapRoot" in program
    assert program.startswith("function(names, guarded, extra)") and program.endswith("end")
    for kind in set(interpreters.GAP_GUARDED.values()):
        assert f'"{kind}"' in program or kind == "path"
    assert "IsInputStream" in program  # a stream is read, not judged as a path
    # every helper a guard calls is taken when the program runs, before GAP
    # text could rebind it (final review of #370)
    body = program.split("guard := function", 1)[1].split("for name in RecNames", 1)[0]
    for helper in ("CallFuncList(", "Error(", "IsInputStream(", "StartsWith(", "Length(",
                   "IsInt("):
        assert helper not in body
    assert "arg[1] >= 4" in body  # GAP's standard streams are ids 0 to 3
    # and no operation is taken as a helper either, which a method could
    # redirect: a primitive is called directly (review of #380)
    assert ":= CallFuncList" not in program.split("guard := function", 1)[0]
    assert "call(" not in body and "original(arg[1], arg[2])" in body
    # and only kernel functions and filters, which no method can redirect
    # (review of #373)
    head = program.split("guard := function", 1)[0]
    for operation in ("PositionSublist(", "ForAny(", "StartsWith(path", "Concatenation(root"):
        assert operation not in head
    assert "POSITION_SUBSTRING" in head and "LEN_LIST" in head and "APPEND_LIST_INTR" in head


def test_confine_maxima_evaluates_the_program_in_ecl() -> None:
    evaluated: list[str] = []
    module = types.SimpleNamespace(ecl_eval=evaluated.append)
    interpreters.confine_maxima(module)
    assert evaluated == [interpreters.maxima_program()]


class _Gap:
    def __init__(self) -> None:
        self.programs: list[str] = []
        self.calls: list[list[Any]] = []

    def eval(self, program: str) -> Any:
        self.programs.append(program)

        def call(names: list[str], guarded: dict[str, str], extra: list[str]) -> list[str]:
            self.calls.append([names, guarded, extra])
            return names[:2]

        return call


def test_confine_gap_rebinds_the_refused_names() -> None:
    gap = _Gap()
    assert interpreters.confine_gap(gap, ["/sage/gap/"]) == list(interpreters.GAP_REFUSED[:2])
    assert gap.programs == [interpreters.gap_program()]
    assert gap.calls == [
        [list(interpreters.GAP_REFUSED), dict(interpreters.GAP_GUARDED), ["/sage/gap/"]]
    ]


def test_install_confines_gap_and_registers_maxima(monkeypatch: pytest.MonkeyPatch) -> None:
    gap = _Gap()
    registered: list[tuple[str, Any]] = []
    monkeypatch.setattr(interpreters, "_available", lambda name: True)
    monkeypatch.setattr(
        conversions, "on_import", lambda name, guard: registered.append((name, guard))
    )
    monkeypatch.setitem(
        sys.modules, "sage.libs.gap.libgap", types.SimpleNamespace(libgap=gap)
    )
    monkeypatch.setattr(interpreters, "_sage_gap_files", lambda: ["/sage/gap/"])
    interpreters.install()
    assert registered == [("sage.interfaces.maxima_lib", interpreters.confine_maxima)]
    assert gap.calls == [
        [list(interpreters.GAP_REFUSED), dict(interpreters.GAP_GUARDED), ["/sage/gap/"]]
    ]


def test_install_without_sage_does_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    registered: list[str] = []
    monkeypatch.setattr(interpreters, "_available", lambda name: False)  # also in a Sage container
    monkeypatch.setattr(conversions, "on_import", lambda name, guard: registered.append(name))
    monkeypatch.setitem(sys.modules, "sage.libs.gap.libgap", None)  # ImportError
    interpreters.install()
    assert registered == []


def test_available_tolerates_missing_and_stand_in_packages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert interpreters._available("json")
    assert not interpreters._available("sagemcp_no_such_package.module")
    stand_in = types.ModuleType("sagemcp_stand_in")
    stand_in.__spec__ = None
    monkeypatch.setitem(sys.modules, "sagemcp_stand_in", stand_in)
    assert not interpreters._available("sagemcp_stand_in")  # ValueError: no spec


def test_sages_gap_files_are_read_like_gaps_own(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "sage.env", types.SimpleNamespace(SAGE_EXTCODE="/ext"))
    assert interpreters._sage_gap_files() == ["/ext/gap/"]
    monkeypatch.setitem(sys.modules, "sage.env", types.SimpleNamespace(SAGE_EXTCODE=""))
    assert interpreters._sage_gap_files() == []
    monkeypatch.setitem(sys.modules, "sage.env", None)  # no Sage
    assert interpreters._sage_gap_files() == []
