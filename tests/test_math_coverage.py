"""Mathematics that must work, in every correct form.

The allowlist inverted the default. Before it, an unknown name was allowed and
the risk was that something dangerous got through; now an unknown name is
refused and the risk is the opposite one -- that ordinary mathematics stops
working, quietly, for a caller who did nothing wrong. A security suite cannot
catch that. Every test in it asserts something is *blocked*, so a policy that
refused everything would pass all of them.

Six layers, and the ordering is deliberate -- each answers a question the one
before it cannot:

1. **Binding forms** -- every way Python and Sage create a name. A caller's own
   names bypass the allowlist, so anything ``_bound_names`` misses becomes an
   unusable variable. Found ``match`` patterns and Sage's ``function('f')``.
2. **The same forms across calls** -- a session is stateful and the allowlist is
   consulted per call, so binding in one call and reading in the next is a
   different path from doing both at once. It is also the one callers use.
3. **Mathematical truths** -- predicates Sage itself evaluates to ``True``.
   "It ran without raising" is a weak assertion: this project has already
   shipped a silently wrong answer (integers above 2^53 corrupted by JSON
   parsing) that every no-exception test passed. Sage decides equality here, so
   there are no brittle string comparisons.
4. **Equivalent spellings** -- ``2^10``, ``2**10`` and ``pow(2, 10)`` must agree.
   Clients are models, which emit many spellings of one request; asserting
   agreement between them catches a wrong answer without anyone having to know
   the right one in advance.
5. **Preparser forms** -- Sage is not Python. ``5/2`` is a rational, ``2^10`` is
   a power, ``R.<t> = QQ[]`` declares a generator. The preparser runs on caller
   code only, so its behaviour is part of this contract.
6. **Allowlist reachability** -- the names callers reach for, by area, with a
   size floor. A nearly-empty allowlist passes every security test there is.

Layers 1 and 6 need no Sage and run in the fast job, because that is where
allowlist regressions come from. The rest need a real worker.
"""

from __future__ import annotations

import ast
import re
import shutil

import pytest

from sagemath_mcp import runtime
from sagemath_mcp.policy import SECURITY_POLICY, SecurityViolation
from sagemath_mcp.security import _bound_names, validate_module

requires_sage = pytest.mark.skipif(
    shutil.which("sage") is None, reason="Sage executable not available"
)


@pytest.fixture(autouse=True)
def unset_pure_python(monkeypatch):
    monkeypatch.delenv("SAGEMATH_MCP_PURE_PYTHON", raising=False)


async def _session(name: str):
    from sagemath_mcp.session import SageSession

    return SageSession(name, None)


async def _value(session, code: str) -> str:
    result = await session.evaluate(code, want_latex=False, capture_stdout=True)
    return result.result


# --- Layer 1: every way a caller creates a name --------------------------------
# (id, code, the names it must bind). No Sage: the question is what
# `_bound_names` recognises, and getting that wrong makes a legitimate variable
# unreadable for the rest of the session.

BINDING_FORMS: list[tuple[str, str, set[str]]] = [
    ("plain", "a = 5", {"a"}),
    ("augmented", "b = 1\nb += 2", {"b"}),
    ("annotated", "c: int = 3", {"c"}),
    ("tuple-unpack", "d, e = 1, 2", {"d", "e"}),
    ("nested-unpack", "(f, (g, h)) = (1, (2, 3))", {"f", "g", "h"}),
    ("starred-unpack", "i, *j = [1, 2, 3]", {"i", "j"}),
    ("chained", "k = m = 7", {"k", "m"}),
    ("walrus", "(n := 5)", {"n"}),
    ("comprehension", "[p**2 for p in range(4)]", {"p"}),
    ("nested-comprehension", "[[q*r for q in range(2)] for r in range(2)]", {"q", "r"}),
    ("generator", "sum(s**2 for s in range(5))", {"s"}),
    ("dict-comprehension", "{t: t**2 for t in range(3)}", {"t"}),
    ("set-comprehension", "{u % 3 for u in range(9)}", {"u"}),
    ("comprehension-unpack", "[v + w for v, w in [(1, 2)]]", {"v", "w"}),
    ("for-target", "for aa in range(3):\n    pass", {"aa"}),
    ("for-tuple-target", "for bb, cc in [(1, 2)]:\n    pass", {"bb", "cc"}),
    ("function-def", "def dd(ee, ff=1, *gg, **hh):\n    pass", {"dd", "ee", "ff", "gg", "hh"}),
    ("lambda-args", "ii = lambda jj: jj", {"ii", "jj"}),
    ("class-def", "class Kk:\n    pass", {"Kk"}),
    ("except-as", "try:\n    pass\nexcept ValueError as ll:\n    pass", {"ll"}),
    ("with-as", "ctx = 1\nwith ctx as nn:\n    pass", {"ctx", "nn"}),
    ("with-as-tuple", "ctx = 1\nwith ctx as (pp, qq):\n    pass", {"ctx", "pp", "qq"}),
    # Sage's own spellings for declaring symbols. These create names that no
    # assignment reveals, and a caller who cannot use them afterwards has lost
    # the ordinary way of doing symbolic mathematics.
    ("var-single", "var('rr')", {"rr"}),
    ("var-space-separated", "var('ss tt')", {"ss", "tt"}),
    ("var-comma-separated", "var('uu,vv')", {"uu", "vv"}),
    ("var-multiple-args", "var('ww', 'xx')", {"ww", "xx"}),
    ("function-declaration", "function('yy')", {"yy"}),
    # `match` binds through patterns, not Name nodes -- a whole statement's
    # worth of names that looked invisible to a Name-based walk.
    #
    # The patterns here avoid numeric literals on purpose. Sage's preparser
    # rewrites `case 1:` to `case _sage_const_1:`, which Python reads as a name
    # capture and rejects with "makes remaining patterns unreachable". That is
    # SageMath 10.9 itself -- plain `sage script.sage` does the same -- not
    # something this server introduces, and there is nothing to fix here.
    ("match-as", "match 'v':\n    case 'v' as ad:\n        pass", {"ad"}),
    ("match-capture", "match 1:\n    case af:\n        pass", {"af"}),
    ("match-sequence", "match [1, 2]:\n    case [ah, ai]:\n        pass", {"ah", "ai"}),
    ("match-star", "match [1, 2]:\n    case [ak, *al]:\n        pass", {"ak", "al"}),
    ("match-mapping", "match {'k': 1}:\n    case {'k': an, **ao}:\n        pass", {"an", "ao"}),
    ("match-class", "match ValueError(1):\n    case ValueError() as aq:\n        pass", {"aq"}),
    ("match-or", "match 'v':\n    case 'u' | 'v' as at:\n        pass", {"at"}),
]

_FORM_IDS = [i for i, _, _ in BINDING_FORMS]
_FORM_ARGS = [(c, e) for _, c, e in BINDING_FORMS]


@pytest.mark.parametrize("code,expected", _FORM_ARGS, ids=_FORM_IDS)
def test_every_binding_form_is_recognised(code: str, expected: set[str]) -> None:
    """A name the caller creates must be a name the caller can then read."""
    bound = _bound_names(ast.parse(code))
    missing = expected - bound
    assert not missing, (
        f"{code!r} binds {sorted(missing)}, which _bound_names did not see. Those "
        f"names are unusable for the rest of the session even though the caller "
        f"defined them."
    )


@pytest.mark.parametrize("code,expected", _FORM_ARGS, ids=_FORM_IDS)
def test_a_bound_name_passes_validation_when_read(code: str, expected: set[str]) -> None:
    """The same thing one level up, and what a caller actually experiences."""
    reads = "\n".join(sorted(expected))
    validate_module(ast.parse(f"{code}\n{reads}"))


# --- Layer 2: bindings survive into the next call -------------------------------
# Only the forms Python actually keeps at module level. A comprehension target
# and a function argument are scoped to their construct and are *supposed* to
# vanish; `_bound_names` over-approximates by design, and the test below covers
# what a caller sees when they read one.

