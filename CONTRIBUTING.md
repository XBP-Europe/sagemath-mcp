# Contributing to SageMath MCP

Thank you for your interest in improving the SageMath MCP server! This guide explains how to get started, the coding standards we follow, and how to submit changes.

## Getting Started

1. **Fork & Clone**
   ```bash
   git clone https://github.com/<your-user>/sagemath-mcp.git
   cd sagemath-mcp
   ```
2. **Create a virtual environment and install dependencies**
   ```bash
   uv pip install -e .[dev]
   ```
   Configure Git hooks so lint runs before every push:
   ```bash
   git config core.hooksPath .githooks
   ```
3. **Optional** – start the Sage container for integration tests:
   ```bash
   make sage-container
   ```

## Development Workflow

- Create a feature branch (`git checkout -b feature/my-change`) from `main` (the default branch).
- Open pull requests against `main` and rebase onto the latest `origin/main` before submission.
- Run `make lint`, `make typecheck` and `make test` before submitting changes.
- For Sage-backed tests, run `make integration-test` (requires the Docker container).
- Follow the project’s [Agent Playbook](AGENTS.md) and [Testing Guide](TESTING.md) for tips on helper scripts and CI requirements.

## What CI enforces

These are the checks that fail a pull request. None of them are obvious from the
code, so they are listed here rather than discovered.

- **100% coverage, statements and branches.** `--cov-fail-under=100` runs in the
  unit job. A new branch needs a test that reaches it; if a branch is genuinely
  unreachable, delete it rather than exempt it — that is how most of them were
  resolved.
- **Lint and type check.** `uv run ruff check` includes Ruff's Bandit rules
  (`S`) for `src/`; a finding there is fixed, or suppressed on its line with
  `# noqa: S...` and the reason. `make typecheck` runs mypy over
  `src/sagemath_mcp` and fails the lint job on any error -- the package ships
  `py.typed`, so its annotations are a promise to importers.
- **The tool inventory is snapshotted.** Adding, renaming or re-describing a tool
  changes the MCP contract and fails `tests/test_tool_inventory.py`. Regenerate
  deliberately: `python -m tests.test_tool_inventory --write`, and expect the diff
  to be reviewed. Descriptions count — they are what makes a model choose a
  specialised tool over `evaluate_sage`.
- **Every version must agree**, including `uv.lock`. `scripts/bump_version.py`
  updates them together; `uv lock --check` runs in CI.
- **Caller strings may not reach generated code ungated.** Generated snippets run
  under a policy that permits `sage_eval`, so a parameter interpolated without
  `encode_literal`, `validated_expression` or `validated_identifier` is
  arbitrary execution. A structural test fails if one appears.
- **README claims are tested.** The security table, the badge versions, the
  coverage number and the doctest-acceptance figure are all checked against the
  code, the workflows and `doctest-corpus-stats.md`; every workflow status badge
  must name a workflow that runs on `main`. When the corpus sweep moves the
  acceptance figure, update the badge with it.
- **Documented examples must be exercised.** Anything quoted in a `Field(...)`
  description has to appear in a test — that rule exists because a documented
  spelling once shipped broken.
- **The allowlist must match the installed Sage.** `allowlist.py` is generated,
  and an integration test plus a weekly job fail when it and the running Sage
  disagree in either direction: names Sage offers that callers cannot reach, or
  names listed that no longer exist.
- **Every tool must be documented.** A tool absent from `USAGE.md` and
  `README.md` fails `tests/test_tool_inventory.py`. The usage table drifted by
  four tools once, including the one the same page recommends in prose.
- **A dependency bump has two steps.** Dependabot updates `pyproject.toml`
  and `uv.lock` through the `uv` ecosystem. `requirements-passagemath.txt` is
  a *generated export* of that lock, installed by `Dockerfile.passagemath`
  with `--require-hashes`, and it does not update itself: run
  `make passagemath-lock` and commit the result.
  `tests/test_passagemath_lock.py` fails until you do, and names the command.
  Export with the uv version in `.tool-versions`, which is the one CI runs:
  another version can word an environment marker differently, and the test
  then fails in CI on a file that matched locally.
  It is committed rather than generated at build time on purpose — a reviewer
  can read the exact pinned set in the diff.

  **This applies to Dependabot's PRs too**, and they cannot do it themselves:
  Dependabot regenerates the export without the project's flags, so its
  version never matches. Expect a Dependabot Python PR to be red on that one
  test until someone runs the command on its branch. You do not need a
  checkout: run the **Regenerate the passagemath export** workflow from the
  Actions tab and give it the PR's branch name. If the PR is otherwise
  unwanted, #153 is the pattern for doing the whole bump by hand instead.
