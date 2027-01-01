"""Caller strings that Sage writes into another interpreter's source (REVIEW_ACTIONS 129).

Some Sage functions paste an argument into the text they send Maxima, GAP,
PARI or Singular, or hand a string argument to that interpreter as it is:
`desolve` evaluates a string initial condition as Maxima (`P(ics[2])`),
`desolve_rk4` formats `str()` of its bounds into a Maxima command,
`PermutationGroup(gap_group=...)` and `UniversalCyclotomicField()(...)` give a
string to `libgap.eval`, `number_of_tuples(..., algorithm='gap')` evaluates
`str(S)` in GAP, an L-series object hands its strings to a gp process, and
`groebner_basis('singular:std', **options)` writes the option names into
Singular's. The interpreter then runs whatever the string says.

Each such argument must now read as what the parameter is for: a number, a
name, a mathematical expression, a group constructor, a list. The check is on
the text the interpreter would get (`str()` of the value), so a Sage number or
symbol passes and a string with a `;`, a quote or a call to `system` does not.
Where Sage itself passes such strings (its named groups build
`gap_group='PGL(2,7)'`; its modular forms give an L-series a gp program), the
check sits where only caller code arrives: in the namespace, or at the
boundary (`guard_method`); elsewhere on the method itself, with a grammar that
admits what Sage sends.
"""

from __future__ import annotations

import gc
import importlib
import re
import sys
import types
import weakref
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from .policy import SecurityViolation

# Names that open files, start programs or evaluate text in PARI/gp, Singular,
# Maxima or GAP; text naming one is refused wherever text is judged here.
DENIED_NAMES = frozenset({
    "system", "extern", "externstr", "install", "read", "readstr", "readvec", "write",
    "write1", "writebin", "writetex", "fileopen", "fileextern", "filewrite", "filewrite1",
    "fileread", "filereadstr", "fileclose", "fileflush", "default", "Str", "Strchr",
    "Strexpand", "Strprintf", "eval", "quit", "exit", "input", "getenv", "alarm", "execute",
    "link", "dump", "getdump", "fprintf", "load", "batch", "batchload", "Exec", "Process",
    "Read", "PrintTo", "AppendTo", "LogTo", "to_lisp", "eval_string", "parse_string",
    "concat", "sconcat", "EvalString", "ValueGlobal",
    # Maxima's file functions and string builders, and gp's PostScript writers
    # (review of #372)
    "loadfile", "with_stdout", "writefile", "appendfile", "closefile", "save", "stringout",
    "compile_file", "translate_file", "demo", "describe", "example", "printfile",
    "file_search", "opena", "openw", "openr", "setup_autoload", "run_testsuite",
    "simplode", "ascii", "string", "psdraw", "psploth", "psplothraw",
})
_IDENTIFIER = re.compile(r"(?<![0-9.])[A-Za-z_][A-Za-z0-9_]*")
_GAP_STRING = re.compile(r'"[A-Za-z0-9_]*"')


@dataclass(frozen=True)
class Grammar:
    """What a parameter's text may hold."""

    what: str
    characters: re.Pattern[str]
    # identifiers allowed (None: any but DENIED_NAMES), and names that may be
    # called (None: any allowed identifier)
    names: frozenset[str] | None = None
    calls: frozenset[str] | None = None
    strings: bool = False

    def problem(self, text: str) -> str | None:
        if self.strings:
            text = _GAP_STRING.sub("0", text)
        if not self.characters.fullmatch(text):
            return "it holds characters this argument never needs"
        for match in _IDENTIFIER.finditer(text):
            name = match.group()
            if name in DENIED_NAMES:
                return f"it names `{name}`"
            if self.names is not None and name not in self.names:
                return f"it names `{name}`"
            called = text[match.end():].lstrip().startswith("(")
            if called and self.calls is not None and name not in self.calls:
                return f"it calls `{name}`"
        depth = 0
        for index, character in enumerate(text):
            # with no names at all nothing can be called, and a permutation
            # Sage prints as adjacent cycles, `(1,2)(3,4)` (review of #372)
            if (character == "(" and self.names != frozenset()
                    and text[:index].rstrip().endswith((")", "]"))):
                return "it calls the value of an expression"
            if character in "([":
                depth += 1
            elif character in ")]":
                depth -= 1
                if depth < 0:
                    return "its brackets do not balance"
            elif character == "," and depth == 0:
                return "it has a comma outside brackets"
        return "its brackets do not balance" if depth else None


_ELEMENTARY = frozenset({
    "sqrt", "exp", "log", "sin", "cos", "tan", "sec", "csc", "cot", "asin", "acos", "atan",
    "sinh", "cosh", "tanh", "sech", "csch", "coth", "asinh", "acosh", "atanh", "abs",
    "floor", "ceil", "gamma", "factorial", "binomial",
    # how Sage prints the inverse functions (`str(arctan(2))`; review of #372)
    "arcsin", "arccos", "arctan", "arcsec", "arccsc", "arccot", "arctan2", "arcsinh",
    "arccosh", "arctanh", "arcsech", "arccsch", "arccoth",
})
NUMBER = Grammar("a number", re.compile(r"[A-Za-z0-9_.+\-*/^(), ]*"), calls=_ELEMENTARY)
EXPRESSION = Grammar("an expression", re.compile(r"[A-Za-z0-9_.+\-*/^()\[\], ]*"))
_GAP_CONSTRUCTORS = frozenset({
    "AbelianGroup", "AlternatingGroup", "AtlasGroup", "CyclicGroup", "DihedralGroup",
    "DirectProduct", "Group", "Image", "IsomorphismPermGroup", "MathieuGroup", "PGL", "PGU",
    "PSL", "PSp", "PSU", "PrimitiveGroup", "SmallGroup", "SuzukiGroup", "SymmetricGroup",
    "TransitiveGroup", "WreathProduct",
})
GAP_GROUP = Grammar(
    "a GAP group constructor", re.compile(r"[A-Za-z0-9_(),\[\] ]*"),
    names=_GAP_CONSTRUCTORS | {"IsPermGroup"}, calls=_GAP_CONSTRUCTORS, strings=True,
)
PERMUTATIONS = Grammar("a list of permutations", re.compile(r"[0-9(),\[\] ]*"), names=frozenset())
_CYCLOTOMIC_NAMES = frozenset({
    "E", "ER", "EB", "EC", "ED", "EE", "EF", "EG", "EH", "EI", "EJ", "EK", "EL", "EM", "ES",
    "ET", "EU", "EV", "EW", "EX", "EY", "Sqrt", "ComplexConjugate", "GaloisCyc",
})
CYCLOTOMIC = Grammar(
    "a cyclotomic number", re.compile(r"[A-Za-z0-9_()+\-*/^,\[\] ]*"),
    names=_CYCLOTOMIC_NAMES, calls=_CYCLOTOMIC_NAMES,
)
NUMBER_LIST = Grammar("a list of numbers", re.compile(r"[0-9,\[\] \-/]*"), names=frozenset())


# A class's own flags, MRO, module, name and namespace, read through `type`'s
# descriptors: plain attribute lookup on a class goes through its metaclass
# first, and caller code's metaclass can answer `__flags__` or `__mro__` with
# a property (review of #376). As `boundary` reads them.
_FLAGS_OF = type.__dict__["__flags__"].__get__
_MRO_OF = type.__dict__["__mro__"].__get__
_QUALNAME_OF = type.__dict__["__qualname__"].__get__
_DICT_OF = type.__dict__["__dict__"].__get__


def _module_of(cls: type) -> str:
    try:
        module = type.__dict__["__module__"].__get__(cls)
    except AttributeError:
        return ""
    return module if type(module) is str else ""


def _bound_where_it_says(cls: Any) -> bool:
    """Is *cls* the object its module binds under its qualified name?"""
    home: Any = sys.modules.get(_module_of(cls))
    for part in _QUALNAME_OF(cls).split("."):
        home = getattr(home, "__dict__", {}).get(part)
    return home is cls


# Classes Sage's `dynamic_class` built, by id (a weak value, checked by
# identity: a class's hash and equality are its metaclass's to define).
_SAGE_BUILT: weakref.WeakValueDictionary[int, type] = weakref.WeakValueDictionary()


