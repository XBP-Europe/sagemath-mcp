"""What the worker says back about a call: the error payload, with a hint
for the runtime errors models are known to misread, and the result rendered
the way the Sage REPL renders it, with its LaTeX when a tool asks for it.

Nothing here judges caller code or holds module state: the worker passes in
what a call needs (`pure_python`, the trees a failing snippet ran, its
namespace). Split out of `_sage_worker.py`, which imports this module and
reads every name through it, so a test patches the name where it is used.
"""

from __future__ import annotations

import ast
import re
import traceback
from collections.abc import Callable
from typing import Any

from sagemath_mcp import boundary

# Runtime errors with a Sage-specific cause a model does not know, and the fix.
#
# Each row is (exception type, a substring of its message, the hint). They were
# collected by watching models fail: the 2026-09-15 tool-surface measurement
# lost cases to every one of them, and a model that reads "'float' object has no
# attribute 'n'" retries with another `.n()` because it does not know that a
# `numerical_integral` result is a Python float. The hint is appended to the
# message the model reads; the type and traceback are untouched. Matching is on
# the message text and the type only, so the same table serves the real worker
# and the pure-Python one. Nothing here can hide an error: a hint is added,
# never substituted.
_RUNTIME_HINTS: tuple[tuple[str, str, str], ...] = (
    ("AttributeError", "'float' object has no attribute 'n'",
     "this is a Python float (numerical_integral results, float(...) and RDF "
     "arithmetic produce them) and has no .n(); wrap it: N(value) or RR(value)"),
    ("AttributeError", "'int' object has no attribute 'n'",
     "this is a Python int (len(), range() and indices produce them) and has no "
     ".n(); wrap it: N(value) or Integer(value)"),
    ("TypeError", "to a rational",
     "QQ('...') and Rational('...') do not parse decimal or scientific notation; "
     "use RR('6.62607015e-34') or RealField(200)('...') for more digits, then "
     "QQ(...) if a rational is wanted"),
    ("TypeError", "cannot approximate to a precision of",
     "the value is a 53-bit machine float (RDF, float, or a numerical_integral "
     "result) and more digits cannot be recovered from it; compute at the "
     "precision you need from the start: N(exact_expression, digits=...) or "
     "RealField(200)(...)"),
    ("TypeError", "unsupported format string passed to "
     "sage.symbolic.expression.Expression.__format__",
     "a symbolic expression does not support numeric format specifiers; evaluate "
     "it first with N(value, digits=...) or RealField(precision)(value), then "
     "format the numeric result; float(value) is suitable for double precision"),
    ("TypeError", "RealNumber' object is not callable", "NUMBER_CALLED"),
    ("TypeError", "RealLiteral' object is not callable", "NUMBER_CALLED"),
    ("TypeError", "RealDoubleElement_gsl' object is not callable", "NUMBER_CALLED"),
    ("TypeError", "Integer' object is not callable", "NUMBER_CALLED"),
    ("TypeError", "Rational' object is not callable", "NUMBER_CALLED"),
    ("TypeError", "'float' object is not callable", "NUMBER_CALLED"),
    ("TypeError", "'int' object is not callable", "NUMBER_CALLED"),
    ("SyntaxError", "unexpected character after line continuation character",
     "STRAY_BACKSLASH"),
    # `from itertools import permutations` works (item 139), but its length
    # must be a Python int and the preparser reads `2` as Sage's Integer.
    ("TypeError", "Expected int as r",
     "itertools' permutations takes its length as a Python int, and SageMath reads "
     "2 as its own Integer: write permutations(v, int(2)), or Permutations(v, 2) "
     "for SageMath's own"),
    # KnotInfo's `.inject()`, on a knot or a link, writes into Sage's interactive
    # globals, which the worker never sets: handing Sage the namespace dict is
    # the item 101/102 escape.
    ("RuntimeError", "the user-space globals dictionary has not been initialized",
     "this method binds names in an interactive Sage session's globals, which "
     "this server does not give to Sage; assign what you need yourself: "
     "K5_2 = KnotInfo.K5_2 rather than KnotInfo.K5_2.inject()"),
)

