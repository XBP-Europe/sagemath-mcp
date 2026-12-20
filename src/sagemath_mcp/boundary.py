"""The runtime boundary around objects that belong to another interpreter.

Some offered methods hand back an object owned by another interpreter rather than
a Sage value: `E.pari_curve()` a PARI `Gen`, `G.gap()` a libgap `GapElement`,
`x._maxima_()` a Maxima interface element, `x._sympy_()` a SymPy expression. The
validator judges source text, and none of those spellings names anything it
refuses -- but each object is a door into its interpreter:

- a `GapElement` resolves any attribute name by *evaluating it as GAP code*, so
  `hasattr(G.gap(), "...")` was GAP source evaluated from a string;
- a PARI `Gen`'s methods are GP functions, including ones that read the
  environment and write files, and a Python string meeting one in arithmetic is
  parsed and evaluated as GP;
- an interface element evaluates a string operand in its program, and Maxima's
  `system()` is a shell;
- SymPy turns a string argument into code with `eval`.

The attribute rules cannot see any of this, because the dangerous name is chosen
at runtime or is not a name at all. So the check moves to runtime, where the
type is known: after validation, `guard_tree` rewrites the code the worker is
about to compile so that

- every value a call, an attribute read, a subscript, a `for` loop or a `match`
  produces passes through `hold`, which replaces an interpreter object with an
  inert `InterpreterView` -- it prints as the object does, and refuses every
  other use -- and refuses a container holding one;
- an attribute read (`attribute`) refuses an interpreter object, a view or an
  interpreter class as its object, before holding what it read;
- a method referenced rather than called (`map(type(E).pari_curve, curves)`) is
  wrapped by `attribute_reference`, so what it returns is held too;
- `"{0.attr}".format(...)`, which reads an attribute by a name in a runtime
  string, is refused where `.format` is read.

The guards are bound under names that are not Python identifiers (`sagemcp.hold`),
so caller code cannot spell them, and `var()`, ring generators and every other
name-injecting helper refuse them. See REVIEW_ACTIONS.md item 112.

The same hold covers objects that belong to no other interpreter but write
files wherever they are told (item 114): the `TikzPicture` that `G.tikz()`
returns -- `tex(filename)` wrote one, and `pdf`/`png`/`svg`/`dvi` run the TeX
toolchain and write theirs -- a matplotlib figure's canvas, whose
`print_figure(filename)` wrote a PNG, and the `Animation` a word path's
`.animate()` returns, whose `apng(savefile=...)` wrote one. Neither method name is one the attribute
rules know. The figure itself is not held: the plot tools build one and render
it through guarded code, and its own `savefig` is refused by name.

Modules are held too (item 117). A module hands out everything it imported, and
the boundary used to pass every one: an array's `.ctypes._ctypes` was the live
`ctypes` module. Now a module reaches caller code only when caller code is
offered it by name anyway -- Sage's own (`codes`, `designs`, `groups`, ...),
`math` and `operator` -- and numpy's ctypes interface and every ctypes object
are held by class. So are the raw SQLite connection and cursor any of Sage's SQL
databases hands out (item 118), which ran any SQL: `ATTACH` created a file at any
path.

This module imports nothing from Sage: interpreter classes are recognised by
the module and name of a class in the value's MRO, so the table matches a class
whether or not its module has been imported yet, and the unit suite can exercise
all of it with stand-ins.
"""

from __future__ import annotations

import ast
import operator
import string
import sys
import types
from collections.abc import Callable, Iterator
from typing import Any, cast

from .arguments import (
    INTERFACE_HOOKS,
    behind_super,
    guard_method,
    made_here,
    refuse_hooks_if_made_here,
    refuse_private,
)
from .conversions import check_name
from .policy import SecurityViolation
from .scrub_catalog import DANGEROUS_SAGE_MODULES

# (module, class name) -> the interpreter the class is a handle on, or what else
# makes its values unsafe to hand out. A class matches when it or any class in
# its MRO is listed, so a subclass Sage defines later is covered.
INTERPRETER_CLASSES: dict[tuple[str, str], str] = {
    ("cypari2.gen", "Gen"): "PARI",
    ("cypari2.pari_instance", "Pari"): "PARI",
    ("sage.libs.gap.element", "GapElement"): "GAP",
    ("sage.libs.gap.libgap", "Gap"): "GAP",
    ("sage.interfaces.interface", "Interface"): "interface",
    ("sage.interfaces.interface", "InterfaceElement"): "interface",
    ("sage.interfaces.interface", "InterfaceFunction"): "interface",
    ("sage.interfaces.interface", "InterfaceFunctionElement"): "interface",
    # `x.maxima_methods()`. Listed under `sage.interfaces.maxima_abstract` until
    # item 115: no such class lives there, so the entry matched nothing.
    ("sage.symbolic.maxima_wrapper", "MaximaWrapper"): "interface",
    ("sage.libs.ecl", "EclObject"): "ECL",
    ("sympy.core.basic", "Basic"): "SymPy",
    # Item 114: not interpreters, but each writes files where it is told.
    ("sage.misc.latex_standalone", "Standalone"): "LaTeX document",
    ("matplotlib.backend_bases", "FigureCanvasBase"): "matplotlib canvas",
    # The bare `animate` is scrubbed, but a word path's `.animate()` returns one.
    ("sage.plot.animate", "Animation"): "animation",
    # Item 116: `SAT(solver='kissat', filename=..., command=...)`. Calling it
    # writes the problem to `filename` and runs `command` through Popen. The
    # in-process solvers (`SAT()`, `SAT(solver='LP')`) are not DIMACS.
    ("sage.sat.solvers.dimacs", "DIMACS"): "external SAT solver",
    # Item 117: numpy's ctypes interface (`a.ctypes`). Its `_ctypes` is the live
    # `ctypes` module and its `shape` a ctypes array; any ctypes object reaches
    # raw memory. Their common base `_CData` is not exported, so its six exported
    # subclasses are listed; a unit test fails if Python adds a seventh.
    ("numpy._core._internal", "_ctypes"): "ctypes",
    ("_ctypes", "_SimpleCData"): "ctypes",
    ("_ctypes", "Array"): "ctypes",
    ("_ctypes", "Structure"): "ctypes",
    ("_ctypes", "Union"): "ctypes",
    ("_ctypes", "_Pointer"): "ctypes",
    ("_ctypes", "CFuncPtr"): "ctypes",
    # Item 118: what `get_cursor()` and `get_connection()` hand out on any of
    # Sage's SQL databases, its graph database included. A cursor runs any SQL
    # -- `ATTACH` creates a file anywhere -- and a connection can switch on
    # loading native extensions.
    ("sqlite3", "Connection"): "SQLite connection",
    ("sqlite3", "Cursor"): "SQLite connection",
}