def _built_by_sage(cls: Any) -> bool:
    """Is *cls* a class Sage's `dynamic_class` built, with methods of Sage's own?

    The category framework names its classes at run time
    (`PolynomialQuotientRing_field_with_category.element_class`,
    `Fields.element_class`), so no module binds them (review of #375). They
    are recorded as they are made (`_guard_dynamic_classes`)."""
    return _SAGE_BUILT.get(id(cls)) is cls


def _guard_dynamic_classes() -> None:
    """Record every class Sage's `dynamic_class` makes: those it made before
    caller code ran, and from now on each one `dynamic_class_internal` makes
    itself, from a class of methods that is Sage's own (it copies that
    class's dict). A class caller code makes with the same metaclass, by
    calling it or by subclassing, is not recorded, so it is judged like any
    other."""
    module = sys.modules.get("sage.structure.dynamic_class")
    found = getattr(module, "DynamicMetaclass", None)
    internal = getattr(module, "dynamic_class_internal", None)
    code = getattr(getattr(internal, "f", internal), "__code__", None)
    if not isinstance(found, type) or code is None or "__init__" in found.__dict__:
        return
    base: type = found
    pending: list[type] = [object]
    seen: set[int] = set()
    while pending:
        sub: type
        for sub in type.__subclasses__(pending.pop()):
            if id(sub) not in seen:
                seen.add(id(sub))
                pending.append(sub)
                if isinstance(sub, base):
                    _SAGE_BUILT[id(sub)] = sub

    def __init__(cls: type, *args: Any, **kwds: Any) -> None:
        maker = sys._getframe(1)
        if maker.f_code is code:
            provider = maker.f_locals.get("cls")
            if provider is None or not _defined_here(provider):
                _SAGE_BUILT[id(cls)] = cls
        following: Any = super(base, cls)  # the next metaclass's, as a class statement calls it
        following.__init__(*args, **kwds)

    base.__init__ = __init__  # type: ignore[misc]


# `Py_TPFLAGS_IMMUTABLETYPE`: Python's built-in types, C extension types
# (`functools._lru_cache_wrapper`) and Cython's are immutable; a class
# statement or `type()` makes a mutable class. Caller code can make only those.
_IMMUTABLE_TYPE = 1 << 8


def _defined_here(cls: type) -> bool:
    """Is *cls* a class caller code defined or derived, by any route?

    By identity, never by name: `__module__` is a string, and three-argument
    `type()` takes it from a dict (review of #374). Every heap class in the
    MRO, and in the metaclass's, must be the object its module binds under
    its qualified name, or one Sage built at run time (`_built_by_sage`);
    caller code's own namespace is no module's, and it cannot write a name
    into Sage's modules or classes (`boundary.store`). An immutable class
    (`NoneType`, `function`, C and Cython classes) is never caller code's,
    whether or not a module binds it by name (item 131)."""
    meta: type = type(cls)
    return any(
        not _FLAGS_OF(each) & _IMMUTABLE_TYPE
        and (
            _module_of(each) == "__main__"
            or not (_bound_where_it_says(each) or _built_by_sage(each))
        )
        for each in (*_MRO_OF(cls), *_MRO_OF(meta))
    )


# The filenames the worker compiles caller code under: `evals.WORKER_FILENAMES`
# but the startup code, which is the operator's. `compile()` sets a code
# object's filename, and caller code is not offered `compile()`.
CALLER_FILENAMES = frozenset({"<sagecell>", "<sage_eval>"})


def caller_made(value: object) -> bool:
    """Did caller code make *value*: an object of a class it made, a function
    it compiled, or a method bound to either? By exact type, since an object
    can answer `__class__` as it likes (item 131)."""
    kind = type(value)
    if issubclass(kind, type):  # a class: judged as itself, not by its metaclass
        return _defined_here(value)  # type: ignore[arg-type]
    if kind is types.MethodType:
        method: Any = value
        return caller_made(method.__func__) or caller_made(method.__self__)
    if kind is types.FunctionType:
        function: Any = value
        return function.__code__.co_filename in CALLER_FILENAMES
    return _defined_here(kind)


def _functions_of(value: object) -> Iterable[types.FunctionType]:
    """The plain functions a class attribute holds: itself, a static or class
    method's, or a property's accessors."""
    kind = type(value)
    held: Any = value
    if kind is types.FunctionType:
        yield held
    elif kind is staticmethod or kind is classmethod:
        if type(held.__func__) is types.FunctionType:
            yield held.__func__
    elif kind is property:
        for accessor in (held.fget, held.fset, held.fdel):
            if type(accessor) is types.FunctionType:
                yield accessor


def _from_the_worker(function: types.FunctionType) -> bool:
    """Was *function* defined by the worker's own module? Run as `-m`, that
    module is `__main__`, as caller code's namespace says it is; only caller
    code is compiled under `CALLER_FILENAMES`."""
    return (function.__globals__.get("__name__") == "__main__"
            and function.__code__.co_filename not in CALLER_FILENAMES)


def _made_by_caller(cls: type) -> bool:
    """Did caller code's own code make *cls*? A mutable class whose module is
    the caller's namespace (`__main__`, as a class statement or `type()`
    there gives it), that no module binds (the worker runs as `-m`, so its
    module is `__main__` too, and it binds its classes), that Sage did not
    build, and that defines no function of the worker's (its `attrcall`
    class, defined in a function, does); a library function held as a class
    attribute (`solver = solve`) is no sign either way (review of a8ed7b6).
    Judged by what the class is, not by what made it: a class statement's
    metaclass can return any class already alive (review of 6354be4)."""
    if _FLAGS_OF(cls) & _IMMUTABLE_TYPE or _module_of(cls) != "__main__":
        return False
    if _bound_where_it_says(cls) or _built_by_sage(cls):
        return False
    return not any(
        _from_the_worker(function)
        for value in list(_DICT_OF(cls).values())
        for function in _functions_of(value)
    )


def made_here(value: object) -> bool:
    """Did caller code certainly make *value*: a class it made or derived
    from one (Sage derives a category class from a caller's `Parent`), an
    object of one, or a function it compiled? What may take attributes
    (`boundary.store`) or another's names (`sage_wraps`) must be shown to be
    caller code's; `caller_made` errs the other way, for refusals: Sage
    defines some classes inside functions (`function()`'s), where no module
    binds them, and those are Sage's (review of #376)."""
    kind = type(value)
    if issubclass(kind, type):
        return any(_made_by_caller(each) for each in _MRO_OF(value))
    if kind is types.MethodType:
        method: Any = value
        return made_here(method.__func__)
    if kind is types.FunctionType:
        function: Any = value
        return function.__code__.co_filename in CALLER_FILENAMES
    return any(_made_by_caller(each) for each in _MRO_OF(kind))


