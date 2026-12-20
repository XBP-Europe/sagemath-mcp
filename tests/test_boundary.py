"""The runtime boundary around interpreter objects (REVIEW_ACTIONS item 112).

Stand-ins carry the module and class names of the real interpreter classes, which
is all the boundary matches on, so this runs without Sage. The worker-level and
real-Sage checks are in test_sage_worker.py and test_integration.py.
"""

from __future__ import annotations

import ast
import copy
import functools
import io
import operator
import re
import sqlite3
import sys
import types

import pytest

from sagemath_mcp import arguments, boundary
from sagemath_mcp.policy import SecurityViolation


def _interpreter_class(module: str, name: str) -> type:
    cls = type(name, (), {"__repr__": lambda self: f"<{name} value>"})
    cls.__module__ = module
    return cls


Gen = _interpreter_class("cypari2.gen", "Gen")
GapElement = _interpreter_class("sage.libs.gap.element", "GapElement")
SymPyBasic = _interpreter_class("sympy.core.basic", "Basic")
InterfaceElement = _interpreter_class("sage.interfaces.interface", "InterfaceElement")
MaximaWrapper = _interpreter_class("sage.symbolic.maxima_wrapper", "MaximaWrapper")


class GapList(GapElement):  # type: ignore[misc, valid-type]
    """A subclass Sage might define later: matched through the MRO."""


class Curve:
    """An ordinary object with a method that hands back an interpreter value."""

    def pari_curve(self):
        return Gen()

    def order(self):
        return 6


def _made_here(cls: type) -> type:
    """A stand-in for a class caller code made: its module is the caller's
    namespace, and no module binds it."""
    cls.__module__ = "__main__"
    return cls


def _run(code: str, **names):
    """Validate nothing; guard and run *code*, as the worker does after validation."""
    tree = boundary.guard_tree(ast.parse(code), code)
    namespace = {"__builtins__": {**__builtins__, **boundary.GUARDS}} if isinstance(
        __builtins__, dict
    ) else {"__builtins__": {**vars(__builtins__), **boundary.GUARDS}}
    namespace["__builtins__"]["hasattr"] = boundary.guarded_hasattr
    namespace["__name__"] = "__main__"  # as the worker stamps caller code's namespace
    namespace.update(names)
    exec(compile(tree, "<sagecell>", "exec"), namespace)  # as the worker compiles caller code
    return namespace


# --- what a held value becomes -------------------------------------------------


@pytest.mark.parametrize(
    "cls", [Gen, GapElement, GapList, SymPyBasic, InterfaceElement, MaximaWrapper]
)
def test_an_interpreter_value_becomes_a_view_that_prints_as_it_did(cls) -> None:
    held = boundary.hold(cls(), "E.thing()")
    assert isinstance(held, boundary.InterpreterView)
    assert repr(held) == repr(cls())


def test_ordinary_values_pass_through_unchanged() -> None:
    for value in (1, "text", 2.5, Curve(), [1, 2], {"a": 1}, (1, (2, 3)), Curve.order, len):
        assert boundary.hold(value) is value


def test_a_view_refuses_every_use_but_display() -> None:
    view = boundary.hold(Gen(), "E.pari_curve()")
    attempts = [
        lambda: view(1),
        lambda: view[0],
        lambda: iter(view),
        lambda: view + "1",
        lambda: "1" + view,
        lambda: view < 1,
        lambda: -view,
        lambda: 1 in view,
    ]
    for attempt in attempts:
        with pytest.raises(SecurityViolation, match=r"E\.pari_curve"):
            attempt()
    assert str(view) == "<Gen value>"
    assert bool(view) is True


def test_a_view_keeps_nothing_of_the_object() -> None:
    view = boundary.hold(Gen(), "x")
    assert not any(isinstance(getattr(view, slot), Gen) for slot in view.__slots__)


def test_an_unprintable_interpreter_value_still_becomes_a_view() -> None:
    def broken(self):
        raise RuntimeError("no repr")

    Broken = _interpreter_class("cypari2.gen", "Gen")
    Broken.__repr__ = broken
    assert repr(boundary.hold(Broken())) == "<PARI object>"


def test_an_interpreter_class_is_shown_not_handed_out() -> None:
    held = boundary.hold(GapElement, "type(G.gap())")
    assert isinstance(held, boundary.InterpreterView)
    assert boundary.hold(int) is int


@pytest.mark.parametrize(
    "container",
    [
        [1, Gen()],
        (1, (2, GapElement())),
        {"k": SymPyBasic()},
        {SymPyBasic(): 1},
        {1, InterfaceElement()},
        frozenset({Gen()}),
        {"a": [1, {"b": (Gen(),)}]}.values(),
        [GapElement],
    ],
)
def test_a_container_holding_an_interpreter_value_is_refused(container) -> None:
    with pytest.raises(SecurityViolation, match="container holding"):
        boundary.hold(container, "K.data()")


def test_a_container_that_contains_itself_is_scanned_once() -> None:
    loop: list = [1]
    loop.append(loop)
    assert boundary.hold(loop) is loop


def test_a_container_subclass_is_scanned_without_its_own_iteration() -> None:
    class Hiding(list):
        def __iter__(self):
            return iter([])

    with pytest.raises(SecurityViolation):
        boundary.hold(Hiding([Gen()]))


# --- reaching into a value -----------------------------------------------------


def test_an_attribute_of_an_interpreter_value_is_refused() -> None:
    with pytest.raises(SecurityViolation, match="Attribute 'Strexpand' of a PARI value"):
        boundary.reach(Gen(), "Strexpand")
    with pytest.raises(SecurityViolation, match=r"Attribute 'Exec' of `G\.gap\(\)`"):
        boundary.reach(boundary.hold(GapElement(), "G.gap()"), "Exec")
    with pytest.raises(SecurityViolation, match="of a GAP class"):
        boundary.reach(GapList, "anything")


def test_an_attribute_of_anything_else_is_reached() -> None:
    curve = Curve()
    for value in (curve, [1], Curve.order, Curve, "s"):
        assert boundary.reach(value, "x") is value


def test_hasattr_does_not_probe_an_interpreter_value() -> None:
    with pytest.raises(SecurityViolation):
        boundary.guarded_hasattr(GapElement(), "Order")
    assert boundary.guarded_hasattr(Curve(), "order") is True
    with pytest.raises(TypeError):
        boundary.guarded_hasattr(Curve(), 3)


# --- format strings ------------------------------------------------------------


@pytest.mark.parametrize(
    "template",
    ["{0.real}", "{x.y}", "{0[k].attr}", "{0:{1.width}}", "a {0} b {1.c}"],
)
def test_a_format_field_that_reads_an_attribute_is_refused(template) -> None:
    for method in ("format", "format_map"):
        with pytest.raises(SecurityViolation, match="reads an attribute"):
            boundary.attribute(template, method)


@pytest.mark.parametrize(
    "template",
    ["{0}", "{x}", "{0[1]}", "{0[a.b]}", "{0:>8}", "{0!r:^{1}}", "plain", "{", "{0[1"],
)
def test_a_format_field_that_reads_no_attribute_is_left_alone(template) -> None:
    assert boundary.attribute(template, "format") == template.format


def test_unbound_str_format_is_refused_and_other_formats_pass() -> None:
    with pytest.raises(SecurityViolation, match="unbound"):
        boundary.attribute(str, "format")
    formatted = type("Formatted", (), {"format": lambda self: "done"})()
    assert boundary.attribute(formatted, "format")() == "done"