# The kind of a module caller code is not offered by name (item 117). Modules
# are judged by name, not class, so this kind is not in the table above.
MODULE_KIND = "module"
# The modules from outside Sage that caller code is offered by name: the
# allowlist generator's `_SAFE_MODULE_NAMES`. Sage's own modules are offered as
# a family (`codes`, `designs`, `groups`, ...); nothing an offered name reaches
# one attribute further is a module from outside Sage.
_OFFERED_MODULES = frozenset({"math", "operator"})

# Item 119. A module's namespace holds what it imported as well as what it
# defines, and most offered modules are lazy-import proxies that forward to one.
# `lattice_polytope.Popen` was `subprocess.Popen`; `type(codes)` was the lazy
# importer's class, which binds any attribute of any module.
IMPORTED_KIND = "imported name"
LAZY_IMPORTER_KIND = "lazy importer"
# Sage's lazy-import proxy, matched like the classes above. Its instances are
# judged by what they stand for; the class itself is withheld.
_LAZY_IMPORT = ("sage.misc.lazy_import", "LazyImport")
# Sage modules whose values are not handed out: those the namespace scrub
# removes names from, with their submodules, and the external interfaces it
# removes (`sage.interfaces`, third review of #363). With the root package and
# `sage.all`, which reach every module, they are not handed out as modules either.
_DANGEROUS_ORIGINS = frozenset({*DANGEROUS_SAGE_MODULES, "sage.interfaces"})
_DANGEROUS_PREFIXES = tuple(f"{name}." for name in _DANGEROUS_ORIGINS)

# Item 120. The interpreter's own frames, code objects and tracebacks: inside a
# running generator, `me.gi_frame.f_back.f_back.f_builtins` was the worker's real
# builtins. None of them can be subclassed, so they are matched by identity.
INTERNALS_KIND = "interpreter internals"
_INTERNAL_TYPES: dict[type, str] = {
    types.FrameType: INTERNALS_KIND,
    types.CodeType: INTERNALS_KIND,
    types.TracebackType: INTERNALS_KIND,
}
# A module's or a function's globals -- a Cython function's `func_globals` --
# holds `__builtins__` and every name the module imported.
NAMESPACE_KIND = "namespace"
# Where a value read off one of Sage's modules may come from outside Sage. Each
# was found among the names the offered modules import, and is harmless;
# anything else (`subprocess`, `io`, `copyreg`) is withheld. `builtins` is
# judged apart: its classes and data are ordinary, its functions (`eval`) not.
_VETTED_ORIGINS = frozenset({
    "math", "cmath", "operator", "_operator", "copy", "functools", "_functools",
    "collections", "warnings", "_warnings", "ppl",
})

# Functions that copy attributes from one object onto another by name, and by
# default a module's whole namespace: `update_wrapper(c, m)` put `m`'s imports
# on `c`, where a read is no longer one off a module (item 124). functools is
# vetted, so these are named; Sage's `sage_wraps` calls them.
_ATTRIBUTE_COPIERS = frozenset({
    ("functools", "update_wrapper"), ("functools", "wraps"),
    ("sage.misc.decorators", "sage_wraps"),
})

# Why each kind is withheld, and what to use instead. The subject of a refusal
# says what was refused; the advice is the part that ends the exchange.
_WHY: dict[str, str] = {
    "PARI": "A PARI object runs PARI's own commands, which read the environment "
            "and files",
    "GAP": "A GAP object evaluates GAP code, which reaches files and other programs",
    "interface": "An interface object runs commands in an external program, which "
                 "can reach the shell",
    "ECL": "An ECL object evaluates Lisp, which can reach files and the shell",
    "SymPy": "A SymPy object evaluates strings as Python code",
    "LaTeX document": "A LaTeX document object (what .tikz() returns) writes files "
                      "wherever it is told and runs the TeX toolchain",
    "matplotlib canvas": "A matplotlib canvas writes image files wherever it is told",
    "animation": "An animation object writes image and video files wherever it is "
                 "told and runs external encoders",
    "external SAT solver": "An external SAT solver object writes its problem to any file "
                           "it is given and runs a program the caller can name",
    MODULE_KIND: "A module object hands out everything it holds, and the modules "
                 "caller code is not offered by name include ctypes, os and subprocess",
    "ctypes": "numpy's ctypes interface (an array's .ctypes) and ctypes objects reach "
              "raw memory and native libraries",
    "SQLite connection": "A raw SQLite connection or cursor runs any SQL, which creates "
                         "and writes database files at any path, and can load native "
                         "extensions",
    IMPORTED_KIND: "A module also holds the names it imported, and only the mathematics "
                   "in it is handed out",
    LAZY_IMPORTER_KIND: "Sage's lazy importer binds any attribute of any module to a "
                        "name, os.system included",
    INTERNALS_KIND: "A frame, code or traceback object reaches the interpreter running "
                    "this server, its real builtins included",
    NAMESPACE_KIND: "A module's namespace holds its real builtins and every name it "
                    "imported",
}
_ADVICE: dict[str, str] = {
    "PARI": "the Sage object's own methods call PARI for you: E.conductor(), "
            "E.an(10), K.discriminant(), K.class_number(), factor(n)",
    "GAP": "the group's own methods call GAP for you: G.order(), G.is_abelian(), "
           "G.conjugacy_classes_representatives(), G.character_table()",
    "interface": "the Sage functions call it for you: integrate(), solve(), "
                 "limit(), simplify_full()",
    "ECL": "the Sage functions that use it call it for you: integrate(), solve(), "
           "limit()",
    "SymPy": "SageMath does the same natively: simplify(), integrate(), solve(), "
             "series()",
    "LaTeX document": "print it to read its LaTeX source, or use latex(obj) for the "
                      "LaTeX of any Sage object",
    "matplotlib canvas": "the figure itself stays usable, and the plot tools "
                         "(plot_expression, plot3d_expression, plot_multi_expression) "
                         "return the rendered image",
    "animation": "the plot tools (plot_expression, plot_multi_expression) return "
                 "single rendered images",
    "external SAT solver": "SAT() and SAT(solver='LP') solve in-process: "
                           "s = SAT(); s.add_clause((1, 2)); s()",
    MODULE_KIND: "use what Sage offers by name; the modules among it -- Sage's catalogs "
                 "such as codes, designs and groups, and math and operator -- work as "
                 "before",
    "ctypes": "the array's own values are offered: a.tolist(), a.shape, a.dtype, "
              "a.sum(), or matrix(a) to compute with it in Sage",
    "SQLite connection": "Sage's databases answer through their own methods: "
                         "GraphQuery(display_cols=['graph6'], num_vertices=4)"
                         ".query_results(), CremonaDatabase().elliptic_curve('11a1')",
    IMPORTED_KIND: "use the module's mathematics, such as "
                   "lattice_polytope.LatticePolytope(points) or codes.HammingCode(GF(2), 3), "
                   "or the name where Sage offers it directly",
    LAZY_IMPORTER_KIND: "a lazily imported name works as it is: codes.HammingCode(GF(2), 3) "
                        "resolves when it is used",
    INTERNALS_KIND: "a generator's values are offered: next(g), list(g), for x in g",
    NAMESPACE_KIND: "use the names Sage offers directly, or the module's own "
                    "mathematics by attribute",
}

