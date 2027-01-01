"""The runtime artifact dispatch and the committed passagemath artifact set.

`_artifacts.py` chooses the allowlist / star-exports for the installed Sage.
These are pure-Python guards -- no Sage runtime -- over the dispatch logic and
the *shape* of the generated passagemath files. Their agreement with an actual
passagemath install is checked by the passagemath CI lane, the way
`allowlist.py` is checked against monolithic Sage.
"""

from __future__ import annotations

from sagemath_mcp import _artifacts
from sagemath_mcp.allowlist import ALLOWED_CALLER_NAMES as MONOLITHIC_ALLOWLIST


def test_dispatch_matches_the_installed_runtime() -> None:
    """`_artifacts` loads the set for whatever runtime is installed.

    Written to pass under BOTH runtimes so the suite can run under passagemath
    (its CI lane) unchanged: off passagemath the monolithic set is loaded and is
    the same object as `allowlist.ALLOWED_CALLER_NAMES`; under passagemath the
    passagemath set is loaded instead.
    """
    if _artifacts.IS_PASSAGEMATH:
        from sagemath_mcp import allowlist_passagemath

        assert _artifacts.ALLOWED_CALLER_NAMES is allowlist_passagemath.ALLOWED_CALLER_NAMES
    else:
        assert _artifacts.ALLOWED_CALLER_NAMES is MONOLITHIC_ALLOWLIST


def test_is_installed_true_and_false() -> None:
    """Both arms of the probe: a package that is present and one that is not."""
    assert _artifacts._is_installed("pytest") is True
    assert _artifacts._is_installed("a-package-that-is-not-installed-xyzzy") is False


def test_passagemath_allowlist_is_a_frozenset_of_names() -> None:
    from sagemath_mcp import allowlist_passagemath

    names = allowlist_passagemath.ALLOWED_CALLER_NAMES
    assert isinstance(names, frozenset)
    assert len(names) > 1000
    assert all(isinstance(n, str) for n in names)


def test_passagemath_allowlist_excludes_the_denylisted_interfaces() -> None:
    """The interface classes and the passagemath-only startup helper must not be
    offered -- a guard that the file was generated with the denylist in place."""
    from sagemath_mcp import allowlist_passagemath

    names = allowlist_passagemath.ALLOWED_CALLER_NAMES
    for forbidden in (
        "Maxima", "Mathics3", "mathics3", "Mathilda", "mathilda",
        "commence_startup", "inline_plots",
    ):
        assert forbidden not in names, f"{forbidden} leaked into the passagemath allowlist"


def test_passagemath_star_exports_shape() -> None:
    from sagemath_mcp import star_exports_passagemath

    star = star_exports_passagemath.STAR_EXPORTS
    assert isinstance(star, dict)
    assert len(star) == 61
    for module, exported in star.items():
        # A SageMath module, or the one standard-library module vetted by
        # name (item 139).
        assert module.startswith("sage.") or module == "itertools"
        assert isinstance(exported, frozenset)
        assert exported and all(isinstance(n, str) for n in exported)


def test_passagemath_star_export_drops_are_recorded() -> None:
    """Every drop is a name the module exported and the screen refused.

    The drops are runtime-specific -- passagemath's `sage.matroids.advanced`
    re-exports no `lazy_import`, so that module is clean as a whole there and
    absent from this map -- which is why each generated file carries its own.
    """
    from sagemath_mcp import star_exports_passagemath

    drops = star_exports_passagemath.STAR_EXPORT_DROPS
    assert isinstance(drops, dict)
    star = star_exports_passagemath.STAR_EXPORTS
    for module, dropped in drops.items():
        assert module in star, f"{module} records drops but exports nothing"
        assert dropped and all(isinstance(n, str) for n in dropped)
        # A dropped name is dropped, not exported. That is the whole point.
        assert not (dropped & star[module])
