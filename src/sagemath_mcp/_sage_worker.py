"""Subprocess worker that executes SageMath code with persistent state."""

from __future__ import annotations

import ast
import builtins
import contextlib
import copy
import functools
import importlib
import io
import json
import os
import re
import shutil
import sys
import tempfile
import time
import traceback
import types
from collections.abc import Callable, Iterable, MutableMapping
from types import SimpleNamespace
from typing import Any, cast
from urllib.parse import quote

from sagemath_mcp import (
    arguments,
    boundary,
    conversions,
    evals,
    interpreters,
    landlock,
    scrub_catalog,
    spawns,
)
from sagemath_mcp._artifacts import ALLOWED_CALLER_NAMES
from sagemath_mcp.imports import rewrite_permitted_imports
from sagemath_mcp.policy import SECURITY_POLICY, SecurityViolation, trusted_policy
from sagemath_mcp.refusals import native_equivalent
from sagemath_mcp.security import (
    _bound_names,
    _looks_like_an_undeclared_symbol,
    attrcall_attribute_violation,
    check_source_length,
    injects_session_names,
    normalize_caller_code,
    validate_module,
)
from sagemath_mcp.symbols import PREDEFINED_SYMBOLS

PURE_PYTHON = os.getenv("SAGEMATH_MCP_PURE_PYTHON") == "1"
STARTUP_CODE = os.getenv("SAGEMATH_MCP_STARTUP", "from sage.all import *")


_STARTUP_ERROR: str | None = None
# What the startup code bound, for a reset after the worker hardened itself.
_STARTUP_NAMESPACE: dict[str, Any] | None = None
# The private working directory `_harden_process` moves into; None until then.
_WORKSPACE: tempfile.TemporaryDirectory[str] | None = None
# What Landlock confines this worker to (item 128), and the refusal every call
# gets if it is required but unavailable.
_CONFINEMENT = landlock.Confinement(0, "the worker has not confined itself")
_CONFINEMENT_ERROR: str | None = None
# The worker's own directory (item 128), which holds its home and its
# temporary directory: the server makes one per worker and removes it when the
# worker is gone, so nothing it writes is read by a later, unconfined process,
# and no worker writes where another keeps anything. The real home, kept out of
# the Landlock rules. None until `_private_home` has run.
_WORKER_DIRECTORY: str | None = None
_HOME: str | None = None
_REAL_HOME: str | None = None
# The directory a worker started without one makes itself.
_OWN_DIRECTORY: tempfile.TemporaryDirectory[str] | None = None
# Where the published image keeps Maxima's compiled packages, built once.
MAXIMA_BINARY_SEED = os.path.join(sys.prefix, "share", "sagemath-mcp", "maxima-binary")
# Where the worker started, and so where its startup code first ran.
_STARTUP_DIRECTORY = os.getcwd()

# Names the caller bound in code that passed validation.
#
# NOT the namespace diff, which is what this used to be. Diffing trusts anything
# the namespace gained, and `lazy_import('os', 'system')` gains a binding to
# os.system without reading a single forbidden name: call one created it, call two
# read it back as "the caller's own", and ran a shell. Recording what validated
# code *statically bound* closes that for every such primitive, including ones
# nobody has found yet -- a name only becomes trusted by appearing as a target in
# code the policy already approved.
_CALLER_BOUND_NAMES: set[str] = set()
# Snapshot of what the namespace held before any caller code ran.
_WITHHELD_NAMES: frozenset[str] = frozenset()


def _guarded_attrcall(name: object, *args: Any, **kwds: Any) -> Any:
    """Sage's `attrcall`, behind the attribute screen.

    The screen is the same function the validator applies to the literal
    (`attrcall_attribute_violation`), so the static and runtime judgements
    cannot drift apart. For a permitted name the real `attrcall` answers, with
    its full REPL semantics -- sort keys, mapping over families, equality; the
    pure-Python harness gets a closure that does the one thing tests need.
    """
    reason = attrcall_attribute_violation(name)
    if reason is not None:
        raise ValueError(f"Blocked attrcall: {reason}")
    # The screen above refuses anything but an identifier string.
    attribute = cast(str, name)
    if PURE_PYTHON:
        def _call(obj: Any) -> Any:
            return boundary.hold(boundary.read(obj, attribute)(*args, **kwds), attribute)

        return _call
    return _bounded_attrcall_class()(attribute, args, kwds)


@functools.cache
def _bounded_attrcall_class() -> type:
    """Sage's `AttrCallObject`, behind the runtime boundary (item 112).

    `attrcall(name)` reads an attribute by a string and is called from inside
    `map`, `sorted` and friends, where no inserted guard runs. So the name is
    read through `boundary.read`, judged as the dotted read is (a module's
    imported names included, third review of #363), and what the call returns
    passes `hold`. Sage's own `__call__` is one line, restated here so the read
    goes through the boundary. Built once:
    Sage's equality compares classes, so `attrcall('x') == attrcall('x')` needs
    both to be the same one.
    """
    from sage.misc.call import AttrCallObject

    class BoundedAttrCall(AttrCallObject):
        def __call__(self, x: Any, *args: Any) -> Any:
            # screened again as it is read: the name is an attribute of the
            # object, and screened once is not screened for good (review of
            # ec9e1aa)
            reason = attrcall_attribute_violation(self.name)
            if reason is not None:
                raise ValueError(f"Blocked attrcall: {reason}")
            method = boundary.read(x, self.name)
            return boundary.hold(
                method(*(self.args + args), **self.kwds), f"attrcall({self.name!r})"
            )

    return BoundedAttrCall


def _noop_set_verbose(*args: Any, **kwargs: Any) -> None:
    """`set_verbose` offered to caller code as a harmless no-op.

    The real one lives in `sage.misc.verbose`, scrubbed by provenance because a
    sibling (`set_verbose_files`) writes to a caller-chosen path. `set_verbose`
    itself only sets a global chattiness level, which has no surface over MCP --
    results come back as strings and progress is the streaming tool's job. It is
    offered as a no-op so a doctest that opens with `set_verbose(2)` runs instead
    of being refused for setup noise. See REVIEW_ACTIONS item 64.
    """
    return None


# Callables offered to caller code in place of a scrubbed Sage global. The scrub
# removes them by name, so they are (re)installed AFTER it -- at startup and
# after every reseal. Without the re-install `attrcall` silently stopped working
# after the first specialised-tool call, which reseals the namespace.
_CALLER_SHIMS: dict[str, Any] = {
    "attrcall": _guarded_attrcall,
    "set_verbose": _noop_set_verbose,
}
# Of those, the names a caller may READ freely, bare and in any position.
# `attrcall` is deliberately NOT here: it is refused bare and permitted only as a
# screened literal call (item 59), so it stays subject to deny-by-default.
# `set_verbose` is harmless, so it is offered outright.
_OFFERED_SHIM_NAMES: frozenset[str] = frozenset({"set_verbose"})


# Sage's own `sage_wraps`, kept at startup for the guarded one below to call.
_SAGE_WRAPS: Callable[..., Any] | None = None


def _guarded_sage_wraps(
    wrapped: Any,
    assigned: Any = functools.WRAPPER_ASSIGNMENTS,
    updated: Any = functools.WRAPPER_UPDATES,
) -> Any:
    """Sage's `sage_wraps`, copying only what it copies by default, and never
    from a module (REVIEW_ACTIONS 124).

    `functools.update_wrapper` reads each name in *assigned* off *wrapped* and
    merges each dict in *updated* into the wrapper:
    `sage_wraps(lattice_polytope)(c)` put the module's whole namespace,
    `Popen` included, on an object the caller owns, and `assigned=('Popen',)`
    named one attribute outright. Decorating a function is what it is for.
    """
    if (
        tuple(assigned) != functools.WRAPPER_ASSIGNMENTS
        or tuple(updated) != functools.WRAPPER_UPDATES
    ):
        raise SecurityViolation(
            "sage_wraps copies only the attributes it copies by default (the name, "
            "docstring, module and annotations, and the function's own dict); "
            "leave assigned and updated out."
        )
    if boundary.is_module(wrapped):
        raise SecurityViolation(
            "sage_wraps cannot wrap a module: it would copy the module's names onto "
            "your function. Wrap the function you are decorating."
        )
    decorate = cast(Callable[..., Any], _SAGE_WRAPS)(wrapped)

    def wrap(wrapper: Any) -> Any:
        """Sage's decorator, with only the wrapper left to the caller: it also
        takes `assigned` and `updated` (first review of #364). The wrapper is
        caller code's own function or object: it is given another's name and
        attributes (item 131)."""
        if not arguments.made_here(wrapper):
            raise SecurityViolation(
                "sage_wraps decorates a function of your own: it would copy names and "
                "attributes onto one of SageMath's or Python's objects."
            )
        return decorate(wrapper)

    return wrap


# functools' own `update_wrapper`, for the guarded one to call.
_UPDATE_WRAPPER = functools.update_wrapper


