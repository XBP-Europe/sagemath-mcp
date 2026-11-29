"""Unit tests for the code-building helpers.

These were the least-covered code in the project, and the split made that
visible: the misses did not move, they just stopped hiding inside a 2327-line
module. Everything here runs without a Sage runtime.

The distribution values are asserted against the closed forms from the
literature rather than against whatever the implementation returns, so a wrong
formula fails instead of being blessed.
"""

from __future__ import annotations

import pytest
from fastmcp.exceptions import ToolError

from sagemath_mcp import gates, numeric, transport
from sagemath_mcp.gates import (
    _normalize_source,
    _screen_unparseable_fragment,
    declare_free_symbols,
    encode_literal,
    validated_expression,
    validated_identifier,
)
from sagemath_mcp.numeric import check_matrix, exact_int, reject_if_inexact
from sagemath_mcp.prelude import sage_prelude
from sagemath_mcp.tools.stats import _distribution_mean, _distribution_variance, _normal_parameters

from .stubs import StubSession

# distribution, parameters, mean, variance
DISTRIBUTIONS = [
    ("normal", [3.0, 2.0], 3.0, 4.0),                    # mu, sigma^2
    ("normal", [2.0], 0.0, 4.0),                         # lone parameter is sigma
    ("normal", [], 0.0, 1.0),                            # standard normal
    ("exponential", [4.0], 4.0, 16.0),                   # mean mu, variance mu^2
    ("exponential", [], 1.0, 1.0),
    ("uniform", [2.0, 8.0], 5.0, 3.0),                   # (a+b)/2, (b-a)^2/12
    ("chi_squared", [5.0], 5.0, 10.0),                   # k, 2k
    ("chi_squared", [], 1.0, 2.0),
    ("beta", [2.0, 3.0], 0.4, 0.04),                     # a/(a+b), ab/((a+b)^2(a+b+1))
    ("gamma", [3.0, 2.0], 6.0, 12.0),                    # k*theta, k*theta^2
]


@pytest.mark.parametrize(
    "distribution,parameters,mean,variance",
    DISTRIBUTIONS,
    ids=[f"{d}-{len(p)}params" for d, p, _, _ in DISTRIBUTIONS],
)
def test_distribution_moments_match_the_closed_forms(
    distribution: str, parameters: list[float], mean: float, variance: float
) -> None:
    assert _distribution_mean(distribution, parameters) == pytest.approx(mean)
    assert _distribution_variance(distribution, parameters) == pytest.approx(variance)


def test_student_t_moments_and_the_ranges_where_they_do_not_exist() -> None:
    """The mean needs nu > 1 and the variance nu > 2; both are real constraints."""
    assert _distribution_mean("student_t", [3.0]) == 0.0
    assert _distribution_variance("student_t", [4.0]) == pytest.approx(2.0)  # nu/(nu-2)

    with pytest.raises(ToolError, match="mean is undefined"):
        _distribution_mean("student_t", [1.0])
    with pytest.raises(ToolError, match="variance is undefined"):
        _distribution_variance("student_t", [2.0])
    # The no-parameter default (nu = 1) is undefined for both.
    with pytest.raises(ToolError):
        _distribution_mean("student_t", [])
    with pytest.raises(ToolError):
        _distribution_variance("student_t", [])


@pytest.mark.parametrize("distribution", ["uniform", "beta", "gamma"])
def test_two_parameter_distributions_reject_a_short_parameter_list(distribution: str) -> None:
    """Silently defaulting the second parameter would return a plausible number."""
    with pytest.raises(ToolError, match="requires parameters"):
        _distribution_mean(distribution, [1.0])
    with pytest.raises(ToolError, match="requires parameters"):
        _distribution_variance(distribution, [1.0])


def test_unknown_distributions_are_named_in_the_error() -> None:
    with pytest.raises(ToolError, match="cauchy"):
        _distribution_mean("cauchy", [0.0, 1.0])
    with pytest.raises(ToolError, match="cauchy"):
        _distribution_variance("cauchy", [0.0, 1.0])


def test_normal_parameters_defaults() -> None:
    assert _normal_parameters([1.5, 2.5]) == (1.5, 2.5)
    assert _normal_parameters([2.5]) == (0.0, 2.5)
    assert _normal_parameters([]) == (0.0, 1.0)


