"""What SageMath writes into another interpreter's source (REVIEW_ACTIONS 125).

Sage converts a symbolic expression for Maxima, which it runs in-process
through ECL, by writing Maxima source: a symbol becomes `_SAGE_VAR_name`, a
formal function `'name`, and that text goes through `MaximaLib._eval_line`,
which splits it on `$` and `;` and reads each piece as a statement. GAP gets
an expression's repr in double quotes. So a name is source text, and Sage
checked only some names: `var('...')` must be an identifier, but
`function('...')` and `SR.symbol('...')` took any string. A Python object
wrapped in an expression is worse: Maxima gets whatever text it gives for
itself, ECL's reader gets a wrapped string itself, and SymPy hands one to
`sympify`, which is `eval`. SymPy's converter calls whatever `sympy`
attribute a formal function is named after. And a formal function called on
an argument Sage cannot convert calls the method of that name on it.

So the worker installs, once and for good, whoever calls:

- a formal function's name must be an identifier that the validator would
  let caller code call as a method (no dunder, nothing it refuses), and every
  name in its `conversions` an identifier;
- a symbol written into Maxima's or GAP's source must be named by an
  identifier (SymPy's `symbols()` evaluates nothing, and caller code names its
  symbols with identifiers already);
- the text Sage writes into Maxima's source for a wrapped value must read as
  a number or a constant: numerals, identifiers, arithmetic, brackets, and
  calls only to `sqrt`, `exp`, `log` and `matrix`. It is the text that is
  judged, not the class, because a class's text can come from state the
  caller set (`ElementWrapper(P, s)` prints `s`; a constant's conversions are
  a dict);
- ECL's reader gets only Python's and Sage's integers and rationals (and
  Gaussian rationals); anything else falls back to the text, judged as above;
- SymPy gets a wrapped value only as a SymPy object or a Python number;
- a formal function goes to SymPy as the SymPy function class of its name if
  there is one (`sin`), and otherwise as an undefined function: never a SymPy
  helper (`expand`, `preview`).

The boundary refuses `SR.symbol` a name that is not an identifier and refuses
`SR._force_pyobject` outright; these hold for any other way in.
"""

from __future__ import annotations

import importlib
import importlib.abc
import re
import sys
import types
from collections.abc import Callable
from typing import Any

from .policy import SecurityViolation
from .security import attrcall_attribute_violation

_NAME_ADVICE = (
    "SageMath writes the name into the source it sends Maxima, GAP and SymPy, so "
    "it must be an identifier, as var() requires: function('f'), function('f g'), "
    "SR.symbol('w')"
)
_VALUE_ADVICE = (
    "SageMath writes a value in an expression into the source it sends Maxima, and "
    "only numbers and constants are written there. Use numbers, symbols and Sage's "
    "own numbers in an expression"
)


def check_name(kind: str, name: object) -> None:
    """Refuse a function or symbol name that is not an identifier."""
    if not (isinstance(name, str) and name.isidentifier()):
        raise SecurityViolation(f"A {kind} named {name!r} is not offered: {_NAME_ADVICE}")


def check_function_name(name: object) -> None:
    """A formal function's name: an identifier caller code could call as a
    method, because Sage calls `getattr(arg, name)()` on an argument it cannot
    convert (`Function.__call__`)."""
    check_name("symbolic function", name)
    violation = attrcall_attribute_violation(name)
    if violation is not None:
        raise SecurityViolation(
            f"A symbolic function named {name!r} is not offered: SageMath calls the "
            f"method of that name on an argument it cannot convert ({violation}). "
            "Name it as a variable is named: function('f')"
        )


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


# The Maxima text of a number or a constant, as Sage writes it: `1.5000000000000000`,
# `1.0 - 2.0*%i`, `(2)^(1/2)`, `(1+sqrt(5))/2`, `%pi`, `catalan`, `inf`, a field
# generator `z`, `[1.41 +/- 2.99e-16]`, `matrix([1,2],[3,4])`.
_VALUE_CHARACTERS = re.compile(r"[A-Za-z0-9_.+\-*/^()\[\], %]*")
_WORD_BEFORE = re.compile(r"[A-Za-z0-9_.%]+$")
_CALLABLE_IN_A_VALUE = frozenset({"sqrt", "exp", "log", "matrix"})


def _value_problem(text: object) -> str | None:
    if not isinstance(text, str) or not _VALUE_CHARACTERS.fullmatch(text):
        return "it holds characters no number does"
    depth = 0
    for index, character in enumerate(text):
        if character == "(":
            before = text[:index].rstrip()
            if before.endswith((")", "]")):
                return "it calls the value of an expression"
            word = _WORD_BEFORE.search(before)
            if word is not None and word.group() not in _CALLABLE_IN_A_VALUE:
                return f"it calls `{word.group()}`"
        if character in "([":
            depth += 1
        elif character in ")]":
            depth -= 1
            if depth < 0:
                return "its brackets do not balance"
        elif character == "," and depth == 0:
            return "it has a comma outside brackets"
    return "its brackets do not balance" if depth else None


