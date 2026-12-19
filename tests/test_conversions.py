"""The guards on what Sage writes into another interpreter (REVIEW_ACTIONS 125).

Stand-ins for Sage's classes, so the unit suite tests the guards without Sage;
the integration tests run them on real Sage. Every refused name or object here
is inert: the guards refuse it before anything is converted.
"""

from __future__ import annotations

import sys
import types

import pytest

from sagemath_mcp import conversions
from sagemath_mcp.policy import SecurityViolation


@pytest.mark.parametrize("name", ["f", "f_2", "xi", "ξ", "_c"])
def test_an_identifier_names_a_function_or_symbol(name: str) -> None:
    conversions.check_name("symbol", name)


@pytest.mark.parametrize("name", ["a;b", "a$b", 'a"b', "f(x)", "a b", "", "2f", 7, None])
def test_anything_else_is_refused(name: object) -> None:
    with pytest.raises(SecurityViolation, match="must be an identifier"):
        conversions.check_name("symbol", name)


def test_conversions_map_names_to_identifiers() -> None:
    conversions.check_conversions(None)
    conversions.check_conversions({"sympy": "f", "maxima": "g"})
    with pytest.raises(SecurityViolation, match="dict of names"):
        conversions.check_conversions(["sympy"])
    with pytest.raises(SecurityViolation, match="keyed by name"):
        conversions.check_conversions({1: "f"})
    with pytest.raises(SecurityViolation, match="conversion to sympy"):
        conversions.check_conversions({"sympy": "f;g"})


def _sage_class(module: str, qualname: str) -> type:
    cls = type(qualname.rsplit(".", 1)[-1], (), {})
    cls.__module__ = module
    cls.__qualname__ = qualname
    return cls


# What Sage 10.10 writes into Maxima for the numbers and constants it wraps.
_SAGES_OWN_VALUES = [
    "1.5000000000000000", "3.1415926535897931", "2.5", "-1.2499999999999999e-30",
    "1.6069380442589903e60", "1.0000000000000000 + 2.0000000000000000*%i",
    "1.000000000000000 + 2.000000000000000*I", "[1.414213562373095 +/- 2.99e-16]",
    "(2)^(1/2)", "(2)^(1/3)", "0+%i*1", "((((15)^(1/2))*(2))+(8))^(1/2)", "z", "%pi",
    "(1+sqrt(5))/2", "%gamma", "catalan", "inf", "minf", "7", "3/4", "log(2)",
    "exp(1)", "matrix([1,2],[3,4])",
]


@pytest.mark.parametrize("text", _SAGES_OWN_VALUES)
def test_the_text_sage_writes_for_its_numbers_passes(text: str) -> None:
    conversions.check_written_value(text)


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("'a;b'", "characters no number does"),
        ("a$b", "characters no number does"),
        ('"a"', "characters no number does"),
        ("a:b", "characters no number does"),
        ("?a", "characters no number does"),
        ("a\nb", "characters no number does"),
        ("print(1)", "calls `print`"),
        ("%th(1)", "calls `%th`"),
        ("2 *  f (x)", "calls `f`"),
        ("(f)(x)", "calls the value of an expression"),
        ("[f][1](x)", "calls the value of an expression"),
        ("x, numer", "comma outside brackets"),
        ("(1", "do not balance"),
        ("1)", "do not balance"),
    ],
)
def test_text_that_does_more_than_a_number_is_refused(text: str, problem: str) -> None:
    with pytest.raises(SecurityViolation, match=problem):
        conversions.check_written_value(text.replace("\\n", "\n"))


def test_a_value_that_is_not_text_is_refused() -> None:
    with pytest.raises(SecurityViolation, match="written as 'int'"):
        conversions.check_written_value(3)


def test_the_function_factory_checks_every_name_and_conversion() -> None:
    made: list[tuple[object, ...]] = []

    def factory(name: object, *args: object, **kwds: object) -> str:
        made.append((name, args, kwds))
        return f"function {name}"

    guarded = conversions.guarded_function_factory(factory)
    assert guarded("f", nargs=1) == "function f"
    assert guarded("g", 0, None, {"sympy": "g"}) == "function g"
    with pytest.raises(SecurityViolation, match="must be an identifier"):
        guarded("a;b")
    # Sage calls `getattr(arg, name)()` on an argument it cannot convert, so a
    # name is held to what caller code may call as a method.
    for name in ("__reduce__", "save", "eval"):
        with pytest.raises(SecurityViolation, match="calls the method of that name"):
            guarded(name)
    with pytest.raises(SecurityViolation, match="conversion to sympy"):
        guarded("f", conversions={"sympy": "f;g"})
    with pytest.raises(SecurityViolation, match="conversion to giac"):
        guarded("f", 0, None, {"giac": "f g"})
    assert [entry[0] for entry in made] == ["f", "g"]


