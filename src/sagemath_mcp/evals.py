"""What SageMath may evaluate as Python while the worker runs (REVIEW_ACTIONS 126).

Caller code is validated before it runs, but Sage itself evaluates strings as
Python in places, and some of those strings are the caller's. A multivariate
polynomial ring reads a string element with `eval(element, gens, {})`
(`PolynomialRing(QQ, 'x,y')('x*y')`); `desolve_laplace` evaluates a string
holding its variable's name; Sage's own `sage_eval` and SymPy's `sympify` both
end in `eval`. Text evaluated there never meets the validator or the boundary,
and an empty globals dictionary gets the calling frame's builtins, which keep
`__import__`. No validator rule sees an `eval` inside a method, and several of
these are in compiled Cython, which nothing can patch.

So the worker judges every evaluation where Python announces it: an audit hook
on `exec`, the event `eval` and `exec` raise with the code object they are
about to run. Code compiled from a file runs as it is (an import, which Sage
does lazily during a call), and so does the worker's own (`<sagecell>`, the
guarded `<sage_eval>`, the startup code). Anything else is text some library
compiled at runtime, and it may hold only mathematics:

- no attribute read or write, no class pattern (which reads attributes too),
  and no import or class statement, because those are the doors the boundary
  otherwise guards;
- no dunder name, and none of the names the worker withholds from caller
  code: the builtins that open, evaluate or introspect, the validator's
  forbidden calls (`attrgetter` and the rest), and the scrub catalogue's Sage
  helpers and interfaces (`scrub_catalog`).

Numbers, names (a ring's generators, SymPy's `Symbol`), arithmetic, calls to
those names, literals and lambdas pass, so a polynomial still parses from a
string. What a module evaluates while it is imported passes too, however deep
in its import (a compiled extension initialising, as gmpy2 does; scipy's
helper that runs `from numpy import *`), unless caller code is nearer on the
stack (a caller's `__del__` can run mid-import). So does what `namedtuple` and
`dataclasses` build from identifiers they have checked themselves (matched by
the function that evaluates, not only its file). A library
function whose own template reads an attribute or imports a module
(`desolve_laplace` calls `.substitute`, `plot3d`'s transformation `.subs`;
SymPy's `parse_expr` runs `from sympy import *`) may do that and nothing more
(`_TEMPLATES`).

A refusal raises `RefusedEvaluation`, a `SecurityViolation`. The gate judges
Python only: what another interpreter is sent is not Python's to announce.
"""

from __future__ import annotations

import collections
import dataclasses
import dis
import os
import sys
import types
from collections.abc import Callable, Iterator
from typing import Any

from .policy import SECURITY_POLICY, SecurityViolation
from .scrub_catalog import DANGEROUS_BARE_NAMES, DANGEROUS_SAGE_NAME_LIST

# The worker's own compilations: caller cells, the guarded `sage_eval` the
# templates use, and the startup code. Each was validated, or is the server's.
WORKER_FILENAMES = frozenset({"<sagecell>", "<sage_eval>", "<sagemcp-startup>"})

# The builtins the worker withholds from caller code, and those that reach an
# attribute or a class by other means.
_DENIED_BUILTINS = frozenset({
    "open", "eval", "exec", "compile", "input", "breakpoint", "globals", "locals",
    "vars", "memoryview", "help", "exit", "quit", "getattr", "setattr", "delattr",
    "hasattr", "dir", "type", "object", "super", "classmethod", "staticmethod",
    "property",
})
# With the validator's forbidden calls: `attrgetter`, `methodcaller` and the
# rest read an attribute by a name in a string.
_DENIED_NAMES = (
    _DENIED_BUILTINS
    | DANGEROUS_SAGE_NAME_LIST
    | frozenset(DANGEROUS_BARE_NAMES)
    | frozenset(SECURITY_POLICY.forbidden_call_names)
)

# The standard library's code generators, which compile text from identifiers
# they validated themselves: the function that evaluates, in that file, and
# nothing else there (`Counter` or `ChainMap` can reach Sage's own `eval`
# through a comparison or a hash).
_GENERATORS = frozenset({
    (os.path.realpath(collections.__file__ or ""), "namedtuple"),
    (os.path.realpath(dataclasses.__file__ or ""), "_create_fn"),  # Python 3.12
    (os.path.realpath(dataclasses.__file__ or ""), "add_fns_to_class"),  # 3.13 and later
})

# Library functions whose own template reads an attribute or imports a module,
# with what it reads or imports, matched by the calling frame: that function,
# in that file. Text pasted into the template is still judged by every other
# rule. `desolve_laplace` substitutes each initial condition with
# `eval('soln.substitute(diff(dvar,ivar,i)(' + str(ivar) + '=ics[0])==ics[i+1])')`;
# SymPy's `parse_expr` fills its namespace with `exec('from sympy import *', ...)`
# (SymPy's own `S('3/2')`, in its Meijer-G tables), and evaluates the parsed
# text from another function, which gets no allowance.
_TEMPLATES: dict[tuple[str, str], tuple[frozenset[str], frozenset[str]]] = {
    ("sage/calculus/desolvers.py", "desolve_laplace"): (frozenset({"substitute"}), frozenset()),
    # A coordinate transformation of a callable: `lambda u,v: t.subs({...})`.
    ("sage/plot/plot3d/plot3d.py", "subs_func"): (frozenset({"subs"}), frozenset()),
    ("sympy/parsing/sympy_parser.py", "parse_expr"): (frozenset(), frozenset({"sympy"})),
}
_NO_TEMPLATE: tuple[frozenset[str], frozenset[str]] = (frozenset(), frozenset())