# Kinds whose `str()` is a fuller text than their repr, kept for printing. Sage's
# `Standalone._repr_` shows a long document's first and last ten lines; the
# nodes and edges of a TikZ picture are the middle, which `print(t)` gave in
# full before item 114 held it.
_PRINTED_IN_FULL = frozenset({"LaTeX document"})

# Names the guards are bound under. A dot makes each one an impossible identifier:
# no caller spelling reaches it, and var(), ring generators and every other
# injection helper refuse it.
HOLD = "sagemcp.hold"
ATTRIBUTE = "sagemcp.attribute"
ATTRIBUTE_REFERENCE = "sagemcp.attribute_reference"
REACH = "sagemcp.reach"
STORE = "sagemcp.store"
ITERATE = "sagemcp.iterate"
AUGMENT = "sagemcp.augment"
AUGMENT_ITEM = "sagemcp.augment_item"
SLICE = "sagemcp.slice"

# Verdicts cached per class; anything else in the cache is the kind of an
# interpreter class (a str). Small ints, compared with `is` on the hot path:
# CPython keeps one object for each.
_CLEAN = 0       # an ordinary value
_CONTAINER = 1   # a builtin container: look inside
_CLASS = 2       # a class: is it an interpreter class?
_ROUTINE = 3     # a function or method: what it returns needs holding
_VIEW = 4        # an InterpreterView
_MODULE = 5      # a module: judged by its name, value by value
_LAZY = 6        # a lazy-import proxy: judged by what it stands for

# By id, with the class kept and compared by identity: a class's hash and
# equality are its metaclass's to define, and caller code can make the
# metaclass, so a class keyed by itself could take another's entry, or write
# over it (item 131).
_VERDICTS: dict[int, tuple[type, Any]] = {}


def _verdict_of(cls: type) -> Any:
    """The cached verdict for values of type *cls*, or None."""
    entry = _VERDICTS.get(id(cls))
    return entry[1] if entry is not None and entry[0] is cls else None


# Types whose values a container may hold without a closer look: everything
# that is neither an interpreter object, a container nor a class. By id, as
# the verdicts are, which keep each class alive (item 131).
_HARMLESS: set[int] = set()

_CONTAINER_TYPES: tuple[type, ...] = (
    list, tuple, dict, set, frozenset,
    type({}.keys()), type({}.values()), type({}.items()),
)
# Iterated as they are: their contents were held when they were produced. By
# id (built-in types live as long as the process): membership asks a class's
# metaclass `__eq__`, so a caller's class could pass for `list` (item 131).
_PLAIN_ITERABLES: frozenset[int] = frozenset(
    map(id, (list, tuple, dict, set, frozenset, str, bytes, bytearray, range,
             type({}.keys()), type({}.values()), type({}.items())))
)
_ROUTINE_TYPES: tuple[type, ...] = (
    types.FunctionType, types.MethodType, types.BuiltinFunctionType,
    types.MethodWrapperType, types.MethodDescriptorType,
    types.WrapperDescriptorType, types.ClassMethodDescriptorType,
)
# Callables that are methods without being one of the types above: Cython's
# functions, and Sage's cached methods, which most Sage methods are.
_ROUTINE_CLASS_NAMES = frozenset({
    "cython_function_or_method", "fused_cython_function",
    "CachedMethodCaller", "CachedMethodCallerNoArgs", "CachedFunction",
    "CachedInParentMethod", "CachedSpecialMethod", "WeakCachedFunction",
})
_FORMAT_METHODS = frozenset({"format", "format_map"})
_FORMATTER = string.Formatter()
_MAX_SHOWN = 80

# Read through `type`'s own descriptors, so a metaclass cannot answer for them.
_MODULE_OF = type.__dict__["__module__"].__get__
_QUALNAME_OF = type.__dict__["__qualname__"].__get__
_NAME_OF = type.__dict__["__name__"].__get__
_MRO_OF = type.__dict__["__mro__"].__get__
_DICT_OF = type.__dict__["__dict__"].__get__
# A module's own namespace, read through `ModuleType`'s descriptor: the name a
# module was made with, which a subclass cannot answer for.
_MODULE_DICT_OF: Callable[[types.ModuleType], dict[str, Any]] = (
    vars(types.ModuleType)["__dict__"].__get__
)


def _is_sage(name: str) -> bool:
    return name == "sage" or name.startswith("sage.")


def _dangerous(origin: str) -> bool:
    return origin in _DANGEROUS_ORIGINS or origin.startswith(_DANGEROUS_PREFIXES)