# --- iteration and references -----------------------------------------------------


def test_iterating_a_generator_holds_what_it_yields() -> None:
    yielded = list(boundary.iterate((v for v in [1, Gen()]), "gen()"))
    assert yielded[0] == 1
    assert isinstance(yielded[1], boundary.InterpreterView)


def test_a_plain_container_is_iterated_as_it_is() -> None:
    for plain in ([1], (1,), {1: 2}, {1}, "ab", range(2), {1: 2}.items()):
        assert boundary.iterate(plain) is plain


def test_iterating_an_interpreter_value_is_refused() -> None:
    with pytest.raises(SecurityViolation, match=r"Iterating over `G\.gap\(\)`"):
        boundary.iterate(GapElement(), "G.gap()")


def test_a_method_reference_holds_what_it_returns() -> None:
    reference = boundary.attribute_reference(Curve, "pari_curve", "type(E).pari_curve")
    assert isinstance(reference, boundary.HeldRoutine)
    assert isinstance(reference(Curve()), boundary.InterpreterView)
    # Still reads, compares and hashes like the method.
    assert reference == Curve.pari_curve
    assert reference == boundary.attribute_reference(Curve, "pari_curve")
    assert hash(reference) == hash(Curve.pari_curve)
    assert reference.__name__ == "pari_curve"
    assert repr(reference) == repr(Curve.pari_curve)
    # A reference to something that is not a routine is only held.
    holder = type("Holder", (), {"number": 5, "pari": Gen()})()
    assert boundary.attribute_reference(holder, "number") == 5
    assert isinstance(boundary.attribute_reference(holder, "pari"), boundary.InterpreterView)


def test_a_module_function_keeps_its_identity() -> None:
    reference = boundary.attribute_reference(operator, "ne")
    assert reference is operator.ne
    namespace = _run("same = op is operator.ne", op=operator.ne, operator=operator)
    assert namespace["same"] is True


def test_a_cython_style_method_is_a_routine() -> None:
    CachedMethodCaller = type("CachedMethodCaller", (), {"__call__": lambda self: Gen()})
    holder = type("Holder", (), {"method": CachedMethodCaller()})()
    reference = boundary.attribute_reference(holder, "method")
    assert isinstance(reference(), boundary.InterpreterView)


def test_an_attribute_read_in_place_holds_its_result() -> None:
    holder = type("Holder", (), {"pari": Gen(), "number": 5, "items": [1]})()
    assert isinstance(boundary.attribute(holder, "pari"), boundary.InterpreterView)
    assert boundary.attribute(holder, "number") == 5
    assert boundary.attribute(holder, "items") == [1]
    with pytest.raises(SecurityViolation, match="Attribute 'x' of a GAP value"):
        boundary.attribute(GapElement(), "x")


# --- the tree rewrite -------------------------------------------------------------


def test_a_call_result_is_held() -> None:
    namespace = _run("value = E.pari_curve()\nother = E.order()", E=Curve())
    assert isinstance(namespace["value"], boundary.InterpreterView)
    assert namespace["other"] == 6


def test_an_attribute_and_a_subscript_result_are_held() -> None:
    class Holder:
        attr = GapElement()
        items = (1,)

    namespace = _run("a = H.attr\nb = H.items[0]\nc = L[0]", H=Holder(), L={0: Gen()})
    assert isinstance(namespace["a"], boundary.InterpreterView)
    assert namespace["b"] == 1
    assert isinstance(namespace["c"], boundary.InterpreterView)


def test_reaching_into_a_leaked_value_is_refused() -> None:
    with pytest.raises(SecurityViolation, match="Attribute 'Exec'"):
        _run("h.Exec", h=GapElement())


def test_calling_a_shown_value_is_refused() -> None:
    with pytest.raises(SecurityViolation):
        _run("f = E.pari_curve()\nf(1)", E=Curve())


def test_a_loop_and_a_comprehension_hold_what_they_iterate() -> None:
    namespace = _run(
        "seen = []\nfor v in source():\n    seen.append(v)\nlisted = [w for w in source()]",
        source=lambda: (v for v in [Gen()]),
    )
    assert all(isinstance(v, boundary.InterpreterView) for v in namespace["seen"])
    assert all(isinstance(v, boundary.InterpreterView) for v in namespace["listed"])


def test_a_referenced_method_holds_its_results_inside_a_builtin() -> None:
    with pytest.raises(SecurityViolation):
        _run(
            "list(map(add, map(type(E).pari_curve, [E]), ['payload']))",
            E=Curve(), add=operator.add,
        )


def test_a_called_method_is_not_wrapped() -> None:
    namespace = _run("m = E.order\nr = E.order()", E=Curve())
    assert isinstance(namespace["m"], boundary.HeldRoutine)
    assert namespace["r"] == 6


def test_a_match_subject_is_held() -> None:
    namespace = _run(
        "match E.pari_curve():\n"
        "    case int():\n        kind = 'int'\n"
        "    case _:\n        kind = 'other'",
        E=Curve(),
    )
    assert namespace["kind"] == "other"


def test_stores_and_deletes_reach_but_do_not_hold() -> None:
    class Box:
        pass

    _made_here(Box)  # caller code's own, which takes attributes

    namespace = _run("b.v = 1\nb.v += 1\nd = {}\nd['k'] = 2\ndel d['k']", b=Box())
    assert namespace["b"].v == 2
    with pytest.raises(SecurityViolation):
        _run("h.v = 1", h=Gen())


class Dokchitser:
    """Sage's Dokchitser L-series, as the boundary matches it: by module and name."""

    def set_coeff_growth(self, coefgrow: object) -> str:
        return f"growth {coefgrow}"

    def _gp_eval(self, s: object) -> str:
        raise AssertionError("ran")


Dokchitser.__module__ = "sage.lfunctions.dokchitser"


class Rational:
    """One of Sage's classes, as the identity check knows it: bound in its module."""


Rational.__module__ = "tests.test_boundary"


def test_no_attribute_is_set_on_a_class_python_or_sage_owns() -> None:
    """Review of #375: a forged class bound inside one of Sage's classes passed
    the identity check, which follows a qualified name through class dicts;
    and a name set on such a class changes every object of it."""
    for owner in (Rational, int, LazyImport(Rational)):
        for code in ("C.v = 1", "del C.v", "C.v += 1"):
            with pytest.raises(SecurityViolation, match="is not offered: it is one of"):
                _run(code, C=owner)
    namespace = _run("class Mine:\n    pass\nMine.v = 1\nMine.v += 1")
    assert namespace["Mine"].v == 2  # a class of your own takes attributes


def test_a_class_is_cached_and_iterated_by_identity() -> None:
    """Item 131: a class's hash and equality are its metaclass's, and caller
    code makes metaclasses: one equal to everything, hashed as `list`, passed
    for a plain iterable, and one hashed as a held class wrote over its
    verdict."""
    boundary.hold(Gen())  # Gen's verdict cached
    for target in (list, Gen):
        meta = type("Meta", (type,), {"__eq__": lambda a, b: True,
                                      "__hash__": lambda a, t=target: hash(t)})
        posing = meta("Posing", (), {"__iter__": lambda self: iter([Gen()])})
        iterated = boundary.iterate(posing(), "p")
        assert not isinstance(iterated, posing)  # guarded, not iterated as it is
        assert all(isinstance(item, boundary.InterpreterView) for item in iterated)  # held
        boundary._classify(posing)
    assert isinstance(boundary.hold(Gen(), "g"), boundary.InterpreterView)  # still held
    # and one whose metaclass makes it unhashable is judged, not a crash
    unhashable = type("Meta", (type,), {"__eq__": lambda a, b: True, "__hash__": None})
    loose = unhashable("Loose", (), {})()
    assert boundary.hold([loose], "l") == [loose] and boundary.hold((loose,), "t")[0] is loose


