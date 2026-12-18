"""The evaluation gate (REVIEW_ACTIONS 126), judged without evaluating anything.

`judge` only disassembles: these tests compile text and read the verdict. What
Sage evaluates for its mathematics -- a polynomial read from a string, SymPy's
constructors, a lambda -- must pass; attributes, imports, classes, dunder names
and the names the worker withholds must not. Every refused text here is inert:
it would read a number's attribute or a name, nothing more.
"""

from __future__ import annotations

import collections
import dataclasses
import subprocess
import sys
import textwrap
import types
from pathlib import Path

import pytest

from sagemath_mcp import evals
from sagemath_mcp.scrub_catalog import DANGEROUS_BARE_NAMES


def _code(text: str, mode: str = "eval", filename: str = "<string>") -> types.CodeType:
    return compile(text, filename, mode)


@pytest.mark.parametrize(
    ("text", "mode"),
    [
        ("x**2 + 3*y/4 - Integer(2)", "eval"),  # what a polynomial ring evaluates
        ("Symbol('x') + Integer(1) * Rational(1, 2)", "eval"),  # SymPy's parser
        ("[a, (b, c), {d: e}, f[0], -g, h if k else m]", "eval"),
        ("lambda t: t + 1", "eval"),
        ("f'{x!r}'", "eval"),
        ("y = x + 1", "exec"),
    ],
)
def test_mathematics_passes(text: str, mode: str) -> None:
    assert evals.judge(_code(text, mode)) is None


@pytest.mark.parametrize(
    ("text", "mode", "reason"),
    [
        ("x.real", "eval", "reads the attribute `real`"),
        ("x.y = 1", "exec", "reads the attribute `y`"),
        ("x.conjugate()", "eval", "reads the attribute `conjugate`"),
        ("lambda t: t.real", "eval", "reads the attribute `real`"),  # nested code
        ("import colorsys", "exec", "imports `colorsys`"),
        ("from colorsys import *", "exec", "imports `colorsys`"),
        ("class A: pass", "exec", "defines a class"),
        ("__name__", "eval", "uses the name `__name__`"),
        ("open", "eval", "uses `open`, which evaluated code is not offered"),
        ("getattr", "eval", "uses `getattr`, which evaluated code is not offered"),
        ("hasattr", "eval", "uses `hasattr`, which evaluated code is not offered"),
        ("attrgetter", "eval", "uses `attrgetter`, which evaluated code is not offered"),
        # A class pattern reads attributes named by constants, not by co_names.
        ("match v:\n case int(numerator=n): pass", "exec", "matches a class pattern"),
        ("match v:\n case complex(r, i): pass", "exec", "matches a class pattern"),
    ],
)
def test_doors_are_refused(text: str, mode: str, reason: str) -> None:
    assert evals.judge(_code(text, mode)) == reason


def test_the_withheld_sage_names_are_refused() -> None:
    withheld = DANGEROUS_BARE_NAMES[0]
    assert evals.judge(_code(withheld)) == (
        f"uses `{withheld}`, which evaluated code is not offered"
    )


class _Frame:
    def __init__(self, filename: str, name: str, back: _Frame | None = None) -> None:
        self.f_code = types.SimpleNamespace(co_filename=filename, co_name=name)
        self.f_back = back


def _stack(*frames: tuple[str, str]) -> _Frame:
    """Innermost first, as a traceback reads from the bottom up."""
    frame = None
    for filename, name in reversed(frames):
        frame = _Frame(filename, name, frame)
    assert frame is not None
    return frame


_SAGE_EVAL = ("/opt/sage/src/sage/misc/sage_eval.py", "sage_eval")
_CELL = ("<sagecell>", "<module>")
_IMPORT = ("<frozen importlib._bootstrap>", "_call_with_frames_removed")


def _gate(*frames: tuple[str, str]) -> evals._Gate:
    # What `sys._getframe(1)` returns from the hook: the gate's own frame, then
    # whoever called eval/exec.
    stack = _stack((evals.__file__, "__call__"), *(frames or (_SAGE_EVAL, _CELL)))
    return evals._Gate(caller=lambda depth: stack)  # type: ignore[arg-type,return-value]


def test_the_hook_ignores_other_events_and_raises_on_a_refusal() -> None:
    gate = _gate()
    gate("open", ("/etc/hostname", "r", 0))
    gate("exec", ())
    gate("exec", ("not code",))
    gate("exec", (_code("x + 1"),))
    with pytest.raises(evals.RefusedEvaluation) as caught:
        gate("exec", (_code("x.real"),))
    assert caught.value.reason == "reads the attribute `real`"
    assert "may hold only mathematics" in str(caught.value)
    assert isinstance(caught.value, evals.SecurityViolation)


@pytest.mark.parametrize(
    "filename", ["<sagecell>", "<sage_eval>", "<sagemcp-startup>", "/x/module.py", "<frozen os>"]
)
def test_imports_and_the_workers_own_code_run_as_they_are(filename: str) -> None:
    _gate()("exec", (_code("x.real", filename=filename),))


@pytest.mark.parametrize(
    ("module", "function"),
    [
        (collections, "namedtuple"),
        (dataclasses, "_create_fn"),  # Python 3.12
        (dataclasses, "add_fns_to_class"),  # 3.13 and later
    ],
)
def test_the_standard_librarys_code_generators_pass(module: object, function: str) -> None:
    _gate((module.__file__, function), _CELL)("exec", (_code("x.real"),))  # type: ignore[attr-defined]