def _module_kind(module: types.ModuleType) -> str | None:
    """None for a module caller code is offered; otherwise MODULE_KIND.

    Sage's modules are, but not the root package or `sage.all`, which reach every
    module (`lattice_polytope.sage` was the root, item 119), nor a dangerous one.
    """
    name = _MODULE_DICT_OF(module).get("__name__")
    if isinstance(name, str):
        if name in _OFFERED_MODULES:
            return None
        withheld = name in ("sage", "sage.all") or name.startswith("sage.all__")
        if _is_sage(name) and not withheld and not _dangerous(name):
            return None
    return MODULE_KIND


def _resolved(proxy: Any) -> Any:
    """What a lazy-import proxy stands for, or the proxy if it cannot say."""
    try:
        return proxy._get_object()
    except Exception:
        return proxy


def is_module(value: Any) -> bool:
    """Is *value* a module, or a lazy-import proxy that stands for one?"""
    if _verdict(value) is _LAZY:
        value = _resolved(value)
    return isinstance(value, types.ModuleType)


def _classify(cls: type) -> Any:
    """The verdict for values of type *cls*, computed once and cached. A class
    caller code made refuses every interface hook from the first value of it
    held here, however the class itself came to be: inside a builtin's call,
    or unpacked from one, it never passed `hold` (review of #381)."""
    refuse_hooks_if_made_here(cls)
    verdict: Any = next((kind for internal, kind in _INTERNAL_TYPES.items()
                         if internal is cls), _CLEAN)
    if verdict is not _CLEAN:
        _VERDICTS[id(cls)] = (cls, verdict)
        return verdict
    for base in _MRO_OF(cls):
        key = (_MODULE_OF(base), _QUALNAME_OF(base))
        kind = INTERPRETER_CLASSES.get(key)
        if kind is not None:
            verdict = kind
            break
        if key == _LAZY_IMPORT:
            verdict = _LAZY
            break
    else:
        if cls is InterpreterView:
            verdict = _VIEW
        elif issubclass(cls, types.ModuleType):
            verdict = _MODULE
        elif issubclass(cls, type):
            verdict = _CLASS
        elif issubclass(cls, _CONTAINER_TYPES):
            verdict = _CONTAINER
        elif issubclass(cls, _ROUTINE_TYPES) or _NAME_OF(cls) in _ROUTINE_CLASS_NAMES:
            verdict = _ROUTINE
    _VERDICTS[id(cls)] = (cls, verdict)
    if verdict is _CLEAN or verdict is _ROUTINE or verdict is _VIEW:
        _HARMLESS.add(id(cls))
    return verdict


def _verdict(value: Any) -> Any:
    verdict = _verdict_of(type(value))
    return _classify(type(value)) if verdict is None else verdict


def _class_kind(cls: type) -> str | None:
    """The interpreter whose class *cls* is, or None: values of it are handles.

    The lazy importer's class too: it constructs a proxy to any module attribute.
    """
    verdict = _verdict_of(cls)
    if verdict is None:
        verdict = _classify(cls)
    if verdict is _LAZY:
        return LAZY_IMPORTER_KIND
    return verdict if isinstance(verdict, str) else None


def _lazy_kind(proxy: Any) -> str | None:
    """The kind a lazy-import proxy's target is held as, or None."""
    target = _resolved(proxy)
    if target is proxy:
        return None
    held = hold(target)
    return held._kind if isinstance(held, InterpreterView) else None


def _withheld_origin(value: Any) -> str | None:
    """Where *value* comes from, if that is not somewhere a Sage module may hand
    out a value from (item 119); None if it may.

    A module is left to the module rule, where it is held.
    """
    if isinstance(value, types.ModuleType):
        return None
    if isinstance(value, type):
        origin, routine = _MODULE_OF(value), False
    elif _verdict(value) is _ROUTINE:
        origin, routine = getattr(value, "__module__", None), True
    else:
        origin, routine = _MODULE_OF(type(value)), False
    if not isinstance(origin, str):
        return "an unknown module"
    if routine and (origin, getattr(value, "__qualname__", None)) in _ATTRIBUTE_COPIERS:
        return f"{origin}, and it copies attributes by name"
    top = origin.partition(".")[0]
    if top == "sage":
        return origin if _dangerous(origin) else None
    if top == "builtins":
        return origin if routine else None
    return None if top in _VETTED_ORIGINS else origin


def _refuse_imported(owner: Any, verdict: Any, name: str, result: Any) -> None:
    """Refuse a name one of Sage's modules imported rather than defined (item 119).

    *owner* is the module the name was read off, or a lazy-import proxy for it.
    """
    module = owner if verdict is _MODULE else _resolved(owner)
    if not isinstance(module, types.ModuleType):
        return
    module_name = _MODULE_DICT_OF(module).get("__name__")
    if not (isinstance(module_name, str) and _is_sage(module_name)):
        return  # the server's own imports, math and operator
    if _verdict(result) is _LAZY:
        target = _resolved(result)
        if target is result:
            return  # a proxy that cannot resolve cannot be used either
        result = target
    origin = _withheld_origin(result)
    if origin is not None:
        raise SecurityViolation(
            f"'{name}' of the module {module_name} is not offered. "
            f"{_WHY[IMPORTED_KIND]} (this one comes from {origin}). "
            f"Instead, {_ADVICE[IMPORTED_KIND]}"
        )


def _shown(where: str) -> str:
    where = " ".join(where.split())
    return where if len(where) <= _MAX_SHOWN else where[: _MAX_SHOWN - 3] + "..."


def _refusal(kind: str, subject: str) -> SecurityViolation:
    return SecurityViolation(
        f"{subject} is not offered. {_WHY[kind]}, so this server shows such a "
        f"value and hands out nothing else of it. Instead, {_ADVICE[kind]}"
    )


class InterpreterView:
    """What caller code gets in place of an interpreter object: its text.

    Printing `G.gap()` or `E.pari_curve()` is ordinary and harmless, and
    SageMath's own documentation does it hundreds of times, so the value is
    shown. Nothing else of the object is kept -- not even a reference -- so no
    later spelling can reach it, and every other use is refused with the same
    advice.
    """

    __slots__ = ("_kind", "_printed", "_text", "_where")

    def __init__(self, kind: str, text: str, where: str, printed: str | None = None) -> None:
        self._kind = kind
        self._text = text
        self._where = where
        self._printed = text if printed is None else printed

    def __repr__(self) -> str:
        return self._text

    def __str__(self) -> str:
        return self._printed

    def _refuse(self, *args: Any, **kwargs: Any) -> Any:
        raise _refusal(self._kind, f"Using the value of `{_shown(self._where)}`")

    __call__ = __getitem__ = __iter__ = _refuse
    __add__ = __radd__ = __sub__ = __rsub__ = __mul__ = __rmul__ = _refuse
    __truediv__ = __rtruediv__ = __floordiv__ = __rfloordiv__ = _refuse
    __mod__ = __rmod__ = __pow__ = __rpow__ = __neg__ = __pos__ = _refuse
    __lt__ = __le__ = __gt__ = __ge__ = __contains__ = _refuse


