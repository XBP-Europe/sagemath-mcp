"""The security floors must reach every Sage environment this project ships or tests.

The monolithic image runs on Sage's own Python, so packages the base image
ships (Pillow, certifi) are whatever the base was built with; uv.lock never
touches them. `sage-security-floors.txt` raises them when a fix lands before a
new base does. That only works while three places agree: the release
Dockerfile installs the file, `make sage-deps` installs it for the integration
suite (otherwise CI tests a Sage the image no longer ships), and uv.lock --
which the passagemath runtime installs from -- is not below any floor, except
for a package listed in `HELD_BELOW_A_FLOOR` with what holds it there.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

from packaging.requirements import Requirement
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[1]
FLOORS = ROOT / "sage-security-floors.txt"


def _floors() -> list[Requirement]:
    lines = FLOORS.read_text(encoding="utf-8").splitlines()
    return [Requirement(line) for line in lines if line.strip() and not line.startswith("#")]


def test_every_floor_is_a_lower_bound() -> None:
    """A floor that pinned or capped would block the next security fix."""
    floors = _floors()
    assert floors, "sage-security-floors.txt lists nothing"
    for req in floors:
        (spec,) = req.specifier
        assert spec.operator == ">=", f"{req} is not a plain lower bound"


def test_the_release_image_installs_the_floors() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    copy = re.search(r"^COPY (.*) \./$", dockerfile, re.MULTILINE)
    assert copy and FLOORS.name in copy.group(1).split()
    assert f"sage -python -m pip install --no-cache-dir -r {FLOORS.name}" in dockerfile


def test_the_integration_environment_installs_the_floors() -> None:
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    recipe = makefile.split("\nsage-deps:", 1)[1].split("\n\n", 1)[0]
    assert f"-r {FLOORS.name}" in recipe


#: Floors the lock cannot reach because another dependency caps the package,
#: each with the cap and an entry in TODO.md. An entry must still be below its
#: floor: once the lock can move, the exemption fails and has to go.
HELD_BELOW_A_FLOOR = {
    # passagemath requires sphinx<9, Sphinx 8 allows docutils <0.22, and only
    # Sphinx 9.2 (Python 3.13+) takes 0.23. Only the `[passagemath]` extra
    # installs it; the monolithic image gets the floor.
    "docutils": "sphinx<9",
}


def test_the_lock_is_not_below_any_floor() -> None:
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    locked = {p["name"]: Version(p["version"]) for p in lock["package"] if "version" in p}
    todo = (ROOT / "TODO.md").read_text(encoding="utf-8")
    for req in _floors():
        if req.name in HELD_BELOW_A_FLOOR:
            assert locked[req.name] not in req.specifier, (
                f"uv.lock reached {req}: drop {req.name} from HELD_BELOW_A_FLOOR and TODO.md"
            )
            assert f"**{req.name} " in todo and HELD_BELOW_A_FLOOR[req.name] in todo
        elif req.name in locked:
            assert locked[req.name] in req.specifier, (
                f"uv.lock has {req.name} {locked[req.name]}, below the floor {req}"
            )


def test_the_floors_themselves_are_audited() -> None:
    """A floor below an advisory fix is a known-vulnerable minimum.

    pip-audit covered the lock and never this file, so on 2026-11-08 three
    floors (mistune 3.3.0, setuptools 83.0.0, virtualenv 21.14.9) sat below
    fixes nobody had noticed. `make audit-floors` pins each floor to its exact
    version and audits it against OSV, whose data caught an advisory the
    default PyPI source missed. It has to run in both places: CI blocks a
    merge, and the weekly audit finds an advisory published after one.
    """
    import yaml

    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    recipe = makefile.split("\naudit-floors:", 1)[1].split("\n\n", 1)[0]
    assert "--vulnerability-service osv" in recipe
    assert FLOORS.name in recipe

    def runs(workflow: str, job: str) -> str:
        config = yaml.safe_load((ROOT / ".github" / "workflows" / workflow).read_text("utf-8"))
        return "\n".join(str(step.get("run", "")) for step in config["jobs"][job]["steps"])

    assert "make audit-floors" in runs("ci.yml", "security")
    assert "make -s audit-floors" in runs("audit.yml", "audit")


def _ignored_advisories(makefile: str) -> list[str]:
    """Every advisory AUDIT_FLOORS_IGNORED names, whichever way it is assigned
    (`:=`, `=`, `+=`, lines continued with a backslash); none is fine."""
    import re

    joined = re.sub(r"\\\n", " ", makefile)
    names: list[str] = []
    for value in re.findall(r"^AUDIT_FLOORS_IGNORED\s*[:+]?=(.*)$", joined, re.M):
        names += value.split()
    return names


def _explained_beside_a_floor(advisory: str, floors: str) -> bool:
    """Is *advisory* named, as a whole token, in the comment block directly
    above one of the floors?"""
    import re

    token = re.compile(rf"(?<![\w-]){re.escape(advisory)}(?![\w-])")
    block: list[str] = []
    for line in floors.splitlines():
        if line.startswith("#"):
            block.append(line)
            continue
        if line.strip() and token.search("\n".join(block)):
            return True
        block = []
    return False


def test_an_ignored_advisory_is_explained_beside_its_floor() -> None:
    """`make audit-floors` may ignore an advisory against a floor that no
    release fixes yet (Pillow's CVE-2026-137940, 2026-12-22, which made the
    pillow floor itself vulnerable and the required security check red on
    every pull request). Each one is named in AUDIT_FLOORS_IGNORED and must be
    explained in the comment block above its floor, so none is ignored
    silently (review of #396)."""
    import re

    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    recipe = makefile.split("\naudit-floors:", 1)[1].split("\n\n", 1)[0]
    assert "--ignore-vuln $(advisory)" in recipe and "$(AUDIT_FLOORS_IGNORED)" in recipe
    floors = FLOORS.read_text(encoding="utf-8")
    for advisory in _ignored_advisories(makefile):
        assert re.fullmatch(r"(CVE-\d{4}-\d+|GHSA(-[0-9a-z]{4}){3}|PYSEC-\d{4}-\d+)", advisory)
        assert _explained_beside_a_floor(advisory, floors), (
            f"{advisory} is ignored but not explained above a floor in {FLOORS.name}")


def test_the_ignore_list_is_read_whichever_way_it_is_written() -> None:
    assert _ignored_advisories("AUDIT_FLOORS_IGNORED :=\n") == []
    assert _ignored_advisories("X := 1\n") == []
    assert _ignored_advisories(
        "AUDIT_FLOORS_IGNORED := CVE-2026-1 \\\n    GHSA-aaaa-bbbb-cccc\n"
        "AUDIT_FLOORS_IGNORED += PYSEC-2026-3\n"
    ) == ["CVE-2026-1", "GHSA-aaaa-bbbb-cccc", "PYSEC-2026-3"]
    floors = "# CVE-2026-137940: why\npillow>=13.0.0\n\n# GHSA-x\n"
    assert _explained_beside_a_floor("CVE-2026-137940", floors)
    assert not _explained_beside_a_floor("CVE-2026-13794", floors)  # a whole token only
    assert not _explained_beside_a_floor("GHSA-x", floors)  # above no floor


def test_every_floor_pins_cleanly_for_the_audit() -> None:
    """`make audit-floors` turns `name>=v` into `name==v` with one sed
    expression; a floor with extras, a marker or a second clause would reach
    pip-audit unpinned or not at all, and be audited at no version."""
    lines = FLOORS.read_text(encoding="utf-8").splitlines()
    for line in lines:
        if line.strip() and not line.startswith("#"):
            assert re.fullmatch(r"[A-Za-z0-9_.-]+>=[0-9][0-9A-Za-z.]*", line), line


def test_dependabot_leaves_the_floors_alone() -> None:
    """Floors move with advisories, not releases: #283 lifted six to the
    newest release (soupsieve across a major) and missed the one below a
    fix. The audit above watches them instead."""
    import yaml

    config = yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8"))
    excluded = {
        path
        for update in config["updates"]
        if update["package-ecosystem"] in {"uv", "pip"}
        for path in update.get("exclude-paths", [])
    }
    assert FLOORS.name in excluded


def test_the_passagemath_image_ships_without_pip() -> None:
    """Nothing installs at runtime, so pip in the shipped image is only exposure.

    0.9.6's passagemath image carried pip 25.0.1 twice -- seeded into the venv
    by `python -m venv` and in the base image's own Python -- with a dozen
    advisories between them, and neither copy was ever run.
    """
    dockerfile = (ROOT / "Dockerfile.passagemath").read_text(encoding="utf-8")
    builder, runtime = dockerfile.split("# --- runtime stage", 1)
    assert "/opt/venv/bin/python -m pip uninstall --yes pip" in builder
    assert "RUN python -m pip uninstall --yes pip" in runtime

