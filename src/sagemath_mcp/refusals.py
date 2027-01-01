"""What a refusal says: the messages and the spellings they point to.

A refusal names the rule it broke and, where there is one, the spelling that
works -- the public name for an internal one, the in-process mathematics for
an external interface. None of this decides anything; the validator does.
"""

from __future__ import annotations

from ._artifacts import ALLOWED_CALLER_NAMES


def format_violation(message: str, code: str | None) -> str:
    if not code:
        return message
    snippet = code.strip().splitlines()
    if snippet:
        snippet = snippet[:3]
        joined = " / ".join(line.strip() for line in snippet if line.strip())
        return f"{message} [snippet: {joined}]"
    return message


# What to reach for instead, when an import asks for something this server does
# not offer. A refusal that names the alternative costs the caller nothing; one
# that says only "disabled" costs an exchange, and models do not always recover
# from it -- three physics cases were lost to exactly that.
_IMPORT_ALTERNATIVES: tuple[tuple[str, str], ...] = (
    ("numpy", "SageMath's own arrays: matrix(RDF, ...), vector(RDF, ...), srange"),
    # Before "scipy", which would otherwise answer it with numerical tools that
    # have nothing to do with constants. Gemini lost a call to exactly that in
    # the 0.12.0 release gate (Wien's peak). Sage's `units` has no constants
    # either, and the 2019 SI defining constants are exact, so exact rationals
    # keep the arithmetic exact. The charge is `q_e`, not `e`: `e` is Euler's
    # number, and assigning it would change every later `e` in the session.
    ("scipy.constants", "plain assignments instead: SageMath has no table of "
                        "physical constants, and the 2019 SI ones are exact, so "
                        "h = 662607015/10**42, c = 299792458, "
                        "k_B = 1380649/10**29, q_e = 1602176634/10**28"),
    ("scipy", "numerical_integral, find_root, desolve_odeint, minimize"),
    ("sympy", "SageMath is a superset: var(), integrate(), solve(), simplify()"),
    ("matplotlib", "plot(), plot3d(), list_plot(), parametric_plot()"),
    ("math", "sqrt, exp, log, pi and the rest are already available"),
    ("cmath", "ComplexField, I, and the usual functions are already available"),
    ("random", "random(), randint(), shuffle(), sample(), set_random_seed()"),
    ("fractions", "QQ and Rational are already available"),
    ("decimal", "RealField(precision) is already available"),
    ("statistics", "mean, median, variance, std are already available"),
    # Its functions are vetted by name (item 139); the module object is not.
    ("itertools", "from itertools import product, permutations, combinations, and "
                  "the rest: each function imports by name, the module itself does not"),
    ("operator", "the operators themselves (a + b, a * b, a % n) or a lambda; "
                 "sum(v) and prod(v) fold a list"),
    # Both found by the 2026-09-15 tool-surface measurement: Gemini reached for
    # mpmath in the high-precision physics cases and lost four of them to a
    # refusal that named no alternative.
    ("mpmath", "RealField(prec) and RealBallField(prec) for high precision, "
               "numerical_integral, find_root, and N(expr, digits=...) on an "
               "exact expression"),
    ("functools", "reduce is already available"),
)