def _view(kind: str, value: Any, where: str) -> InterpreterView:
    try:
        text = repr(value)
    except Exception:
        text = f"<{kind} object>"
    printed = None
    if kind in _PRINTED_IN_FULL:
        try:
            printed = str(value)
        except Exception:
            printed = None
    return InterpreterView(kind, text, where, printed)


def _contents(container: Any) -> Any:
    """The items of a builtin container, read past any `__iter__` a subclass defines."""
    if isinstance(container, dict):
        return [*dict.keys(container), *dict.values(container)]
    if isinstance(container, list):
        return list.__iter__(container)
    if isinstance(container, tuple):
        return tuple.__iter__(container)
    if isinstance(container, set):
        return set.__iter__(container)
    if isinstance(container, frozenset):
        return frozenset.__iter__(container)
    return iter(container)  # a dict view: not subclassable


def _refuse_contents(container: Any, where: str) -> None:
    """Refuse a builtin container that holds an interpreter object, at any depth."""
    pending = [container]
    seen = {id(container)}
    while pending:
        current = pending.pop()
        if _HARMLESS.issuperset(map(id, map(type, _contents(current)))):
            continue  # the common case, checked at C speed
        for item in _contents(current):
            verdict = _verdict(item)
            kind = verdict if isinstance(verdict, str) else None
            if verdict is _CLASS:
                kind = _class_kind(item)
                refuse_hooks_if_made_here(item)
            elif verdict is _MODULE:
                kind = _module_kind(item)
            elif verdict is _LAZY:
                kind = _lazy_kind(item)
            elif verdict is _CONTAINER and _is_namespace(item):
                kind = NAMESPACE_KIND
            elif verdict is _CONTAINER and id(item) not in seen:
                seen.add(id(item))
                pending.append(item)
            if kind is not None:
                raise _refusal(kind, f"A container holding a {kind} value (from `{_shown(where)}`)")


def _is_namespace(container: Any) -> bool:
    """A module's or function's globals, which carry `__builtins__` (item 120)."""
    return isinstance(container, dict) and "__builtins__" in container


def _held(value: Any, verdict: Any, where: str) -> Any:
    """`hold` past its fast path."""
    if verdict is None:
        verdict = _classify(type(value))
        if verdict is _CLEAN or verdict is _ROUTINE or verdict is _VIEW:
            return value
    if isinstance(verdict, str):
        return _view(verdict, value, where)
    if verdict is _MODULE:
        kind = _module_kind(value)
        return value if kind is None else _view(kind, value, where)
    if verdict is _LAZY:
        # Judged by what it stands for; an ordinary target keeps the proxy.
        target = _resolved(value)
        if target is value:
            return value
        held = hold(target, where)
        return held if isinstance(held, InterpreterView) else value
    if verdict is _CONTAINER:
        # A plain tuple or list of ordinary values -- what `enumerate` and
        # `zip` yield on every step -- is settled at C speed.
        cls = type(value)
        if (cls is tuple or cls is list) and _HARMLESS.issuperset(map(id, map(type, value))):
            return value
        if _is_namespace(value):
            return _view(NAMESPACE_KIND, value, where)
        _refuse_contents(value, where)
        return value
    # A class: an interpreter class constructs an interpreter, or is one. One
    # caller code made with `type()` refuses every interface hook, as one its
    # class statements made does (item 132).
    kind = _class_kind(value)
    if kind is not None:
        return _view(kind, value, where)
    refuse_hooks_if_made_here(value)
    return value


def hold(value: Any, where: str = "") -> Any:
    """A value caller code produced: shown if it is an interpreter object."""
    verdict = _verdict_of(type(value))
    if verdict is _CLEAN or verdict is _ROUTINE or verdict is _VIEW:
        return value
    return _held(value, verdict, where)


class HeldRoutine:
    """A method referenced rather than called, so that what it returns is held.

    `E.pari_curve()` is held where it is called. `map(type(E).pari_curve, curves)`
    calls it inside `map`, where no guard runs, and the objects it returns could
    reach a builtin that combines them with a string. Everything else forwards
    to the method, so a reference still compares, hashes and reads like one.
    """

    __slots__ = ("_routine", "_where")

    def __init__(self, routine: Any, where: str) -> None:
        self._routine = routine
        self._where = where

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return hold(self._routine(*args, **kwargs), self._where)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._routine, name)

    def __repr__(self) -> str:
        return repr(self._routine)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, HeldRoutine):
            other = other._routine
        return bool(self._routine == other)

    def __hash__(self) -> int:
        return hash(self._routine)


def reach(value: Any, attribute: str) -> Any:
    """An object whose attribute caller code reads, writes or deletes: refused
    if it is an interpreter's. Also every store: a private attribute of a
    class whose private attributes are withheld is refused here, since a
    Dokchitser copy replays what `_Dokchitser__init` holds (review of #373)."""
    if attribute.startswith("_"):
        refuse_private(value, attribute)
    verdict = _verdict(value)
    # A module in hand is one caller code is offered, or the server's own import.
    if verdict is _CLEAN or verdict is _CONTAINER or verdict is _ROUTINE or verdict is _MODULE:
        return value
    if isinstance(verdict, str):
        raise _refusal(verdict, f"Attribute '{attribute}' of a {verdict} value")
    if verdict is _LAZY:
        target = _resolved(value)
        if target is not value:
            reach(target, attribute)
        return value
    if verdict is _VIEW:
        raise _refusal(value._kind, f"Attribute '{attribute}' of `{_shown(value._where)}`")
    kind = _class_kind(value)
    if kind is not None:
        raise _refusal(kind, f"Attribute '{attribute}' of a {kind} class")
    return value