def test_the_rest_of_a_generators_file_is_judged() -> None:
    """`Counter` or `ChainMap` can reach a compiled `eval` through a comparison."""
    with pytest.raises(evals.RefusedEvaluation):
        _gate((collections.__file__, "__init__"), _CELL)("exec", (_code("x.real"),))


@pytest.mark.parametrize(
    "frames",
    [
        (_IMPORT, _SAGE_EVAL, _CELL),  # a compiled extension's init (gmpy2)
        (("/opt/scipy/_lib/array_api_compat/common/_helpers.py", "clone_module"),
         ("/opt/scipy/_lib/array_api_compat/numpy/__init__.py", "<module>"), _IMPORT, _CELL),
    ],
)
def test_what_a_module_evaluates_while_it_is_imported_passes(
    frames: tuple[tuple[str, str], ...],
) -> None:
    _gate(*frames)("exec", (_code("x.real"),))


@pytest.mark.parametrize(
    "frames",
    [
        (_SAGE_EVAL, _CELL),  # a library function, called from a cell
        (_CELL, _SAGE_EVAL, _IMPORT),  # a caller's __del__ run mid-import
        (_CELL,),
        (("<sage_eval>", "<module>"), _IMPORT),
        (_SAGE_EVAL,),  # neither caller code nor an import on the stack
    ],
)
def test_what_caller_code_has_evaluated_is_judged(frames: tuple[tuple[str, str], ...]) -> None:
    with pytest.raises(evals.RefusedEvaluation):
        _gate(*frames)("exec", (_code("x.real"),))


def test_a_sage_template_may_read_its_own_attributes_and_no_other() -> None:
    laplace = _gate(("/opt/sage/src/sage/calculus/desolvers.py", "desolve_laplace"), _CELL)
    laplace("exec", (_code("soln.substitute(diff(dvar, ivar, i)(t=ics[0]) == ics[i+1])"),))
    with pytest.raises(evals.RefusedEvaluation, match="`degree`"):
        laplace("exec", (_code("soln.substitute(t.degree())"),))
    with pytest.raises(evals.RefusedEvaluation, match="`open`"):
        laplace("exec", (_code("soln.substitute(open)"),))
    elsewhere = _gate(("/opt/sage/src/sage/calculus/desolvers.py", "desolve"), _CELL)
    with pytest.raises(evals.RefusedEvaluation, match="`substitute`"):
        elsewhere("exec", (_code("soln.substitute(t)"),))
    transformation = _gate(("/opt/sage/src/sage/plot/plot3d/plot3d.py", "subs_func"), _CELL)
    transformation("exec", (_code("lambda u,v: t.subs({d: float(func(u, v))})"),))


def test_sympys_parser_may_fill_its_namespace_and_import_nothing_else() -> None:
    parser = "/opt/sympy/parsing/sympy_parser.py"
    _gate((parser, "parse_expr"), _CELL)("exec", (_code("from sympy import *", "exec"),))
    with pytest.raises(evals.RefusedEvaluation, match="imports `colorsys`"):
        _gate((parser, "parse_expr"), _CELL)("exec", (_code("import colorsys", "exec"),))
    with pytest.raises(evals.RefusedEvaluation, match="imports `sympy`"):
        _gate((parser, "eval_expr"), _CELL)("exec", (_code("from sympy import *", "exec"),))


def test_a_missing_caller_frame_is_judged() -> None:
    def no_frame(depth: int) -> types.FrameType:
        raise ValueError("call stack is not deep enough")

    with pytest.raises(evals.RefusedEvaluation):
        evals._Gate(caller=no_frame)("exec", (_code("x.real"),))
    only_the_gate = _stack((evals.__file__, "__call__"))
    gate = evals._Gate(caller=lambda depth: only_the_gate)  # type: ignore[arg-type,return-value]
    with pytest.raises(evals.RefusedEvaluation):
        gate("exec", (_code("x.real"),))


def test_install_adds_one_hook_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(evals, "_installed", None)
    added: list[object] = []
    evals.install(add=added.append)
    evals.install(add=added.append)
    assert len(added) == 1 and isinstance(added[0], evals._Gate)
    assert evals._installed is added[0]


def test_the_installed_hook_judges_in_a_real_interpreter(tmp_path: Path) -> None:
    """In a child interpreter, so the hook never reaches this test process."""
    script = textwrap.dedent(
        """
        import collections, dataclasses
        from sagemath_mcp import evals
        evals.install()
        print("arithmetic:", eval("x*y + 2", {"x": 3, "y": 4}, {}))
        try:
            eval("x.real", {"x": 1})
        except evals.RefusedEvaluation as exc:
            print("attribute refused:", exc.reason)
        try:
            exec("import colorsys", {})
        except evals.RefusedEvaluation as exc:
            print("import refused:", exc.reason)
        import colorsys
        print("a real import runs:", colorsys.__name__)
        print("namedtuple:", collections.namedtuple("P", "a b")(1, 2))
        print("dataclass:", dataclasses.make_dataclass("D", ["a"])(1))
        """
    )
    src = Path(__file__).resolve().parents[1] / "src"
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=True,
        cwd=tmp_path,
        env={"PYTHONPATH": str(src), "PATH": "/usr/bin:/bin"},
    )
    assert result.stdout.splitlines() == [
        "arithmetic: 14",
        "attribute refused: reads the attribute `real`",
        "import refused: imports `colorsys`",
        "a real import runs: colorsys",
        "namedtuple: P(a=1, b=2)",
        "dataclass: D(a=1)",
    ], result.stderr