# Imports that are NOT dropped, though SageMath offers every name they import,
# because the name means something else here (item 137). A dropped
# `from operator import mod` made `mod(7, 3) + 5` zero, a residue class in
# Z/3Z, and `from itertools import product` handed over Sage's symbolic
# `product` until `itertools` was vetted, so that it imports itertools' own
# (item 139). So the import
# stays in place, the validator refuses it, and the refusal says what the name
# is here and what to write. The rewrite's safety argument is untouched --
# keeping an import can only refuse more -- this is about right answers.
#
# An entry is a name whose Sage object answers the module's usual call
# differently, silently or with an error that misleads. Names whose Sage object
# computes the same thing, exactly where the module would round, stay dropped by
# design: `math.sqrt`, `statistics.mean`, `scipy.special.gamma`. Every
# entry is checked on real Sage by `test_every_false_friend_import_is_refused_
# and_its_spelling_computes`: the module's object is not the namespace's, the
# worker refuses the import, and the spelling computes.
_FALSE_FRIENDS: dict[tuple[str, str], str] = {
    ("operator", "add"): "SageMath's add sums a list: write a + b, or add(v) for a list",
    ("numpy", "add"): "SageMath's add sums a list: write a + b, or add(v) for a list",
    ("gmpy2", "add"): "SageMath's add sums a list: write a + b, or add(v) for a list",
    ("operator", "mul"): "SageMath's mul multiplies a list: write a * b, or prod(v) for a list",
    ("gmpy2", "mul"): "SageMath's mul multiplies a list: write a * b, or prod(v) for a list",
    ("operator", "mod"):
        "SageMath's mod(a, n) is a residue class in Z/nZ, and arithmetic with it "
        "stays modulo n: write a % n for the remainder",
    ("numpy", "mod"):
        "SageMath's mod(a, n) is a residue class in Z/nZ, and arithmetic with it "
        "stays modulo n: write a % n for the remainder",
    ("gmpy2", "mod"):
        "SageMath's mod(a, n) is a residue class in Z/nZ, and arithmetic with it "
        "stays modulo n: write a % n for the remainder",
    ("math", "log2"): "SageMath's log2 is the constant log(2): write log(x, 2)",
    ("numpy", "log2"): "SageMath's log2 is the constant log(2): write log(x, 2)",
    ("gmpy2", "log2"): "SageMath's log2 is the constant log(2): write log(x, 2)",
    ("mpmath", "log2"): "SageMath's log2 is the constant log(2): write log(x, 2)",
    ("random", "seed"):
        "SageMath's seed seeds only inside a with block: call set_random_seed(n)",
    ("statistics", "mode"):
        "SageMath's mode returns a list of every most common value: "
        "max(v, key=v.count) is the first of them, as statistics.mode returns",
    ("numpy", "std"):
        "SageMath's std divides by n - 1; std(v, bias=True) divides by n, as NumPy's does",
    ("numpy", "var"):
        "SageMath's var declares symbolic variables: variance(v, bias=True) is NumPy's var",
    ("numpy", "histogram"):
        "SageMath's histogram draws a plot: TimeSeries(data).histogram(bins) returns "
        "the counts and the bins",
    ("numpy", "random"):
        "SageMath's random is a function giving one float in [0, 1): "
        "[random() for _ in range(n)] gives n, randint(a, b) includes b, and "
        "set_random_seed(n) seeds",
    ("numpy", "diff"):
        "SageMath's diff differentiates: [b - a for a, b in zip(v, v[1:])] is NumPy's diff",
    ("scipy", "integrate"):
        "SageMath's integrate is symbolic integration, not SciPy's module: "
        "numerical_integral(f, a, b) returns the value and an error estimate, and "
        "desolve_odeint solves an ODE numerically",
    ("scipy", "stats"):
        "SageMath's stats is not SciPy's: RealDistribution('gaussian', sigma) has "
        "distribution_function(x) for the density, cum_distribution_function(x) "
        "and cum_distribution_function_inv(p)",
    ("mpmath", "diff"):
        "SageMath's diff differentiates a symbolic expression: diff(x**2, x).subs(x=3) "
        "is the derivative at 3",
    ("mpmath", "limit"):
        "SageMath's limit takes a symbolic expression: limit(sin(x)/x, x=0)",
    ("mpmath", "taylor"):
        "SageMath's taylor takes a symbolic expression: taylor(exp(x), x, 0, 3)",
    ("mpmath", "norm"): "SageMath's norm takes a vector or a matrix: norm(vector([3, 4]))",
    ("numpy.linalg", "solve"):
        "SageMath's solve solves equations for variables: A.solve_right(b) solves A*x == b",
    ("scipy.linalg", "solve"):
        "SageMath's solve solves equations for variables: A.solve_right(b) solves A*x == b",
}

# Modules where every name is refused: they name samplers and distributions,
# and many of those names are SageMath's special functions here -- `from
# numpy.random import beta` then `beta(2, 3)` was 1/12, the Beta function.
_FALSE_FRIEND_MODULES: dict[str, str] = {
    "numpy.random":
        "numpy.random's names draw samples, and here several are SageMath's special "
        "functions (beta(2, 3) is 1/12): use random(), randint(a, b), which includes b, "
        "set_random_seed(n), and RealDistribution('gaussian', sigma).get_random_element()",
    "scipy.stats":
        "scipy.stats' names are distributions, and here they are SageMath's functions "
        "(norm is a vector norm): RealDistribution('gaussian', sigma) has "
        "distribution_function(x) for the density, cum_distribution_function(x) "
        "and cum_distribution_function_inv(p)",
}


def false_friend(module: str | None, name: str) -> str | None:
    """What *name* is in SageMath, when it is not what `from <module> import`
    would bind, and what to write instead; None when the two agree."""
    module = module or ""
    return _FALSE_FRIENDS.get((module, name)) or _FALSE_FRIEND_MODULES.get(module)