def _guarded_update_wrapper(
    wrapper: Any,
    wrapped: Any,
    assigned: Any = functools.WRAPPER_ASSIGNMENTS,
    updated: Any = functools.WRAPPER_UPDATES,
) -> Any:
    """`functools.update_wrapper`, never from or onto a module, and merging no
    dict but `__dict__` (REVIEW_ACTIONS 124).

    Every copy of attributes by name comes here: `functools.wraps`, Sage's
    `sage_wraps`, the decorators Sage builds on it (`specialize`, `options`,
    `rename_keyword`, ...), and a tool fragment's `sage_wraps`, which is
    Sage's own. A module as *wrapped* put the module's namespace on an object
    the caller owns, and `updated=('__globals__',)` merged a Sage module's
    globals, real `__builtins__` included, into the session namespace (first
    review of #364). Nor onto or from an object whose private attributes are
    withheld: merging `__dict__` set what a Dokchitser copy replays, past the
    refusal of a store (review of #373).
    """
    if boundary.is_module(wrapped) or boundary.is_module(wrapper):
        raise SecurityViolation(
            "A wrapper cannot copy attributes from or onto a module: that copies the "
            "module's names. Wrap the function you are decorating."
        )
    arguments.refuse_private(wrapper, "__dict__")
    arguments.refuse_private(wrapped, "__dict__")
    if isinstance(wrapper, type) and not arguments.defined_here(wrapper):
        # it would rename one of Sage's classes, which its module binds by
        # that name (review of #375)
        raise SecurityViolation(
            f"A wrapper cannot copy attributes onto {wrapper.__qualname__}: it is one of "
            "SageMath's or Python's classes. Wrap the function you are decorating."
        )
    updated = tuple(updated)
    if any(name != "__dict__" for name in updated):
        raise SecurityViolation(
            "A wrapper merges only the wrapped function's own __dict__; leave "
            "updated out."
        )
    return _UPDATE_WRAPPER(wrapper, wrapped, assigned, updated)


# `copy`'s own rebuilding of an object from its `__reduce__`, for the guarded
# one to call.
_RECONSTRUCT = copy._reconstruct  # type: ignore[attr-defined]
# A class's own MRO and namespace, read through `type`: a metaclass of caller
# code's can answer them otherwise.
_CLASS_MRO = type.__dict__["__mro__"].__get__
_CLASS_DICT = type.__dict__["__dict__"].__get__
_CLASS_FLAGS = type.__dict__["__flags__"].__get__
_IMMUTABLE_TYPE = 1 << 8


def _sets_state_itself(cls: type) -> bool:
    """Will `copy` certainly hand an object of *cls* its state through the
    object's own `__setstate__` (`hasattr(y, '__setstate__')`), and never
    read it as slots? Only when the class defines it as a method copy finds
    as it is (`_plain_method`: a function, a `staticmethod`, or a C, Cython
    or pybind11 method; never a `classmethod` or a property, which can hide
    it), and no `__getattribute__` of caller code's can answer otherwise
    (reviews of 6354be4 and d474367)."""
    mro = _CLASS_MRO(cls)
    # judged as refusals are: a class not certainly Python's or Sage's, its
    # `__module__` taken from a `type()` dict included (review of 30d17e7)
    if any("__getattribute__" in _CLASS_DICT(klass) and not arguments.certainly_theirs(klass)
           for klass in mro):
        return False
    for klass in mro:
        found = _CLASS_DICT(klass).get("__setstate__")
        if found is not None:
            return _plain_method(type(found))
    return False


# The method kinds whose binding runs no code of anyone's and cannot fail: a
# function, a `staticmethod` (which hands back what it holds), and C's,
# Cython's and pybind11's methods (`instancemethod`, review of 0aa594b). Not
# a `classmethod`: on Python 3.12 it binds through what it wraps, a property
# of caller code's among them, which can hide the method from copy (review
# of a8ed7b6).
_PLAIN_METHODS = (types.FunctionType, types.BuiltinFunctionType, staticmethod,
                  types.MethodDescriptorType, types.WrapperDescriptorType)
_CYTHON_METHODS = frozenset({"cython_function_or_method", "fused_cython_function",
                             "instancemethod"})


def _plain_method(kind: type) -> bool:
    """Is *kind* a method kind copy finds as it is? By identity, and for
    Cython's and pybind11's by name on an immutable class, which only C makes
    (its flags read through `type`, as a metaclass of caller code's can
    answer them)."""
    return any(kind is plain for plain in _PLAIN_METHODS) or (
        bool(_CLASS_FLAGS(kind) & _IMMUTABLE_TYPE)
        and type.__dict__["__qualname__"].__get__(kind) in _CYTHON_METHODS
    )


def _plain_names(part: dict[Any, Any], slots: bool = False) -> dict[str, Any]:
    """A fresh, exact copy of a state dict (of any dict class, read through
    `dict.items`, never a subclass's own methods) whose keys are plain names,
    none of them `__class__` (an inherited `__setstate__` may set each key,
    ec9e1aa) and, for slots, none special: copy sets each slot with
    `setattr`."""
    items = list(dict.items(part))
    for key, _ in items:
        if (type(key) is not str or key == "__class__" or key in arguments.INTERFACE_HOOKS
                or (slots and key.startswith("__"))):
            raise SecurityViolation(
                "A copy's state sets no class or special attribute: it would change what "
                "the object is."
            )
    return dict(items)


def _kept_dict(part: dict[Any, Any]) -> dict[Any, Any]:
    """A state dict for an object's own `__setstate__`: its keys checked as
    any state's are, and copied in its own class when that class is Python's
    or Sage's (a `defaultdict`, a `Counter`, an `OrderedDict` keep what makes
    them so, review of a2336a2); a dict class of caller code's becomes a plain
    dict, whose methods are nobody's."""
    plain = _plain_names(part)
    if type(part) is dict or arguments.caller_made(part):
        return plain
    return copy.copy(part)


def _settled_state(state: Any, cls: type) -> Any:
    """The state `copy` may apply to an object of *cls*: checked, and copied,
    so that caller code holding the original cannot change it before it is
    applied (`func(*args)`, or a `__getattr__` that `hasattr(y,
    '__setstate__')` reaches, runs in between: review of 96a852c).

    Without an own `__setstate__`, copy reads any tuple of length two as
    `(dict, slots)` and sets each slot: only an exact tuple of dicts (or
    None) passes, its dicts copied, a tuple subclass (whose length is its own
    to report) not at all. With one, the state is that method's: its dicts
    are checked and copied the same way (review of 8942333), and a tuple
    subclass holding a dict, which cannot be copied as its own class, is
    refused."""
    own = _sets_state_itself(cls)
    if isinstance(state, tuple) and type(state) is not tuple:
        if own and not any(isinstance(part, dict) for part in tuple(tuple.__iter__(state))):
            return state
        raise SecurityViolation(
            "A copy's state is a plain tuple: copy reads one of another class by its own "
            "answers to len() and iteration."
        )
    if isinstance(state, dict):
        return _kept_dict(state) if own else _plain_names(state)
    if type(state) is tuple and len(state) == 2:
        first, second = state
        if own:
            return tuple(_kept_dict(part) if isinstance(part, dict) else part
                         for part in (first, second))
        if not (first is None or isinstance(first, dict)) or not (
                second is None or isinstance(second, dict)):
            raise SecurityViolation(
                "A copy's slot state sets no special attribute: it would change what the "
                "object is."
            )
        return (None if first is None else _plain_names(first),
                None if second is None else _plain_names(second, slots=True))
    # anything else copy hands to `__setstate__`, or merges into the object's
    # own dict, which changes no class
    return state


def _guarded_reconstruct(
    x: Any, memo: Any, func: Any, args: Any, state: Any = None, *rest: Any, **kwds: Any
) -> Any:
    """`copy`'s rebuilding of an object from what its `__reduce__` returned,
    applying the state only to an object of the copied object's own class.

    `copy` and `deepcopy` call `func(*args)` and then apply *state* to what it
    built (`__setstate__`, or `y.__dict__.update(state)`), past every check on
    a store. Caller code writes its own class's `__reduce__`, so a copy of one
    built a Dokchitser L-series with private attributes a later copy replays
    into gp, or wrote into a module's globals (review of #374).
    """
    if state is None:
        return _RECONSTRUCT(x, memo, func, args, state, *rest, **kwds)
    settled = _settled_state(state, type(x))
    # A deep copy applies a deep copy of the state, made after the object is
    # built, by whatever `__deepcopy__` its parts have: what it applies is
    # settled as the state given was (review of bd25b3d), and copied again so
    # what the deep copy left in its memo is not it (review of 96a852c).
    copier = kwds.pop("deepcopy", copy.deepcopy)

    def checked_copy(value: Any, *more: Any) -> Any:
        copied = copier(value, *more)
        return _settled_state(copied, type(x)) if value is settled else copied

    kwds["deepcopy"] = checked_copy

    def build(*given: Any) -> Any:
        built = func(*given)
        if type(built) is not type(x):
            raise SecurityViolation(
                "A copy applies an object's state only to an object of its own class: "
                f"this {type(x).__name__}'s __reduce__ built a {type(built).__name__}, and "
                "its state would set that object's attributes as they are"
            )
        return built

    rebuilt = _RECONSTRUCT(x, memo, build, args, settled, *rest, **kwds)
    if type(rebuilt) is not type(x):
        # a state that changed the class all the same (review of #375); what
        # was built leaves the memo with the refusal
        if type(memo) is dict:
            memo.pop(id(x), None)
        raise SecurityViolation(
            "A copy applies an object's state only to an object of its own class: this "
            f"{type(x).__name__}'s state made it a {type(rebuilt).__name__}"
        )
    return rebuilt