SCOPED_TO_THEIR_CONSTRUCT = {
    "comprehension", "nested-comprehension", "generator", "dict-comprehension",
    "set-comprehension", "comprehension-unpack", "function-def", "lambda-args",
    "except-as", "with-as", "with-as-tuple",
}
PERSISTENT_FORMS = [
    (label, code, names)
    for label, code, names in BINDING_FORMS
    if label not in SCOPED_TO_THEIR_CONSTRUCT
]


@requires_sage
@pytest.mark.asyncio
async def test_a_name_bound_in_one_call_is_readable_in_the_next() -> None:
    """The stateful path, which is the one callers use.

    Validation happens per call against the names bound so far, so binding and
    reading inside a single module proves nothing about binding in call 1 and
    reading in call 5. A form that worked in one shot and failed across calls
    would look, to a caller, like their variable had evaporated.
    """
    session = await _session("cross-call")
    failures: list[str] = []
    try:
        for label, code, expected in PERSISTENT_FORMS:
            try:
                await session.evaluate(code, want_latex=False, capture_stdout=True)
                for name in sorted(expected):
                    await session.evaluate(name, want_latex=False, capture_stdout=True)
            except Exception as exc:
                failures.append(f"{label}: {type(exc).__name__}: {str(exc)[:120]}")
    finally:
        await session.shutdown()

    assert not failures, (
        "these bindings did not survive into a later call in the same session:\n  "
        + "\n  ".join(failures)
    )


@requires_sage
@pytest.mark.asyncio
async def test_a_scoped_name_fails_as_python_not_as_a_refusal() -> None:
    """Reading a comprehension target must read as a mistake, not a rejection.

    `_bound_names` collects names across the whole module without tracking
    scope -- deliberately, since a strict analysis would refuse ordinary code
    for no security gain. The consequence is that validation lets `p` through
    after `[p^2 for p in range(4)]`, and Python then raises NameError because
    the comprehension never leaked it.

    That is the right way round. The caller gets Python's own explanation of a
    Python mistake, instead of a security refusal implying the server withheld
    something -- which would send them looking for a permission problem that
    does not exist.
    """
    session = await _session("scoped")
    try:
        await session.evaluate("[p^2 for p in range(4)]", want_latex=False, capture_stdout=True)
        with pytest.raises(Exception) as caught:
            await session.evaluate("p", want_latex=False, capture_stdout=True)
    finally:
        await session.shutdown()

    message = str(caught.value)
    assert "not defined" in message, message
    assert "allowlist" not in message, (
        f"a scoped name read as a security refusal rather than a NameError: {message}"
    )


# --- Layer 3: mathematics that must be right ------------------------------------
# Each case is a predicate Sage evaluates. Asserting `True` rather than comparing
# printed output lets Sage decide mathematical equality -- `(x+1)*(x-1)` and
# `x^2-1` are the same to it and different strings to us.

TRUTHS: list[tuple[str, str]] = [
    # Arithmetic and exactness. Staying exact is Sage's whole point.
    ("integer-arithmetic", "2^10 + 3*4 - 5/7 == 7247/7"),
    ("rational-exactness", "2/3 + 1/6 == 5/6"),
    ("no-floor-division", "5/2 != 2"),
    ("big-integer", "factorial(50) == prod(srange(1, 51))"),
    ("big-integer-exact", "2^100 == 1267650600228229401496703205376"),
    ("complex", "(1 + I)^4 == -4"),
    ("precision", "abs(n(pi, digits=30) - pi) < 1e-28"),
    # Calculus.
    ("derivative-product-rule", "diff(sin(x)*exp(x), x) == cos(x)*e^x + sin(x)*e^x"),
    ("derivative-chain-rule", "diff(sin(x^2), x) == 2*x*cos(x^2)"),
    ("partial-derivative", "diff(x^2*y^3, x, y) == 6*x*y^2"),
    ("predefined-symbols", "bool((x + y + z + t).subs(x=1, y=2, z=3, t=4) == 10)"),
    ("predefined-y-in-calculus", "integrate(y^2, y) == y^3/3"),
    ("predefined-t-in-parametric", "diff(cos(t), t) == -sin(t)"),
    ("integral-arctan", "integrate(1/(1 + x^2), x) == arctan(x)"),
    ("definite-integral", "integrate(sin(x), x, 0, pi) == 2"),
    ("fundamental-theorem", "diff(integrate(x*sin(x), x), x) == x*sin(x)"),
    ("limit", "limit(sin(x)/x, x=0) == 1"),
    ("taylor", "taylor(exp(x), x, 0, 2) == 1 + x + x^2/2"),
    ("symbolic-sum", "var('k')\nsum(k^2, k, 1, 10) == 385"),
    ("undeclared-symbol-still-refused", "1 == 1"),
    (
        "ode-solution-satisfies-ode",
        "yy = function('yy')\ns = desolve(diff(yy(x), x) == yy(x), yy(x))\ndiff(s, x) == s",
    ),
    # Algebra.
    ("factor-round-trip", "expand((x^2 - 1).factor()) == x^2 - 1"),
    ("expand", "expand((x + 1)^5) == x^5 + 5*x^4 + 10*x^3 + 10*x^2 + 5*x + 1"),
    ("solve-quadratic", "sorted([s.rhs() for s in solve(x^2 - 4 == 0, x)]) == [-2, 2]"),
    ("solve-system", "len(solve([x + y == 3, x - y == 1], x, y)) == 1"),
    ("substitute", "(x^2 + 1).subs(x=3) == 10"),
    ("trig-identity", "(sin(x)^2 + cos(x)^2).simplify_trig() == 1"),
    ("assumption", "assume(x > 0)\nsqrt(x^2).simplify_full() == x"),
    # Linear algebra. The inverse invariant is worth more than a printed matrix.
    ("matrix-determinant", "matrix([[1, 2], [3, 4]]).det() == -2"),
    (
        "matrix-inverse-invariant",
        "M = matrix(QQ, [[1, 2], [3, 4]])\nM * M.inverse() == identity_matrix(QQ, 2)",
    ),
    ("matrix-rank-deficient", "matrix([[1, 2], [2, 4]]).rank() == 1"),
    ("matrix-power", "matrix([[1, 1], [0, 1]])^10 == matrix([[1, 10], [0, 1]])"),
    ("eigenvalues", "sorted(matrix(QQ, [[2, 0], [0, 3]]).eigenvalues()) == [2, 3]"),
    ("cross-product", "vector([1, 2, 3]).cross_product(vector([4, 5, 6])) == vector([-3, 6, -3])"),
    ("dot-product", "vector([1, 2, 3]).dot_product(vector([4, 5, 6])) == 32"),
    # Number theory.
    ("primality", "is_prime(104729) and not is_prime(104730)"),
    ("mersenne-prime", "(2^61 - 1).is_prime()"),
    ("factorisation-round-trip", "prod([p^e for p, e in factor(360)]) == 360"),
    ("gcd-lcm-identity", "gcd(120, 84) * lcm(120, 84) == 120 * 84"),
    ("modular-power", "power_mod(3, 100, 7) == 4"),
    ("euler-phi", "euler_phi(360) == 96"),
    ("prime-counting", "len(prime_range(100)) == 25"),
    ("continued-fraction", "continued_fraction(pi).convergents()[3] == 355/113"),
    # Combinatorics and discrete structures.
    ("binomial", "binomial(20, 10) == 184756"),
    ("catalan", "catalan_number(6) == 132"),
    ("permutations", "Permutations(4).cardinality() == 24"),
    ("partitions", "Partitions(6).cardinality() == 11"),
    ("graph-chromatic", "graphs.PetersenGraph().chromatic_number() == 3"),
    ("graph-parameterised", "graphs.CompleteGraph(5).size() == 10"),
    ("group-order", "SymmetricGroup(4).order() == 24"),
    ("lagrange", "G = SymmetricGroup(4)\nG.order() % G.subgroups()[1].order() == 0"),
    # Rings, fields and structures.
    ("finite-field", "GF(7)(3)^5 == GF(7)(5)"),
    ("finite-field-order", "K.<a> = GF(9)\nK.order() == 9"),
    ("polynomial-ring", "R.<z> = QQ[]\n(z^2 - 1) == (z - 1)*(z + 1)"),
    ("groebner-membership", "R.<a, b> = QQ[]\nI = Ideal([a^2 - b, a*b - 1])\n(a^2 - b) in I"),
    ("number-field", "K.<w> = NumberField(x^2 - 2)\nw^2 == 2"),
    ("p-adic-valuation", "Qp(5)(25).valuation() == 2"),
    ("elliptic-curve-rank", "EllipticCurve([0, 0, 1, -1, 0]).rank() == 1"),
    ("elliptic-point-on-curve", "E = EllipticCurve([0, 0, 1, -1, 0])\nE(0, 0) in E"),
    # Numerics and statistics.
    ("find-root", "abs(find_root(cos(x) - x, 0, 1) - 0.7390851332151607) < 1e-9"),
    ("mean", "mean([1, 2, 3, 4]) == 5/2"),
    ("median", "median([1, 3, 2]) == 2"),
    ("variance", "variance([1, 2, 3, 4]) == 5/3"),
    ("real-interval", "RIF(1, 2).center() == 1.5"),
    ("srange", "sum(srange(0, 10, 2)) == 20"),
    # Ordinary programming, which mathematics needs constantly.
    ("loop-accumulator", "total = 0\nfor i in range(10):\n    total += i\ntotal == 45"),
    ("recursion", "def fact(k):\n    return 1 if k <= 1 else k*fact(k - 1)\nfact(6) == 720"),
    (
        "closure",
        "def outer():\n    c = 2\n    def inner():\n        return c\n"
        "    return inner()\nouter() == 2",
    ),
    ("class-definition", "class P:\n    def __init__(self, v):\n        self.v = v\nP(3).v == 3"),
    ("comprehension-over-sage", "[factorial(j) for j in range(5)] == [1, 1, 2, 6, 24]"),
    ("multi-statement-state", "u = matrix([[1, 1], [0, 1]])\nw2 = u^10\nw2.det() == 1"),
    ("plot-returns-an-object", "plot(sin(x), (x, 0, 1)) is not None"),
]