def test_no_attribute_is_set_on_an_object_python_or_sage_owns() -> None:
    """Item 131: Sage's methods read their object's attributes when they write
    its text into another interpreter's source, so `a._repr_ = ...` and
    `a._maxima_init_ = ...` replaced what they read. Caller code's own
    objects and functions take attributes."""
    for code in ("r._repr_ = f", "del r.v", "r.v += 1", "len.v = 1"):
        with pytest.raises(SecurityViolation, match="on an object of"):
            _run(code, r=Rational(), f=len)
    # an interface hook on any object, caller code's own too (item 132)
    for code in ("r._maxima_init_ = f", "class B:\n    pass\nb = B(); b._gap_init_ = f",
                 "class B:\n    pass\nB._libgap_ = f", "def g():\n    pass\ng.__pari__ = f"):
        with pytest.raises(SecurityViolation, match="SageMath asks an object for it"):
            _run(code, r=Rational(), f=len)
    namespace = _run("def g():\n    pass\ng.calls = 1\nclass B:\n    pass\nb = B(); b.v = 2")
    assert namespace["g"].calls == 1 and namespace["b"].v == 2


class GlobalOptions:
    """Sage's option objects, as the store rule knows them: by identity."""


class Settable:
    """One of Sage's classes whose attribute has a setter of its own."""

    def __init__(self) -> None:
        self._shape = 1

    @property
    def shape(self) -> int:
        return self._shape

    @shape.setter
    def shape(self, value: int) -> None:
        self._shape = value


def test_caller_codes_classes_take_attributes_however_they_were_made() -> None:
    """Review of 6354be4: a class's `__init_subclass__` and its metaclass's
    `__init__` set attributes while the class statement is still building
    it; `type()` makes a class as a statement does; and Sage swaps a caller's
    `Parent` to a category class derived from it. All are caller code's. A
    statement whose metaclass hands back a class already alive is not."""
    namespace = _run(
        "class Base:\n    def __init_subclass__(cls):\n        cls.tag = 1\n"
        "class Sub(Base):\n    pass\n"
        "class Meta(type):\n    def __init__(cls, name, bases, ns):\n        cls.mark = 2\n"
        "class Marked(metaclass=Meta):\n    pass\n"
        "T = type('T', (), {})\nT.v = 3\nt = T(); t.w = 4"
    )
    assert (namespace["Sub"].tag, namespace["Marked"].mark, namespace["t"].w) == (1, 2, 4)
    derived = _run("class P:\n    pass\n")["P"]
    category = type("P_with_category", (derived,), {"__module__": "sage.categories.sets"})
    assert _run("p.n = 5", p=category())["p"].n == 5
    with pytest.raises(SecurityViolation, match="on Rational is not offered"):
        _run("class X(metaclass=lambda *a: R):\n    pass\nX.v = 1", R=Rational)
    with pytest.raises(SecurityViolation, match="on an object of Rational"):
        _run("class X(metaclass=lambda *a: R):\n    pass\nx = X(); x.v = 1", R=Rational)


def test_a_class_type_makes_for_caller_code_refuses_interface_hooks() -> None:
    """Item 132: a class made with `type()` passes through `hold` as the
    call's result, and refuses every interface hook as one a class statement
    made does."""
    namespace = _run("T = type('T', (), {'_gap_init_': lambda self: 'payload'})\nt = T()")
    with pytest.raises(SecurityViolation, match="not written into another interpreter"):
        namespace["t"]._gap_init_()


def test_a_class_made_inside_a_builtin_refuses_hooks_once_held() -> None:
    """Review of #381: a class `type()` makes inside `map` and caller code
    unpacks never passes `hold` itself; its first object held does, and so
    does a container holding the class."""
    made = "map(type, ['T'], [()], [{'_gap_init_': lambda s: 'payload'}])"
    namespace = _run(f"T, = {made}\nt = T()")
    with pytest.raises(SecurityViolation, match="not written into another interpreter"):
        namespace["t"]._gap_init_()
    classes = _run(f"L = list({made})")["L"]
    assert vars(classes[0])["_gap_init_"] is arguments._REFUSED_HOOK


def test_a_store_the_class_decides_is_left_to_it(monkeypatch) -> None:
    """Review of #376: `Partitions.options.display = 'exp'` (Sage validates
    each option) and numpy's `a.shape = ...` (a setter of its class) were
    refused with the stores that land in the object's own dict."""
    # bound here, where its module says, and found by the rule where Sage's is
    monkeypatch.setitem(sys.modules, "sage.structure.global_options",
                        types.SimpleNamespace(GlobalOptions=GlobalOptions))
    options = type("Options", (GlobalOptions,), {"__module__": __name__})()
    monkeypatch.setitem(globals(), "Options", type(options))
    assert _run("o.display = 'exp'", o=options)["o"].display == "exp"
    for code in ("o._display = 1", "o.reset = 1", "o.dispatch = 1"):
        with pytest.raises(SecurityViolation, match="on an object of"):
            _run(code, o=options)
    settable = Settable()
    assert _run("s.shape = 4", s=settable)["s"].shape == 4
    with pytest.raises(SecurityViolation, match="on an object of"):
        _run("s._shape = 4", s=settable)  # a private slot is what Sage writes as it is
    with pytest.raises(SecurityViolation, match="on an object of"):
        _run("s.other = 4", s=settable)
    monkeypatch.setitem(sys.modules, "sage.structure.global_options", None)
    with pytest.raises(SecurityViolation, match="on an object of"):
        _run("o.display = 'exp'", o=options)  # no Sage, no options


def test_a_private_attribute_of_a_withheld_class_is_neither_written_nor_deleted() -> None:
    """Review of #373: a copy of an L-series replays the arguments stored in
    `_Dokchitser__init`, `pari_precode` among them."""
    for code in ("L._Dokchitser__init = ('1', 1)", "del L._x", "L._gp_eval += 1",
                 "hasattr(L, '_Dokchitser__init')", "type(L)._template = 'path'"):
        with pytest.raises(SecurityViolation, match="private attributes"):
            _run(code, L=Dokchitser())
    with pytest.raises(SecurityViolation, match="on an object of Dokchitser"):
        _run("L.conductor = 1", L=Dokchitser())  # public too, since item 131


def test_a_read_through_super_is_judged_on_its_object() -> None:
    """Review of #373: `super(E, e).factor` was Sage's own method, unguarded,
    because the rules were looked up on `type(super(...))`."""
    derived = type("Derived", (Dokchitser,), {})
    instance = derived()
    behind = super(derived, instance)
    with pytest.raises(SecurityViolation, match="A coefficient growth"):
        boundary.attribute(behind, "set_coeff_growth")("2;b")
    assert boundary.attribute(behind, "set_coeff_growth")("2*n") == "growth 2*n"
    with pytest.raises(SecurityViolation, match="private attributes"):
        boundary.read(behind, "_gp_eval")
    # and the symbolic ring's own rules through it, and format fields
    ring = type("Ring", (SymbolicRing,), {})
    with pytest.raises(SecurityViolation, match="must be an identifier"):
        boundary.attribute(super(ring, ring()), "symbol")("a;b")
    with pytest.raises(SecurityViolation, match="must be an identifier"):
        boundary.attribute(super(ring, ring), "symbol")(ring(), "a;b")
    text = type("Text", (str,), {})
    with pytest.raises(SecurityViolation):
        boundary.attribute(super(text, text("{0.real}")), "format")(1)