def _guard_attribute_copiers(modules: Iterable[Any]) -> None:
    """Route every `update_wrapper` the process calls through the guard:
    functools' own (which `functools.wraps` calls) and each loaded module's
    copy of it, such as `sage.misc.decorators`' (which `sage_wraps` calls).
    A module imported later takes functools' attribute, which is the guard.
    And `copy`'s state step, which sets attributes from a dict too."""
    functools.update_wrapper = _guarded_update_wrapper
    copy._reconstruct = _guarded_reconstruct  # type: ignore[attr-defined]
    for module in modules:
        if isinstance(module, types.ModuleType):
            namespace = vars(module)
            if namespace.get("update_wrapper") is _UPDATE_WRAPPER:
                namespace["update_wrapper"] = _guarded_update_wrapper


def _unguarded(value: Any) -> Any:
    """Sage's own value behind a guard the worker put over it, so the allowlist
    generator classifies what the name is rather than this package's guard."""
    if value is _guarded_sage_wraps and _SAGE_WRAPS is not None:
        return _SAGE_WRAPS
    return arguments.original_of(value)


def _capture_sage_wraps(ns: dict[str, Any]) -> None:
    """Keep Sage's `sage_wraps` the first time the namespace has it."""
    global _SAGE_WRAPS
    real = ns.get("sage_wraps")
    if _SAGE_WRAPS is None and callable(real) and real is not _guarded_sage_wraps:
        _SAGE_WRAPS = real


def _install_caller_shims(ns: dict[str, Any]) -> None:
    """Put the caller shims back after a scrub has removed them, and the
    guarded `sage_wraps` over Sage's, which every trusted call's prelude
    imports again."""
    for name, shim in _CALLER_SHIMS.items():
        ns[name] = shim
    if _SAGE_WRAPS is not None:
        ns["sage_wraps"] = _guarded_sage_wraps


def _auto_declarable_symbols(
    module: ast.Module, offered: frozenset[str] | set[str], withheld: frozenset[str] | set[str]
) -> frozenset[str]:
    """Symbol-shaped free names evaluate_sage should declare, not refuse.

    SageMath's SR declares a symbol when it parses one out of a string --
    `SR("a*b")` creates `a` and `b` -- and the specialised tools follow that
    contract. `evaluate_sage` runs real Python, where `w + 1` is a NameError, and
    so refused these with "declare it first with var('w')". This closes that gap
    for the same narrow, typo-guarded shape the tools use: a letter with an
    optional index, or a Greek name (`w`, `x_2`, `k1`, `alpha`). `sinn`, `foobar`
    and every multi-letter name stay refused, so a typo is still an error, not a
    silent empty symbol.

    A name already offered -- allowlisted, a session variable, a shim, or bound
    in this snippet -- is left alone, so a caller who set `w = 5` earlier keeps
    it. A withheld name is never declared: it holds something real. And a name
    that is *called* and has a native equivalent keeps its redirect -- `r` is a
    radius as a bare symbol but the R interface as `r(...)`, exactly the
    distinction the validator already draws.
    """
    called = {
        id(node.func)
        for node in ast.walk(module)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    result: set[str] = set()
    for node in ast.walk(module):
        if not (isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)):
            continue
        name = node.id
        if name in offered or name in withheld:
            continue
        if not _looks_like_an_undeclared_symbol(name):
            continue
        if id(node) in called and native_equivalent(name) is not None:
            continue
        result.add(name)
    return frozenset(result)


def _declare_symbols(namespace: dict[str, Any], names: frozenset[str]) -> None:
    """Bind each auto-declarable symbol as `var(name)`, unless already present.

    Session state wins: a name the caller already assigned is not overwritten
    with a symbol. Uses the namespace's own `var`, so the pure-Python harness
    (which has none) simply skips -- the feature is Sage's.
    """
    var = namespace.get("var")
    if var is None:
        return
    for name in names:
        if name not in namespace:
            with contextlib.suppress(Exception):
                namespace[name] = var(name)


def _refuse_lost_reads(
    module: ast.Module, lost: dict[str, str], session_names: frozenset[str] | set[str]
) -> None:
    """Refuse code that reads a variable the session lost, saying how it was lost.

    *lost* maps each name a discarded namespace held a value under to how it was
    discarded; the parent sends it, because the worker that held the values is
    the one that died. Without this the read did not fail: a lost `w = 7` came
    back as the symbol `w`, a lost `e = 5` as Euler's number, a lost matrix `M`
    as a symbol with no `det()`. A model reads `w + 1` as an answer.

    A name the snippet binds itself, or one bound since the loss, is the
    caller's again and passes.
    """
    bound = _bound_names(module)
    read = {
        node.id for node in ast.walk(module)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
    }
    gone = {
        name: lost[name] for name in read & lost.keys()
        if name not in bound and name not in session_names
    }
    if gone:
        raise _lost_variables_error(gone)


def _lost_variables_error(gone: dict[str, str]) -> NameError:
    """The NameError for reading *gone*, one sentence per way they were lost."""
    by_reason: dict[str, list[str]] = {}
    for name in sorted(gone):
        by_reason.setdefault(gone[name], []).append(name)
    sentences = []
    for reason, names in by_reason.items():
        quoted = ", ".join(f"'{name}'" for name in names)
        held = "a value" if len(names) == 1 else "values"
        sentences.append(
            f"{quoted} held {held} earlier in this session, but the session lost "
            f"its variables when {reason}."
        )
    them = "it" if len(gone) == 1 else "them"
    sentences.append(f"Assign {them} again before using {them}.")
    return NameError(" ".join(sentences))


def _symbol_type() -> type[Any] | None:
    """Sage's symbolic expression type, or None without Sage."""
    try:
        from sage.symbolic.expression import Expression
    except ImportError:
        return None
    return Expression


def _holds_a_value(name: str, value: Any, symbol_type: type[Any] | None) -> bool:
    """Is *value* something losing *name* would lose?

    A symbol named after itself is not: `a = var('a')` or an auto-declared `w`
    is exactly what a fresh worker gives back for the name. The exact type, not
    isinstance, so no caller-defined subclass method runs out here.
    """
    if symbol_type is None or type(value) is not symbol_type:
        return True
    try:
        return not (value.is_symbol() and str(value) == name)
    except Exception:
        return True


def _caller_names(namespace: dict[str, Any]) -> dict[str, list[str]]:
    """The caller's live names, for the parent to remember if this worker dies.

    `names` is every name the caller bound that the namespace still holds;
    `symbols` the ones among them that only hold their own symbol.
    """
    symbol_type = _symbol_type()
    names = sorted(name for name in _CALLER_BOUND_NAMES if name in namespace)
    return {
        "names": names,
        "symbols": [
            name for name in names
            if not _holds_a_value(name, namespace[name], symbol_type)
        ],
    }


def _build_namespace() -> dict[str, Any]:
    # NOTE: Each worker keeps its own global namespace. We allow a single
    # preload statement so sessions can bootstrap Sage or the lightweight math
    # shim used during testing. By seeding __builtins__ explicitly we avoid
    # inheriting ambient globals from the worker process.
    global _STARTUP_ERROR, _STARTUP_NAMESPACE
    ns: dict[str, Any] = {"__builtins__": __builtins__}
    # Sage's `inject_variable` -- and through it `inject_shorthands` and every
    # other route into "the main global namespace" -- writes to
    # `get_main_globals()`, which walks the stack for the frame whose
    # `__name__` is `__main__`. In the REPL the user's namespace is `__main__`;
    # here the walk used to end in this script's own globals, so injections
    # printed their "Defining s" lines and landed where no session could read
    # them. Stamping the namespace is Sage's own fix: the doctest runner does
    # exactly this to its test namespace (`sage/doctest/forker.py`).
    ns["__name__"] = "__main__"
    preload = "from math import *" if PURE_PYTHON else STARTUP_CODE
    if preload and _WORKSPACE is not None and _STARTUP_NAMESPACE is not None:
        # A reset in a hardened worker. The startup code first ran before
        # `_harden_process` moved into the private directory and installed the
        # process gate. It runs again where it ran then, so a relative path
        # means what it meant, and under the gate, which never steps aside. If
        # it cannot run there now (it starts a program the gate refuses), what
        # it bound the first time is reused, so the session still works
        # (first and second reviews of #364).
        if not _run_startup_again(preload, ns):
            ns.clear()
            ns.update(_STARTUP_NAMESPACE)
    elif preload:
        try:
            # The preload needs real builtins: importing sage.all uses
            # __import__, open and more. Restrict only afterwards, so user code
            # never sees them.
            exec(_startup_code(preload), ns)  # noqa: S102 - the server's own startup code
            _STARTUP_ERROR = None
            _STARTUP_NAMESPACE = dict(ns)
        except Exception as exc:
            _STARTUP_ERROR = f"Startup code failed: {exc}"
            print(
                json.dumps({"ok": False, "startup_error": _STARTUP_ERROR}),
                file=sys.stderr,
            )
    ns["__builtins__"] = _restricted_builtins()
    if not PURE_PYTHON:
        _capture_sage_wraps(ns)
        _secure_pari()
        _install_guarded_sage_eval()
        _refuse_external_sat_solvers()
        _secure_sql_databases()
        conversions.install()
        interpreters.install()
        arguments.install(ns)
    _strip_forbidden_modules(ns)
    _strip_dangerous_sage_names(ns)
    # The scrub removed Sage's `attrcall` with the rest of `sage.misc.call`,
    # because a runtime string defeats every attribute rule. What returns under
    # the name screens its string against those same rules first -- so the
    # validator can permit the literal spelling SageMath's own doctests use 155
    # times, and even code that somehow reached the object with a computed
    # string gets a ValueError, not a file. Installed with the other shims.
    _install_caller_shims(ns)
    if not PURE_PYTHON:
        # Sage's REPL predefines x and importing sage.all does not even provide
        # that. The other three are this server's own convention, matching the
        # prelude the specialised tools have always used -- see symbols.py for
        # why exactly these four and no more.
        for symbol in PREDEFINED_SYMBOLS:
            if symbol not in ns:
                with contextlib.suppress(Exception):
                    ns[symbol] = ns["SR"].var(symbol)
    _CALLER_BOUND_NAMES.clear()      # a fresh namespace has no caller names in it
    global _WITHHELD_NAMES
    _WITHHELD_NAMES = _withheld_names(ns)
    return ns


