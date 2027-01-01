# Testing Guide

## Overview

The suite has two halves. Unit tests stub the Sage worker and run anywhere; integration
tests evaluate real Sage code and only run where Sage is available.

That split matters, because the stubbed half cannot see the code the server *generates*.
Issue #12 was a tool rejecting the exact input its own documentation advertised, and it
was invisible to unit tests for precisely that reason. The suites below exist to close
that gap.

| File | Needs Sage | Covers |
|------|-----------|--------|
| `test_session.py` | no | Stateful execution, reset/cancel, timeouts, idle culling |
| `test_server.py` | no | Server-level behaviour: the lifespan and cull loop, the progress heartbeat, the `/health` route |
| `tools/test_<domain>.py` | no | Each tool's bindings, validation, error surfacing and progress events; `diagnostics`, `verify` and `prompts` are tested in `test_diagnostics.py`, `test_verify.py` and `test_prompts.py` |
| `test_security.py` | no | AST policy: blocked imports, calls, attributes |
| `test_config.py` | no | Environment overrides and invalid values |
| `test_generated_code_lint.py` | no | Static checks over the Sage code the package generates, and the guard that every caller string reaching a template passes a validation gate |
| `test_codegen.py` | no | The code-building helpers: validation gates (`gates.py`), matrix and integer guards (`numeric.py`), the prelude, result reconstruction (`transport.py`), distribution moments |
| `test_sage_worker.py` | no | Worker protocol (`worker_frames.py`), the streaming stdout buffer, error hints and result formatting (`worker_replies.py`), the copy guard (`copies.py`) and Sage's hardening (`sage_hardening.py`), interrupt and startup-failure paths |
| `test_security_bypass.py` | no | Every sandbox escape found so far, each one a regression test |
| `test_cache_isolation.py` | no | Two clients must not share cached tool responses |
| `test_workspace_handles.py` | no | Portable workspace handles: issuance, resolution independent of the transport session, fail-closed on unknown/revoked handles, and no leakage through listings or the session resource |
| `test_robustness.py` | **partly** | Session/worker robustness: the startup race (no double-launch), the session ceiling, helper-tool evaluations reaching the metrics, and the `/ready` readiness endpoint |
| `test_diagnostics.py` | no | The health probe (`check_sage_health`, reports unhealthy rather than erroring) and the doc lookup (`lookup_sage_doc`, links plus whether a name is offered to caller code) |
| `test_tool_inventory.py` | no | The MCP contract: tool names, schemas and descriptions against a committed snapshot, and that every tool declares its MCP annotations with the destructive/read-only/non-idempotent memberships pinned |
| `test_readme_badges.py` | no | README badge claims against the files that decide them |
| `test_version_consistency.py` | no | Every declared version agrees, and the bump script updates them all |
| `test_math_suite.py` | no | Mathematical results the pure-Python worker can check |
| `test_cli_harness.py` | no | The extended CLI harness's own verdict logic, fed synthetic wire logs |
| `test_security_property.py` | no | Property-based checks over the AST policy, where the hand-written corpus is only as good as what someone thought to try |
| `test_auth.py` | no | The optional HTTP bearer token: constant-time compare, and `/health` and `/ready` staying open |
| `test_warm_pool.py` | no | The pre-warmed spare-worker pool: its ceiling, reclamation, and surviving a cancelled request |
| `test_prompts.py` | no | The MCP prompts, which steer a client toward verified stateful use and must never execute anything |
| `test_artifacts.py` | no | The runtime artifact dispatch, and the committed passagemath allowlist and star-export sets |
| `test_generate_allowlist.py` | no | That the generator classifies rather than accepts, so an unrecognised name stops it instead of being allowlisted |
| `test_mcp_proxy_tool_filter.py` | no | The measurement proxy's tool allowlist really narrows `tools/list` and refuses `tools/call` |
| `test_version_consistency.py`, `test_mcpb_bundle.py`, `test_gemini_extension.py` | no | The one-click install paths: every version location agrees, the bundle's manifest promises hold, and the packer is pinned |
| `test_conda_recipe.py` | no | The conda-forge recipe against `pyproject.toml`: dependencies, Python floor, entry point, maintainer, and the sdist hash against PyPI |
| `test_sdist_roundtrip.py` | no | Builds the sdist, then a wheel **from that sdist**, and looks inside — the path conda-forge and `pip install --no-binary :all:` take, and the one that was broken for every release before 0.8.2 |
| `test_provenance_bundle.py` | no | The release's provenance asset names every artefact it ships, since a glob that matches nothing is not an error |
| `test_passagemath_lock.py` | no | The hash-locked requirements export still matches `uv.lock`, because the image installs from it with `--require-hashes` |
| `test_sage_doctest_execution.py` | **yes** | Opt-in and sampled: executes SageMath's doctests and compares the output against what they document, rather than only validating them |
| `test_math_coverage.py` | **partly** | Mathematics that must *work*: binding forms and allowlist reachability without Sage, then truths Sage evaluates, equivalent spellings and preparser behaviour with it |
| `test_verify.py` | **partly** | The `verify_claim` proof ladder: the comparison-side split, exact-decimal rewriting and injection guards without Sage, then the verdicts (proved/refuted/supported/undecided, `float_comparison`, domain-aware sampling) against real Sage |
| `test_research_workflows.py` | **yes** | Multi-step sessions on open problems — Collatz, Goldbach, twin primes, odd perfect numbers, zeta zeros, BSD, Erdős–Straus, three cubes, abc. The realistic workload, and the strongest stress on the allowlist |
| `test_numerical_workflows.py` | **yes** | Floating point, where the remembered answer is wrong: cancellation, conditioning, Newton's rate, order of accuracy, CFL, stiffness, quadrature over the wrong domain |
| `test_physics_workflows.py` | **yes** | Physics sessions that end at a measured number — Wien and the Sun's temperature, Stefan–Boltzmann, Mercury's 43″/century, the oscillator ladder, anharmonic diagonalisation, phonons, Maxwell, the Bohr radius, a decay fit, the double pendulum |
| `test_sage_doctest_corpus.py` | **yes** | SageMath's own doctests — every `sage: ` example in the installed library — pushed through preparse + the validator, to measure what share of Sage's documented mathematics this server would refuse |
| `test_integration.py` | **yes** | Real Sage session lifecycle, monitoring, large payloads, and the drift checks that keep the allowlist and denylist honest against the installed Sage |
| `test_math_examples.py` | **yes** | Every tool against the examples in its own documentation |
| `test_syntax_variants.py` | **yes** | The input spellings each tool must accept or reject |
| `test_use_cases.py` | **yes** | End-to-end workflows mirroring real LLM usage, including sympy-mcp's own showcase (calculus, linear algebra, ODEs, a coupled-tank system, general relativity via SageManifolds, units) and the peer field's lattice and GAP-structure workloads, all through `evaluate_sage` in one carried-over session |