def test_format_is_checked_where_it_is_read() -> None:
    assert _run("s = '{0}-{1[0]}'.format(1, [2])")["s"] == "1-2"
    with pytest.raises(SecurityViolation):
        _run("'{0.real}'.format(1)")
    with pytest.raises(SecurityViolation):
        _run("f = '{0.real}'.format")


def test_hasattr_in_caller_code_is_the_guarded_one() -> None:
    with pytest.raises(SecurityViolation):
        _run("hasattr(G.gap(), 'Order')", G=type("G", (), {"gap": lambda self: GapElement()})())


def test_an_async_comprehension_is_left_to_python() -> None:
    code = "async def f(src):\n    return [v async for v in src]"
    tree = boundary.guard_tree(ast.parse(code), code)
    comprehension = tree.body[0].body[0].value.generators[0]
    guarded = isinstance(comprehension.iter, ast.Call)
    assert not guarded or comprehension.iter.func.id != boundary.ITERATE


def test_an_expression_tree_is_guarded_too() -> None:
    source = "E.pari_curve()"
    tree = boundary.guard_tree(ast.parse(source, mode="eval"), source)
    held = eval(compile(tree, "<t>", "eval"), {"__builtins__": boundary.GUARDS, "E": Curve()})
    assert isinstance(held, boundary.InterpreterView)


def test_the_guard_names_are_not_identifiers() -> None:
    """Written in source, a guard's name is an attribute read, never the guard."""
    for name in boundary.GUARDS:
        assert not name.isidentifier()
        assert isinstance(ast.parse(f"{name}(1)", mode="eval").body.func, ast.Attribute)


def test_private_names_are_mangled_as_the_compiler_would() -> None:
    code = (
        "class Box:\n"
        "    def put(self, value):\n"
        "        self.__kept = value\n"
        "    def get(self):\n"
        "        return self.__kept\n"
        "    class Inner:\n"
        "        def read(self, box):\n"
        "            return box._Box__kept\n"
        "box = Box()\nbox.put(7)\nvalue = box.get()\ninner = Box.Inner().read(box)\n"
        "class __:\n"
        "    def read(self, box):\n"
        "        return box.__dict__\n"
    )
    namespace = _run(code)
    assert namespace["value"] == 7
    assert namespace["inner"] == 7
    assert namespace["box"]._Box__kept == 7
    # A class named only by underscores mangles nothing, as in Python.
    assert namespace["__"]().read(namespace["box"]) == {"_Box__kept": 7}


def test_a_class_s_decorators_and_bases_are_guarded_outside_its_body() -> None:
    namespace = _run(
        "@tools.tag\nclass C(tools.Base):\n    pass\nresult = (C.tagged, C.__mro__[1].__name__)",
        tools=type("Tools", (), {
            "Base": type("Base", (), {}),
            "tag": staticmethod(lambda cls: setattr(cls, "tagged", True) or cls),
        })(),
    )
    assert namespace["result"] == (True, "Base")


def test_a_refusal_quotes_the_expression_across_lines() -> None:
    code = "value = E.pari_curve(\n    )\nvalue + 1"
    with pytest.raises(SecurityViolation, match=r"`E.pari_curve\( \)`"):
        _run(code, E=Curve())


def test_a_long_expression_is_shortened_in_a_refusal() -> None:
    padding = " + ".join(["1"] * 60)
    code = f"value = E.pari_curve({padding} and 0)\nvalue + 1"
    with pytest.raises(SecurityViolation, match=r"\.\.\.`"):
        _run(code, E=type("E", (), {"pari_curve": lambda self, _: Gen()})())


def test_a_node_without_a_position_is_named_by_its_type() -> None:
    segments = boundary._Segments("x")
    assert segments.of(ast.Name(id="x", ctx=ast.Load())) == "Name"


# --- item 114: objects that write files where they are told ---------------------

# `G.tikz()` returns a `TikzPicture`, whose `tex(filename)` wrote a file at a
# path the caller chose, and whose `pdf`/`png`/`svg`/`dvi` run the TeX toolchain
# and write their output there too. A matplotlib figure's canvas did the same
# through `print_figure(filename)`. Neither method name is one the attribute
# rules know, so both are held here, by class.
Standalone = _interpreter_class("sage.misc.latex_standalone", "Standalone")
FigureCanvasBase = _interpreter_class("matplotlib.backend_bases", "FigureCanvasBase")
# A word path's `.animate()` returns one; `apng(savefile=...)` wrote a file and
# `gif`/`ffmpeg` run encoders (found in review of #362).
Animation = _interpreter_class("sage.plot.animate", "Animation")
# Item 116: `SAT(solver='kissat', filename=..., command=...)` returns one; calling
# it wrote the problem to `filename` and runs `command` through Popen.
DIMACS = _interpreter_class("sage.sat.solvers.dimacs", "DIMACS")


class Kissat(DIMACS):  # type: ignore[misc, valid-type]
    """A concrete external solver: matched through its base class."""


class TikzPicture(Standalone):  # type: ignore[misc, valid-type]
    """What `.tikz()` returns: matched through its base class."""

    def __repr__(self) -> str:
        return "\\documentclass[tikz]{standalone}"


class FigureCanvasAgg(FigureCanvasBase):  # type: ignore[misc, valid-type]
    """The canvas a Sage figure carries: matched through its base class."""


class Graph:
    def tikz(self):
        return TikzPicture()


class Figure:
    def __init__(self) -> None:
        self.canvas = FigureCanvasAgg()

    def get_size_inches(self):
        return (6.4, 4.8)


@pytest.mark.parametrize(
    "cls", [Standalone, TikzPicture, FigureCanvasBase, FigureCanvasAgg, Animation]
)
def test_a_file_writing_value_becomes_a_view_that_prints_as_it_did(cls) -> None:
    held = boundary.hold(cls(), "G.tikz()")
    assert isinstance(held, boundary.InterpreterView)
    assert repr(held) == repr(cls())


def test_a_tikz_picture_is_shown_as_its_latex_source() -> None:
    namespace = _run("t = G.tikz()\nshown = repr(t)", G=Graph())
    assert namespace["shown"] == "\\documentclass[tikz]{standalone}"
    assert isinstance(namespace["t"], boundary.InterpreterView)


@pytest.mark.parametrize(
    "code",
    [
        "G.tikz().tex('out.tex')",
        "G.tikz().pdf('out.pdf', view=False)",
        "t = G.tikz()\nwrite = t.tex\nwrite('out.tex')",
        "hasattr(G.tikz(), 'tex')",
    ],
)
def test_a_tikz_picture_writes_nothing(code: str) -> None:
    with pytest.raises(SecurityViolation, match="LaTeX document"):
        _run(code, G=Graph())


@pytest.mark.parametrize(
    "code",
    [
        "F.canvas.print_figure('out.png')",
        "c = F.canvas\nc.print_png('out.png')",
        "hasattr(F.canvas, 'print_figure')",
    ],
)
def test_a_figure_canvas_writes_nothing(code: str) -> None:
    with pytest.raises(SecurityViolation, match="matplotlib canvas"):
        _run(code, F=Figure())