def check_written_value(text: object) -> None:
    """Refuse Maxima text for a wrapped value unless it reads as a number."""
    problem = _value_problem(text)
    if problem is not None:
        shown = text[:60] if isinstance(text, str) else type(text).__name__
        raise SecurityViolation(
            f"A value in an expression written as {shown!r} is not offered, because "
            f"{problem}: {_VALUE_ADVICE}"
        )


# `print_func`'s position after the name in `function_factory(name, nargs,
# latex_name, conversions, evalf_params_first, eval_func, evalf_func,
# conjugate_func, real_part_func, imag_part_func, derivative_func,
# tderivative_func, power_func, series_func, print_func, ...)`.
_PRINT_FUNC = 13


def guarded_function_factory(original: Callable[..., Any]) -> Callable[..., Any]:
    """`function_factory`, which `function()` calls for each name it is given."""

    def function_factory(name: object, *args: Any, **kwds: Any) -> Any:
        check_function_name(name)
        # conversions is the fourth parameter: name, nargs, latex_name, conversions.
        check_conversions(kwds["conversions"] if "conversions" in kwds else
                          args[2] if len(args) > 2 else None)
        # print_func, the fifteenth, prints every expression of the function:
        # caller code's would choose, call by call, the text SageMath writes
        # into Maxima, GAP or gp (review of ec9e1aa), and wrapped in a callable
        # of Python's or Sage's (`staticmethod`) it is still caller code's
        # (review of 6354be4): none is taken
        printer = kwds["print_func"] if "print_func" in kwds else (
            args[_PRINT_FUNC] if len(args) > _PRINT_FUNC else None)
        if printer is not None:
            raise SecurityViolation(
                "function()'s print_func is not offered from code here: SageMath writes "
                "an expression's printed text into the source another interpreter runs. "
                "Name the function instead, and give latex_name for its LaTeX form"
            )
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


def guarded_written_value(original: Callable[..., Any]) -> Callable[..., Any]:
    """`InterfaceInit.pyobject(self, ex, obj)`: the text it writes must read as a number."""

    def pyobject(self: Any, ex: Any, obj: Any) -> Any:
        text = original(self, ex, obj)
        check_written_value(text)
        return text

    pyobject.sagemcp_guarded = True  # type: ignore[attr-defined]
    return pyobject


# What ECL's reader may be handed directly: numbers whose conversion is
# structural. Exact classes, so neither a caller's subclass nor a wrapped
# string gets there.
_ECL_NUMBERS = frozenset({
    ("builtins", "int"),
    ("builtins", "bool"),
    ("builtins", "float"),
    ("sage.rings.integer", "Integer"),
    ("sage.rings.rational", "Rational"),
    ("sage.rings.number_field.number_field_element_quadratic", "NumberFieldElement_gaussian"),
})


def guarded_to_max(original: Callable[..., Any]) -> Callable[..., Any]:
    """`maxima_lib.pyobject_to_max(obj)`, which ends in `EclObject(obj)`: ECL's reader.

    Its one caller, `sr_to_max`, falls back to writing Maxima text when it
    raises a `TypeError`, as it does for `pi`; that text goes through the
    guarded converter. So anything else is a `TypeError`.
    """

    def pyobject_to_max(obj: Any) -> Any:
        if not _is_class_named(type(obj), _ECL_NUMBERS):
            raise TypeError(f"{type(obj).__name__} goes to Maxima as text")
        return original(obj)

    pyobject_to_max.sagemcp_guarded = True  # type: ignore[attr-defined]
    return pyobject_to_max


def _is_class_named(kind: type, names: frozenset[tuple[str, str]]) -> bool:
    """Is *kind* itself one of the classes *names* gives as (module, name)?

    By identity with what that module binds: three-argument `type()` sets a
    class's `__module__` and name from a dict, so a `str` subclass named
    `("builtins", "int")` passed for an integer and reached ECL's reader
    (item 131)."""
    return any(getattr(sys.modules.get(module), name, None) is kind for module, name in names)


_SYMPY_BASIC = ("sympy.core.basic", "Basic")
_PYTHON_NUMBERS = (int, bool, float, complex)


def guarded_sympy_value(original: Callable[..., Any]) -> Callable[..., Any]:
    """`SympyConverter.pyobject(self, ex, obj)`: what it hands SymPy must be a
    SymPy object or a Python number, never something SymPy reads as text."""

    def pyobject(self: Any, ex: Any, obj: Any) -> Any:
        value = original(self, ex, obj)
        kind = type(value)
        basic = getattr(sys.modules.get(_SYMPY_BASIC[0]), _SYMPY_BASIC[1], None)
        # by identity, and SymPy's class itself: the names are a forgeable pair,
        # and `in` asks a caller's metaclass (item 131)
        if any(kind is number for number in _PYTHON_NUMBERS) or (
            isinstance(basic, type) and issubclass(kind, basic)
        ):
            return value
        raise SecurityViolation(
            f"A {type(value).__name__} in an expression is not offered to SymPy: "
            f"SymPy would read it as text. {_VALUE_ADVICE}"
        )

    pyobject.sagemcp_guarded = True  # type: ignore[attr-defined]
    return pyobject


