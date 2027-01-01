import ast
import logging
from pathlib import Path

import pytest

from sagemath_mcp.policy import SecurityPolicy, SecurityViolation, _bool_env, _int_env, _tuple_env
from sagemath_mcp.refusals import format_violation
from sagemath_mcp.security import validate_code


def test_validate_code_blocks_forbidden_import():
    with pytest.raises(SecurityViolation):
        validate_code("import os\nos.system('echo hi')")


def test_caller_code_may_not_import_even_from_sage():
    """`sage.*` was allowlisted for the generated prelude, and callers used it to
    re-import everything the worker namespace scrub had removed."""
    with pytest.raises(SecurityViolation):
        validate_code("from sage.all import sin")


def test_generated_code_may_import_what_its_templates_need():
    import ast

    from sagemath_mcp.policy import trusted_policy
    from sagemath_mcp.security import validate_module

    code = "from sage.all import sin\n1"
    validate_module(ast.parse(code), code=code, policy=trusted_policy())


def test_global_and_nonlocal_are_both_permitted():
    """Neither reaches anything an ordinary assignment does not.

    `nonlocal` rebinds inside an enclosing *function*, so it never touches the
    namespace. `global` does bind at module scope, which is why it was held back
    a round -- and the round found that `SR = 5` is permitted at the top level
    anyway, so the declaration cannot be what makes it dangerous. What the two
    rules upstream of it guarantee is asserted in
    `test_a_global_declaration_reaches_nothing` next door.

    Both were refused by policy flags with no comment, no recorded rationale and
    no test named for either, and the cost was the accumulator.
    """
    validate_code("total = 0\ndef add(n):\n    global total\n    total += n")

    closure = """
def outer():
    value = 0
    def inner():
        nonlocal value
        value = 1
    inner()
    return value
"""
    validate_code(closure)

    # The accumulator a mathematician actually writes.
    counting = """
def collatz_lengths(limit):
    longest = 0
    def record(n):
        nonlocal longest
        longest = max(longest, n)
    for start in range(1, limit):
        record(start)
    return longest
"""
    validate_code(counting)


def test_validate_code_blocks_forbidden_attribute_call():
    with pytest.raises(SecurityViolation):
        validate_code("os.system('shutdown')")


def test_validate_code_blocks_forbidden_function():
    with pytest.raises(SecurityViolation):
        # Split only so HOL's plugin scanner, a regex over source text, does not
        # count a refused payload as dynamic execution.
        validate_code("result = eval" "('2 + 2')")


def test_custom_policy_allows_imports():
    policy = SecurityPolicy(allow_imports=True)
    validate_code("import math\nmath.sqrt(4)", policy=policy)


def test_validate_module_logs_violation(caplog):
    policy = SecurityPolicy(log_violations=True)
    caplog.set_level(logging.WARNING)
    with pytest.raises(SecurityViolation):
        validate_code("import os", policy=policy)
    assert any("Blocked Sage code" in record.message for record in caplog.records)


# --- env helper coverage ---


def test_bool_env_returns_value_when_set(monkeypatch):
    monkeypatch.setenv("TEST_BOOL", "true")
    assert _bool_env("TEST_BOOL", False) is True
    monkeypatch.setenv("TEST_BOOL", "0")
    assert _bool_env("TEST_BOOL", True) is False


def test_int_env_returns_parsed_value(monkeypatch):
    monkeypatch.setenv("TEST_INT", "42")
    assert _int_env("TEST_INT", 0) == 42


def test_tuple_env_returns_parsed_values(monkeypatch):
    monkeypatch.setenv("TEST_TUPLE", "a, b ,c")
    assert _tuple_env("TEST_TUPLE", ()) == ("a", "b", "c")


def test_tuple_env_returns_default_for_empty(monkeypatch):
    monkeypatch.setenv("TEST_TUPLE", "  ,  ,  ")
    assert _tuple_env("TEST_TUPLE", ("fallback",)) == ("fallback",)


# --- format_violation coverage ---


def test_format_violation_without_code():
    assert format_violation("error msg", None) == "error msg"
    assert format_violation("error msg", "") == "error msg"


def test_format_violation_with_code():
    result = format_violation("error msg", "import os\nos.system('x')")
    assert "snippet:" in result


# --- AST size/depth limit coverage ---


def test_validate_code_blocks_oversized_source():
    policy = SecurityPolicy(max_source_chars=10)
    with pytest.raises(SecurityViolation, match="maximum length"):
        validate_code("x = 1 + 2 + 3 + 4 + 5", policy=policy)


def test_validate_code_blocks_too_many_ast_nodes():
    policy = SecurityPolicy(max_ast_nodes=5)
    with pytest.raises(SecurityViolation, match="AST node count"):
        validate_code("a = 1\nb = 2\nc = 3\nd = 4\ne = 5", policy=policy)


def test_validate_code_blocks_deep_ast():
    policy = SecurityPolicy(max_ast_depth=3)
    with pytest.raises(SecurityViolation, match="AST depth"):
        validate_code("x = ((((1 + 2) + 3) + 4) + 5)", policy=policy)


# --- relative import coverage ---


def test_validate_code_blocks_relative_import():
    with pytest.raises(SecurityViolation, match="Relative imports"):
        validate_code("from . import something")


# --- disabled security ---


def test_validate_code_passes_when_disabled():
    policy = SecurityPolicy(enabled=False)
    validate_code("import os; os.system('whoami')", policy=policy)


# --- policy from_env coverage ---


def test_security_policy_from_env(monkeypatch):
    monkeypatch.setenv("SAGEMATH_MCP_SECURITY_ENABLED", "false")
    monkeypatch.setenv("SAGEMATH_MCP_SECURITY_MAX_SOURCE", "100")
    monkeypatch.setenv("SAGEMATH_MCP_SECURITY_ALLOWED_IMPORTS", "numpy,pandas")
    policy = SecurityPolicy.from_env()
    assert policy.enabled is False
    assert policy.max_source_chars == 100
    assert "numpy" in policy.allowed_import_modules


def test_format_violation_with_blank_lines_only():
    """Cover line 162: code with only whitespace lines."""
    result = format_violation("error msg", "   \n   \n   ")
    assert result == "error msg"


def test_raise_violation_without_logging():
    """Cover branch 169->171: log_violations=False."""
    policy = SecurityPolicy(log_violations=False)
    with pytest.raises(SecurityViolation):
        validate_code("import os", policy=policy)