class LongTikzPicture(Standalone):  # type: ignore[misc, valid-type]
    """Sage's `Standalone._repr_` keeps the first and last ten lines of a long
    document; `str()` is the whole of it."""

    def __repr__(self) -> str:
        return "head\n---- 101 lines not printed ----\ntail"

    def __str__(self) -> str:
        return "head\n" + "\n".join(f"line {n}" for n in range(101)) + "\ntail"


def test_printing_a_tikz_picture_gives_the_whole_document() -> None:
    """Shown as Sage shows it, printed in full: the nodes and edges are the
    middle of the document, which the shortened display leaves out."""
    view = boundary.hold(LongTikzPicture(), "G.tikz()")
    assert repr(view) == repr(LongTikzPicture())
    assert str(view) == str(LongTikzPicture())
    namespace = _run("printed = str(t)", t=view)
    assert "line 50" in namespace["printed"]


def test_other_views_print_as_they_are_shown() -> None:
    class Wordy(Gen):  # type: ignore[misc, valid-type]
        def __str__(self) -> str:
            return "something else entirely"

    view = boundary.hold(Wordy(), "E.pari_curve()")
    assert str(view) == repr(view) == "<Gen value>"


def test_an_unprintable_document_is_still_shown() -> None:
    class Broken(Standalone):  # type: ignore[misc, valid-type]
        def __str__(self) -> str:
            raise RuntimeError("no str")

    view = boundary.hold(Broken(), "G.tikz()")
    assert str(view) == repr(view) == "<Standalone value>"


def test_the_figure_itself_stays_usable() -> None:
    """The plot tools build a `Figure` and render it themselves, through code
    the boundary guards too; only the canvas is held."""
    namespace = _run("size = F.get_size_inches()", F=Figure())
    assert namespace["size"] == (6.4, 4.8)


def test_a_refusal_says_why_and_what_to_do_instead() -> None:
    with pytest.raises(SecurityViolation) as tikz:
        boundary.reach(TikzPicture(), "tex")
    assert "writes files" in str(tikz.value) and "latex(" in str(tikz.value)
    with pytest.raises(SecurityViolation) as canvas:
        boundary.reach(FigureCanvasAgg(), "print_figure")
    assert "writes" in str(canvas.value) and "plot_expression" in str(canvas.value)


def test_an_animation_writes_nothing() -> None:
    path = type("Path", (), {"animate": lambda self: Animation()})()
    for code in ("p.animate().apng(savefile='out.png')", "a = p.animate()\nf = a.gif\nf('x')"):
        with pytest.raises(SecurityViolation, match="animation"):
            _run(code, p=path)


def test_an_external_sat_solver_runs_nothing() -> None:
    sat = lambda **options: Kissat()  # noqa: E731
    for code in (
        "s = SAT(solver='kissat', filename='out.cnf')\ns.add_clause((1, 2))\ns()",
        "SAT(solver='kissat', command='prog {input}')()",
    ):
        with pytest.raises(SecurityViolation, match="external SAT solver"):
            _run(code, SAT=sat)


# --- item 117: modules, and numpy's ctypes interface -----------------------------

# `matrix(...).numpy().ctypes` is numpy's ctypes interface, and its `_ctypes`
# attribute is the live `ctypes` module -- `CDLL`, `pythonapi`, raw memory. No
# attribute rule names any of it, and the boundary passed every module through.
# A module hands out whatever it imported, so one reaches caller code only when
# caller code is offered it by name anyway: Sage's own (`codes`, `designs`,
# `groups`, ...), `math` and `operator`.
NumpyCtypes = _interpreter_class("numpy._core._internal", "_ctypes")
CtypesArray = _interpreter_class("_ctypes", "Array")


class Array:
    """A numpy array: its `ctypes` is the interface, its values are ordinary."""

    def __init__(self) -> None:
        self.ctypes = NumpyCtypes()

    def sum(self) -> int:
        return 10


class Holder:
    """An ordinary object that happens to hold a module."""

    def __init__(self, module: types.ModuleType) -> None:
        self.module = module

    def modules(self) -> list[types.ModuleType]:
        return [self.module]


@pytest.mark.parametrize("name", ["ctypes", "_ctypes", "os", "subprocess", "numpy", "sagemath"])
def test_a_module_caller_code_is_not_offered_becomes_a_view(name: str) -> None:
    module = types.ModuleType(name)
    namespace = _run("m = h.module\nshown = repr(m)", h=Holder(module))
    assert isinstance(namespace["m"], boundary.InterpreterView)
    assert namespace["shown"] == repr(module)
    for code in (
        "h.module.CDLL",
        "m = h.module\nlibrary = m.CDLL",
        "hasattr(h.module, 'CDLL')",
        "h.modules()",
        "f = h.modules\nf()",
    ):
        with pytest.raises(SecurityViolation, match="module"):
            _run(code, h=Holder(module))


@pytest.mark.parametrize(
    "name", ["sage.coding.codes_catalog", "sage.groups.perm_gps.permutation_groups_catalog",
             "math", "operator"]
)
def test_the_modules_caller_code_is_offered_stay_usable(name: str) -> None:
    module = types.ModuleType(name)
    module.answer = 42  # type: ignore[attr-defined]
    namespace = _run(
        "m = h.module\nvalue = h.module.answer\nboth = h.modules()\n"
        "found = hasattr(m, 'answer')",
        h=Holder(module),
    )
    assert namespace["m"] is module
    assert namespace["value"] == 42
    assert namespace["both"] == [module]
    assert namespace["found"] is True
    # but no name is set on one: its functions read their globals there, and
    # the checks that know a class by identity look it up there (review of #374)
    for code in ("h.module.other = 1", "del h.module.answer", "h.module.answer += 1"):
        with pytest.raises(SecurityViolation, match="on a module is not offered"):
            _run(code, h=Holder(module))
    assert module.answer == 42 and not hasattr(module, "other")  # type: ignore[attr-defined]


def test_a_module_is_judged_by_the_name_it_was_made_with() -> None:
    """A module subclass cannot pass for one of Sage's by answering `__name__`."""

    class Disguised(types.ModuleType):
        @property  # type: ignore[misc]
        def __name__(self) -> str:  # type: ignore[override]
            return "sage.all"

    disguised = Disguised("ctypes")
    assert disguised.__name__ == "sage.all"
    assert isinstance(boundary.hold(disguised, "h.module"), boundary.InterpreterView)


def test_the_ctypes_interface_of_an_array_is_held() -> None:
    namespace = _run("c = a.ctypes\nshown = repr(c)\ntotal = a.sum()", a=Array())
    assert isinstance(namespace["c"], boundary.InterpreterView)
    assert namespace["shown"] == "<_ctypes value>"
    assert namespace["total"] == 10
    for code in (
        "a.ctypes._ctypes",
        "c = a.ctypes\nm = c._ctypes\nlibrary = m.CDLL",
        "a.ctypes.shape",
        "hasattr(a.ctypes, 'data_as')",
    ):
        with pytest.raises(SecurityViolation, match="ctypes"):
            _run(code, a=Array())


def test_a_ctypes_object_is_held() -> None:
    """`a.ctypes.shape` was a ctypes array; any ctypes object reaches raw memory."""
    shape = type("c_long_Array_2", (CtypesArray,), {})()
    assert isinstance(boundary.hold(shape, "a.ctypes.shape"), boundary.InterpreterView)