## Requirements

- Python 3.12+ and `uv`
- Development extras: `uv pip install -e .[dev]`
- Unit tests need no Sage; they force `SAGEMATH_MCP_PURE_PYTHON=1` and run the worker in
  Python mode

## Running

```bash
make test                      # unit suite, no Sage required
make lint                      # ruff
make typecheck                 # mypy over src/sagemath_mcp
uv run pytest tests/test_session.py -k test_session_stateful_evaluation   # one test
```

Integration tests need a Sage container with the repository mounted at `/workspace`:

```bash
make sage-container            # start it (sagemath/sagemath:11.0 unless SAGEMATH_MCP_DOCKER_IMAGE is set; CI passes the Dockerfile's FROM)
make sage-deps                 # install the dev extras into Sage's own Python
make integration-test          # run the suite inside the container
make allowlist                 # regenerate the caller allowlist from that Sage
```

`make allowlist` is the one to reach for when the integration suite reports that
the allowlist and the installed Sage disagree — after a Sage upgrade, or after
changing what the worker namespace contains. It writes through a temporary file
because the generator imports the module it replaces, and **every added name is
a name every caller can then use**, so read the diff rather than committing it.

`make sage-deps` is not optional. Sage bundles `pytest` but **not** `pytest-asyncio`, so
without it every async test errors with *"async def functions are not natively
supported"*. `make integration-test` depends on it, so running that target alone is
enough.

To point at a different container, set `SAGEMATH_MCP_DOCKER_CONTAINER`; both the Makefile
and `scripts/setup_sage_container.sh` honour it, and they must agree. They did not for a
long period, and because the command was piped to `tee`, the failure was masked by
`tee`'s exit status and CI reported success while running nothing.

## Client integration (Claude, Gemini, Codex)

`.github/workflows/cli-nightly.yml` is scheduled nightly (03:17 UTC) and can be
run on demand via **Actions -> CLI integration (nightly) -> Run workflow**,
which takes a single-CLI option. It is not on the pull-request path: it needs
model credentials and costs money per run. **No API-key secrets are configured
at present, so every nightly leg skips** -- run `make cli-extended` locally
before a release.

