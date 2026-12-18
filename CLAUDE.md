# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

SageMath MCP is a Model Context Protocol server exposing stateful SageMath computations to LLM clients via FastMCP. Each MCP session gets a dedicated Sage worker subprocess with persistent variable state across tool calls.

## Commands

```bash
uv pip install -e .[dev]          # Install with dev extras
make lint                          # uv run ruff check
make typecheck                     # uv run mypy (src/sagemath_mcp; CI runs it too)
make test                          # uv run pytest (pure Python, no Sage needed)
make integration-test              # pytest inside Sage Docker container
make build                         # Build wheel + sdist via scripts/build_release.py
make sage-container                # Bootstrap the Sage Docker container
uv run pytest tests/tools/test_core.py -k "test_name"  # Run a single test
```

Unit tests run with `SAGEMATH_MCP_PURE_PYTHON=1` (uses Python `math` stdlib instead of Sage). Integration tests require `docker exec sage-mcp` and real Sage runtime.

## Linting

Ruff with line-length 100, target Python 3.12. Rules: E, F, W, B, UP, ASYNC, RUF, I (import sorting), and S (Bandit) for `src/` only -- each `noqa: S...` there carries its reason. mypy checks `src/sagemath_mcp` (the package ships `py.typed`); `sage_code/` is excluded because it is Sage source. Run `make lint` and `make typecheck` before committing.

## Testing

- All async tests use `@pytest.mark.asyncio` (asyncio_mode is "auto")
- Tests mirror source modules: `test_server.py`, `test_session.py`, `test_security.py`, `test_config.py`, etc. Tool tests live in `tests/tools/test_<domain>.py` (`diagnostics`, `verify` and `prompts` in `tests/test_diagnostics.py`, `test_verify.py` and `test_prompts.py`); `tests/stubs.py` holds `StubSession` and `_stub_manager`.
- `test_integration.py`, `test_use_cases.py` and most of `test_math_coverage.py` require the Sage container
- Key fixtures: `python_settings` (injects `force_python_worker=True`), `FakeContext` (records progress events; it has no `info`/`warning`/`error` on purpose, because the server sends no MCP log notifications)

## Architecture

**Source lives in `src/sagemath_mcp/`:**

