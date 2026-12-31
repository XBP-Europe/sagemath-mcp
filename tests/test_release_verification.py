"""The release's supply-chain claims must be checkable, and the recipe correct.

Three README badges say this project signs and attests what it publishes.
`SECURITY.md` now carries the commands to check that. A verification recipe is
the worst kind of documentation to let rot: a stale `--certificate-identity`
either fails for everyone, or -- if it is loosened to make the failure go away
-- passes for identities that should not be trusted, which is worse than having
no recipe at all.

So the documented signer pattern is applied here to the identity a release
actually produces, and to identities it must reject. And the tags the recipe
tells people to pull are checked against the tag set the workflow is required
to publish, which is the gap v0.8.3 shipped with: the chart told operators to
prefer a release tag, and no bare version tag existed.
"""

from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from check_image_tags import expected_tags  # noqa: E402

SECURITY = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
README = (ROOT / "README.md").read_text(encoding="utf-8")
WORKFLOW = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
IMAGE = "ghcr.io/xbp-europe/sagemath-mcp"

#: The identity GitHub puts in the signing certificate: the signing workflow's
#: path at the ref it ran on. Verified against the live v0.8.3 signature.
RELEASE_IDENTITY = (
    "https://github.com/XBP-Europe/sagemath-mcp/.github/workflows/release.yml@refs/tags/v0.8.3"
)


def _documented_identity_pattern() -> str:
    """The regexp SECURITY.md hands to `cosign verify`, unescaped from Markdown."""
    match = re.search(r"--certificate-identity-regexp='([^']+)'", SECURITY)
    assert match, "SECURITY.md documents no --certificate-identity-regexp"
    # The fenced block escapes backslashes for the shell line continuation it
    # sits on; what cosign receives is the single-backslash form.
    return match.group(1).replace("\\\\", "\\")


def test_the_documented_signer_pattern_matches_a_real_release() -> None:
    assert re.search(_documented_identity_pattern(), RELEASE_IDENTITY)


def test_the_documented_signer_pattern_rejects_what_it_must() -> None:
    """A pattern that matches everything verifies nothing. Each of these is a
    signature someone could genuinely produce through Sigstore."""
    for identity in (
        # Another repository's release workflow.
        "https://github.com/attacker/sagemath-mcp/.github/workflows/release.yml@refs/tags/v9.9.9",
        # This repository, but a workflow that is not the release.
        "https://github.com/XBP-Europe/sagemath-mcp/.github/workflows/ci.yml@refs/heads/main",
        # The release workflow run from a branch rather than a release tag.
        "https://github.com/XBP-Europe/sagemath-mcp/.github/workflows/release.yml@refs/heads/main",
        # A lookalike owner, which an unanchored pattern would accept.
        "https://github.com/evil-XBP-Europe/sagemath-mcp/.github/workflows/release.yml@refs/tags/v1",
    ):
        assert not re.search(_documented_identity_pattern(), identity), identity


def test_the_documented_workflow_path_exists() -> None:
    """The pattern names release.yml; if the file were renamed, every published
    recipe would fail and the rename would look like a compromise."""
    assert (ROOT / ".github" / "workflows" / "release.yml").is_file()
    assert "cosign sign" in WORKFLOW


def test_the_recipe_pulls_tags_the_release_actually_publishes() -> None:
    """v0.8.3's lesson. Every image reference in the recipe must be a tag the
    workflow is required to produce for the current version."""
    published = expected_tags(IMAGE, f"v{VERSION}") | expected_tags(
        IMAGE, f"v{VERSION}", "-passagemath"
    )
    referenced = set(re.findall(rf"{re.escape(IMAGE)}:[\w.\-]+", SECURITY))
    assert referenced, "the verification recipe names no image"
    assert referenced <= published, sorted(referenced - published)


def test_the_workflow_asks_for_the_tags_the_guard_requires() -> None:
    """The guard script states the requirement; every metadata step has to be
    configured to meet it -- both image jobs', and the passagemath builds'
    labels step, whose version label is read from the same tags."""
    import yaml

    config = yaml.safe_load(WORKFLOW)
    metadata = [
        step["with"]["tags"]
        for job in config["jobs"].values()
        for step in (job.get("steps") or [])
        if "docker/metadata-action@" in (step.get("uses") or "")
    ]
    assert len(metadata) == 3, f"{len(metadata)} metadata steps, expected 3"
    for tags in metadata:
        assert "type=semver,pattern={{version}}" in tags, tags
        assert "type=semver,pattern={{major}}.{{minor}}" in tags, tags
    # Invocations, not mentions. This counted occurrences in the file and
    # broke when a comment named the script -- a test that fails because the
    # code around it was explained is measuring the wrong thing.
    invocations = sum(
        1
        for job in config["jobs"].values()
        for step in (job.get("steps") or [])
        if "scripts/check_image_tags.py" in (step.get("run") or "")
    )
    assert invocations == 2, f"the tag guard runs in {invocations} jobs, expected 2"