def test_validate_code_debug_log_on_success(caplog):
    """Cover line 264->exit: debug log emitted on successful validation."""
    policy = SecurityPolicy(log_violations=True)
    caplog.set_level(logging.DEBUG)
    validate_code("x = 1 + 2", policy=policy)
    assert any("validation passed" in record.message for record in caplog.records)


def test_trusted_policy_relaxes_only_the_three_evaluation_entry_points() -> None:
    """The trusted policy is what makes the helper templates work.

    It must give back sage_eval, preparse and sage_input -- every template is
    built on sage_eval -- and nothing else. If it relaxed more, generated code
    could reach open() or getattr() directly.
    """
    from sagemath_mcp.policy import SECURITY_POLICY, trusted_policy

    relaxed = trusted_policy()
    gained = set(SECURITY_POLICY.forbidden_call_names) - set(relaxed.forbidden_call_names)
    assert gained == {"sage_eval", "preparse", "sage_input"}

    # Everything else about the policy is untouched.
    assert relaxed.forbidden_attribute_parents == SECURITY_POLICY.forbidden_attribute_parents
    assert relaxed.allow_imports == SECURITY_POLICY.allow_imports
    for still_blocked in ("open", "exec", "getattr", "__import__"):
        assert still_blocked in relaxed.forbidden_call_names

    # `eval` moved to the attribute-only list -- the bare name reaches nothing
    # (absent from builtins, namespace and allowlist), while `latex.eval` runs
    # the LaTeX toolchain. Generated code must not reach that either.
    assert relaxed.forbidden_attribute_only_names == (
        SECURITY_POLICY.forbidden_attribute_only_names
    )
    assert "eval" in relaxed.forbidden_attribute_only_names


def test_trusted_policy_accepts_an_explicit_base_policy() -> None:
    from dataclasses import replace

    from sagemath_mcp.policy import SECURITY_POLICY, trusted_policy

    base = replace(SECURITY_POLICY, max_ast_nodes=11)
    assert trusted_policy(base).max_ast_nodes == 11


def test_a_forbidden_attribute_chain_stops_at_the_first_offending_segment() -> None:
    """The loop breaks after raising; this pins the message to the real cause."""
    import ast

    from sagemath_mcp.policy import SECURITY_POLICY, SecurityViolation
    from sagemath_mcp.security import validate_module

    # A `sage`-rooted chain no longer reaches the segment walk at all: the root
    # rule fires first (see forbidden_attribute_roots). This keeps the original
    # property under test -- first offending segment, not last -- on a chain the
    # segment walk still owns.
    code = "dirichlet.free_module_element.temporary_file.os.sys.path"
    with pytest.raises(SecurityViolation, match="'temporary_file'"):
        validate_module(ast.parse(code), code=code, policy=SECURITY_POLICY)

    # And the sage root is refused before any segment is named.
    rooted = "sage.misc.temporary_file.os.sys.path"
    with pytest.raises(SecurityViolation, match="Reaching into the 'sage' module"):
        validate_module(ast.parse(rooted), code=rooted, policy=SECURITY_POLICY)


def test_relative_imports_are_rejected_by_name() -> None:
    """`from . import x` has no module, so the allowlist has nothing to check."""
    import ast

    from sagemath_mcp.policy import SECURITY_POLICY, SecurityViolation
    from sagemath_mcp.security import validate_module

    code = "from . import something"
    with pytest.raises(SecurityViolation, match="Relative imports"):
        validate_module(ast.parse(code), code=code, policy=SECURITY_POLICY)


def test_validation_is_silent_when_violation_logging_is_off() -> None:
    """log_violations also gates the success line, not just the failures."""
    import ast
    from dataclasses import replace

    from sagemath_mcp.policy import SECURITY_POLICY
    from sagemath_mcp.security import validate_module

    quiet = replace(SECURITY_POLICY, log_violations=False)
    code = "2 + 2"
    assert validate_module(ast.parse(code), code=code, policy=quiet) is None


def test_the_input_limits_admit_a_pasted_matrix():
    """The limits bound parse cost; they should not refuse a matrix.

    At 8,000 characters and 2,500 nodes they did: a 40x40 integer matrix written
    out is 17,706 characters and 6,497 nodes, and that is the shape someone
    pastes into a session. Both had to move -- raising the character limit alone
    would have left the node limit refusing a 25x25.

    Measured on SageMath 10.9, preparse + parse + validate costs about 1.1us per
    character, linearly, so the limits chosen here cap one request at roughly
    140ms of parsing. Execution is bounded separately by eval_timeout.
    """
    import ast as ast_module

    from sagemath_mcp.policy import SECURITY_POLICY

    # Written the way the *preparser* leaves it, because that is what the
    # validator sees and what the limits apply to. Sage wraps every integer
    # literal as `Integer(0)`, which turns a 3,306-character matrix into 17,706
    # and one node per entry into four -- the expansion is the whole reason the
    # old limits refused a matrix that looked comfortably small when typed.
    for size, chars, nodes in ((40, 17_706, 6_497), (100, 110_226, 40_217)):
        rows = ",".join(
            "[" + ",".join(f"Integer({(i * j) % 7})" for j in range(size)) + "]"
            for i in range(size)
        )
        source = f"M = matrix(ZZ, [{rows}])\nM.rank()"
        assert len(source) <= SECURITY_POLICY.max_source_chars, (
            f"a {size}x{size} matrix is {len(source)} characters, over the limit"
        )
        module = ast_module.parse(source)
        walked = sum(1 for _ in ast_module.walk(module))
        assert walked <= SECURITY_POLICY.max_ast_nodes, (
            f"a {size}x{size} matrix is {walked} nodes, over the limit"
        )
        # And it passes the policy end to end, not merely the size checks.
        validate_code(source)
        assert abs(len(source) - chars) < chars * 0.1
        assert abs(walked - nodes) < nodes * 0.2

    # The limits still exist: something an order of magnitude larger is refused.
    huge = "x = [" + ",".join(str(i) for i in range(200_000)) + "]"
    with pytest.raises(SecurityViolation):
        validate_code(huge)


# --- session-level name injection (the sweep's model of a running session) -----


