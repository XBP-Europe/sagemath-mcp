# Agent Playbook

## Environment & Setup
- `uv pip install -e .[dev]` primes the venv with runtime+dev extras; inside the Sage container use `sage -python -m pip ...` (what the image and `make sage-deps` do).
- `make sage-container` (script: `scripts/setup_sage_container.sh`) starts the development Sage container the integration tests run in; it is not a runtime deployment.
- Keep `TODO.md` in sync with outstanding initiatives; the unchecked items at the bottom reflect the current priority queue.
- `docker-compose.yml` spins up the Sage-backed MCP server locally; the Helm chart under `charts/sagemath-mcp` mirrors the deployment knobs for Kubernetes and enforces the non-root `sage` user (UID/GID 1001 on SageMath 11.0).
- Release workflow publishes signed images to `ghcr.io/xbp-europe/sagemath-mcp`; verify with Cosign if you consume the container directly.
- Configure Git hooks after cloning: `git config core.hooksPath .githooks` (pre-push runs `uv run ruff check`).
- Use `scripts/run_ci_simulation.sh` to approximate `.github/workflows/ci.yml` locally (requires Docker and uv, and lints the chart with the Helm installed, if any; it uses whichever Docker Compose is installed and says so, rather than skipping the smoke test when only v2 is present).
- Every workflow installs the uv pinned in `.tool-versions`, and a test fails on a `setup-uv` step that does not read it. Dependabot cannot move the pin: change it by hand, re-run `make passagemath-lock` with the new uv, and commit both together.
- The checks branch protection requires on `main` are listed in `TESTING.md` (CI). Renaming or adding a required job means changing branch protection too, and the count stated in `TESTING.md`, `SUPPORT.md` and `CLAUDE.md`.

## Fast Commands
- `make lint` → `uv run ruff check` (Bandit rules `S` apply to `src/`)
- `make typecheck` → `uv run mypy` over `src/sagemath_mcp`; CI's lint job runs it
- `make test` → pure-Python pytest suite (`uv run pytest`)
- `make integration-test` → runs pytest inside the Sage container and captures logs (`integration.log`, `integration-artifacts.tar.gz`)
- `make build` → `uv run python scripts/build_release.py` (sdist/wheel; respects prerequisite guardrails)
- `make all` → convenience alias (`make test` + `make integration-test`); keep targets separate when adding CI steps.
- `make allowlist` → regenerates `src/sagemath_mcp/allowlist.py` from the installed Sage. Two steps on purpose: the generator imports the module it writes, so a single redirect truncates its own input. **Review every added name** before committing.
- `make cli-extended` → drives the real Claude/Gemini/Codex CLIs and asserts from the proxy wire log that a tool was called. Costs model credits. `cli-nightly.yml` is scheduled but has no API-key secrets, so it skips every CLI; run this by hand before a release. For opt-in traces, recovery counts and sanitized exports, see `TESTING.md`; raw traces may contain sensitive data.

## Where Code Goes
- A new tool belongs in the matching `src/sagemath_mcp/tools/` module (`core`, `calculus`,
  `algebra`, `discrete`, `stats`, `plotting`, `session`, `diagnostics`, `verify`; `prompts`
  holds the 3 MCP prompts and `hints` the tool annotations) and must be listed in
  `tools/__init__.py` -- a module missing from that list registers nothing.
- Decorate against `mcp` imported from `..app`. Never use FastMCP's `mount`/`import_server`
  to compose them: it prefixes tool names, renaming every tool a client has configured.
- Resolve workers through `runtime.resolve_session(...)`, never a module-level import of
  `SESSION_MANAGER`, which binds the manager that existed at import time.
- Any caller string interpolated into generated code must pass `encode_literal`,
  `validated_expression` or `validated_identifier`. Generated code runs under
  `trusted_policy()`, which permits `sage_eval`, so an ungated string is arbitrary
  execution -- there is a test that fails if one appears.
- Adding a tool changes the MCP contract, so refresh the snapshot deliberately:
  `python -m tests.test_tool_inventory --write`. A tool must also be mentioned in
  `USAGE.md` and `README.md`; a test enforces that, because the usage table
  silently drifted by four tools once.
- **Caller code is deny-by-default.** A name works only if `allowlist.py` offers
  it or the caller's own code bound it. If you make a Sage name reachable, or
  bump the Sage version, run `make allowlist` and read the diff: each added name
  is a name every caller can now use. Anything that compiles, spawns, writes or
  fetches belongs in `DANGEROUS_BARE_NAMES` in `scrub_catalog.py` instead.

## Testing Expectations
- Add new tests under `tests/`, mirroring the module under `src/`; mark async cases with `@pytest.mark.asyncio`.
- Exercise both `make test` and `make integration-test` before landing changes; the latter requires the Sage container.
- Cover MCP helper tools in `tests/tools/test_<domain>.py` (`diagnostics`, `verify` and `prompts` in `tests/test_diagnostics.py`, `test_verify.py` and `test_prompts.py`; server-level behaviour in `tests/test_server.py`) and the code-building helpers (`evaluate_structured`, the prelude, the validation gates) in `tests/test_codegen.py`; use `tests/test_use_cases.py` for Sage-manual scenarios.
- CI enforces `--cov-fail-under=100`, so a new branch needs a test that reaches it.
- Security work has a counterweight: every test in `tests/test_security_bypass.py`
  asserts something is **blocked**, so a policy that refused everything would
  pass all of them. `tests/test_math_coverage.py` asserts mathematics still
  works -- binding forms, truths Sage evaluates, equivalent spellings, preparser
  behaviour. Tightening the policy without running it is how you ship a server
  that is secure and useless.
- When introducing monitoring/security changes, ensure corresponding metrics assertions or timeout/cancellation cases land in integration tests.

## Documentation & Release Hygiene
- Update `README.md`, `USAGE.md`, and the monitoring docs whenever you touch CLI flags, security toggles, or observability outputs.
- Surface new automation (e.g., build pipeline steps, artifact locations) in `AGENTS.md` and `TODO.md` so follow-on work is visible.
- Keep distribution guidance current (`INSTALLATION.md`, `DISTRIBUTION.md`) and maintain cross-platform notes (Windows/macOS).
- Kick off the **Bump Version** workflow ahead of a release: it bumps every versioned file and pushes `release/vX.Y.Z`. Open the pull request yourself, from the link in the run summary; the workflow cannot. Push the `vX.Y.Z` tag yourself once that merges.
- If the tag goes out on a later day than the bump, re-date the CHANGELOG entry **and** `CITATION.cff`'s `date-released` before merging; `test_the_citation_date_is_the_changelog_date` fails when they differ.
- After the release workflow finishes: re-run the commands in `SECURITY.md` ("Verifying a release") against the new version and restate the date there, move `packaging/conda/recipe.yaml` to the new PyPI sdist and its SHA-256, and run `server.json`'s `uvx` launcher from PyPI in the bare uv image the `clean install` job uses. The conda-forge feedstock follows through the autotick bot; `SUPPORT.md` names the conda-forge version last verified end to end.

## Extra Tips
- Use `interrupt_sage_session` to stop a long Sage computation: it keeps the session's variables, where `cancel_sage_session` restarts the worker and discards them.
- Keep comments concise; explain non-obvious security or monitoring decisions inline.
- Capture and attach integration artifacts/logs when debugging or updating CI.
- Containerized workflows expect writable volumes for UID/GID 1001 (the `sage` user in SageMath 11.0); adjust permissions when mounting host paths.