def test_every_image_is_built_with_the_oci_labels() -> None:
    """The passagemath images were built without labels: `docker inspect` on
    0.18.0-passagemath showed only the MCP name, not the source, revision or
    version the primary image carries. Each candidate build takes its job's
    metadata labels."""
    import yaml

    config = yaml.safe_load(WORKFLOW)
    builds = [
        (name, step, job["steps"])
        for name, job in config["jobs"].items()
        for step in (job.get("steps") or [])
        if "docker/build-push-action@" in (step.get("uses") or "")
    ]
    assert {name for name, _, _ in builds} == {"docker", "docker-passagemath"}, builds
    for name, step, steps in builds:
        assert step["with"].get("labels") == "${{ steps.meta.outputs.labels }}", name
        meta = [s for s in steps if s.get("id") == "meta"]
        assert meta and "docker/metadata-action@" in meta[0]["uses"], name
        assert steps.index(meta[0]) < steps.index(step), name


def test_no_bare_major_tag_is_promised() -> None:
    """A `0` tag would promise stability the version number denies, and moving
    it on a 0.x minor bump would break whoever pinned it."""
    assert f"{IMAGE}:0 " not in SECURITY
    assert "{{major}}}}" not in WORKFLOW


def test_the_signing_badges_link_to_the_recipe() -> None:
    """Both badges pointed at the workflow source, which tells a reader that
    signing happens but not how to check it."""
    for label in ("Signed", "Provenance"):
        match = re.search(rf"!\[{label}\]\([^)]+\)\]\(([^)]+)\)", README)
        assert match, f"no {label} badge in the README"
        assert match.group(1).endswith("SECURITY.md#verifying-a-release"), match.group(1)


def test_the_recipe_warns_that_gh_prints_nothing_when_piped() -> None:
    """`gh attestation verify` exits 0 and prints nothing without a terminal.
    A reader who checks the output instead of the status concludes the opposite
    of the truth, so the recipe has to say so."""
    # Whitespace-collapsed: the sentence wraps, and an earlier version of this
    # assertion failed for that alone. The same wrap made a Helm README check
    # pass vacuously once, which is the worse direction.
    prose = " ".join(SECURITY.lower().split())
    assert "read the exit status, not the output" in prose


def test_the_tag_guard_accepts_a_suffix_that_starts_with_a_dash() -> None:
    """`-passagemath` looks like an option to argparse.

    The workflow passed `--suffix "$SUFFIX"`, and on the passagemath job that
    is `--suffix -passagemath`, which argparse rejects with
    "expected one argument" and exit code 2. It failed the v0.8.4 release a
    second time, behind the missing checkout (REVIEW_ACTIONS 98).

    The fix is the `--suffix=` form, which binds the value whatever it starts
    with. This exercises the parser directly rather than trusting the shell
    quoting to be read correctly by eye.
    """
    import io
    import sys

    from check_image_tags import main

    argv = [
        "--image",
        "ghcr.io/example/app",
        "--ref-name",
        "v1.2.3",
        "--suffix=-passagemath",
    ]
    stdin = sys.stdin
    sys.stdin = io.StringIO(
        "\n".join(
            f"ghcr.io/example/app:{tag}-passagemath"
            for tag in ("v1.2.3", "1.2.3", "1.2", "latest")
        )
    )
    try:
        assert main(argv) == 0
    finally:
        sys.stdin = stdin


def test_the_workflow_binds_the_suffix_with_an_equals_sign() -> None:
    """Both call sites, because only one of them passes a value that starts
    with a dash and the other would look fine forever."""
    assert '--suffix "' not in WORKFLOW, (
        "a space-separated --suffix breaks on the passagemath job, whose value "
        "starts with a dash; use --suffix=\"$SUFFIX\""
    )
    assert WORKFLOW.count('--suffix="${SUFFIX:-}"') == 2