# ---------------------------------------------------------------------------
# Matrix and integer guards
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "rows,message",
    [
        ([], "non-empty list of rows"),
        ("not a list", "non-empty list of rows"),
        ([1, 2, 3], "non-empty list of rows"),          # rows must be lists
        ([[]], "rows must be non-empty"),
        ([[1, 2], [3]], "same length"),
    ],
)
def test_check_matrix_rejects_malformed_input(rows, message: str) -> None:
    """The empty matrix is the dangerous one.

    Sage reads [] as the 0x0 matrix and reports its determinant as 1.0, which
    reads like a real answer rather than a mistake.
    """
    with pytest.raises(ToolError, match=message):
        check_matrix(rows, "matrix")


def test_check_matrix_accepts_well_formed_matrices() -> None:
    assert check_matrix([[1, 2], [3, 4]], "matrix") is None
    assert check_matrix([[1.5]], "matrix") is None


def test_exact_int_accepts_the_documented_spellings() -> None:
    assert exact_int(7, "a") == 7
    assert exact_int("7", "a") == 7
    assert exact_int(7.0, "a") == 7
    assert exact_int("-12345678901234567890123", "a") == -12345678901234567890123
    assert exact_int('"1000000000000000000000000000000"', "a") == 10**30
    assert exact_int("'-42'", "a") == -42


@pytest.mark.parametrize(
    "value,message",
    [
        (True, "must be an integer, got a boolean"),   # bool is an int subclass
        ("twelve", "not a decimal integer"),
        ("1e5", "not a decimal integer"),
        ('"1e5"', "not a decimal integer"),
        ('"123\'', "not a decimal integer"),
        ('""123""', "not a decimal integer"),
        ('"1; 2"', "not a decimal integer"),
        (7.5, "whole number"),
    ],
)
def test_exact_int_rejects_what_it_cannot_represent(value, message: str) -> None:
    with pytest.raises(ToolError, match=message):
        exact_int(value, "a")


def test_reject_if_inexact_guards_the_json_number_boundary() -> None:
    """Above 2^53 a JSON number stops being exact, so it must arrive as a string."""
    limit = 2**53
    assert reject_if_inexact(limit - 1, "a") == limit - 1
    with pytest.raises(ToolError, match="2\\^53"):
        reject_if_inexact(limit + 1, "a")
    with pytest.raises(ToolError, match="2\\^53"):
        reject_if_inexact(-(limit + 1), "a")


# ---------------------------------------------------------------------------
# Validation gates
# ---------------------------------------------------------------------------


def test_validated_expression_passes_non_strings_and_blanks_through() -> None:
    assert validated_expression(5) == 5
    assert validated_expression(None) is None
    assert validated_expression("   ") == "   "


def test_validated_expression_accepts_the_sage_equation_spelling() -> None:
    """A single '=' is not a Python expression but is the documented input."""
    assert validated_expression("x^2 - 1 = 0") == "x^2 - 1 = 0"
    assert validated_expression("x + y = 3") == "x + y = 3"


def test_validated_expression_rejects_payloads_in_either_spelling() -> None:
    with pytest.raises(ToolError, match="security policy"):
        validated_expression("__import__('os').getuid()")
    # Unparseable, so screened at token level instead.
    with pytest.raises(ToolError, match="security policy"):
        validated_expression("R.<a> = os.getuid()")


def test_screen_unparseable_fragment_reports_unreadable_input() -> None:
    """Tokenizing can fail outright; that must be an error, not a pass."""
    with pytest.raises(ToolError, match="Could not read"):
        _screen_unparseable_fragment("'unterminated")


def test_screen_unparseable_fragment_allows_clean_sage_only_syntax() -> None:
    assert _screen_unparseable_fragment("R.<a,b> = QQ[]") is None


@pytest.mark.parametrize("name", ["x", "alpha", "t1", "_v"])
def test_validated_identifier_accepts_identifiers(name: str) -> None:
    assert validated_identifier(name, "variable") == name


@pytest.mark.parametrize("name", ["x', sage_eval('1'), 'y", "x y", "2x", "", "x-1", 5])
def test_validated_identifier_rejects_everything_else(name) -> None:
    with pytest.raises(ToolError, match="plain identifier"):
        validated_identifier(name, "variable")