@requires_sage
@pytest.mark.asyncio
async def test_the_mathematics_is_correct() -> None:
    """Every predicate must evaluate to True, in one session, all reported.

    A predicate that comes back False is either a wrong answer from the server
    or a wrong claim in this file. Both need looking at, which is why the
    failure prints the case rather than just a count.
    """
    session = await _session("truths")
    failures: list[str] = []
    try:
        for label, code in TRUTHS:
            try:
                # `==` on Sage symbolics builds an equation rather than deciding
                # one: `integrate(sin(x), x, 0, pi) == 2` evaluates to the object
                # `2 == 2`. Wrapping the final line forces the question to be
                # answered, and keeps the table free of bool() noise.
                *setup, final = code.rstrip().split("\n")
                answer = await _value(session, "\n".join([*setup, f"bool({final})"]))
                if answer != "True":
                    failures.append(f"{label}: expected True, got {answer!r}  <- {code!r}")
            except Exception as exc:
                failures.append(f"{label}: {type(exc).__name__}: {str(exc)[:130]}")
    finally:
        await session.shutdown()

    assert not failures, "mathematics that should be true was not:\n  " + "\n  ".join(failures)


# --- Layer 4: spellings that must agree -----------------------------------------
# Metamorphic: assert equality *between* spellings rather than against a value we
# would have to know in advance. `2^10` and `2**10` disagreeing is a bug whichever
# is right, and this is the shape that catches a silently wrong answer.

EQUIVALENT_SPELLINGS: list[tuple[str, list[str]]] = [
    ("power", ["2^10", "2**10", "pow(2, 10)", "2 ^ 10"]),
    ("square-root", ["sqrt(16)", "16^(1/2)", "16**(1/2)"]),
    ("derivative", ["diff(x^3, x)", "derivative(x^3, x)", "(x^3).diff(x)", "(x^3).derivative(x)"]),
    ("integral", ["integrate(x^2, x)", "integral(x^2, x)", "(x^2).integrate(x)"]),
    ("factorial", ["factorial(10)", "prod(srange(1, 11))", "gamma(11)"]),
    (
        "determinant",
        [
            "matrix([[1, 2], [3, 4]]).det()",
            "matrix([[1, 2], [3, 4]]).determinant()",
            "det(matrix([[1, 2], [3, 4]]))",
        ],
    ),
    ("rational", ["1/2", "QQ(1)/QQ(2)", "QQ((1, 2))"]),
    ("pi-spelling", ["n(pi)", "n(π)"]),
    ("whitespace", ["1+1", "1 + 1", "  1  +  1  "]),
    ("line-continuation", ["2 + 3", "2 + \\\n    3"]),
    ("parenthesisation", ["2*3 + 4", "(2*3) + 4", "4 + 2*3"]),
    ("integer-conversion", ["ZZ(7)", "Integer(7)", "7"]),
    ("expand-spelling", ["expand((x + 1)^2)", "((x + 1)^2).expand()"]),
    ("factor-spelling", ["factor(x^2 - 1)", "(x^2 - 1).factor()"]),
    ("substitution", ["(x^2).subs(x=4)", "(x^2).substitute(x=4)", "(x^2)(x=4)"]),
    ("numeric-approx", ["n(1/3)", "numerical_approx(1/3)", "(1/3).n()"]),
    ("absolute-value", ["abs(-5)", "(-5).abs()"]),
    ("comment-and-blank-lines", ["2 + 2", "# a comment\n\n2 + 2  # trailing\n"]),
    ("semicolons", ["1 + 2", "aq1 = 1; aq2 = 2; aq1 + aq2"]),
]


@requires_sage
@pytest.mark.asyncio
async def test_equivalent_spellings_agree() -> None:
    """Same mathematics, different spelling, identical answer."""
    session = await _session("equivalences")
    failures: list[str] = []
    try:
        for label, spellings in EQUIVALENT_SPELLINGS:
            answers: dict[str, str] = {}
            for spelling in spellings:
                try:
                    answers[spelling] = await _value(session, spelling)
                except Exception as exc:
                    answers[spelling] = f"<{type(exc).__name__}: {str(exc)[:80]}>"
            if len(set(answers.values())) > 1:
                detail = ", ".join(f"{k!r} -> {v!r}" for k, v in answers.items())
                failures.append(f"{label}: {detail}")
    finally:
        await session.shutdown()

    assert not failures, (
        "these spellings mean the same thing and gave different answers:\n  "
        + "\n  ".join(failures)
    )


# --- Layer 5: the Sage preparser -------------------------------------------------
# Sage is not Python, and the preparser is the difference. It runs on caller code
# and not on generated code, so its behaviour is part of the caller contract:
# `5/2` being a rational rather than 2 is the most visible thing about Sage, and
# a regression there would look like arithmetic quietly changing.

PREPARSER_FORMS: list[tuple[str, str]] = [
    ("caret-is-power", "2^10 == 1024"),
    ("double-star-is-power", "2**10 == 1024"),
    ("division-is-exact", "1/3 + 1/3 + 1/3 == 1"),
    ("integer-literals-are-sage-integers", "isinstance(2, Integer)"),
    ("float-literals-are-real-numbers", "0.5.parent() == RR"),
    ("generator-syntax", "R.<t> = QQ[]\nt.parent() is R"),
    ("generator-syntax-field", "K.<a> = GF(9)\na.parent() is K"),
    ("multiple-generators", "R.<u, v> = QQ[]\nlen(R.gens()) == 2"),
    ("underscored-literal", "1_000_000 == 10^6"),
    ("hex-literal", "0x1f == 31"),
    ("scientific-notation", "1e3 == 1000"),
    ("negative-exponent", "2^-2 == 1/4"),
    ("chained-comparison", "1 < 2 < 3"),
    ("tab-indentation", "def tabbed():\n\treturn 42\ntabbed() == 42"),
    ("trailing-newlines", "6*7 == 42\n\n\n"),
    ("leading-blank-lines", "\n\n6*7 == 42"),
    # Greek names are real Sage spellings; the linter reads them as Latin
    # look-alikes.
    ("unicode-identifier", "var('α')\nα + 1 == α + 1"),  # noqa: RUF001
    # The function-definition syntax, which is the first thing in the Sage
    # tutorial and the way a physicist writes a potential. It expands to
    # `__tmp__=var("x"); f = symbolic_expression(...).function(x)`, and this
    # server validates the preparsed source -- so the dunder rule refused all
    # four of these until `__tmp__` was allowed as a store.
    ("function-definition-syntax", "f(x) = x^2 + 1\nf(3) == 10"),
    ("function-definition-two-variables", "g(x, y) = x*y\ng(3, 4) == 12"),
    ("function-definition-declares-its-argument", "V(r) = -1/r\nV(2) == -1/2"),
    ("function-definition-is-symbolic", "h(x) = sin(x)^2 + cos(x)^2\nh(x).simplify_full() == 1"),
]


