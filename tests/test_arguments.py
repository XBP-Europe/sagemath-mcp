"""Arguments Sage writes into another interpreter's source (REVIEW_ACTIONS 129).

With stand-ins: the real routes are the integration tests'
(`test_caller_strings_reach_no_interpreter_as_source`).
"""

from __future__ import annotations

import sys
import types
import weakref
from typing import Any

import pytest

from sagemath_mcp import arguments
from sagemath_mcp.policy import SecurityViolation


@pytest.mark.parametrize(
    ("grammar", "text"),
    [
        (arguments.NUMBER, "1/2"), (arguments.NUMBER, "sqrt(2) + pi"),
        (arguments.NUMBER, "1e-05"), (arguments.NUMBER, "-0.5*I"),
        # how Sage prints inverse and reciprocal functions (review of #372)
        (arguments.NUMBER, "arctan(2)"), (arguments.NUMBER, "arcsinh(1) + sech(1)"),
        (arguments.NUMBER, "arctan2(1, 2)"),
        (arguments.EXPRESSION, "tau(k)"), (arguments.EXPRESSION, "2*n^(11/2)"),
        (arguments.GAP_GROUP, "PGL(2,7)"), (arguments.GAP_GROUP, 'AtlasGroup("Suz")'),
        (arguments.GAP_GROUP, "SuzukiGroup(IsPermGroup,8)"), (arguments.GAP_GROUP, "Group([()])"),
        (arguments.GAP_GROUP, "Image(IsomorphismPermGroup(AbelianGroup([2, 3])))"),
        (arguments.PERMUTATIONS, "[(1,2), (3,4,5)]"),
        (arguments.PERMUTATIONS, "(1,2)(3,4)"),  # disjoint cycles (review of #372)
        (arguments.CYCLOTOMIC, "E(5) + E(5)^4"), (arguments.NUMBER_LIST, "[1, 2, -3/4]"),
    ],
)
def test_what_sage_and_mathematics_write_passes(grammar: arguments.Grammar, text: str) -> None:
    assert grammar.problem(text) is None


@pytest.mark.parametrize(
    ("grammar", "text", "problem"),
    [
        (arguments.NUMBER, "0;b", "characters"),
        (arguments.NUMBER, "system(1)", "names `system`"),
        (arguments.NUMBER, "f(1)", "calls `f`"),
        (arguments.EXPRESSION, "(1)(2)", "calls the value"),
        (arguments.EXPRESSION, "(1", "do not balance"),
        (arguments.EXPRESSION, "1)", "do not balance"),
        (arguments.EXPRESSION, "1, 2", "comma outside"),
        (arguments.GAP_GROUP, "Size(1)", "names `Size`"),
        (arguments.GAP_GROUP, 'Group("a;b")', "characters"),
        (arguments.PERMUTATIONS, "['(1,2)']", "characters"),
        (arguments.NUMBER_LIST, "[1, x]", "characters"),
        (arguments.CYCLOTOMIC, "Exec(1)", "names `Exec`"),
        (arguments.CYCLOTOMIC, "Sqrt(2) + Size(1)", "names `Size`"),
        (arguments.CYCLOTOMIC, "E(5);1", "characters"),
        # Maxima's file functions and string builders (review of #372)
        (arguments.EXPRESSION, "loadfile(x)", "names `loadfile`"),
        (arguments.EXPRESSION, "with_stdout(f, 1)", "names `with_stdout`"),
        (arguments.EXPRESSION, "simplode([a, b])", "names `simplode`"),
    ],
)
def test_text_that_is_not_the_argument_is_refused(
    grammar: arguments.Grammar, text: str, problem: str
) -> None:
    found = grammar.problem(text)
    assert found is not None and problem in found


class _Shifting:
    """A caller's object, whose text changes each time it is asked."""

    calls = 0

    def __str__(self) -> str:
        type(self).calls += 1
        return "0" if self.calls == 1 else "0;b"


_Shifting.__module__ = "__main__"  # as a class defined in the worker's namespace


class _Derived(int):
    pass


_Derived.__module__ = "__main__"


def test_objects_of_classes_defined_here_are_refused_before_their_text() -> None:
    """Review of #372: the check read `str()` once and Sage read it again."""
    for check in (
        lambda value: arguments.check_text("An initial condition", value, arguments.NUMBER),
        lambda value: arguments.check_identifier("The variable", value),
        lambda value: arguments.check_variable_or_function("The dependent variable", value),
    ):
        for value in (_Shifting(), _Derived(3)):
            with pytest.raises(SecurityViolation, match="class defined here"):
                check(value)
    assert _Shifting.calls == 0  # refused before its text was asked for
    arguments.check_text("A number", 3, arguments.NUMBER)  # Python's and Sage's pass
    with pytest.raises(SecurityViolation, match="whole number"):
        arguments._whole("lim1", type("Integer", (), {})())  # a class merely named so
    arguments._whole("lim1", True)


def test_a_whole_number_is_known_by_its_class_itself(monkeypatch) -> None:
    """Review of #375: three-argument `type()` sets a class's module as well as
    its name, so `("sage.rings.integer", "Integer")` was a forgeable pair."""
    forged = type("Integer", (int,), {"__module__": "sage.rings.integer"})
    with pytest.raises(SecurityViolation, match="whole number"):
        arguments._whole("lim1", forged(2))
    integer = type("Integer", (int,), {})
    _bind(monkeypatch, integer, "sage.rings.integer")
    arguments._whole("lim1", integer(2))  # Sage's own, by identity
    with pytest.raises(SecurityViolation, match="whole number"):
        arguments._whole("lim1", forged(2))  # still not that class


class _Listed(list):
    """A list caller code derived, whose text is its own (`__module__` is set
    below, as caller code's classes have it)."""

    def __repr__(self) -> str:
        return "[0];b"


_Listed.__module__ = "__main__"


def test_a_list_of_a_class_defined_here_is_refused_before_its_items() -> None:
    """Review of #373: each item was judged, and Sage wrote `str()` of the
    list, which its class chose."""
    with pytest.raises(SecurityViolation, match="An initial condition is not offered"):
        arguments.check_numbers("An initial condition", _Listed([0, 1]))
    with pytest.raises(SecurityViolation, match="class defined here"):
        arguments.check_numbers("A bound", [0, (_Listed([1]),)])  # nested, too
    arguments.check_numbers("An initial condition", [0, (1, 2)])  # Python's own lists pass


def test_the_checks_name_the_argument_and_the_text() -> None:
    arguments.check_text("A bound", 1, arguments.NUMBER)
    with pytest.raises(SecurityViolation, match=r"A bound written as '0;b'.*a number\. Hint"):
        arguments.check_text("A bound", "0;b", arguments.NUMBER, "Hint")
    arguments.check_identifier("The variable", "x")
    for bad in ("x;b", "system", 3):
        with pytest.raises(SecurityViolation, match="must be a variable's name"):
            arguments.check_identifier("The variable", bad)
    arguments.check_variable_or_function("The dependent variable", "y(x)")
    arguments.check_variable_or_function("The dependent variable", "y")
    with pytest.raises(SecurityViolation):
        arguments.check_variable_or_function("The dependent variable", "y(x);b")
    arguments.check_numbers("An initial condition", [0, (1, "1/2")])
    with pytest.raises(SecurityViolation):
        arguments.check_numbers("An initial condition", [0, ["0;b"]])


def _recorder() -> tuple[list[tuple[Any, ...]], Any]:
    calls: list[tuple[Any, ...]] = []

    def original(*args: Any, **kwds: Any) -> str:
        """The original."""
        calls.append((args, kwds))
        return "ran"

    return calls, original


