"""Workflow actions must be pinned to a commit, not to a tag.

A tag is mutable. `uses: some/action@v1` runs whatever that tag points at
today, so a compromised or simply retagged action executes in a job that holds
this repository's secrets and can push to GHCR and PyPI. Every workflow here
already pins by SHA; nothing checked that the next one would.

This is also what the OpenSSF Scorecard's Pinned-Dependencies check looks
for, but the reason to keep it is the release pipeline: `release.yml` is code
that publishes, and the trust placed in an action there is the trust placed in
everything it publishes.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))

_USES = re.compile(r"uses:\s*(?P<action>[^\s@]+)@(?P<ref>\S+)")
_SHA = re.compile(r"^[0-9a-f]{40}$")


def test_there_are_workflows_to_check() -> None:
    """A glob that matches nothing passes every test below."""
    assert WORKFLOWS, "no workflows found; this file would pass vacuously"


@pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda p: p.name)
def test_every_action_is_pinned_to_a_commit(workflow: Path) -> None:
    unpinned: list[str] = []
    for number, line in enumerate(workflow.read_text(encoding="utf-8").splitlines(), 1):
        match = _USES.search(line)
        if not match:
            continue
        action, ref = match["action"], match["ref"]
        if action.startswith("./"):
            continue  # a local composite action is this repository's own code
        if not _SHA.match(ref):
            unpinned.append(f"line {number}: {action}@{ref}")
    assert not unpinned, (
        f"{workflow.name} uses a mutable ref. Pin the commit and keep the "
        "version in a trailing comment:\n  " + "\n  ".join(unpinned)
    )


@pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda p: p.name)
def test_every_pin_records_the_version_it_came_from(workflow: Path) -> None:
    """A bare forty-character hash is unreviewable. The trailing `# vX.Y.Z` is
    what lets a reader tell an upgrade from a substitution, and it is what
    Dependabot rewrites when it bumps one."""
    missing: list[str] = []
    for number, line in enumerate(workflow.read_text(encoding="utf-8").splitlines(), 1):
        match = _USES.search(line)
        if not match or match["action"].startswith("./"):
            continue
        if _SHA.match(match["ref"]) and not re.search(r"#\s*v?\d", line):
            missing.append(f"line {number}: {match['action']}")
    assert not missing, (
        f"{workflow.name} pins a commit with no version comment:\n  " + "\n  ".join(missing)
    )


def test_every_job_that_runs_a_repository_script_checks_the_repository_out() -> None:
    """A job that calls `scripts/…` or `make` needs a working tree.

    `docker-passagemath-manifest` assembles an index from images another job
    already pushed, so it needs no source to *build* — and the tag guard added
    in #130 put a `python3 scripts/check_image_tags.py` in it anyway. There
    was no checkout, the script was not there, the job exited 2, and
    `publish`, `github-release` and `mcp-registry` were skipped behind it.
    v0.8.4 reached GHCR and never reached PyPI (REVIEW_ACTIONS 98).

    Nothing caught it because the guard reads as configuration rather than as
    code, and a job that needs no source to build does not obviously need a
    checkout.
    """
    import yaml

    uses_tree = re.compile(r"\b(?:python3?\s+)?scripts/[\w./-]+|^\s*make\s+[a-z]", re.MULTILINE)
    offenders: list[str] = []
    for workflow in WORKFLOWS:
        config = yaml.safe_load(workflow.read_text(encoding="utf-8"))
        for job_name, job in (config.get("jobs") or {}).items():
            steps = job.get("steps") or []
            checks_out = any("actions/checkout" in str(step.get("uses", "")) for step in steps)
            if checks_out:
                continue
            for step in steps:
                run = step.get("run") or ""
                if uses_tree.search(run):
                    offenders.append(
                        f"{workflow.name}:{job_name} runs a repository command "
                        "with no checkout"
                    )
                    break
    assert not offenders, "\n  ".join(["", *offenders])


def test_every_setup_uv_step_installs_the_pinned_uv() -> None:
    """uv's own output is part of what CI checks, so its version is pinned.

    `test_the_export_matches_the_lockfile` compares a fresh `uv export` with
    the committed requirements-passagemath.txt, and uv 0.13.5 wrote one marker
    differently from 0.13.1. With setup-uv installing the latest uv, main went
    red the day that release shipped, with no change here. Every step reads
    the version from `.tool-versions`; a step without `version-file` silently
    gets the latest again. (A missing file or one with no `uv` line fails the
    step outright -- "Could not determine uv version from file" -- so the
    file check below names the cause before CI does.)
    """
    import yaml

    pins = re.findall(
        r"(?m)^uv\s+(\S+)\s*(?:#.*)?$", (ROOT / ".tool-versions").read_text(encoding="utf-8")
    )
    assert len(pins) == 1 and re.fullmatch(r"\d+\.\d+\.\d+", pins[0]), (
        f".tool-versions must pin one exact uv version, found {pins}"
    )
    steps = 0
    offenders: list[str] = []
    for workflow in WORKFLOWS:
        config = yaml.safe_load(workflow.read_text(encoding="utf-8"))
        for job_name, job in (config.get("jobs") or {}).items():
            for step in job.get("steps") or []:
                if not str(step.get("uses", "")).startswith("astral-sh/setup-uv@"):
                    continue
                steps += 1
                options = step.get("with") or {}
                if options.get("version-file") != ".tool-versions" or "version" in options:
                    offenders.append(f"{workflow.name}:{job_name}")
    assert steps, "no setup-uv step found; this test would pass vacuously"
    assert not offenders, (
        "these setup-uv steps do not read `version-file: .tool-versions`:\n  "
        + "\n  ".join(offenders)
    )


def test_no_workflow_downloads_whatever_was_released_last() -> None:
    """`releases/latest/download` runs a binary nobody chose or checked.

    release.yml fetched mcp-publisher that way until 2026-12-29 and ran it with
    the registry's OIDC login; it is pinned to a version and a SHA-256 now.
    """
    for workflow in WORKFLOWS:
        text = workflow.read_text(encoding="utf-8")
        assert "/releases/latest/download/" not in text, workflow.name