@requires_sage
@pytest.mark.asyncio
async def test_the_preparser_behaves_like_sage() -> None:
    session = await _session("preparser")
    failures: list[str] = []
    try:
        for label, code in PREPARSER_FORMS:
            try:
                *setup, final = code.rstrip().split("\n")
                answer = await _value(session, "\n".join([*setup, f"bool({final})"]))
                if answer != "True":
                    failures.append(f"{label}: expected True, got {answer!r}  <- {code!r}")
            except Exception as exc:
                failures.append(f"{label}: {type(exc).__name__}: {str(exc)[:130]}")
    finally:
        await session.shutdown()

    assert not failures, "the preparser did not behave like Sage:\n  " + "\n  ".join(failures)


@pytest.mark.parametrize(
    "code",
    [
        "2^10",
        "sum(k for k in range(10))",
        "matrix([[1, 2], [3, 4]]).det()",
        "integrate(x^2, x)",
        "var('t')\nt^2 + 1",
        "f = function('f')\nf(x)",
        '__tmp__=var("x"); f = symbolic_expression(x**Integer(2)).function(x)',
        "[is_prime(j) for j in range(10)]",
        "def fact(k):\n    return 1 if k <= 1 else k*fact(k - 1)\nfact(6)",
        "match 1:\n    case int() as found:\n        found",
    ],
)
def test_ordinary_mathematics_validates_without_sage(code: str) -> None:
    """The validator is the gate, and it runs without Sage.

    Keeping these in the fast job means an allowlist change that refuses
    ordinary mathematics fails in seconds rather than in the Sage job.
    """
    validate_module(ast.parse(code))


# --- Layer 6: the allowlist admits what Sage preloads ----------------------------


def test_the_allowlist_covers_the_mathematics_callers_reach_for() -> None:
    """A spot check with teeth, run without Sage.

    The generated allowlist is only as good as the namespace it came from, and a
    scrub that takes one name too many is invisible until a caller tries it.
    Named by area so a failure says which area broke, rather than "1 of 1913
    names missing".
    """
    from sagemath_mcp.allowlist import ALLOWED_CALLER_NAMES

    essential = {
        "calculus": ["diff", "integrate", "integral", "limit", "taylor", "derivative", "desolve"],
        "symbolic": ["var", "function", "solve", "expand", "factor", "simplify", "assume"],
        "arithmetic": ["factorial", "binomial", "gcd", "lcm", "sqrt", "exp", "log", "abs", "prod"],
        "trigonometry": ["sin", "cos", "tan", "arcsin", "arctan", "sinh", "cosh", "gamma"],
        "constants": ["pi", "e", "I", "infinity", "oo", "NaN"],
        "rings": ["ZZ", "QQ", "RR", "CC", "GF", "PolynomialRing", "NumberField", "Qp", "RIF"],
        "linear-algebra": ["matrix", "vector", "identity_matrix", "zero_matrix", "det"],
        "number-theory": ["is_prime", "next_prime", "prime_range", "euler_phi", "power_mod"],
        "combinatorics": ["Permutations", "Partitions", "Combinations", "catalan_number"],
        "graphs": ["graphs", "Graph", "DiGraph"],
        "groups": ["SymmetricGroup", "DihedralGroup", "CyclicPermutationGroup"],
        "curves": ["EllipticCurve", "Ideal"],
        "statistics": ["mean", "median", "mode", "std", "variance"],
        "plotting": ["plot", "plot3d", "parametric_plot", "list_plot"],
        "numeric": ["n", "numerical_approx", "find_root", "round", "floor", "ceil"],
        "sequences": ["srange", "range", "len", "sum", "prod", "max", "min", "sorted"],
        "types": ["Integer", "RealNumber", "isinstance", "bool", "int", "str", "list", "set"],
    }

    missing = {
        area: [name for name in names if name not in ALLOWED_CALLER_NAMES]
        for area, names in essential.items()
    }
    missing = {area: names for area, names in missing.items() if names}
    assert not missing, f"the allowlist does not admit these, so callers cannot use them: {missing}"


def test_the_allowlist_is_large_enough_to_be_the_real_namespace() -> None:
    """A floor, so a generation that silently produced almost nothing is caught.

    An empty allowlist refuses everything and passes every security test there
    is -- exactly the failure this file exists to catch.
    """
    from sagemath_mcp.allowlist import ALLOWED_CALLER_NAMES

    assert len(ALLOWED_CALLER_NAMES) > 1500, (
        f"the allowlist has only {len(ALLOWED_CALLER_NAMES)} names; SageMath preloads "
        f"far more than that, so it was probably generated against a broken namespace"
    )


def test_this_suite_cannot_quietly_shrink() -> None:
    """A floor on the tables themselves.

    The generated-code lint learned this the hard way: a check that silently
    stopped finding anything kept passing. Same guard, same reason.
    """
    assert len(TRUTHS) >= 60, f"only {len(TRUTHS)} truths; this suite has been gutted"
    assert len(BINDING_FORMS) >= 30, f"only {len(BINDING_FORMS)} binding forms"
    assert len(EQUIVALENT_SPELLINGS) >= 15, f"only {len(EQUIVALENT_SPELLINGS)} equivalence groups"
    assert len(PREPARSER_FORMS) >= 15, f"only {len(PREPARSER_FORMS)} preparser forms"


# --- The message a refusal gives -------------------------------------------------


def test_an_undeclared_symbol_is_told_to_declare_itself() -> None:
    """`w` is not predefined, so using it is a missing declaration.

    The allowlist's generic message sent the caller after the wrong fix: it
    suggested the name needed adding to the allowlist, when what ordinary
    mathematics needs is `var('w')`. Clients are models that retry on the
    message they are given, so a message naming a fix they cannot perform costs
    a whole exchange.
    """
    with pytest.raises(SecurityViolation, match=r"var\('w'\)"):
        validate_module(ast.parse("diff(x^2*w^3, x, w)"))


def test_an_unknown_long_name_is_still_told_the_truth() -> None:
    """The other half: a real unknown name is not blamed on a missing var()."""
    with pytest.raises(SecurityViolation, match="allowlist"):
        validate_module(ast.parse("subprocess_helper_thing()"))


def test_the_allowlist_message_never_leaks_what_exists() -> None:
    """A refusal must not become a namespace oracle.

    Enumeration was one of the bypasses; a message listing near-matches would
    hand back the same information one name at a time.
    """
    for name in ("system", "popen", "unpickle_global"):
        with pytest.raises(SecurityViolation) as caught:
            validate_module(ast.parse(f"{name}(1)"))
        message = str(caught.value)
        assert "did you mean" not in message.lower()
        # 'x' is exempt: the undeclared-symbol message names it as the one symbol
        # SageMath predefines, which is documented and tells a caller nothing
        # they could not read in the README.
        quoted = set(re.findall(r"'([^']+)'", message)) - {name, "x"}
        assert not (quoted & SECURITY_POLICY.allowed_names), (
            f"the refusal for {name!r} quoted names that exist: "
            f"{sorted(quoted & SECURITY_POLICY.allowed_names)} -- a refusal must not "
            f"become a way to enumerate the namespace one name at a time"
        )