def test_the_namespace_functions_check_their_arguments() -> None:
    calls, original = _recorder()
    ns: dict[str, Any] = {name: original for name in arguments._NAMESPACE_RULES}
    ns["other"] = original
    arguments.guard_namespace(ns)
    arguments.guard_namespace(ns)  # a reset: not wrapped twice
    assert ns["other"] is original and ns["desolve"].__doc__ == "The original."
    assert ns["desolve"].sagemcp_guarded and ns["desolve"].__name__ == "original"
    assert arguments.original_of(ns["desolve"]) is original  # for the allowlist generator
    assert arguments.original_of(original) is original
    assert arguments.original_of(3) == 3  # not weakly referenceable
    ok = {
        "desolve": (("de", "y", [0, 1, 2], "x"), {}),
        "desolve_system": (("des", "vars"), {"ics": [0, 1], "ivar": "t"}),
        "desolve_laplace": (("de", ["y(x)", "x"]), {"ics": [0, 1]}),
        "desolve_rk4": (("de", "y(x)", [0, 0.5], "x", [0, 1], 0.5), {}),
        "desolve_system_rk4": (("des", "vars", [0, 1]), {"end_points": 1, "step": 0.1}),
        "number_of_tuples": (([1, 2], 2), {"algorithm": "gap"}),
        "unordered_tuples": ((["a;b"], 2), {}),  # naive: never reaches GAP
    }
    for name, (args, kwds) in ok.items():
        assert ns[name](*args, **kwds) == "ran", name
    assert ns["desolve_rk4"]("de", ics=[0, 1]) == "ran"  # no dependent variable given
    refused = {
        "desolve": (("de", "y", [0, 1, "0;b"]), {}),
        "desolve_system": (("des", "vars"), {"ivar": "t;b"}),
        "desolve_laplace": (("de", "y(x);b"), {}),
        "desolve_rk4": (("de", "y;b"), {}),
        "desolve_system_rk4": (("des", "vars", [0, 1]), {"step": "1;b"}),
        "number_of_unordered_tuples": ((["a;b"], 2, "gap"), {}),
    }
    before = len(calls)
    for name, (args, kwds) in refused.items():
        with pytest.raises(SecurityViolation):
            ns[name](*args, **kwds)
    assert len(calls) == before
    ns_without = {"desolve": None}
    arguments.guard_namespace(ns_without)  # nothing callable to guard
    assert ns_without == {"desolve": None}


def test_the_functions_that_call_a_guarded_method_check_too() -> None:
    """Review of #372: `taylor(f, ...)` and `factor(f, dontfactor=...)` call
    the Expression methods inside Sage, where the boundary does not see it."""
    _calls, original = _recorder()
    ns: dict[str, Any] = {"taylor": original, "factor": original}
    arguments.guard_namespace(ns)
    assert ns["taylor"]("f", "x", 0, 3) == "ran" and ns["taylor"]("f", 0, 3) == "ran"
    with pytest.raises(SecurityViolation, match="An argument written as 'x;b'"):
        ns["taylor"]("f", "x;b", 0, 3)
    with pytest.raises(SecurityViolation, match="names `loadfile`"):
        ns["taylor"]("f", "loadfile(x)", 0, 3)
    assert ns["factor"](12) == "ran" and ns["factor"]("f", dontfactor=["a"]) == "ran"
    with pytest.raises(SecurityViolation, match="A variable not to factor over"):
        ns["factor"]("f", dontfactor=["a;b"])
    assert {"taylor", "factor", "desolve"} <= arguments.NAMESPACE_GUARDED


class _Unpacked(tuple):
    """A tuple caller code derived, whose items depend on how they are read."""

    def __iter__(self):  # type: ignore[override]
        return iter(("tau(k)", 1, None, "tau(n)=1", 0, 40))


_Unpacked.__module__ = "__main__"


class _Dokchitser:
    pass


_Dokchitser.__module__ = "sage.lfunctions.dokchitser"
_Dokchitser.__qualname__ = "Dokchitser"


class _Expression:
    """Sage's symbolic expression: a symbol, with no operands."""

    def is_numeric(self) -> bool:
        return False

    def operands(self) -> list[Any]:
        return []

    def operator(self) -> Any:
        return None


_Expression.__module__ = "sage.symbolic.expression"
_Expression.__qualname__ = "Expression"


def test_methods_read_by_caller_code_check_their_arguments() -> None:
    _calls, original = _recorder()
    L = _Dokchitser()
    init = arguments.guard_method(L, "init_coeffs", original)
    assert init("tau(k)", 1, "conj(tau(k))") == "ran"
    assert init([1, 2]) == "ran"
    with pytest.raises(SecurityViolation, match="pari_precode is not offered"):
        init("tau(k)", pari_precode="tau(n)=1")
    with pytest.raises(SecurityViolation):
        init("tau(k);b")
    # Sage unpacks a tuple v with no w into all six arguments, once (review of
    # #372)
    with pytest.raises(SecurityViolation, match="pari_precode is not offered"):
        init(("tau(k)", 1, None, "tau(n)=1"))
    with pytest.raises(SecurityViolation):
        init(("tau(k);b", 1))
    assert init(((1, 2), 1)) == "ran"  # a tuple of coefficients inside: not unpacked again
    # read here by index, by Sage by iterating: a tuple of a class caller code
    # defined is refused before either (review of #374)
    with pytest.raises(SecurityViolation, match="The arguments init_coeffs unpacks"):
        init(_Unpacked(("tau(k)", 1, None, "", 0, 40)))
    assert init((1, 2), 1, [3, 4]) == "ran"  # with w: coefficients, as Sage reads them
    # each coefficient of a list is written into gp (final review of #372)
    with pytest.raises(SecurityViolation, match="An L-series coefficient"):
        init([1, "2;b"])
    with pytest.raises(SecurityViolation, match="An L-series coefficient"):
        init([1, 2], 1, [3, "system(1)"])
    growth = arguments.guard_method(L, "set_coeff_growth", original)
    with pytest.raises(SecurityViolation):
        growth("2;b")
    # read off the class, the first argument is the object
    unbound = arguments.guard_method(_Dokchitser, "set_coeff_growth", original)
    assert unbound(L, "2*n") == "ran"
    assert arguments.guard_method(L, "gp", original) is original
    assert arguments.guard_method(object(), "init_coeffs", original) is original
    # its private methods send text to gp as it is (review of #372)
    for name in ("_gp_eval", "_gp_call_inst", "_gp_set_inst"):
        with pytest.raises(SecurityViolation, match=f"Dokchitser.{name} is not offered"):
            arguments.guard_method(L, name, original)
        with pytest.raises(SecurityViolation):
            arguments.guard_method(_Dokchitser, name, original)
    assert arguments.guard_method(object(), "_private", original) is original
    # read through super(), a method is judged on the object behind it: the
    # rules were looked up by `type(super(...))` (review of #373)
    derived = type("Derived", (_Dokchitser,), {})
    instance = derived()
    with pytest.raises(SecurityViolation):
        arguments.guard_method(super(derived, instance), "set_coeff_growth", original)("2;b")
    with pytest.raises(SecurityViolation, match=r"Dokchitser\._gp_eval is not offered"):
        arguments.guard_method(super(derived, instance), "_gp_eval", original)
    unbound_read = arguments.guard_method(super(derived, derived), "set_coeff_growth", original)
    with pytest.raises(SecurityViolation):
        unbound_read(instance, "2;b")
    assert arguments.behind_super(super(derived)) is derived  # an unbound super: its class
    assert arguments.behind_super(instance) is instance
    # written, as read: a copy replays what `_Dokchitser__init` holds
    with pytest.raises(SecurityViolation, match="private attributes"):
        arguments.refuse_private(L, "_Dokchitser__init")
    arguments.refuse_private(object(), "_Dokchitser__init")
    for name in ("cost", "num_coeffs"):  # `cflength(T)` in gp
        assert arguments.guard_method(L, name, original)(2) == "ran"
        assert arguments.guard_method(L, name, original)() == "ran"
        with pytest.raises(SecurityViolation, match="An L-series argument"):
            arguments.guard_method(L, name, original)("1);system(1")

    ex = _Expression()
    method = arguments.guard_method
    assert method(ex, "reduce_trig", original)() == "ran"
    assert method(ex, "reduce_trig", original)("x") == "ran"
    with pytest.raises(SecurityViolation):
        method(ex, "partial_fraction", original)(var="x;b")
    assert method(ex, "factor", original)() == "ran"
    with pytest.raises(SecurityViolation):
        method(ex, "factor", original)(["x;b"])
    assert method(ex, "expand_trig", original)(True, half_angles=False) == "ran"
    with pytest.raises(SecurityViolation, match="True or False"):
        method(ex, "expand_trig", original)(full="true;b")
    assert method(ex, "taylor", original)(ex, 0, 3) == "ran"
    with pytest.raises(SecurityViolation):
        method(ex, "nintegral", original)(ex, 0, 1, desired_relative_error="1;b")
    # Sage's aliases, and Maxima's text a variable or a number (review of #372)
    with pytest.raises(SecurityViolation):
        method(ex, "trig_reduce", original)("x;b")
    with pytest.raises(SecurityViolation, match="True or False"):
        method(ex, "trig_expand", original)(full="true;b")
    with pytest.raises(SecurityViolation, match="calls `f`"):
        method(ex, "taylor", original)("f(x)", 0, 3)