Each CLI needs a repository secret -- `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`,
`OPENAI_API_KEY`. A CLI whose secret is missing is skipped with a notice rather
than failing, so the workflow is useful with one key configured. A failure opens
(or appends to) a single issue, because a nightly nobody watches is a nightly
nobody fixes.

Worth running before a release even if the nightly is green: they are the only
tests that exercise what a client actually does. They caught integers above 2^53
being silently corrupted by JSON-number parsing, which every other suite passed,
because the corruption happens in the client rather than the server.


Two suites drive real CLIs against a real server. Both are opt-in: they consume
API quota and take minutes, so neither is on the pull-request path.

```bash
make cli-integration     # 43 breadth cases, Claude and Gemini
make cli-extended        # tool-forcing cases across all three CLIs
uv run python -m tests.cli_integration.run_extended --cli codex --case ext-comb-bell
```

`cli-extended` exists because grepping a CLI's answer cannot tell a working MCP
integration from a model answering out of its own memory. Asked to differentiate
`x^3 + 2x`, every model replies `3x^2 + 2` without touching any tool — and a
substring check passes.

It closes that in two ways:

1. **Questions that force the tool.** `next_prime(10^30)`, Bell(25), the number
   of partitions of 120, a 5×5 determinant. A model that skips the server gets
   them wrong.
2. **Evidence from the wire.** `mcp_proxy.py` sits between the CLI and the
   server, forwarding frames verbatim while recording every `tools/call` and
   whether it returned an error. A case fails as `NO_TOOL_CALL` when the answer
   is right but nothing was called.

That second check is the one that matters, and it is worth confirming it can
fail: feed the validator a correct answer with an empty log and it reports
`NO_TOOL_CALL`, not `PASS`.

The summary also counts cases with a correct answer and an accepted successful
tool call after an error and classifies tool errors. For the anharmonic,
Mercury and Bessel cases, it also checks case-specific structured output fields
for a numeric value within one unit of the expected last decimal place. Other
cases, unstructured responses and truncated previews remain unverified. A match
is supporting evidence, not proof the model used the result: even an output
field might echo an input. Full traces allow a closer review.

For every case, the summary also reports **tool evidence**. It says whether
the successful responses of the case's accepted tools, taken together, contain
every number of the expected answer, each compared on its own at the answer's
precision. Its line reads `tool evidence in N/M passes`, and it names any pass
without it. It is reported, never part of the verdict. Look at the trace of a
pass without evidence; it is not a failure. In the 2026-11-24 and 2026-11-29
runs, all 131 passes had evidence, and none of 131 answers moved off by a few
units of their last place did.

`--json-out` also keeps each client's final answer as `answer`. A change to how
answers are matched can then be replayed against real answers. Codex's output,
for example, ends with a token count, so "the last number in the answer" is
not the answer.

Release readiness uses the **strict result**: every case for each selected
client must pass. A correct answer after an error is reported separately and
does not change the exit code. If a maintainer chooses to release with a known
client failure, record the strict result, the recovered and response-matched
counts, the error categories and the reason for accepting it in the release
PR. Do not relabel it as a pass. For a guidance change, compare at least three
independent runs of the affected cases using the same explicitly selected
model, CLI version, tier and tool arm; report each run as well as the total.
That is a small diagnostic sample, not proof of a stable improvement rate.

To retain the complete call and response frames for investigation, opt in:

```bash
GEMINI_MODEL=gemini-3.8-flash uv run python -m tests.cli_integration.run_extended --cli gemini \
  --trace-dir /tmp/sage-cli-traces-run1 --json-out /tmp/sage-cli-run1.json
```

Each case gets a separate JSONL file, written as the case runs so its partial
trace survives interruption. Files are created with mode 0600 on POSIX; on
Windows, use a directory with appropriate access controls. Existing files are
never overwritten, so use a new directory for each run. The JSON summary records `GEMINI_MODEL`;
record `gemini --version` alongside it. Full frames can contain code,
results and other sensitive data, and image responses can be large; store and
share them accordingly. Without `--trace-dir`, only short previews are kept in
a temporary directory and removed at the end of the run.

For a shareable structural export, keep the original private and run:

```bash
uv run python -m tests.cli_integration.sanitize_trace \
  /tmp/sage-cli-traces-run1/gemini-ext-phys-bessel-zero.jsonl /tmp/bessel-sanitized.jsonl
```