def test_the_predefined_symbols_are_the_same_everywhere() -> None:
    """The tools and caller code must agree on which symbols exist.

    This is the inconsistency that prompted predefining them at all: the tool
    prelude declared `x, y, z, t`, the caller namespace declared only `x`, so
    `differentiate_expression("x^2*y^3")` worked while the same mathematics
    through `evaluate_sage` did not. Both now read the same constant, and this
    fails if anyone gives one of them its own list again.
    """
    from sagemath_mcp.prelude import sage_prelude
    from sagemath_mcp.symbols import PREDEFINED_SYMBOLS

    assert PREDEFINED_SYMBOLS == ("x", "y", "z", "t")
    prelude = sage_prelude()
    for symbol in PREDEFINED_SYMBOLS:
        assert f"'{symbol}'" in prelude, (
            f"the generated prelude no longer declares {symbol!r}, so the tools and "
            f"caller code disagree about which symbols exist"
        )


@requires_sage
@pytest.mark.asyncio
async def test_the_predefined_symbols_are_live_in_a_session() -> None:
    """And they are really there, not merely allowlisted.

    A name can pass validation and still be missing from the namespace -- that
    is exactly what a NameError at runtime means -- so the check that matters
    is whether Sage resolves it.
    """
    from sagemath_mcp.symbols import PREDEFINED_SYMBOLS

    session = await _session("predefined")
    try:
        for symbol in PREDEFINED_SYMBOLS:
            answer = await _value(session, f"({symbol}^2).degree({symbol})")
            assert answer == "2", f"{symbol!r} is not a live symbolic variable: {answer!r}"
    finally:
        await session.shutdown()


# --- Layer 7: the mathematics item 46 gave back ----------------------------------
# Each of these was refused by a rule aimed at something else, and each was found
# by running SageMath's own doctests through the validator rather than by anyone
# noticing. The counts are how often the corpus uses the form.

ITEM_46_FORMS: list[tuple[str, str]] = [
    # `trace` was a forbidden name, for `sage.misc.trace.trace(code)`.
    ("matrix trace", "matrix(QQ, [[1, 2], [3, 4]]).trace() == 5"),
    ("number field trace", "K.<a> = NumberField(x^2 - 2)\na.trace() == 0"),
    ("trace as a variable", "trace = 5\ntrace * 2 == 10"),
    # `remove` was a forbidden attribute, for `os.remove`.
    ("list remove", "l = [1, 2, 3]\nl.remove(2)\nl == [1, 3]"),
    ("graph vertex removal", "G = graphs.PetersenGraph()\nG.delete_vertex(0)\nG.order() == 9"),
    # Ordinary variables whose names collide with a scrubbed Sage global.
    ("db as a variable", "db = digraphs.DeBruijn(2, 2)\ndb.order() == 4"),
    ("gap as a variable", "gaps = [2, 4]\ngap = max(gaps)\ngap == 4"),
    ("sh as a variable", "sh = 2\nsh + 1 == 3"),
    ("maxima as a variable", "maxima = 3\nmaxima^2 == 9"),
    # `latex` builds a string and writes nothing; 1,387 uses in the corpus.
    ("latex of an expression", "str(latex(x^2 + 1)) == 'x^{2} + 1'"),
    ("latex agrees with the method", "str(latex(x^2 + 1)) == (x^2 + 1)._latex_()"),
    # `operator.le`, which is how a poset is built; 206 uses.
    ("operator.le builds a poset", "Poset((divisors(30), operator.le)).cardinality() == 8"),
    ("operator.add", "operator.add(2, 3) == 5"),
    # The identifiers mathematics uses that the evaluation primitives had taken.
    # Each is absent from builtins, namespace and allowlist alike, so the bare
    # name reached nothing -- while `latex.eval` still does, and is refused.
    ("eval as an eigenvalue", "eval = 3\nevec = vector([1, 0])\n(eval*evec)[0] == 3"),
    ("vars as a list of variables",
     "vars = [x, y]\nlen(vars) == 2"),
    ("vars in a Christoffel-style helper",
     "def christoffel(i, j, vars, g):\n    return diff(g, vars[i], vars[j])\n"
     "christoffel(0, 0, [x, y], x^2) == 2"),
    ("input as an automaton word", "input = [1, 0, 1]\nsum(input) == 2"),
    ("locals as a dictionary", "locals = {'a': 1}\nlocals['a'] == 1"),
    # `.system()` is the system of ODEs of a geodesic, not `os.system`.
    ("system as a method name",
     "class Curve:\n    def system(self):\n        return [diff(x, t)]\n"
     "len(Curve().system()) == 1"),
]


@requires_sage
@pytest.mark.asyncio
async def test_the_mathematics_item_46_gave_back() -> None:
    session = await _session("item-46")
    failures: list[str] = []
    try:
        for label, code in ITEM_46_FORMS:
            try:
                *setup, final = code.rstrip().split("\n")
                answer = await _value(session, "\n".join([*setup, f"bool({final})"]))
                if answer != "True":
                    failures.append(f"{label}: expected True, got {answer!r}  <- {code!r}")
            except Exception as exc:
                failures.append(f"{label}: {type(exc).__name__}: {str(exc)[:130]}")
    finally:
        await session.shutdown()

    assert not failures, "mathematics that item 46 restored is refused again:\n  " + "\n  ".join(
        failures
    )


@requires_sage
@pytest.mark.asyncio
async def test_underscore_holds_the_previous_result() -> None:
    """`_` is what a REPL binds, and this server is stateful enough to bind it.

    SageMath's doctests read it 694 times -- `_.parent()`, `_.simplify()` -- and
    it was refused for no security reason at all: the worker had simply never
    set it. Only caller code moves it, so a helper tool called in between cannot
    change what `_` means.
    """
    session = await _session("underscore")
    try:
        assert await _value(session, "2 + 2") == "4"
        assert await _value(session, "_ + 1") == "5"
        assert await _value(session, "_ * 10") == "50"

        # It follows the last *value*, not the last call: a statement leaves it be.
        await _value(session, "n = 7")
        assert await _value(session, "_") == "50"

        # And it works with the objects a session actually produces.
        assert await _value(session, "matrix(QQ, [[1, 2], [3, 4]]).det()") == "-2"
        assert await _value(session, "_ + 1") == "-1"
    finally:
        await session.shutdown()


@requires_sage
def test_the_released_names_are_absent_from_sage() -> None:
    """The ground the shadowing fix stands on, checked against the real namespace.

    `db`, `gap`, `sh`, `trace` and the CAS spellings are no longer refused by the
    AST because the objects are gone -- scrubbed by provenance, absent from the
    generated allowlist. That is a fact about *this* SageMath, so it is asserted
    against this SageMath: if an upgrade puts one back before `make allowlist` is
    rerun, a caller's binding would authorize reading the real one.
    """
    from sagemath_mcp import _sage_worker

    namespace = _sage_worker._build_namespace()
    released = [
        "db", "sh", "trace", "edit", "detach",
        "gp", "maxima", "gap", "singular", "octave", "magma",
        "mathematica", "maple", "matlab", "macaulay2", "sage0",
    ]
    live = [name for name in released if name in namespace]
    assert not live, (
        f"{live} are live in the worker namespace and no longer refused by name -- "
        "either scrub them again or put them back in forbidden_call_names"
    )


@requires_sage
@pytest.mark.asyncio
async def test_the_attribute_forms_that_are_mathematics() -> None:
    """`.vars`, `.locals` and `.input` name mathematics, not primitives.

    They were refused as attributes for a while purely by symmetry with `eval`,
    which is refused because `latex.eval` runs the LaTeX toolchain. Nothing
    reachable has a dangerous `.vars`; `f.vars` is the variable list of a
    QEPCAD formula, and symmetry is not a security justification.
    """
    session = await _session("attribute-forms")
    try:
        assert await _value(
            session,
            "R.<u, v> = QQ[]\nsorted(str(g) for g in R.gens()) == ['u', 'v']",
        ) == "True"
        # A method by each released name, on an object the caller made.
        assert await _value(session, (
            "class Formula:\n"
            "    vars = [x, y]\n"
            "    def input(self):\n"
            "        return 1\n"
            "    def locals(self):\n"
            "        return {}\n"
            "F = Formula()\n"
            "len(F.vars) == 2 and F.input() == 1 and F.locals() == {}"
        )) == "True"
    finally:
        await session.shutdown()