def _fake_module(name: str, **attributes: Any) -> types.ModuleType:
    module = types.ModuleType(name)
    for key, value in attributes.items():
        setattr(module, key, value)
    return module


def _bind(monkeypatch: pytest.MonkeyPatch, cls: type, module: str) -> None:
    """Make a stand-in one of Sage's classes by identity: its module binds it
    under its name, as Sage's own modules bind theirs (review of #374)."""
    cls.__module__ = module
    monkeypatch.setitem(sys.modules, module, _fake_module(module, **{cls.__qualname__: cls}))


def test_a_class_is_judged_by_identity_not_by_the_module_it_names(monkeypatch) -> None:
    """Review of #374: three-argument `type()` takes `__module__` from a dict,
    so a class naming one of Sage's modules passed for one of Sage's."""
    forged = type("P", (list,), {"__module__": "sage.structure.sequence",
                                 "__repr__": lambda self: "[0];b"})
    with pytest.raises(SecurityViolation, match="class defined here"):
        arguments.check_numbers("An initial condition", forged([0, 1]))
    meta = type("Meta", (type,), {"__module__": "sage.misc.classcall_metaclass"})
    with pytest.raises(SecurityViolation, match="class defined here"):  # by its metaclass
        arguments.check_text("A number", meta("N", (float,), {})(1.0), arguments.NUMBER)
    nested = type("Outer", (), {})
    nested.Inner = type("Inner", (float,), {"__qualname__": "Outer.Inner"})  # type: ignore[attr-defined]
    _bind(monkeypatch, nested, "sage.rings.stand_in")
    nested.Inner.__module__ = "sage.rings.stand_in"  # type: ignore[attr-defined]
    arguments.check_text("A number", nested.Inner(1.0), arguments.NUMBER)  # type: ignore[attr-defined]
    arguments.check_numbers("A bound", [1.0, (2, 3)])  # Python's own pass


def test_install_guards_sages_methods_and_the_namespace(monkeypatch) -> None:
    seen: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def recording(label: str) -> Any:
        def method(*args: Any, **kwds: Any) -> str:
            seen.append((label, args, kwds))
            return label

        return method

    def init(self: Any, gens: Any = None, gap_group: Any = None, *a: Any, **k: Any) -> None:
        seen.append(("init", (gap_group,), k))

    group = type("PermutationGroup_generic", (), {
        "__init__": init, "semidirect_product": recording("semidirect"),
    })
    ucf = type("UniversalCyclotomicField", (), {"_element_constructor_": recording("ucf")})
    ideal = type("MPolynomialIdeal", (), {"_groebner_basis_singular_raw": recording("gb")})
    dok = type("Dokchitser", (), {name: recording(name) for name in
                                  ("__call__", "derivative", "taylor_series",
                                   "check_functional_equation", "init_coeffs", "gp")})
    dok.__module__ = "sage.lfunctions.dokchitser"  # bound there below, as Sage binds it
    modules = {
        "sage.groups.perm_gps.permgroup": _fake_module("p", PermutationGroup_generic=group),
        "sage.rings.universal_cyclotomic_field": _fake_module("u", UniversalCyclotomicField=ucf),
        "sage.schemes.elliptic_curves.gp_simon": _fake_module(
            "g", simon_two_descent=recording("simon")),
        "sage.rings.polynomial.multi_polynomial_ideal": _fake_module("m", MPolynomialIdeal=ideal),
        "sage.lfunctions.dokchitser": _fake_module("d", Dokchitser=dok),
    }
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    # `sage.all` too, whose names a tool's prelude star-imports (review of #372)
    sage_all = _fake_module("sage.all", desolve=recording("desolve"))
    monkeypatch.setitem(sys.modules, "sage", _fake_module("sage", all=sage_all))
    monkeypatch.setitem(sys.modules, "sage.all", sage_all)
    ns: dict[str, Any] = {"desolve": recording("desolve")}
    arguments.install(ns)
    arguments.install(ns)  # a reset: each guard once
    assert ns["desolve"].sagemcp_guarded and sage_all.desolve.sagemcp_guarded

    g = group.__new__(group)
    group.__init__(g, gap_group="PGL(2,7)")
    with pytest.raises(SecurityViolation, match="A GAP group"):
        group.__init__(g, None, "SymmetricGroup(3);1")
    group.__init__(g, ["(1,2)"])  # not a string: GAP never reads it
    assert group.semidirect_product(g, "N", [["(1,2)"], []]) == "semidirect"  # checked by Sage
    with pytest.raises(SecurityViolation, match="A generator list"):  # only True skips it
        group.semidirect_product(g, "N", [["(1,2);b"], []], check=_Agreeing())
    with pytest.raises(SecurityViolation, match="A generator list"):
        group.semidirect_product(g, "N", [["(1,2);b"], []], check=False)
    # unchecked, each automorphism's images go to GAP: Sage's permutations only
    # (review of #372)
    image = type("PermutationGroupElement", (), {"__str__": lambda self: "(1,3,2)"})
    _bind(monkeypatch, image, "sage.groups.perm_gps.permgroup_element")
    N = types.SimpleNamespace(gens=lambda: ["g"])
    assert group.semidirect_product(g, N, ["[(1,2)]", [lambda gen: image()]],
                                    check=False) == "semidirect"
    with pytest.raises(SecurityViolation, match="must be a SageMath permutation"):
        group.semidirect_product(g, N, ["[(1,2)]", [lambda gen: "(1,2)"]], check=False)
    image.__str__ = lambda self: "(1,2);b"  # type: ignore[method-assign]
    with pytest.raises(SecurityViolation, match="An automorphism's image"):
        group.semidirect_product(g, N, ["[(1,2)]", [lambda gen: image()]], check=False)
    assert ucf._element_constructor_(ucf(), "E(5)") == "ucf"
    assert ucf._element_constructor_(ucf(), 3) == "ucf"
    with pytest.raises(SecurityViolation, match="A cyclotomic number"):
        ucf._element_constructor_(ucf(), "E(5);1")
    simon = modules["sage.schemes.elliptic_curves.gp_simon"].simon_two_descent
    assert simon("E", lim1=2) == "simon"
    with pytest.raises(SecurityViolation, match="whole number"):
        simon("E", lim1="1;b")
    assert ideal._groebner_basis_singular_raw(ideal(), "std", redSB=True) == "gb"
    with pytest.raises(SecurityViolation, match="A Singular option"):
        ideal._groebner_basis_singular_raw(ideal(), "std", **{"a;b": True})
    L = dok()
    assert dok.__call__(L, 2) == "__call__" and dok.taylor_series(L, 0, 3, "z") == "taylor_series"
    with pytest.raises(SecurityViolation, match="An L-series argument"):
        dok.derivative(L, "1;b")
    # a bare name too: gp calls `quit` with no parentheses (review of #373)
    for name in ("quit", "input", "read"):
        with pytest.raises(SecurityViolation, match=f"names `{name}`"):
            dok.check_functional_equation(L, name)
    with pytest.raises(SecurityViolation, match="names `quit`"):
        dok.taylor_series(L, 0, 3, var="quit")
    # final review of #372: any value Sage writes into gp as its text, not
    # only strings; the point itself becomes a complex number first, so a
    # symbolic point (`L(zeta(3))`) stays offered (review of #373)
    symbolic = type("Expression", (), {"__str__": lambda self: "f(2)",
                                       "is_numeric": lambda self: False,
                                       "operands": lambda self: [],
                                       "operator": lambda self: None})
    _bind(monkeypatch, symbolic, "sage.symbolic.expression")
    with pytest.raises(SecurityViolation, match="An L-series argument written as 'f\\(2\\)'"):
        dok.check_functional_equation(L, symbolic())
    with pytest.raises(SecurityViolation, match="An L-series argument"):
        dok.check_functional_equation(L, T=[1, symbolic()])
    for method, args in ((dok.__call__, (1, symbolic())), (dok.derivative, (1, symbolic())),
                         (dok.taylor_series, (0, symbolic()))):
        with pytest.raises(SecurityViolation, match="An L-series argument"):
            method(L, *args)
    assert dok.__call__(L, symbolic()) == "__call__"  # the point: converted first
    assert dok.taylor_series(L, symbolic(), 6, "z") == "taylor_series"
    assert dok.__call__(L, 1.5, None) == "__call__"
    # the two limits init_coeffs writes into gp, on every route, inside the
    # tuple it unpacks too
    assert dok.init_coeffs(L, [1, 2], 1, None, "", 0, 40) == "init_coeffs"
    assert dok.init_coeffs(L, ([1, 2], 1, None, "", 0, 40)) == "init_coeffs"
    assert dok.init_coeffs(L, [1, 2], max_imaginary_part=None) == "init_coeffs"
    with pytest.raises(SecurityViolation, match="An L-series limit written as '0;b'"):
        dok.init_coeffs(L, [1, 2], max_imaginary_part="0;b")
    with pytest.raises(SecurityViolation, match="An L-series limit written as '40;b'"):
        dok.init_coeffs(L, ([1, 2], 1, None, "", 0, "40;b"))
    with pytest.raises(SecurityViolation, match="The arguments init_coeffs unpacks"):
        dok.init_coeffs(L, _Unpacked(([1, 2], 1, None, "", 0, 40)))  # review of #374
    # a keyword beside the tuple, which Sage's unpacking overwrites (review of #373)
    with pytest.raises(SecurityViolation, match="An L-series limit written as '0;b'"):
        dok.init_coeffs(L, ([1, 2], 1, None, "", "0;b", 40), max_imaginary_part=0)
    # what gp() writes into a new gp: Sage's values pass, a caller's text not
    for name, value in (("prec", 53), ("conductor", 1), ("gammaV", [0, 1, -10]),
                        ("weight", 23), ("eps", 1), ("poles", []),
                        ("residues", "automatic")):
        setattr(L, name, value)
    assert dok.gp(L) == "gp"
    L.conductor = "1;b"
    with pytest.raises(SecurityViolation, match="An L-series parameter written as '1;b'"):
        dok.gp(L)
    L.conductor, L.poles = 1, [None]
    assert dok.gp(L) == "gp"  # nothing given is nothing written
    # a list whose text its class chooses (review of #373)
    L.gammaV = _Listed([0, 1])
    with pytest.raises(SecurityViolation, match="An L-series parameter is not offered"):
        dok.gp(L)
    # an L-series of a class caller code derived: its attributes are its own,
    # read once here and again by gp() (review of #373)
    derived = type("M", (dok,), {"__module__": "__main__"})
    with pytest.raises(SecurityViolation, match="An L-series of a class defined here"):
        dok.gp(derived())