_ADVICE = (
    "A string SageMath reads as Python here may hold only mathematics: numbers, "
    "names and arithmetic, with no attribute, import or dunder name."
)


class RefusedEvaluation(SecurityViolation):
    """An evaluation the gate refused."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"SageMath was about to evaluate a string that {reason}. {_ADVICE}")
        self.reason = reason


def _code_objects(code: types.CodeType) -> Iterator[types.CodeType]:
    yield code
    for constant in code.co_consts:
        if isinstance(constant, types.CodeType):
            yield from _code_objects(constant)


def _is_dunder(name: str) -> bool:
    return name.startswith("__") and name.endswith("__")


def judge(
    code: types.CodeType,
    template: tuple[frozenset[str], frozenset[str]] = _NO_TEMPLATE,
) -> str | None:
    """Why this code may not run, or None if it is mathematics. *template* is
    what the calling library function's own template reads and imports."""
    attributes, imports = template
    for each in _code_objects(code):
        for instruction in dis.get_instructions(each):
            name = instruction.opname
            if name.startswith("IMPORT_") and instruction.argval not in imports:
                return f"imports `{instruction.argval}`"
            if ("ATTR" in name or "METHOD" in name) and instruction.argval not in attributes:
                return f"reads the attribute `{instruction.argval}`"
            if name == "LOAD_BUILD_CLASS":
                return "defines a class"
            if name == "MATCH_CLASS":
                # A class pattern reads attributes whose names are constants
                # (`case C(attr=v)`, or `__match_args__`), past every check here.
                return "matches a class pattern"
        for used in each.co_names:
            if _is_dunder(used):
                return f"uses the name `{used}`"
            if used in _DENIED_NAMES:
                return f"uses `{used}`, which evaluated code is not offered"
    return None


class _Gate:
    """The audit hook: judges each evaluation of runtime text, raises on a refusal."""

    def __init__(self, caller: Callable[[int], types.FrameType] = sys._getframe) -> None:
        self._caller = caller

    def __call__(self, event: str, args: tuple[Any, ...]) -> None:
        if event != "exec" or not args or not isinstance(args[0], types.CodeType):
            return
        code = args[0]
        filename = code.co_filename
        if filename in WORKER_FILENAMES or os.path.isabs(filename) or filename.startswith(
            "<frozen "
        ):
            return
        caller = self._caller_of_exec()
        if caller is not None and self._exempt(caller):
            return
        reason = judge(code, _NO_TEMPLATE if caller is None else self._template(caller))
        if reason is not None:
            raise RefusedEvaluation(reason)

    def _caller_of_exec(self) -> types.FrameType | None:
        """The innermost Python frame below eval/exec, past this module's own.

        That is the function that called it -- or importlib's, when a compiled
        extension evaluates text as it initialises (gmpy2 does).
        """
        try:
            frame: types.FrameType | None = self._caller(1)
        except ValueError:
            return None
        while frame is not None and frame.f_code.co_filename == __file__:
            frame = frame.f_back
        return frame

    @staticmethod
    def _exempt(caller: types.FrameType) -> bool:
        if (os.path.realpath(caller.f_code.co_filename), caller.f_code.co_name) in _GENERATORS:
            return True
        # What a module evaluates while it is imported, however deep: scipy's
        # array API layer runs `exec("from numpy import *")` from a helper.
        # Unless caller code is nearer: Python can run a caller's `__del__` or
        # weakref callback in the middle of an import, and what that code has
        # Sage evaluate is the caller's.
        frame: types.FrameType | None = caller
        while frame is not None:
            filename = frame.f_code.co_filename
            if filename in WORKER_FILENAMES:
                return False
            if filename.startswith("<frozen importlib"):
                return True
            frame = frame.f_back
        return False

    @staticmethod
    def _template(caller: types.FrameType) -> tuple[frozenset[str], frozenset[str]]:
        filename = caller.f_code.co_filename.replace(os.sep, "/")
        for (suffix, function), template in _TEMPLATES.items():
            if caller.f_code.co_name == function and filename.endswith("/" + suffix):
                return template
        return _NO_TEMPLATE


_installed: _Gate | None = None


def install(
    add: Callable[[Callable[[str, tuple[Any, ...]], None]], None] = sys.addaudithook,
) -> None:
    """Judge every evaluation of runtime text from here on; once, and for good.

    An audit hook cannot be removed, which is the point, and also why tests
    pass their own *add* rather than install one in the test process.
    """
    global _installed
    if _installed is not None:
        return
    gate = _Gate()
    add(gate)
    _installed = gate