- **Security fixes for Sage's own packages go in `sage-security-floors.txt`.**
  The monolithic image runs on the Python environment of the
  `sagemath/sagemath` base, so a package it ships (Pillow, certifi) keeps the
  base image's version whatever `uv.lock` says. When an advisory lands before a
  new base image does, add a `>=` floor there with the advisory beside it. The
  release Dockerfile and `make sage-deps` both install the file, so the
  integration suite runs on what the image ships, and
  `tests/test_sage_security_floors.py` fails if either stops installing it or
  if `uv.lock` (the passagemath runtime) falls below a floor. A package the
  lock cannot raise goes in that test's `HELD_BELOW_A_FLOOR` with what holds
  it, and in `TODO.md`; the test then fails once it is no longer held. Use the
  lowest version that clears every open advisory, not the newest release, and
  check it with `make audit-floors`: it audits each floor at its exact version
  against OSV, and CI and the weekly audit run it too. Dependabot is kept out
  of this file because it lifts every floor to the newest release. Remove a
  floor once the base image catches up.
- **Actions are pinned to a commit, with the version in a comment.** A tag is
  mutable, and a job here holds the secrets that publish to PyPI and GHCR.
  `tests/test_workflow_pins.py` fails on a mutable ref, and on a bare hash
  with no `# vX.Y` beside it — the comment is what lets a reader tell an
  upgrade from a substitution.
- **Every setting must be documented.** `tests/test_docs_settings.py` fails
  when an environment variable the code reads has no row in `USAGE.md`, and
  when a row describes one nothing reads. Ten were undocumented until
  2026-09-21, four of them security toggles.
- **Prose figures must match the sweep.** The corpus acceptance numbers quoted
  in `README.md`, `ROADMAP.md` and `TESTING.md` are checked against
  `doctest-corpus-stats.md`; they had drifted two releases before anything
  noticed.
- **A dangerous-module entry must remove something.** Listing a module in
  `DANGEROUS_SAGE_MODULES` that defines none of its own names protects nothing
  while looking like protection; an integration test rejects that.

## Review

Pull requests touching `src/`, `tests/`, `scripts/` or the workflows get an
automated review from Claude (`.github/workflows/claude-review.yml`), posted
as PR comments. It reads `CLAUDE.md` first and is pointed at the four failure
modes this repository actually has — a permissive error path, an enumerated
list where deny-by-default belongs, a test that cannot fail, and a comment
that the code does not support. Each of those is in `REVIEW_ACTIONS.md`
because it happened.

It is advisory. It does not approve, it does not block a merge, and it is not
a substitute for a human reading a security change — the OpenSSF Scorecard's
Code-Review check counts approving reviews and will stay at zero until one
happens. The job skips when no `ANTHROPIC_API_KEY` is configured, and skips on
pull requests from forks because `pull_request` does not hand secrets to
them; that gap is deliberate, since closing it with `pull_request_target`
would run this repository's secrets against a contributor's branch.

## Writing a security fix

The project has had several sandbox bypasses. The discipline that catches them:

1. **Reproduce first**, against real SageMath rather than the pure-Python shim —
   Sage installs its own signal handling, namespace and preparser, and several
   findings existed only there.
2. **Write the regression test and watch it fail** on the unfixed code. A test
   that passes before the fix is testing nothing, and that has happened here.
3. **Fix, then re-run the whole integration suite.** Tightening the policy is the
   easiest way to break legitimate mathematics.
4. **Record it in `REVIEW_ACTIONS.md`** with the reproduction and the fix, so the
   next person can see the shape of what has already been tried.

Two things specific to this codebase:

**Caller code is deny-by-default.** A name works only if `allowlist.py` offers it
or the caller's own code bound it, so the usual fix for a newly-found dangerous
name is to stop offering it rather than to add a rule. Regenerate with `make
allowlist` after any change to what the worker namespace contains — including a
Sage version bump — and read the diff, because every added name is a name every
caller can now use.

**Check you have not broken the mathematics.** Every test in
`tests/test_security_bypass.py` asserts something is *blocked*, so a policy that
refused everything would pass all of them. `tests/test_math_coverage.py` is the
other direction: binding forms, truths Sage evaluates, equivalent spellings and
preparser behaviour. Run both.