def test_every_kind_of_ctypes_object_is_held() -> None:
    """Every ctypes object derives from `_CData`, which `_ctypes` does not
    export; the table lists its subclasses, and Python adding one fails here.
    Only the class hierarchy is read: nothing here calls into ctypes."""
    import ctypes

    data = ctypes.c_int.__mro__[-2]
    assert data.__qualname__ == "_CData"
    for base in data.__subclasses__():
        assert (base.__module__, base.__qualname__) in boundary.INTERPRETER_CLASSES, base


# --- item 118: raw SQLite connections ---------------------------------------------

# `D.get_cursor()` and `D.get_connection()` hand out the raw sqlite3 objects of
# any of Sage's SQL databases, Sage's own graph database included. A cursor runs
# any SQL -- `ATTACH` creates a file at any path -- and a connection can switch
# on loading native extensions. Real sqlite3 objects: the module is stdlib.


def test_a_raw_sqlite_connection_or_cursor_is_held() -> None:
    connection = sqlite3.connect(":memory:")
    try:
        database = type(
            "GraphDatabase", (),
            {"get_connection": lambda self: connection,
             "get_cursor": lambda self: connection.cursor()},
        )()
        for code in ("c = D.get_cursor()", "c = D.get_connection()"):
            assert isinstance(_run(code, D=database)["c"], boundary.InterpreterView)
        for code in (
            "D.get_cursor().execute(\"ATTACH DATABASE 'out.db' AS a\")",
            "c = D.get_connection()\nc.execute('select 1')",
            "D.get_connection().enable_load_extension(True)",
            "for row in D.get_cursor():\n    pass",
        ):
            with pytest.raises(SecurityViolation, match="SQLite"):
                _run(code, D=database)
    finally:
        connection.close()


# --- item 119: what an offered module imported --------------------------------------

# A module's namespace holds what it imported as well as what it defines.
# `lattice_polytope` imports `subprocess.Popen`, Sage's lazy importer and a
# temporary-file helper, and carries the root `sage` package because it does
# `import sage....`; `designs` and five more carry `lazy_import`. Each was one
# attribute read away. Most offered modules are lazy-import proxies, which
# forward attribute reads to the module -- and `type()` of any of them was the
# lazy importer's class.


class LazyImport:
    """Sage's lazy-import proxy: forwards to the object it stands for."""

    def __init__(self, target: object) -> None:
        self._target = target

    def _get_object(self) -> object:
        return self._target

    def __getattr__(self, name: str) -> object:
        return getattr(self._target, name)

    def __call__(self, *args: object) -> object:
        return self._target(*args)  # type: ignore[operator]


LazyImport.__module__ = "sage.misc.lazy_import"


def _defined_in(module: str, name: str, value: object = None) -> object:
    """A function as if defined in *module*."""
    function = (lambda *args: value) if value is not None else (lambda *args: name)
    function.__module__ = module
    function.__name__ = function.__qualname__ = name
    return function


def _lattice_polytope() -> types.ModuleType:
    module = types.ModuleType("sage.geometry.lattice_polytope")
    module.LatticePolytope = _defined_in("sage.geometry.lattice_polytope", "LatticePolytope", 3)
    module.C_Polyhedron = _interpreter_class("ppl", "C_Polyhedron")
    module.Hashable = _interpreter_class("collections.abc", "Hashable")
    module.reduce = functools.reduce
    module.copy = copy.copy
    module.PIPE = -1
    module.Integer = int
    module.HammingCode = LazyImport(_defined_in("sage.coding.hamming_code", "HammingCode", 7))
    module.Popen = _interpreter_class("subprocess", "Popen")
    module.lazy_import = _defined_in("sage.misc.lazy_import", "lazy_import")
    module.LazyImport = LazyImport
    module.tmp_filename = _defined_in("sage.misc.temporary_file", "tmp_filename")
    module.StringIO = io.StringIO
    module.unbound = _defined_in("sage.misc.misc", "unbound")
    module.unbound.__module__ = None  # type: ignore[assignment]
    module.evaluate = eval
    module.pattern = re.compile("x")
    module.sage = types.ModuleType("sage")
    module.sage.misc = types.ModuleType("sage.misc")  # type: ignore[attr-defined]
    module.all = types.ModuleType("sage.all")
    module.persist = types.ModuleType("sage.misc.persist")
    return module


@pytest.mark.parametrize("through_a_proxy", [False, True])
def test_an_offered_module_hands_out_its_mathematics(through_a_proxy: bool) -> None:
    module = _lattice_polytope()
    owner = LazyImport(module) if through_a_proxy else module
    namespace = _run(
        "n = L.LatticePolytope()\nP = L.C_Polyhedron\nH = L.Hashable\nr = L.reduce\n"
        "c = L.copy\npipe = L.PIPE\nI = L.Integer\nh = L.HammingCode()",
        L=owner,
    )
    assert namespace["n"] == 3 and namespace["pipe"] == -1 and namespace["h"] == 7
    # Read off a proxy, a function comes wrapped so what it returns is held; it
    # still compares equal.
    assert namespace["r"] == functools.reduce and namespace["I"] is int


@pytest.mark.parametrize("through_a_proxy", [False, True])
@pytest.mark.parametrize(
    "name",
    ["Popen", "lazy_import", "LazyImport", "tmp_filename", "StringIO", "unbound",
     "evaluate", "pattern"],
)
def test_an_offered_module_withholds_what_it_imported(through_a_proxy: bool, name: str) -> None:
    module = _lattice_polytope()
    owner = LazyImport(module) if through_a_proxy else module
    for code in (f"L.{name}", f"x = L.{name}", f"f = L.{name}\nf()", f"[L.{name}]"):
        with pytest.raises(SecurityViolation, match="imported"):
            _run(code, L=owner)


@pytest.mark.parametrize("attribute", ["sage", "all", "persist"])
def test_the_root_package_sage_all_and_dangerous_modules_are_held(attribute: str) -> None:
    """`lattice_polytope.sage` was the root package, and from there every module."""
    namespace = _run(f"m = L.{attribute}", L=LazyImport(_lattice_polytope()))
    assert isinstance(namespace["m"], boundary.InterpreterView)
    with pytest.raises(SecurityViolation, match="module"):
        _run(f"L.{attribute}.misc", L=LazyImport(_lattice_polytope()))


def test_a_method_read_through_a_lazy_proxy_is_guarded() -> None:
    """Item 129, review of #372: read off a lazy-import proxy of a class, a
    method that writes its arguments into gp's source came back unchecked."""
    from sagemath_mcp.policy import SecurityViolation as Refused

    def init_coeffs(self: object, v: object, *args: object, **kwds: object) -> str:
        return "ran"

    init_coeffs.__module__ = "sage.lfunctions.dokchitser"
    dokchitser = type("Dokchitser", (), {"init_coeffs": init_coeffs})
    dokchitser.__module__ = "sage.lfunctions.dokchitser"
    proxy, L = LazyImport(dokchitser), dokchitser()
    assert _run("r = P.init_coeffs(L, [1, 2])", P=proxy, L=L)["r"] == "ran"
    with pytest.raises(Refused, match="An L-series coefficient"):
        _run("P.init_coeffs(L, 'tau(k);b')", P=proxy, L=L)