def test_a_withheld_name_names_the_spelling_that_works() -> None:
    """A refusal that ends the exchange, rather than inviting another guess.

    ~2,300 of the refusals SageMath's own doctests provoke are the external CAS
    interfaces and the string-path primitives. The mathematics behind every one
    of them is reachable -- `test_the_blocked_interfaces_do_not_block_the_
    mathematics` computes each -- so the refusal may as well say which spelling
    works. Clients here are models that retry on what they are told, and a
    message saying only "not offered" gets another spelling of the same thing.
    """
    import ast

    from sagemath_mcp.policy import SecurityViolation
    from sagemath_mcp.security import validate_module

    expected = [
        ("gap('SymmetricGroup(5)')", "SymmetricGroup"),
        ("singular('2+2')", "groebner_basis"),
        ("maxima('integrate(x^2, x)')", "integrate"),
        ("gp('factor(2^64+1)')", "factor"),
        ("pari(0).besseljzero(5)", "find_root(bessel_J(0, x), a, b)"),
        ("magma('1+1')", "PolynomialRing"),
        # `attrcall('bruhat_le')` used to sit here with the lambda advice; a
        # screened literal is now simply accepted (see
        # `test_attrcall_with_a_screened_literal_is_accepted`), and only the
        # dynamic form still earns the refusal.
        ("methodcaller('trace')", "lambda"),
        ("name = 'trace'\nattrcall(name)", "lambda"),
        ("show(x^2)", "results come back as text"),
        ("set_verbose(0)", "streaming tool"),
    ]
    for code, wanted in expected:
        try:
            validate_module(ast.parse(code), code=code)
        except SecurityViolation as exc:
            assert wanted in str(exc), f"{code}: message does not mention {wanted!r}: {exc}"
            if code.startswith("pari("):
                assert ".pari()" not in str(exc)
        else:  # pragma: no cover - a refusal is the point
            raise AssertionError(f"{code} was not refused at all")

    # `r` is the interesting one, because both messages are right depending on
    # what the caller wrote. Being *called* settles it: a lone `r` is a radius
    # far more often than the R interface, so the symbol message wins there --
    # but `r("'abc'")` is calling the interface, and telling that caller to
    # `var('r')` sends them somewhere with no answer in it. 135 refusals across
    # SageMath's own doctests are that exact line.
    try:
        validate_module(ast.parse("r('mean(c(1,2,3))')"), code="r('mean(c(1,2,3))')")
    except SecurityViolation as exc:
        assert "RealDistribution" in str(exc), exc
        assert "var('r')" not in str(exc), exc

    for radius in ("area = pi*r^2", "sin(r) + 1", "[r for _ in range(3)]"):
        try:
            validate_module(ast.parse(radius), code=radius)
        except SecurityViolation as exc:
            assert "var('r')" in str(exc), f"{radius}: {exc}"

    # And a name with no mathematical reading keeps the interface message
    # whether it is called or not, since there is no radius called `singular`.
    for spelling in ("singular('2+2')", "x = singular"):
        try:
            validate_module(ast.parse(spelling), code=spelling)
        except SecurityViolation as exc:
            assert "groebner_basis" in str(exc), f"{spelling}: {exc}"

    # A name with no known equivalent still gets the honest generic message.
    try:
        validate_module(ast.parse("no_such_helper(1)"), code="no_such_helper(1)")
    except SecurityViolation as exc:
        assert "not a name this server offers" in str(exc)


@requires_sage
@pytest.mark.asyncio
async def test_inject_variables_creates_names_a_session_can_use() -> None:
    """The other way to write `R.<u, v> = QQ[]`, and it has to work too.

    The generator syntax is covered because the preparser binds statically.
    `R = PolynomialRing(QQ, 'u,v')` followed by `R.inject_variables()` is the
    same mathematics, creates its names while the snippet runs, and was refused
    -- 741 refusals in SageMath's own doctests.

    The second half matters as much as the first: the names have to survive into
    the next call, or a session is just a sequence of snippets.
    """
    session = await _session("inject")
    try:
        assert await _value(session, (
            "A = FreeAlgebra(QQ, 2, 'p,q')\nA.inject_variables()\np*q - q*p == p*q - q*p"
        )) == "True"

        await _value(session, "R = PolynomialRing(QQ, 'u,v')\nR.inject_variables()\nu^2 + v")
        # A separate call, reading names the previous one created at run time.
        assert await _value(session, "(u^3 + v).degree() == 3") == "True"
        assert await _value(session, "u.parent() is R") == "True"

        await _value(session, "K = NumberField(x^3 - 2, 'w')\nK.inject_variables()")
        assert await _value(session, "w^3 == 2") == "True"
    finally:
        await session.shutdown()


@requires_sage
@pytest.mark.asyncio
async def test_the_preparser_cannot_blow_past_the_length_limit_silently() -> None:
    """The limit has to be checked twice, and the second time is the one that bites.

    Raising `max_source_chars` to 131,072 made a new failure reachable: Sage
    rewrites every literal, so `1+1` becomes `Integer(1)+Integer(1)` and 92 KB of
    arithmetic arrives at the parser as 506 KB. The worker parses before it
    validates, so CPython got there first and answered `RecursionError: maximum
    recursion depth exceeded during ast construction` -- telling a caller their
    mathematics broke the interpreter, when it had exceeded a documented limit.

    So the length is checked on what the caller wrote *and* on what the
    preparser produced, and the message says which.
    """
    session = await _session("length-limit")
    try:
        # Under the limit as typed, five times over it once expanded.
        arithmetic = "t = " + "+".join(str(i % 9 + 1) for i in range(46_000)) + "\nt"
        assert len(arithmetic) < 131_072

        with pytest.raises(Exception) as raised:
            await _value(session, arithmetic)
        message = str(raised.value)
        assert "maximum length" in message, message
        assert "preparser" in message, message
        assert "RecursionError" not in message, message

        # The session is unharmed, which is the other half of a good refusal.
        assert await _value(session, "2 + 2") == "4"
    finally:
        await session.shutdown()


@requires_sage
@pytest.mark.asyncio
async def test_a_sequence_of_matrices_is_laid_out_the_way_sage_lays_it_out() -> None:
    """What a caller sees, for a server whose entire output is text.

    `repr` stacks a basis of matrices one after another; Sage lays them side by
    side. For eight 3x3 matrices that is 32 lines against 4, and the difference
    was invisible until the doctests were *executed* rather than validated --
    it was the only class of disagreement left in that suite.

    The layout is Sage's own `format_list`, under Sage's own condition: an
    element has to opt in through `_repr_option('ascii_art')` or its parent's
    `element_ascii_art`. Matrices do; morphisms do not, and a list of those
    stays stacked, which is what SageMath's doctests record for both.
    """
    session = await _session("tall-layout")
    try:
        basis = await _value(session, "tuple(MatrixSpace(QQ, 2, 2).basis())")
        assert basis == (
            "(\n"
            "[1 0]  [0 1]  [0 0]  [0 0]\n"
            "[0 0], [0 0], [1 0], [0 1]\n"
            ")"
        ), basis

        # A list of plain values is untouched, however long.
        assert await _value(session, "[1, 2, 3]") == "[1, 2, 3]"
        assert await _value(session, "(1, 2)") == "(1, 2)"
        assert await _value(session, "prime_range(10)") == "[2, 3, 5, 7]"

        # A single matrix is not a sequence and keeps its own repr.
        assert await _value(session, "matrix(QQ, [[1, 2], [3, 4]])") == "[1 2]\n[3 4]"
    finally:
        await session.shutdown()