def _secure_pari() -> None:
    """Switch PARI to its `secure` mode (REVIEW_ACTIONS 112).

    PARI then refuses `system()`, `extern()`, `install()`, writing files and
    pointing its path defaults elsewhere. Library mode cannot ask the
    confirmation PARI wants before switching it back off, so caller code cannot
    undo it either. A second layer: the boundary keeps PARI values out of caller
    code, and this holds if one gets past it.
    """
    try:
        from sage.libs.pari import pari
    except ImportError:
        return
    # Setting it when it is already set asks for that confirmation too.
    if not int(pari.default("secure")):
        pari.default("secure", 1)


_EXTERNAL_SAT_REFUSAL = (
    "External SAT solvers are not offered: they write the problem to a file and "
    "run an external program. SAT() and SAT(solver='LP') solve in-process: "
    "s = SAT(); s.add_clause((1, 2)); s()"
)


def _refuse_external_sat_solvers() -> None:
    """Make Sage refuse to build an external SAT solver (REVIEW_ACTIONS 116).

    A DIMACS solver (`kissat`, `glucose`, `rsat`) writes its problem to a file
    it is given and passes a command it is given to `subprocess.Popen`. The
    boundary holds one that reaches caller code, but Sage's own
    `solve(algorithm='sat', solver=SAT, s_solver='kissat', s_command=...)`
    builds and calls one inside Sage, where no guard runs. So the constructor
    refuses, whoever calls it. `SAT()` picks an in-process solver and
    `SAT(solver='LP')` is one; neither is a DIMACS solver.
    """
    try:
        from sage.sat.solvers.dimacs import DIMACS
    except ImportError:
        return

    def refuse(self: Any, *args: Any, **kwargs: Any) -> None:
        raise SecurityViolation(_EXTERNAL_SAT_REFUSAL)

    DIMACS.__init__ = refuse


# The classes Sage defines on `SQLDatabase`, each of which opens a database it
# locates itself: the graph database and the two Cremona databases. An
# integration test fails when a Sage release adds another.
_SAGE_SQL_DATABASES = frozenset({
    ("sage.graphs.graph_database", "GraphDatabase"),
    ("sage.databases.cremona", "MiniCremonaDatabase"),
    ("sage.databases.cremona", "LargeCremonaDatabase"),
})

_SQL_DATABASE_REFUSAL = (
    "Building an SQL database is not offered: SQLDatabase opens or creates a "
    "database file at any path it is given. Sage's own databases answer, "
    "read-only: GraphQuery(display_cols=['graph6'], num_vertices=4).query_results(), "
    "CremonaDatabase().elliptic_curve('11a1')"
)


class _ReadOnlySQLite:
    """`sqlite3` as Sage's SQL layer sees it in the worker (REVIEW_ACTIONS 118).

    Every connection opens read-only, so SQLite itself refuses to write and
    does not create a file that is not there, and with ATTACH limited to none,
    which stops `VACUUM INTO` as well. The rest is `sqlite3`'s own. It is handed
    the module rather than importing it, so a Python built without the optional
    `sqlite3` still starts a worker (review of #363).
    """

    def __init__(self, sqlite: Any) -> None:
        self._sqlite = sqlite

    def __getattr__(self, name: str) -> Any:
        return getattr(self._sqlite, name)

    def connect(self, database: Any, *args: Any, **kwargs: Any) -> Any:
        kwargs["uri"] = True
        location = f"file:{quote(os.fspath(database))}?mode=ro"
        connection = self._sqlite.connect(location, *args, **kwargs)
        connection.setlimit(self._sqlite.SQLITE_LIMIT_ATTACHED, 0)
        return connection


# The guard installed over `SQLDatabase.__init__`. A reset rebuilds the namespace
# in the same worker and runs `_secure_sql_databases` again, and wrapping the
# guard a second time per reset would stack until a query hit the recursion
# limit (review of #363).
_sql_database_guard: Callable[..., None] | None = None


def _secure_sql_databases() -> None:
    """Open Sage's SQL databases read-only, and only Sage's (REVIEW_ACTIONS 118).

    `SQLDatabase(path, read_only=False)` created a database file at any path,
    and a query object (`GenericGraphQuery(sql)`, `SQLQuery(db, sql)`) ran any
    SQL on Sage's own graph database, whose connection is writable whatever
    `read_only` says: `ATTACH` created a file anywhere. Every connection the SQL
    layer opens is now read-only with ATTACH off, and only the classes Sage
    defines may open one. The boundary also holds the raw connection and cursor
    `get_connection()`/`get_cursor()` hand out, so neither limit can be lifted.
    """
    try:
        sql_db: Any = importlib.import_module("sage.databases.sql_db")
    except ImportError:
        return
    import sqlite3  # Sage's SQL layer imported it already

    global _sql_database_guard
    sql_db.sqlite = _ReadOnlySQLite(sqlite3)
    database = sql_db.SQLDatabase
    if database.__init__ is _sql_database_guard:
        return
    opens = database.__init__

    def guarded(self: Any, *args: Any, **kwargs: Any) -> None:
        # By identity with the class its module defines: three-argument `type()`
        # sets a class's module and name from a dict (third review of #363).
        cls = type(self)
        home = sys.modules.get(cls.__module__)
        if (
            (cls.__module__, cls.__qualname__) not in _SAGE_SQL_DATABASES
            or getattr(home, cls.__qualname__, None) is not cls
        ):
            raise SecurityViolation(_SQL_DATABASE_REFUSAL)
        opens(self, *args, **kwargs)

    database.__init__ = guarded
    _sql_database_guard = guarded


def _guarded_sage_eval(
    source: Any, locals: dict[str, Any] | None = None, cmds: str = "",
    preparse: bool = True,
) -> Any:
    """Sage's `sage_eval`, as the generated templates use it, behind the boundary.

    A tool's caller-supplied fragment is validated by the fragment gate and then
    evaluated by `sage_eval` from a string, so the guards cannot be written into
    the template around it. This evaluates the same way -- preparsed, against
    `sage.all`, with the template's locals -- but compiles the guarded tree, and
    with the builtins caller code gets. Only the form the templates use: one
    source string, no `cmds`.
    """
    if cmds or not isinstance(source, str):
        raise TypeError("sage_eval here takes a single source string")
    import sage.all
    from sage.repl.preparse import preparse as sage_preparse

    text = (sage_preparse(source) if preparse else source).strip(" \t")
    tree = boundary.guard_tree(ast.parse(text, mode="eval"), text)
    scope = dict(vars(sage.all))
    scope["__builtins__"] = _restricted_builtins()
    return eval(  # noqa: S307 - a fragment the gate validated, guarded as above
        compile(tree, "<sage_eval>", "eval"), scope, {} if locals is None else locals
    )


def _install_guarded_sage_eval() -> None:
    """Make `from sage.all import sage_eval`, which every template does, the guarded one.

    Nothing in Sage imports `sage_eval` from `sage.all`; its own callers import
    it from `sage.misc.sage_eval`, so only the templates see the replacement.
    """
    try:
        import sage.all
    except ImportError:
        return
    sage.all.sage_eval = _guarded_sage_eval


def _strip_dangerous_sage_names(ns: dict[str, Any]) -> int:
    """Remove Sage helpers that execute, compile, fetch or write.

    Uses the baked-in list: this runs at every worker start, and re-deriving it
    there cost more than the protection was worth. The lists are read through
    the `scrub_catalog` module at call time, not bound at import, so what a test
    puts there is what the strip removes.
    """
    removed = 0
    denied = (*scrub_catalog.DANGEROUS_SAGE_NAME_LIST, *scrub_catalog.DANGEROUS_BARE_NAMES)
    for name in denied:
        if name in ns:
            del ns[name]
            removed += 1
    # And from `sage.all`, which is where sage_eval looks. See
    # _strip_from_sage_all: without this the whole denylist is decorative on
    # every path that goes through a generated template.
    if not PURE_PYTHON:
        with contextlib.suppress(Exception):
            _strip_from_sage_all(denied)
    return removed


def _reseal_namespace(ns: dict[str, Any], introduced: frozenset[str] = frozenset()) -> None:
    """Re-apply the startup scrub, and re-take the withheld snapshot.

    The generated prelude runs `from sage.all import *` in this same persistent
    namespace, which puts back every name the startup scrub removed. That was
    remote code execution: `unpickle_global` is guarded by the scrub alone --
    unlike `cython` or `pari`, which the AST rules refuse by name -- so after
    any specialised tool call it was reachable again by a caller who had bound
    the name in dead code.

    Sealing at startup is therefore not enough; the namespace has to be resealed
    whenever something has run that could have repopulated it. Caller-created
    names are left alone: they are the point of a stateful session, and they
    cannot reintroduce a scrubbed helper, because caller code cannot import.
    """
    _strip_forbidden_modules(ns)
    _strip_dangerous_sage_names(ns)
    # The scrub removes the shims by name (`attrcall`, `set_verbose` are on the
    # denylist), so put them back -- otherwise they work at startup and vanish
    # after the first specialised-tool call, which reseals.
    _install_caller_shims(ns)
    # and the guards on what pastes its arguments into another interpreter's
    # source (item 129, review of #372): the prelude's star import put Sage's
    # own objects back under those names
    arguments.guard_namespace(ns)
    # A name trusted code introduced is not the caller's, whatever they bound
    # earlier. Without this a caller can reserve the templates' internals in
    # dead code -- `if False: _fig = 1` -- and collect the objects a later tool
    # call builds under them. Diffing the namespace is sound used this way: to
    # distrust what appeared, never to trust it.
    _CALLER_BOUND_NAMES.difference_update(introduced)
    global _WITHHELD_NAMES
    _WITHHELD_NAMES = frozenset(
        name for name in _withheld_names(ns) if name not in _CALLER_BOUND_NAMES
    )