# The mathematics behind a name this server does not offer. Every entry is a
# spelling that works, and `test_the_blocked_interfaces_do_not_block_the_
# mathematics` computes each one -- this is writing down what that test knows.
#
# It matters because of who is reading. A refusal that says only "not offered"
# leaves a model to guess, and the guess is usually another spelling of the same
# refused thing; naming the equivalent ends the exchange. ~2,300 of the refusals
# SageMath's own doctests provoke are these names.
_NATIVE_EQUIVALENTS: dict[str, str] = {
    # The external CAS interfaces. Each spawns the real program and hands it a
    # string; Sage computes all of it in-process as well.
    "gap": "SymmetricGroup(5), PermutationGroup([...]) and the group methods",
    "gap3": "the native group methods",
    "libgap": "the group methods usually answer directly: SymmetricGroup(5), "
              "PermutationGroup([...]), and .order(), .gens(), .subgroups()",
    "singular": "ideal(...).groebner_basis(), .primary_decomposition() and the "
                "polynomial ring methods",
    "maxima": "integrate(), limit(), desolve(), factor() and solve() -- all of "
              "which use Maxima in process",
    "gp": "the number theory functions directly: factor(), is_prime(), "
          "qfbclassno via QuadraticField(...).class_number()",
    "pari": "Sage native functions directly, such as factor() and is_prime(); "
            "for a Bessel zero, use find_root(bessel_J(0, x), a, b) with a "
            "bracket around the zero",
    "magma": "Sage's own algebra: PolynomialRing, NumberField, EllipticCurve",
    "mathematica": "Sage's own symbolics: var(), integrate(), solve(), simplify()",
    "maple": "Sage's own symbolics: var(), integrate(), solve(), simplify()",
    "matlab": "matrix(RDF, ...) and the numerical linear algebra methods",
    "octave": "matrix(RDF, ...) and the numerical linear algebra methods",
    "macaulay2": "ideal(...).groebner_basis() and the polynomial ring methods",
    "r": "RealDistribution, mean(), variance(), find_fit() and statistics_summary",
    "fricas": "Sage's own symbolics: var(), integrate(), solve()",
    "giac": "Sage's own symbolics: var(), integrate(), solve()",
    "sage0": "the mathematics directly; there is no second Sage to talk to",
    # String-path attribute access, which is refused as a class.
    # Only the dynamic form still reaches this advice: a screened literal --
    # attrcall('bruhat_le') -- is accepted outright.
    "attrcall": "a literal attribute name, or a lambda: lambda a, b: a.bruhat_le(b)",
    "attrgetter": "a lambda, or the attribute directly",
    "methodcaller": "a lambda: methodcaller('trace') is lambda m: m.trace()",
    "itemgetter": "a lambda: itemgetter(0) is lambda s: s[0]",
    # Session and display plumbing.
    "show": "the value itself -- results come back as text, and the plot tools "
            "return an image",
    "view": "the value itself, or plot() for a picture",
    "pretty_print": "the value itself",
    "html": "the value itself",
    "reset": "the reset_sage_session tool, which restarts the worker cleanly",
    "set_verbose": "nothing -- progress is reported by the streaming tool",
    "load": "the value directly; this server keeps state between calls instead",
    "save": "the value directly; this server keeps state between calls instead",
}


def native_equivalent(name: str) -> str | None:
    return _NATIVE_EQUIVALENTS.get(name)