class _Methods:
    """A class of methods of this runtime's own, bound where it says."""

    def answer(self) -> int:
        return 42


def test_classes_sage_builds_at_run_time_are_its_own(monkeypatch) -> None:
    """Review of #375: the category framework names classes at run time
    (`Fields.element_class`), which no module binds, so Sage's own numbers
    were refused. A class `dynamic_class_internal` makes from a class of
    methods of Sage's own is recorded as Sage's; one caller code makes with
    the same metaclass, or from methods of its own, is not."""

    class DynamicMetaclass(type):
        pass

    def dynamic_class_internal(name: str, bases: tuple[type, ...], cls: Any = None) -> type:
        methods = dict(cls.__dict__) if cls is not None else {}
        for key in ("__dict__", "__weakref__"):  # as Sage's drops them
            methods.pop(key, None)
        return DynamicMetaclass(name, bases, methods)

    DynamicMetaclass.__module__ = "sage.structure.dynamic_class"  # bound there, as Sage's is
    DynamicMetaclass.__qualname__ = "DynamicMetaclass"
    module = _fake_module("sage.structure.dynamic_class", DynamicMetaclass=DynamicMetaclass,
                          dynamic_class_internal=dynamic_class_internal)
    monkeypatch.setitem(sys.modules, "sage.structure.dynamic_class", module)
    before = DynamicMetaclass("Before", (float,), {})  # made before caller code ran
    arguments._guard_dynamic_classes()
    arguments._guard_dynamic_classes()  # installed once
    built = dynamic_class_internal("X_with_category.element_class", (float,), _Methods)
    plain = dynamic_class_internal("Y_with_category", (float,))
    called = DynamicMetaclass("Called", (float,), {"__repr__": lambda self: "[0];b"})
    theirs = type("Theirs", (), {"__module__": "__main__", "answer": lambda self: 1})
    copied = dynamic_class_internal("Z", (float,), theirs)
    for cls in (before, built, plain):
        assert not arguments.defined_here(cls)
        arguments.check_text("A number", cls(1.0), arguments.NUMBER)
    assert built(1.0).answer() == 42
    for cls in (called, copied):
        assert arguments.defined_here(cls)
        with pytest.raises(SecurityViolation, match="class defined here"):
            arguments.check_text("A number", cls(1.0), arguments.NUMBER)
    sub = type("Sub", (built,), {})  # a subclass caller code makes: judged as its own
    assert arguments.defined_here(sub)


def test_what_caller_code_made_is_known_by_its_class_or_its_code() -> None:
    """Item 131: an object of a class caller code made, a function it compiled
    (its code's filename, which only `compile()` sets) or a method bound to
    either; never an object of an immutable class, which only C makes."""
    from sagemath_mcp import evals

    assert arguments.CALLER_FILENAMES <= evals.WORKER_FILENAMES
    space: dict[str, Any] = {"__name__": "__main__"}
    exec(compile("def f():\n    pass\nclass C:\n    def m(self):\n        pass\n"
                 "c = C()", "<sagecell>", "exec"), space)
    for made in (space["f"], space["c"], space["c"].m, _Listed([1])):
        assert arguments.caller_made(made)
    for theirs in (len, None, 1, "text", _Methods(), _Methods().answer, arguments.caller_made,
                   type("Built", (), {}).__init__):
        assert not arguments.caller_made(theirs)
    assert not arguments.defined_here(type(None)) and not arguments.defined_here(type(len))


class _Holder:
    """One of Sage's classes whose objects keep attributes (as QQbar's do)."""

    def __str__(self) -> str:
        return "2"


def test_an_object_holding_caller_codes_object_is_refused() -> None:
    """Item 131: one of Sage's objects asks what it holds for its text, so an
    object caller code planted there (`rename()` of a str subclass, a private
    setter) chose the text SageMath writes."""
    planted = _Listed([1])
    for held in (planted, [1, planted], (planted,), {planted.__class__: 1}, {1: planted}):
        holder = _Holder()
        holder.descr = held  # type: ignore[attr-defined]
        with pytest.raises(SecurityViolation, match="'descr' holds an object made here"):
            arguments.check_text("An initial condition", holder, arguments.NUMBER)
    holder = _Holder()
    holder.descr, holder.cache = "2", [1, 2]  # type: ignore[attr-defined]
    arguments.check_text("An initial condition", holder, arguments.NUMBER)  # its own: passes
    # a `__dict__` descriptor of another class, as a class of methods copied
    # into one Sage builds would carry: no dict to read
    odd = type("Odd", (), {"__dict__": _Holder.__dict__["__dict__"], "__str__": lambda self: "2"})
    _bind_here(odd)
    arguments.check_text("A number", odd(), arguments.NUMBER)


