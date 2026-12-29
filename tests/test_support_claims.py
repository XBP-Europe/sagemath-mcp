"""`SUPPORT.md` describes what this project does not have. Keep it true.

The Scorecard `Code-Review` check reads 0/10 because one account opens and
merges everything. Saying so in `SUPPORT.md` is the honest alternative to
enabling required reviews, and it is a claim like any other: it can go stale
in the direction that flatters, which is exactly what happened to the corpus
figures and the review-item count (REVIEW_ACTIONS 94 and 97).

The two ways it rots are opposite and both matter. If required reviews are
ever turned on, the note becomes a false confession and should go. If the
note is deleted while nothing changed, the repository stops disclosing
something a reader evaluating it would want.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SUPPORT = (ROOT / "SUPPORT.md").read_text(encoding="utf-8")


def test_the_note_exists_and_names_the_score() -> None:
    prose = " ".join(SUPPORT.split())
    assert "Code-Review 0/10" in prose, (
        "SUPPORT.md no longer states the Scorecard Code-Review score. If "
        "required reviews were enabled, delete this test with the note; if "
        "not, the disclosure belongs there."
    )
    assert "No second person reads a change before it lands" in prose


def test_the_note_does_not_overstate_the_protection() -> None:
    """`main` requires status checks but not reviews, and admin enforcement is
    off. The note has to say the second and third parts, not just the first —
    claiming protection without those qualifiers would read as stronger than
    it is."""
    prose = " ".join(SUPPORT.split())
    assert re.search(r"requires \w+ status checks", prose)
    assert "does not require an approving review" in prose
    assert "administrator enforcement is off" in prose


def test_the_note_cites_the_incident_rather_than_only_the_principle() -> None:
    """A disclosure with no consequence attached reads as boilerplate. The
    0.8.4 release failed twice on an unreviewed change, and the write-up is in
    REVIEW_ACTIONS."""
    prose = " ".join(SUPPORT.split())
    assert "v0.8.4" in prose and "item 98" in prose
    review = (ROOT / "REVIEW_ACTIONS.md").read_text(encoding="utf-8")
    assert re.search(r"^## 98\. ", review, re.MULTILINE), (
        "SUPPORT.md points at REVIEW_ACTIONS item 98, which is not there"
    )


# The ci.yml jobs that run without being required: the unit suite on the
# newest CPython, ahead of any Sage runtime (TESTING.md, "CI").
NOT_REQUIRED_JOBS = {"test-newest"}
NUMBER_WORDS = {
    8: "eight", 9: "nine", 10: "ten", 11: "eleven", 12: "twelve",
    13: "thirteen", 14: "fourteen", 15: "fifteen",
}


def _required_checks() -> list[str]:
    """The check names ci.yml's required jobs report: a matrix job reports one
    per leg, as `name (value)`, and a job reports its `name` or else its id."""
    import yaml

    config = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text("utf-8"))
    checks = []
    for job_id, job in config["jobs"].items():
        if job_id in NOT_REQUIRED_JOBS:
            continue
        name = job.get("name") or job_id
        legs = (job.get("strategy") or {}).get("matrix", {}).get("python-version")
        checks += [f"{name} ({leg})" for leg in legs] if legs else [name]
    return checks


def test_the_claimed_check_count_matches_the_workflows() -> None:
    """A number in prose drifts: this one said nine for weeks after #406 made
    `test (3.14)` the tenth. Branch protection cannot be read without admin
    rights in CI, so the count comes from ci.yml's jobs, less the lane that is
    documented as not required, and SUPPORT.md, TESTING.md and CLAUDE.md must
    all say it."""
    checks = _required_checks()
    word = NUMBER_WORDS[len(checks)]
    prose = " ".join(SUPPORT.split())
    assert f"requires {word} status checks" in prose, (
        f"ci.yml has {len(checks)} required checks ({', '.join(checks)}); "
        "SUPPORT.md gives another count"
    )
    testing = " ".join((ROOT / "TESTING.md").read_text("utf-8").split())
    listed = re.search(
        rf"{word.capitalize()} jobs are required by branch protection on `main`: (.*?)\. ",
        testing,
    )
    assert listed, f"TESTING.md does not say {word.capitalize()} jobs are required"
    assert sorted(re.findall(r"`([^`]+)`", listed.group(1))) == sorted(checks)
    claude = " ".join((ROOT / "CLAUDE.md").read_text("utf-8").split())
    assert f"All {word} are required on `main`" in claude