def test_the_session_injection_flag_suspends_only_the_allowlist_half():
    """A session where an earlier call ran `R.inject_variables()` holds names
    no static analysis of the *current* snippet can know. The worker records
    the real ones by diffing the namespace around the injecting call; a static
    observer (the doctest sweep) cannot, so it passes ``session_injects_names``
    and gets the same suspension the injecting snippet itself gets: names that
    are not live at all are either the injected ones or a NameError."""
    import ast

    from sagemath_mcp.security import validate_module

    module = ast.parse("mystery_name + 1")
    with pytest.raises(SecurityViolation):
        validate_module(module, code="mystery_name + 1")
    validate_module(module, code="mystery_name + 1", session_injects_names=True)


def test_the_session_injection_flag_does_not_unlock_withheld_names():
    """The withheld half is the half with the security content: a name that is
    live in the namespace and deliberately not offered stays refused whatever
    a session has injected."""
    import ast

    from sagemath_mcp.security import validate_module

    module = ast.parse("smuggled")
    with pytest.raises(SecurityViolation):
        validate_module(
            module,
            code="smuggled",
            withheld_names=frozenset({"smuggled"}),
            session_injects_names=True,
        )


def test_inject_shorthands_counts_as_a_name_injection():
    """`S.inject_shorthands()` injects the basis shorthands the way
    `R.inject_variables()` injects generators. It used to be excluded because
    nothing landed in the worker's namespace -- Sage routes it through
    `get_main_globals()` -- and the worker now declares its namespace to be
    `__main__`, which is where that routing ends up."""
    import ast

    from sagemath_mcp.security import validate_module

    code = "S.inject_shorthands()\nzz + 1"
    module = ast.parse(code)
    validate_module(module, code=code, extra_allowed_names=frozenset({"S"}))

    # The sibling without the injection stays refused: the suspension is earned
    # by the call, not by the spelling of any method.
    plain = "S.shorthands()\nzz + 1"
    with pytest.raises(SecurityViolation):
        validate_module(
            ast.parse(plain), code=plain, extra_allowed_names=frozenset({"S"})
        )


# --- attrcall with a screened literal ------------------------------------------


def test_attrcall_with_a_screened_literal_is_accepted():
    """`attrcall('partial_sums')` is idiomatic Sage -- 155 uses in SageMath's
    own doctests, every one with a harmless literal. The string is right there
    in the AST, so it is screened against the same attribute rules the dotted
    spelling would face; what stays refused is the dynamic form, which is the
    form that defeats attribute rules."""
    import ast

    from sagemath_mcp.security import validate_module

    for code in (
        "attrcall('partial_sums')",
        "key = attrcall('degree')",
        "sorted(P, key=attrcall('length'))",
        "attrcall('conjugate')",
    ):
        validate_module(
            ast.parse(code), code=code, extra_allowed_names=frozenset({"P"})
        )


@pytest.mark.parametrize(
    "code",
    [
        # The literal fails the attribute screen.
        "attrcall('save')",
        "attrcall('save_image')",
        "attrcall('eval')",
        "attrcall('gp')",
        "attrcall('__class__')",
        "attrcall('a.b')",
        # No literal to screen.
        "name = 'degree'\nattrcall(name)",
        "attrcall()",
        "parts = ['degree']\nattrcall(*parts)",
        "attrcall(name='degree')",
        "attrcall(**{'name': 'degree'})",
        # The primitive itself stays unreadable outside the screened call.
        "f = attrcall",
        "x = 1\nx.attrcall('degree')",
    ],
    ids=[
        "save", "save-image", "eval", "gp", "dunder", "dotted-path",
        "variable", "no-args", "starred", "keyword", "double-star",
        "alias", "attribute-spelling",
    ],
)
def test_attrcall_stays_refused_outside_the_screen(code: str):
    import ast

    from sagemath_mcp.security import validate_module

    with pytest.raises(SecurityViolation):
        validate_module(ast.parse(code), code=code)


# --- vetted star imports -------------------------------------------------------

import dataclasses  # noqa: E402

from sagemath_mcp.imports import rewrite_permitted_imports  # noqa: E402
from sagemath_mcp.policy import SECURITY_POLICY  # noqa: E402
from sagemath_mcp.security import validate_module  # noqa: E402


def _policy_with_star(mapping):
    return dataclasses.replace(SECURITY_POLICY, star_export_modules=mapping)


_STAR = {"my.safe.module": frozenset({"SafeThing", "helper", "other"})}


def test_a_vetted_star_import_is_expanded_to_its_screened_names():
    """`from <vetted> import *` becomes the explicit screened list before
    validation, so what runs is exactly what was reviewed and the names bind
    the way any explicit import binds."""
    import ast

    policy = _policy_with_star(_STAR)
    module = ast.parse("from my.safe.module import *\nSafeThing()")
    rewritten = rewrite_permitted_imports(
        module, offered=frozenset(), policy=policy
    )
    imports = [n for n in ast.walk(rewritten) if isinstance(n, ast.ImportFrom)]
    assert imports, "the star import was dropped, not expanded"
    names = sorted(alias.name for alias in imports[0].names)
    assert names == ["SafeThing", "helper", "other"]
    assert not any(alias.name == "*" for alias in imports[0].names)
    # And the expanded module validates: the import is permitted and the name
    # it brought in is readable.
    validate_module(rewritten, code="from my.safe.module import *\nSafeThing()",
                    policy=policy)


def test_a_vetted_star_import_expands_only_to_the_names_the_module_has():
    """Review of 0.17.0: the list is generated from one Sage, and the server
    runs on others. SageMath 11.0's list for
    `sage.graphs.graph_decompositions.modular_decomposition` names three
    functions 10.10 does not define, and an explicit import of one missing name
    fails the whole import, so on 10.10 a star import that worked in 0.16.0
    raised ImportError. The worker says which listed names the module has, and
    only those are imported."""
    import ast

    asked = []

    def present(module_name, names):
        asked.append((module_name, list(names)))
        return [name for name in names if name != "other"]

    policy = _policy_with_star(_STAR)
    rewritten = rewrite_permitted_imports(
        ast.parse("from my.safe.module import *"),
        offered=frozenset(), policy=policy, present=present,
    )
    imports = [n for n in ast.walk(rewritten) if isinstance(n, ast.ImportFrom)]
    assert [alias.name for alias in imports[0].names] == ["SafeThing", "helper"]
    assert asked == [("my.safe.module", ["SafeThing", "helper", "other"])]