class _Symbol:
    def __init__(self, name: str) -> None:
        self.name = name

    def __repr__(self) -> str:
        return self.name


def test_a_converter_writes_only_identifier_symbols_and_plain_values() -> None:
    symbol = conversions.guarded_symbol(lambda self, ex: f"_SAGE_VAR_{ex!r}")
    assert symbol(None, _Symbol("w")) == "_SAGE_VAR_w"
    with pytest.raises(SecurityViolation, match="symbol named 'a;b'"):
        symbol(None, _Symbol("a;b"))
    # Judged on what Sage writes, which names the symbol by repr(SR(ex)): a
    # callable expression's own repr is `x |--> y`, its symbol's name `y`.
    callable_symbol = conversions.guarded_symbol(lambda self, ex: "_SAGE_VAR_y")
    assert callable_symbol(None, _Symbol("x |--> y")) == "_SAGE_VAR_y"
    giac = conversions.guarded_symbol(lambda self, ex: f"sageVAR{ex!r}")
    with pytest.raises(SecurityViolation, match="symbol named 'a b'"):
        giac(None, _Symbol("a b"))
    plain = conversions.guarded_symbol(lambda self, ex: repr(ex))
    with pytest.raises(SecurityViolation, match="symbol named 'a\\$b'"):
        plain(None, _Symbol("a$b"))
    with pytest.raises(SecurityViolation, match="symbol named None"):
        conversions.guarded_symbol(lambda self, ex: None)(None, _Symbol("w"))
    # The value's text is judged, whatever class wrote it: an ElementWrapper
    # prints the value it wraps.
    written = conversions.guarded_written_value(lambda self, ex, obj: str(obj))
    assert written(None, None, "2.5") == "2.5"
    with pytest.raises(SecurityViolation, match="written as \"'a;b'\""):
        written(None, None, "'a;b'")


def _bound(monkeypatch, module: str, qualname: str) -> type:
    """A stand-in for one of Sage's classes, bound where its module says."""
    cls = _sage_class(module, qualname)
    monkeypatch.setitem(sys.modules, module, types.SimpleNamespace(**{qualname: cls}))
    return cls


def test_only_structural_numbers_reach_ecls_reader(monkeypatch) -> None:
    to_max = conversions.guarded_to_max(lambda obj: ("ecl", obj))
    for number in (3, True, 2.5):
        assert to_max(number) == ("ecl", number)
    integer = _bound(monkeypatch, "sage.rings.integer", "Integer")()
    assert to_max(integer) == ("ecl", integer)
    # by identity: a class naming itself `builtins.int`, or Sage's Integer,
    # is not that class (item 131); a str would reach ECL's reader
    for forged in (type("int", (str,), {"__module__": "builtins"})("1"),
                   _sage_class("sage.rings.integer", "Integer")()):
        with pytest.raises(TypeError, match="goes to Maxima as text"):
            to_max(forged)
    # A TypeError, so `sr_to_max` falls back to the guarded converter's text.
    for other in ("a;b", ("a",), 1j, _sage_class("sage.symbolic.constants", "Pi")(),
                  type("Integer", (int,), {"__module__": "__main__"})(3)):
        with pytest.raises(TypeError, match="goes to Maxima as text"):
            to_max(other)


Basic = _sage_class("sympy.core.basic", "Basic")


class SymPyFloat(Basic):  # type: ignore[misc,valid-type]
    pass


SymPyFloat.__module__ = "sympy.core.numbers"


def test_sympy_gets_a_wrapped_value_only_as_a_sympy_object_or_a_number(monkeypatch) -> None:
    value = conversions.guarded_sympy_value(lambda self, ex, obj: obj)
    monkeypatch.setitem(sys.modules, "sympy.core.basic", types.SimpleNamespace(Basic=Basic))
    for plain in (3, True, 2.5, 1j, SymPyFloat()):
        assert value(None, None, plain) is plain
    # SymPy's class itself, not one named so (item 131)
    forged = type("Basic", (str,), {"__module__": "sympy.core.basic"})("x")
    with pytest.raises(SecurityViolation, match="SymPy would read it as text"):
        value(None, None, forged)
    monkeypatch.setitem(sys.modules, "sympy.core.basic", None)
    with pytest.raises(SecurityViolation, match="SymPy would read it as text"):
        value(None, None, SymPyFloat())  # no SymPy: no SymPy objects either
    for text in ("a;b", _sage_class("sage.structure.element_wrapper", "ElementWrapper")()):
        with pytest.raises(SecurityViolation, match="SymPy would read it as text"):
            value(None, None, text)