def test_encode_literal_validates_strings_inside_lists() -> None:
    assert encode_literal(["x", "y"]) == '["x", "y"]'
    with pytest.raises(ToolError, match="security policy"):
        encode_literal(["x", "__import__('os')"])


def test_normalize_source_strips_and_flattens() -> None:
    assert _normalize_source("  x + 1  ") == "x + 1"
    assert _normalize_source(["  a ", "b"]) == ["a", "b"]
    assert _normalize_source(3) == 3


def test_sage_prelude_declares_the_default_symbols() -> None:
    prelude = sage_prelude()
    for name in ("'x'", "'y'", "'z'", "'t'"):
        assert name in prelude


def test_declare_free_symbols_handles_both_kinds_of_name() -> None:
    """Short index-style names are declared outright; longer ones only if Sage
    does not already define them, so `gamma` keeps meaning the function."""
    declared = declare_free_symbols("sum(k, k, 1, n)")
    assert "_sage_ns" in declared
    assert declare_free_symbols(None) == "" or "_sage_ns" in declare_free_symbols(None)


def test_validated_expression_screens_a_fragment_with_no_equals_to_rewrite() -> None:
    """The other unparseable route: no "=" to rewrite, so screen the tokens.

    "R.<a,b>" is Sage's generator syntax. Python cannot parse it, but it
    tokenizes cleanly, so it reaches the token screen rather than the
    unreadable-input error.
    """
    assert validated_expression("R.<a,b>") == "R.<a,b>"
    with pytest.raises(ToolError, match="security policy"):
        validated_expression("R.<a,b> os.getuid()")


def test_validated_expression_allows_sage_generator_syntax_with_an_equals() -> None:
    """"=" is rewritten to "==", that still will not parse, and the tokens are clean."""
    assert validated_expression("R.<a,b> = QQ[]") == "R.<a,b> = QQ[]"


# The token screen guards fragments that the parseable (AST) path never sees.
# Sage-only syntax such as the ellipsis range `[1..2]` makes `ast.parse` fail,
# routing the fragment here -- and here is the *only* gate before it is
# interpolated into a trusted, sage_eval'd template. The AST path refuses these
# method names via the attribute denylists (forbidden_attribute_names and the
# save/dump/export/write prefixes); the token screen must refuse them too, or
# wrapping the call in `[1..2]` reaches the `kpsewhich` shell-out and the
# file-write sinks. `; id > /tmp/pwned` lives inside a string literal, so it is
# not statement-smuggling -- the method call itself is the escape.
TOKEN_SCREEN_ATTRIBUTE_ESCAPES = [
    ("has-file-shell", "latex.has_file('z; id > /tmp/pwned') or [1..2]"),
    ("check-file-shell", "latex.check_file('z; whoami') or [1..2]"),
    ("gp-interpreter", "Dokchitser(1).gp() or [1..2]"),
    ("save-image-write", "plot(sin(x), (x,0,1)).save_image('/tmp/pwn.png') or [1..2]"),
    ("write-to-eps", "graphs.PetersenGraph().write_to_eps('/tmp/pwn') or [1..2]"),
    ("export-jmol-write", "sphere().export_jmol('/tmp/pwn') or [1..2]"),
    ("dump-prefix", "SR.dumps() or [1..2]"),
    ("dunder", "().__class__ or [1..2]"),
    # A scrubbed bare name on its own (not an attribute) is still refused.
    ("scrubbed-bare-name", "unpickle_global or [1..2]"),
    # Laundering: declaring `has_file` as a generator target must NOT exempt the
    # `latex.has_file(...)` call elsewhere in the fragment. `bound` overrides
    # only the scrubbed-name rule, never the attribute denylist.
    ("bound-launders-attribute", "latex.has_file('z; id') or has_file.<w>"),
    ("bound-launders-prefix", "plot(x).save_image('/tmp/p') or save_image.<w>"),
]


@pytest.mark.parametrize(
    "code",
    [c for _, c in TOKEN_SCREEN_ATTRIBUTE_ESCAPES],
    ids=[i for i, _ in TOKEN_SCREEN_ATTRIBUTE_ESCAPES],
)
def test_screen_rejects_attribute_escapes_wrapped_in_sage_only_syntax(code: str) -> None:
    with pytest.raises(ToolError, match="security policy"):
        validated_expression(code)