# The names Sage asks an object for when it writes it into another
# interpreter's source: `Interface._element_constructor_` asks `_<name>_`
# then `_interface_init_` (and only then falls back to `str()`), libgap asks
# `_libgap_` then `_gap_init_`, and Sage's code calls `_<name>_init_`
# directly (`GL(n, R)` formats `R._gap_init_()`, `assume` `x._maxima_init_()`).
_INTERFACES = (
    "axiom", "fricas", "gap", "gap3", "giac", "gp", "kash", "libgap", "lie", "lisp",
    "macaulay2", "magma", "maple", "mathematica", "mathics", "matlab", "maxima",
    "maxima_lib", "mupad", "octave", "pari", "polymake", "python", "qepcad", "r", "scilab",
    "singular",
)
# `_<name>_init_evaled_` is what the expression converter asks an operator
# for before `_<name>_init_` (review of e2d9ad7).
INTERFACE_HOOKS = frozenset(
    {f"_{name}_" for name in _INTERFACES} | {f"_{name}_init_" for name in _INTERFACES}
    | {f"_{name}_init_evaled_" for name in _INTERFACES}
    | {"_interface_", "_interface_init_", "__pari__", "_sympy_"}
)
# Classes whose hooks were judged, refused or spared, by id (a weak value,
# compared by identity). Not a mark in the class's own dict, which a class
# body or a `type()` dict could already hold (review of #381).
_HOOKS_JUDGED: weakref.WeakValueDictionary[int, type] = weakref.WeakValueDictionary()
# Mutable classes no module binds that were alive before caller code ran:
# the standard library's and mpmath's own (an mpmath context makes its `mpf`
# with `type()`), Sage's few. Recorded at install (`_record_unbound_classes`).
_PREEXISTING: weakref.WeakValueDictionary[int, type] = weakref.WeakValueDictionary()
# What a class's creation puts in its dict, whoever made it.
_CLASS_METADATA = frozenset({
    "__module__", "__qualname__", "__doc__", "__dict__", "__weakref__", "__slots__",
    "__annotations__", "__firstlineno__", "__static_attributes__", "__orig_bases__",
    "__parameters__", "__type_params__",
})
# What `function_factory` attaches to the class it defines, from its
# arguments: evaluation callbacks, none of them text Sage writes into another
# interpreter (`print_func`, the one that is, is refused: `conversions`).
_FACTORY_ATTACHED = frozenset({
    "_eval_", "_evalf_", "_conjugate_", "_real_part_", "_imag_part_", "_derivative_",
    "_tderivative_", "_power_", "_series_", "_print_latex_",
})
_HOOK_REFUSAL = (
    "An object of a class defined here is not written into another interpreter's "
    "source: SageMath asks it for that text ({name}), and its class chooses it. "
    "Give a number, a string or a SageMath object"
)


def _refused_hook(self: Any) -> Any:
    raise SecurityViolation(_HOOK_REFUSAL.format(name="its interface hooks"))


# A data descriptor: it is found before an instance's own dict, so no entry
# there stands in for it; asked for, it refuses (not an `AttributeError`, on
# which Sage's converters fall back to the object's `str()`).
_REFUSED_HOOK = property(_refused_hook)
_OBJECT_GETATTRIBUTE = object.__dict__["__getattribute__"]


def refuse_interface_hooks(cls: type) -> None:
    """Give a class caller code made a refusal for every interface hook, over
    what it defines or inherits (a subclass of a Sage ring inherits a
    `_gap_init_` that writes its `_repr_`), and keep a `__getattribute__` of
    its own or a base's from handing one out (item 132). Read back from the
    class's dict: a metaclass's descriptor of a hook's name is given the
    store instead, and may drop it (review of #381)."""
    wanted: dict[str, Any] = dict.fromkeys(INTERFACE_HOOKS, _REFUSED_HOOK)
    owner = next((each for each in _MRO_OF(cls) if "__getattribute__" in _DICT_OF(each)), object)
    found = _DICT_OF(owner).get("__getattribute__", _OBJECT_GETATTRIBUTE)
    # Python's and Sage's own (`dict`'s, `Element`'s) look the hooks up as
    # `object`'s does, and a wrapper would count as caller code's where copy
    # judges whose `__getattribute__` answers (review of 30d17e7)
    if not _spared(owner):
        def __getattribute__(self: Any, name: str, _found: Any = found) -> Any:
            if name in INTERFACE_HOOKS:
                raise SecurityViolation(_HOOK_REFUSAL.format(name=name))
            return _found(self, name)

        wanted["__getattribute__"] = __getattribute__
    try:
        for name, refusal in wanted.items():
            type.__setattr__(cls, name, refusal)
    except (AttributeError, TypeError):
        pass  # judged below, by what the class holds
    # and searched first: a metaclass's `mro()` can put another class ahead
    # of the class itself, whose hooks lookup then finds (review of 0e4b1d4)
    if _MRO_OF(cls)[0] is not cls or any(
        _DICT_OF(cls).get(name) is not refusal for name, refusal in wanted.items()
    ):
        raise SecurityViolation(
            "A class whose metaclass decides its interface hooks or the order they are "
            "looked up in is not offered: SageMath "
            "asks an object for them when it writes it into another interpreter's source"
        )


_RECORDED: list[bool] = []


def _record_unbound_classes() -> None:
    """Record the mutable classes no module binds that are alive now, before
    caller code first runs: none of them is caller code's. Once: a reset
    builds the namespace again while classes caller code made are still
    alive (the boundary's verdicts keep them), and no class of caller code's
    namespace (`__main__`) counts in any case (review of e2d9ad7)."""
    if _RECORDED:
        return
    _RECORDED.append(True)
    pending: list[type] = [object]
    seen: set[int] = set()
    while pending:
        sub: type
        for sub in type.__subclasses__(pending.pop()):
            if id(sub) not in seen:
                seen.add(id(sub))
                pending.append(sub)
                if not (_FLAGS_OF(sub) & _IMMUTABLE_TYPE or _bound_where_it_says(sub)
                        or _built_by_sage(sub) or _module_of(sub) == "__main__"):
                    _PREEXISTING[id(sub)] = sub


def _plainly_its_own(cls: type) -> bool:
    """Does *cls* hold nothing but what its creation puts there and functions
    compiled, under its own qualified name, from a file caller code cannot
    name? So is a class a Sage function defines when called
    (`function_factory`'s `NewSymbolicFunction`, which no module binds): its
    behaviour is Sage's code. A data entry, a callable of another kind
    (`functools.partial`, a bound method of a string) or a function of
    another class or of caller code is not (review of #381)."""
    qualname = _QUALNAME_OF(cls)
    for key, value in list(_DICT_OF(cls).items()):
        if key in _CLASS_METADATA or (key in _FACTORY_ATTACHED and callable(value)):
            continue
        functions = list(_functions_of(value))
        if not functions or not all(
            function.__code__.co_qualname == f"{qualname}.{function.__code__.co_name}"
            and function.__code__.co_filename not in CALLER_FILENAMES
            for function in functions
        ):
            return False
    return True


def _spared(cls: type) -> bool:
    """Is *cls*, judged alone, certainly not caller code's?"""
    return bool(
        _FLAGS_OF(cls) & _IMMUTABLE_TYPE
        or (_module_of(cls) != "__main__" and _bound_where_it_says(cls))
        or _built_by_sage(cls)
        or _PREEXISTING.get(id(cls)) is cls
        or (_module_of(cls) != "__main__" and _plainly_its_own(cls))
    )


def certainly_theirs(cls: type) -> bool:
    """Public: is *cls*, judged alone, certainly Python's or Sage's, never
    caller code's (by any route, a `__module__` from a `type()` dict
    included)?"""
    return _spared(cls)


def refuse_hooks_if_made_here(value: object) -> None:
    """`refuse_interface_hooks` for a class that is not certainly Python's or
    Sage's, once: one in whose MRO a class is caller code's by any route, a
    `__module__` taken from a `type()` dict included (review of #381)."""
    if not issubclass(type(value), type):
        return
    cls: Any = value
    if _HOOKS_JUDGED.get(id(cls)) is cls:
        return
    # a metaclass decides lookups on its classes, not on their objects, which
    # are what SageMath asks
    if not issubclass(cls, type) and not all(_spared(each) for each in _MRO_OF(cls)):
        refuse_interface_hooks(cls)
    _HOOKS_JUDGED[id(cls)] = cls


def _planted(held: object) -> bool:
    """Is *held* caller code's object, or a plain container holding one at any
    depth (review of #376: a list's text is its items' text)?"""
    pending: list[Any] = [held]
    seen: set[int] = set()
    while pending:
        # a `super()` proxy is judged by the object behind it: Sage asks it
        # for hooks past the class's own (review of 30d17e7)
        current = behind_super(pending.pop())
        if id(current) in seen:
            continue
        seen.add(id(current))
        if caller_made(current):
            return True
        # Python's containers and Sage's subclasses of them (`Sequence`), read
        # through the base type, whose iteration a subclass of Sage's keeps
        # (review of #376); caller code's own were refused above
        if isinstance(current, list):
            pending.extend(list.__iter__(current))
        elif isinstance(current, tuple):
            pending.extend(tuple.__iter__(current))
        elif isinstance(current, (set, frozenset)):
            pending.extend(frozenset(current))
        elif isinstance(current, dict):
            pending.extend(dict.keys(current))
            pending.extend(dict.values(current))
    return False