- `server.py` - Entry point: the `/health` and `/ready` routes, `main()`, and the imports that register the tools. Re-exports the tool functions, so `from sagemath_mcp import server` keeps working.
- `app.py` - The FastMCP object, instructions, lifespan and middleware. Owns `mcp` so tool modules can decorate against it without importing the module that imports them.
- `runtime.py` - `SETTINGS`, `SESSION_MANAGER`, `resolve_session()`, and the two calls every tool makes: `require_context(ctx, purpose)` first, `session_for(ctx, name)` for its worker. Read the manager through this module (never `from .runtime import SESSION_MANAGER`) so tests can swap it. Also `client_scope(ctx, session)`, the only place a tool may get its caller's identity: never read `ctx.session_id` directly, because on fastmcp 4's 2026-07-28 protocol era it is a fresh id per call. stdio anchors to the process (`anchor_to_process()`, called by `main()`), a workspace token resolves on its own, and a call by name on that era over HTTP is refused.
- `gates.py` - The gates between a caller's string and a generated template: `encode_literal`, `validated_expression`, `validated_identifier`, `declare_free_symbols`. Any caller string reaching a template must pass one -- generated code runs under `trusted_policy()`, which permits `sage_eval`.
- `numeric.py` - Exact-number guards for arguments (`exact_int`, `exact_matrix_entries`, ...): refuse what a JavaScript client has already rounded.
- `prelude.py` - `sage_prelude()`, the header every generated snippet starts with.
- `transport.py` - `evaluate_structured()`: run a snippet, record metrics, rebuild the literal answer.
- `sage_code/` - Sage code kept as source and sent verbatim after its marker line (the `verify_claim` ladder).
- `tools/` - The 40 tools and 3 resources by domain: `session`, `core`, `calculus`, `algebra`, `discrete`, `stats`, `plotting`, `diagnostics`, `verify`; `prompts` holds the 3 MCP prompts and `hints` the tool annotations. A module missing from `tools/__init__.py` registers nothing.
- `session.py` - `SageSession`: one worker subprocess (`_sage_worker.py`), its launch (`sage -python`, or the interpreter a console-script `sage` names, as conda-forge's does; `sage` is looked up on `PATH`, then beside `sys.executable`), evaluation over the JSON stdin/stdout protocol, interrupt, restart and shutdown. It mixes in `JournalMixin` (`journal.py`: persisting and replaying the code journal) and `WorkerChannelMixin` (`channel.py`: stdout progress events and matching each response to its request).
- `manager.py` - `SageSessionManager`: every client's workspaces -- storage keys, workspace-token aliases, admission against `max_sessions`, the warm pool of pre-started spares, culling. `errors.py` holds `SageProcessError` and `SageEvaluationError`.
- `_sage_worker.py` - Subprocess worker that executes code in a persistent namespace. Handles execute/reset/shutdown commands. Validates AST before compilation.
- `scrub_catalog.py` - What the worker removes from Sage's namespace: `DANGEROUS_SAGE_MODULES`, `DANGEROUS_BARE_NAMES`, the baked `DANGEROUS_SAGE_NAME_LIST` (regenerated by `make denylist`) and `star_export_screen`. The worker applies it; the catalog is data plus derivation.
- `security.py` - AST validator enforcing `SecurityPolicy`. **Caller code is deny-by-default**: a name is refused unless the allowlist offers it or the caller's own code bound it. On top of that it blocks imports outright, `eval`/`exec`, dunder access, string-path attribute primitives (`attrgetter` and friends, which defeat every AST attribute rule), forbidden modules and known code-executing Sage helpers. `validate_module` is a pre-pass that builds a frozen `_ValidationContext`, then one walk applying the 15 node rules registered by AST type in `_NODE_RULES` -- the order within a type decides the first refusal. Split out of it: `policy.py` (`SecurityPolicy`, its `SAGEMATH_MCP_SECURITY_*` overrides, `trusted_policy`), `refusals.py` (refusal messages and spelling hints) and `imports.py` (`rewrite_permitted_imports`, the curated exception to the import ban).
- `boundary.py` - The runtime boundary around other interpreters' objects (item 112). After validation the worker rewrites every tree it compiles -- caller code, generated code, and tool fragments through the guarded `sage_eval` it installs as `sage.all.sage_eval` -- so call, attribute, subscript, loop and `match` values pass guards bound under non-identifier names (`sagemcp.hold`) in the restricted builtins only. A PARI/GAP/interface/ECL/SymPy object becomes an `InterpreterView` (its text, nothing else), and so do objects that write files where they are told (item 114): a `TikzPicture` (`Standalone`), a matplotlib canvas and an `Animation` -- and an external SAT solver (`DIMACS`, item 116), which runs a program the caller can name; attribute reads, `hasattr`, `attrcall` and format fields that read attributes are refused on them. Modules are held too (item 117), by name, not class: only `sage.*` (not the root package, `sage.all` or a `DANGEROUS_SAGE_MODULES` module), `math` and `operator` pass, because a module hands out whatever it imported (`a.numpy().ctypes._ctypes` was the live `ctypes`); a value read off a Sage module, directly or through a lazy-import proxy, is refused if it comes from a dangerous Sage module or from outside Sage but a vetted few (`lattice_polytope.Popen` was `subprocess.Popen`, item 119), proxies are judged by their targets and the lazy importer's class is withheld; frames, code objects, tracebacks and namespace dicts (item 120) are held too, and `attrcall` and augmented assignment (`sagemcp.augment`) read through the same checks; every copy of attributes by name goes through the worker's guarded `functools.update_wrapper` (installed with the process gate: no module on either side, no merge but `__dict__`), the namespace's `sage_wraps` takes only its defaults, and the copiers are refused off modules (item 124), and the validator accepts a positional class pattern only on the built-in types that match themselves (item 123); numpy's ctypes interface, every ctypes object and raw `sqlite3` connections and cursors (item 118) are held by class. Classes are matched by `(module, qualname)` in the MRO, so it imports no Sage and the unit suite tests it with stand-ins; `test_every_held_class_exists_in_this_runtime` fails if an entry stops resolving (item 115 was one that never did). The worker also sets PARI's `secure` default, refuses to build a DIMACS solver, opens Sage's SQL databases read-only with ATTACH off and lets only Sage's own database classes open one (`_secure_sql_databases`, item 118), and `session.py` starts it with an allowlisted environment (`_worker_environment`).
- `spawns.py` - What evaluated code may start as a process (item 121). Sage methods such as `graphs.nauty_geng(options)`, `poly_x(keys)` and `lcalc(args)` paste a caller's string into `/bin/sh -c`, so the worker installs an audit hook (once, after the namespace is built, in the worker process only: `_main(harden=True)`; it can never be removed, so tests pass their own `add`) that judges every `subprocess.Popen`, `os.system`, `os.posix_spawn`, `os.exec*` and `os.spawn*`. It admits only the programs Sage's mathematics uses (`_PROGRAMS`, from Sage's feature catalogue and a source sweep), and a shell command (where caller text arrives) only if it is plain, with paths inside Sage's temporary directory or the worker's private working directory, which the worker moves into. Argument lists are Sage's own and only their program is judged. A refusal is `RefusedProgram`, both `PermissionError` and `CalledProcessError`, so Sage's own probes treat it as a failed program. A reset in a hardened worker runs the startup code again in the directory it first ran in, under the gate, and falls back to what it bound the first time if it cannot. The worker also turns `SystemExit`, and every other `BaseException` but an interrupt, into an error in that call (item 122).
- `evals.py` - What Sage may evaluate as Python (item 126). Sage itself `eval`s strings, some of them the caller's: a multivariate polynomial ring reads `R('a*b')` with `eval(element, gens, {})` in compiled code, and number fields, fraction fields, free algebras, finite fields, `timeit`, `CartanType` and `desolve_laplace` do the like; an empty globals dict gets the calling frame's builtins, which keep `__import__`. The worker installs a second audit hook (with `spawns`' in `_harden_process`; tests stub `evals.install`, or the hook outlives the test) on `exec`, which `eval`/`exec` raise with the code object: code from a file (an import), the worker's own (`<sagecell>`, `<sage_eval>`, `<sagemcp-startup>`), what a module evaluates while being imported (unless caller code is nearer on the stack) and what `namedtuple`/`dataclasses` build run as they are; anything else may hold no attribute, class pattern (`MATCH_CLASS` reads attributes named by constants), import, class, dunder or withheld name (the validator's forbidden calls included). `_TEMPLATES` lets a library function's own template read named attributes or import named modules (`desolve_laplace`'s `.substitute`, SymPy `parse_expr`'s `from sympy import *`). A refusal is `RefusedEvaluation`.
- `conversions.py` - What Sage writes into another interpreter's source (item 125). Maxima (in-process through ECL) gets `_SAGE_VAR_name`/`'name` text that `_eval_line` splits on `$` and `;`, GAP an expression's repr in quotes, SymPy's converter calls `getattr(sympy, <function name>)`, and a wrapped Python object reaches Maxima's text, ECL's reader or `sympify`. The worker guards `function_factory` (identifier names that pass the validator's `attrcall` screen, since `Function.__call__` calls `getattr(arg, name)()`; identifier `conversions`), `InterfaceInit.symbol` (judged on the text it writes, since a callable expression's repr is `x |--> ...`), `InterfaceInit.pyobject` (the text must read as a number: `check_written_value`'s grammar; judged on text, not class, because `ElementWrapper` prints what it wraps), `maxima_lib.pyobject_to_max` (exact integer/rational classes only, else a `TypeError` so `sr_to_max` falls back to the guarded text), SymPy's `pyobject` (a SymPy object or a Python number) and `composition` (a SymPy function class of that name, else `sympy.Function(name)`). The converters and `maxima_lib` are guarded as they are imported (`_GuardOnImport`), since importing `maxima_lib` up front costs 0.67 s per worker. The boundary refuses `SR.symbol` a non-identifier name and `SR._force_pyobject` outright.
- `interpreters.py` - What Maxima and GAP may do with the text Sage sends them (item 127). Both run in the worker process below every Python gate: ECL and GAP start programs from C. `install()` (after `conversions.install()` in `_build_namespace`) rebinds GAP's kernel primitives in `GAP_REFUSED` (process, file output, chdir, kernel and static modules, profiler, exit, closure introspection; not `PrintTo` itself, which GAP prints its own errors through) and wraps `GAP_GUARDED` by kind: reads to paths under `GAPInfo.RootPaths` (minus the user root `~/.gap`) and `SAGE_EXTCODE/gap/` (its data library reads on first use) or to input streams, `IS_LOADABLE_DYN` always false (so `LoadPackage` skips, as GAP does without the module), `READ_GAP_ROOT` to relative names without `..`, and registers `confine_maxima` through `conversions.on_import`, which runs when Sage imports `maxima_lib`: the functions in `MAXIMA_REFUSED` are replaced (Lisp function, impl, special form, `translated` marker), the parser reads `?name` only from a file stream inside Maxima's installation (`*parse-stream*`), and `load`/`aload`/`$aload_mac`/`batchload` take only `MAXIMA_PACKAGES` (plus `MAXIMA_NESTED` inside a vetted load), resolved through the search lists as they were at confinement (`*sagemcp-search*`), the found file's package name equal to the one asked for, inside the installation, and handed that resolved file, re-applying the refusals after each load. Lisp variables are all `sagemcp-` prefixed: Maxima declares `name` special. `debugmode`'s `assign` property refuses true (the debugger reads stdin). Tests check refusals by marker (`sagemcp-refused`) or GAP function name (`sagemcp_refused_<name>`), never by calling the original.
- `landlock.py` - Linux Landlock for the worker (item 128), applied last in `_harden_process` (`_confine_worker`) and inherited by every process it starts: read+exec what is installed (prefixes, `sys.path`, `sage.env` locations, the real dirs of `PATH` and the Nix/Guix/Homebrew stores), read `/etc`, `/proc`, `/sys`, write only `/dev/shm`, an operator's `MPLCONFIGDIR` and the worker's own directory (`SAGEMATH_MCP_WORKER_DIR`, made per worker by `SageSession._launch_worker` and removed on every reap path; `_private_home` points `DOT_SAGE`, `MAXIMA_USERDIR`, XDG dirs and `TMPDIR` into it before Sage is imported, because `sagerc`, the lazy-import pickle, `DOT_SAGE/local` and Maxima's `.fas` cache run in every later Sage, and `_enter_private_home` moves `HOME` only after the startup code), no TCP (ABI 4), no `socket(AF_UNIX)` (seccomp, `unix_socket_filter`), no signals out (ABI 6), every thread (TSYNC, ABI 8; `Confinement.gaps` reports what stayed outside). `Rules.keeping_out` drops any rule on the real home or a directory holding it and any write rule overlapping code; the worker starts with `PYTHONSAFEPATH=1`. Best effort: unavailable means a stderr line and `confinement: none: <why>` in `check_sage_health` (the worker answers a `status` frame; `SageSession.confinement()`); `SAGEMATH_MCP_SECURITY_REQUIRE_LANDLOCK=1` (set in the Dockerfiles) refuses every call instead. Irreversible, so tests never confine their own process: unit tests use a stand-in libc/kernel and stub `landlock.confine` around `_harden_process`; integration tests confine a fresh interpreter.
- `allowlist.py` - **Generated, never hand-edited.** The names caller code may read, produced from the installed Sage by `scripts/generate_allowlist.py` (`make allowlist`, which writes through a temp file because the generator imports the module it replaces). The generator **classifies rather than accepts**: it fails generation on any surviving name it cannot place as mathematics -- a module object from outside `sage`, or a value of foreign provenance not in `_VETTED_FOREIGN`/`_SAFE_MODULE_NAMES` -- so a dangerous helper a future Sage adds stops the generator with its name instead of being allowlisted silently. An integration test and a weekly job fail when it and the installed Sage disagree.
- `star_exports.py` - **Generated, never hand-edited.** The curated `from <module> import *` exception to the import ban: internal SageMath modules whose public names are all ordinary mathematics, mapped to the exact names each star may bind. Produced by `scripts/generate_star_exports.py`, which screens each candidate module clean-as-a-whole with `star_export_screen` (same danger basis as the namespace scrub). `rewrite_permitted_imports` expands a vetted star into these names before validation; nothing is added to the allowlist. `test_the_star_exports_match_this_sage` fails when a Sage upgrade makes a listed module dirty.
- `symbols.py` - `PREDEFINED_SYMBOLS`, the one source of truth for `x, y, z, t`. Read by the worker, the generated prelude and the refusal message; a test asserts they agree, because them disagreeing is what made the tools and `evaluate_sage` accept different mathematics.
- `text.py` - Strings shared between the tool modules and the app. They are part of the tool contract, so they live where both can reach them without a cycle.
- `_artifacts.py` - Picks the generated security artifacts for the installed runtime, once at import: `allowlist.py`/`star_exports.py` for monolithic Sage, `allowlist_passagemath.py`/`star_exports_passagemath.py` for passagemath.
- `auth.py` - Optional bearer-token check for the HTTP transports (`SAGEMATH_MCP_HTTP_AUTH_TOKEN`); off by default.
- `config.py` - `SageSettings` dataclass driven by `SAGEMATH_MCP_*` environment variables.
- `models.py` - Pydantic models for results (`EvaluateResult`, `SessionSnapshot`, `MonitoringSnapshot`).
- `monitoring.py` - Thread-safe `EvaluationMetrics` (counters, latency, error tracking).

**Invariants that bite.** These are enforced by tests, and each one exists because
it was violated:

- Coverage is gated at 100% (statements and branches). Unreachable branches get
  deleted, not exempted.
- Tool names, schemas and descriptions are snapshotted (`tests/test_tool_inventory.py`).
  Changing a tool means regenerating it deliberately: `python -m tests.test_tool_inventory --write`.
- So is the Sage code every tool sends (`tests/test_generated_code_golden.py`, fixture
  `tests/fixtures/generated_code.txt`). Changing a template means regenerating it
  deliberately: `python -m tests.test_generated_code_golden --write` -- and reading the diff.
- The corpus sweep writes a verdict fingerprint into `doctest-corpus-stats.md`: a SHA-256
  over every example's verdict and full message. A change to the validator that is meant
  to be behaviour-preserving must leave it unchanged; one that is not moves it on purpose.
- Any caller string interpolated into generated Sage must pass `encode_literal`,
  `validated_expression` or `validated_identifier`. Generated code runs under
  `trusted_policy()`, which permits `sage_eval`, so an ungated string is arbitrary
  execution. A structural test enforces this.
- `evaluate_sage` preparses caller code (Sage semantics: `2^3` is 8; `x`, `y`, `z`, `t` predefined). Shared indentation is stripped first, so a snippet pasted out of a markdown block is accepted.
  Generated templates are **not** preparsed and must not use `^` — a lint enforces that.
- The worker strips Sage helpers that execute, compile, fetch or pickle, plus every
  external CAS interface, from a baked-in list (`scrub_catalog.py`); an integration test re-derives it
  from the installed Sage so a version bump cannot reopen the hole.
- The allowlist is generated, not written. Regenerate with `make allowlist` and
  **review every added name** -- a new helper that compiles, spawns or writes
  belongs in `DANGEROUS_BARE_NAMES` instead. A provenance entry in
  `DANGEROUS_SAGE_MODULES` that matches no names fails an integration test:
  `sage.libs.pari.all` was added once and removed nothing, because that
  derivation only takes names *defined* in the module.
- `tests/test_math_coverage.py` is the counterweight to the security suite.
  Every security test asserts something is blocked, so a policy that refused
  everything would pass all of them; that file asserts mathematics still works,
  in binding forms, truths Sage evaluates, equivalent spellings and preparser
  behaviour.
- Security fixes are written test-first, verified against **real Sage**, and recorded
  in `REVIEW_ACTIONS.md`.

**Request flow:** MCP client -> a tool in `tools/` -> `runtime.client_scope()` -> `SageSessionManager.get()` -> `SageSession.evaluate()` -> JSON request to `_sage_worker.py` subprocess -> AST validation -> exec in persistent namespace -> JSON response back.

**MCP tools (40, 33 Sage-backed):** `evaluate_sage` (core), `evaluate_sage_streaming`, `reset_sage_session`, `cancel_sage_session`, `interrupt_sage_session` (stops a computation but keeps variables -- prefer it over cancelling), and the named-workspace trio `start_sage_session`, `list_sage_sessions`, `stop_sage_session`, plus `verify_claim` (re-checks a stated claim through a proof ladder; verdicts `proved`/`refuted`/`supported`/`undecided`, always with evidence) and 29 math/domain helpers: `calculate_expression`, `solve_equation`, `differentiate_expression`, `integrate_expression`, `simplify_expression`, `expand_expression`, `factor_expression`, `limit_expression`, `series_expansion`, `symbolic_sum`, `matrix_multiply`, `matrix_operation`, `solve_ode`, `number_theory_operation`, `combinatorics_operation`, `statistics_summary`, `distribution_operation`, `plot_expression`, `plot3d_expression`, `plot_multi_expression`, `find_root`, `vector_calculus_operation`, `graph_operation`, `group_operation`, `elliptic_curve_operation`, `coding_theory_operation`, `boolean_algebra_operation`, `polynomial_ring_operation`, `geometry_operation`. Diagnostics: `check_sage_health` (MCP-level readiness probe), `lookup_sage_doc` (doc links + is-this-name-offered). Plus HTTP `/health` (liveness) and `/ready` (evaluates `1+1` on the backend).

**MCP resources:** `sagemath/session/{scope}` (session snapshots), `sagemath/monitoring/{scope}` (metrics), `sagemath/docs/{scope}` (doc links).

## Deployment

- **stdio** (default, for Claude Desktop): `uv run sagemath-mcp`
- **HTTP**: `uv run sagemath-mcp --transport streamable-http --host 127.0.0.1 --port 8314`
- **Docker Compose**: `docker compose up --build` (port 8314)
- **Kubernetes**: Helm chart in `charts/sagemath-mcp/`; enforces non-root user (UID/GID 1001, matching `sage` in SageMath 10.10)

## CI/CD

- **ci.yml**: `lint` (ruff + mypy), `test (3.12)`/`test (3.13)` (unit, 100% coverage), `security` (pip-audit of the environment and, via `make audit-floors`, of the Sage image floors against OSV; `uv lock --check`), `helm`, `integration` (Sage container), `smoke` (Docker Compose + `make build`) `passagemath` (cold-installs the pin, runs the suite) and `clean install` (server.json's `uvx` launcher in a container with no Python and no C compiler). All nine are required on `main`. `test (3.14)` also runs but is not required. Every `setup-uv` step installs the uv pinned in `.tool-versions`. Runs on push to main and PRs.
- **release.yml**: triggered by `vX.Y.Z` tags. Tests on Python 3.12/3.13, builds wheel/sdist/`.mcpb`, pushes the signed GHCR image and the multi-arch `-passagemath` image, publishes to PyPI, then the MCP registry entry, then the GitHub release.
- **version-bump.yml**: manual; runs `scripts/bump_version.py` over every versioned file, re-locks, and pushes `release/vX.Y.Z`. It opens no PR (Actions may not create PRs here, and one opened with its token would start no CI): open it from the link in the run summary. It creates no tag: push `vX.Y.Z` yourself after the PR merges.
- Also: `audit`, `fuzz`, `codeql`, `scorecard`, `mutation`, `cli-nightly` (skips without API-key secrets), `paper`, `regenerate-export`, `claude-review`.

## Key Conventions

- Configure Git hooks after cloning: `git config core.hooksPath .githooks` (pre-push runs ruff).
- Update `README.md`, `USAGE.md`, and monitoring docs when changing CLI flags, security toggles, or observability.
- Use `interrupt_sage_session` to stop a long computation -- it keeps the session's variables. `cancel_sage_session` restarts the worker and discards them.
- Containerized workflows expect writable volumes for UID/GID 1001 (the `sage` user in SageMath 10.10).