def store(value: Any, attribute: str) -> Any:
    """An object whose attribute caller code writes or deletes. Never a module:
    its functions read their globals off it, and the checks that know a class
    by identity look it up there, so a name set on one would forge a class
    (review of #374). Nor one of Python's or Sage's classes, for the same
    lookup, and because it changes every object of the class (review of
    #375). Nor an object of one of those classes: Sage's methods read its
    attributes when they write its text into another interpreter's source,
    and `a._repr_ = ...` or `a._maxima_init_ = ...` replaced what they read
    (item 131). Caller code's own objects and functions take attributes, but
    no interface hook (`_gap_init_` and the like) on any object: Sage asks
    for them when it writes an object into another interpreter (item 132)."""
    reach(value, attribute)
    if attribute in INTERFACE_HOOKS:
        raise SecurityViolation(
            f"Setting or deleting '{attribute}' is not offered: SageMath asks an object for "
            "it when it writes the object into another interpreter's source"
        )
    if is_module(value):
        raise SecurityViolation(
            f"Setting or deleting '{attribute}' on a module is not offered: the module's "
            "own functions read it. Keep the value in a variable of your own"
        )
    target = _resolved(value) if _verdict(value) is _LAZY else value
    if isinstance(target, type):
        if not made_here(target):
            raise SecurityViolation(
                f"Setting or deleting '{attribute}' on {target.__qualname__} is not offered: it "
                "is one of SageMath's or Python's classes, and every object of it would "
                "change. Subclass it, or keep the value in a variable of your own"
            )
    elif not made_here(target) and not _class_sets(target, attribute):
        raise SecurityViolation(
            f"Setting or deleting '{attribute}' on an object of {type(target).__qualname__} is "
            "not offered: it is one of SageMath's or Python's classes, whose methods read "
            "their object's attributes, its text among them. Keep the value in a variable of "
            "your own"
        )
    return value


# What Sage's option objects (`Partitions.options`) store as they are, past
# the validation every other name gets (`GlobalOptions.__setattr__`).
_OPTION_INTERNALS = frozenset({"reset", "dispatch", "default_value"})


def _class_sets(target: Any, attribute: str) -> bool:
    """Does *target*'s class decide what storing *attribute* does, rather
    than it landing in the object's own dict, where Sage's methods read it?
    A data descriptor the class defines does (numpy's `shape`, a property
    with a setter), and so does Sage's option setter for an option's name
    (`Partitions.options.display = 'exp'`), which it validates (review of
    #376)."""
    cls = type(target)
    for klass in _MRO_OF(cls):
        found = _DICT_OF(klass).get(attribute)
        if found is not None:
            # a public one: a private slot (`cdef public _names`) is what Sage
            # writes as it is, a ring's variable names into GAP (review of #376)
            return hasattr(type(found), "__set__") and not attribute.startswith("_")
    options = getattr(sys.modules.get("sage.structure.global_options"), "GlobalOptions", None)
    return (
        options is not None
        and any(klass is options for klass in _MRO_OF(cls))
        and not attribute.startswith("_")
        and attribute not in _OPTION_INTERNALS
    )


def _field_reads_attribute(field: str) -> bool:
    """Does a replacement field's name read an attribute (`0.real`, `x[k].y`)?

    The grammar is `arg_name ("." attribute | "[" key "]")*`, and a key runs to
    the next `]` whatever it contains, so a dot inside brackets is a key. The
    parser has already refused an unclosed bracket.
    """
    index = 0
    while index < len(field):
        if field[index] == "[":
            index = field.index("]", index) + 1
        elif field[index] == ".":
            return True
        else:
            index += 1
    return False


def _reads_an_attribute(template: str) -> bool:
    """Does this format string read an attribute, here or in a nested field?"""
    for _literal, field, spec, _conversion in _FORMATTER.parse(template):
        if field is not None and _field_reads_attribute(field):
            return True
        if spec and _reads_an_attribute(spec):
            return True
    return False


def _refuse_format(value: Any, attribute: str) -> None:
    """`.format` and `.format_map`: refuse a field that reads an attribute.

    `"{0.name}".format(obj)` is `getattr(obj, "name")` with the name in a runtime
    string -- the dunder rule and every attribute rule are blind to it, and on a
    `GapElement` the name is evaluated as GAP code. A field that indexes
    (`"{0[1]}"`) or formats (`"{0:>8}"`) reads no attribute and is left alone.
    """
    if value is str:
        raise SecurityViolation(
            f"'str.{attribute}' is not offered unbound; call it on the string: "
            f"'{{0}}'.{attribute}(...)"
        )
    if not isinstance(value, str):
        return
    try:
        reads = _reads_an_attribute(value)
    except ValueError:
        return  # malformed: .format raises its own error
    if reads:
        raise SecurityViolation(
            "A format field that reads an attribute ('{0.name}') is not "
            "offered: it reads the attribute by a name the security policy "
            "never sees. Pass the value itself: '{0}'.format(z.real), or "
            "use an f-string: f'{z.real}'"
        )


# Item 125: a symbol's name is source text for Maxima and GAP, and a wrapped
# Python object is source text for Maxima, ECL and SymPy. `SR.var` requires an
# identifier; `SR.symbol` did not, and `SR._force_pyobject` wraps anything.
_SYMBOLIC_RING = ("sage.symbolic.ring", "SymbolicRing")
_SYMBOLIC_RING_READS = frozenset({"symbol", "_force_pyobject"})


def _is_symbolic_ring(value: Any) -> bool:
    cls = value if isinstance(value, type) else type(value)
    return any((_MODULE_OF(each), _QUALNAME_OF(each)) == _SYMBOLIC_RING for each in _MRO_OF(cls))


def _named_symbol(method: Any, unbound: bool) -> Callable[..., Any]:
    """`SR.symbol` that takes a name only if it is an identifier."""

    def symbol(*args: Any, **kwds: Any) -> Any:
        given = args[1:] if unbound else args
        name = given[0] if given else kwds.get("name")
        if name is not None:
            check_name("symbol", name)
        return method(*args, **kwds)

    return symbol


def _symbolic_ring_read(value: Any, subject: Any, name: str) -> Any:
    if name == "_force_pyobject":
        raise SecurityViolation(
            "SR._force_pyobject is not offered: it wraps any Python object, whose text "
            "SageMath would write into the source it sends another interpreter. "
            "SR(value) converts a number or a Sage object"
        )
    return _named_symbol(getattr(value, name), isinstance(subject, type))