def guarded_sympy_composition(
    original: Callable[..., Any],
    formal: type[Any],
    resolve: Callable[[str], Callable[[tuple[Any, ...]], Any]],
) -> Callable[..., Any]:
    """`SympyConverter.composition`: a formal function becomes what *resolve*
    makes of its SymPy name, applied to its operands."""

    def composition(self: Any, ex: Any, operator: Any) -> Any:
        if isinstance(operator, formal):
            name = operator._sympy_init_()  # its `conversions['sympy']`, or its name
            check_name("symbolic function", name)
            return resolve(name)(tuple(ex.operands()))
        return original(self, ex, operator)

    composition.sagemcp_guarded = True  # type: ignore[attr-defined]
    return composition


def sympy_resolver(sympy: Any) -> Callable[[str], Callable[[tuple[Any, ...]], Any]]:
    """A SymPy function class of that name (`sin`, `besselj`) applied as Sage
    applies it; anything else (`expand`, `preview`) an undefined function."""

    def resolve(name: str) -> Callable[[tuple[Any, ...]], Any]:
        found = getattr(sympy, name, None)
        if isinstance(found, sympy.FunctionClass):
            return lambda operands: found(*sympy.sympify(operands, evaluate=False))
        return lambda operands: sympy.Function(name)(*operands, evaluate=False)

    return resolve


def _guard(owner: Any, attribute: str, wrap: Callable[[Any], Any]) -> None:
    current = getattr(owner, attribute)
    if not getattr(current, "sagemcp_guarded", False):
        setattr(owner, attribute, wrap(current))


def _guard_interface_init(module: Any) -> None:
    _guard(module.InterfaceInit, "symbol", guarded_symbol)
    _guard(module.InterfaceInit, "pyobject", guarded_written_value)


def _guard_sympy_converter(module: Any) -> None:
    formal = importlib.import_module("sage.symbolic.function").SymbolicFunction

    def resolve(name: str) -> Callable[[tuple[Any, ...]], Any]:
        return sympy_resolver(importlib.import_module("sympy"))(name)

    _guard(module.SympyConverter, "pyobject", guarded_sympy_value)
    _guard(
        module.SympyConverter,
        "composition",
        lambda original: guarded_sympy_composition(original, formal, resolve),
    )


def _guard_maxima_lib(module: Any) -> None:
    _guard(module, "pyobject_to_max", guarded_to_max)


# Modules Sage imports lazily, guarded as they are imported: importing
# `maxima_lib` up front starts Maxima, 0.67 s on every worker start.
# `interpreters` adds its own guard for `maxima_lib` through `on_import`.
_ON_IMPORT: dict[str, list[Callable[[Any], None]]] = {
    "sage.symbolic.expression_conversions": [_guard_interface_init],
    "sage.symbolic.expression_conversion_sympy": [_guard_sympy_converter],
    "sage.interfaces.maxima_lib": [_guard_maxima_lib],
}


class _GuardOnImport(importlib.abc.MetaPathFinder):
    """Finds nothing itself: wraps the loader another finder returns for a
    module in `_ON_IMPORT`, so the guard runs as soon as the module has."""

    def find_spec(self, fullname: str, path: Any, target: Any = None) -> Any:
        guards = _ON_IMPORT.get(fullname)
        if guards is None:
            return None
        for finder in sys.meta_path:
            if finder is self or not hasattr(finder, "find_spec"):
                continue
            spec = finder.find_spec(fullname, path, target)
            if spec is not None and spec.loader is not None:
                spec.loader.exec_module = _then(  # type: ignore[method-assign,assignment]
                    spec.loader.exec_module, fullname, guards
                )
                return spec
        return None


def _then(
    run: Callable[[types.ModuleType], None],
    name: str,
    guards: list[Callable[[Any], None]],
) -> Callable[[types.ModuleType], None]:
    def exec_module(module: types.ModuleType) -> None:
        run(module)
        if module.__name__ == name:  # a loader shared between modules guards only this one
            for guard in guards:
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
    for name, guards in _ON_IMPORT.items():
        module = sys.modules.get(name)
        if module is not None:
            for guard in guards:
                guard(module)
    if _FINDER not in sys.meta_path:
        sys.meta_path.insert(0, _FINDER)


def on_import(name: str, guard: Callable[[Any], None]) -> None:
    """Run `guard` on the module `name` as soon as it is imported, and now if
    it already is. Registering the same guard again only runs it again."""
    guards = _ON_IMPORT.setdefault(name, [])
    if guard not in guards:
        guards.append(guard)
    module = sys.modules.get(name)
    if module is not None:
        guard(module)