def defined_here(cls: type) -> bool:
    """Public: is *cls* a class caller code made, rather than Python's or Sage's?"""
    return _defined_here(cls)


def _refuse_caller_objects(where: str, value: object) -> None:
    """A value of a class caller code defined (or derived) chooses its text
    each time it is asked: once for the check, again when Sage writes it into
    the interpreter's source (review of #372). Its text is judged only for
    the values of Python's and Sage's own classes."""
    if _planted(value):
        raise SecurityViolation(
            f"{where} is not offered as an object of a class defined here (or built at run "
            "time), or a list holding one: SageMath writes its text into the source another "
            "interpreter runs. Give a number, a string, a list or a SageMath object"
        )
    # One of Sage's objects whose own attributes hold caller code's object:
    # its methods ask that object for text when SageMath writes it, by
    # whatever route it got there (`rename()` of a str subclass, a private
    # setter such as `_set_descr`; item 131).
    try:  # the instance's own dict, past any `__getattr__` of its class
        state: Any = object.__getattribute__(value, "__dict__")
    except (AttributeError, TypeError):  # none, or a descriptor that does not apply
        state = None
    for name, held in list(state.items()) if type(state) is dict else ():
        if _planted(held):
            raise SecurityViolation(
                f"{where} is not offered: its attribute {name!r} holds an object made here, "
                "which chooses the text SageMath writes into the source another interpreter "
                "runs. Build the value afresh, from numbers or SageMath objects"
            )
    # Anywhere else inside it: a check reads the value's text once and Sage
    # reads it again when it writes it, and a word of letters made here
    # (their list in its C-level `_data`) read `1` to the check and `5` to
    # `desolve_rk4`'s Maxima command (pre-release review of #381)
    inside = _held_inside(value)
    if inside is not None:
        raise SecurityViolation(
            f"{where} is not offered: {inside}, which chooses the text SageMath writes into "
            "the source another interpreter runs each time it is read. Build the value "
            "from numbers or SageMath objects"
        )


# How many objects a check looks into inside an argument before it refuses
# rather than looks further. Only an object that leads somewhere new counts:
# not a number or string, which holds nothing (a coefficient list may be
# long: review of #383), nor an element whose only content is its parent,
# already seen (a field's cached listing of 300,007 elements refused `GL`
# over it: review of 6f7b2bf).
_INSIDE_LIMIT = 200_000
# What a check does not look into, reached inside an argument: modules,
# classes and code lead into all of Sage's namespaces (a class is judged
# itself first); a category is Sage's, built from Sage's classes; and Sage's
# coercion bookkeeping keeps what was asked of a parent, caller code's
# classes among it, and is no part of its text (review of #383). A parent is
# looked into: an element can print through it (a `CombinatorialFreeModule`
# element through the parent's print options: review of 7c5b334).
_OPAQUE_TYPES: tuple[type, ...] = (
    type, types.ModuleType, types.CodeType, types.FrameType, types.TracebackType,
    types.MethodDescriptorType, types.WrapperDescriptorType, types.GetSetDescriptorType,
    types.MemberDescriptorType,
)
_OPAQUE_SAGE = frozenset({
    ("sage.categories.category", "Category"),
    ("sage.structure.coerce_dict", "MonoDict"), ("sage.structure.coerce_dict", "TripleDict"),
    ("sage.categories.map", "Map"), ("sage.categories.action", "Action"),
})
# A cached function or method is looked into through what it wraps and the
# object it is bound to, not its cache of earlier answers (review of 7c5b334).
_CACHED_SAGE = frozenset({("sage.misc.cachefunc", "CachedFunction")})
# One with no arguments keeps a single answer, a dict among them, which is
# looked into whole (review of 6f7b2bf).
_SINGLE_ANSWER = frozenset({("sage.misc.cachefunc", "CachedMethodCallerNoArgs")})
# An expression's operator that stands for a function, judged as one (review
# of 6f7b2bf: `diff(F(x), x)`'s operator holds `F`).
_DERIVATIVE = frozenset({("sage.symbolic.operators", "FDerivativeOperator")})
# The verdict on each class reached, by id and checked by identity.
_KINDS: dict[int, tuple[type, str]] = {}
# A function is looked into through what it holds itself (its closure, its
# defaults, the object a method is bound to), never its globals, which are
# a module's namespace (review of #383).
_CYTHON_FUNCTIONS = frozenset({"cython_function_or_method", "fused_cython_function"})
_LEAF_TYPES: tuple[type, ...] = (int, float, complex, str, bytes, type(None))


def _is_sage_class(kind: type, names: frozenset[tuple[str, str]]) -> bool:
    """Is one of Sage's classes *names* gives in *kind*'s MRO, by identity?"""
    return any((_module_of(each), _QUALNAME_OF(each)) in names and _bound_where_it_says(each)
               for each in _MRO_OF(kind))


def _kind(kind: type) -> str:
    """"opaque", "cached" or "plain", for the values of class *kind*."""
    entry = _KINDS.get(id(kind))
    if entry is not None and entry[0] is kind:
        return entry[1]
    verdict = ("opaque" if issubclass(kind, _OPAQUE_TYPES) or _is_sage_class(kind, _OPAQUE_SAGE)
               else "single" if _is_sage_class(kind, _SINGLE_ANSWER)
               else "cached" if _is_sage_class(kind, _CACHED_SAGE) else "plain")
    _KINDS[id(kind)] = (kind, verdict)
    return verdict


def _opaque(value: object) -> bool:
    return _kind(type(value)) == "opaque"


def _leaf(value: object) -> bool:
    """A number or string of Python's or Sage's own, which holds nothing."""
    kind = type(value)
    if any(kind is leaf for leaf in _LEAF_TYPES) or kind is bool:
        return True
    return any(getattr(sys.modules.get(module), name, None) is kind
               for module, name in _SAGE_LEAVES)


_SAGE_LEAVES = (("sage.rings.integer", "Integer"), ("sage.rings.rational", "Rational"),
                ("sage.rings.real_mpfr", "RealNumber"))


def _function_contents(function: Any) -> list[Any]:
    """What a function holds itself: closure cells, defaults, keyword
    defaults, and for a builtin or Cython method the object it is bound to
    unless that is a module."""
    held: list[Any] = []
    for name in ("__closure__", "__defaults__"):
        found = getattr(function, name, None)
        if type(found) is tuple:
            held.extend(found)
    keywords = getattr(function, "__kwdefaults__", None)
    if type(keywords) is dict:
        held.extend(keywords.values())
    bound = getattr(function, "__self__", None)
    if bound is not None and not isinstance(bound, types.ModuleType):
        held.append(bound)
    return held


def _contents(value: object) -> list[Any]:
    """What *value* holds: what the collector sees (an object's slots and C
    fields, a container's items, its dict), and what it does not: a weak
    reference's referent, a numpy object array's items, and a symbolic
    expression's operands and the Python object a numeric one wraps
    (`SR(f)` keeps a `float` subclass as it is)."""
    kind = type(value)
    held: Any = value
    if kind is weakref.ReferenceType:
        return [held()]
    if (kind is types.FunctionType or kind is types.BuiltinFunctionType
            or (bool(_FLAGS_OF(kind) & _IMMUTABLE_TYPE)
                and _QUALNAME_OF(kind) in _CYTHON_FUNCTIONS)):
        return _function_contents(held)
    numpy = sys.modules.get("numpy")
    if numpy is not None and kind is getattr(numpy, "ndarray", None):
        # as Python objects: a structured array's records are `numpy.void`,
        # whose object fields the collector does not see (review of 7c5b334)
        return [numpy.ndarray.tolist(held)] if held.dtype.hasobject else []
    if numpy is not None and kind is getattr(numpy, "void", None):
        # and such a record on its own, `a[0]` (review of 6c0d623)
        return [numpy.void.item(held)] if held.dtype.hasobject else []
    verdict = _kind(kind)
    if verdict == "cached" or verdict == "single":
        # what it wraps, what it is bound to and the answers it keeps, which
        # `set_cache` can set; not the arguments they were asked for, which
        # caller code's objects may be where it asked a parent about them
        # (review of 6c0d623)
        cache = getattr(held, "cache", None)
        answers = (list(dict.values(cache)) if verdict == "cached" and isinstance(cache, dict)
                   else [cache])
        return [getattr(held, "f", None), getattr(held, "_instance", None), *answers]
    expression = getattr(sys.modules.get("sage.symbolic.expression"), "Expression", None)
    if expression is not None and kind is expression:
        if held.is_numeric():
            return [held.pyobject()]
        # and its function, unless that is certainly Sage's or Python's
        # (`sin`, or `function('y')`'s, which Sage defines when called): an
        # object of a class defined here prints the function's name as it
        # likes (review of 6c0d623)
        operator = held.operator()
        functions = [operator]
        if operator is not None and _is_sage_class(type(operator), _DERIVATIVE):
            functions.append(operator.function())
        mine = [function for function in functions if function is not None
                and not all(map(_spared, _MRO_OF(type(function))))]
        return [*held.operands(), *mine]
    return gc.get_referents(value)