# One hint shared by every "a number is not a function" row above.
_NUMBER_CALLED_HINT = (
    "a number is not a function: write multiplication explicitly (2*x, not 2(x)), "
    "and check that a variable has not shadowed the function you meant (a "
    "session that ran `sum = 0` has no sum() until reset)"
)

# The same SyntaxError has two causes, told apart by the line it points at.
_DOUBLE_ESCAPE_HINT = (
    "a stray backslash: usually a newline that arrived as the two characters "
    "backslash and n (double-escaped by the client), or a shell-style line "
    "continuation; send real newlines"
)
_BACKSLASH_SOLVE_HINT = (
    "`A \\ b` is not valid syntax here: Python has no backslash operator; solve "
    "A*x = b with A.solve_right(b), or x*A = b with A.solve_left(b)"
)
# A backslash between two operands -- `H \ b`, `A\b`, `M \ vector(...)` -- as
# opposed to one followed by the letter n, which is a double-escaped newline.
_OPERAND_BACKSLASH = re.compile(r"[\w)\]]\s*\\\s*[\w(\[]")

# What N() and n() are, for a session whose own variable has taken the name.
_NUMERICAL_APPROX_ALTERNATIVE = (
    "numerical_approx(value, digits=...) and value.n(digits=...) still work, "
    "and `{name} = numerical_approx` restores it"
)


def _stray_backslash_hint(exc: BaseException) -> str:
    line = getattr(exc, "text", None) or ""
    if "\\n" not in line and _OPERAND_BACKSLASH.search(line):
        return _BACKSLASH_SOLVE_HINT
    return _DOUBLE_ESCAPE_HINT


def values_called(
    exc: BaseException, trees: tuple[ast.AST | None, ...], namespace: dict[str, Any]
) -> list[tuple[str, Any]]:
    """The names *trees* call that the session holds as a value of the type *exc* names.

    `N = 10^6` and then `N(s, digits=12)` fails with "'sage.rings.integer.Integer'
    object is not callable": it says what was called, not which name held it,
    and Sage's `N` is the name a model least expects to have lost. Claude Code
    did exactly this in both client runs on 2026-11-24. Matching the value's
    type against the message keeps a callable variable, or a number the snippet
    never calls, out of the hint.
    """
    text = str(exc)
    found: dict[str, Any] = {}
    for tree in trees:
        if tree is None:
            continue
        for node in ast.walk(tree):
            # The boundary's own guard calls are calls too; they name no variable.
            if (
                isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id not in boundary.GUARDS
            ):
                name = node.func.id
                value = namespace.get(name)
                if name in namespace and f"{type(value).__name__}'" in text:
                    found.setdefault(name, value)
    return list(found.items())


def _number_called_hint(called: list[tuple[str, Any]]) -> str:
    if not called:
        return _NUMBER_CALLED_HINT
    parts = []
    for name, value in called[:3]:
        shown = repr(value)
        shown = shown if len(shown) <= 40 else shown[:37] + "..."
        part = (
            f"`{name}` holds {shown} in this session, so `{name}(...)` calls that "
            f"value; give the variable another name"
        )
        if name in ("N", "n"):
            part += "; " + _NUMERICAL_APPROX_ALTERNATIVE.format(name=name)
        else:
            part += " (reset_sage_session restores the original, but discards variables)"
        parts.append(part)
    return "a number is not a function: " + "; ".join(parts)


def _hint_for(
    exc: BaseException,
    values_called: Callable[[BaseException], list[tuple[str, Any]]] | None = None,
) -> str | None:
    """The hint for *exc*, or None when the error is not one of the known ones.

    *values_called* finds the session variables a failing snippet called; it is
    only run for a "not callable" error, so other failures cost nothing."""
    kind = exc.__class__.__name__
    text = str(exc)
    for exc_type, needle, hint in _RUNTIME_HINTS:
        if kind == exc_type and needle in text:
            if hint == "NUMBER_CALLED":
                return _number_called_hint(values_called(exc) if values_called else [])
            if hint == "STRAY_BACKSLASH":
                return _stray_backslash_hint(exc)
            return hint
    return None