def _read(value: Any, name: str) -> Any:
    # Read through `super()`, an attribute is judged as one read off the object
    # the proxy is bound to (review of #373).
    subject = behind_super(value)
    if name in _SYMBOLIC_RING_READS and _is_symbolic_ring(subject):
        return _symbolic_ring_read(value, subject, name)
    verdict = _verdict_of(type(subject))
    if verdict is None:
        verdict = _classify(type(subject))
    if not (verdict is _CLEAN or verdict is _ROUTINE or verdict is _CONTAINER
            or verdict is _MODULE):
        reach(subject, name)
    if name in _FORMAT_METHODS:
        _refuse_format(subject, name)
    result = getattr(value, name)
    if verdict is _MODULE or verdict is _LAZY:
        _refuse_imported(subject, verdict, name, result)
        # read through a lazy-import proxy, a method is the target's (review
        # of #372)
        return result if verdict is _MODULE else guard_method(_resolved(subject), name, result)
    # Item 129: a method that writes its arguments into another interpreter's
    # source, read by caller code, checks them first.
    return guard_method(subject, name, result)


def read(value: Any, name: str) -> Any:
    """`getattr(value, name)` for a name given as a string, judged as `value.name` is.

    `attrcall('Popen', ...)(lattice_polytope)` read a name a module imported, past
    the dotted read's check (third review of #363). What it returns is not held:
    the caller holds what it does with it.
    """
    return _read(value, name)


def attribute(value: Any, name: str, where: str = "") -> Any:
    """`value.name`, read in place: its object reached, its result held.

    One guard where there would be two, because an attribute read is the
    commonest thing caller code does. `getattr` is the attribute read itself:
    the same lookup `value.name` performs.
    """
    result = _read(value, name)
    verdict = _verdict_of(type(result))
    if verdict is _CLEAN or verdict is _ROUTINE or verdict is _VIEW:
        return result
    return _held(result, verdict, where)


def attribute_reference(value: Any, name: str, where: str = "") -> Any:
    """`value.name` whose value escapes rather than being called at once.

    A method of an object is wrapped, since an object's methods are what hand
    interpreter objects back. A module's function is not: no offered module
    function does, and code compares them by identity -- `op is operator.ne`
    is how the verify ladder tells its comparisons apart.
    """
    result = _read(value, name)
    if _verdict(result) is _ROUTINE and not isinstance(value, types.ModuleType):
        return HeldRoutine(result, where)
    return hold(result, where)


def _settled(current: Any, where: str) -> Any:
    """The value an augmented assignment loaded, refused if a read would hold it.

    `t.name += x` loads `t.name` with no guard and hands it to `x.__radd__`, so a
    held value must not be loaded at all (third review of #363).
    """
    held = hold(current, where)
    if held is not current:
        raise _refusal(held._kind, f"Augmenting `{_shown(where)}`")
    return current


def augment(target: Any, name: str, operation: str, value: Any, where: str = "") -> None:
    """`target.name op= value`: the value loaded is judged like any read, the
    target like any store."""
    store(target, name)
    current = _settled(_read(target, name), where)
    setattr(target, name, getattr(operator, operation)(current, value))


def augment_item(target: Any, key: Any, operation: str, value: Any, where: str = "") -> None:
    """`target[key] op= value`: the item loaded is judged like any subscript."""
    current = _settled(target[key], where)
    target[key] = getattr(operator, operation)(current, value)


def _checked(iterable: Any, where: str) -> Iterator[Any]:
    for item in iterable:
        verdict = _verdict_of(type(item))
        if verdict is _CLEAN or verdict is _ROUTINE or verdict is _VIEW:
            yield item
        else:
            yield _held(item, verdict, where)


def iterate(value: Any, where: str = "") -> Any:
    """What a `for` loop or comprehension iterates over.

    A builtin sequence or mapping is iterated as it is: its contents were held
    when it was produced. Anything else -- a generator, a Sage object -- yields
    through `hold`, so an interpreter object it produces is shown, not handed out.
    """
    if id(type(value)) in _PLAIN_ITERABLES:
        return value
    held = hold(value, where)
    if isinstance(held, InterpreterView):
        raise _refusal(held._kind, f"Iterating over `{_shown(where)}`")
    return _checked(value, where)


def guarded_hasattr(obj: Any, name: Any, /) -> bool:
    """`hasattr` for caller code: an interpreter object's attributes are not probed.

    `hasattr` takes the attribute name as a runtime string, and a `GapElement`
    evaluates that string as GAP code.
    """
    if isinstance(name, str):
        reach(obj, name)
    return hasattr(obj, name)


GUARDS: dict[str, Callable[..., Any]] = {
    HOLD: hold,
    ATTRIBUTE: attribute,
    ATTRIBUTE_REFERENCE: attribute_reference,
    REACH: reach,
    STORE: store,
    ITERATE: iterate,
    AUGMENT: augment,
    AUGMENT_ITEM: augment_item,
    SLICE: slice,
}

# `x op= y` in place, by the name of its `operator` function.
_IN_PLACE: dict[type, str] = {
    ast.Add: "iadd", ast.Sub: "isub", ast.Mult: "imul", ast.MatMult: "imatmul",
    ast.Div: "itruediv", ast.FloorDiv: "ifloordiv", ast.Mod: "imod", ast.Pow: "ipow",
    ast.LShift: "ilshift", ast.RShift: "irshift", ast.BitOr: "ior", ast.BitXor: "ixor",
    ast.BitAnd: "iand",
}


class _Segments:
    """The source text of a node, for refusal messages."""

    def __init__(self, source: str) -> None:
        self._lines = [line.encode() for line in source.splitlines()]

    def of(self, node: ast.AST) -> str:
        try:
            first = node.lineno - 1  # type: ignore[attr-defined]
            last = node.end_lineno - 1  # type: ignore[attr-defined]
            start = node.col_offset  # type: ignore[attr-defined]
            end = node.end_col_offset  # type: ignore[attr-defined]
            if first == last:
                text = self._lines[first][start:end]
            else:
                text = b" ".join(
                    [self._lines[first][start:], *self._lines[first + 1 : last],
                     self._lines[last][:end]]
                )
            return _shown(text.decode(errors="replace"))
        except (AttributeError, IndexError, TypeError):
            return type(node).__name__


