"""What `copy` may apply as an object's state (items 130 and 131).

`copy` and `deepcopy` rebuild an object from what its `__reduce__` returns
and then apply the state to it, past every check on a store. The worker
installs `guarded_reconstruct` as `copy._reconstruct` (with the guarded
`functools.update_wrapper`, in `_sage_worker._guard_attribute_copiers`): the
state goes only onto an object of the copied object's own class, checked
and copied first (`_settled_state`).

Split out of `_sage_worker.py`. Nothing here is handed to caller code, and
nothing reads the worker's state; the worker reads `guarded_reconstruct`
through this module.
"""

from __future__ import annotations

import copy
import types
from typing import Any

from sagemath_mcp import arguments
from sagemath_mcp.policy import SecurityViolation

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


def guarded_reconstruct(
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