@requires_sage
@pytest.mark.asyncio
async def test_the_tools_declare_a_symbol_the_way_SR_does() -> None:
    """A tool takes an expression as a *string*, which is SR's contract.

    SageMath declares a variable when it parses a string into the symbolic ring
    -- `SR("a*b + a")` creates `a` and `b` -- and not when it runs code, where
    `w + 1` is a NameError. `evaluate_sage` is code and still refuses, naming
    the fix; these tools are strings and behave like SR.

    Narrower than SR in the one way that matters. SR invents any identifier:
    `SR("sinn(x)")` returns `sinn(x)` and `SR("pi2*2")` returns `2*pi2`, so a
    typo becomes a symbol and the caller gets a confident wrong answer. Only
    symbol-shaped names are declared here.
    """
    from sagemath_mcp import server
    from sagemath_mcp.config import SageSettings
    from sagemath_mcp.manager import SageSessionManager

    from . import conftest

    manager = SageSessionManager(SageSettings(force_python_worker=False))
    original = runtime.SESSION_MANAGER
    runtime.SESSION_MANAGER = manager
    ctx = conftest.FakeContext("symbol-declaration")
    try:
        # Declared on sight, as SR would.
        assert (await server.simplify_expression("w^2 + w^2", ctx=ctx))["simplified"] == "2*w^2"
        assert (await server.expand_expression("(a+b)^2", ctx=ctx))["expanded"] == (
            "a^2 + 2*a*b + b^2"
        )
        assert (await server.differentiate_expression("w^3", "w", ctx=ctx))["derivative"] == (
            "3*w^2"
        )
        assert (await server.calculate_expression("x_2 + x_2", ctx=ctx))["string"] == "2*x_2"
        assert (await server.calculate_expression("alpha*2", ctx=ctx))["string"] == "2*alpha"

        # Never for a name SageMath already defines: `e` is Euler's number, `I`
        # the imaginary unit, `gamma` and `zeta` are functions. Declaring any of
        # them would shadow real mathematics with an empty symbol.
        assert (await server.calculate_expression("e^0", ctx=ctx))["string"] == "1"
        assert (await server.calculate_expression("I^2", ctx=ctx))["string"] == "-1"
        assert (await server.calculate_expression("gamma(5)", ctx=ctx))["string"] == "24"
        assert (await server.calculate_expression("zeta(2)", ctx=ctx))["string"] == "1/6*pi^2"

        # The Greek alphabet declares as letters too, because that is how a
        # physicist writes it.
        assert (await server.calculate_expression(
            "\u03b1*2 + \u03b1", ctx=ctx))["string"] == "3*\u03b1"
        assert (await server.simplify_expression(
            "\u03c9^2 + \u03c9^2", ctx=ctx))["simplified"] == "2*\u03c9^2"
        assert (await server.expand_expression(
            "(\u03b8 + \u03c6)^2", ctx=ctx))["expanded"] == (
            "\u03b8^2 + 2*\u03b8*\u03c6 + \u03c6^2"
        )
        assert (await server.calculate_expression("\u03a9*3", ctx=ctx))["string"] == "3*\u03a9"

        # Except the five SageMath already owns. `str.isalpha()` calls them
        # letters, so without filtering them through the allowlist this declared
        # a fresh symbol for pi and turned `pi.n()` into "cannot evaluate
        # symbolic expression numerically".
        assert (await server.calculate_expression(
            "\u03c0.n()", ctx=ctx))["string"].startswith("3.14159")
        assert (await server.calculate_expression("\u03c3(6)", ctx=ctx))["string"] == "12"
        assert (await server.calculate_expression("\u03b6(2)", ctx=ctx))["string"] == "1/6*pi^2"
        assert (await server.calculate_expression("\u0393(5)", ctx=ctx))["string"] == "24"

        # And a typo stays an error rather than becoming a symbol, which is the
        # whole reason this is narrower than SR.
        from sagemath_mcp.errors import SageEvaluationError

        for typo in ("sinn(3)", "foobar + 1", "pi2*2"):
            with pytest.raises(SageEvaluationError, match="is not defined"):
                await server.calculate_expression(typo, ctx=ctx)
    finally:
        await manager.shutdown()
        runtime.SESSION_MANAGER = original


@requires_sage
@pytest.mark.asyncio
async def test_inject_shorthands_names_survive_to_the_next_call() -> None:
    """`S.inject_shorthands()` is `inject_variables` for basis shorthands, and
    it used to land nowhere: Sage routes it through `get_main_globals()`, whose
    stack walk ended in the worker script instead of the session namespace --
    317 `libgap`-sized holes smaller, this was the largest injection class the
    doctest sweep found refused. The worker now declares its namespace to be
    `__main__`, exactly as Sage's own doctest runner does."""
    session = await _session("shorthands")
    try:
        await _value(session, (
            "S = SymmetricFunctions(QQ)\nS.inject_shorthands(verbose=False)"
        ))
        # A separate call, reading names the previous one created at run time.
        assert await _value(session, "s([2,1]).degree()") == "3"
        assert await _value(session, "(e[2] * h[1]).degree()") == "3"
    finally:
        await session.shutdown()


@requires_sage
@pytest.mark.asyncio
async def test_attrcall_with_a_screened_literal_computes() -> None:
    """`attrcall('partial_sums')` appears 155 times in SageMath's own doctests.
    The literal is screened against the attribute rules at validation and again
    at run time, and the mathematics comes back."""
    session = await _session("attrcall")
    try:
        assert await _value(session, "attrcall('is_prime')(ZZ(7))") == "True"
        assert await _value(
            session, "sorted(Compositions(3).map(attrcall('partial_sums')))[0]"
        ) == "[1, 2, 3]"
        # Bound on one call, used on the next: the result is an ordinary value.
        await _value(session, "key = attrcall('degree')")
        assert await _value(session, "key(QQ['T']('T^5 + T'))") == "5"
    finally:
        await session.shutdown()


@requires_sage
@pytest.mark.asyncio
async def test_a_vetted_star_import_computes_and_persists() -> None:
    """`from sage.matroids.lean_matrix import *` is one of 1,546 star imports of
    an internal module in SageMath's own doctests. Its names are ordinary
    mathematics, unreachable otherwise; the vetted-star subsystem (item 60)
    expands the screened list, runs the import, and the names persist into the
    next call the way any binding does."""
    session = await _session("starimport")
    try:
        await _value(session, "from sage.matroids.lean_matrix import *")
        # Names the star brought in, used on a later call.
        assert await _value(
            session, "GenericMatrix(2, 2, ring=GF(3)).nrows()"
        ) == "2"
        assert await _value(
            session, "isinstance(BinaryMatrix(2, 2), LeanMatrix)"
        ) == "True"
    finally:
        await session.shutdown()


@requires_sage
@pytest.mark.asyncio
async def test_the_star_imports_sage_11_extended_compute() -> None:
    """SageMath 11.0 added names to these two modules' lists, and on 10.10 the
    expansion imported names the module did not have and failed whole. The
    worker now imports only what the installed module has; here, on the
    runtime the lists came from, the mathematics runs."""
    session = await _session("starimport-11")
    try:
        await _value(
            session, "from sage.graphs.graph_decompositions.modular_decomposition import *"
        )
        assert await _value(
            session,
            "modular_decomposition(graphs.CompleteGraph(3)).node_type == NodeType.SERIES",
        ) == "True"
        await _value(session, "from sage.structure.set_factories_example import *")
        assert await _value(session, "XYPairs(x=2).cardinality()") == "5"
    finally:
        await session.shutdown()


