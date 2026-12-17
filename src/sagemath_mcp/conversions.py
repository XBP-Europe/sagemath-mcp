"""What SageMath writes into another interpreter's source (REVIEW_ACTIONS 125).

Sage converts a symbolic expression for Maxima, which it runs in-process
through ECL, by writing Maxima source: a symbol becomes `_SAGE_VAR_name`, a
formal function `'name`, and that text goes through `MaximaLib._eval_line`,
which splits it on `$` and `;` and reads each piece as a statement. GAP gets
an expression's repr in double quotes. So a name is source text, and Sage
checked only some names: `var('...')` must be an identifier, but
`function('...')` and `SR.symbol('...')` took any string. A Python object
wrapped in an expression is worse: Maxima gets its repr, ECL's reader gets a
wrapped string itself, and SymPy hands one to `sympify`, which is `eval`. And
SymPy's converter calls whatever `sympy` attribute a formal function is
named after, or whatever its `conversions` entry names.

So the worker installs, once and for good, whoever calls:

- a formal function's name must be an identifier, as a symbol's is, and so
  must every name in its `conversions`;
- a symbol written into Maxima's or GAP's source must be named by an
  identifier (SymPy's `symbols()` evaluates nothing, and caller code names its
  symbols with identifiers already);
- a wrapped object Sage writes or reads into another interpreter must be a
  number or one of Sage's elements: not a string, a container, a set (whose
  repr shows its members), an instance of a class the caller defined, or an
  object `rename()` gave a caller's repr;
- a formal function goes to SymPy as an undefined function of its name.

The boundary refuses `SR.symbol` a name that is not an identifier and refuses
`SR._force_pyobject` outright; these hold for any other way in.
"""

from __future__ import annotations

import importlib
import importlib.abc
import sys
import types
from collections.abc import Callable
from typing import Any

from .policy import SecurityViolation

_NAME_ADVICE = (
    "SageMath writes the name into the source it sends Maxima, GAP and SymPy, so "
    "it must be an identifier, as var() requires: function('f'), function('f g'), "
    "SR.symbol('w')"
)
_WRAPPED_ADVICE = (
    "SageMath would write it into the source it sends another interpreter. Use "
    "numbers, symbols and Sage's own objects in an expression"
)
_NUMBERS = (int, float, complex)
# Sage's elements, and its symbolic constants (`pi` is a wrapped `Pi`), whose
# text is fixed: `%pi` for Maxima.
_SAGE_VALUES = frozenset({
    ("sage.structure.element", "Element"),
    ("sage.symbolic.constants", "Constant"),
})
_CALLERS_MODULE = "__main__"  # the worker's namespace, where caller classes live


def check_name(kind: str, name: object) -> None:
    """Refuse a function or symbol name that is not an identifier."""
    if not (isinstance(name, str) and name.isidentifier()):
        raise SecurityViolation(f"A {kind} named {name!r} is not offered: {_NAME_ADVICE}")


def check_conversions(conversions: object) -> None:
    """Refuse a `conversions` mapping unless it maps names to identifiers."""
    if conversions is None:
        return
    if not isinstance(conversions, dict):
        raise SecurityViolation("A symbolic function's conversions must be a dict of names")
    for system, name in conversions.items():
        if not isinstance(system, str):
            raise SecurityViolation("A symbolic function's conversions are keyed by name")
        check_name(f"conversion to {system}", name)


def refuse_wrapped(obj: object) -> None:
    """Refuse a wrapped object unless it is a number, one of Sage's elements or
    a symbolic constant, with Sage's own repr: a string, a container, a set of
    strings, an instance of a caller's class or a renamed object has text the
    caller chose."""
    mro = type(obj).__mro__
    for cls in mro:
        if cls.__module__ == _CALLERS_MODULE:
            raise SecurityViolation(
                f"An instance of {cls.__qualname__}, a class defined here, in an "
                f"expression is not offered: {_WRAPPED_ADVICE}"
            )
    if isinstance(obj, _NUMBERS):
        return
    if not any((cls.__module__, cls.__qualname__) in _SAGE_VALUES for cls in mro):
        raise SecurityViolation(
            f"A wrapped {type(obj).__name__} in an expression is not offered: {_WRAPPED_ADVICE}"
        )
    custom_name = getattr(obj, "get_custom_name", None)
    if callable(custom_name) and custom_name() is not None:
        raise SecurityViolation(
            f"A renamed object in an expression is not offered: {_WRAPPED_ADVICE}"
        )


def guarded_function_factory(original: Callable[..., Any]) -> Callable[..., Any]:
    """`function_factory`, which `function()` calls for each name it is given."""

    def function_factory(name: object, *args: Any, **kwds: Any) -> Any:
        check_name("symbolic function", name)
        # conversions is the fourth parameter: name, nargs, latex_name, conversions.
        check_conversions(kwds["conversions"] if "conversions" in kwds else
                          args[2] if len(args) > 2 else None)
        return original(name, *args, **kwds)

    function_factory.sagemcp_guarded = True  # type: ignore[attr-defined]
    return function_factory


# What Sage's Maxima/GAP converter puts before a symbol's name, by interface.
_SYMBOL_PREFIXES = ("_SAGE_VAR_", "sageVAR")