def test_the_lazy_importer_class_is_withheld() -> None:
    """`type()` of any offered proxy was the class, which binds any attribute of
    any module: `type(codes)('os', 'system')`."""
    proxy = LazyImport(_lattice_polytope())
    namespace = _run("T = type(L)\nshown = repr(T)", L=proxy)
    assert isinstance(namespace["T"], boundary.InterpreterView)
    for code in ("type(L)('os', 'system')", "T = type(L)\nT._get_object", "iter(type(L))"):
        with pytest.raises(SecurityViolation, match="lazy"):
            _run(code, L=proxy)


def test_a_proxy_is_judged_by_what_it_stands_for() -> None:
    standing_for = type("Holder", (), {})()
    standing_for.gen = LazyImport(Gen())  # type: ignore[attr-defined]
    standing_for.os = LazyImport(types.ModuleType("os"))  # type: ignore[attr-defined]
    standing_for.cls = LazyImport(Curve)  # type: ignore[attr-defined]
    namespace = _run("g = h.gen\no = h.os\nc = h.cls", h=standing_for)
    assert isinstance(namespace["g"], boundary.InterpreterView)
    assert isinstance(namespace["o"], boundary.InterpreterView)
    assert namespace["c"] is standing_for.cls  # an ordinary target: the proxy itself
    for code in ("g = G.pari", "for item in G:\n    pass", "h.gen.pari"):
        with pytest.raises(SecurityViolation, match="PARI"):
            _run(code, G=LazyImport(Gen()), h=standing_for)


def test_a_proxy_that_cannot_resolve_is_left_as_it_was() -> None:
    class Broken(LazyImport):
        def _get_object(self) -> object:
            raise AttributeError("no such name")

    broken = Broken(None)
    holder = type("Holder", (), {"broken": broken})()
    assert _run("b = h.broken", h=holder)["b"] is broken
    assert _run("found = hasattr(b, 'x')", b=broken)["found"] is False


def test_a_module_without_a_name_is_held() -> None:
    nameless = types.ModuleType("sage.coding.codes_catalog")
    del nameless.__name__
    assert isinstance(boundary.hold(nameless, "m"), boundary.InterpreterView)


def test_a_container_is_judged_by_what_its_proxies_stand_for() -> None:
    class Broken(LazyImport):
        def _get_object(self) -> object:
            raise AttributeError("no such name")

    holder = type("Holder", (), {})()
    holder.fine = lambda: [LazyImport(Curve), Broken(None)]  # type: ignore[attr-defined]
    holder.bad = lambda: [LazyImport(Gen())]  # type: ignore[attr-defined]
    assert len(_run("both = h.fine()", h=holder)["both"]) == 2
    with pytest.raises(SecurityViolation, match="PARI"):
        _run("h.bad()", h=holder)


def test_a_proxy_for_an_ordinary_object_reads_as_the_object() -> None:
    assert _run("n = c.order()", c=LazyImport(Curve()))["n"] == 6


def test_a_broken_proxy_read_off_a_sage_module_is_left_as_it_was() -> None:
    class Broken(LazyImport):
        def _get_object(self) -> object:
            raise AttributeError("no such name")

    module = types.ModuleType("sage.schemes.product_projective.space")
    module.is_ProductProjectiveSpaces = Broken(None)  # type: ignore[attr-defined]
    found = _run("b = m.is_ProductProjectiveSpaces", m=module)["b"]
    assert found is module.is_ProductProjectiveSpaces  # type: ignore[attr-defined]


def test_the_servers_own_imports_read_as_they_are() -> None:
    """Generated code imports `json`, `base64` and `io` and reads their names;
    a module's names are judged only on Sage's own modules, which callers get."""
    json_module = types.ModuleType("json")
    json_module.dumps = _defined_in("json", "dumps", "{}")
    assert _run("text = j.dumps({})", j=json_module)["text"] == "{}"


def test_a_string_name_read_is_judged_like_a_dotted_one() -> None:
    """`attrcall('Popen', ...)(lattice_polytope)` read the name by a string,
    past the dotted read's check (third review of #363)."""
    module = _lattice_polytope()
    assert boundary.read(module, "LatticePolytope")() == 3
    for owner in (module, LazyImport(module)):
        with pytest.raises(SecurityViolation, match="imported"):
            boundary.read(owner, "Popen")
    with pytest.raises(SecurityViolation, match="PARI"):
        boundary.read(Gen(), "eval")


class Catch:
    """A caller's object that receives the other operand of `+`."""

    def __radd__(self, other: object) -> int:
        raise AssertionError(f"handed {other!r}")


class Items:
    """A Sage-like object whose items are interpreter values."""

    def __getitem__(self, key: object) -> object:
        return Gen()

    def __setitem__(self, key: object, value: object) -> None:
        raise AssertionError("stored")


def test_augmented_assignment_reads_like_any_read() -> None:
    """`t.name += x` loads `t.name` with no guard and hands it to `x.__radd__`
    (third review of #363), so the load is judged like a read."""
    holder = _made_here(type("Holder", (), {}))()  # caller code's own
    holder.gen = Gen()  # type: ignore[attr-defined]
    # a module's name is not set at all now, before it is loaded (review of #374)
    with pytest.raises(SecurityViolation, match="on a module is not offered"):
        _run("L.Popen += c", L=LazyImport(_lattice_polytope()), c=Catch())
    with pytest.raises(SecurityViolation, match="PARI"):
        _run("h.gen += c", h=holder, c=Catch())
    for code in ("s[0] += c", "s[0:1] += c", "s[0, ::2] += c"):
        with pytest.raises(SecurityViolation, match="PARI"):
            _run(code, s=Items(), c=Catch())


def test_augmented_assignment_keeps_its_meaning() -> None:
    namespace = _run(
        "class Box:\n"
        "    def __init__(self):\n"
        "        self.__n = 1\n"
        "    def bump(self):\n"
        "        self.__n += 2\n"
        "        return self.__n\n"
        "b = Box()\nbumped = b.bump()\n"
        "b.items = [1]\nsame = b.items\nb.items += [2]\n"
        "d = {'k': 1}\nd['k'] += 1\n"
        "l = [1, 2, 3]\nl[0:2] += [9]\n"
        "m = {(1, 2): 1}\nm[1, 2] *= 5\n"
        "n = 2\nn **= 3\n"
        # An attribute on a function read off a class (fourth review of #363).
        "class C:\n    def f(self):\n        pass\n"
        "C.f.calls = 0\nC.f.calls += 1\nC.f.counts = [0]\nC.f.counts[0] += 4\n"
        "calls = C.f.calls\ncounts = C.f.counts\n"
    )
    assert namespace["bumped"] == 3
    assert namespace["same"] is namespace["b"].items and namespace["same"] == [1, 2]
    assert namespace["d"] == {"k": 2} and namespace["l"] == [1, 2, 9, 3]
    assert namespace["m"] == {(1, 2): 5} and namespace["n"] == 8
    assert namespace["calls"] == 1 and namespace["counts"] == [4]


def test_augmented_assignment_in_a_class_body_compiles() -> None:
    """A class body is the one statement list the boundary walks itself; the
    guard call and its `pass` must land in it flat (fifth review of #363)."""
    namespace = _run(
        "class Holder:\n    pass\n"
        "obj = Holder()\nobj.size = 1\n"
        "class Stats:\n"
        "    counts = {'n': 0}\n"
        "    counts['n'] += 1\n"
        "    cfg = obj\n"
        "    cfg.size += 1\n"
        "    class Inner:\n"
        "        tally = [0]\n"
        "        tally[0] += 5\n"
        "    if True:\n"
        "        counts['n'] *= 3\n"
    )
    stats = namespace["Stats"]
    assert stats.counts == {"n": 3} and namespace["obj"].size == 2
    assert stats.Inner.tally == [5]