def test_token_screen_rejects_every_dangerous_bare_name() -> None:
    """Guard, all-position half: names dangerous read bare must be refused bare.

    The token screen is denylist + scrub based and cannot enforce the AST path's
    deny-by-default. Its soundness rests on the scrub set and the forbidden-name
    tuples covering every dangerous name, so this asserts that coverage from the
    live policy -- not a hand-list -- and thus cannot silently fall behind a list
    edit or a Sage version bump that shifts the scrub derivation (items 49, 54).

    Call names (`sage_eval`, `open`, ...) and attribute parents (`os`, `pari`)
    are refused wherever they appear, so they are tested as bare tokens.
    """
    from sagemath_mcp.gates import _FRAGMENT_POLICY, _names_the_scrub_removes

    names = (
        set(_FRAGMENT_POLICY.forbidden_call_names)
        | set(_FRAGMENT_POLICY.forbidden_attribute_parents)
        | _names_the_scrub_removes()
    )
    assert all(name.isidentifier() for name in names)
    escaped: list[str] = []
    for name in sorted(names):
        try:
            _screen_unparseable_fragment(name)
        except ToolError:
            continue
        escaped.append(name)
    assert not escaped, f"token screen accepted dangerous bare names: {escaped}"


def test_token_screen_rejects_every_dangerous_attribute_name() -> None:
    """Guard, attribute-position half: forbidden methods must be refused dotted.

    Forbidden attribute names/only-names and the save/dump/export/write prefixes
    guard *methods*, so the screen refuses them only in attribute position -- a
    NAME reached through a `.`, exactly as the AST path fires them on `node.attr`.
    """
    from sagemath_mcp.gates import _FRAGMENT_POLICY

    attribute_names = (
        set(_FRAGMENT_POLICY.forbidden_attribute_names)
        | set(_FRAGMENT_POLICY.forbidden_attribute_only_names)
    )
    assert all(name.isidentifier() for name in attribute_names)
    for name in sorted(attribute_names):
        with pytest.raises(ToolError, match="security policy"):
            _screen_unparseable_fragment(f"obj.{name}")
    for prefix in _FRAGMENT_POLICY.forbidden_attribute_prefixes:
        with pytest.raises(ToolError, match="security policy"):
            _screen_unparseable_fragment(f"obj.{prefix}_probe_method")


def test_token_screen_allows_ordinary_variables_with_a_persistence_prefix() -> None:
    """Regression: the prefix rule is attribute-only, not bare-name.

    A caller's own variable whose name starts with save/dump/export/write is
    legitimate. Applying the prefix rule to every NAME rejected `save_point *
    [0..2][1]` and friends once the Sage-only `[a..b]` routed them to the token
    screen; the AST path accepts them, so the screen must too.
    """
    from sagemath_mcp.gates import _FRAGMENT_POLICY

    for prefix in _FRAGMENT_POLICY.forbidden_attribute_prefixes:
        # Bare name, used in Sage-only syntax so it truly reaches the screen.
        code = f"{prefix}_point + [0..2][0]"
        assert validated_expression(code) == code


def test_encode_literal_passes_non_string_values_straight_to_json() -> None:
    """Numbers carry no code, so there is nothing to validate."""
    assert encode_literal(5) == "5"
    assert encode_literal([1, 2.5]) == "[1, 2.5]"


def test_declare_free_symbols_with_only_short_names_emits_no_conditional_clause() -> None:
    """Short index names are declared outright; only longer ones get the guard.

    "n" and "N" are numerical_approx in Sage's namespace, so summing to n used
    to resolve the bound to a function instead of a symbol. Short names
    therefore win, and need no hasattr check.
    """
    declared = declare_free_symbols("k + n")
    assert "'k', 'n'" in declared
    assert "hasattr" not in declared, "a short name should not need the Sage-name check"


def test_declare_free_symbols_guards_names_sage_might_already_define() -> None:
    """gamma, sin and friends must keep meaning the Sage object."""
    declared = declare_free_symbols("gamma(alpha)")
    assert "hasattr" in declared, "a spelled-out name must be checked before shadowing"


# ---------------------------------------------------------------------------
# Large integers on the way OUT
# ---------------------------------------------------------------------------
#
# The input guard (exact_int / reject_if_inexact) was only half the problem.
# Results travel back as JSON numbers, and a JavaScript-based MCP client parses
# those as IEEE doubles: the Claude CLI turned bell(30) =
# 846749014511809332450147 into 846749014511809388871680 and displayed it as the
# answer. Nothing errored -- the number was simply wrong.