def _held_inside(value: object) -> str | None:
    """What makes *value* hold caller code's object anywhere inside it, or
    None. The value itself is looked into whatever it is (a parent passed as
    an argument), what it holds unless it is opaque (`_opaque`)."""
    pending = _contents(value)
    # every object looked at stays alive until the walk ends: a symbolic
    # expression's operands are made afresh, and a freed one's id would pass
    # for a later one's (review of #383)
    seen: dict[int, object] = {id(value): value}
    looked = 0
    while pending:
        current = behind_super(pending.pop())
        if id(current) in seen or _leaf(current):
            continue
        seen[id(current)] = current
        if caller_made(current):
            return "it holds an object made here"
        if not _opaque(current):
            contents = _contents(current)
            if any(id(item) not in seen and not _leaf(item) for item in contents):
                looked += 1
                if looked > _INSIDE_LIMIT:
                    return f"it holds more than {_INSIDE_LIMIT} objects to look through"
            pending.extend(contents)
    return None


def check_text(where: str, value: object, grammar: Grammar, advice: str = "") -> None:
    """Refuse *value* unless its text reads as *grammar*'s kind of argument."""
    _refuse_caller_objects(where, value)
    text = value if isinstance(value, str) else str(value)
    problem = grammar.problem(text)
    if problem is None:
        return
    raise SecurityViolation(
        f"{where} written as {text[:60]!r} is not offered, because {problem}: SageMath "
        f"writes it into the source another interpreter runs, so it must read as "
        f"{grammar.what}.{' ' + advice if advice else ''}"
    )


def check_identifier(where: str, value: object) -> None:
    _refuse_caller_objects(where, value)
    text = value if isinstance(value, str) else str(value)
    if not text.isidentifier() or text in DENIED_NAMES:
        raise SecurityViolation(
            f"{where} written as {text[:60]!r} is not offered: SageMath writes it into "
            "the source another interpreter runs, so it must be a variable's name"
        )


_FUNCTION_OF = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\([A-Za-z_][A-Za-z0-9_]*\)")


def check_variable_or_function(where: str, value: object) -> None:
    """A dependent variable: `y`, or a function of the variable, `y(x)`."""
    _refuse_caller_objects(where, value)
    text = value if isinstance(value, str) else str(value)
    if not (text.isidentifier() or _FUNCTION_OF.fullmatch(text)):
        check_identifier(where, value)


def _each(where: str, value: object) -> Iterable[object]:
    """The items of a list or tuple, nested ones flattened. Each item is
    judged, but Sage may write `str()` of the list itself, so a list of a
    class caller code derived, whose `__repr__` is its own, is refused
    before its items are read (review of #373)."""
    if isinstance(value, (list, tuple)):
        _refuse_caller_objects(where, value)
        for item in value:
            yield from _each(where, item)
    else:
        yield value


def check_numbers(where: str, value: object) -> None:
    for item in _each(where, value):
        check_text(where, item, NUMBER)


# ---------------------------------------------------------------------------
# The namespace: functions caller code calls by name.


def _argument(args: tuple[Any, ...], kwds: dict[str, Any], index: int, name: str) -> Any:
    if name in kwds:
        return kwds[name]
    return args[index] if len(args) > index else None


def _desolve(args: tuple[Any, ...], kwds: dict[str, Any]) -> None:
    # desolve(de, dvar, ics=None, ivar=None, ...)
    ics, ivar = _argument(args, kwds, 2, "ics"), _argument(args, kwds, 3, "ivar")
    if ics is not None:
        check_numbers("An initial condition", ics)
    if ivar is not None:
        check_identifier("The independent variable", ivar)


def _desolve_laplace(args: tuple[Any, ...], kwds: dict[str, Any]) -> None:
    # desolve_laplace(de, dvar, ics=None, ivar=None)
    dvar = _argument(args, kwds, 1, "dvar")
    for item in _each("The dependent variable", dvar):
        check_variable_or_function("The dependent variable", item)
    _desolve(args, kwds)


def _desolve_rk4(args: tuple[Any, ...], kwds: dict[str, Any]) -> None:
    # desolve_rk4(de, dvar, ics=None, ivar=None, end_points=None, step=0.1, ...)
    # and desolve_system_rk4(des, vars, ics=None, ivar=None, end_points=None, step=0.1)
    _desolve(args, kwds)
    for index, name in ((4, "end_points"), (5, "step")):
        value = _argument(args, kwds, index, name)
        if value is not None:
            check_numbers("A bound or step", value)


def _desolve_rk4_single(args: tuple[Any, ...], kwds: dict[str, Any]) -> None:
    dvar = _argument(args, kwds, 1, "dvar")
    if dvar is not None:
        check_variable_or_function("The dependent variable", dvar)
    _desolve_rk4(args, kwds)


def _taylor(args: tuple[Any, ...], kwds: dict[str, Any]) -> None:
    # taylor(f, *args), which calls f.taylor(*args) inside Sage
    _expression_arguments(args, kwds)


def _factor(args: tuple[Any, ...], kwds: dict[str, Any]) -> None:
    # factor(n, ..., **kwds), which passes `dontfactor` on to Expression.factor
    _expression_dontfactor((), {"dontfactor": kwds.get("dontfactor")})


def _tuples(args: tuple[Any, ...], kwds: dict[str, Any]) -> None:
    # number_of_tuples(S, k, algorithm='naive') and its relatives; compared as
    # a str of Python's own, since a caller's answers `==` as it likes, once
    # here and again in Sage (review of #375)
    algorithm = _argument(args, kwds, 2, "algorithm")
    if type(algorithm) is not str:
        _refuse_caller_objects("The algorithm", algorithm)
    if algorithm == "gap":
        check_text("A set given to GAP", _argument(args, kwds, 0, "S"), NUMBER_LIST,
                   "algorithm='naive', the default, counts any set")


_NAMESPACE_RULES: dict[str, Callable[[tuple[Any, ...], dict[str, Any]], None]] = {
    "desolve": _desolve,
    "desolve_system": _desolve,
    "desolve_laplace": _desolve_laplace,
    "desolve_rk4": _desolve_rk4_single,
    "desolve_system_rk4": _desolve_rk4,
    "number_of_tuples": _tuples,
    "unordered_tuples": _tuples,
    "number_of_unordered_tuples": _tuples,
    # the functions that call a guarded Expression method inside Sage, where
    # the boundary does not see it (review of #372)
    "taylor": _taylor,
    "factor": _factor,
}
# The names guarded in the namespace: no vetted import or dotted spelling
# rebinds them to the module's unguarded object (`imports.GUARDED_NAMES`).
NAMESPACE_GUARDED = frozenset(_NAMESPACE_RULES)


# Each namespace guard and the function it guards, for the allowlist generator
# (`_sage_worker._unguarded`). Kept here, not on the guard, where caller code
# could read the original past the guard.
_ORIGINALS: weakref.WeakKeyDictionary[Any, Any] = weakref.WeakKeyDictionary()


def original_of(value: Any) -> Any:
    """The function behind a namespace guard, or *value* itself."""
    try:
        return _ORIGINALS.get(value, value)
    except TypeError:  # not weakly referenceable, so never a guard
        return value


