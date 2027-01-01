"""The narrow exception to the import ban.

``rewrite_permitted_imports`` turns the few imports that change nothing, and
the vetted ``from <module> import *`` lines, into the names they would bind,
before validation sees the code.
"""

from __future__ import annotations

import ast
from collections.abc import Callable, Iterable
from typing import cast

from .arguments import NAMESPACE_GUARDED
from .policy import SECURITY_POLICY, SecurityPolicy
from .refusals import false_friend

# The names the worker's namespace holds as its own guard or shim over Sage's
# object: the functions item 129 guards, `sage_wraps` (item 124) and the caller
# shims `attrcall` and `set_verbose`. A vetted module that re-exports one holds
# Sage's unguarded object under the same name, so no import and no dotted
# spelling may bind it from there (item 138): `from sage.modular.dims import
# factor, CO_delta` bound the unguarded `factor`. The caller keeps the
# namespace's, the same function behind its guard.
# `test_the_guarded_names_are_every_guard_the_worker_installs` keeps this in step.
GUARDED_NAMES: frozenset[str] = NAMESPACE_GUARDED | frozenset(
    {"sage_wraps", "attrcall", "set_verbose"}
)


def vetted_names(policy: SecurityPolicy, module: str | None) -> frozenset[str] | None:
    """The names an import from *module*, or its dotted spelling, may bind:
    the module's screened list without `GUARDED_NAMES`. None when the module
    is not vetted. Every authorization a star-export list grants reads it
    here: the star expansion, the explicit import and the dotted chain."""
    names = policy.star_export_modules.get(module or "")
    return None if names is None else names - GUARDED_NAMES