def error_payload(
    exc: BaseException,
    stdout_value: str,
    values_called: Callable[[BaseException], list[tuple[str, Any]]] | None = None,
) -> dict[str, Any]:
    """The failure response for *exc*: type, message (with a hint when one is
    known), traceback and whatever stdout was produced before it.

    Building it runs caller code: an exception's `__str__`, its class's name,
    the values a hint reads. Whatever that raises, `SystemExit` included,
    would leave the worker and the session with it (first review of #364), so
    a failure here gives a plain message instead.
    """
    try:
        message = str(exc)
        hint = _hint_for(exc, values_called)
        if hint:
            message = f"{message}. Hint: {hint}."
        return {
            "ok": False,
            "stdout": stdout_value,
            "error": {
                "type": exc.__class__.__name__,
                "message": message,
                "traceback": traceback.format_exc(),
            },
        }
    except BaseException:  # caller code can raise anything here
        name = _type_name(type(exc))
        return {
            "ok": False,
            "stdout": stdout_value,
            "error": {"type": name, "message": f"{name} (its message could not be shown)",
                      "traceback": ""},
        }


def _type_name(cls: type) -> str:
    """*cls*'s name, read with `type`'s own descriptor: a metaclass cannot
    replace it with code."""
    return str(vars(type)["__name__"].__get__(cls))


def format_result(value: Any, *, pure_python: bool) -> str:
    """Render a result the way the Sage REPL renders it.

    `repr` stacks a sequence of matrices one after another; Sage lays them out
    side by side, in columns, and that is what its own doctests record:

        (
        [1 0]  [0 1]  [0 0]  [0 0]
        [0 0], [0 0], [1 0], [0 1]
        )

    The difference is not cosmetic for a server whose entire output is text --
    a basis of eight 3x3 matrices is 32 lines one way and 4 the other. It was
    found by executing SageMath's doctests rather than by reading them, and it
    was the only class of disagreement left in that suite.

    Sage's own `format_list` does it, so nothing here reimplements the layout:
    it returns the tall form when the entries are tall and plain `repr`
    otherwise, so `[1, 2, 3]` is untouched. The formatter lives in
    `sage.repl.display`, which callers do not get -- this is the worker
    importing it internally, as it already does for `latex` when a tool asks
    for LaTeX.
    """
    if not pure_python and isinstance(value, (list, tuple)) and value:
        try:
            if _wants_tall_layout(value):
                from sage.repl.display.util import format_list

                return format_list(value)
        except Exception:  # noqa: S110 - layout is cosmetic; fall back to the plain repr
            pass
    return repr(value)


def _wants_tall_layout(sequence: Any) -> bool:
    """Sage's own condition for laying a sequence out in columns.

    Not every multi-line repr gets the treatment, and guessing which do was
    wrong twice: a list of morphisms has a multi-line repr and Sage prints it
    stacked, while a list of matrices gets columns. The rule is in
    `sage.repl.display.fancy_repr.TallListRepr` and it is an opt-in -- an
    element, or the parent it comes from, has to say it is ascii art:

        o._repr_option('ascii_art')            # the element says so
        o.parent()._repr_option('element_ascii_art')   # its parent does

    MatrixSpace sets the second; morphisms set neither. Reading that rather
    than approximating it is the difference between matching SageMath's
    doctests and inventing a third layout.
    """
    for element in sequence:
        for probe in (
            lambda o: o._repr_option("ascii_art"),
            lambda o: o.parent()._repr_option("element_ascii_art"),
        ):
            try:
                if probe(element):
                    return True
            except (AttributeError, TypeError):
                continue
    return False


def latex(result: Any, *, pure_python: bool) -> str | None:
    if result is None:
        return None
    try:
        if pure_python:
            # Optional sympy support for nicer formatting during tests/dev.
            from sympy import latex as sympy_latex  # type: ignore

            return sympy_latex(result)  # pragma: no cover - requires sympy
        from sage.all import latex as sage_latex

        return sage_latex(result)
    except Exception:  # pragma: no cover - best effort only
        return None