def _reseal_firmly(ns: dict[str, Any], introduced: frozenset[str]) -> None:
    """Reseal to the end, however often an interrupt lands in it.

    An interrupt inside the reseal used to end the worker. With the main
    loop's last resort it would have kept a session whose namespace still held
    what a tool's prelude put back (review of #364 before 0.14.1). Each step
    of the reseal can be repeated, so it starts again until it completes.
    """
    while True:
        try:
            _reseal_namespace(ns, introduced)
        except KeyboardInterrupt:
            continue
        return


def _strip_from_sage_all(names: Any) -> int:
    """Remove names from `sage.all` itself, not only from the worker namespace.

    The scrub protects caller code, which runs `exec` against the worker
    namespace. It does *not* protect a tool's fragment, because every generated
    template is built on `sage_eval` -- and `sage_eval` resolves against
    `sage.all`'s own globals, never consulting the namespace it was handed. So
    with the namespace scrubbed clean, this still returned the real function:

        sage_eval('unpickle_global')   -> cython_function_or_method

    and the same for `cython`, `sh`, `attrcall`, `os` and `maxima_calculus`.
    Every name the denylist removes was reachable that way. Nothing was
    *exploitable*: a caller string reaching a template must first pass
    `validated_expression`, which enforces the allowlist. But that made the
    gate the only lock on that path rather than the second, and this file's
    whole model is that the object should not be there either.

    Process-local and deliberate: this worker exists to run untrusted
    mathematics, so its own copy of `sage.all` has no business holding a shell.
    """
    import sage.all

    removed = 0
    for name in names:
        if name in _TRUSTED_TEMPLATE_IMPORTS:
            continue
        if name in sage.all.__dict__:
            del sage.all.__dict__[name]
            removed += 1
    return removed


# What generated code imports from `sage.all` by name, and must keep finding
# there. `sage_eval` is on the denylist -- it comes from `sage.misc.sage_eval`,
# which the scrub removes wholesale -- and every template is built on it, so
# stripping it from the module broke all 31 Sage-backed tools at once. The
# templates import it explicitly under the trusted policy; callers cannot,
# because `sage_eval` is a forbidden call name for them and no import of theirs
# survives validation.
_TRUSTED_TEMPLATE_IMPORTS = frozenset({"sage_eval", "preparse", "sage_input", "latex"})


def _strip_forbidden_modules(ns: dict[str, Any]) -> None:
    """Drop module objects the policy forbids from the user namespace.

    `from sage.all import *` binds os, sys and friends as ordinary globals, so
    `m = os` handed caller code the real module. The validator now refuses to
    read those names, and this makes the object unreachable even if it does.

    One module survives, and only in pieces. `operator` stays a forbidden parent
    -- `m = operator` is refused, and so is every attribute of it -- except for
    the arithmetic and comparison functions named in
    `SecurityPolicy.allowed_module_attributes`, which the validator lets through
    one at a time. Keeping the object in the namespace is what makes those
    spellings resolve; keeping the module forbidden is what makes everything
    else about it, including anything a future Python adds, refused by default.
    """
    permitted = {module for module, _ in SECURITY_POLICY.allowed_module_attributes}
    forbidden = [
        name for name in SECURITY_POLICY.forbidden_attribute_parents
        if name not in permitted
    ]
    for name in forbidden:
        ns.pop(name, None)
    if not PURE_PYTHON:
        with contextlib.suppress(Exception):
            _strip_from_sage_all(forbidden)


# Builtins that are dangerous in this context and have no place in a maths
# expression. The AST policy blocks these names too; removing them from the
# namespace is the backstop for when it misses a spelling -- as it did for
# `f = open`, which the validator only caught in call position.
_DENIED_BUILTINS = frozenset(
    {
        "open",
        "eval",
        "exec",
        "compile",
        "input",
        "breakpoint",
        "globals",
        "locals",
        "vars",
        "memoryview",
        "help",
        "exit",
        "quit",
    }
)

# __import__ is NOT in that list, and removing it was tried and reverted.
# Item 18 escalated through it, so denying it looks right -- but Sage needs it
# from this namespace: with it removed, Singular's polynomial string formatting
# raises KeyError('__import__') from inside sage.libs.singular, and that is
# Cython internals rather than anything the caller wrote. The defence against
# item 18 is therefore the validation gate on every string that reaches a
# trusted template, not the namespace backstop, which cannot cover this name.


def _caller_build_class(func: Any, name: Any, /, *bases: Any, **kwds: Any) -> Any:
    """`__build_class__` for caller code: the class its statement makes (not
    one a metaclass hands back that already lived) refuses every interface
    hook (item 132)."""
    made = builtins.__build_class__(func, name, *bases, **kwds)
    arguments.refuse_hooks_if_made_here(made)
    return made


def _restricted_builtins() -> dict[str, Any]:
    """Builtins for user code: everything except the dangerous handful.

    The AST policy blocks these names too; removing them from the namespace is
    what still holds when the policy cannot see the code at all -- which is the
    case for any string handed to sage_eval at runtime.

    Private builtins go too: a name like `_IncompleteInputError` (Python 3.13)
    is interpreter plumbing, and the allowlist generator skips every leading
    underscore, so nothing would ever offer one (REVIEW_ACTIONS 110). Dunders
    stay: Sage needs `__import__` (below) and `class` needs `__build_class__`.
    """
    source = vars(builtins)
    offered = {
        name: value for name, value in source.items()
        if name not in _DENIED_BUILTINS
        and (not name.startswith("_") or name.startswith("__"))
    }
    # `hasattr` reads an attribute by a runtime string, and a GAP object
    # evaluates that string as GAP code (item 112).
    offered["hasattr"] = boundary.guarded_hasattr
    # Every class caller code's class statements make gets refusing interface
    # hooks, so Sage never asks it for another interpreter's source (item 132).
    offered["__build_class__"] = _caller_build_class
    # The runtime boundary's guards, under names no caller can spell. Every tree
    # this worker compiles calls them -- the session namespace's code, and a tool
    # fragment through `_guarded_sage_eval` -- and both run with these builtins.
    # Not the process's own builtins: anything that lists those, the allowlist
    # generator among them, would find the guards there.
    offered.update(boundary.GUARDS)
    return offered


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