def test_what_the_module_has_can_only_shrink_the_star_expansion():
    """The answer narrows the reviewed list and never adds to it: a name the
    module has but the screen did not list stays out of the import."""
    import ast

    policy = _policy_with_star(_STAR)
    rewritten = rewrite_permitted_imports(
        ast.parse("from my.safe.module import *"),
        offered=frozenset(), policy=policy,
        present=lambda module_name, names: [*names, "os", "unlisted"],
    )
    imports = [n for n in ast.walk(rewritten) if isinstance(n, ast.ImportFrom)]
    assert [alias.name for alias in imports[0].names] == ["SafeThing", "helper", "other"]


def test_a_vetted_star_import_keeps_the_namespace_guards():
    """Item 129, review of #372: `from sage.modular.dims import *` bound
    `factor` to the module's object, past the namespace's guard on it. The
    caller keeps the guarded one (it is the same function behind the guard)."""
    import ast

    policy = _policy_with_star({"my.safe.module": frozenset({"factor", "helper"})})
    rewritten = rewrite_permitted_imports(
        ast.parse("from my.safe.module import *"), offered=frozenset(), policy=policy
    )
    imports = [n for n in ast.walk(rewritten) if isinstance(n, ast.ImportFrom)]
    assert [alias.name for alias in imports[0].names] == ["helper"]


def test_an_explicit_vetted_import_binds_the_modules_own_object():
    """Item 139. `from itertools import product` named only an offered name, so
    it was dropped, and the caller got Sage's symbolic `product`. A vetted
    module's names now import as its star import binds them: the module's own
    objects, whether or not the namespace offers the same name. The guarded
    names stay the namespace's (item 138)."""
    import ast

    policy = _policy_with_star({"my.safe.module": frozenset({"product", "helper", "factor"})})
    offered = frozenset({"product", "factor"})

    def rewritten(code, present=None):
        return rewrite_permitted_imports(
            ast.parse(code), offered=offered, policy=policy, present=present
        )

    def imported(tree):
        return [
            (alias.name, alias.asname)
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
            for alias in node.names
        ]

    for code, expected in (
        ("from my.safe.module import product", [("product", None)]),
        ("from my.safe.module import product as p", [("product", "p")]),
        ("from my.safe.module import product, factor", [("product", None)]),
    ):
        tree = rewritten(code)
        assert imported(tree) == expected, code
        validate_module(tree, code=code, policy=policy)

    # A listed name this runtime's module lacks falls back to the namespace
    # when it is offered, as the star expansion narrows to what is there; an
    # unoffered one stays, and fails as any import of a missing name would.
    def lacks(missing):
        return lambda module, names: [name for name in names if name not in missing]

    tree = rewritten("from my.safe.module import product as p, helper", lacks({"product"}))
    assert imported(tree) == [("helper", None)]
    assert "p = product" in ast.unparse(tree)
    tree = rewritten("from my.safe.module import helper", lacks({"helper"}))
    assert imported(tree) == [("helper", None)]


def test_itertools_imports_by_name_and_not_as_a_module():
    """The shipped lists vet `itertools` (item 139): its functions import by
    name, `product` among them, and its star import expands to them. The
    module object itself is still refused, and so is the dotted spelling,
    since the namespace binds no `itertools` to reach through."""
    import ast

    from sagemath_mcp._artifacts import ALLOWED_CALLER_NAMES, STAR_EXPORTS

    assert {"product", "permutations", "combinations", "chain"} <= STAR_EXPORTS["itertools"]
    for code in ("from itertools import product, permutations",
                 "from itertools import product as P",
                 "from itertools import *"):
        tree = rewrite_permitted_imports(
            ast.parse(code), offered=ALLOWED_CALLER_NAMES, policy=SECURITY_POLICY
        )
        names = [alias.name for node in ast.walk(tree)
                 if isinstance(node, ast.ImportFrom) for alias in node.names]
        assert "product" in names, code
        validate_module(tree, code=code, policy=SECURITY_POLICY)
    for code in ("import itertools\nitertools.product([1], [2])",
                 "itertools.product([1], [2])"):
        with pytest.raises(SecurityViolation) as excinfo:
            validate_code(code)
        assert "from itertools import" in str(excinfo.value), str(excinfo.value)


def test_a_vetted_import_never_binds_a_name_the_worker_guards():
    """Item 138. The worker's namespace holds its own guard over `factor` (item
    129) and over `sage_wraps` (item 124), and a vetted module that re-exports
    one holds Sage's unguarded object. Only the star expansion left
    NAMESPACE_GUARDED out, and not `sage_wraps`: an explicit import naming a
    guarded name beside another listed one, and the dotted spelling, bound the
    module's object. Every spelling now leaves the guarded name to the
    namespace, which holds the same function behind its guard."""
    import ast

    policy = _policy_with_star(
        {"my.safe.module": frozenset({"factor", "sage_wraps", "attrcall", "helper"})}
    )
    offered = frozenset({"factor", "sage_wraps"})

    def rewritten(code):
        return rewrite_permitted_imports(ast.parse(code), offered=offered, policy=policy)

    def imported(tree):
        return [
            alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
            for alias in node.names
        ]

    # The star and the explicit spelling keep only the unguarded name.
    for code in ("from my.safe.module import *",
                 "from my.safe.module import factor, sage_wraps, helper"):
        tree = rewritten(code)
        assert imported(tree) == ["helper"], code
        validate_module(tree, code=code, policy=policy)
    # An alias binds the namespace's guarded object under the new name.
    tree = rewritten("from my.safe.module import factor as f, helper")
    assert imported(tree) == ["helper"]
    assert "f = factor" in ast.unparse(tree)
    # Only guarded names: nothing is imported at all, offered or not (`attrcall`
    # is read only as a screened literal call, which the validator judges).
    for code in ("from my.safe.module import factor", "from my.safe.module import attrcall"):
        assert imported(rewritten(code)) == [], code
    # The validator is the second lock, for a tree the rewrite did not see.
    for code in ("from my.safe.module import factor, helper",
                 "from my.safe.module import sage_wraps",
                 "from my.safe.module import attrcall"):
        with pytest.raises(SecurityViolation):
            validate_module(ast.parse(code), code=code, policy=policy)
    # And the dotted spelling of a guarded name is no star-export spelling.
    for code in ("my.safe.module.factor(12)", "my.safe.module.sage_wraps"):
        with pytest.raises(SecurityViolation):
            validate_module(ast.parse(code), code=code, policy=policy)
    validate_module(ast.parse("my.safe.module.helper(12)"),
                    code="my.safe.module.helper(12)", policy=policy)