def guarded_symbol(original: Callable[..., Any]) -> Callable[..., Any]:
    """`InterfaceInit.symbol(self, ex)`: the text it writes must be an identifier.

    Judged on that text, `_SAGE_VAR_` or `sageVAR` and the name, because the
    converter names the symbol by `repr(SR(ex))`: for a callable expression,
    `h(x) = ...`, `repr(ex)` is `x |--> ...`, not the name.
    """

    def symbol(self: Any, ex: Any) -> Any:
        text = original(self, ex)
        if not (isinstance(text, str) and text.isidentifier()):
            name = text
            for prefix in _SYMBOL_PREFIXES:
                if isinstance(name, str) and name.startswith(prefix):
                    name = name[len(prefix):]
            check_name("symbol", name)
        return text

    symbol.sagemcp_guarded = True  # type: ignore[attr-defined]
    return symbol


def guarded_pyobject(original: Callable[..., Any]) -> Callable[..., Any]:
    """A converter's `pyobject(self, ex, obj)`."""

    def pyobject(self: Any, ex: Any, obj: Any) -> Any:
        refuse_wrapped(obj)
        return original(self, ex, obj)

    pyobject.sagemcp_guarded = True  # type: ignore[attr-defined]
    return pyobject


def guarded_to_max(original: Callable[..., Any]) -> Callable[..., Any]:
    """`maxima_lib.pyobject_to_max(obj)`, which ends in `EclObject(obj)`: ECL's reader.

    Its one caller, `sr_to_max`, falls back to writing Maxima text when it
    raises a `TypeError`, as it does for `pi`; that text goes through the
    guarded converter. So a refusal here is a `TypeError`, and the fallback
    refuses in its turn what is not plain.
    """

    def pyobject_to_max(obj: Any) -> Any:
        try:
            refuse_wrapped(obj)
        except SecurityViolation as refused:
            raise TypeError(str(refused)) from refused
        return original(obj)

    pyobject_to_max.sagemcp_guarded = True  # type: ignore[attr-defined]
    return pyobject_to_max


def guarded_sympy_composition(
    original: Callable[..., Any], formal: type[Any], undefined: Callable[[str], Any]
) -> Callable[..., Any]:
    """`SympyConverter.composition`: a formal function becomes `undefined(name)`
    applied to its operands, never the `sympy` attribute it is named after."""

    def composition(self: Any, ex: Any, operator: Any) -> Any:
        if isinstance(operator, formal):
            name = operator.name()
            check_name("symbolic function", name)
            return undefined(name)(*ex.operands(), evaluate=False)
        return original(self, ex, operator)

    composition.sagemcp_guarded = True  # type: ignore[attr-defined]
    return composition


def _guard(owner: Any, attribute: str, wrap: Callable[[Any], Any]) -> None:
    current = getattr(owner, attribute)
    if not getattr(current, "sagemcp_guarded", False):
        setattr(owner, attribute, wrap(current))


def _guard_interface_init(module: Any) -> None:
    _guard(module.InterfaceInit, "symbol", guarded_symbol)
    _guard(module.InterfaceInit, "pyobject", guarded_pyobject)


def _guard_sympy_converter(module: Any) -> None:
    formal = importlib.import_module("sage.symbolic.function").SymbolicFunction

    def undefined(name: str) -> Any:
        return importlib.import_module("sympy").Function(name)

    _guard(module.SympyConverter, "pyobject", guarded_pyobject)
    _guard(
        module.SympyConverter,
        "composition",
        lambda original: guarded_sympy_composition(original, formal, undefined),
    )


def _guard_maxima_lib(module: Any) -> None:
    _guard(module, "pyobject_to_max", guarded_to_max)


# Modules Sage imports lazily, guarded as they are imported: importing
# `maxima_lib` up front starts Maxima, 0.67 s on every worker start.
_ON_IMPORT: dict[str, Callable[[Any], None]] = {
    "sage.symbolic.expression_conversions": _guard_interface_init,
    "sage.symbolic.expression_conversion_sympy": _guard_sympy_converter,
    "sage.interfaces.maxima_lib": _guard_maxima_lib,
}


class _GuardOnImport(importlib.abc.MetaPathFinder):
    """Finds nothing itself: wraps the loader another finder returns for a
    module in `_ON_IMPORT`, so the guard runs as soon as the module has."""

    def find_spec(self, fullname: str, path: Any, target: Any = None) -> Any:
        guard = _ON_IMPORT.get(fullname)
        if guard is None:
            return None
        for finder in sys.meta_path:
            if finder is self or not hasattr(finder, "find_spec"):
                continue
            spec = finder.find_spec(fullname, path, target)
            if spec is not None and spec.loader is not None:
                spec.loader.exec_module = _then(  # type: ignore[method-assign,assignment]
                    spec.loader.exec_module, guard
                )
                return spec
        return None


def _then(
    run: Callable[[types.ModuleType], None], guard: Callable[[Any], None]
) -> Callable[[types.ModuleType], None]:
    def exec_module(module: types.ModuleType) -> None:
        run(module)
        guard(module)

    return exec_module


_FINDER = _GuardOnImport()


def install() -> None:
    """Guard Sage's conversions: what is imported now, the rest as it is.
    Again, on a reset, finds them guarded."""
    try:
        factory = importlib.import_module("sage.symbolic.function_factory")
    except ImportError:
        return
    _guard(factory, "function_factory", guarded_function_factory)
    for name, guard in _ON_IMPORT.items():
        module = sys.modules.get(name)
        if module is not None:
            guard(module)
    if _FINDER not in sys.meta_path:
        sys.meta_path.insert(0, _FINDER)