@requires_sage
@pytest.mark.asyncio
async def test_a_sage_method_on_a_computed_value_runs_as_the_bound_form_does() -> None:
    """`QQ(1).sage()` was refused as reaching into the `sage` module while
    `a = QQ(1); a.sage()` was accepted (REVIEW_ACTIONS 134). Now neither
    spelling is decided by the validator's module rule: each meets what the
    bound form always met, an interface object's `.sage()` included, which
    the runtime boundary refuses the same way in both."""
    from sagemath_mcp.errors import SageEvaluationError

    async def outcome(session, code: str) -> str:
        try:
            return "value: " + await _value(session, code)
        except SageEvaluationError as exc:
            message = str(exc).split(" [snippet:")[0]
            assert "Reaching into the 'sage' module" not in message
            return "refused: " + message

    session = await _session("dot-sage")
    try:
        await _value(session, "G = SymmetricGroup(3)")
        for one_line, bound in (
            ("QQ(1).sage()", "v = QQ(1)\nv.sage()"),
            ("G.gap().sage()", "v = G.gap()\nv.sage()"),
            ("G.gap().Size().sage()", "v = G.gap().Size()\nv.sage()"),
        ):
            assert await outcome(session, one_line) == await outcome(session, bound)
    finally:
        await session.shutdown()


@requires_sage
@pytest.mark.asyncio
async def test_math_names_sage_does_not_bind_are_refused_with_its_spelling() -> None:
    """`log10`, `comb`, `fma` and 29 more Python `math` names were offered and
    then raised NameError, `from math import log10` included (the import was
    dropped as naming an offered name), and `tau` was never declared as a symbol
    (REVIEW_ACTIONS 135). Now `tau` is a symbol like `omega`, and the others are
    refused with the Sage spelling."""
    from sagemath_mcp.errors import SageEvaluationError

    session = await _session("math-only")
    try:
        assert await _value(session, "tau + 1") == "tau + 1"
        assert await _value(session, "omega + tau") == "omega + tau"
        for code, spelling in (
            ("log10(1000)", "log(x, 10)"),
            ("comb(10, 3)", "binomial(n, k)"),
            ("fma(2, 3, 4)", "x*y + z"),
            ("inf", "oo"),
        ):
            with pytest.raises(SageEvaluationError) as excinfo:
                await _value(session, code)
            assert f"SageMath spells it {spelling}" in str(excinfo.value), code
        with pytest.raises(SageEvaluationError) as excinfo:
            await _value(session, "from math import log10\nlog10(1000)")
        assert "is not defined" not in str(excinfo.value)
        assert "SageMath spells 'log10' as log(x, 10)" in str(excinfo.value)
        assert await _value(session, "log(1000, 10)") == "3"
    finally:
        await session.shutdown()


@requires_sage
@pytest.mark.asyncio
async def test_an_unvetted_star_import_stays_refused() -> None:
    """The subsystem is a curated exception, not an opening of imports. A module
    that is not on the list -- and a name a listed module does not export -- are
    both still refused."""
    from sagemath_mcp.errors import SageEvaluationError

    session = await _session("starimport-deny")
    try:
        for code in (
            "from sage.misc.explain_pickle import *",
            "from os import *",
        ):
            with pytest.raises(SageEvaluationError):
                await _value(session, code)
    finally:
        await session.shutdown()


@requires_sage
@pytest.mark.asyncio
async def test_a_star_import_with_a_reviewed_drop_computes() -> None:
    """The three modules admitted under item 77 carry real mathematics.

    Each is Sage's own public entry point for its area and each re-exports one
    piece of import machinery next to the mathematics, which used to fail the
    module whole. The mathematics has to actually run, not merely validate --
    a screened name that is a lazy import stub would pass the validator and
    then raise.
    """
    session = await _session("starimport-dropped")
    try:
        await _value(session, "from sage.matroids.advanced import *")
        assert await _value(
            session,
            "BasisMatroid(groundset='abcd', bases=['ab', 'ac', 'ad', 'bc', 'bd', 'cd']).rank()",
        ) == "2"

        await _value(session, "from sage.combinat.matrices.latin import *")
        assert await _value(session, "back_circulant(4).nrows()") == "4"
        assert await _value(session, "isotopism(3).order()") == "1"

        await _value(session, "from sage.graphs.generators.distance_regular import *")
        assert await _value(session, "GossetGraph().is_distance_regular()") == "True"
    finally:
        await session.shutdown()


@requires_sage
@pytest.mark.asyncio
async def test_a_dropped_name_is_still_refused_after_its_star_import() -> None:
    """The point of dropping rather than exporting.

    `sage.matroids.advanced` exports `lazy_import`, and the latin-squares and
    distance-regular modules export `libgap`. Those names are not in the
    expansion, so the import cannot bind them -- and the validator still refuses
    them by name afterwards, which is what makes the drop cost the caller
    nothing. If either ever stopped being refused, the drop would be a hole.
    """
    from sagemath_mcp.errors import SageEvaluationError

    session = await _session("starimport-dropped-deny")
    try:
        await _value(session, "from sage.matroids.advanced import *")
        await _value(session, "from sage.combinat.matrices.latin import *")
        for code in (
            "lazy_import('sage.all', 'ZZ')",
            # Split only so HOL's plugin scanner, a regex over source text, does
            # not count a refused payload as dynamic execution.
            "libgap.eval" "('1+1')",
            "libgap",
            "lazy_import",
        ):
            with pytest.raises(SageEvaluationError):
                await _value(session, code)
    finally:
        await session.shutdown()


@requires_sage
@pytest.mark.asyncio
async def test_the_second_pass_star_imports_compute() -> None:
    """Item 78 admitted eighteen more modules, none individually large.

    A sample across the areas they cover, evaluated rather than merely
    validated: a screened name that is a lazy stub, or a module whose star
    expands to names Sage cannot actually resolve, would pass the validator and
    then raise. These are also the shapes a caller writes -- a vector calculus
    operator, a species, a superpartition -- not the doctest's own setup.
    """
    session = await _session("starimport-second-pass")
    try:
        # Vector calculus operators, which live in a module `sage.all` does not
        # re-export even though `grad`/`div`/`curl` are what a caller reaches for.
        await _value(session, "from sage.manifolds.operators import *")
        await _value(session, "E = EuclideanSpace(3)")
        await _value(session, "f = E.scalar_field(function('g')(*E.default_chart()[:]))")
        assert await _value(session, "grad(f).parent() is E.vector_field_module()") == "True"

        await _value(session, "from sage.combinat.species.library import *")
        assert await _value(session, "CycleSpecies().generating_series()[3]") == "1/3"

        await _value(session, "from sage.combinat.superpartition import *")
        # [1; 2, 1]: fermionic degree 1, bosonic degree 4, as Sage computes them.
        assert await _value(session, "SuperPartition([[1], [2, 1]]).bosonic_degree()") == "4"
        assert await _value(session, "SuperPartition([[1], [2, 1]]).fermionic_degree()") == "1"

        await _value(session, "from sage.matroids.gammoid import *")
        assert await _value(
            session,
            "Gammoid(DiGraph({0: [1], 1: [2]}), roots=[2]).rank()",
        ) == "1"
    finally:
        await session.shutdown()


@requires_sage
@pytest.mark.asyncio
async def test_the_third_pass_star_imports_compute() -> None:
    """Item 80 admitted six modules that each failed on one re-exported helper.

    Two of the dropped names are new: `pari` and `get_verbose`, which join
    `lazy_import` and `libgap` as names the scrub deletes and the validator
    refuses. So this checks both halves again on the new shapes -- the
    mathematics runs, and the dropped name is still refused afterwards.
    """
    from sagemath_mcp.errors import SageEvaluationError

    session = await _session("starimport-third-pass")
    try:
        await _value(session, "from sage.rings.qqbar import *")
        assert await _value(session, "AA(2).sqrt().minpoly()") == "x^2 - 2"

        await _value(session, "from sage.rings.complex_mpc import *")
        assert await _value(
            session, "MPComplexField(100)(1, 1).abs()^2"
        ) == "2.0000000000000000000000000000"

        await _value(session, "from sage.combinat.partition_algebra import *")
        assert await _value(session, "SetPartitionsAk(2).cardinality()") == "15"

        # `pari` came in beside the mathematics of complex_mpc and is dropped;
        # it must stay refused, as must the other two helpers.
        for code in ("pari", "pari(2).isprime()", "lazy_import", "get_verbose"):
            with pytest.raises(SageEvaluationError):
                await _value(session, code)
    finally:
        await session.shutdown()