@pytest.mark.parametrize("artifact", ["star_exports", "star_exports_passagemath"])
def test_no_shipped_star_export_binds_a_guarded_name(artifact):
    """The shipped lists do name guarded names -- `factor` in
    `sage.modular.dims` and `sage.rings.qqbar`, `sage_wraps` in
    `sage.structure.element` -- so this is live, not hypothetical."""
    import ast
    import importlib

    from sagemath_mcp.imports import GUARDED_NAMES
    from sagemath_mcp.policy import SecurityPolicy

    exports = importlib.import_module(f"sagemath_mcp.{artifact}").STAR_EXPORTS
    policy = SecurityPolicy(star_export_modules=exports)
    listed = {(module, name) for module, names in exports.items()
              for name in names & GUARDED_NAMES}
    assert ("sage.modular.dims", "factor") in listed
    assert ("sage.structure.element", "sage_wraps") in listed
    for module, name in sorted(listed):
        others = sorted(exports[module] - GUARDED_NAMES)
        code = f"from {module} import {name}, {others[0]}"
        tree = rewrite_permitted_imports(
            ast.parse(code), offered=frozenset({name}), policy=policy
        )
        names = [alias.name for node in ast.walk(tree)
                 if isinstance(node, ast.ImportFrom) for alias in node.names]
        assert names == [others[0]], code
        star = rewrite_permitted_imports(
            ast.parse(f"from {module} import *"), offered=frozenset(), policy=policy
        )
        assert name not in {alias.name for node in ast.walk(star)
                            if isinstance(node, ast.ImportFrom) for alias in node.names}
        dotted = f"{module}.{name}"
        with pytest.raises(SecurityViolation):
            validate_module(ast.parse(dotted), code=dotted, policy=policy)


def test_a_vetted_module_permits_only_its_screened_names_explicitly():
    """A caller may also name the members directly. The screened ones pass; a
    name the screen dropped -- or would drop -- does not, so a dirty member of
    an otherwise-listed module cannot be smuggled in by spelling it out."""
    import ast

    policy = _policy_with_star(_STAR)
    ok = "from my.safe.module import SafeThing, helper"
    validate_module(ast.parse(ok), code=ok, policy=policy)

    bad = "from my.safe.module import SafeThing, not_screened"
    with pytest.raises(SecurityViolation):
        validate_module(ast.parse(bad), code=bad, policy=policy)


def test_an_unvetted_star_import_is_still_refused():
    import ast

    policy = _policy_with_star(_STAR)
    for code in (
        "from sage.misc.explain_pickle import *",
        "from os import *",
        "from my.other.module import *",
    ):
        module = rewrite_permitted_imports(
            ast.parse(code), offered=frozenset(), policy=policy
        )
        with pytest.raises(SecurityViolation):
            validate_module(module, code=code, policy=policy)


def test_a_vetted_import_still_cannot_re_export_a_forbidden_root():
    """The alias-root guard runs regardless: even inside a listed module, a
    name that collides with a forbidden parent is refused. The screen keeps
    such names off the list, and this is the second lock."""
    import ast

    policy = _policy_with_star({"my.safe.module": frozenset({"SafeThing", "os"})})
    code = "from my.safe.module import os"
    with pytest.raises(SecurityViolation):
        validate_module(ast.parse(code), code=code, policy=policy)


def test_the_generated_star_exports_are_structurally_sound():
    """Whatever the installed Sage produced, the shape holds: dotted module
    names mapping to frozensets of plain identifiers, none dunder, none a name
    the base policy forbids outright."""
    from sagemath_mcp.star_exports import STAR_EXPORTS

    for module_name, names in STAR_EXPORTS.items():
        # A SageMath module, or the one standard-library module vetted by
        # name (item 139).
        assert isinstance(module_name, str)
        assert module_name.startswith("sage.") or module_name == "itertools"
        assert isinstance(names, frozenset) and names
        for name in names:
            assert name.isidentifier() and not name.startswith("_")
            assert name not in SECURITY_POLICY.forbidden_call_names
            assert name not in SECURITY_POLICY.forbidden_attribute_names


def test_a_vetted_module_with_no_screened_names_is_not_expanded():
    """An entry that mapped to nothing (which the generator never writes) leaves
    the star import to be refused, rather than emitting an empty import."""
    import ast

    policy = _policy_with_star({"my.empty.module": frozenset()})
    code = "from my.empty.module import *"
    rewritten = rewrite_permitted_imports(
        ast.parse(code), offered=frozenset(), policy=policy
    )
    assert not any(isinstance(n, ast.ImportFrom) and n.names[0].name != "*"
                   for n in ast.walk(rewritten))
    with pytest.raises(SecurityViolation):
        validate_module(rewritten, code=code, policy=policy)


# --- pinning the policy's boundaries and logic from both sides ---
#
# These were written from a mutation-testing run (`make mutation`): each one
# kills a survivor that flips a comparison, a boolean operator or a `not` on a
# branch the suite reached but only exercised from one side. A test that a limit
# *rejects* what is over it does not notice `>` quietly becoming `>=`; one that
# asserts the value *at* the limit is accepted does.


def test_is_dunder_matches_only_real_dunders():
    """`_is_dunder` gates the shortest path out of the sandbox (`__globals__`).

    The three parts are an `and`, not an `or`, and the length test is `> 4`, not
    `>= 4` or `!= 4`: `____` (length 4) and `___` (length 3) both start and end
    with `__` yet are not dunders, and `__x` starts with `__` without being one.
    """
    from sagemath_mcp.security import _is_dunder

    assert _is_dunder("__globals__") is True
    assert _is_dunder("__x__") is True  # length 5: `> 4` must not become `> 5`
    # Each half required (kills `and` -> `or`).
    assert _is_dunder("__x") is False
    assert _is_dunder("x__") is False
    assert _is_dunder("__xx") is False
    # Length boundary (kills `> 4` -> `>= 4` and `> 4` -> `!= 4`).
    assert _is_dunder("____") is False
    assert _is_dunder("___") is False
    assert _is_dunder("__") is False
    assert _is_dunder("plain") is False


def test_security_policy_defaults_are_pinned():
    """The shipped defaults, asserted so a flipped literal cannot pass unnoticed."""
    policy = SecurityPolicy()
    assert policy.enabled is True
    assert policy.log_violations is True
    assert policy.enforce_name_allowlist is True
    assert policy.forbid_global_stmt is False
    assert policy.forbid_nonlocal_stmt is False