def test_large_integers_leave_as_decimal_strings() -> None:
    from sagemath_mcp.transport import _exactify_large_ints

    limit = 2**53
    assert _exactify_large_ints(limit + 1) == str(limit + 1)
    assert _exactify_large_ints(-(limit + 1)) == str(-(limit + 1))
    assert _exactify_large_ints(846749014511809332450147) == "846749014511809332450147"


def test_integers_a_client_can_represent_are_left_as_numbers() -> None:
    """Only the ones that would be corrupted change shape."""
    from sagemath_mcp.transport import _exactify_large_ints

    for value in (0, 1, -42, 2**53 - 1, -(2**53 - 1)):
        assert _exactify_large_ints(value) == value
        assert isinstance(_exactify_large_ints(value), int)


def test_non_finite_floats_become_strings() -> None:
    """`Infinity`/`NaN` are not valid JSON; a strict client rejects the whole
    response, so a quantile at p=1 or an overflowing determinant would return
    nothing parseable. Send them as strings instead."""
    import json

    from sagemath_mcp.transport import _exactify_large_ints

    assert _exactify_large_ints(float("inf")) == "Infinity"
    assert _exactify_large_ints(float("-inf")) == "-Infinity"
    assert _exactify_large_ints(float("nan")) == "NaN"
    # Recurses into the containers tools actually return.
    safe = _exactify_large_ints({"a": [1.0, float("inf")], "b": float("nan")})
    assert safe == {"a": [1.0, "Infinity"], "b": "NaN"}
    # And the result is now valid JSON a client can parse.
    json.loads(json.dumps(safe))  # would emit bare Infinity/NaN before the fix


def test_finite_floats_are_left_untouched() -> None:
    from sagemath_mcp.transport import _exactify_large_ints

    for value in (0.0, -1.5, 3.14, 1e300, -1e-300):
        assert _exactify_large_ints(value) == value
        assert isinstance(_exactify_large_ints(value), float)


def test_reconstruct_result_restores_a_dict_with_a_non_finite_float() -> None:
    """calculate_expression's shape: the whole dict used to collapse to a string
    because `ast.literal_eval` rejects the `inf`/`nan` tokens in a repr."""
    from sagemath_mcp.transport import _exactify_large_ints, _reconstruct_result

    parsed = _reconstruct_result("{'string': '-Infinity', 'numeric': -inf}")
    assert parsed == {"string": "-Infinity", "numeric": float("-inf")}
    # And after sanitising, the shape is preserved and JSON-safe.
    safe = _exactify_large_ints(parsed)
    assert safe == {"string": "-Infinity", "numeric": "-Infinity"}


def test_reconstruct_result_handles_bare_and_nested_non_finite() -> None:
    import math

    from sagemath_mcp.transport import _reconstruct_result

    assert math.isnan(_reconstruct_result("nan"))
    assert _reconstruct_result("[1.0, inf, nan]")[1] == float("inf")
    assert _reconstruct_result("+inf") == float("inf")


def test_reconstruct_result_keeps_a_non_literal_as_the_raw_string() -> None:
    """A Sage object repr is not a literal; the caller keeps the string as-is."""
    from sagemath_mcp.transport import _UNRECONSTRUCTED, _reconstruct_result

    # A name that is not inf/nan, and a call, are both refused -> sentinel.
    assert _reconstruct_result("Rational(1, 2)") is _UNRECONSTRUCTED
    assert _reconstruct_result("x + 1") is _UNRECONSTRUCTED
    # Unparseable text is also handled.
    assert _reconstruct_result("[1, 2") is _UNRECONSTRUCTED


def test_reconstruct_result_still_parses_ordinary_finite_values() -> None:
    from sagemath_mcp.transport import _reconstruct_result

    assert _reconstruct_result("{'a': 42, 'b': [1, 2.5]}") == {"a": 42, "b": [1, 2.5]}
    assert _reconstruct_result("'just a string'") == "just a string"


def test_exactify_reaches_inside_containers() -> None:
    """Results are often lists and dicts: factorisations, bases, varieties."""
    from sagemath_mcp.transport import _exactify_large_ints

    big = 2**60
    assert _exactify_large_ints([1, big]) == [1, str(big)]
    assert _exactify_large_ints((big,)) == [str(big)]
    assert _exactify_large_ints({"n": big, "small": 2}) == {"n": str(big), "small": 2}
    assert _exactify_large_ints([[big], {"k": [big]}]) == [[str(big)], {"k": [str(big)]}]