def _guarded(original: Callable[..., Any],
             rule: Callable[[tuple[Any, ...], dict[str, Any]], None]) -> Callable[..., Any]:
    def call(*args: Any, **kwds: Any) -> Any:
        rule(args, kwds)
        return original(*args, **kwds)

    call.__name__ = getattr(original, "__name__", "call")
    call.__qualname__ = call.__name__
    call.__doc__ = getattr(original, "__doc__", None)
    call.sagemcp_guarded = True  # type: ignore[attr-defined]
    _ORIGINALS[call] = original
    return call


def guard_namespace(ns: dict[str, Any]) -> None:
    """Replace the namespace's functions that paste arguments into source.
    Also run on `sage.all`, whose names every tool's prelude star-imports
    into the session and `sage_eval` evaluates against, and after every
    reseal (review of #372)."""
    for name, rule in _NAMESPACE_RULES.items():
        original = ns.get(name)
        if callable(original) and not getattr(original, "sagemcp_guarded", False):
            ns[name] = _guarded(original, rule)


# ---------------------------------------------------------------------------
# Methods, judged where only caller code reaches them (the boundary).


def _bound(args: tuple[Any, ...], unbound: bool) -> tuple[Any, ...]:
    return args[1:] if unbound else args


def _dokchitser_coefficients(
    args: tuple[Any, ...], kwds: dict[str, Any], unpacked: bool = False
) -> None:
    # init_coeffs(v, cutoff=1, w=None, pari_precode='', ...); Sage unpacks a
    # tuple v with no w into all six, once (review of #372)
    v = _argument(args, kwds, 0, "v")
    if isinstance(v, tuple):
        # read here by index, by Sage by iterating (review of #374)
        _refuse_caller_objects("The arguments init_coeffs unpacks", v)
    if isinstance(v, tuple) and _argument(args, kwds, 2, "w") is None and not unpacked:
        _dokchitser_coefficients(v, {}, unpacked=True)
        return
    precode = _argument(args, kwds, 3, "pari_precode")
    # nothing but Sage's default: a caller's str answers truthiness as it
    # likes, empty here and a program when Sage asks (review of #375)
    if not (precode is None or (type(precode) is str and precode == "")):
        raise SecurityViolation(
            "pari_precode is not offered: it is a gp program, run as it is. Give the "
            "coefficients as a list, init_coeffs([1, -2, ...]), or as an expression in k"
        )
    for index, name in ((0, "v"), (2, "w")):
        value = _argument(args, kwds, index, name)
        if isinstance(value, str):
            check_text("An L-series coefficient", value, EXPRESSION)
        elif isinstance(value, (list, tuple)):  # each written into gp (final review of #372)
            for item in _each("An L-series coefficient", value):
                check_text("An L-series coefficient", item, NUMBER)


def _dokchitser_growth(args: tuple[Any, ...], kwds: dict[str, Any]) -> None:
    check_text("A coefficient growth", _argument(args, kwds, 0, "coefgrow"), EXPRESSION)


def _dokchitser_cost(args: tuple[Any, ...], kwds: dict[str, Any]) -> None:
    # cost(T=1), num_coeffs(T=1): `cflength(T)` in gp (review of #372)
    T = _argument(args, kwds, 0, "T")
    if T is not None:
        check_text("An L-series argument", T, NUMBER)


def _expression_variable(args: tuple[Any, ...], kwds: dict[str, Any]) -> None:
    # reduce_trig(var=None), partial_fraction(var=None), ...decomposition(var=None)
    var = _argument(args, kwds, 0, "var")
    if var is not None:
        check_identifier("The variable", var)


def _expression_dontfactor(args: tuple[Any, ...], kwds: dict[str, Any]) -> None:
    dontfactor = _argument(args, kwds, 0, "dontfactor")
    if dontfactor is None:  # not `or []`: a caller's object answers falsy (review of #375)
        return
    for item in _each("A variable not to factor over", dontfactor):
        check_identifier("A variable not to factor over", item)


def _expression_flags(args: tuple[Any, ...], kwds: dict[str, Any]) -> None:
    # expand_trig(full=False, half_angles=False, plus=True, times=True)
    for value in (*args, *kwds.values()):
        # by identity: `in` asks the value's own `__eq__` (review of #375)
        if not (value is True or value is False
                or (_whole_number_class(type(value)) and value in (0, 1))):
            raise SecurityViolation(
                f"expand_trig's options are True or False, not {str(value)[:40]!r}: "
                "SageMath writes them into the Maxima command"
            )


def _expression_arguments(args: tuple[Any, ...], kwds: dict[str, Any]) -> None:
    # taylor(*args), nintegral(x, a, b, ...): a string argument goes to Maxima as
    # text, and there it is a variable or a number (review of #372)
    for value in (*args, *kwds.values()):
        for item in _each("An argument", value):
            if isinstance(item, str):
                check_text("An argument", item, NUMBER)


# What a name `rename()` gives an object may hold: an object whose
# interpreter text is its printed form writes the name into GAP, Maxima, gp or
# Singular as it is (item 132). Letters, digits, spaces and the signs a
# mathematical name uses, nothing that ends a statement, opens a string or
# reaches Lisp; and not a comment's opener or end (`/*` in Maxima, gp and
# Singular, `//` in Singular: review of 30d17e7).
_NAME = re.compile(r"[\w .,()\[\]{}+\-*/^<>=|]*")
_NAME_COMMENTS = ("//", "/*", "*/")


def _rename(args: tuple[Any, ...], kwds: dict[str, Any]) -> _Settled:
    # rename(x=None): the name, or None to reset it
    name = _argument(args, kwds, 0, "x")
    if name is None:
        return None
    _refuse_caller_objects("A name", name)
    # the text once, as a plain str, and that text is what Sage stores: an
    # object's text can change between two readings (review of #381)
    text = str.__str__(name if type(name) is str else str(name))
    if not _NAME.fullmatch(text) or any(mark in text for mark in _NAME_COMMENTS):
        raise SecurityViolation(
            f"A name written as {text[:40]!r} is not offered: SageMath writes an object's "
            "name into the source other interpreters run, so it holds letters, digits, "
            "spaces and . , ( ) [ ] { } + - * / < > = | or a caret only, and no // /* or */"
        )
    return (text,), {}


# A rule's own copy of the arguments, which the method is then given, or None
# to give it the arguments as they came.
_Settled = tuple[tuple[Any, ...], dict[str, Any]] | None
_Rule = Callable[[tuple[Any, ...], dict[str, Any]], _Settled]
_METHOD_RULES: dict[tuple[str, str], dict[str, _Rule]] = {
    ("sage.structure.sage_object", "SageObject"): {"rename": _rename},
    ("sage.lfunctions.dokchitser", "Dokchitser"): {
        "init_coeffs": _dokchitser_coefficients,
        "set_coeff_growth": _dokchitser_growth,
        "cost": _dokchitser_cost,
        "num_coeffs": _dokchitser_cost,
    },
    ("sage.symbolic.expression", "Expression"): {
        "reduce_trig": _expression_variable,
        "trig_reduce": _expression_variable,  # Sage's alias (review of #372)
        "partial_fraction": _expression_variable,
        "partial_fraction_decomposition": _expression_variable,
        "factor": _expression_dontfactor,
        "expand_trig": _expression_flags,
        "trig_expand": _expression_flags,
        "taylor": _expression_arguments,
        "nintegral": _expression_arguments,
        "nintegrate": _expression_arguments,
    },
}


_GUARDED_METHODS = frozenset(name for rules in _METHOD_RULES.values() for name in rules)


# Classes whose private attributes caller code may neither read nor write: a
# Dokchitser L-series' `_gp_eval` runs its argument as a gp program, its
# `_gp_call_inst` and `_gp_set_inst` paste theirs into one (review of #372),
# and a copy replays the arguments `init_coeffs` stored in
# `_Dokchitser__init`, `pari_precode` among them (review of #373).
_PRIVATE_WITHHELD = frozenset({("sage.lfunctions.dokchitser", "Dokchitser")})