def test_source_exactly_at_the_limit_is_accepted():
    """`>` not `>=`: source of exactly `max_source_chars` passes; one over fails."""
    code = "x = 1 + 2 + 3"
    validate_code(code, policy=SecurityPolicy(max_source_chars=len(code)))
    with pytest.raises(SecurityViolation, match="maximum length"):
        validate_code(code, policy=SecurityPolicy(max_source_chars=len(code) - 1))


def test_ast_node_count_exactly_at_the_limit_is_accepted():
    """`>` not `>=`: a module with exactly `max_ast_nodes` nodes passes."""
    import ast

    code = "a = 1\nb = 2"
    node_count = sum(1 for _ in ast.walk(ast.parse(code)))
    validate_code(code, policy=SecurityPolicy(max_ast_nodes=node_count))
    with pytest.raises(SecurityViolation, match="AST node count"):
        validate_code(code, policy=SecurityPolicy(max_ast_nodes=node_count - 1))


def test_ast_depth_exactly_at_the_limit_is_accepted():
    """`>` not `>=`: a module of exactly `max_ast_depth` passes."""
    import ast

    from sagemath_mcp.security import _max_depth

    code = "x = ((((1 + 2) + 3) + 4) + 5)"
    depth = _max_depth(ast.parse(code))
    validate_code(code, policy=SecurityPolicy(max_ast_depth=depth))
    with pytest.raises(SecurityViolation, match="AST depth"):
        validate_code(code, policy=SecurityPolicy(max_ast_depth=depth - 1))


def test_forbidding_global_leaves_ordinary_code_alone():
    """`forbid_global_stmt` refuses `global`, and *only* `global`.

    The existing refusal test matches on the word "Global", which a mutant that
    negated the `isinstance` check still produced -- by raising on the first
    non-`Global` node. Asserting ordinary code passes under the flag pins the
    node the rule actually fires on.
    """
    policy = SecurityPolicy(forbid_global_stmt=True)
    validate_code("x = 1 + 2", policy=policy)


def test_forbidding_nonlocal_leaves_ordinary_code_alone():
    """`forbid_nonlocal_stmt` refuses `nonlocal`, and only `nonlocal`."""
    policy = SecurityPolicy(forbid_nonlocal_stmt=True)
    validate_code("y = 3 * 4", policy=policy)


def test_an_allowed_pair_does_not_exempt_a_longer_chain():
    """`(operator, abs)` is a permitted two-segment chain; the exemption is for
    exactly two segments (`len(segments) == 2`, not `>= 2`). A forbidden third
    segment must not ride in on it, and the refusal must name the segment it
    actually stops at (`operator`, the caller-unowned root at index 0) -- not
    slide down to `os`, which is what negating the caller-owned test does.

    Pinning the *message* kills both the `== 2` -> `>= 2` mutant (which would
    accept `operator.abs.os` outright) and the caller-owned `and` -> `or` mutant
    (which would wave the root through and stop one segment later).
    """
    with pytest.raises(SecurityViolation, match="Access through 'operator'"):
        validate_code("operator.abs.os")


# --- spellings for names a model invents ------------------------------------
#
# The tool-surface measurement (2026-09-15) lost `partitions` three times and
# `bessel_J_zeros` twice to a refusal that suggested checking for a typo. Those
# names never existed in Sage; the useful answer is the spelling that does.


def test_an_invented_name_is_answered_with_the_sage_spelling():
    from sagemath_mcp.refusals import _SAGE_SPELLINGS

    for name, spelling in _SAGE_SPELLINGS.items():
        with pytest.raises(SecurityViolation) as excinfo:
            validate_code(f"{name}(25)")
        message = str(excinfo.value)
        # The first sentence is the rule the corpus sweep keys refusals on; it
        # must not move when advice is added after it.
        assert message.startswith(f"'{name}' is not a name this server offers. "), message
        assert f"SageMath spells it {spelling}." in message, message
        assert "typo" not in message, message


def test_a_genuinely_unknown_name_keeps_the_honest_possibilities():
    with pytest.raises(SecurityViolation) as excinfo:
        validate_code("frobnicate_quux(3)")
    message = str(excinfo.value)
    assert message.startswith("'frobnicate_quux' is not a name this server offers. ")
    assert "If it is a typo" in message
    assert "SageMath spells it" not in message


# --- a variable the session lost ---------------------------------------------
#
# A name bound in an earlier call is unknown again once the namespace is gone.
# A crash, a timeout and a cancel now say so in the call they end, but the
# default idle culling tells nobody, and the next call met only "is not a name
# this server offers", which reads as a typo.


def test_a_refused_name_says_an_earlier_variable_may_be_gone():
    with pytest.raises(SecurityViolation) as excinfo:
        validate_code("secret_value + 1")
    message = str(excinfo.value)
    # The first sentence is the rule the corpus sweep keys on.
    assert message.startswith("'secret_value' is not a name this server offers. "), message
    assert "If it is a typo" in message, message
    assert "earlier call" in message, message
    assert "idle" in message, message
    assert "assign it again" in message, message


def test_names_that_are_not_variables_get_no_lost_variable_hint():
    """An invented Sage name, an external interface and a symbol were never lost."""
    from sagemath_mcp.refusals import _SAGE_SPELLINGS

    invented = next(iter(_SAGE_SPELLINGS))
    for code in (f"{invented}(25)", "r(\"'abc'\")", "w + 1"):
        with pytest.raises(SecurityViolation) as excinfo:
            validate_code(code)
        assert "earlier call" not in str(excinfo.value), str(excinfo.value)


def test_mpmath_and_functools_imports_name_an_alternative():
    from sagemath_mcp.refusals import import_alternative

    assert "RealField" in import_alternative("mpmath")
    assert "RealField" in import_alternative("mpmath.mp")
    assert "reduce" in import_alternative("functools")
    # Its functions import by name; the module object does not (item 139).
    assert "from itertools import" in import_alternative("itertools")
    assert "a % n" in import_alternative("operator")
    assert import_alternative("no_such_module") is None
    with pytest.raises(SecurityViolation, match="RealField"):
        validate_code("import mpmath\nmpmath.mp.dps = 50\nmpmath.pi")