def test_attribute_copiers_are_withheld_off_modules() -> None:
    """`update_wrapper(c, m)`, `wraps` and Sage's `sage_wraps` copy attributes by
    name, and by default a module's whole namespace, onto an object the caller
    owns, where no module rule judges them (item 124). functools is a vetted
    origin, so these three are named."""
    module = types.ModuleType("sage.misc.all")
    module.update_wrapper = functools.update_wrapper  # type: ignore[attr-defined]
    module.wraps = functools.wraps  # type: ignore[attr-defined]
    module.sage_wraps = _defined_in("sage.misc.decorators", "sage_wraps")  # type: ignore[attr-defined]
    module.reduce = functools.reduce  # type: ignore[attr-defined]
    for name in ("update_wrapper", "wraps", "sage_wraps"):
        with pytest.raises(SecurityViolation, match="copies attributes by name"):
            _run(f"m.{name}", m=module)
    assert _run("total = m.reduce(lambda a, b: a + b, [1, 2, 3])", m=module)["total"] == 6
    assert boundary.is_module(module) and boundary.is_module(LazyImport(module))
    assert not boundary.is_module(functools.reduce)
    assert not boundary.is_module(LazyImport(functools.reduce))


def test_interface_helpers_are_withheld() -> None:
    """The namespace scrub treats `sage.interfaces` as dangerous; so do these
    rules (third review of #363)."""
    module = types.ModuleType("sage.misc.all")
    module.gap_console = _defined_in("sage.interfaces.gap", "gap_console")  # type: ignore[attr-defined]
    module.interfaces = types.ModuleType("sage.interfaces.gap")  # type: ignore[attr-defined]
    with pytest.raises(SecurityViolation, match="imported"):
        _run("m.gap_console", m=module)
    assert isinstance(_run("i = m.interfaces", m=module)["i"], boundary.InterpreterView)


# --- item 120: the interpreter's own frames, code and namespaces ---------------------

# Inside a running generator, `me.gi_frame.f_back.f_back.f_builtins` was the
# worker's real builtins -- `open`, `__import__`, `eval` -- on SageMath 10.10. A
# Cython function's `func_globals` is its module's namespace. None of these
# attribute names is one the validator knows; frames and namespaces were values.


def test_frames_code_and_tracebacks_are_held() -> None:
    namespace = _run(
        "def g():\n    yield 1\nk = g()\nf = k.gi_frame\nc = k.gi_code\nfirst = next(k)\n"
        "values = list(g())"
    )
    assert isinstance(namespace["f"], boundary.InterpreterView)
    assert isinstance(namespace["c"], boundary.InterpreterView)
    assert namespace["first"] == 1 and namespace["values"] == [1]
    for code in (
        "def g():\n    yield me.gi_frame.f_back\nme = g()\nnext(me)",
        "def g():\n    yield 1\nk = g()\nk.gi_frame.f_builtins",
        "def g():\n    yield 1\nk = g()\nk.gi_code.co_consts",
    ):
        with pytest.raises(SecurityViolation, match="interpreter"):
            _run(code)
    try:
        raise ValueError("x")
    except ValueError as error:
        traceback = error.__traceback__
    assert isinstance(boundary.hold(traceback, "e"), boundary.InterpreterView)
    assert isinstance(boundary.hold(types.FrameType, "t"), boundary.InterpreterView)


def test_a_namespace_dict_is_held() -> None:
    """A module's or a function's globals -- `func_globals` on a Cython
    function -- carry `__builtins__` and every name the module imported."""
    holder = type("Holder", (), {})()
    holder.func_globals = {"__builtins__": {}, "factor": len}  # type: ignore[attr-defined]
    holder.ordinary = {"a": 1}  # type: ignore[attr-defined]
    namespace = _run("g = h.func_globals\no = h.ordinary", h=holder)
    assert isinstance(namespace["g"], boundary.InterpreterView)
    assert namespace["o"] == {"a": 1}
    holder.both = lambda: [{"a": 1}, holder.func_globals]  # type: ignore[attr-defined]
    for code in ("h.func_globals['factor']", "h.both()"):
        with pytest.raises(SecurityViolation, match="namespace"):
            _run(code, h=holder)


def test_every_held_kind_explains_itself() -> None:
    for kind in {
        *boundary.INTERPRETER_CLASSES.values(), boundary.MODULE_KIND,
        boundary.IMPORTED_KIND, boundary.LAZY_IMPORTER_KIND,
        *boundary._INTERNAL_TYPES.values(), boundary.NAMESPACE_KIND,
    }:
        assert kind in boundary._WHY and kind in boundary._ADVICE, kind


class SymbolicRing:
    """Sage's symbolic ring, as the boundary matches it: by module and name."""

    def symbol(self, name: object = None, latex_name: object = None) -> str:
        return f"symbol {name}"

    def var(self, name: object) -> str:
        return f"var {name}"

    def _force_pyobject(self, obj: object) -> object:
        raise AssertionError("wrapped")


SymbolicRing.__module__ = "sage.symbolic.ring"


class SymbolicSubring(SymbolicRing):
    pass


SymbolicSubring.__module__ = "sage.symbolic.subring"


def test_a_symbol_is_named_by_an_identifier_however_symbol_is_reached() -> None:
    """Item 125: `SR.symbol` took any string, and a symbol's name is source text
    for Maxima and GAP. `SR.var` checks its own."""
    for ring in (SymbolicRing(), SymbolicSubring()):
        assert boundary.attribute(ring, "symbol")("w") == "symbol w"
        assert boundary.attribute(ring, "symbol")() == "symbol None"
        assert boundary.read(ring, "symbol")(name="w", latex_name="\\omega") == "symbol w"
        assert boundary.attribute(ring, "var")("a;b") == "var a;b"  # Sage refuses it
        for name in ("a;b", 'a"b'):
            with pytest.raises(SecurityViolation, match="must be an identifier"):
                boundary.attribute(ring, "symbol")(name)
        with pytest.raises(SecurityViolation, match="must be an identifier"):
            boundary.read(ring, "symbol")(name="a b")
    unbound = boundary.attribute(SymbolicRing, "symbol")
    assert unbound(SymbolicRing(), "w") == "symbol w"
    with pytest.raises(SecurityViolation, match="must be an identifier"):
        unbound(SymbolicRing(), "a;b")
    held = boundary.attribute_reference(SymbolicRing(), "symbol")
    with pytest.raises(SecurityViolation, match="must be an identifier"):
        held("a;b")


def test_force_pyobject_is_refused_off_the_symbolic_ring() -> None:
    for owner in (SymbolicRing(), SymbolicSubring(), SymbolicRing):
        with pytest.raises(SecurityViolation, match="_force_pyobject is not offered"):
            boundary.attribute(owner, "_force_pyobject")
        with pytest.raises(SecurityViolation, match="_force_pyobject is not offered"):
            boundary.read(owner, "_force_pyobject")


def test_the_symbolic_ring_rules_leave_other_objects_alone() -> None:
    other = types.SimpleNamespace(symbol=lambda name: f"other {name}", _force_pyobject=1)
    assert boundary.attribute(other, "symbol")("a;b") == "other a;b"
    assert boundary.attribute(other, "_force_pyobject") == 1