class _Formal:
    def __init__(self, name: str) -> None:
        self._name = name

    def _sympy_init_(self) -> str:
        return self._name


class _Applied:
    def __init__(self, operator: object, *operands: object) -> None:
        self.operator = operator
        self._operands = operands

    def operands(self) -> tuple[object, ...]:
        return self._operands


def test_a_formal_function_goes_to_sympy_as_resolve_makes_it() -> None:
    def resolve(name: str):
        return lambda operands: ("resolved", name, operands)

    composition = conversions.guarded_sympy_composition(
        lambda self, ex, operator: ("original", operator), _Formal, resolve
    )
    expand = _Formal("expand")
    assert composition(None, _Applied(expand, 1, 2), expand) == ("resolved", "expand", (1, 2))
    assert composition(None, _Applied("sin", 1), "sin") == ("original", "sin")
    with pytest.raises(SecurityViolation):
        composition(None, _Applied(_Formal("a;b")), _Formal("a;b"))


class _FunctionClass(type):
    """SymPy's metaclass of function classes."""


class _Sin(metaclass=_FunctionClass):
    def __init__(self, *args: object) -> None:
        self.args = args


def _fake_sympy() -> types.SimpleNamespace:
    def undefined(name: str):
        return lambda *args, evaluate=True: ("undefined", name, args, evaluate)

    return types.SimpleNamespace(
        FunctionClass=_FunctionClass,
        Function=undefined,
        sin=_Sin,
        expand=lambda expr: ("expanded", expr),  # a helper, not a function class
        sympify=lambda operands, evaluate=True: tuple(f"sympified {o}" for o in operands),
    )


def test_a_sympy_function_class_is_used_and_a_helper_never_is() -> None:
    resolve = conversions.sympy_resolver(_fake_sympy())
    applied = resolve("sin")((1,))
    assert isinstance(applied, _Sin) and applied.args == ("sympified 1",)
    assert resolve("expand")((1,)) == ("undefined", "expand", (1,), False)
    assert resolve("absent")((1, 2)) == ("undefined", "absent", (1, 2), False)


def _converter() -> type:
    return type(
        "Converter",
        (),
        {
            "symbol": lambda self, ex: f"_SAGE_VAR_{ex!r}",
            "pyobject": lambda self, ex, obj: obj,
            "composition": lambda self, ex, op: "composition",
        },
    )


def _install_stand_ins(monkeypatch: pytest.MonkeyPatch, *loaded: str) -> None:
    """Sage's modules as stand-ins: the two loaded at startup, *loaded* of the
    lazily imported three, and SymPy."""
    monkeypatch.setattr(sys, "meta_path", list(sys.meta_path))  # the finder goes away
    modules = {
        "sage.symbolic.function_factory": {"function_factory": lambda name, *a, **k: name},
        "sage.symbolic.function": {"SymbolicFunction": _Formal},
        "sympy": {
            "Function": lambda name: (lambda *a, evaluate=True: f"{name}{a}"),
            "FunctionClass": _FunctionClass,
        },
        "sage.symbolic.expression_conversions": {"InterfaceInit": _converter()},
        "sage.symbolic.expression_conversion_sympy": {"SympyConverter": _converter()},
        "sage.interfaces.maxima_lib": {"pyobject_to_max": lambda obj: obj},
    }
    for name, attributes in modules.items():
        if name.startswith("sage.symbolic.expression") or name.endswith("maxima_lib"):
            if name not in loaded:
                monkeypatch.delitem(sys.modules, name, raising=False)
                continue
        module = types.ModuleType(name)
        module.__dict__.update(attributes)
        monkeypatch.setitem(sys.modules, name, module)