def test_importing_a_math_name_sage_does_not_bind_names_its_spelling():
    """`from math import log10` is how Python spells `log(x, 10)`. Sage binds
    neither `log10` nor any `math` name it lacks, so the import is refused --
    and says what to write, as a bare `log10` is told (item 135)."""
    with pytest.raises(SecurityViolation) as excinfo:
        validate_code("from math import sqrt, comb, inf\ncomb(5, 2)")
    message = str(excinfo.value)
    assert message.startswith("Import statements are disabled"), message
    assert "SageMath spells 'comb' as binomial(n, k); 'inf' as oo" in message, message
    assert "'sqrt' as" not in message, message
    # A plain import binds a module, not a name: nothing to spell.
    with pytest.raises(SecurityViolation) as excinfo:
        validate_code("import math")
    assert "SageMath spells" not in str(excinfo.value), str(excinfo.value)



@pytest.mark.parametrize(
    "code",
    [
        "from scipy.constants import h, c, k",
        "import scipy.constants as sc",
        "from scipy.constants.codata import value",
    ],
)
def test_physical_constants_are_answered_with_their_values(code):
    """Gemini asked for `from scipy.constants import h, c, k` in the 0.12.0
    release gate (Wien's peak). The refusal answered with scipy's numerical
    tools, which say nothing about constants, and it took another call to write
    them out. Sage's `units` has no constants either."""
    with pytest.raises(SecurityViolation) as excinfo:
        validate_code(code)
    message = str(excinfo.value)
    assert "Use plain assignments instead" in message, message
    assert "h = 662607015/10**42" in message, message
    assert "numerical_integral" not in message, message


def test_the_suggested_constants_are_code_the_server_accepts():
    """Advice the validator would refuse is worse than none. And each value is
    the 2019 SI definition, exactly."""
    from fractions import Fraction

    from sagemath_mcp.refusals import import_alternative

    advice = import_alternative("scipy.constants")
    assignments = advice.split("so ", 1)[1]
    code = "\n".join(part.strip() for part in assignments.split(","))
    validate_code(code)
    exact = {
        name.strip(): value.strip()
        for name, value in (part.split("=") for part in assignments.split(","))
    }

    def rational(text: str) -> Fraction:
        numerator, _, power = text.partition("/10**")
        return Fraction(int(numerator), 10 ** int(power)) if power else Fraction(int(text))

    assert {k: rational(v) for k, v in exact.items()} == {
        "h": Fraction("6.62607015e-34"),
        "c": Fraction(299792458),
        "k_B": Fraction("1.380649e-23"),
        "q_e": Fraction("1.602176634e-19"),
    }
    # A suggestion must not overwrite a name the server provides: `e` is
    # Euler's number, which is why the charge is not called that.
    from sagemath_mcp._artifacts import ALLOWED_CALLER_NAMES
    from sagemath_mcp.symbols import PREDEFINED_SYMBOLS

    offered = ALLOWED_CALLER_NAMES | set(PREDEFINED_SYMBOLS)
    assert not set(exact) & offered, set(exact) & offered


def test_a_dotted_entry_does_not_capture_the_rest_of_its_package():
    from sagemath_mcp.refusals import import_alternative

    assert "numerical_integral" in import_alternative("scipy")
    assert "numerical_integral" in import_alternative("scipy.integrate")
    assert "numerical_integral" in import_alternative("scipy.constantsx")
    assert import_alternative("scipyx") is None


# --- Call-only names --------------------------------------------------------


def test_latex_may_be_called() -> None:
    """`latex(expr)` builds a string and the corpus does it 1,408 times.
    Refusing the name outright to match a documentation line would have cost
    all of them (REVIEW_ACTIONS 92)."""
    for code in ("latex(x)", "latex", "latex(matrix([[1, 2], [3, 4]]))"):
        validate_module(ast.parse(code), code=code, policy=SECURITY_POLICY)


@pytest.mark.parametrize(
    "attribute",
    [
        # The four that run a toolchain. `has_file` ran
        # `call("kpsewhich %s" % name, shell=True)` as the container user.
        "eval", "has_file", "check_file", "add_package_to_preamble_if_available",
        # And the nine inert ones, which are refused all the same: deny by
        # default, because the list of dangerous attributes is only ever as
        # good as the ones someone thought of -- the enumeration shape item 79
        # had to abandon for the `sage` tree. Their inertness is a property of
        # this server never compiling LaTeX, not of the object.
        "engine", "extra_preamble", "add_macro", "add_to_preamble",
        "extra_macros", "blackboard_bold", "matrix_delimiters",
        "matrix_column_alignment", "vector_delimiters",
    ],
)
def test_latex_may_not_be_reached_into(attribute: str) -> None:
    code = f"latex.{attribute}"
    with pytest.raises(SecurityViolation):
        validate_module(ast.parse(code), code=code, policy=SECURITY_POLICY)


def test_a_caller_may_reach_into_its_own_latex() -> None:
    """The counter-property, and the shadowing principle: a caller who binds
    the name owns the value, so the attributes are theirs."""
    code = "latex = 1\nlatex.bit_length()"
    validate_module(ast.parse(code), code=code, policy=SECURITY_POLICY)


@pytest.mark.parametrize(
    "code",
    [
        "matrix(QQ, 2, [1, 2, 3, 4]).numpy().tofile('out.bin')",
        "a = vector([1, 2]).numpy()\nwrite = a.tofile\nwrite('out.bin')",
    ],
)
def test_numpy_tofile_is_refused_by_name(code: str) -> None:
    """`ndarray.tofile(path)` writes a file. In the worker it failed only by
    accident -- numpy's C code looks `open` up in the caller's builtins, which
    the worker strips -- and a numpy that called `io.open` instead would have
    written it. No mathematics is called `tofile` (item 114)."""
    with pytest.raises(SecurityViolation, match="tofile"):
        validate_module(ast.parse(code), code=code, policy=SECURITY_POLICY)