def _guard(name: str, node: ast.expr, *extra: ast.expr) -> ast.Call:
    call = ast.Call(func=ast.Name(id=name, ctx=ast.Load()), args=[node, *extra], keywords=[])
    return ast.copy_location(call, node)


def _mangled(name: str, classes: list[str]) -> str:
    """`name` as Python's compiler would spell it inside the innermost class.

    `self.__secret` in a class `Box` reads `_Box__secret`: the compiler rewrites
    the attribute node. An attribute read by `getattr` with a string is not
    rewritten, so the guard has to be handed the name the compiler would use.
    """
    if not classes or not name.startswith("__") or name.endswith("__"):
        return name
    owner = classes[-1].lstrip("_")
    return f"_{owner}{name}" if owner else name


class _Boundary(ast.NodeTransformer):
    """Insert the guards. Runs after validation, on exactly what will be compiled."""

    def __init__(self, source: str) -> None:
        self._segments = _Segments(source)
        # Attribute nodes in a position that uses them at once rather than letting
        # the value escape: the function of a call, the object of an attribute
        # read or a subscript.
        self._used_in_place: set[int] = set()
        self._classes: list[str] = []

    def _where(self, node: ast.AST) -> ast.Constant:
        return ast.Constant(self._segments.of(node))

    def visit_ClassDef(self, node: ast.ClassDef) -> ast.AST:
        # Decorators, bases and keywords are evaluated outside the class body,
        # where the compiler does not mangle; the body is inside it.
        node.decorator_list = [self.visit(item) for item in node.decorator_list]
        node.bases = [self.visit(item) for item in node.bases]
        node.keywords = [self.visit(item) for item in node.keywords]
        self._classes.append(node.name)
        # Flat, as `generic_visit` keeps every other body: an augmented
        # assignment becomes two statements (fifth review of #363).
        body: list[ast.stmt] = []
        for statement in node.body:
            visited = self.visit(statement)
            body.extend(visited if isinstance(visited, list) else [visited])
        node.body = body
        self._classes.pop()
        return node

    def visit_Call(self, node: ast.Call) -> ast.AST:
        self._used_in_place.add(id(node.func))
        self.generic_visit(node)
        return _guard(HOLD, node, self._where(node))

    def visit_Attribute(self, node: ast.Attribute) -> ast.AST:
        in_place = id(node) in self._used_in_place
        self._used_in_place.add(id(node.value))
        self.generic_visit(node)
        if not isinstance(node.ctx, ast.Load):
            node.value = _guard(STORE, node.value, ast.Constant(node.attr))
            return node
        guard = ATTRIBUTE if in_place else ATTRIBUTE_REFERENCE
        name = ast.Constant(_mangled(node.attr, self._classes))
        return _guard(guard, node.value, name, self._where(node))

    def visit_Subscript(self, node: ast.Subscript) -> ast.AST:
        self._used_in_place.add(id(node.value))
        self.generic_visit(node)
        if not isinstance(node.ctx, ast.Load):
            return node
        return _guard(HOLD, node, self._where(node))

    def _key(self, node: ast.expr) -> ast.expr:
        """A subscript's key as an expression: a slice becomes a `slice` object."""
        if isinstance(node, ast.Slice):
            parts = [node.lower, node.upper, node.step]
            arguments: list[ast.expr] = [
                ast.Constant(None) if part is None else self.visit(part) for part in parts
            ]
            call = ast.Call(func=ast.Name(id=SLICE, ctx=ast.Load()), args=arguments, keywords=[])
            return ast.copy_location(call, node)
        if isinstance(node, ast.Tuple):
            return ast.copy_location(
                ast.Tuple(elts=[self._key(item) for item in node.elts], ctx=ast.Load()), node
            )
        return cast(ast.expr, self.visit(node))

    def visit_AugAssign(self, node: ast.AugAssign) -> ast.AST | list[ast.stmt]:
        """`t.name op= x` and `t[k] op= x` load their target with no guard; route
        them through `augment`, which judges what it loads (third review of #363).
        `t` and `k` are evaluated before `x` rather than after the load, a
        difference only side effects in `x` on `t` itself could observe.

        `t` is used in place, as the object of any attribute read or subscript
        is, so a function read there stays the function (`C.f.calls += 1`). A
        `pass` follows the call, so a snippet that ends with one still ends with
        a statement and shows no value (fourth review of #363).
        """
        target = node.target
        operation = ast.Constant(_IN_PLACE[type(node.op)])
        if isinstance(target, (ast.Attribute, ast.Subscript)):
            self._used_in_place.add(id(target.value))
        if isinstance(target, ast.Attribute):
            arguments = [
                self.visit(target.value), ast.Constant(_mangled(target.attr, self._classes)),
                operation, self.visit(node.value), self._where(target),
            ]
            guard = AUGMENT
        elif isinstance(target, ast.Subscript):
            arguments = [
                self.visit(target.value), self._key(target.slice), operation,
                self.visit(node.value), self._where(target),
            ]
            guard = AUGMENT_ITEM
        else:
            return self.generic_visit(node)
        call = ast.Call(func=ast.Name(id=guard, ctx=ast.Load()), args=arguments, keywords=[])
        statement = ast.copy_location(ast.Expr(value=ast.copy_location(call, node)), node)
        return [statement, ast.copy_location(ast.Pass(), node)]

    def visit_For(self, node: ast.For) -> ast.AST:
        self.generic_visit(node)
        node.iter = _guard(ITERATE, node.iter, self._where(node.iter))
        return node

    def visit_comprehension(self, node: ast.comprehension) -> ast.AST:
        self.generic_visit(node)
        if not node.is_async:
            node.iter = _guard(ITERATE, node.iter, self._where(node.iter))
        return node

    def visit_Match(self, node: ast.Match) -> ast.AST:
        self.generic_visit(node)
        node.subject = _guard(HOLD, node.subject, self._where(node.subject))
        return node


def guard_tree(tree: ast.Module | ast.Expression, source: str) -> Any:
    """Insert the runtime guards into a validated *tree*, in place, and return it."""
    guarded = _Boundary(source).visit(tree)
    return ast.fix_missing_locations(guarded)
