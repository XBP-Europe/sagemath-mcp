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


Element = _sage_class("sage.structure.element", "Element")


class _Renamable(Element):  # type: ignore[misc,valid-type]
    def __init__(self, custom: str | None) -> None:
        self.custom = custom

    def get_custom_name(self) -> str | None:
        return self.custom


_Renamable.__module__ = "sage.rings.integer"


Constant = _sage_class("sage.symbolic.constants", "Constant")


class Pi(Constant):  # type: ignore[misc,valid-type]
    pass


Pi.__module__ = "sage.symbolic.constants"


def test_numbers_sages_elements_and_constants_may_be_wrapped() -> None:
    for obj in (3, 2.5, 1j, True, _Renamable(None), Pi()):
        conversions.refuse_wrapped(obj)


@pytest.mark.parametrize(
    ("obj", "refusal"),
    [
        ("a;b", "A wrapped str"),
        (b"a", "A wrapped bytes"),
        (["a"], "A wrapped list"),
        (("a",), "A wrapped tuple"),
        ({"a": 1}, "A wrapped dict"),
        (frozenset({"a"}), "A wrapped frozenset"),
        (
            _sage_class("sage.sets.set", "Set_object_enumerated")(),
            "A wrapped Set_object_enumerated",
        ),
        (_Renamable("a;b"), "A renamed object"),
    ],
)
def test_text_the_caller_chose_may_not_be_wrapped(obj: object, refusal: str) -> None:
    with pytest.raises(SecurityViolation, match=refusal):
        conversions.refuse_wrapped(obj)


def test_an_instance_of_a_callers_class_may_not_be_wrapped() -> None:
    callers = type("Mine", (Element,), {"__module__": "__main__"})
    numeric = type("MyInt", (int,), {"__module__": "__main__"})
    for obj in (callers(), numeric(3)):
        with pytest.raises(SecurityViolation, match="a class defined here"):
            conversions.refuse_wrapped(obj)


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


def test_a_converter_writes_only_identifier_symbols_and_plain_wrapped_objects() -> None:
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
    pyobject = conversions.guarded_pyobject(lambda self, ex, obj: repr(obj))
    assert pyobject(None, None, 3) == "3"
    with pytest.raises(SecurityViolation, match="A wrapped str"):
        pyobject(None, None, "a;b")
    to_max = conversions.guarded_to_max(lambda obj: ("ecl", obj))
    assert to_max(3) == ("ecl", 3)
    # A TypeError, so `sr_to_max` falls back to the guarded converter's text.
    with pytest.raises(TypeError, match="A wrapped tuple") as refused:
        to_max(("a",))
    assert isinstance(refused.value.__cause__, SecurityViolation)


class _Formal:
    def __init__(self, name: str) -> None:
        self._name = name

    def name(self) -> str:
        return self._name


class _Applied:
    def __init__(self, operator: object, *operands: object) -> None:
        self.operator = operator
        self._operands = operands

    def operands(self) -> tuple[object, ...]:
        return self._operands


def test_a_formal_function_goes_to_sympy_as_an_undefined_function() -> None:
    def undefined(name: str):  # what sympy.Function(name) stands for
        return lambda *args, evaluate=True: ("undefined", name, args, evaluate)

    composition = conversions.guarded_sympy_composition(
        lambda self, ex, operator: ("original", operator), _Formal, undefined
    )
    expand = _Formal("expand")  # a sympy attribute: never looked up
    applied = composition(None, _Applied(expand, 1, 2), expand)
    assert applied == ("undefined", "expand", (1, 2), False)
    assert composition(None, _Applied("sin", 1), "sin") == ("original", "sin")
    with pytest.raises(SecurityViolation):
        composition(None, _Applied(_Formal("a;b")), _Formal("a;b"))


def _converter() -> type:
    return type(
        "Converter",
        (),
        {
            "symbol": lambda self, ex: f"_SAGE_VAR_{ex!r}",
            "pyobject": lambda self, ex, obj: "pyobject",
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
        "sympy": {"Function": lambda name: (lambda *a, evaluate=True: f"{name}{a}")},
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
        conversions._ON_IMPORT, "sagemcp_fake.maxima", conversions._guard_maxima_lib
    )
    conversions.install()
    assert sys.meta_path[0] is conversions._FINDER
    import sagemcp_fake.maxima as fake  # type: ignore[import-not-found]

    assert fake.pyobject_to_max(3) == 3
    with pytest.raises(TypeError, match="A wrapped str"):
        fake.pyobject_to_max("a;b")
    assert conversions._FINDER.find_spec("sagemcp_fake.absent", None) is None
    assert conversions._FINDER.find_spec("json", None) is None  # not one to guard
    monkeypatch.delitem(sys.modules, "sagemcp_fake.maxima")
    monkeypatch.delitem(sys.modules, "sagemcp_fake")


def test_a_finder_without_find_spec_is_passed_over(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "meta_path", [conversions._FINDER, object(), *sys.meta_path])
    monkeypatch.setitem(conversions._ON_IMPORT, "sagemcp_absent", conversions._guard_maxima_lib)
    assert conversions._FINDER.find_spec("sagemcp_absent", None) is None


def test_install_does_nothing_without_sage(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "meta_path", list(sys.meta_path))
    monkeypatch.setitem(sys.modules, "sage.symbolic.function_factory", None)
    conversions.install()  # ImportError: nothing to guard
    assert conversions._FINDER not in sys.meta_path