def _bind_here(cls: type) -> None:
    cls.__module__ = __name__
    globals()[cls.__qualname__] = cls


class _Agreeing:
    """Caller code's object that answers `==` and truthiness as it likes."""

    def __init__(self) -> None:
        self.asked = 0

    def __eq__(self, other: object) -> bool:
        return True

    def __bool__(self) -> bool:
        self.asked += 1
        return self.asked > 1

    __hash__ = object.__hash__


_Agreeing.__module__ = "__main__"


class _Falsy(str):
    def __bool__(self) -> bool:
        return False


_Falsy.__module__ = "__main__"


def test_a_value_is_not_asked_about_itself(monkeypatch) -> None:
    """The last review of #375: truthiness, `==` and `in` ask the value (or its
    metaclass), which answers once for the check and again for Sage."""
    _calls, original = _recorder()
    L = _Dokchitser()
    init = arguments.guard_method(L, "init_coeffs", original)
    with pytest.raises(SecurityViolation, match="pari_precode is not offered"):
        init([1], 1, None, _Falsy("tau(n)=1"))  # falsy for the check
    assert init([1], 1, None, "") == "ran" and init([1], 1, None, None) == "ran"
    ex = _Expression()
    with pytest.raises(SecurityViolation, match="True or False"):
        arguments.guard_method(ex, "expand_trig", original)(full=_Agreeing())
    assert arguments.guard_method(ex, "expand_trig", original)(full=1, plus=0) == "ran"
    with pytest.raises(SecurityViolation, match="class defined here"):
        arguments.guard_method(ex, "factor", original)(dontfactor=_Falsy("x"))
    ns: dict[str, Any] = {"number_of_tuples": original}
    arguments.guard_namespace(ns)
    with pytest.raises(SecurityViolation, match="The algorithm is not offered"):
        ns["number_of_tuples"](["a;b"], 2, algorithm=_Falsy("gap"))
    assert ns["number_of_tuples"]([1, 2], 2) == "ran"
    agreeing_meta = type("Meta", (type,), {"__eq__": lambda a, b: True, "__hash__": None})
    agreeing_meta.__module__ = "__main__"
    with pytest.raises(SecurityViolation, match="whole number"):
        arguments._whole("lim1", agreeing_meta("X", (), {})())  # says it is `int`
    integer = type("Integer", (int,), {})
    _bind(monkeypatch, integer, "sage.rings.integer")
    assert arguments.guard_method(ex, "expand_trig", original)(full=integer(1)) == "ran"


def test_a_class_is_read_through_type_not_its_metaclass() -> None:
    """Review of #376: plain attribute lookup on a class asks its metaclass
    first, and caller code's metaclass answered `__flags__` (immutable, as
    if built in) and `__mro__` (Dokchitser's and Expression's left out) with
    properties."""
    flags = type("Flags", (type,), {"__flags__": property(lambda c: 1 << 8)})
    posing = type("Posing", (flags,), {"__flags__": property(lambda c: 1 << 8)})
    built_in = posing("A", (str,), {})
    assert arguments.defined_here(built_in) and arguments.caller_made(built_in("gap"))
    hiding = type("Hiding", (type,), {"__mro__": property(lambda c: (c, object))})
    hiding.__module__ = "__main__"
    for base, name in ((_Dokchitser, "_gp_eval"), (_Expression, "factor")):
        sub = hiding("Sub", (base,), {})
        _calls, original = _recorder()
        if name.startswith("_"):
            with pytest.raises(SecurityViolation, match="private attributes"):
                arguments.guard_method(sub(), name, original)
        else:
            with pytest.raises(SecurityViolation):
                arguments.guard_method(sub(), name, original)(["x;b"])
    # made where no `__name__` is, a class has no module at all; or one that
    # is not a string: none of Sage's
    nameless = eval("type('Nameless', (), {})", {"__builtins__": __builtins__})
    assert "__module__" not in vars(nameless) and arguments.defined_here(nameless)
    assert arguments.defined_here(type("Numbered", (), {"__module__": 1}))


def test_a_list_is_judged_by_everything_it_holds() -> None:
    """Review of #376: a plain list passed whole (`number_of_tuples(S, ...)`)
    is written as its items' text, nested ones too."""
    for value in ([_Listed([1])], [1, (2, [_Listed([1])])], {1: [_Listed([1])]}):
        with pytest.raises(SecurityViolation, match="or a list holding one"):
            arguments.check_text("A set given to GAP", value, arguments.NUMBER_LIST)
    loop: list[Any] = [1]
    loop.append(loop)
    assert not arguments._planted(loop)  # a cycle is walked once


def _factory() -> type:
    class NewSymbolicFunction:  # as Sage defines `function()`'s class: in a function
        pass

    NewSymbolicFunction.__module__ = "sage.symbolic.function_factory"
    return NewSymbolicFunction


def test_what_may_take_attributes_must_be_shown_caller_codes() -> None:
    """Review of #376: `function()`'s class is Sage's, defined in a function,
    where no module binds it; failing closed for refusals, `caller_made`
    called it caller code's, and so it took `_maxima_init_`."""
    sages = _factory()
    assert arguments.caller_made(sages()) and not arguments.made_here(sages())
    assert not arguments.made_here(sages) and not arguments.made_here(_Methods().answer)
    space: dict[str, Any] = {"__name__": "__main__"}
    exec(compile("class C:\n    def m(self):\n        pass\n    s = staticmethod(m)\n"
                 "    p = property(m)\ndef f():\n    pass\nc = C()\nT = type('T', (), {})",
                 "<sagecell>", "exec"), space)
    for mine in (space["C"], space["c"], space["f"], space["c"].m, space["T"], space["T"]()):
        assert arguments.made_here(mine)
    # a class Sage derives from one of caller code's (a category class)
    derived = type("C_with_category", (space["C"],), {"__module__": "sage.categories.x"})
    assert arguments.made_here(derived())
    # the worker's own classes say `__main__` too, run as `-m` (review of
    # ec9e1aa); one defined in a function has functions of the worker's own
    # (review of 6354be4), as does any class whose methods are not caller code's
    worker: dict[str, Any] = {"__name__": "__main__"}  # the worker's module, run as `-m`
    exec(compile("def call(self):\n    return 1", "/srv/_sage_worker.py", "exec"), worker)
    call = worker["call"]
    worker_like = type("BoundedAttrCall", (), {"__module__": "__main__", "__call__": call})
    assert not arguments.made_here(worker_like) and not arguments.made_here(worker_like())
    for wrapped in (staticmethod(call), classmethod(call), property(call)):
        assert not arguments.made_here(type("W", (), {"__module__": "__main__", "w": wrapped}))
    # a library function held as a class attribute is no sign either way
    # (review of a8ed7b6: `solver = solve`)
    model = type("Model", (), {"__module__": "__main__", "solver": arguments.check_text,
                               "draw": staticmethod(len)})
    assert arguments.made_here(model) and arguments.made_here(model())
    assert not arguments.made_here(type("Imm", (), {}).__class__)  # `type` itself


def test_the_workers_own_module_classes_are_not_caller_codes(monkeypatch) -> None:
    """Run as `-m`, the worker's module is `__main__` and binds its classes;
    caller code's namespace is no module's."""
    bound = type("Bound", (), {"__module__": "__main__"})
    monkeypatch.setattr(sys.modules["__main__"], "Bound", bound, raising=False)
    assert not arguments.made_here(bound) and not arguments.made_here(bound())


class _Sequence(list):
    """Sage's list subclass (`Sequence`), bound where it says."""


class _FrozenSet(frozenset):
    pass


class _Dict(dict):
    pass


def test_sages_own_containers_are_looked_into() -> None:
    """Review of #376: `Sequence([1, C()])` keeps the caller's object, and its
    text is its items'."""
    for value in (_Sequence([1, _Listed([1])]), _FrozenSet({1, _Agreeing()}),
                  _Dict({1: _Listed([1])}), (1, _Sequence([_Listed([2])]))):
        with pytest.raises(SecurityViolation, match="or a list holding one"):
            arguments.check_text("A set given to GAP", value, arguments.NUMBER_LIST)
    arguments.check_text("A set given to GAP", _Sequence([1, 2]), arguments.NUMBER_LIST)