def test_install_guards_what_is_loaded_once(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_stand_ins(
        monkeypatch,
        "sage.symbolic.expression_conversions",
        "sage.symbolic.expression_conversion_sympy",
        "sage.interfaces.maxima_lib",
    )
    conversions.install()
    factory = sys.modules["sage.symbolic.function_factory"]
    first = factory.function_factory  # type: ignore[attr-defined]
    conversions.install()  # a reset: nothing is wrapped twice, one finder
    assert factory.function_factory is first  # type: ignore[attr-defined]
    assert sys.meta_path.count(conversions._FINDER) == 1
    with pytest.raises(SecurityViolation):
        first("a;b")
    to_sympy = sys.modules["sage.symbolic.expression_conversion_sympy"].SympyConverter  # type: ignore[attr-defined]
    assert to_sympy().composition(_Applied(_Formal("f"), 1), _Formal("f")) == "f(1,)"
    interface = sys.modules["sage.symbolic.expression_conversions"].InterfaceInit  # type: ignore[attr-defined]
    with pytest.raises(SecurityViolation):
        interface().symbol(_Symbol("a b"))
    maxima_lib = sys.modules["sage.interfaces.maxima_lib"]
    with pytest.raises(TypeError):
        maxima_lib.pyobject_to_max("a;b")  # type: ignore[attr-defined]
    with pytest.raises(SecurityViolation):
        interface().pyobject(None, "a;b")


def test_a_module_imported_later_is_guarded_as_it_loads(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """`maxima_lib` is imported lazily, on the first Maxima use: the finder
    wraps its loader, and the guard runs as soon as the module has."""
    _install_stand_ins(monkeypatch)
    package = tmp_path / "sagemcp_fake"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "maxima.py").write_text("def pyobject_to_max(obj):\n    return obj\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setitem(
        conversions._ON_IMPORT, "sagemcp_fake.maxima", [conversions._guard_maxima_lib]
    )
    conversions.install()
    assert sys.meta_path[0] is conversions._FINDER
    import sagemcp_fake.maxima as fake  # type: ignore[import-not-found]

    assert fake.pyobject_to_max(3) == 3
    with pytest.raises(TypeError, match="goes to Maxima as text"):
        fake.pyobject_to_max("a;b")
    assert conversions._FINDER.find_spec("sagemcp_fake.absent", None) is None
    assert conversions._FINDER.find_spec("json", None) is None  # not one to guard
    monkeypatch.delitem(sys.modules, "sagemcp_fake.maxima")
    monkeypatch.delitem(sys.modules, "sagemcp_fake")


def test_a_finder_without_find_spec_is_passed_over(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "meta_path", [conversions._FINDER, object(), *sys.meta_path])
    monkeypatch.setitem(conversions._ON_IMPORT, "sagemcp_absent", [conversions._guard_maxima_lib])
    assert conversions._FINDER.find_spec("sagemcp_absent", None) is None


def test_install_does_nothing_without_sage(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "meta_path", list(sys.meta_path))
    monkeypatch.setitem(sys.modules, "sage.symbolic.function_factory", None)
    conversions.install()  # ImportError: nothing to guard
    assert conversions._FINDER not in sys.meta_path


def test_a_loader_shared_between_modules_guards_only_its_own() -> None:
    ran: list[str] = []
    guarded: list[str] = []
    exec_module = conversions._then(
        lambda module: ran.append(module.__name__), "wanted", [lambda module: guarded.append("g")]
    )
    exec_module(types.ModuleType("other"))
    exec_module(types.ModuleType("wanted"))
    assert ran == ["other", "wanted"] and guarded == ["g"]


def test_on_import_runs_a_guard_now_or_as_the_module_loads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`interpreters` adds its Maxima guard this way: it runs at once if the
    module is already imported, and again on a reset, without piling up."""
    monkeypatch.setattr(conversions, "_ON_IMPORT", {})
    seen: list[str] = []

    def guard(module: types.ModuleType) -> None:
        seen.append(module.__name__)

    conversions.on_import("sagemcp_not_imported", guard)
    assert seen == [] and conversions._ON_IMPORT == {"sagemcp_not_imported": [guard]}
    monkeypatch.setitem(sys.modules, "sagemcp_imported", types.ModuleType("sagemcp_imported"))
    conversions.on_import("sagemcp_imported", guard)
    conversions.on_import("sagemcp_imported", guard)  # a reset
    assert seen == ["sagemcp_imported", "sagemcp_imported"]
    assert conversions._ON_IMPORT["sagemcp_imported"] == [guard]


def test_a_functions_printer_is_not_caller_codes() -> None:
    """Review of ec9e1aa: `function('g', print_func=p)` printed every
    expression of g through caller code's `p`, which chose the text SageMath
    writes into Maxima, GAP or gp call by call."""
    made = conversions.guarded_function_factory(lambda name, *a, **k: (name, a, k))
    space: dict[str, object] = {"__name__": "__main__"}
    exec(compile("def p(self, *args):\n    return 'g'", "<sagecell>", "exec"), space)
    with pytest.raises(SecurityViolation, match="print_func is not offered"):
        made("g", print_func=space["p"])
    with pytest.raises(SecurityViolation, match="print_func is not offered"):
        made("g", *([None] * 13), space["p"])  # by position too
    with pytest.raises(SecurityViolation, match="print_func is not offered"):
        made("g", print_func=staticmethod(space["p"]))  # wrapped: still caller code's
    with pytest.raises(SecurityViolation, match="print_func is not offered"):
        made("g", print_func=repr)  # none is taken (review of 6354be4)
    assert made("g", 1)[1] == (1,) and made("g", print_func=None)[2] == {"print_func": None}