## Coding Standards

- Python 3.12+ with Ruff enforcing PEP 8 and companion rules; line length ≤100.
- Mirror new modules with tests under `tests/`.
- A new tool goes in the matching `src/sagemath_mcp/tools/` module and must be
  listed in `tools/__init__.py`; a module missing from that list registers nothing.
- Resolve workers through `runtime.resolve_session(...)`, never a module-level
  import of `SESSION_MANAGER`, which binds the manager that existed at import time.
- Use `SageSettings` to expose environment-driven configuration; avoid hard-coded toggles.
- Keep inline comments concise and only for non-obvious logic.

## Commit & PR Guidelines

- Use imperative, descriptive commit messages (e.g., “Add structured monitoring metrics”).
- Reference related issues in the PR description and list the tests you ran.
- Keep PRs focused; large changes should be split across multiple commits/PRs.
- Ensure documentation updates accompany user-facing changes.

## Reporting Bugs & Requesting Features

- Open an issue with clear reproduction steps or desired behavior.
- Include logs, test output, or context about your Sage environment where applicable.

## Releasing

Every tag is archived by Zenodo and gets its own version DOI; the concept DOI [10.5281/zenodo.22939422](https://doi.org/10.5281/zenodo.22939422) always resolves to the newest release, and is the one to cite.

`main` is protected and requires all CI checks, so a release cannot be pushed to it
directly. The flow is:

1. Run the **Bump Version** workflow (`workflow_dispatch`) with the segment to bump. It
   updates every file that carries the version — `pyproject.toml`,
   `src/sagemath_mcp/__init__.py`, `charts/sagemath-mcp/Chart.yaml`,
   `server.json`, `CITATION.cff` (version and release date),
   `packaging/mcpb/manifest.json`, `packaging/mcpb/pyproject.toml`,
   `gemini-extension.json`, `packaging/claude-plugin/.claude-plugin/plugin.json`
   and the install examples in `USAGE.md`, `INSTALLATION.md` and
   `DISTRIBUTION.md` — re-locks `uv.lock`, then pushes `release/vX.Y.Z`. Open
   the pull request yourself from the link in the run's summary: this repository
   does not let GitHub Actions create pull requests, and one opened with the
   workflow's token would start no CI, so its required checks would never run.
   `tests/test_version_consistency.py` fails if any of them disagree. The
   bundle, extension and plugin manifests decide which release a one-click
   install pulls. `SECURITY.md`'s verification commands are restated by hand in
   the same pull request.
2. Merge that pull request once CI passes.
3. Push the tag to publish:

   ```bash
   git tag vX.Y.Z && git push origin vX.Y.Z
   ```

Pushing the tag triggers `release.yml`, which publishes to PyPI (with PEP 740
attestations), pushes a Cosign-signed image to GHCR with SLSA provenance and an SPDX
SBOM attested to its digest, and creates the GitHub release with the SBOMs, the
one-click `.mcpb` bundle and a `sagemath-mcp-<version>.intoto.jsonl` provenance
file attached (`DISTRIBUTION.md` shows how each is verified). **A PyPI version number can never be
reused**, so treat the tag push as the point of no return; if something is wrong the only
remedy is another version.

Record user-visible changes in [CHANGELOG.md](CHANGELOG.md) **before** tagging. Choose the
segment by whether *output* changes: a tool returning a different value than the previous
release is a minor bump even when the new value is the correction of a bug.

The changelog entry is not optional bookkeeping. The release job reads the
`## [VERSION]` section and uses it as the release notes; with no entry it falls back to
generated notes and logs a warning, so the release still ships but says nothing useful.

See [DISTRIBUTION.md](DISTRIBUTION.md) for the packaging details.

## Community Expectations

Participation in this project is governed by our [Code of Conduct](CODE_OF_CONDUCT.md). Please review it before engaging with the community.

## Questions?

Ask in [GitHub Discussions](https://github.com/XBP-Europe/sagemath-mcp/discussions)
(Q&A), or reach the maintainers at 5gxma24v1@mozmail.com.
[SUPPORT.md](SUPPORT.md) says what is supported, how releases are cut and what
response to expect. Security problems go privately, through GitHub's
vulnerability reporting form or by email, per [SECURITY.md](SECURITY.md) --
never in an issue.