The export removes all arguments, result text, raw frames and timestamps,
pseudonymizes request IDs, and retains only known tool names and status flags.
Every row marks its payload as redacted; malformed and oversized records are
labelled as omitted. The output is created exclusively and never overwrites a
file. Review even the remaining tool names and status metadata before sharing.

Two cases are stateful on purpose. They define a variable in one call and read
it in a second, which no model can fake, so they prove session state survives
between separate MCP invocations.

The `numerics` and `physics` domains sharpen point 1. A question with no
memorable answer only tests whether the model *tried*; these have an answer that
is memorable and **wrong** — π²/6 for a sum truncated at 10⁶, `0.5` for a
discretised oscillator, 43″ for Mercury when four figures are 42.98. Recall
lands close enough to sound certain, so the expected values carry more
significant figures than anyone memorises, and the only route to them is the
server.

```bash
uv run python -m tests.cli_integration.run_extended --cli all --domain numerics,physics
```

Each CLI needs its own flag to use tools non-interactively: Claude
`--allowedTools`, Gemini `--yolo`, Codex `exec --skip-git-repo-check`. Without
them the model silently declines every call and the run looks like a server
failure.

## Writing tests

**Assert a value, not the absence of an exception.** `distribution_operation` returned a
random sample as the distribution's mean and `null` as its variance. Both would pass a
check that only confirmed no exception was raised.

**Prove a regression test fails without its fix.** Stash the change, run the test, confirm
it fails with the expected error, restore. A test that has never failed is not known to
test anything.

**Document a spelling and it becomes required.** `test_generated_code_lint.py` extracts
every example from the tools' `Field(description=...)` text and asserts each appears in a
test. Adding an example to a docstring without a matching test fails the unit suite.