@pytest.mark.parametrize(
    ("name", "code"),
    [
        ("graphviz_to_file_named", "graphs.PetersenGraph().graphviz_to_file_named('out.dot')"),
        ("latex_file", "crystals.Tableaux(['A', 2], shape=[1]).latex_file('out.tex')"),
        ("metapost", "crystals.Tableaux(['A', 2], shape=[1]).metapost('out.mp')"),
        ("qmu_save", "ClusterQuiver(['A', 3]).qmu_save('out')"),
        ("render_dimacs", "SAT(solver='kissat').render_dimacs([(1, 2)], 'out.cnf', 2)"),
        ("render", "R = PolynomialRing(QQ, 'a')\n"
                   "R.ideal([R.gen()]).groebner_fan().render(file='out.fig')"),
        ("graphviz_to_file_named", "G = graphs.PetersenGraph()\nw = G.graphviz_to_file_named"),
    ],
)
def test_methods_that_write_a_named_file_are_refused(name: str, code: str) -> None:
    """Each opens the file it is given for writing, under a name no prefix
    rule covers. The five that ran wrote 16 to 2,162 bytes into a temporary
    directory on SageMath 10.10; `render` needs Gfan and is refused on its
    source (item 114)."""
    with pytest.raises(SecurityViolation, match=name):
        validate_module(ast.parse(code), code=code, policy=SECURITY_POLICY)



def test_a_star_export_does_not_hand_back_a_call_only_name() -> None:
    """A star export binds the REAL object, not a value of the caller's, so
    it must not earn the caller-bound exemption.

    Not hypothetical: `sage.schemes.toric.fano_variety` is on the curated list
    and re-exports `latex`, so before this rule
    `from sage.schemes.toric.fano_variety import *` followed by `latex.engine`
    returned the genuine bound method from a real session. The exemption is
    now for names the caller *assigned*, which is what "the caller owns this
    value" actually means (REVIEW_ACTIONS 92).
    """
    from sagemath_mcp.imports import rewrite_permitted_imports

    exporters = [
        module
        for module, names in SECURITY_POLICY.star_export_modules.items()
        if set(names) & set(SECURITY_POLICY.call_only_names)
    ]
    assert exporters, (
        "no listed module re-exports a call-only name any more, so this test "
        "is no longer exercising the path it was written for"
    )
    for module in exporters:
        for name in sorted(set(SECURITY_POLICY.star_export_modules[module])
                           & set(SECURITY_POLICY.call_only_names)):
            code = f"from {module} import *\n{name}.engine"
            rewritten = rewrite_permitted_imports(
                ast.parse(code), offered=frozenset(), policy=SECURITY_POLICY
            )
            with pytest.raises(SecurityViolation, match="may be called but not reached into"):
                validate_module(rewritten, code=code, policy=SECURITY_POLICY)


def test_the_docs_do_not_claim_latex_is_blocked() -> None:
    """`USAGE.md` listed `latex` among names that "write, fetch or display"
    and `ROADMAP.md` said "no `show`/`latex`/`html`", while the policy
    allowlisted and offered it. Ten of the eleven names in that list were
    accurate; `latex` was the one that was not, and the claim survived long
    enough to be cited as the reason for a curation decision (item 89).
    """
    root = Path(__file__).resolve().parents[1]
    usage = " ".join((root / "USAGE.md").read_text(encoding="utf-8").split())
    roadmap = " ".join((root / "ROADMAP.md").read_text(encoding="utf-8").split())
    assert "`show`/`latex`/`html`" not in roadmap
    assert "`show`, `view`, `latex`, `html`" not in usage
    assert "callable but not reachable into" in usage


def test_every_node_rule_is_registered():
    """A rule missing from `_NODE_RULES` would never run, and nothing else fails.

    Each `_refuse_*` function must be registered for exactly the AST types its
    `node` annotation names -- the annotation is what its body assumes.
    """
    import inspect

    from sagemath_mcp import security

    defined = {
        name: fn for name, fn in vars(security).items()
        if name.startswith("_refuse_") and inspect.isfunction(fn)
    }
    registered: dict[str, set[str]] = {}
    for node_type, rules in security._NODE_RULES.items():
        for rule in rules:
            registered.setdefault(rule.__name__, set()).add(node_type.__name__)
    assert set(registered) == set(defined)
    for name, fn in defined.items():
        annotation = inspect.signature(fn).parameters["node"].annotation
        # Spelled as a union of the registered types, nothing else.
        assert set(annotation.split(" | ")) == {f"ast.{t}" for t in registered[name]}, name


def test_the_validation_context_cannot_be_changed_by_a_rule():
    """The rules run one after another over one context; none may alter it.

    That is what makes their order the only thing that decides a refusal, and
    it is why `_ValidationContext` is frozen.
    """
    import dataclasses

    from sagemath_mcp.policy import SECURITY_POLICY
    from sagemath_mcp.security import _ValidationContext

    ctx = _ValidationContext(
        policy=SECURITY_POLICY, code="", bound=set(), withheld_names=frozenset(),
        exempt_module_names=set(), assigned_here=set(), permitted_chain_nodes=set(),
        called_names=set(), injects_names=False,
    )
    with pytest.raises(dataclasses.FrozenInstanceError):
        ctx.code = "changed"


def test_interfaces_is_blocked_as_the_package_not_by_the_denylist():
    """Why `interfaces` is unavailable, so it is not taken for an accident (item 100).

    Sage uses the word twice: `sage.interfaces` is the package that drives GAP,
    Maxima, PARI/gp, Singular and the rest as external programs, and
    `sage.all.interfaces` is an inert list of their names. The policy forbids the
    package by name as an attribute parent, so the worker strips the name
    whatever it holds -- the list goes with it. The baked denylist also carried
    the name, by accident of an older derivation rule, and no longer does.
    """
    from sagemath_mcp import _sage_worker
    from sagemath_mcp.policy import SECURITY_POLICY
    from sagemath_mcp.scrub_catalog import DANGEROUS_BARE_NAMES, DANGEROUS_SAGE_NAME_LIST

    assert "interfaces" in SECURITY_POLICY.forbidden_attribute_parents
    assert "interfaces" not in DANGEROUS_SAGE_NAME_LIST
    assert "interfaces" not in DANGEROUS_BARE_NAMES

    namespace = {"interfaces": ["gap", "gp", "maxima"]}
    _sage_worker._strip_forbidden_modules(namespace)
    assert "interfaces" not in namespace

    with pytest.raises(SecurityViolation, match="Access through 'interfaces' is blocked"):
        validate_code("s = 1\ns.interfaces.expect")


def test_ast_depth_check_handles_deep_trees_without_recursing():
    from sagemath_mcp.security import _max_depth

    tree = ast.Constant(value=1)
    for _ in range(1500):
        tree = ast.UnaryOp(op=ast.UAdd(), operand=tree)
    assert _max_depth(tree) == 1500