# Names a model writes that SageMath does not have, and how Sage spells them.
# Distinct from _NATIVE_EQUIVALENTS: nothing here is withheld -- these names do
# not exist in Sage at all (a NameError at the REPL), so the refusal that stops
# them is the deny-by-default "not a name this server offers", and the fix is a
# spelling, not a policy. They come from watching models work: the 2026-09-15
# tool-surface measurement lost `partitions` three times and `bessel_J_zeros`
# twice, each to a refusal that suggested checking for a typo; the rest are the
# SymPy, NumPy and SciPy spellings a model reaches for first, and the Python
# `math` names Sage does not bind (`log10`, `comb`, `fma`): they were offered,
# for the test worker's `from math import *`, and raised NameError (item 135).
#
# Every entry is verified against real Sage by
# `test_every_sage_spelling_hint_computes`: the key must be absent from the
# worker namespace (if a Sage release adds it, the entry must go) and the
# spelling must compute. Names recommended here must be on the allowlist --
# advising a refused spelling would be worse than none.
_SAGE_SPELLINGS: dict[str, str] = {
    "partitions": "Partitions(n).cardinality() or number_of_partitions(n)",
    "npartitions": "number_of_partitions(n)",
    "bessel_J_zeros": "find_root(bessel_J(0, x), a, b) with a bracket [a, b] around the "
                      "zero (the first zero of J_0 lies in [2, 3])",
    "bessel_J_zero": "find_root(bessel_J(0, x), a, b) with a bracket [a, b] around the "
                     "zero (the first zero of J_0 lies in [2, 3])",
    "bessel_zero": "find_root(bessel_J(0, x), a, b) with a bracket [a, b] around the "
                   "zero (the first zero of J_0 lies in [2, 3])",
    "besseljzero": "find_root(bessel_J(0, x), a, b) with a bracket [a, b] around the zero",
    "jn_zeros": "find_root(bessel_J(0, x), a, b) with a bracket [a, b] around the zero",
    "isprime": "is_prime(n)",
    "is_prime_number": "is_prime(n)",
    "nextprime": "next_prime(n)",
    "primerange": "prime_range(a, b)",
    "primefactors": "prime_divisors(n), or factor(n) for the factorisation",
    "factorint": "factor(n)",
    "totient": "euler_phi(n)",
    "divisor_count": "number_of_divisors(n)",
    "gcdex": "xgcd(a, b)",
    "nCr": "binomial(n, k)",
    "bell": "bell_number(n)",
    "stirling": "stirling_number1(n, k) or stirling_number2(n, k)",
    "symbols": "var('a b c')",
    "Symbol": "var('a')",
    "Poly": "PolynomialRing(QQ, 't'), or R.<t> = QQ[]",
    "summation": "sum(f, k, a, b) for a symbolic sum, sum(list) for a finite one",
    "Sum": "sum(f, k, a, b) for a symbolic sum, sum(list) for a finite one",
    "nsolve": "find_root(f, a, b), or solve(f == 0, x) for an exact answer",
    "linspace": "srange(a, b, step), or [a + (b - a)*i/n for i in range(n + 1)]",
    "log10": "log(x, 10)",
    "log1p": "log(1 + x)",
    "expm1": "exp(x) - 1",
    "exp2": "2**x",
    "cbrt": "x**(1/3), or real_nth_root(x, 3) for the real cube root of a negative number",
    "hypot": "sqrt(a**2 + b**2)",
    "comb": "binomial(n, k)",
    "perm": "falling_factorial(n, k)",
    "fabs": "abs(x)",
    "fsum": "sum(list)",
    "radians": "d*pi/180",
    "degrees": "r*180/pi",
    "lgamma": "log_gamma(x)",
    "isclose": "abs(a - b) < tol",
    "isnan": "RR(x).is_NaN()",
    "isinf": "RR(x).is_infinity()",
    "inf": "oo, or -Infinity for minus infinity",
    "nan": "NaN",
    "fma": "x*y + z, which Sage computes exactly",
    "dist": "norm(vector(p) - vector(q))",
    "sumprod": "vector(p).dot_product(vector(q))",
    # A module, not a function: its functions are vetted by name (item 139).
    "itertools": "from itertools import product (each itertools function imports by "
                 "name; the module object does not)",
}


def sage_spelling(name: str) -> str | None:
    return _SAGE_SPELLINGS.get(name)


# A name the caller bound in an earlier call is unknown again once the session's
# namespace is gone. A crash, a timeout and a cancel say so in the call they
# end, but idle culling -- on by default -- tells nobody, and the next call met
# only "is not a name this server offers", which reads as a typo. (A lost
# symbol-shaped name such as `M` meets no refusal at all: evaluate_sage
# declares it as a fresh symbol.)
LOST_VARIABLE_HINT = (
    "If it held a value in an earlier call, the session no longer has it: a "
    "reset, a cancel, a timeout, a crash or a long idle period discards the "
    "session's variables, so assign it again."
)


def import_alternative(module: str) -> str | None:
    """The advice for the first entry naming `module` or a package above it.

    A dotted entry is listed before its package, so the more specific advice
    wins: `scipy.constants` is answered about constants, `scipy.integrate`
    about scipy in general.
    """
    module = module or ""
    for name, advice in _IMPORT_ALTERNATIVES:
        if module == name or module.startswith(name + "."):
            return advice
    return None


def reach_refusal(segments: list[str]) -> str:
    """Why this chain is refused, and what the caller can actually do instead.

    The original message said "name the function directly" for every chain.
    `scripts/analyse_module_reach.py` measured what that advice was worth: of
    the 1,090 corpus examples the rule refuses, 835 reach a leaf offered under
    no spelling at all, so the one instruction given was the one instruction
    that could not be followed. `sage.rings.ideal.Katsura` is mathematics, and
    there was no `Katsura` to name.

    So the message now depends on what the leaf is. A name the server offers
    gets the original advice, which is correct for it. A name it does not gets
    told so plainly -- a caller who cannot act on a refusal should at least not
    be sent looking for something that was never there.
    """
    root = segments[0]
    leaf = segments[-1] if len(segments) > 1 else root
    if leaf in ALLOWED_CALLER_NAMES:
        return (
            f"Reaching into the '{root}' module is not permitted; "
            f"name the function directly: '{leaf}'"
        )
    return (
        f"Reaching into the '{root}' module is not permitted, and '{leaf}' is "
        "not offered under any other spelling either. If it is mathematics this "
        "server should offer, it needs to be added to the allowlist or its "
        "module screened into the permitted star exports"
    )
