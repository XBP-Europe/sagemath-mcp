# SageMath MCP Server

<!-- mcp-name: io.github.XBP-Europe/sagemath-mcp -->

[![CI](https://github.com/XBP-Europe/sagemath-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/XBP-Europe/sagemath-mcp/actions/workflows/ci.yml)
[![CodeQL](https://github.com/XBP-Europe/sagemath-mcp/actions/workflows/codeql.yml/badge.svg)](https://github.com/XBP-Europe/sagemath-mcp/actions/workflows/codeql.yml)
[![Dependency audit](https://github.com/XBP-Europe/sagemath-mcp/actions/workflows/audit.yml/badge.svg)](https://github.com/XBP-Europe/sagemath-mcp/actions/workflows/audit.yml)
[![Fuzz](https://github.com/XBP-Europe/sagemath-mcp/actions/workflows/fuzz.yml/badge.svg)](https://github.com/XBP-Europe/sagemath-mcp/actions/workflows/fuzz.yml)
[![Release](https://img.shields.io/github/v/release/XBP-Europe/sagemath-mcp.svg)](https://github.com/XBP-Europe/sagemath-mcp/releases/latest)
[![PyPI](https://img.shields.io/pypi/v/sagemath-mcp.svg)](https://pypi.org/project/sagemath-mcp/)
[![conda-forge](https://img.shields.io/conda/vn/conda-forge/sagemath-mcp.svg)](https://anaconda.org/conda-forge/sagemath-mcp)
[![GHCR](https://img.shields.io/badge/GHCR-sagemath--mcp-blue?logo=github)](https://github.com/XBP-Europe/sagemath-mcp/pkgs/container/sagemath-mcp)
[![License](https://img.shields.io/github/license/XBP-Europe/sagemath-mcp.svg)](LICENSE)
[![Python](https://img.shields.io/pypi/pyversions/sagemath-mcp.svg)](https://pypi.org/project/sagemath-mcp/)
[![MCP](https://img.shields.io/badge/MCP-Model%20Context%20Protocol-purple)](https://modelcontextprotocol.io/)
[![FastMCP](https://img.shields.io/badge/FastMCP-4.2%2B-green.svg)](https://gofastmcp.com/)
[![SageMath](https://img.shields.io/badge/SageMath-11.0-orange)](https://www.sagemath.org/)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://docs.astral.sh/ruff/)
[![Typed](https://img.shields.io/badge/type--checked-mypy-blue)](https://mypy-lang.org/)
[![Coverage](https://img.shields.io/badge/coverage-100%25-brightgreen.svg)](https://github.com/XBP-Europe/sagemath-mcp/actions/workflows/ci.yml)
[![Sage doctests](https://img.shields.io/badge/Sage%20doctests-98.88%25%20accepted-brightgreen)](doctest-corpus-stats.md)
[![Downloads](https://img.shields.io/pypi/dm/sagemath-mcp.svg)](https://pypi.org/project/sagemath-mcp/)
[![MCP Registry](https://img.shields.io/badge/MCP%20Registry-listed-purple)](https://registry.modelcontextprotocol.io/)
[![Glama](https://glama.ai/mcp/servers/XBP-Europe/sagemath-mcp/badges/score.svg)](https://glama.ai/mcp/servers/XBP-Europe/sagemath-mcp)
[![Signed](https://img.shields.io/badge/images-cosign%20signed-blueviolet?logo=sigstore)](https://github.com/XBP-Europe/sagemath-mcp/blob/main/SECURITY.md#verifying-a-release)
[![Provenance](https://img.shields.io/badge/provenance-SLSA%20%2B%20SBOM%20attested-blueviolet?logo=github)](https://github.com/XBP-Europe/sagemath-mcp/blob/main/SECURITY.md#verifying-a-release)
[![PyPI attestations](https://img.shields.io/badge/PyPI-PEP%20740%20attested-blue?logo=pypi)](https://github.com/XBP-Europe/sagemath-mcp/blob/main/.github/workflows/release.yml)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/XBP-Europe/sagemath-mcp/badge)](https://scorecard.dev/viewer/?uri=github.com/XBP-Europe/sagemath-mcp)
[![DOI](https://img.shields.io/badge/DOI-10.5281%2Fzenodo.22939422-blue)](https://doi.org/10.5281/zenodo.22939422)
[![Dependabot](https://img.shields.io/badge/dependabot-enabled-025E8C?logo=dependabot)](https://github.com/XBP-Europe/sagemath-mcp/blob/main/.github/dependabot.yml)
[![Last commit](https://img.shields.io/github/last-commit/XBP-Europe/sagemath-mcp.svg)](https://github.com/XBP-Europe/sagemath-mcp/commits/main)

A [Model Context Protocol](https://modelcontextprotocol.io/) server that gives an
LLM a sandboxed mathematical subset of [SageMath](https://www.sagemath.org/) —
symbolic calculus, number theory, linear algebra, ODEs, plotting, combinatorics,
graphs, groups, elliptic curves, and more. Each MCP session gets a dedicated Sage
worker process, so variables, functions, and assumptions **persist across tool
calls**. It ships **40 MCP tools**, one of which — `verify_claim` — re-checks a
stated result through a proof ladder and answers `proved` / `refuted` /
`supported` / `undecided` with its evidence.

Caller code is **deny-by-default**: the full breadth of Sage mathematics is
reachable, but imports, the external CAS interfaces, and the file / display /
persistence primitives are not. The policy accepts **98.9% of the in-scope
examples among SageMath's own 440,856 documented doctests**
(4,290 in-scope refusals, every one attributed to a named rule; 98.9% of the
in-scope ones among 434,374 on the passagemath runtime) while refusing the rest — measured on every CI run (see [Security](#security)).

Full manual: **[USAGE.md](USAGE.md)** — the tools and their parameters, how code
is interpreted, and the security model in depth.

## Install & run

**Recommended — pip, with the [passagemath](https://github.com/passagemath/passagemath) Sage runtime:**

```bash
pip install "sagemath-mcp[passagemath]"    # on Python 3.12; ~1 GB, no Docker, no Sage build
sagemath-mcp                                             # stdio (default)
sagemath-mcp --transport streamable-http --port 8314    # HTTP on 127.0.0.1
```

or, with [uv](https://docs.astral.sh/uv/) and nothing installed permanently,
`uvx --python 3.12 --from "sagemath-mcp[passagemath]" sagemath-mcp`. This is the
route every client install below takes.

Use Python 3.12 for this extra; the `uvx` line asks for it, and uv downloads it
when the machine has none. 3.12 is the version CI tests it on, and the newest
for which every dependency ships a wheel: on 3.13 and later `memory-allocator`
is compiled from source, which needs a C compiler. Without `--python`, uv picks
its own newest Python (3.15 at the time of writing), and the install fails there.

passagemath is a pip-installable, modularized SageMath. `from sage.all import *`
and the worker run unmodified; the server detects the runtime at import and
loads the matching security artifacts, so the deny-by-default policy is
equivalent on both. It is pinned exactly (`passagemath-standard==10.8.17`) and
exercised by its own CI lane — the whole suite plus the doctest-corpus sweep
against the pin — so a pin bump is verified end to end before it ships. 10.8.12
to 10.8.14 passed that gate on first try; on 10.8.15 it caught a new CAS
interface, which the scrub now strips; 10.8.16 and 10.8.17 passed on first try again
([docs/passagemath_evaluation.md](docs/passagemath_evaluation.md)).
macOS and Linux; native Windows support is partial, so on Windows use the
container or WSL.

**A pip install runs with your own privileges.** The security policy refuses
code that reaches outside mathematics, but it is not an operating-system
boundary ([SECURITY.md](SECURITY.md#security-model)). That suits your own client
on your own machine. For untrusted input, a shared host or multi-tenant use, run
the container.

**For isolation — the container image (SageMath is baked in):**

```bash
docker run --rm \
  --read-only --tmpfs /tmp:rw,size=512m --tmpfs /home/sage/.sage:rw,size=256m,uid=1001,gid=1001,mode=0700 \
  --cap-drop ALL --security-opt no-new-privileges --pids-limit 256 --memory 4g \
  -p 127.0.0.1:8314:8314 \
  ghcr.io/xbp-europe/sagemath-mcp:latest
```

Those flags are the hardening the server expects; the port is published on
loopback deliberately — the server executes code and authenticates nobody.
`docker compose up --build` applies the same hardening from one reviewed file.
The server answers only requests addressed to `localhost`, `127.0.0.1` or the
address they arrived on, which is what keeps a DNS-rebinding page out. A
deployment reached by a DNS name lists it in `FASTMCP_HTTP_ALLOWED_HOSTS`, as a
JSON list; the Helm chart lists its service names and ingress hosts itself. See
[SECURITY.md](SECURITY.md).
Released images are signed with Cosign and carry SLSA provenance and an SPDX
SBOM as registry attestations; the PyPI files carry PEP 740 attestations.
[DISTRIBUTION.md](DISTRIBUTION.md#verifying-signatures-provenance-and-sboms)
shows how to verify each.

**On arm64 (Apple silicon, Graviton): the passagemath image.** The monolithic
image above is published for `linux/amd64` only, so on arm64 it runs under
emulation. The same server on the passagemath runtime ships as a native
`linux/amd64` + `linux/arm64` image, with the same hardening flags, UID and
security policy:

```bash
docker run --rm \
  --read-only --tmpfs /tmp:rw,size=512m --tmpfs /home/sage/.sage:rw,size=256m,uid=1001,gid=1001,mode=0700 \
  --cap-drop ALL --security-opt no-new-privileges --pids-limit 256 --memory 4g \
  -p 127.0.0.1:8314:8314 \
  ghcr.io/xbp-europe/sagemath-mcp:latest-passagemath
```

Every release tag has a `-passagemath` twin (`vX.Y.Z-passagemath`), each
architecture is smoke-tested natively before it is published, and the index is
signed and attested like the primary image. It is the optional image on amd64,
where the monolithic one stays primary.

**One click in a desktop MCP host (Claude Desktop and friends):** download
`sagemath-mcp-<version>.mcpb` from the
[latest release](https://github.com/XBP-Europe/sagemath-mcp/releases/latest) and
open it. The bundle is about 27 KB; your host installs the server *and*
a Sage runtime with uv on first launch, which is roughly a 1 GB download once.
macOS and Linux — native Windows is excluded because passagemath's Windows
support is partial. A bundle is a local install with your own privileges; for
untrusted or multi-tenant use run the container instead.

**With a Sage you already have (PyPI):**

```bash
pip install sagemath-mcp
sagemath-mcp                                             # stdio (default)
sagemath-mcp --transport streamable-http --port 8314    # HTTP on 127.0.0.1
```

This needs a working SageMath on the host: `sage` on your `PATH`, or in the same
environment as the server. A Sage inside a container is out of reach of a server
on the host; without a Sage of your own, use the `[passagemath]` extra above.

**From conda-forge (Linux and macOS, next to conda-forge's Sage):**

```bash
conda install -c conda-forge "sagemath-mcp>=0.16.0" sage
sagemath-mcp
```

The version floor matters, and without it the solver may pick an older
release. Releases before 0.16.0 lack critical security fixes: caller code
could choose the source Sage writes into Maxima, GAP, PARI, Singular and gp,
Sage evaluated caller strings as Python, and Maxima and GAP could start
programs and write files (REVIEW_ACTIONS items 125-127 and 129-131). Before
0.15.0 ordinary Sage objects could also write files wherever they were told or
paste caller text into `/bin/sh` (items 114, 116-121, 123 and 124), and before
0.14.0 caller code could use the PARI, GAP, Maxima and SymPy objects some
offered methods return (items 112 and 113).
Releases before 0.10.1 cannot even start a worker on
conda-forge's `sage` unless its environment is activated, which an MCP client
does not do. That `sage` is still 10.10, while the security artifacts are
generated from 11.0: on it the 25 names new in 11.0 (Ed25519, Twisted Edwards
curves, `root_sum`) are offered but do not exist, and everything else works
as on 11.0.

Source install, Docker Compose, and the Kubernetes Helm chart are in
**[USAGE.md](USAGE.md)**.

## Connect an MCP client

One command or one click each. Every route below installs a Sage runtime
alongside the server, so there is nothing else to set up.

[![Install in VS Code](https://img.shields.io/badge/VS_Code-Install_SageMath-0098FF?logo=visualstudiocode&logoColor=white)](https://insiders.vscode.dev/redirect?url=vscode%3Amcp%2Finstall%3F%257B%2522name%2522%253A%2522sagemath%2522%252C%2522command%2522%253A%2522uvx%2522%252C%2522args%2522%253A%255B%2522--python%2522%252C%25223.12%2522%252C%2522--from%2522%252C%2522sagemath-mcp%255Bpassagemath%255D%2522%252C%2522sagemath-mcp%2522%255D%257D)
[![Install in Cursor](https://img.shields.io/badge/Cursor-Install_SageMath-000000?logo=cursor&logoColor=white)](https://cursor.com/en/install-mcp?name=sagemath&config=eyJjb21tYW5kIjoidXZ4IiwiYXJncyI6WyItLXB5dGhvbiIsIjMuMTIiLCItLWZyb20iLCJzYWdlbWF0aC1tY3BbcGFzc2FnZW1hdGhdIiwic2FnZW1hdGgtbWNwIl19)

**Claude Desktop** — download `sagemath-mcp-<version>.mcpb` from the
[latest release](https://github.com/XBP-Europe/sagemath-mcp/releases/latest) and
open it. One click, no config file.

**Claude Code** — as a plugin from this repository's marketplace, inside a session:

```
/plugin install sagemath-mcp --marketplace XBP-Europe/sagemath-mcp
```

or as a plain MCP server:

```bash
claude mcp add sagemath -- uvx --python 3.12 --from "sagemath-mcp[passagemath]" sagemath-mcp
```

**Gemini CLI** — the repository is itself an extension:

```bash
gemini extensions install https://github.com/XBP-Europe/sagemath-mcp
```

**Codex CLI**

```bash
codex mcp add sagemath -- uvx --python 3.12 --from "sagemath-mcp[passagemath]" sagemath-mcp
```

Then ask for some mathematics — the [examples below](#try-it) are a good start.

Three things worth knowing. These need [uv](https://docs.astral.sh/uv/) on your
PATH, and the first launch downloads about 1 GB of Sage wheels, cached
afterwards. Already have `sage`? Drop `[passagemath]` from the specification and
it will use yours. Installed from conda-forge? Register the environment's own
executable, for example `claude mcp add sagemath -- ~/miniforge3/envs/sage/bin/sagemath-mcp`;
it finds the `sage` beside it without the environment being activated. And an install of any of these runs with your own privileges;
for untrusted or shared use, run the container and point the client at it.

Pinning a release, HTTP transport and the full client reference are in
[USAGE.md](USAGE.md#integrating-with-mcp-clients).

## Try it

Prompts a client can run once the server is connected:

- **Damped harmonic oscillator** — "Solve `x'' + 2·x' + 5·x = 0` with
  `x(0)=1`, `x'(0)=0`, then verify the solution satisfies the ODE."
- **General relativity** — "On the hyperbolic upper half-plane with metric
  `(dx² + dy²)/y²`, compute the Ricci scalar and confirm it is a constant
  negative curvature."
- **Coupled two-tank system** — "Solve the linear ODE system for two mixing
  tanks, then take the long-term limit of each concentration."

Each builds an object once and explores it across calls — the case for
`evaluate_sage` and its persistent session.

## The 40 tools

The math tools use SageMath as the backend; parameters and examples for the
most-used ones are in **[USAGE.md](USAGE.md#tool-reference)**.

| Category | Tools |
|----------|-------|
| **Core execution** | `evaluate_sage`, `evaluate_sage_streaming` |
| **Verification** | `verify_claim` |
| **Calculus** | `differentiate_expression`, `integrate_expression`, `limit_expression`, `series_expansion` |
| **Algebra** | `solve_equation`, `simplify_expression`, `expand_expression`, `factor_expression`, `calculate_expression`, `symbolic_sum` |
| **Linear algebra** | `matrix_multiply`, `matrix_operation` |
| **Differential equations** | `solve_ode` |
| **Number theory** | `number_theory_operation` |
| **Combinatorics** | `combinatorics_operation` |
| **Graph / group theory** | `graph_operation`, `group_operation` |
| **Elliptic curves / coding** | `elliptic_curve_operation`, `coding_theory_operation` |
| **Polynomials / boolean / geometry** | `polynomial_ring_operation`, `boolean_algebra_operation`, `geometry_operation` |
| **Statistics / probability** | `statistics_summary`, `distribution_operation` |
| **Visualization** | `plot_expression`, `plot3d_expression`, `plot_multi_expression` |
| **Numeric methods / vector calculus** | `find_root`, `vector_calculus_operation` |
| **Session control** | `reset_sage_session`, `interrupt_sage_session`, `cancel_sage_session` |
| **Named workspaces** | `start_sage_session`, `list_sage_sessions`, `stop_sage_session` |
| **Diagnostics** | `check_sage_health`, `lookup_sage_doc` |

Plus HTTP `/health` and `/ready` endpoints and 3 MCP resources (session
snapshots, monitoring metrics, doc links). Prefer `interrupt_sage_session` over
`cancel_sage_session` — it stops a computation while keeping the session's
variables.

## How it works

```
┌─────────────────────────────────────────────────────────────┐
│  MCP Client (Claude Desktop, Gemini CLI, Codex CLI, ...)    │
└───────────────────────────┬─────────────────────────────────┘
                            │  MCP protocol (stdio or HTTP)
                            ▼
┌─────────────────────────────────────────────────────────────┐
│  app.py + tools/ --- FastMCP 4.x                            │
│  ┌─────────────┐  ┌──────────────┐                          │
│  │ 40 MCP Tools│  │ 3 Resources  │   manager.py routes each │
│  └─────────────┘  └──────────────┘   client to its worker   │
└───────────────────────────┬─────────────────────────────────┘
                            ▼   one subprocess per session
┌─────────────────────────────────────────────────────────────┐
│  _sage_worker.py --- allowlist.py + security.py             │
│  AST validation, then exec() in a persistent namespace      │
│  (vars, functions and classes survive across calls)         │
└─────────────────────────────────────────────────────────────┘
```

**Request flow:** MCP client → a tool in `tools/` →
`SageSessionManager.get()` → `SageSession.evaluate()` → JSON request to
the `_sage_worker.py` subprocess → AST validation → `exec()` in the persistent
namespace → JSON response.

- **Process isolation** — each session runs Sage in its own subprocess; a crash
  or timeout in one cannot affect another.
- **Stateful sessions** — variables, functions, and assumptions persist across
  calls, enabling multi-step workflows.
- **Deny-by-default** — a name is refused unless the generated allowlist offers
  it or the caller's own code bound it. A helper a future SageMath adds is
  refused until someone reviews it, rather than reachable the day it lands.

## Security

The AST validator is **defence in depth against accidents and casual misuse — it
is not a boundary against determined adversarial code.** **The container is the
security boundary.** The server has **no authentication**, so every default is
loopback: `--host` defaults to `127.0.0.1`, the default transport is stdio, and
Compose / Helm keep the endpoint off the network. Put something that
authenticates in front of it before exposing it.

What the policy enforces: an **allowlist** (caller code may read only a name the
server offers or the caller itself bound); **no imports** by default; `eval` /
`exec` / `compile` and runtime string evaluation blocked; dunder access blocked;
the external CAS interfaces and every file / network / persistence primitive
removed from the namespace, by provenance rather than by name; and the `sage`
package tree closed to caller code, so a helper is reached by its own name or
not at all. The container adds
a read-only root, dropped capabilities, `no-new-privileges`, the default
seccomp profile, and memory ceilings. Compose adds a fork (PID) ceiling;
Kubernetes has no per-pod equivalent in the pod spec, so on the chart that is
the node's `podPidsLimit` rather than something the chart can set.

Full threat model and the complete blocked / allowed tables:
**[SECURITY.md](SECURITY.md)** and
[USAGE.md § Security model](USAGE.md#security-model).

## Docs & more

- **[USAGE.md](USAGE.md)** — the full manual: every tool, how code is
  interpreted, deployment, and the security model.
- **[docs/mcp_quickstart.md](docs/mcp_quickstart.md)** — a first-session walk-through.
- **[CHANGELOG.md](CHANGELOG.md)** · **[ROADMAP.md](ROADMAP.md)** ·
  **[CONTRIBUTING.md](CONTRIBUTING.md)** · **[SECURITY.md](SECURITY.md)** ·
  **[SUPPORT.md](SUPPORT.md)** — what "supported" means, release cadence,
  where to ask. **[PRIVACY.md](PRIVACY.md)** — what the server keeps (nothing
  leaves the machine it runs on).

## Requirements

Python 3.12+ and a SageMath runtime (the container image bundles SageMath 11.0;
otherwise `sage` on `PATH`, or the `[passagemath]` extra). Built on
[FastMCP 4.x](https://gofastmcp.com/).

## Contributing

Issues and pull requests welcome — see [CONTRIBUTING.md](CONTRIBUTING.md). Run
`make lint`, `make typecheck` and `make test` before pushing
(`git config core.hooksPath .githooks` wires the pre-push check). Roadmap and open work: [ROADMAP.md](ROADMAP.md).
Questions go to [GitHub Discussions](https://github.com/XBP-Europe/sagemath-mcp/discussions);
[SUPPORT.md](SUPPORT.md) says what to expect.

## Citing

If this server is part of published work, cite it via
[CITATION.cff](CITATION.cff) — GitHub renders it as *Cite this repository* in the
sidebar, with APA and BibTeX. Cite SageMath itself as well; it does the
mathematics.

## License

MIT — see [LICENSE](LICENSE). SageMath itself is GPL-2.0-or-later and is used as a
separate runtime; no SageMath source is redistributed in this repository.