def test_exactify_leaves_other_types_alone() -> None:
    from sagemath_mcp.transport import _exactify_large_ints

    assert _exactify_large_ints("already a string") == "already a string"
    assert _exactify_large_ints(1.5) == 1.5
    assert _exactify_large_ints(None) is None
    # bool is an int subclass; True must not become "True".
    assert _exactify_large_ints(True) is True


def test_the_boundary_is_max_safe_integer_not_two_to_the_53() -> None:
    """2^53 itself is not a safe inbound value.

    2^53 + 1 rounds to exactly 2^53 in a double, so a client that meant either
    sends identical digits and the server cannot tell them apart. Accepting
    2^53 therefore accepts a value that may already be wrong -- which is how
    the "rejects above 2^53" guard still let the documented example through.
    """
    safe = 2**53 - 1
    assert reject_if_inexact(safe, "n") == safe
    assert reject_if_inexact(-safe, "n") == -safe
    for unsafe in (2**53, 2**53 + 1, -(2**53)):
        with pytest.raises(ToolError, match="2\\^53"):
            reject_if_inexact(unsafe, "n")


def test_matrix_entries_keep_integers_exact() -> None:
    from sagemath_mcp.numeric import exact_matrix_entries

    rows = exact_matrix_entries([["9007199254740991", 2], [3.5, 4]], "m")
    assert rows == [[9007199254740991, 2], [3.5, 4]]
    assert isinstance(rows[0][0], int)
    assert isinstance(rows[1][0], float), "a float entry must stay a float"


def test_matrix_entries_refuse_a_number_that_has_already_been_rounded() -> None:
    """The schemas took float, so 9007199254740993 reached Sage as ...992.0."""
    from sagemath_mcp.numeric import exact_matrix_entries

    with pytest.raises(ToolError, match="2\\^53"):
        exact_matrix_entries([[2**53 + 1]], "m")
    with pytest.raises(ToolError, match="must be numbers"):
        exact_matrix_entries([[True]], "m")
    with pytest.raises(ToolError, match="list of rows"):
        exact_matrix_entries(["not a row"], "m")


# --- The `sage` root, on the path that has no parse tree ----------------------


def test_the_token_screen_refuses_a_sage_root_like_the_ast_path_does():
    """A fragment that will not parse must not be a way around item 81.

    `validated_expression` parses the fragment and the AST path refuses a
    `sage`-rooted chain. Sage-only syntax does not parse as Python, so the
    fragment falls through to the token screen instead -- which mirrored the
    call names and the attribute parents, but not the roots. Found by the same
    review as items 81 and 82: `[sage.misc.latex.png(1,'/tmp/x.png')..1]` was
    accepted by both `encode_literal` and `validated_expression`, while the
    parseable spelling was correctly refused. It then reached `sage_eval` under
    the trusted policy, where `[X..1]` preparses to `ellipsis_range(X, ...)` and
    calls `X`.
    """
    parseable = "sage.misc.latex.png(1, '/tmp/x.png')"
    unparseable = "[sage.misc.latex.png(1, '/tmp/x.png')..1]"

    for fragment in (parseable, unparseable):
        with pytest.raises(ToolError, match="sage"):
            gates.encode_literal(fragment)
        with pytest.raises(ToolError, match="sage"):
            gates.validated_expression(fragment)


def test_the_token_screen_still_accepts_ordinary_sage_only_syntax():
    """The screen must not start refusing the syntax it exists for: `[1..5]`
    does not parse as Python either, and is ordinary mathematics."""
    assert gates.encode_literal("[1..5]") == '"[1..5]"'
    assert gates.validated_expression("[1..5]") == "[1..5]"
    assert gates.validated_expression("[1,3..11]") == "[1,3..11]"


@pytest.mark.asyncio
async def test_evaluate_structured_parses_literal():
    session = StubSession("[1, {'value': 2}]")
    value = await transport.evaluate_structured(session, "ignored")
    assert value == [1, {"value": 2}]
    call = session.calls[-1]
    assert call["want_latex"] is False
    assert call["capture_stdout"] is False