def rewrite_permitted_imports(
    module: ast.Module,
    *,
    offered: frozenset[str] | set[str],
    policy: SecurityPolicy | None = None,
    present: Callable[[str, list[str]], Iterable[str]] | None = None,
) -> ast.Module:
    """Drop the imports that would change nothing, before anything is validated.

    Callers cannot import, and that rule is load-bearing: an import is how you
    get back everything the namespace scrub removed (item 27). But a great deal
    of what arrives would achieve *nothing* -- a reflex line at the top of a
    snippet, or a name the namespace already holds -- and refusing those costs
    the whole snippet for no gain. Gemini opens numerical work with
    `import numpy as np` and then never uses `np`; that line was worth ignoring,
    not erroring on.

    Three shapes are dropped, and the safety of all three is one argument:
    **nothing is imported, so nothing new becomes reachable.**

    1. `from X import a, b` where every name is already offered, and X is
       not a vetted module (whose names bind its own objects, item 139). The
       source module is never touched, so what it is does not matter: the
       caller ends up with the object they could already read. An alias is checked against
       the name being *imported*, not the alias, so `from sage.all import os as
       m` is still refused -- that was a real bypass. Not when a name means
       something else here (`refusals.false_friend`, item 137): the caller
       asked for itertools' `product` and would get Sage's symbolic one, so
       that import stays in place and is refused with what to write instead.
    2. `from sage.all import *`, which is what the namespace already is.
    3. A plain `import X` whose bound name is never read in this snippet.

    Everything else is left in place for the validator to refuse, with a message
    that now names the alternative.

    A vetted ``from <module> import *`` is expanded to the names its screen
    listed. *present*, given the module and that list, says which of them the
    installed module has: the list is generated from one Sage and the server
    runs on others, and one missing name fails an explicit import whole. Its
    answer can only narrow the list.
    """
    policy = policy or SECURITY_POLICY
    if not policy.enforce_name_allowlist:
        return module

    read: set[str] = {
        node.id
        for node in ast.walk(module)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
    }
    read |= {
        segment
        for node in ast.walk(module)
        if isinstance(node, ast.Attribute)
        for segment in attribute_segments(node)
    }

    def replacement(node: ast.Import | ast.ImportFrom) -> list[ast.stmt] | None:
        """The statements to put in place of *node*, or None to leave it alone."""
        bound_by = {(alias.asname or alias.name).split(".", 1)[0] for alias in node.names}

        if any(alias.name == "*" for alias in node.names):
            # Only from the namespace's own source, and only as a no-op.
            if isinstance(node, ast.ImportFrom) and node.module in ("sage.all", "sage"):
                return []
            # A vetted module's star import is expanded to its screened names, so
            # what runs is exactly what was reviewed. The validator then permits
            # the explicit import and the names bind as the caller's own.
            if isinstance(node, ast.ImportFrom) and node.module in policy.star_export_modules:
                # Not the names the namespace guards (items 129, 138): the star
                # would rebind `factor` to the module's unguarded object.
                screened = sorted(cast(frozenset[str], vetted_names(policy, node.module)))
                if present is not None:
                    found = set(present(node.module, screened))
                    screened = [name for name in screened if name in found]
                if screened:
                    expanded = ast.ImportFrom(
                        module=node.module,
                        names=[ast.alias(name=name, asname=None) for name in screened],
                        level=0,
                    )
                    return [ast.copy_location(expanded, node)]
            return None

        if isinstance(node, ast.Import) and not bound_by & read:
            # A plain `import numpy as np` that nothing reads is a reflex line,
            # and dropping it cannot change the result.
            #
            # Deliberately NOT extended to `from X import Y`. That form names a
            # specific object, and a caller who asks for one this server does
            # not offer deserves to be told now rather than on the next call,
            # when the failure has moved to a bare `Y` and says nothing about
            # the import. Measured against SageMath's own doctests, dropping
            # unused from-imports moved acceptance from 98.6% to 91.0% -- 32,000
            # examples whose clear refusal became a confusing one.
            return []

        if isinstance(node, ast.ImportFrom):
            listed = policy.star_export_modules.get(node.module or "")
            if listed is not None and all(alias.name in listed for alias in node.names):
                # A vetted module's names bind its own objects, as its star
                # import binds them (item 139): `from itertools import product`
                # is itertools' `product`, though the namespace offers Sage's
                # symbolic one under that name. The guarded names stay the
                # namespace's (item 138), and so does a listed name this
                # runtime's module lacks, when the namespace offers it, as the
                # star expansion narrows to what the module has. A listed name
                # that is neither stays, and fails as any missing import does.
                candidates = [a.name for a in node.names if a.name not in GUARDED_NAMES]
                module_name = cast(str, node.module)  # vetted, so named
                found = set(present(module_name, candidates) if present else candidates)
                namespace = [
                    alias for alias in node.names
                    if alias.name in GUARDED_NAMES
                    or (alias.name not in found and alias.name in offered)
                ]
                kept = [alias for alias in node.names if alias not in namespace]
                statements: list[ast.stmt] = _aliases_of(namespace)
                if kept:
                    statements.insert(0, ast.copy_location(
                        ast.ImportFrom(module=node.module, names=kept, level=0), node
                    ))
                return statements
            wanted = [alias.name for alias in node.names]
            if all(name in offered for name in wanted) and not any(
                false_friend(node.module, name) for name in wanted
            ):
                # Bind the object the caller could already read. Only an alias
                # needs a statement; without one the name is already correct.
                return _aliases_of(node.names)
        # `import X` binds a module object, which is a capability even when the
        # name looks familiar: `import sage.misc.persist` is not a no-op.
        return None

    changed = False
    body: list[ast.stmt] = []
    for statement in module.body:
        if isinstance(statement, (ast.Import, ast.ImportFrom)):
            substitute = replacement(statement)
            if substitute is not None:
                body.extend(substitute)
                changed = True
                continue
        body.append(statement)

    if not changed:
        return module
    rewritten = ast.Module(body=body, type_ignores=list(module.type_ignores))
    ast.fix_missing_locations(rewritten)
    return rewritten


def _aliases_of(names: list[ast.alias]) -> list[ast.stmt]:
    """Bind each aliased name to the object the namespace already holds under
    the original name. Without an alias the name is already correct."""
    return [
        ast.Assign(
            targets=[ast.Name(id=alias.asname, ctx=ast.Store())],
            value=ast.Name(id=alias.name, ctx=ast.Load()),
        )
        for alias in names
        if alias.asname
    ]


def attribute_segments(node: ast.Attribute) -> list[str]:
    """Return every dotted segment of an attribute chain, root first.

    Checking only one level let sage.misc.temporary_file.os.getuid() through,
    because func.value was an Attribute rather than a Name. Checking only the
    root is not enough either: there the root is the permitted `sage` and the
    forbidden `os` sits in the middle of the chain.
    """
    segments: list[str] = []
    current: ast.expr = node
    while isinstance(current, ast.Attribute):
        segments.append(current.attr)
        current = current.value
    if isinstance(current, ast.Name):
        segments.append(current.id)
    segments.reverse()
    return segments