def _values_called(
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


def _error_payload(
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


def _format_result(value: Any) -> str:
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
    if not PURE_PYTHON and isinstance(value, (list, tuple)) and value:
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


def _latex(result: Any) -> str | None:
    if result is None:
        return None
    try:
        if PURE_PYTHON:
            # Optional sympy support for nicer formatting during tests/dev.
            from sympy import latex as sympy_latex  # type: ignore

            return sympy_latex(result)  # pragma: no cover - requires sympy
        from sage.all import latex as sage_latex

        return sage_latex(result)
    except Exception:  # pragma: no cover - best effort only
        return None


def _preparse(code: str) -> str:
    """Turn caller code into the Python that Sage's own REPL would run.

    Without this the tool advertised "SageMath code" and executed plain Python:
    `2^3` was 1 rather than 8, `K.<a> = NumberField(...)` was a syntax error, and
    integer literals were machine ints rather than Sage Integers. The specialised
    tools have always preparsed, via sage_eval, so the two paths disagreed about
    the language they accepted.

    Caller code only. Server-generated templates are already plain Python -- a
    lint keeps `^` out of them -- and preparsing them would change their meaning.
    """
    code = normalize_caller_code(code)
    if PURE_PYTHON:
        return code
    try:
        from sage.repl.preparse import preparse
    except Exception:  # pragma: no cover - no Sage in this interpreter
        return code
    return preparse(code)


def _withheld_names(ns: dict[str, Any]) -> frozenset[str]:
    """Names present at startup that callers are not offered.

    Under the default startup this is only dunders, because the allowlist is
    generated from exactly this namespace. It stops being only dunders the
    moment anything else puts a name here -- a custom `SAGEMATH_MCP_STARTUP`,
    or a Sage upgrade landing before the allowlist is regenerated -- and those
    names must stay unreachable rather than becoming reachable to any caller who
    happens to assign to them.

    Taken once, before any caller code runs. Recomputing it per call would sweep
    up the caller's own variables: they live in this same namespace, so `total`
    would be withheld on the call after the one that created it.

    The builtins are live too. Caller code reads them through
    `ns["__builtins__"]`, one level below the keys this used to look at, so a
    builtin the allowlist does not name was neither offered nor withheld, and
    binding it in a branch that never runs authorized reading it. Python 3.13
    added two that the allowlist, generated on 3.12, does not name:
    `PythonFinalizationError`, withheld here, and `_IncompleteInputError`, which
    `_restricted_builtins` now drops as private (REVIEW_ACTIONS 110).
    Dunders among the builtins are left to the rules that already cover them:
    reading one is refused outright, and `_bound_names` never records one.
    """
    builtin_names = (
        n for n in ns.get("__builtins__", {})
        if not (n.startswith("__") and n.endswith("__"))
    )
    return frozenset(
        n for n in (*ns, *builtin_names)
        if n not in ALLOWED_CALLER_NAMES and n not in _OFFERED_SHIM_NAMES
    )


def _names_the_module_has(module_name: str, names: list[str]) -> list[str]:
    """Which of a vetted star export's listed *names* the installed module has.

    The lists are generated from one Sage (`star_exports.py`) and the server
    runs on others: SageMath 11.0's list for
    `sage.graphs.graph_decompositions.modular_decomposition` names three
    functions 10.10 lacks, and on 10.10 the explicit import the star expands
    to failed whole. The module is on the vetted list and the caller's code
    imports it, so importing it here reaches nothing new. A module that will
    not import keeps its whole list, and running the import says why, as any
    import would.
    """
    try:
        module = importlib.import_module(module_name)
    except Exception:
        return names
    return [name for name in names if hasattr(module, name)]


def _split_code(
    code: str, trusted: bool = False,
    session_names: frozenset[str] | set[str] = frozenset(),
    withheld: frozenset[str] = frozenset(),
    lost: dict[str, str] | None = None,
) -> SimpleNamespace:
    """Return the executable and tail expression chunks for *code*.

    *trusted* selects the policy for code this server generated itself, which
    needs sage_eval. Caller-supplied code never sets it. *lost* names the
    variables the session lost, see `_refuse_lost_reads`.
    """

    if not trusted:
        # The caller's own length first, so the number in the message is the one
        # they can measure.
        check_source_length(code)
        code = _preparse(code)
    # Validate what will actually run: the preparsed source, not what was typed.
    # Before parsing, not after: the parser gives up on a long enough snippet
    # and reports a RecursionError, which tells the caller nothing they can act
    # on and leaves the length limit decorative.
    # And again on what will actually be parsed: the preparser can expand a
    # snippet under the limit into one far over it, and the parser gives up with
    # a RecursionError that tells the caller nothing.
    check_source_length(code, after_preparse=not trusted)
    module = ast.parse(code, mode="exec", type_comments=True)
    # NOTE: validate_module enforces our safety policy before compiling. This
    # runs once per request, keeping the execution fast while guarding against
    # disallowed imports/constructs early.
    policy = trusted_policy() if trusted else SECURITY_POLICY
    if not trusted:
        # Drop the imports that would change nothing -- an unused reflex line, a
        # name the namespace already holds -- *before* validating, so that what
        # is checked is still exactly what runs. The rewrite only removes
        # imports and binds names already offered, so it can never widen what
        # the validator then sees.
        module = rewrite_permitted_imports(
            module, offered=ALLOWED_CALLER_NAMES, policy=policy,
            present=_names_the_module_has,
        )
        # Before declaring symbols and before validating: a lost `w` must not
        # become a fresh symbol, nor a lost `total` the generic refusal.
        if lost:
            _refuse_lost_reads(module, lost, session_names)
    # Symbol-shaped free names evaluate_sage would otherwise refuse are declared
    # as symbols instead (caller code only -- generated templates have the
    # allowlist off and declare their own). Computed before validation and handed
    # in as allowed, so the validator that used to refuse them now passes them,
    # and _execute binds each as var(name) before running.
    auto_symbols: frozenset[str] = frozenset()
    if not trusted:
        offered = (
            set(session_names)
            | set(_OFFERED_SHIM_NAMES)
            | set(ALLOWED_CALLER_NAMES)
            | _bound_names(module)
        )
        auto_symbols = _auto_declarable_symbols(module, offered, withheld)
    # The offered shims (`set_verbose`) are readable like an allowlisted name;
    # they live in the namespace as no-ops, not on the generated allowlist, so
    # they are offered here instead. `attrcall` is not among them -- it stays a
    # screened-call-only exemption.
    validate_module(
        module, code=code, policy=policy,
        extra_allowed_names=frozenset(session_names) | _OFFERED_SHIM_NAMES | auto_symbols,
        withheld_names=withheld,
    )
    bound_here: frozenset[str] = frozenset()
    if trusted:
        # Every name generated code binds belongs to it, whether the binding
        # creates the name or replaces one the caller had. Read statically,
        # because a namespace diff sees only the first kind.
        bound_here = frozenset(_bound_names(module))
    else:
        # Approved, so what it binds is readable on later calls in this session
        # -- except a name that is already live and not offered, which the
        # caller is shadowing rather than creating. An auto-declared symbol is
        # the caller's from now on too: the var() binding persists in the
        # namespace, so the session should keep offering the name.
        _CALLER_BOUND_NAMES.update((_bound_names(module) | auto_symbols) - withheld)
    # `A.inject_variables()` creates names while the snippet runs. The validator
    # lets the snippet read them; this tells _execute to find out what they were,
    # so the *next* call can read them too -- which is what makes a session a
    # session rather than a sequence of snippets.
    injects = injects_session_names(module)
    # Validated: now the runtime boundary (item 112), on exactly what will run.
    # The validator judged the source; the guards judge the values it produces,
    # which is the only place an interpreter object handed back by an offered
    # method can be seen.
    module = boundary.guard_tree(module, code)
    # `bound_here` rides along so _execute can hand it to the reseal.
    if module.body and isinstance(module.body[-1], ast.Expr):
        prefix = ast.Module(
            body=list(module.body[:-1]),
            type_ignores=list(getattr(module, "type_ignores", [])),
        )
        tail = ast.Expression(body=module.body[-1].value)
        ast.fix_missing_locations(prefix)
        ast.fix_missing_locations(tail)
        return SimpleNamespace(bound_here=bound_here, prefix=prefix, tail=tail,
                               is_expr=True, injects=injects, auto_symbols=auto_symbols)
    return SimpleNamespace(bound_here=bound_here, prefix=module, tail=None,
                           is_expr=False, injects=injects, auto_symbols=auto_symbols)


# Bound captured output in the worker, before it reaches the protocol pipe.
# This is an encoded JSON budget, so non-ASCII and control characters cannot
# expand a seemingly small response beyond the parent's stream limit.
_MAX_CAPTURED_STDOUT_JSON_BYTES = 2 * 1024 * 1024
_MAX_RESPONSE_JSON_BYTES = 6 * 1024 * 1024
_MAX_STDOUT_EVENTS = 1_000
_CAPTURE_TRUNCATION_MARKER = "\n… [output truncated]"


class _BoundedStdout(io.StringIO):
    """Capture a bounded prefix while preserving the file write contract."""

    def __init__(self) -> None:
        super().__init__()
        self._remaining = _MAX_CAPTURED_STDOUT_JSON_BYTES
        self._truncated = False

    def _capture(self, text: str) -> str:
        if not isinstance(text, str):
            raise TypeError("write() argument must be str")
        if self._truncated:
            return ""
        candidate = text[:self._remaining]
        size = len(json.dumps(candidate)) - 2
        if size > self._remaining:
            low, high = 0, len(candidate)
            while low < high:
                mid = (low + high + 1) // 2
                if len(json.dumps(candidate[:mid])) - 2 <= self._remaining:
                    low = mid
                else:
                    high = mid - 1
            candidate = candidate[:low]
            size = len(json.dumps(candidate)) - 2
        self._remaining -= size
        self._truncated |= len(candidate) != len(text)
        super().write(candidate)
        return candidate

    def write(self, text: str) -> int:
        self._capture(text)
        return len(text)

    def getvalue(self) -> str:
        text = super().getvalue()
        return text + _CAPTURE_TRUNCATION_MARKER if self._truncated else text


class _DiscardStdout(io.StringIO):
    """Discard output without buffering it when capture was not requested."""

    def write(self, text: str) -> int:
        if not isinstance(text, str):
            raise TypeError("write() argument must be str")
        return len(text)


class _StreamingStdout(_BoundedStdout):
    """Capture and emit bounded stdout as completed lines."""

    def __init__(self, msg_id: str, sink) -> None:
        super().__init__()
        self._msg_id = msg_id
        self._sink = sink
        self._pending = io.StringIO()
        self._events = 0

    def write(self, text: str) -> int:
        captured = self._capture(text)
        while captured and self._events < _MAX_STDOUT_EVENTS:
            line, separator, captured = captured.partition("\n")
            self._pending.write(line)
            if not separator:
                break
            self._emit(self._pending.getvalue())
            self._pending = io.StringIO()
        return len(text)

    def flush(self) -> None:
        if self._pending.tell() and self._events < _MAX_STDOUT_EVENTS:
            self._emit(self._pending.getvalue())
            self._pending = io.StringIO()

    def _emit(self, line: str) -> None:
        self._events += 1
        print(
            json.dumps({"type": "stdout", "id": self._msg_id, "text": line}),
            file=self._sink,
            flush=True,
        )


# The JSON protocol's private stream, populated by _shield_protocol_stream()
# when running as the actual worker process. None means "not shielded" -- the
# in-process test harness -- and the protocol falls back to sys.stdout.
_PROTOCOL: Any = None


def _protocol_stream() -> Any:
    return _PROTOCOL if _PROTOCOL is not None else sys.stdout


def _shield_protocol_stream() -> None:
    """Move the JSON protocol off descriptor 1.

    The parent reads protocol responses from the worker's descriptor 1 with
    readline(). redirect_stdout() rebinds only Python's sys.stdout -- a child
    process a Sage internal forks, or a C library writing to the descriptor
    directly, still lands mid-JSON-line and desyncs every request after it.
    So the pipe is duplicated to a private descriptor for the protocol, and
    descriptor 1 is pointed at stderr: raw writes surface as logged worker
    noise instead of framing corruption. Called from the entrypoint only --
    in-process tests must not have their own descriptors rewired.
    """
    global _PROTOCOL
    sys.stdout.flush()
    _PROTOCOL = os.fdopen(os.dup(1), "w", buffering=1, encoding="utf-8")
    os.dup2(2, 1)


def _execute(
    code: str,
    want_latex: bool,
    capture_stdout: bool,
    namespace: dict[str, Any],
    trusted: bool = False,
    stream_id: str | None = None,
    lost: dict[str, str] | None = None,
) -> dict[str, Any]:
    startup_error = _STARTUP_ERROR or _CONFINEMENT_ERROR
    if startup_error:
        return {
            "ok": False,
            "stdout": "",
            "error": {
                "type": "StartupError",
                "message": startup_error,
                "traceback": "",
            },
        }
    # stream_id turns the buffer into one that also emits line events.
    if capture_stdout and stream_id is not None:
        stdout_buffer: io.StringIO | None = _StreamingStdout(stream_id, _protocol_stream())
    elif capture_stdout:
        stdout_buffer = _BoundedStdout()
    else:
        stdout_buffer = None
    start = time.perf_counter()

    try:
        compiled = _split_code(
            code, trusted=trusted, session_names=_CALLER_BOUND_NAMES,
            withheld=_WITHHELD_NAMES, lost=lost,
        )
    except Exception as exc:
        return _error_payload(exc, stdout_buffer.getvalue() if stdout_buffer else "")

    # A namespace without builtins would get the interpreter's own from exec --
    # `open`, `eval` and all -- and none of the boundary's guards, which every
    # compiled tree calls. The worker's namespaces always carry the restricted
    # set; this makes that true of any namespace handed in.
    namespace.setdefault("__builtins__", _restricted_builtins())
    before_trusted = frozenset(namespace) if trusted else frozenset()
    before_execution = set(namespace) if compiled.injects and not trusted else set()
    # Declare the symbol-shaped free names the validator approved, so `w + 1`
    # runs instead of raising NameError. Session state is preserved: a name the
    # caller already assigned is not overwritten.
    _declare_symbols(namespace, getattr(compiled, "auto_symbols", frozenset()))
    try:
        with contextlib.redirect_stdout(stdout_buffer or _DiscardStdout()):
            # The sandbox's one execution point: `compiled` passed the validator.
            exec(compile(compiled.prefix, "<sagecell>", "exec"), namespace)  # noqa: S102
            if isinstance(stdout_buffer, _StreamingStdout):
                stdout_buffer.flush()   # emit a trailing line with no newline
            result_obj = None
            result_type = "statement"
            if compiled.is_expr and compiled.tail is not None:
                result_obj = eval(  # noqa: S307 - the validated tail, as above
                    compile(compiled.tail, "<sagecell>", "eval"), namespace
                )
                result_type = "expression"
            if isinstance(stdout_buffer, _StreamingStdout):
                stdout_buffer.flush()
        if compiled.injects and not trusted:
            # Only for a snippet that *asked* for an injection, and only for
            # names that were not there before it ran. A namespace diff is not
            # trusted in general -- `lazy_import('os', 'system')` gains a
            # binding without reading a forbidden name, which is why
            # _CALLER_BOUND_NAMES is built from the AST -- so this is gated on
            # the caller having written the call, and `lazy_import` itself is
            # scrubbed from the namespace and refused by name.
            _CALLER_BOUND_NAMES.update(set(namespace) - before_execution)
        stdout_value = stdout_buffer.getvalue() if stdout_buffer else ""
        if result_obj is not None and not trusted:
            # `_` is the previous result, as in every REPL Sage ships. It was
            # refused 694 times across SageMath's own doctests -- `_.parent()`,
            # `_.simplify()` -- and never for a security reason: this worker
            # simply never bound it. A session that keeps variables between
            # calls can keep this one. Caller code only: a tool's generated
            # snippet must not move it, or `_` would mean whichever helper the
            # model happened to call in between.
            namespace["_"] = result_obj
            _CALLER_BOUND_NAMES.add("_")
        result_repr = None if result_obj is None else _format_result(result_obj)
        latex_repr = _latex(result_obj) if result_obj is not None and want_latex else None
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        return {
            "ok": True,
            "result_type": result_type,
            "result": result_repr,
            "latex": latex_repr,
            "stdout": stdout_value,
            "elapsed_ms": elapsed_ms,
        }
    except KeyboardInterrupt:
        # SIGINT from the parent means "abandon this computation", not "die".
        # KeyboardInterrupt is a BaseException, so the handler below does not
        # catch it; without this the worker would exit and take the namespace
        # with it, which is exactly what interrupting is meant to avoid.
        return {
            "ok": False,
            "stdout": stdout_buffer.getvalue() if stdout_buffer else "",
            "error": {
                "type": "Interrupted",
                "message": "Computation interrupted; session state is preserved.",
                "traceback": "",
            },
        }
    except SystemExit as exc:
        # Also a BaseException. `raise SystemExit` in caller code, or a library
        # calling `sys.exit` (dot2tex does when Graphviz is missing), ended the
        # worker and the session's variables with it (REVIEW_ACTIONS 122).
        payload = _error_payload(exc, stdout_buffer.getvalue() if stdout_buffer else "")
        try:
            code = repr(exc.code)
        except BaseException:  # the exit value is caller code too
            code = "a value that cannot be shown"
        payload["error"]["message"] = (
            f"The code exited (SystemExit {code}); the worker keeps running "
            "and the session's variables are kept."
        )
        return payload
    except Exception as exc:
        return _error_payload(
            exc,
            stdout_buffer.getvalue() if stdout_buffer else "",
            lambda error: _values_called(error, (compiled.prefix, compiled.tail), namespace),
        )
    except BaseException as exc:
        # The rest of the family: `raise GeneratorExit`, `raise BaseException()`,
        # a BaseExceptionGroup, raised by caller code or a library. None is a
        # reason to end the session (second review of #364).
        return _error_payload(exc, stdout_buffer.getvalue() if stdout_buffer else "")


    finally:
        if trusted:
            # The prelude runs `from sage.all import *` in this namespace and
            # runs *first*, so a tool call that raises has already repopulated
            # it by the time it fails. Sealing only on the success path left
            # every failing call -- a singular matrix, a bad bound, an
            # interrupted computation -- holding the door open, and that was
            # remote code execution. KeyboardInterrupt is a BaseException, so
            # this has to be `finally` rather than a cleanup in `except`.
            # Two sources, because neither is complete on its own: the AST
            # catches an overwrite of a name the caller already had, and the
            # key diff catches what `from sage.all import *` brings in, which
            # no AST walk enumerates.
            _reseal_firmly(
                namespace,
                (frozenset(namespace) - before_trusted) | compiled.bound_here,
            )

def _protocol_error(kind: str, message: str, msg_id: object = None) -> dict[str, Any]:
    """The response for a frame that cannot be served."""
    return {"ok": False, "id": msg_id, "error": {"type": kind, "message": message}}


def _encode_response(response: dict[str, Any]) -> str:
    """Keep each protocol line below the reader's bounded frame size."""
    encoded = json.dumps(response)
    if len(encoded) <= _MAX_RESPONSE_JSON_BYTES:
        return encoded
    limited = _protocol_error(
        "OutputTooLarge", "Result exceeds the worker response limit", response.get("id")
    )
    limited.update({key: response[key] for key in ("names", "symbols") if key in response})
    encoded = json.dumps(limited)
    if len(encoded) > _MAX_RESPONSE_JSON_BYTES:
        return json.dumps(_protocol_error(
            "OutputTooLarge", "Result exceeds the worker response limit", response.get("id")
        ))
    return encoded


def _read_frame(line: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Parse one protocol line into `(frame, error)`.

    Exactly one of the two is set, or both are None for a blank line that the
    loop skips. Pure, so the whole malformed-input surface can be fuzzed
    without a subprocess (`fuzz/fuzz_protocol.py`).

    It exists because the checks it now performs were missing. The worker
    holds the session's entire namespace, so an uncaught exception here does
    not drop one request -- it discards every variable the caller has built
    and leaves the parent with a closed pipe and no reason. Two shapes did
    exactly that: any well-formed JSON that is not an object (`[].get` is an
    AttributeError), and an execute frame with no `code` (a KeyError). Frames
    come from `session.py`, so neither was reachable from a caller; both were
    one bug in that file away from a dead session (REVIEW_ACTIONS 91).
    """
    line = line.strip()
    if not line:
        return None, None
    try:
        message = json.loads(line)
    except (json.JSONDecodeError, RecursionError):
        return None, _protocol_error("JSONDecodeError", "Invalid JSON payload")
    if not isinstance(message, dict):
        return None, _protocol_error(
            "InvalidFrame", f"Expected a JSON object, got {type(message).__name__}"
        )
    if message.get("type") == "execute" and "code" not in message:
        return None, _protocol_error(
            "InvalidFrame", "An execute frame needs 'code'", message.get("id")
        )
    return message, None


def _harden_process() -> None:
    """Run in a private directory, judge every process start (item 121) and
    every string Sage evaluates as Python (item 126), and confine the process
    and its children with Landlock (item 128).

    `spawns` admits only Sage's mathematics programs, with plain options and
    paths inside the temporary directory; a file name with no `/` lands in the
    working directory, which is now this private one rather than wherever the
    server was started. `evals` lets runtime text Sage evaluates hold only
    mathematics. Called once, after the first namespace is built (importing
    Sage starts programs of its own), and only by the worker process: an audit
    hook cannot be removed, so tests must never install one.
    """
    global _WORKSPACE
    _WORKSPACE = tempfile.TemporaryDirectory(prefix="sagemath-mcp-worker-")
    os.chdir(_WORKSPACE.name)
    spawns.install([_WORKSPACE.name, *_sage_temporary_directory()])
    evals.install()
    _guard_attribute_copiers(list(sys.modules.values()))
    _confine_worker()


# Where programs keep files under the home directory unless told otherwise.
_HOME_LOCATIONS = {
    "XDG_CACHE_HOME": ".cache", "XDG_CONFIG_HOME": ".config",
    "XDG_DATA_HOME": ".local/share", "XDG_STATE_HOME": ".local/state",
}


def _private_home(environ: MutableMapping[str, str]) -> None:
    """Give the worker a home and a temporary directory of its own before it
    imports Sage (item 128).

    What Sage keeps in `DOT_SAGE` runs in every later Sage: `sage-env` sources
    `sagerc` as shell code, Sage unpickles its lazy-import cache and puts
    `DOT_SAGE/local` (`PYTHONUSERBASE`) on `sys.path`, and Maxima loads the
    compiled packages in `MAXIMA_USERDIR/binary`; `~/.cache` holds pip's and
    uv's caches. A worker that may write there can plant code that runs outside
    Landlock: in the next worker before it confines itself, or in the user's
    own Sage. So `DOT_SAGE` and every variable `sage-env` derived from it
    (`MAXIMA_USERDIR`, `MPLCONFIGDIR`, `PYTHONUSERBASE`, ...), the XDG
    directories and `TMPDIR` point into the directory the server made for this
    worker (`SAGEMATH_MCP_WORKER_DIR`), which no other worker may write, and
    the real home is only read. `HOME` itself moves there only after the
    startup code has run (`_enter_private_home`), so an operator's startup code
    may still name `~`. Maxima's compiled packages are copied in, from where
    the worker cannot write: one of them takes 2.7 s to compile.
    """
    global _WORKER_DIRECTORY, _HOME, _REAL_HOME, _OWN_DIRECTORY
    real_home = environ.get("HOME") or os.path.expanduser("~")
    real_dot_sage = (environ.get("DOT_SAGE") or os.path.join(real_home, ".sage")).rstrip("/")
    real_userdir = environ.get("MAXIMA_USERDIR") or os.path.join(real_home, ".maxima")
    given = environ.pop("SAGEMATH_MCP_WORKER_DIR", "")
    if not os.path.isdir(given):
        _OWN_DIRECTORY = tempfile.TemporaryDirectory(prefix="sagemath-mcp-worker-")
        given = _OWN_DIRECTORY.name
    _WORKER_DIRECTORY, _REAL_HOME = given, real_home
    _HOME = home = os.path.join(given, "home")
    temporary = os.path.join(given, "tmp")
    for directory in (home, temporary):
        os.makedirs(directory, mode=0o700, exist_ok=True)
    dot_sage = os.path.join(home, ".sage")
    for name, value in list(environ.items()):
        if value == real_dot_sage or value.startswith(real_dot_sage + "/"):
            environ[name] = dot_sage + value[len(real_dot_sage):]
    environ.setdefault("DOT_SAGE", dot_sage)
    if not environ.get("MAXIMA_USERDIR", "").startswith(dot_sage):
        environ["MAXIMA_USERDIR"] = os.path.join(home, ".maxima")
    environ.setdefault("MPLCONFIGDIR", os.path.join(home, ".config", "matplotlib"))
    for name, location in _HOME_LOCATIONS.items():
        environ[name] = os.path.join(home, location)
    environ.pop("XDG_RUNTIME_DIR", None)  # the session bus lives there
    environ["TMPDIR"] = tempfile.tempdir = temporary
    for seed in (os.path.join(real_userdir, "binary"), MAXIMA_BINARY_SEED):
        with contextlib.suppress(OSError, shutil.Error):
            shutil.copytree(
                seed, os.path.join(environ["MAXIMA_USERDIR"], "binary"), dirs_exist_ok=True
            )


def _enter_private_home(environ: MutableMapping[str, str]) -> None:
    """Move `HOME` into the worker's own directory, once the startup code has
    run, before the worker confines itself."""
    if _HOME is not None:
        environ["HOME"] = _HOME


def _confine_worker() -> None:
    """Landlock: read what is installed, write only the worker's directories,
    no TCP (item 128). Last, because importing Sage reads and writes more.
    Where Landlock is unavailable the worker says so once on stderr, which the
    server logs; with `SAGEMATH_MCP_SECURITY_REQUIRE_LANDLOCK=1` every call is
    refused instead."""
    global _CONFINEMENT, _CONFINEMENT_ERROR
    assert _WORKSPACE is not None  # noqa: S101 - set by _harden_process first
    own = [_WORKER_DIRECTORY] if _WORKER_DIRECTORY is not None else []
    writable = [_WORKSPACE.name, *own, *_sage_temporary_directory()]
    real_home = _REAL_HOME or os.path.expanduser("~")
    _CONFINEMENT = landlock.confine(landlock.worker_rules(writable, [real_home]))
    if _CONFINEMENT.confined:
        return
    print(f"worker runs without Landlock: {_CONFINEMENT.reason}", file=sys.stderr, flush=True)
    if landlock.required():
        _CONFINEMENT_ERROR = (
            f"This server requires Landlock ({landlock.REQUIRE_VARIABLE}=1), and the worker "
            f"cannot confine itself: {_CONFINEMENT.reason}. Set {landlock.REQUIRE_VARIABLE}=0 "
            "to run without it."
        )


def _startup_code(preload: str) -> types.CodeType:
    """The startup code, compiled under the name the evaluation gate knows as
    the worker's own (item 126): on a reset it runs again under the gate."""
    return compile(preload, "<sagemcp-startup>", "exec")


def _run_startup_again(preload: str, ns: dict[str, Any]) -> bool:
    """Run the startup code in the directory it first ran in; False if it
    cannot run there now."""
    try:
        os.chdir(_STARTUP_DIRECTORY)
        exec(_startup_code(preload), ns)  # noqa: S102 - the server's own startup code
        return True
    except BaseException:  # an interrupt or an exit too: reuse what it bound
        return False
    finally:
        os.chdir(cast(tempfile.TemporaryDirectory, _WORKSPACE).name)


def _sage_temporary_directory() -> list[str]:
    """Sage's own temporary directory, where `tmp_filename()` puts PALP's
    input and output; none without Sage, or if a Sage moves it."""
    if PURE_PYTHON:
        return []
    try:
        temporary_file: Any = importlib.import_module("sage.misc.temporary_file")
        return [str(temporary_file.TMP_DIR_FILENAME_BASE.name)]
    except (ImportError, AttributeError):
        return []


def _main(*, harden: bool = False) -> int:
    if harden:
        _private_home(os.environ)
    namespace = _build_namespace()
    if harden:
        _enter_private_home(os.environ)
        _harden_process()
    while True:
        try:
            raw = sys.stdin.readline()
        except KeyboardInterrupt:
            # An interrupt that lands while the worker is idle has nothing to
            # cancel. Swallow it and keep serving rather than exiting.
            continue
        if not raw:
            break
        message, error = _read_frame(raw)
        if error is not None:
            print(json.dumps(error), file=_protocol_stream(), flush=True)
            continue
        if message is None:
            continue
        msg_type = message.get("type")
        msg_id = message.get("id")

        if msg_type == "execute":
            try:
                response = _execute(
                    code=message["code"],
                    want_latex=bool(message.get("want_latex", False)),
                    capture_stdout=bool(message.get("capture_stdout", True)),
                    namespace=namespace,
                    trusted=bool(message.get("trusted", False)),
                    stream_id=msg_id if message.get("stream") else None,
                    lost=message.get("lost"),
                )
            except BaseException as exc:
                # The last resort: whatever gets past `_execute`'s own handlers,
                # such as an interrupt while a snippet is validated, costs this
                # call, not the session (second review of #364). Not after a
                # trusted call: its reseal may not have run, so the namespace
                # may still hold what its prelude put back, and the worker ends
                # as it did before (review of #364 before 0.14.1).
                if message.get("trusted"):
                    raise
                response = _error_payload(exc, "")
            names = _caller_names(namespace)
            response.update(names)
            response["id"] = msg_id
            print(_encode_response(response), file=_protocol_stream(), flush=True)
        elif msg_type == "reset":
            namespace = _build_namespace()
            print(json.dumps({"ok": True, "id": msg_id}), file=_protocol_stream(), flush=True)
        elif msg_type == "status":
            status = {"ok": True, "id": msg_id, "confinement": _CONFINEMENT.describe()}
            print(json.dumps(status), file=_protocol_stream(), flush=True)
        elif msg_type == "shutdown":
            print(json.dumps({"ok": True, "id": msg_id}), file=_protocol_stream(), flush=True)
            return 0
        else:
            print(
                json.dumps(
                    {
                        "ok": False,
                        "id": msg_id,
                        "error": {
                            "type": "ValueError",
                            "message": f"Unsupported message type: {msg_type}",
                        },
                    }
                ),
                file=_protocol_stream(),
                flush=True,
            )
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entrypoint
    _shield_protocol_stream()
    sys.exit(_main(harden=True))