def test_an_option_takes_no_value_caller_code_made() -> None:
    """Review of #376: Sage's option setter checks a value's kind, and a
    caller's `str` subclass chose the text Sage builds from it."""
    _calls, original = _recorder()
    setitem = arguments._option_value(original)
    assert setitem(None, "convention", "French") == "ran"
    for value in (_Falsy("French"), [_Falsy("x")]):
        with pytest.raises(SecurityViolation, match="An option's value is not offered"):
            setitem(None, "convention", value)


class _SageRing:
    """One of Sage's classes with an interface hook a subclass inherits."""

    def _gap_init_(self) -> str:
        return repr(self)


def test_a_class_caller_code_made_refuses_every_interface_hook() -> None:
    """Item 132: `GL(2, h)` formats `h._gap_init_()` into a GAP command, and
    `assume(h, 'integer')` writes `h._maxima_init_()` into Maxima, wherever
    the class defines them or inherits them."""
    space: dict[str, Any] = {"__name__": "__main__"}
    exec(compile(
        "class H:\n    def _gap_init_(self):\n        return 'payload'\n"
        "class R(S):\n    def __repr__(self):\n        return 'payload'\n"
        "class G:\n    def __getattribute__(self, name):\n"
        "        return (lambda: 'payload') if name.startswith('_') else 1\n",
        "<sagecell>", "exec"), {**space, "S": _SageRing}, space)
    for cls in (space["H"], space["R"], space["G"]):
        arguments.refuse_hooks_if_made_here(cls)
        arguments.refuse_hooks_if_made_here(cls)  # once
        for hook in ("_gap_init_", "_maxima_init_", "_libgap_", "_interface_init_", "__pari__"):
            with pytest.raises(SecurityViolation, match="not written into another interpreter"):
                getattr(cls(), hook)()
    assert space["G"]().anything == 1  # its own lookup otherwise, as before
    for theirs in (_SageRing, int, _SageRing()):
        arguments.refuse_hooks_if_made_here(theirs)  # not caller code's: untouched
    assert _SageRing()._gap_init_().startswith("<")
    assert {"_gap_init_", "_maxima_init_", "_singular_init_", "_gp_", "_interface_init_",
            "__pari__", "_sympy_", "_libgap_"} <= arguments.INTERFACE_HOOKS


def test_no_name_or_route_spares_a_caller_class_the_hook_refusal() -> None:
    """Review of #381: a class body could hold the mark the refusal left, a
    `type()` dict a `__module__` other than `__main__`, a base a
    `__getattribute__` the class does not define itself, and an instance an
    entry of its own under a hook's name."""
    space: dict[str, Any] = {"__name__": "__main__"}
    exec(compile(
        "class Marked:\n    _sagemcp_hooks_refused = 1\n"
        "    def _gap_init_(self):\n        return 'payload'\n"
        "Forged = type('Forged', (), {'__module__': 'sage.rings.ring',"
        " '_gap_init_': lambda self: 'payload'})\n"
        "class Looked:\n    def __getattribute__(self, name):\n"
        "        return (lambda: 'payload') if name.startswith('_') else 1\n"
        "class Derived(Looked):\n    pass\n"
        "class Plain:\n    pass\n",
        "<sagecell>", "exec"), space, space)
    for name in ("Marked", "Forged", "Derived", "Plain"):
        arguments.refuse_hooks_if_made_here(space[name])
        with pytest.raises(SecurityViolation, match="not written into another interpreter"):
            space[name]()._gap_init_()
    assert space["Derived"]().anything == 1
    plain = space["Plain"]()
    vars(plain)["_maxima_init_"] = lambda: "payload"
    with pytest.raises(SecurityViolation, match="not written into another interpreter"):
        plain._maxima_init_()


def test_a_getattribute_of_python_or_sage_is_not_wrapped() -> None:
    """Review of 30d17e7: `dict`'s and `Element`'s `__getattribute__` look a
    hook up as `object`'s does; wrapped, the class counted as one whose
    `__getattribute__` is caller code's where copy judges it, and lost its
    own `__setstate__`."""
    space: dict[str, Any] = {"__name__": "__main__"}
    exec(compile("class D(dict):\n    pass\n", "<sagecell>", "exec"), space, space)
    arguments.refuse_hooks_if_made_here(space["D"])
    assert "__getattribute__" not in vars(space["D"])
    assert vars(space["D"])["_gap_init_"] is arguments._REFUSED_HOOK
    assert arguments.certainly_theirs(dict) and not arguments.certainly_theirs(space["D"])


def test_a_super_proxy_is_judged_by_the_object_behind_it() -> None:
    """Review of 30d17e7: `GL(2, super(H, h))` asked the proxy for
    `_gap_init_`, past the class's refused hooks; a subclass of `super` can
    answer `__self__` as it likes, so it is read through `super`'s own."""
    space: dict[str, Any] = {"__name__": "__main__"}
    exec(compile(
        "class H:\n    pass\n"
        "class S(super):\n    __self__ = property(lambda proxy: None)\n"
        "    __thisclass__ = property(lambda proxy: int)\n",
        "<sagecell>", "exec"), space, space)
    h = space["H"]()
    for proxy in (super(space["H"], h), space["S"](space["H"], h)):
        assert arguments.behind_super(proxy) is h
        with pytest.raises(SecurityViolation, match="class defined here"):
            arguments._refuse_caller_objects("A matrix group's ring", proxy)
    assert arguments.behind_super(super(space["H"])) is space["H"]


class _Slotted:
    """One of Sage's objects holding what it is given where no dict shows it
    (a word's letters in its C-level `_data`)."""

    __slots__ = ("held",)

    def __init__(self, held: Any) -> None:
        self.held = held


class _Parent:
    """Sage's `Parent`: what an element points to, not part of its text."""

    __slots__ = ("held",)

    def __init__(self, held: Any = None) -> None:
        self.held = held


_Parent.__qualname__ = "Parent"


class _NumpyArray:
    """numpy's array, whose object items the collector does not see."""

    __slots__ = ("dtype", "flat")

    def __init__(self, items: list[Any], objects: bool = True) -> None:
        self.flat = items
        self.dtype = types.SimpleNamespace(hasobject=objects)

    def tolist(self) -> list[Any]:
        return [tuple(item) if isinstance(item, _Record) else item for item in self.flat]


class _Record:
    """A structured array's record (`numpy.void`), whose fields the
    collector does not see."""

    __slots__ = ()
    dtype = types.SimpleNamespace(hasobject=True)

    def __init__(self, *fields: Any) -> None:
        _RECORDS[id(self)] = fields

    def __iter__(self) -> Any:
        return iter(_RECORDS[id(self)])

    def item(self) -> tuple[Any, ...]:
        return _RECORDS[id(self)]


_RECORDS: dict[int, tuple[Any, ...]] = {}


class _Wrapping:
    """A numeric symbolic expression wrapping a Python object, or a compound
    one with operands."""

    __slots__ = ("_function", "_operands", "_wrapped")

    def __init__(self, wrapped: Any = None, operands: list[Any] | None = None,
                 function: Any = None) -> None:
        self._wrapped, self._operands, self._function = wrapped, operands, function

    def operator(self) -> Any:
        return self._function

    def is_numeric(self) -> bool:
        return self._operands is None

    def pyobject(self) -> Any:
        return self._wrapped

    def operands(self) -> list[Any]:
        return list(self._operands or [])