**Test the session, not only the call.** `test_research_workflows.py` runs the
shape real work has — define a helper, sweep a range, find the extreme case,
check it against what is known — across one held session per problem. It is
where an allowlist regression surfaces as a refusal in the middle of ordinary
mathematics, and where state that silently fails to persist between calls shows
up as a `NameError` five steps in. Each test is a sitting at a genuinely open
problem, so the assertions are invariants ("every even number in this range is a
sum of two primes") rather than remembered constants wherever possible.

**End a physics test at a number the session did not choose.**
`test_physics_workflows.py` computes quantities with an external referee — the
CODATA constants, the Sun's effective temperature, Mercury's perihelion advance
— so a sign error, a dropped `c^2` or a solver that quietly returned its initial
condition all fail. "The code ran" is not an assertion. The same file is the
only place the idioms a physicist types are exercised end to end: `V(r) = -1/r`,
`function('theta')(t)`, `desolve_odeint` over `srange`, `units.*`. The first of
those was *refused* by the dunder rule until item 43, and nothing else in the
suite used it.

**Assert the failure mode, not just the success.** `test_numerical_workflows.py`
is built around the cases where a plausible answer is a wrong one: the naive
quadratic formula, a double-precision Hilbert solve whose residual looks fine,
an explicit step across the CFL limit, a quadrature error estimate that is
accurate about the wrong domain. Each test computes the naive result *and* the
trustworthy one and asserts they differ by what the theory predicts, because a
test that only checks the good path cannot tell a working numeric from a lucky
one.

**A suite of blocks needs a counterweight.** Every test in
`test_security_bypass.py` asserts something is *refused*, so a policy that
refused everything would pass all of them — the suite cannot tell "secure" from
"broken". `test_math_coverage.py` asserts the opposite direction and is why
three regressions were caught: `match` statements bound no variables, Sage's
`function('f')` bound nothing, and uniformly indented code was rejected for its
margin rather than its mathematics. Tighten the policy, then run that file.

**Prefer equivalence over expected values where possible.** `test_syntax_variants.py`
asserts that spellings meaning the same thing produce the same answer. That needs no
hardcoded expectation and catches silently-wrong results, not just errors.

**And when a hand-written table is the counterweight, borrow a bigger one.**
`test_math_coverage.py` covers roughly 19 preparser forms and 60 truths, which
is 19 and 60 things somebody thought to type — and the last two policy defects
were both forms nobody had. `test_sage_doctest_corpus.py` closes that by running
**SageMath's own doctests**: every `sage: ` example in the installed library,
440,856 of them on 11.0, through `preparse` + `validate_module`, grouped by docstring so
names bound early in a block authorise reads later, exactly as a session does.
It takes 48 seconds and answers one question at scale — *would this server
refuse the mathematics SageMath itself documents?* Measured against 11.0: 98.8904%
of in-scope examples accepted as of 2026-12-30 (the first measurement read
97.81%; `docs/sage_doctest_corpus.md` keeps the ledger), every refusal
attributable to a rule that is named and capped in the file, and no allowlist
gap in any mathematical name. The passagemath CI lane runs the same sweep on
its runtime (10.8.17) and reads 98.9783% of the in-scope examples among 434,374.

### The corpus is SageMath's, and is not in this repository

SageMath is Copyright (C) The Sage Development Team, licensed
**GPL-2.0-or-later**; this project is MIT. The corpus is therefore **read at run
time** from the SageMath installation the tests run against, held in memory, and
never copied into this tree, committed, or redistributed. Only counts reach the
assertions, which is why the baselines are numbers rather than lists of
snippets, and why a failure prints its examples instead of storing them. See
<https://www.sagemath.org/> and <https://github.com/sagemath/sage>.

Two consequences worth knowing. A Sage upgrade moves the baselines — a *drop* in
acceptance is the signal, and the numbers are refreshed by reading the report a
failing assertion prints. And the corpus reaches for capabilities this server
does not offer (imports, persistence, file paths, the external CAS interfaces,
`%` magics, network); those are classified and counted, never asserted over.
Whether blocking them costs anyone their mathematics is a separate question, and
`test_the_blocked_interfaces_do_not_block_the_mathematics` answers it directly:
Gröbner bases, character tables, class numbers, integration and distributions
are each computed through the native in-process path that the blocked interface
would have shelled out to.

## Key fixtures

- `FakeContext` (`tests/conftest.py`) — records progress events emitted through
  the MCP `Context`; it has no `info`/`warning`/`error` on purpose, because the
  server sends no MCP log notifications
- `sage_manager` (`tests/conftest.py`) — a pure-Python session manager wired into
  the runtime for one test; new tests should take it rather than patching module
  state by hand
- `python_settings` (`tests/test_session.py`) — injects `force_python_worker=True`
- `requires_sage` — skips when no `sage` executable is on PATH
- Async tests use `asyncio_mode = "auto"`; do not call `asyncio.run` directly

## CI

Ten jobs are required by branch protection on `main`: `lint`, `test (3.12)`,
`test (3.13)`, `test (3.14)`, `security`, `helm`, `integration`, `smoke`,
`passagemath` and `clean install`. `passagemath` became required on 2026-10-16, once the
`[passagemath]` extra became the recommended install: a change that breaks that
route cannot merge. `clean install` followed on 2026-10-26, after 16 consecutive
green runs, for the same reason on the `uvx` route.

`test (3.14)` became required on 2026-12-29, when SageMath 11.0 moved the
image onto Python 3.14. `test (3.15)` runs on every push and pull request
without being required: the unit suite on the newest CPython, ahead of any Sage
runtime. It is kept out of the required set until it has a record, and it is a
job of its own
rather than a leg of `test` because `integration`, `smoke` and `passagemath` need
`test`: a failing leg there would skip all three, and branch protection counts a
skipped required check as passed.

- `integration` starts the Sage container itself and reads the image from the Dockerfile,
  so the Sage version has a single source of truth
- `passagemath` cold-installs the exact pinned passagemath wheel into a fresh
  environment and runs the whole suite plus the corpus sweep against it, so it
  doubles as the smoke gate for bumping that pin — a bump that breaks the other
  runtime fails here rather than after release
- every workflow installs the uv pinned in `.tool-versions`. uv's output is part of
  what CI checks (`test_the_export_matches_the_lockfile` compares a fresh `uv export`
  with the committed file), so a new uv release must not change CI's verdict by
  itself. Move the pin by hand and re-run `make passagemath-lock` with it
- `security` runs `pip-audit` and is **blocking**; a new upstream advisory turns CI red
  with no repository change. It audits the environment and, with `make audit-floors`,
  each floor in `sage-security-floors.txt` at its exact version against OSV
- `smoke` brings up the compose stack and runs `scripts/exercise_mcp.py` plus the
  monitoring resource check. The script checks state across calls, then
  interrupts and cancels a computation that is still running, and fails when
  either stop takes longer than 60 s or keeps the wrong state
- `clean install` runs the `uvx` launcher from `server.json` in
  a container with no Python and no C compiler, then `scripts/exercise_mcp.py`
  against it. It exists because the `passagemath` lane's runner has both, so a
  dependency that must be compiled builds there and fails for a user without
  them

Renaming a CI job means updating the required-checks list in branch protection too.
Otherwise the old name stays required and every pull request waits forever on a check
that will never report.