def behind_super(value: Any) -> Any:
    """What a read through `super()` is a read of: the object the proxy is
    bound to, or its class. `super(E, e).factor` was Sage's own method, past
    the rules looked up by `type(super(...))` (review of #373)."""
    if isinstance(value, super):
        # through `super`'s own descriptors: a subclass of caller code's can
        # answer `__self__` as it likes (review of 30d17e7)
        bound = _SUPER_SELF(value)
        return _SUPER_THISCLASS(value) if bound is None else bound
    return value


_SUPER_SELF = super.__dict__["__self__"].__get__
_SUPER_THISCLASS = super.__dict__["__thisclass__"].__get__


def guard_method(value: Any, name: str, method: Any) -> Any:
    """*method*, read as `value.name` by caller code, guarded if it writes its
    arguments into another interpreter's source."""
    value = behind_super(value)
    if name.startswith("_"):
        refuse_private(value, name)
        return method
    if name not in _GUARDED_METHODS:
        return method
    cls = value if isinstance(value, type) else type(value)
    for each in _MRO_OF(cls):
        key = (_module_of(each), _QUALNAME_OF(each))
        rules = _METHOD_RULES.get(key)
        if rules is not None and name in rules:
            return _checked(method, rules[name], isinstance(value, type))
    return method


def refuse_private(value: Any, name: str) -> None:
    """Refuse `value.name`, read or written, if *name* is private to a class
    in `_PRIVATE_WITHHELD`."""
    value = behind_super(value)
    cls = value if isinstance(value, type) else type(value)
    for each in _MRO_OF(cls):
        if (_module_of(each), _QUALNAME_OF(each)) in _PRIVATE_WITHHELD:
            raise SecurityViolation(
                f"{_QUALNAME_OF(each)}.{name} is not offered: its private attributes hold "
                "and send text to another interpreter as it is. Its public methods are "
                "offered"
            )


def _checked(method: Any, rule: _Rule, unbound: bool) -> Callable[..., Any]:
    def guarded(*args: Any, **kwds: Any) -> Any:
        settled = rule(_bound(args, unbound), kwds)
        if settled is not None:
            given, kwds = settled
            args = (*args[:1], *given) if unbound else given
        return method(*args, **kwds)

    return guarded


# ---------------------------------------------------------------------------
# Sage's own methods, guarded where Sage's own strings pass the grammar.


def _patch(owner: Any, attribute: str, wrap: _Wrap) -> None:
    current = getattr(owner, attribute)
    if not getattr(current, "sagemcp_guarded", False):
        guarded = wrap(current)
        guarded.sagemcp_guarded = True  # type: ignore[attr-defined]
        setattr(owner, attribute, guarded)


def _permutation_group_init(original: Callable[..., Any]) -> Callable[..., Any]:
    def __init__(self: Any, gens: Any = None, gap_group: Any = None, *args: Any,
                 **kwds: Any) -> None:
        if isinstance(gap_group, str):
            check_text("A GAP group", gap_group, GAP_GROUP,
                       "Build it in Sage: PermutationGroup(['(1,2,3)', '(1,2)']), "
                       "SymmetricGroup(4), PSL(2, 7)")
        original(self, gens, gap_group, *args, **kwds)

    return __init__


def _semidirect_product(original: Callable[..., Any]) -> Callable[..., Any]:
    def semidirect_product(self: Any, N: Any, mapping: Any, check: bool = True) -> Any:
        if check is not True:  # a caller's object answers truthiness twice (review of #375)
            # unchecked, Sage writes the generators into a GAP command and
            # hands GAP each automorphism's images (review of #372)
            check_text("A generator list", mapping[0], PERMUTATIONS)
            for alpha in mapping[1]:
                for generator in N.gens():
                    _sage_permutation("An automorphism's image", alpha(generator))
        return original(self, N, mapping, check)

    return semidirect_product


def _sage_permutation(where: str, value: object) -> None:
    """A permutation of Sage's own, which converts to GAP as one."""
    if not _module_of(type(value)).startswith("sage."):
        raise SecurityViolation(
            f"{where} must be a SageMath permutation, not {type(value).__name__}: SageMath "
            "hands it to GAP"
        )
    check_text(where, value, PERMUTATIONS)


def _cyclotomic(original: Callable[..., Any]) -> Callable[..., Any]:
    def _element_constructor_(self: Any, elt: Any) -> Any:
        if isinstance(elt, str):
            check_text("A cyclotomic number", elt, CYCLOTOMIC,
                       "Write it in Sage: E(5) + E(7)")
        return original(self, elt)

    return _element_constructor_


def _whole_number_class(kind: type) -> bool:
    """Is *kind* `int`, `bool` or Sage's `Integer`, itself (by identity)?"""
    integer = getattr(sys.modules.get("sage.rings.integer"), "Integer", None)
    return kind is int or kind is bool or (integer is not None and kind is integer)


def _whole(where: str, value: object) -> None:
    # by the class itself, not its name: a class caller code calls `Integer`
    # prints what it likes (review of #372), and three-argument `type()` sets
    # its module too (review of #375)
    # by identity: `kind in (int, bool)` asks a caller's metaclass `__eq__`
    if value is not None and not _whole_number_class(type(value)):
        raise SecurityViolation(
            f"{where} must be a whole number, not {str(value)[:40]!r}: SageMath writes "
            "it into the PARI command it runs"
        )


def _simon(original: Callable[..., Any]) -> Callable[..., Any]:
    def simon_two_descent(E: Any, verbose: Any = 0, lim1: Any = None, lim3: Any = None,
                          limtriv: Any = None, maxprob: Any = 20, limbigprime: Any = 30,
                          known_points: Any = None) -> Any:
        for name, value in (("verbose", verbose), ("lim1", lim1), ("lim3", lim3),
                            ("limtriv", limtriv), ("maxprob", maxprob),
                            ("limbigprime", limbigprime)):
            _whole(f"simon_two_descent's {name}", value)
        return original(E, verbose, lim1, lim3, limtriv, maxprob, limbigprime, known_points)

    return simon_two_descent


def _singular_options(original: Callable[..., Any]) -> Callable[..., Any]:
    def _groebner_basis_singular_raw(self: Any, *args: Any, **kwds: Any) -> Any:
        for name in kwds:
            check_identifier("A Singular option", name)
        return original(self, *args, **kwds)

    return _groebner_basis_singular_raw


def _dokchitser_number(*raw: tuple[int, str]) -> _Wrap:
    """A string argument reaches gp as text; so does any value in the *raw*
    positions, which Sage writes into gp as `str()` of it (final review of
    #372: `check_functional_equation(function('f')(2))` sent `checkfeq(f(2))`).
    The point itself (`s`, `a`) is converted to a complex number first, so
    `L(zeta(3))` and `L(AA(2).sqrt())` stay offered."""

    def wrap(original: Callable[..., Any]) -> Callable[..., Any]:
        def method(self: Any, *args: Any, **kwds: Any) -> Any:
            # every string, a bare name too: gp calls `quit` or `input` with no
            # parentheses (review of #373); a name the grammar admits passes,
            # `taylor_series`' `var='z'` among them
            for value in (*args, *kwds.values()):
                if isinstance(value, str):
                    check_text("An L-series argument", value, NUMBER)
            for index, name in raw:
                value = _argument(args, kwds, index, name)
                if value is not None and not isinstance(value, str):
                    for item in _each("An L-series argument", value):
                        check_text("An L-series argument", item, NUMBER)
            return original(self, *args, **kwds)

        return method

    return wrap


def _dokchitser_limits(original: Callable[..., Any]) -> Callable[..., Any]:
    """`init_coeffs` writes its last two arguments into gp as
    `MaxImaginaryPart = %s` and `MaxAsympCoeffs = %s`; Sage forwards a
    caller's from `lseries(...)`, past the boundary, so they are checked here,
    on every route (final review of #372). Sage itself passes numbers."""

    def init_coeffs(self: Any, v: Any, *args: Any, **kwds: Any) -> Any:
        given: tuple[Any, ...] = (v, *args)
        named = kwds
        if isinstance(v, tuple):
            # read here by index, by Sage by iterating (review of #374)
            _refuse_caller_objects("The arguments init_coeffs unpacks", v)
        if isinstance(v, tuple) and _argument(given, kwds, 2, "w") is None:
            # Sage unpacks it into all six, over any keyword given beside it
            given, named = v, {}
        for index, name in ((4, "max_imaginary_part"), (5, "max_asymp_coeffs")):
            value = _argument(given, named, index, name)
            if value is not None:
                check_text("An L-series limit", value, NUMBER)
        return original(self, v, *args, **kwds)

    return init_coeffs