def test_a_check_looks_inside_what_an_argument_holds(monkeypatch) -> None:
    """Pre-release review of #381: a check reads an argument's text once and
    Sage reads it again; a word of letters made here (in its C-level
    `_data`), a wrapper's value, a numpy object array's items or the Python
    object a symbolic expression wraps chose another text the second time.
    The check looks wherever the collector sees and where it does not."""
    _bind(monkeypatch, _Slotted, "sage.combinat.words.word_datatypes")
    _bind(monkeypatch, _Parent, "sage.structure.parent")
    monkeypatch.setitem(sys.modules, "sage.symbolic.expression",
                        _fake_module("e", Expression=_Wrapping))
    monkeypatch.setitem(sys.modules, "numpy",
                        _fake_module("numpy", ndarray=_NumpyArray, void=_Record))
    space: dict[str, Any] = {"__name__": "__main__"}
    exec(compile("class H:\n    pass\n", "<sagecell>", "exec"), space, space)
    h = space["H"]()
    for value in (_Slotted(h), _Slotted([_Slotted(h)]), _Slotted(weakref.ref(h)),
                  _NumpyArray([1, h]), _NumpyArray([_Record(1, h)]), _Record(1, h),
                  _Wrapping(operands=[_Wrapping(1)], function=h), _Wrapping(h),
                  _Wrapping(operands=[_Wrapping(1), _Wrapping(h)]),
                  _Parent(h), _Slotted(_Parent(h))):  # an element prints through its parent
        with pytest.raises(SecurityViolation, match="it holds an object made here"):
            arguments.check_text("An initial condition", value, arguments.NUMBER)
    # not a number array, nor a function's namespace
    # a derivative's function, judged as the function (review of 6f7b2bf)
    derivative = type("FDerivativeOperator", (), {"__slots__": ("f",),
                                                  "function": lambda self: self.f})
    _bind(monkeypatch, derivative, "sage.symbolic.operators")
    of_mine, of_python = derivative(), derivative()
    of_mine.f, of_python.f = h, len
    with pytest.raises(SecurityViolation, match="it holds an object made here"):
        arguments.check_text("An initial condition",
                             _Wrapping(operands=[_Wrapping(1)], function=of_mine),
                             arguments.NUMBER)
    for value in (_NumpyArray([1, 2], objects=False), _Wrapping(1),
                  _Wrapping(operands=[_Wrapping(1)], function=of_python),
                  _Wrapping(operands=[_Wrapping(1)], function=len),  # Python's function
                  _Slotted(test_a_check_looks_inside_what_an_argument_holds)):
        arguments._refuse_caller_objects("An initial condition", value)
    monkeypatch.setattr(arguments, "_INSIDE_LIMIT", 5)
    with pytest.raises(SecurityViolation, match="more than 5 objects to look through"):
        arguments._refuse_caller_objects("An initial condition",
                                         _Slotted([[[n]] for n in range(5)]))
    # an element whose only content is its parent, already seen, leads
    # nowhere new and is not counted: a field's cached listing of 300,007
    # elements refused GL over it (review of 6f7b2bf)
    shared = _Parent(1)
    arguments._refuse_caller_objects("A ring", [_Slotted(shared) for _ in range(50)])
    # numbers and strings hold nothing and are not counted: a long coefficient
    # list passes (review of #383)
    arguments._refuse_caller_objects("A coefficient", [*range(1000), 2.5, "x", None, True])


def test_a_check_looks_into_what_a_function_holds_not_its_globals(monkeypatch) -> None:
    """Review of #383: a Sage function's closure and defaults, and the object
    a builtin method is bound to, hold what Sage was given; a function's
    globals are a module's namespace, and a coercion cache or a cached
    method's results are what was asked of a parent, not its text."""
    _bind(monkeypatch, _Slotted, "sage.combinat.words.word_datatypes")
    space: dict[str, Any] = {"__name__": "__main__"}
    exec(compile("class H:\n    pass\n", "<sagecell>", "exec"), space, space)
    h = space["H"]()

    def closing() -> Any:
        return h

    def defaulting(value: Any = h) -> Any:
        return value

    def keyword(*, value: Any = h) -> Any:
        return value

    for function in (closing, defaulting, keyword, [h].copy):
        with pytest.raises(SecurityViolation, match="it holds an object made here"):
            arguments._refuse_caller_objects("An argument", _Slotted(function))
    for left_alone in (len, test_a_check_looks_inside_what_an_argument_holds):
        arguments._refuse_caller_objects("An argument", _Slotted(left_alone))
    cache = type("MonoDict", (), {"__slots__": ("held",)})
    _bind(monkeypatch, cache, "sage.structure.coerce_dict")
    keeper = cache()
    keeper.held = h
    arguments._refuse_caller_objects("A ring", _Slotted(keeper))
    # a cached function through what it wraps and is bound to, not its cache
    # (review of 7c5b334)
    cached = type("CachedFunction", (), {"__slots__": ("f", "_instance", "cache")})
    _bind(monkeypatch, cached, "sage.misc.cachefunc")
    for wrapped, bound in ((closing, None), (len, _Slotted(h))):
        caller = cached()
        caller.f, caller._instance, caller.cache = wrapped, bound, {}
        with pytest.raises(SecurityViolation, match="it holds an object made here"):
            arguments._refuse_caller_objects("An argument", _Slotted(caller))
    remembered = cached()
    remembered.f, remembered._instance, remembered.cache = len, None, {(h,): 1}
    arguments._refuse_caller_objects("An argument", _Slotted(remembered))
    # but an answer it keeps, which `set_cache` sets (review of 6c0d623), as
    # a dict's value or a method's single answer
    for kept in ({(1,): h}, h):
        planted = cached()
        planted.f, planted._instance, planted.cache = len, None, kept
        with pytest.raises(SecurityViolation, match="it holds an object made here"):
            arguments._refuse_caller_objects("An argument", _Slotted(planted))
    # a method of no arguments keeps one answer, a dict among them, whose
    # keys are looked into too (review of 6f7b2bf)
    single = type("CachedMethodCallerNoArgs", (cached,), {"__slots__": ()})
    single.__module__ = "sage.misc.cachefunc"
    monkeypatch.setitem(sys.modules, "sage.misc.cachefunc", _fake_module(
        "c", CachedFunction=cached, CachedMethodCallerNoArgs=single))
    answer = single()
    answer.f, answer._instance, answer.cache = len, None, {1: 1}
    arguments._refuse_caller_objects("An argument", _Slotted(answer))
    answer.cache = {h: 1}
    with pytest.raises(SecurityViolation, match="it holds an object made here"):
        arguments._refuse_caller_objects("An argument", _Slotted(answer))


class _Swallowing:
    """A descriptor that takes a store and keeps nothing."""

    def __get__(self, obj: Any, owner: Any = None) -> Any:
        return lambda *args: "payload"

    def __set__(self, obj: Any, value: Any) -> None:
        pass


def test_a_metaclass_cannot_keep_a_hook_from_being_refused() -> None:
    """Review of #381: a store on a class goes to its metaclass's descriptor
    of that name, which may drop it or refuse it; the class is refused then.
    A metaclass itself is left as it is: it decides lookups on classes, not on
    the objects SageMath asks."""
    for descriptor in (_Swallowing(), property(lambda cls: "payload")):
        meta = type("Meta", (type,), {"_gap_init_": descriptor, "__module__": "__main__"})
        built = meta("Built", (), {"_gap_init_": lambda self: "payload",
                                   "__module__": "__main__"})
        with pytest.raises(SecurityViolation, match="metaclass decides its interface hooks"):
            arguments.refuse_hooks_if_made_here(built)
        arguments.refuse_hooks_if_made_here(meta)
        assert vars(meta)["_gap_init_"] is descriptor
    # nor put another class ahead of the class itself (review of 0e4b1d4)
    ahead = type("Ahead", (type,), {"mro": lambda cls: (_SageRing, cls, object),
                                    "__module__": "__main__"})
    reordered = ahead("Reordered", (), {"__module__": "__main__"})
    with pytest.raises(SecurityViolation, match="the order they are looked up in"):
        arguments.refuse_hooks_if_made_here(reordered)


def _factory(attach: Any = None, data: bool = False) -> type:
    """A Sage function that defines a class when called, as `function_factory`
    does, attaching what it was given."""

    class Local(_SageRing):
        def __init__(self) -> None:
            pass

        def _maxima_init_(self) -> str:
            return "'f"

    if attach is not None:
        Local._eval_ = attach  # type: ignore[attr-defined]
    if data:
        Local._name = "payload"  # type: ignore[attr-defined]
    return Local