@pytest.mark.asyncio
async def test_evaluate_structured_returns_none():
    session = StubSession(None)
    value = await transport.evaluate_structured(session, "ignored")
    assert value is None


@pytest.mark.asyncio
async def test_evaluate_structured_falls_back_to_string():
    session = StubSession("Decimal('1.234')")
    value = await transport.evaluate_structured(session, "ignored")
    assert value == "Decimal('1.234')"


@pytest.mark.asyncio
async def test_evaluate_structured_forwards_timeout():
    session = StubSession("42")
    await transport.evaluate_structured(session, "ignored", timeout_seconds=5.0)
    call = session.calls[-1]
    assert call["timeout_seconds"] == 5.0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (12, 12),
        ("12", 12),
        (12.0, 12),
        ("1000000000000000000000000000000", 10**30),
        ("1_000", 1000),
    ],
)
async def test_exact_int_accepts_lossless_forms(value, expected):
    assert numeric.exact_int(value, "a") == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "value",
    [
        1e30,                                # float: already through a double
        10**30,                              # int: exact here, but unverifiable
        1000000000000000019884624838656,     # the value a JS client actually sends
        2**53 + 1,                           # first integer a double cannot hold
    ],
)
async def test_exact_int_rejects_values_json_cannot_carry(value):
    """Above 2^53 the server cannot tell an exact value from a rounded one.

    A JavaScript client rounds BEFORE serialising and emits the rounded digits as
    a JSON integer, so checking only floats missed the real case: 10^30 arrives
    as the int 1000000000000000019884624838656 and looks ordinary.
    """
    with pytest.raises(ToolError, match="2\\^53"):
        numeric.exact_int(value, "a")

    # The message has to tell the caller what to do instead.
    try:
        numeric.exact_int(value, "a")
    except ToolError as exc:
        assert "decimal string" in str(exc)


@pytest.mark.asyncio
async def test_exact_int_accepts_any_size_as_a_string():
    """Strings are exact by construction, so no ceiling applies."""
    assert numeric.exact_int("1000000000000000000000000000000", "a") == 10**30
    assert numeric.exact_int(str(2**200), "a") == 2**200


@pytest.mark.asyncio
async def test_exact_int_rejects_non_integers():
    with pytest.raises(ToolError, match="whole number"):
        numeric.exact_int(12.5, "a")
    with pytest.raises(ToolError, match="not a decimal integer"):
        numeric.exact_int("twelve", "a")
    with pytest.raises(ToolError, match="boolean"):
        numeric.exact_int(True, "a")


def test_oversized_helper_expression_is_rejected_before_parsing(monkeypatch):
    from sagemath_mcp import gates

    parsed = []
    monkeypatch.setattr(gates.ast, "parse", lambda *args, **kwargs: parsed.append(args))
    with pytest.raises(ToolError, match="maximum length"):
        gates.validated_expression("x" * (gates.SECURITY_POLICY.max_source_chars + 1))
    assert not parsed


def test_deep_helper_expression_has_a_controlled_error():
    from sagemath_mcp.gates import validated_expression

    with pytest.raises(ToolError, match=r"depth|complex"):
        validated_expression("1+" * 2000 + "1")


def test_equation_parser_recursion_is_reported_safely(monkeypatch):
    from sagemath_mcp import gates

    calls = 0

    def parse(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise SyntaxError("equation")
        raise RecursionError("too deep")

    monkeypatch.setattr(gates.ast, "parse", parse)
    with pytest.raises(ToolError, match="too complex"):
        gates.validated_expression("x=1")


def test_oversized_expression_list_is_rejected_before_validating_items(monkeypatch):
    from sagemath_mcp import gates

    checked = []
    monkeypatch.setattr(gates, "validated_expression", lambda value: checked.append(value))
    values = ["x" * (gates.SECURITY_POLICY.max_source_chars // 2)] * 3
    with pytest.raises(ToolError, match="maximum length") as exc:
        gates.encode_literal(values)
    assert not checked
    assert "x" * 1000 not in str(exc.value)


def test_recursive_expression_parser_failure_is_reported_safely(monkeypatch):
    from sagemath_mcp import gates

    def parse(*args, **kwargs):
        raise RecursionError("too deep")

    monkeypatch.setattr(gates.ast, "parse", parse)
    with pytest.raises(ToolError, match="too complex"):
        gates.validated_expression("x + 1")