# What `gp()` writes into a new gp process as `conductor = %s` and the like.
_DOKCHITSER_PARAMETERS = ("prec", "conductor", "gammaV", "weight", "eps", "poles", "residues")


def _dokchitser_gp(original: Callable[..., Any]) -> Callable[..., Any]:
    """Caller code may assign an L-series' public attributes, and a copy
    starts a gp of its own from them (final review of #372): they are checked
    where gp is given them. Sage's own are numbers, lists of numbers and
    `'automatic'`. Every gp call an L-series makes goes through gp(), so an
    L-series of a class caller code derived is refused here too."""

    def gp(self: Any) -> Any:
        if _defined_here(type(self)):
            # its methods and properties are the caller's, and read twice: once
            # here, again when gp() writes them (review of #373)
            raise SecurityViolation(
                "An L-series of a class defined here is not offered: its gp process "
                "would run what that class's attributes say. Use SageMath's own L-series"
            )
        for name in _DOKCHITSER_PARAMETERS:
            for item in _each("An L-series parameter", getattr(self, name, None)):
                if item is not None:
                    check_text("An L-series parameter", item, NUMBER)
        return original(self)

    return gp


def _vectorspace_ring(original: Callable[..., Any]) -> Callable[..., Any]:
    """`normalize_args_vectorspace`, which `GL`, `SL`, `Sp`, `GO` and `GU`
    take their ring from: `GL` formats `ring._gap_init_()` into the GAP
    command it runs, so the ring must not be caller code's (item 132)."""

    def normalize_args_vectorspace(*args: Any, **kwds: Any) -> Any:
        degree, ring = original(*args, **kwds)
        _refuse_caller_objects("A matrix group's ring", ring)
        # one of Sage's rings, not any object of Sage's: a graph's or a
        # word's GAP text is its printed form, which a name or letters given
        # to it choose (review of e2d9ad7)
        rings = getattr(sys.modules.get("sage.categories.rings"), "Rings", None)
        if rings is None or ring not in rings():
            raise SecurityViolation(
                f"A matrix group's ring must be a SageMath ring, not {type(ring).__name__}: "
                "SageMath writes it into the GAP command it runs"
            )
        return degree, ring

    return normalize_args_vectorspace


def _declared_variable(original: Callable[..., Any]) -> Callable[..., Any]:
    """`GenericDeclaration.__init__`: `assume(x, 'integer')` writes
    `x._maxima_init_()` into Maxima's `declare` (item 132)."""

    def __init__(self: Any, var: Any, assumption: Any) -> None:
        _refuse_caller_objects("An assumption's variable", var)
        # a symbolic expression, whose Maxima text the guarded converter
        # writes, not any object of Sage's that prints what it was given
        # (review of e2d9ad7)
        expression = getattr(sys.modules.get("sage.symbolic.expression"), "Expression", None)
        if expression is None or type(var) is not expression:
            raise SecurityViolation(
                f"An assumption's variable must be a symbolic variable, not "
                f"{type(var).__name__}: SageMath writes it into Maxima's declare"
            )
        # and the feature a plain string, which `declare(%s, %s)` writes as
        # it is: a subclass's `__eq__` passes Sage's check of the name and its
        # `__str__` chooses the text (review of 0e4b1d4)
        if type(assumption) is not str:
            raise SecurityViolation(
                "An assumption's feature must be a string such as 'integer': SageMath "
                "writes it into Maxima's declare"
            )
        original(self, var, assumption)

    return __init__


def _parallel_backend(original: Callable[..., Any]) -> Callable[..., Any]:
    """`Parallel.__init__`, which `@parallel(...)` builds: the
    `'multiprocessing'` backend sends the function to its workers as text it
    unpickles, which the evaluation gate refuses (`unpickle_function`), and
    takes its locks from POSIX shared memory. Sage's fork backend, which a
    plain `@parallel` uses, gives the same `((args, kwds), result)` pairs, so
    the one runs as the other; a function that raises raises with either
    (Sage 10.10 and 11.0)."""

    def __init__(self: Any, p_iter: Any = "fork", ncpus: Any = None, **kwds: Any) -> None:
        if type(p_iter) is str and p_iter == "multiprocessing":
            p_iter = "fork"
        original(self, p_iter, ncpus, **kwds)

    return __init__


def _option_value(original: Callable[..., Any]) -> Callable[..., Any]:
    """`GlobalOptions.__setitem__`, which `options.name = v` and
    `options(name=v)` both reach: Sage checks a value's kind (`isinstance(v,
    str)`), and a caller's `str` subclass then chose the text Sage builds
    from it (review of #376)."""

    def __setitem__(self: Any, option: Any, value: Any) -> Any:
        if _planted(value):
            raise SecurityViolation(
                f"An option's value is not offered as an object of a class defined here: "
                f"SageMath builds text from it. Give {option!s:.40} a plain string or number"
            )
        return original(self, option, value)

    return __setitem__


_Wrap = Callable[[Callable[..., Any]], Callable[..., Any]]
_SAGE_PATCHES: tuple[tuple[str, str, str, _Wrap], ...] = (
    ("sage.groups.perm_gps.permgroup", "PermutationGroup_generic", "__init__",
     _permutation_group_init),
    ("sage.groups.perm_gps.permgroup", "PermutationGroup_generic", "semidirect_product",
     _semidirect_product),
    ("sage.rings.universal_cyclotomic_field", "UniversalCyclotomicField",
     "_element_constructor_", _cyclotomic),
    ("sage.schemes.elliptic_curves.gp_simon", "", "simon_two_descent", _simon),
    ("sage.rings.polynomial.multi_polynomial_ideal", "MPolynomialIdeal",
     "_groebner_basis_singular_raw", _singular_options),
    ("sage.lfunctions.dokchitser", "Dokchitser", "__call__",
     _dokchitser_number((1, "c"))),
    ("sage.lfunctions.dokchitser", "Dokchitser", "derivative",
     _dokchitser_number((1, "k"))),
    ("sage.lfunctions.dokchitser", "Dokchitser", "taylor_series",
     _dokchitser_number((1, "k"))),
    ("sage.lfunctions.dokchitser", "Dokchitser", "check_functional_equation",
     _dokchitser_number((0, "T"))),
    ("sage.lfunctions.dokchitser", "Dokchitser", "init_coeffs", _dokchitser_limits),
    ("sage.lfunctions.dokchitser", "Dokchitser", "gp", _dokchitser_gp),
    ("sage.structure.global_options", "GlobalOptions", "__setitem__", _option_value),
    ("sage.parallel.decorate", "Parallel", "__init__", _parallel_backend),
    ("sage.symbolic.assumptions", "GenericDeclaration", "__init__", _declared_variable),
    *(("sage.groups.matrix_gps." + module, "", "normalize_args_vectorspace", _vectorspace_ring)
      for module in ("named_group", "linear", "symplectic", "orthogonal", "unitary")),
)


def install(ns: dict[str, Any]) -> None:
    """Guard the namespace's functions, `sage.all`'s and Sage's methods.
    Again, on a reset."""
    _guard_dynamic_classes()
    _record_unbound_classes()
    guard_namespace(ns)
    try:
        import sage.all
    except ImportError:
        pass
    else:
        guard_namespace(vars(sage.all))
    for module_name, class_name, attribute, wrap in _SAGE_PATCHES:
        try:
            module = importlib.import_module(module_name)
        except ImportError:
            continue
        owner = getattr(module, class_name, None) if class_name else module
        if owner is not None and hasattr(owner, attribute):
            _patch(owner, attribute, wrap)