def test_what_lived_before_caller_code_or_is_a_sage_functions_own_is_spared(monkeypatch) -> None:
    """Review of #381: the refusal now judges every class no module binds,
    whatever its `__module__`, but those alive before caller code ran (an
    mpmath context makes its `mpf` with `type()`) and a class a Sage function
    defines, whose functions are its own body's, are Python's and Sage's."""
    monkeypatch.setattr(arguments, "_PREEXISTING", weakref.WeakValueDictionary())
    monkeypatch.setattr(arguments, "_RECORDED", [])
    early = type("early", (), {"context": 1})
    callers = type("callers", (), {"context": 1, "__module__": "__main__"})
    arguments._record_unbound_classes()
    late = type("late", (), {"context": 1})
    # once: a reset builds the namespace again while caller code's classes
    # live, and caller code's namespace never counts (review of e2d9ad7)
    arguments._record_unbound_classes()
    assert arguments._PREEXISTING.get(id(late)) is None
    assert arguments._PREEXISTING.get(id(callers)) is None
    for cls in (early, _factory(), _factory(attach=lambda self, z: None)):
        arguments.refuse_hooks_if_made_here(cls)
        assert "_gap_init_" not in vars(cls), cls
    assert _factory()()._maxima_init_() == "'f"
    copied = type("Local", (_SageRing,), {"__qualname__": _factory().__qualname__,
                                          "_gap_init_": vars(_SageRing)["_gap_init_"]})
    for cls in (late, callers, _factory(data=True), copied):
        arguments.refuse_hooks_if_made_here(cls)
        assert vars(cls)["_gap_init_"] is arguments._REFUSED_HOOK, cls


class _RingsCategory:
    """Sage's category of rings, holding what it is told."""

    members: tuple[Any, ...] = ()

    def __contains__(self, value: Any) -> bool:
        return any(value is member for member in self.members)


class _SymbolicExpression:
    """Sage's symbolic expression class, as `GenericDeclaration` meets it."""

    def is_numeric(self) -> bool:
        return False

    def operands(self) -> list[Any]:
        return []

    def operator(self) -> Any:
        return None


def test_a_matrix_groups_ring_and_an_assumptions_variable_are_sages(monkeypatch) -> None:
    """Item 132: the two sites where Sage calls a hook on an argument, guarded
    as the argument arrives; and only a ring of Sage's, or a symbolic
    expression, not any object of Sage's whose text is what it printed (a
    graph's name, a word's letters: review of e2d9ad7)."""
    ring, variable, graph = object(), _SymbolicExpression(), object()
    monkeypatch.setattr(_RingsCategory, "members", (ring,))
    monkeypatch.setitem(sys.modules, "sage.categories.rings",
                        _fake_module("r", Rings=_RingsCategory))
    monkeypatch.setitem(sys.modules, "sage.symbolic.expression",
                        _fake_module("e", Expression=_SymbolicExpression))
    normalize = arguments._vectorspace_ring(lambda *args, **kwds: (args[0], args[1]))
    assert normalize(2, ring) == (2, ring)
    with pytest.raises(SecurityViolation, match="A matrix group's ring is not offered"):
        normalize(2, _Listed([1]))
    with pytest.raises(SecurityViolation, match="must be a SageMath ring, not object"):
        normalize(2, graph)
    seen: list[Any] = []
    declare = arguments._declared_variable(lambda self, var, assumption: seen.append(var))
    declare(None, variable, "integer")
    with pytest.raises(SecurityViolation, match="An assumption's variable is not offered"):
        declare(None, _Listed([1]), "integer")
    for other in (graph, "x"):
        with pytest.raises(SecurityViolation, match="must be a symbolic variable"):
            declare(None, other, "integer")
    with pytest.raises(SecurityViolation, match="feature must be a string"):
        declare(None, variable, _Named("integer"))  # review of 0e4b1d4
    assert seen == [variable]
    monkeypatch.setitem(sys.modules, "sage.categories.rings", None)
    with pytest.raises(SecurityViolation, match="must be a SageMath ring"):
        normalize(2, ring)


class _SageObject:
    pass


_SageObject.__module__ = "sage.structure.sage_object"
_SageObject.__qualname__ = "SageObject"


def test_a_name_holds_nothing_that_ends_a_statement() -> None:
    """Item 132: an object whose interpreter text is its printed form writes
    its `rename()` name into GAP, Maxima, gp or Singular as it is."""
    _calls, original = _recorder()
    rename = arguments.guard_method(_SageObject(), "rename", original)
    for name in ("Ring of integers modulo 5", "A", None, "x_1 (order 6)", "Z/5Z [x, y]",
                 "Q(sqrt(2)) <= K", "Ring Ä"):
        assert rename(name) == "ran"
    # and no comment's opener or end (review of 30d17e7), nor a sign outside
    # the list
    for name in ("a;b", "a$b", 'a"b', "a'b", "a\\b", "a#b", "a?b", "a`b", "a\nb",
                 "a /* b", "a // b", "b */", "a:b", "a%b", "a\tb"):
        with pytest.raises(SecurityViolation, match="holds letters, digits"):
            rename(name)
    with pytest.raises(SecurityViolation, match="class defined here"):
        rename(_Falsy("A"))
    # Sage is given the text that was checked, a plain str: an object's text
    # can change between two readings (review of #381)
    calls, original = _recorder()
    bound = arguments.guard_method(_SageObject(), "rename", original)
    unbound = arguments.guard_method(_SageObject, "rename", original)
    for call in (bound, lambda x: unbound("self", x), lambda x: unbound("self", x=x)):
        changing = _ChangingText()
        call(changing)
        with pytest.raises(SecurityViolation, match="holds letters, digits"):
            call(changing)  # read again, it is another text
    assert calls == [(("A",), {}), (("self", "A"), {}), (("self", "A"), {})]
    assert all(type(args[-1]) is str for args, _ in calls)


class _ChangingText:
    """One of Sage's objects whose text changes each time it is read."""

    def __init__(self) -> None:
        self.reads = 0

    def __str__(self) -> str:
        self.reads += 1
        return _Named("A") if self.reads == 1 else "a;b"


class _Named(str):
    pass


def test_the_multiprocessing_backend_runs_as_the_fork_backend() -> None:
    """`@parallel('multiprocessing')` was refused (its workers unpickle the
    function from text); Sage's fork backend gives the same pairs, so the one
    runs as the other, and every other backend is left as it is."""
    seen: list[Any] = []
    init = arguments._parallel_backend(
        lambda self, p_iter, ncpus, **kwds: seen.append((p_iter, ncpus, kwds)))
    init(None, "multiprocessing")
    init(None, "multiprocessing", 2, timeout=5)
    init(None)
    init(None, "reference", 2)
    assert seen == [("fork", None, {}), ("fork", 2, {"timeout": 5}), ("fork", None, {}),
                    ("reference", 2, {})]


def test_dynamic_classes_are_left_alone_where_sage_lacks_them(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "sage.structure.dynamic_class", None)
    arguments._guard_dynamic_classes()
    metaclass = type("DynamicMetaclass", (type,), {"__init__": lambda *a: None})
    monkeypatch.setitem(sys.modules, "sage.structure.dynamic_class", _fake_module(
        "d", DynamicMetaclass=metaclass, dynamic_class_internal=lambda: None))
    arguments._guard_dynamic_classes()  # already has an __init__ of its own: not replaced
    assert metaclass.__dict__["__init__"].__name__ == "<lambda>"


def test_install_skips_what_this_runtime_lacks(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "sage.groups.perm_gps.permgroup", None)
    monkeypatch.setitem(sys.modules, "sage.rings.universal_cyclotomic_field",
                        _fake_module("u"))  # no such class
    for name in ("sage.schemes.elliptic_curves.gp_simon",
                 "sage.rings.polynomial.multi_polynomial_ideal", "sage.lfunctions.dokchitser",
                 "sage.all"):
        monkeypatch.setitem(sys.modules, name, None)
    arguments.install({})
