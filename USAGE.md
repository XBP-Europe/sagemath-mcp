# SageMath MCP Server Usage Guide

## Prerequisites
- Python 3.12+. [uv](https://docs.astral.sh/uv/) is the easiest way to run the
  server (`curl -LsSf https://astral.sh/uv/install.sh | sh`); `uvx` needs no
  install step.
- A Sage runtime the server can start. The recommended one is the
  `[passagemath]` extra, which installs it next to the server (macOS and Linux,
  ~1 GB, pinned to a release this project's CI verifies):
  ```bash
  pip install "sagemath-mcp[passagemath]"    # on Python 3.12
  # or, without installing: uvx --python 3.12 --from "sagemath-mcp[passagemath]" sagemath-mcp
  ```
  Python 3.12 is what CI tests the extra on. On 3.13 and later one of its
  dependencies has no wheel and needs a C compiler; uv's own default Python is
  newer still, so keep `--python 3.12` in the `uvx` line.
  A pip install runs with your own privileges; for untrusted input or a shared
  host, run the container image instead (below, and in the README).
- Or install the server and Sage together from conda-forge (Linux and macOS):
  `conda install -c conda-forge "sagemath-mcp>=0.16.0" sage`. Keep the floor --
  releases before 0.16.0 lack critical security fixes (REVIEW_ACTIONS
  items 125-127 and 129-131, before 0.15.0 items 114, 116-121, 123 and 124,
  and before 0.14.0 items 112 and 113), and
  releases before 0.10.1 cannot start a worker on
  conda-forge's `sage` unless its environment is activated, which an MCP
  client does not do.
  conda-forge's `sage` is still 10.10, while the allowlist is generated from
  11.0: on 10.10 the 25 names new in 11.0 are offered but do not exist.
- Or a `sage` you already have, on your `PATH` or in the server's own
  environment. Prefer 11.0: the set of names callers may use is generated from
  a specific SageMath and baked into the package, so a different release can
  offer names this build does not admit.
- A Sage inside a container is out of reach of a server on the host. `make
  sage-container` starts the Sage container the integration tests run in; it is
  a development fixture, not a runtime.
- `docker compose up --build` (or `docker-compose up --build` on Compose v1) launches the bundled stack on `http://127.0.0.1:8314/mcp` using the
  non-root `sage` user (UID/GID 1001). The project directory is mounted
  **read-only**, so it needs no ownership change — do not `chown -R` your
  checkout.
- To deploy to Kubernetes, use the Helm chart in `charts/sagemath-mcp` and set
  `image.tag` to a released version (non-root execution is enforced by default).

## Installing Dependencies
In a checkout:
```bash
uv pip install -e '.[cli,passagemath]'
```
This installs the MCP server, the `mcp` CLI helpers and the passagemath Sage
runtime. Leave out `passagemath` if the server should use a Sage you already have.

## Running the Server
### StdIO Transport (local development)
```bash
uv run sagemath-mcp
```
This exposes the server over stdio and is suitable for tools like Claude Desktop configured with `"command": "uv", "args": ["run", "sagemath-mcp"]`.

### HTTP / Streamable Transport (recommended for streaming + cancellation)
```bash
uv run sagemath-mcp --transport streamable-http --host 127.0.0.1 --port 8314
```
Inside a Sage container, run the module on Sage's Python, which is what the
image's entrypoint does:
```bash
sage -python -m sagemath_mcp.server --transport streamable-http --host 0.0.0.0 --port 8314
```
> `--host 0.0.0.0` is correct **inside a container**, where it means "listen on
> the container's interfaces" and the published port decides who can reach it.
> Do not use it on a host: the server evaluates code and has no authentication
> by default, so binding every interface exposes an unauthenticated evaluator to
> the network. The bundled compose file publishes to `127.0.0.1` for the same
> reason.
The server advertises its MCP endpoint at `http://HOST:PORT/mcp`.

#### Command-line options

| Flag | Default | What it does |
| --- | --- | --- |
| `--transport` | `stdio` | `stdio`, `streamable-http` (`http` is the same), or the legacy `sse`. |
| `--host` | `127.0.0.1` | Interface the HTTP transports bind. |
| `--port` | `8314` | Port the HTTP transports listen on. |
| `--path` | `/mcp` (`/sse` for `sse`) | URL path of the MCP endpoint on the HTTP transports. |
| `--log-level` | `INFO` | Root logging level. |

#### Optional bearer-token authentication

No auth is the deliberate default (the container is the boundary — see
[SECURITY.md](SECURITY.md)). If you front the HTTP endpoint on a network, set a
shared secret and every MCP request must then present it:

```bash
export SAGEMATH_MCP_HTTP_AUTH_TOKEN="$(openssl rand -hex 32)"
uv run sagemath-mcp --transport streamable-http --host 0.0.0.0 --port 8314
# clients send:  Authorization: Bearer <that token>
```

The token is compared in constant time and never logged. The `/health` and
`/ready` probes stay open so a load balancer can reach them. It is a single
shared secret — an API key, not an OAuth server, and not a substitute for the
container boundary or TLS. Leave `SAGEMATH_MCP_HTTP_AUTH_TOKEN` unset to keep the
endpoint open; the server logs a warning if it binds a non-loopback host with no
token.

## Available Tools & Resources (40 tools, 3 resources)

All math tools use **SageMath** as the computation backend.

| Name | Backend | Description |
| --- | --- | --- |
| `evaluate_sage` | Sage | Execute SageMath code (the sandbox's mathematical subset) within a persistent session; supports `timeout`, `want_latex`, `capture_stdout`. Specialized tools evaluate in a fresh namespace, so multi-step work that reuses variables belongs here. |
| `evaluate_sage_streaming` | Sage | Like `evaluate_sage` but emits stdout as best-effort progress events for real-time display. A stalled receiver does not hold the completed result; captured stdout remains subject to `SAGEMATH_MCP_MAX_STDOUT`. |
| `calculate_expression` | Sage | Evaluate a Sage expression and return string/numeric results. |
| `solve_equation` | Sage | Solve a single equation or a system of equations for one or more variables. |
| `differentiate_expression` | Sage | Symbolic differentiation of any order (set `order` for higher-order derivatives). |
| `integrate_expression` | Sage | Indefinite or definite integration (pass `lower_bound`/`upper_bound` for definite integrals). |
| `simplify_expression` | Sage | Simplify a mathematical expression via Sage's `simplify()`. |
| `expand_expression` | Sage | Expand products, powers, and identities in an expression. |
| `factor_expression` | Sage | Factor a symbolic expression or integer. |
| `limit_expression` | Sage | Compute limits with optional one-sided direction (`plus`/`minus`). |
| `series_expansion` | Sage | Taylor / Laurent series expansion around a point with configurable order. |
| `symbolic_sum` | Sage | Symbolic summation and products (finite and infinite series). |
| `matrix_multiply` | Sage | Multiply two matrices (nested list input) and return the product. |
| `matrix_operation` | Sage | Determinant, inverse, eigenvalues, rank, RREF, or transpose of a matrix. |
| `solve_ode` | Sage | Solve ordinary differential equations via Sage's `desolve()`. |
| `number_theory_operation` | Sage | Primality testing, integer factoring, next prime, GCD, LCM. |
| `combinatorics_operation` | Sage | Binomial, permutations, combinations, partitions, factorial, Catalan, Fibonacci, Bell. |
| `statistics_summary` | Sage | Compute population & sample mean/variance/std-dev plus min/max. |
| `distribution_operation` | Sage | Probability distributions: normal, exponential, Poisson, chi-squared, Student-t, uniform, beta, gamma. |
| `plot_expression` | Sage | Render a 2D plot and return it as MCP image content (PNG or SVG via `image_format`) the client displays inline. |
| `plot3d_expression` | Sage | Render a 3D surface plot and return it as MCP image content the client displays inline. |
| `plot_multi_expression` | Sage | Overlay multiple functions in a single 2D plot. |
| `find_root` | Sage | Numeric root-finding in an interval via Sage's `find_root()`. Accepts an expression or an equation (`E - 0.6*sin(E) = 0.75`). |
| `verify_claim` | Sage | Independently re-check a stated claim (`sin(x)^2 + cos(x)^2 == 1`) through a proof ladder: symbolic prover, exact difference, exact algebraic arithmetic, certified intervals, numeric sampling. Answers `proved`, `refuted`, `supported` or `undecided`, always with its evidence. |
| `vector_calculus_operation` | Sage | Gradient, divergence, curl, Laplacian on scalar/vector fields. |
| `graph_operation` | Sage | Named graphs and adjacency dicts; chromatic number, connectivity, planarity, diameter, shortest path. |
| `group_operation` | Sage | Symmetric, dihedral, cyclic, alternating groups; order, abelian/cyclic test, center order, conjugacy class count, exponent. |
| `elliptic_curve_operation` | Sage | Rank, torsion, discriminant, j-invariant, conductor, generators. |
| `coding_theory_operation` | Sage | Hamming, Reed-Solomon codes; length, dimension, minimum distance, generator matrix, rate. |
| `boolean_algebra_operation` | Sage | Boolean polynomial ring; evaluate, variables, degree, zero/one test. |
| `polynomial_ring_operation` | Sage | Groebner bases, ideal dimension/variety, reduction, Groebner test. |
| `geometry_operation` | Sage | Distance, polygon area, polytope volume, convex hull vertices, convexity test via `Polyhedron`. |
| `interrupt_sage_session` | Worker | Interrupt a running computation **and keep the variables defined so far**. Prefer this over cancelling. |
| `cancel_sage_session` | Worker | Cancel the active computation and restart the underlying worker, discarding its variables. |
| `reset_sage_session` | Worker | Clear the session state without cancelling a running job. |
| `start_sage_session` | Worker | Start a **named workspace** with its own independent variables, and return a portable `workspace_token`: an unguessable bearer handle that reaches the same workspace across reconnects when passed as `session`. Keep it secret. |
| `list_sage_sessions` | Worker | List the named workspaces belonging to this client. |
| `stop_sage_session` | Worker | Stop a named workspace and release its worker. |
| `check_sage_health` | Worker | Probe readiness: spins up (or reuses) the workspace worker, evaluates `1+1`, reports `ok`/latency instead of erroring. |
| `lookup_sage_doc` | Server | Documentation links for a SageMath name, plus whether this server offers it to caller code. |
| `resource://sagemath/session/{scope}` | Server | Inspect your own workspaces (`scope=all`, or a workspace name). |
| `resource://sagemath/monitoring/{scope}` | Server | Fetch evaluation metrics (`scope=metrics` or `all`). |
| `resource://sagemath/docs/{scope}` | Server | Retrieve SageMath documentation links (`scope=all`, `reference`, `tutorial`). |
| `/health` | Server | HTTP liveness endpoint: 200 while the process is up and answering. Deliberately shallow — does not touch a Sage worker, so a busy backend does not restart the pod. |
| `/ready` | Server | HTTP readiness endpoint: evaluates `1+1` on the backend and returns 200 only when it computes correctly, 503 otherwise. This is the probe a Service should gate traffic on. |

The `resource://sagemath/docs/{scope}` resource returns links into the upstream
SageMath manual, which is the authoritative copy and always current.

Refer to [MONITORING.md](MONITORING.md) for details on exporting metrics to Prometheus or other dashboards.
For container deployments, scrape metrics from whichever service (compose or Helm) exposes
`resource://sagemath/monitoring/metrics` through your MCP client.

## Tool reference

Parameters and behaviour of the most-used tools, grouped by domain. The table
above lists all 40; a tool without a section here is described by its own
schema, which every MCP client shows. `evaluate_sage` is first because it is
the one that carries session state.

### `evaluate_sage` --- Open-Ended SageMath Execution

Executes SageMath code — the mathematical subset the sandbox permits (see [Security model](#security-model)) — inside a persistent worker process. Variables, functions, classes, and assumptions defined in one call survive into subsequent calls within the same MCP session.

Its own tool description calls it a **LAST RESORT**, and for a single self-contained calculation a specialized tool is better: it validates arguments and returns a typed result. But that steer has one important exception. The specialized tools evaluate their input in a **fresh namespace** and cannot see variables you assigned with `evaluate_sage` — so any workflow that builds an object once and then explores it (a graph and its invariants, a number field, a polynomial ideal, a matrix decomposition) belongs in `evaluate_sage`, across as many calls as it takes. Persistent state is the reason to reach for it, not a reason to avoid it.

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `code` | `string` | *required* | SageMath code to execute. Multi-line strings are supported. |
| `want_latex` | `bool` | `false` | When `true`, the server generates a LaTeX representation of the final expression result (if one exists) via Sage's `latex()` function. Returned in the `latex` field. |
| `capture_stdout` | `bool` | `true` | When `true`, any output from `print()` statements is captured and returned in the `stdout` field. Set to `false` for faster execution when stdout is not needed. |
| `timeout` | `float` | `null` | Override the per-evaluation timeout in seconds. If omitted, the global default (`SAGEMATH_MCP_EVAL_TIMEOUT`, 30 s) applies. Must be > 0. |

**Returns** an `EvaluateResult` object:

| Field | Type | Description |
|-------|------|-------------|
| `result_type` | `"expression"` or `"statement"` | `"expression"` when the code ends with an expression whose value is captured; `"statement"` when it ends with an assignment or side effect. |
| `result` | `string` or `null` | The `repr()` of the final expression value, or `null` for statement-type code. |
| `latex` | `string` or `null` | LaTeX representation of the result (only when `want_latex=true` and the result is non-null). |
| `stdout` | `string` | Captured stdout output (empty string if nothing was printed or `capture_stdout=false`). Truncated to `SAGEMATH_MCP_MAX_STDOUT` characters and an internal limit of 2 MiB of JSON-encoded output. |
| `elapsed_ms` | `float` | Wall-clock execution time in milliseconds. |

**Behavior details:**

- While code is running, the server emits **progress heartbeats** roughly every 1.5 seconds so clients can display activity indicators.
- Captured stdout includes an `[output truncated]` marker when it reaches a limit. Worker responses above 6 MiB return an error; the session remains available.
- If the evaluation exceeds the timeout, the worker process is restarted and a `TimeoutError` is raised. All session state from prior calls is lost.
- If the startup code (`from sage.all import *` by default) failed when the worker launched, every subsequent `evaluate_sage` call returns a clear `StartupError` instead of a confusing NameError.
- **Caller code is checked against an allowlist**, so a name works only if SageMath preloads it for mathematics, it is a safe builtin, or your own code defined it — including earlier in the same session. Anything else is refused, and the message names the fix where there is one: a name models tend to invent (`isprime`, `partitions`, `symbols`, `bessel_J_zeros`) is answered with the SageMath spelling, and a runtime error with a Sage-specific cause carries a hint — a Python `float` from `numerical_integral` has no `.n()` (wrap it in `N(...)`), `QQ('1e-3')` does not parse scientific notation (use `RR('1e-3')`), and a 53-bit value cannot yield 20 digits (compute at higher precision from the start). The AST validator runs on top of that (see [Security model](#security-model)).
- **`x`, `y`, `z` and `t` are predefined**, and `evaluate_sage` auto-declares any other symbol-shaped name (`w`, `x_2`, `alpha`) as a symbol the way SageMath's SR does — so `w^2 + 1` just works. The shape is narrow and typo-guarded: a multi-letter name like `sinn` stays an error, and a name you assigned earlier keeps its value.
- **A variable the session lost is refused by name.** A timeout, `cancel_sage_session`, a crash and idle culling discard the session's variables. A snippet that later reads one fails with a `NameError` that names it and what discarded it, instead of running with the name's fresh meaning: a symbol for `w`, Euler's number for `e`. An example: "'w' held a value earlier in this session, but the session lost its variables when a timeout restarted the worker. Assign it again before using it." Assigning it again clears the refusal. A name that held only its own symbol (`a = var('a')`) is not recorded. `reset_sage_session` records nothing, because a reset is requested.
- Indentation shared by every line is stripped before parsing, so a snippet pasted out of a markdown block is accepted rather than failing as a syntax error.

**Domain-specific examples** (these are included in the tool description LLMs see):

| Domain | Example Sage code |
|--------|------------------|
| Combinatorics | `binomial(10, 3)`, `Permutations(4).cardinality()`, `Combinations([1,2,3,4], 2).list()` |
| Graph theory | `G = graphs.PetersenGraph(); G.chromatic_number()` |
| Number theory | `prime_range(100)`, `euler_phi(60)`, `continued_fraction(pi, nterms=10)` |
| Geometry | `polytopes.cube().volume()`, `EllipticCurve([0,0,1,-1,0]).rank()` |
| Probability | `RealDistribution('gaussian', 1).cum_distribution_function(1.96)` |
| Group theory | `SymmetricGroup(5).order()`, `AlternatingGroup(4).is_abelian()` |
| Polynomial rings | `R.<a,b> = PolynomialRing(QQ); (a+b)^3` |
| Coding theory | `codes.HammingCode(GF(2), 3).minimum_distance()` |

**Stateful multi-step workflow:**

```
> evaluate_sage(code="var('a'); f = (a + 1)^5")
  result_type: "statement", result: null

> evaluate_sage(code="expand(f)")
  result_type: "expression", result: "a^5 + 5*a^4 + 10*a^3 + 10*a^2 + 5*a + 1"

> evaluate_sage(code="diff(f, a, 2)")
  result_type: "expression", result: "20*(a + 1)^3"
```

---

### Calculus Tools

#### `differentiate_expression`

Compute the symbolic derivative of an expression. Calls Sage's `diff(expr, var, order)` internally.

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `expression` | `string` | *required* | The expression to differentiate (e.g. `"sin(x)*e^x"`, `"x^3 + 2*x"`). |
| `variable` | `string` | `"x"` | The variable to differentiate with respect to. |
| `order` | `int` (>= 1) | `1` | Differentiation order. `1` = first derivative, `2` = second derivative, etc. |

**Returns:** `{"derivative": "...", "order": N}`

```
> differentiate_expression(expression="x^5", variable="x", order=3)
  {"derivative": "60*x^2", "order": 3}

> differentiate_expression(expression="sin(x)*cos(x)")
  {"derivative": "cos(x)^2 - sin(x)^2", "order": 1}
```

#### `integrate_expression`

Compute indefinite or definite integrals. Calls Sage's `integrate()` function.

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `expression` | `string` | *required* | The expression to integrate. |
| `variable` | `string` | `"x"` | The integration variable. |
| `lower_bound` | `string` or `null` | `null` | Lower bound for definite integrals. Accepts symbolic values like `"0"`, `"-oo"` (negative infinity), or expressions like `"-pi"`. |
| `upper_bound` | `string` or `null` | `null` | Upper bound for definite integrals. Accepts `"1"`, `"oo"` (infinity), `"pi/2"`, etc. |

Bounds may also be free symbols, so `upper_bound="a"` integrates to a symbolic limit.
Names Sage already defines keep their meaning: `e`, `pi` and `oo` are the constants,
not new variables.

Both `lower_bound` and `upper_bound` must be provided together for a definite integral, or both omitted for an indefinite integral. Providing only one raises an error.

**Returns:** `{"integral": "...", "definite": true/false}`

```
> integrate_expression(expression="x^2")
  {"integral": "1/3*x^3", "definite": false}

> integrate_expression(expression="x^2", lower_bound="0", upper_bound="1")
  {"integral": "1/3", "definite": true}

> integrate_expression(expression="e^(-x^2)", lower_bound="-oo", upper_bound="oo")
  {"integral": "sqrt(pi)", "definite": true}

> integrate_expression(expression="x", lower_bound="0", upper_bound="a")
  {"integral": "1/2*a^2", "definite": true}
```

#### `limit_expression`

Compute the limit of an expression as a variable approaches a point. Calls Sage's `limit()` function.

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `expression` | `string` | *required* | The expression to take the limit of. |
| `variable` | `string` | `"x"` | The variable approaching the point. |
| `point` | `string` | `"0"` | The point to approach. Use `"oo"` for positive infinity, `"-oo"` for negative infinity, or any symbolic expression. |
| `direction` | `string` or `null` | `null` | One-sided limit direction: `"plus"` (approach from the right, x -> a+), `"minus"` (approach from the left, x -> a-), or `null` for both sides. |

**Returns:** `{"limit": "..."}`

```
> limit_expression(expression="sin(x)/x", point="0")
  {"limit": "1"}

> limit_expression(expression="1/x", point="0", direction="plus")
  {"limit": "+Infinity"}

> limit_expression(expression="(1 + 1/n)^n", variable="n", point="oo")
  {"limit": "e"}
```

#### `series_expansion`

Compute a Taylor or Laurent series expansion around a point. Calls Sage's `.series()` method.

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `expression` | `string` | *required* | The expression to expand. |
| `variable` | `string` | `"x"` | The expansion variable. |
| `point` | `string` | `"0"` | Center of the expansion (Maclaurin series when `"0"`). |
| `order` | `int` (>= 1) | `6` | Number of terms in the expansion. |

**Returns:** `{"series": "...", "point": "...", "order": N}`

```
> series_expansion(expression="e^x", order=5)
  {"series": "1 + x + 1/2*x^2 + 1/6*x^3 + 1/24*x^4 + O(x^5)", "point": "0", "order": 5}

> series_expansion(expression="1/(1-x)", point="0", order=4)
  {"series": "1 + x + x^2 + x^3 + O(x^4)", "point": "0", "order": 4}
```

---

### Algebra & Simplification Tools

#### `solve_equation`

Solve a single equation or a system of simultaneous equations. Calls Sage's `solve()` function. Equations are parsed by splitting on `=`: the string `"x^2 - 1 = 0"` becomes the Sage equation `x^2 - 1 == 0`.

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `equation` | `string` or `list[string]` | *required* | A single equation string (e.g. `"x^2 - 1 = 0"`) or a list of equations for systems (e.g. `["x + y = 3", "x - y = 1"]`). If no `=` is present, the expression is solved as `expr = 0`. |
| `variable` | `string` or `list[string]` | `"x"` | Variable(s) to solve for. Use a list for systems (e.g. `["x", "y"]`). |

**Returns:** `{"solutions": [...]}`

```
> solve_equation(equation="x^2 - 5*x + 6 = 0")
  {"solutions": ["x == 2", "x == 3"]}

> solve_equation(equation=["x + y = 10", "x - y = 2"], variable=["x", "y"])
  {"solutions": [[x == 6, y == 4]]}

> solve_equation(equation="sin(x) = 1/2", variable="x")
  {"solutions": ["x == 1/6*pi"]}
```

#### `simplify_expression`

Apply Sage's `simplify()` function to reduce a symbolic expression to a simpler form.

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `expression` | `string` | *required* | The expression to simplify. |

**Returns:** `{"simplified": "..."}`

```
> simplify_expression(expression="(x^2 - 1)/(x - 1)")
  {"simplified": "x + 1"}

> simplify_expression(expression="sin(x)^2 + cos(x)^2")
  {"simplified": "1"}
```

#### `expand_expression`

Expand products, powers, and trigonometric/logarithmic identities using Sage's `expand()`.

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `expression` | `string` | *required* | The expression to expand. |

**Returns:** `{"expanded": "..."}`

```
> expand_expression(expression="(x + 1)^3")
  {"expanded": "x^3 + 3*x^2 + 3*x + 1"}

> expand_expression(expression="(a + b)*(a - b)")
  {"expanded": "a^2 - b^2"}
```

#### `factor_expression`

Factor a symbolic expression or integer using Sage's `factor()`.

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `expression` | `string` | *required* | The expression to factor. Can be a polynomial (e.g. `"x^2 - 1"`) or an integer (e.g. `"60"`). |

**Returns:** `{"factored": "..."}`

```
> factor_expression(expression="x^3 - 1")
  {"factored": "(x - 1)*(x^2 + x + 1)"}

> factor_expression(expression="60")
  {"factored": "2^2 * 3 * 5"}
```

#### `calculate_expression`

Evaluate a symbolic expression and return both its string representation and numeric value (when possible). Uses Sage's `sage_eval()` internally with pre-declared variables `x, y, z, t`.

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `expression` | `string` | *required* | The expression to evaluate. |

**Returns:** `{"string": "...", "numeric": float}` --- the `numeric` field is omitted when the expression cannot be converted to a float.

```
> calculate_expression(expression="factorial(10)")
  {"string": "3628800", "numeric": 3628800.0}

> calculate_expression(expression="sqrt(2)")
  {"string": "sqrt(2)", "numeric": 1.4142135623730951}

> calculate_expression(expression="pi")
  {"string": "pi", "numeric": 3.141592653589793}
```

---

### Linear Algebra Tools

#### `matrix_multiply`

Multiply two matrices over the Symbolic Ring (`SR`). Input matrices are nested lists of numbers.

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `matrix_a` | `list[list[number \| string]]` | *required* | Left matrix (rows of numbers). Integers stay exact; pass values from 2^53 up as decimal strings. |
| `matrix_b` | `list[list[number \| string]]` | *required* | Right matrix (rows of numbers). |

**Returns:** `{"product": [[...], ...]}` --- entries are floats when real, strings otherwise.

```
> matrix_multiply(matrix_a=[[1, 2], [3, 4]], matrix_b=[[5, 6], [7, 8]])
  {"product": [[19.0, 22.0], [43.0, 50.0]]}
```

#### `matrix_operation`

Perform a single matrix operation. Supports six operations on matrices over the Symbolic Ring.

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `matrix` | `list[list[number \| string]]` | *required* | Input matrix as nested list of numbers. Integers stay exact; pass values from 2^53 up as decimal strings. |
| `operation` | `string` | *required* | One of: `"determinant"`, `"inverse"`, `"eigenvalues"`, `"rank"`, `"rref"`, `"transpose"`. |

**Returns:** `{"operation": "...", "result": ...}` --- result type varies by operation:

| Operation | Result type | Description |
|-----------|------------|-------------|
| `determinant` | `float` or `string` | Scalar determinant value. |
| `inverse` | `list[list[float]]` | The inverse matrix (error if singular). |
| `eigenvalues` | `list[float]` | List of eigenvalues (with multiplicity). |
| `rank` | `int` | Matrix rank. |
| `rref` | `list[list[float]]` | Reduced row echelon form. |
| `transpose` | `list[list[float]]` | Transposed matrix. |

```
> matrix_operation(matrix=[[1, 2], [3, 4]], operation="determinant")
  {"operation": "determinant", "result": -2.0}

> matrix_operation(matrix=[[2, 1], [1, 2]], operation="eigenvalues")
  {"operation": "eigenvalues", "result": [3.0, 1.0]}

> matrix_operation(matrix=[[1, 2, 3], [0, 1, 4], [5, 6, 0]], operation="inverse")
  {"operation": "inverse", "result": [[-24.0, 18.0, 5.0], [20.0, -15.0, -4.0], [-5.0, 4.0, 1.0]]}

> matrix_operation(matrix=[[1, 2], [3, 6]], operation="rank")
  {"operation": "rank", "result": 1}
```

---

### Differential Equations

#### `solve_ode`

Solve an ordinary differential equation using Sage's `desolve()`. The equation is specified as a string using Sage's `diff()` notation. The solver returns a general solution with arbitrary constants (`_C`, `_K1`, `_K2`, etc.).

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `equation` | `string` | *required* | The ODE as a string. Use `diff(y(x),x)` for y', `diff(y(x),x,x)` for y'', etc. Include `= 0` or `= rhs` to specify the equation. |
| `function` | `string` | `"y"` | Name of the dependent function being solved for. |
| `variable` | `string` | `"x"` | Name of the independent variable. |

The dependent function may be written either applied (`diff(y(x), x) + y(x)`) or bare
(`diff(y, x) + y`). Both describe the same equation and return identical solutions.

**Returns:** `{"solution": "..."}`

```
> solve_ode(equation="diff(y(x),x) + y(x) = 0")
  {"solution": "_C*e^(-x)"}

> solve_ode(equation="diff(y,x) + y = 0")     # bare form, same result
  {"solution": "_C*e^(-x)"}

> solve_ode(equation="diff(y(x),x,x) - y(x) = 0")
  {"solution": "_K1*e^(-x) + _K2*e^x"}

> solve_ode(equation="diff(y(x),x) = x*y(x)")
  {"solution": "_C*e^(1/2*x^2)"}

> solve_ode(equation="diff(y(t),t) + 2*y(t) = sin(t)", function="y", variable="t")
  {"solution": "..."}
```

---

### Number Theory

#### `number_theory_operation`

Perform common number-theoretic operations using Sage's built-in functions.

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `operation` | `string` | *required* | One of: `"is_prime"`, `"factor_integer"`, `"next_prime"`, `"gcd"`, `"lcm"`. |
| `a` | `int` or `string` | *required* | Primary integer argument. Pass values above 2^53 as a decimal string. |
| `b` | `int`, `string` or `null` | `null` | Second integer. **Required** for `gcd` and `lcm`; ignored otherwise. |

**Returns:** `{"operation": "...", "result": ...}` --- result type varies:

| Operation | Result type | Sage function called | Description |
|-----------|------------|---------------------|-------------|
| `is_prime` | `bool` | `is_prime(a)` | Whether `a` is a prime number. |
| `factor_integer` | `string` | `factor(a)` | Prime factorization as a human-readable string (e.g. `"2^3 * 3 * 5"`). |
| `next_prime` | `int` | `next_prime(a)` | The smallest prime greater than `a`. |
| `gcd` | `int` | `gcd(a, b)` | Greatest common divisor of `a` and `b`. |
| `lcm` | `int` | `lcm(a, b)` | Least common multiple of `a` and `b`. |

```
> number_theory_operation(operation="is_prime", a=997)
  {"operation": "is_prime", "result": true}

> number_theory_operation(operation="factor_integer", a=2520)
  {"operation": "factor_integer", "result": "2^3 * 3^2 * 5 * 7"}

> number_theory_operation(operation="next_prime", a=100)
  {"operation": "next_prime", "result": 101}

> number_theory_operation(operation="gcd", a=48, b=180)
  {"operation": "gcd", "result": 12}

> number_theory_operation(operation="lcm", a=12, b=18)
  {"operation": "lcm", "result": 36}
```

---

### Statistics

#### `statistics_summary`

Compute descriptive statistics for a numeric dataset using Sage's `mean()` and `sqrt()` functions.

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `data` | `list[float]` | *required* | List of numeric values; at least one. With a single value the sample variance and standard deviation are `0.0`. |

**Returns:** a dictionary with all of:

| Field | Description |
|-------|-------------|
| `mean` | Arithmetic mean. |
| `median` | Median value. |
| `population_variance` | Population variance (divides by N). |
| `sample_variance` | Sample variance (divides by N-1). |
| `population_std_dev` | Population standard deviation. |
| `sample_std_dev` | Sample standard deviation. |
| `min` | Minimum value. |
| `max` | Maximum value. |

```
> statistics_summary(data=[2, 4, 4, 4, 5, 5, 7, 9])
  {"mean": 5.0, "median": 4.5, "population_variance": 4.0, "sample_variance": 4.571..., ...}
```

---

### Visualization

#### `plot_expression`

Render a 2D plot of an expression and return it as MCP image content (PNG by default, or SVG via `image_format`) the client displays inline. Calls Sage's `plot()`, renders to an in-memory buffer at a bounded size, and returns it as an image block rather than a base64 string.

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `expression` | `string` | *required* | The expression to plot. |
| `variable` | `string` | `"x"` | The plot variable. |
| `range_min` | `float` | `-10.0` | Lower bound of the plot range. |
| `range_max` | `float` | `10.0` | Upper bound of the plot range. |
| `image_format` | `string` | `"png"` | `"png"` (raster) or `"svg"` (vector, smaller). |

**Returns:** an MCP **image content block**, not JSON.

The plotting tools used to return `{"image_base64": ...}`, a plain dict that
serialises as JSON text — so a client showed a wall of base64 instead of a
picture, and paid the context cost with nothing to look at. They now decode to
bytes and return an `ImageContent` block, which a client renders directly.
Nothing has to parse a string or build a `data:` URI.

```
> plot_expression(expression="sin(x)*e^(-x/5)", range_min=-5, range_max=20)
  [image content block: image/png]

> plot_expression(expression="x^3 - 3*x", range_min=-3, range_max=3)
  [image content block: image/png]
```

---

### Session Management & Observability

#### `reset_sage_session`

Clear all variables, functions, and definitions in the current session. The underlying worker process continues running (fast). Equivalent to restarting a fresh Sage shell.

**Returns:** `{"message": "Session cleared"}`

#### `interrupt_sage_session`

Stop a running computation **while keeping every variable defined so far**. The worker is signalled, abandons the current statement, and stays alive with its namespace intact. The interrupted call returns an `Interrupted` error.

Prefer this over `cancel_sage_session` — cancelling discards state that may have been expensive to build.

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `session` | `string` | `"default"` | Named workspace to interrupt. |

**Returns:** `{"message": "Interrupted session 'default'; state preserved"}`

Interrupting when nothing is running is reported, not an error, and no signal is
sent: `{"message": "No running computation in session 'default'"}`. That matters
beyond tidiness — an idle worker is blocked reading its input, where a SIGINT has
no computation to abort, and signalling it anyway left real Sage workers unable
to answer the next request. POSIX only.

#### `cancel_sage_session`

Abort any in-flight computation by killing the worker process and starting a new one. **All session state is lost** — reach for this only when the worker is wedged badly enough that interrupting does not help.

**Returns:** `{"message": "Session cancelled and restarted"}`

#### `start_sage_session`, `list_sage_sessions`, `stop_sage_session`

One client can hold several independent workspaces. Variables defined in one are invisible to the others, so a long-running exploration and a quick scratch calculation need not collide.

```
> start_sage_session(name="curves")
> evaluate_sage(code="E = EllipticCurve([0,-1])", session="curves")
> evaluate_sage(code="G = graphs.PetersenGraph()", session="graphs")

> evaluate_sage(code="E.rank()", session="curves")
  0
> evaluate_sage(code="E.rank()", session="graphs")     # not defined here
  NameError

> list_sage_sessions()
  {"sessions": [{"name": "curves", "alive": true, "statements": 2}, ...], "count": 2}

> stop_sage_session(name="curves")
```

**Portable workspace handles.** `start_sage_session` also returns a
`workspace_token` — a server-issued, unguessable handle that addresses that one
workspace:

```
> start_sage_session(name="curves")
  {"message": "Session 'curves' ready", "name": "curves",
   "workspace_token": "wsk_9f3c…"}          # keep this secret

> evaluate_sage(code="E.rank()", session="wsk_9f3c…")   # reaches 'curves'
```

A plain `name` is scoped to your current MCP session, so it is lost if the
transport hands you a new session id (a reconnect, or a transport that rotates
the id per call). A handle is not: passed as the `session` argument it reaches
the same workspace regardless of the transport id, which is what keeps state
across a reconnect. It is a **bearer credential**, not authentication — it
identifies no one, and anyone who holds it can reach that workspace — so treat
it as a secret. An unknown or revoked handle is refused, never silently turned
into a fresh workspace, and stopping a workspace invalidates its handles. The
handle keeps its workspace only while that worker is alive (a server restart or
an idle cull ends it); it is not a cross-restart recovery token.
Starting the same workspace again returns its existing handle; after the
workspace stops, a new start issues a new handle.

**Which identity a plain name uses.** Over **stdio** a server process has one
client for its whole life, so every call it serves shares one scope, whatever
session id the transport reports. Over **HTTP** the scope is the transport's
session id. A client speaking the 2026-07-28 MCP protocol over HTTP gives the
server no id that lasts between calls: every request is a fresh connection. On
such a connection a call that names a workspace (including the implicit
`default`) is **refused**, not silently served an empty session. Call
`start_sage_session` and pass the `workspace_token` it returns as `session`
instead. A client on the handshake protocol is unaffected, over either
transport.

#### `check_sage_health`

The MCP-level readiness probe, for stdio clients that cannot reach the HTTP
`/ready` route. It exercises the real path -- worker spawn, protocol round
trip, evaluation of `1+1` -- and reports failure in its result rather than
erroring, so an agent can always call it before committing to a workflow.

**Returns:** `{"ok": true, "backend": "sagemath", "elapsed_ms": 412.3, "session": "default"}`

#### `lookup_sage_doc`

Documentation links for one SageMath name, plus the half the upstream manual
cannot answer: whether *this server* offers the name to `evaluate_sage` caller
code. Caller code is deny-by-default, so a name Sage documents may still be
withheld here; saying so up front saves the model a refused evaluation.

**Returns:** `{"symbol": "EllipticCurve", "offered_to_caller_code": true, "links": {...}, "note": "..."}`

#### `verify_claim`

The checking primitive for the dominant failure mode of models doing
mathematics: confident wrong algebra. The model states a claim -- an equality,
an inequality, anything that evaluates to True/False -- and the server
re-checks it independently through a ladder: Sage's symbolic prover, the exact
difference (`(lhs-rhs).simplify_full().is_zero()`), exact arithmetic over
`QQbar`/`AA` when the claim is constant, then certified interval arithmetic and
numeric sampling over the free variables.

```
> verify_claim(claim="integral(x^2/(e^x-1), x, 0, oo) == 2*zeta(3)")
  {"verdict": "proved", "method": "symbolic_prover", ...}

> verify_claim(claim="log(640320^3 + 744)/sqrt(163) == pi", precision_bits=256)
  {"verdict": "refuted", "method": "certified_interval",
   "evidence": "lhs - rhs lies in ..., a certified enclosure at 256 bits that excludes zero"}
```

Two rules keep the verdicts honest. The prover returning `False` means *not
proved*, never *false* -- `refuted` requires an exact decision or an exhibited
counterexample (interval evidence is always a certified enclosure, not a
floating-point comparison). And `supported` always carries its evidence --
sample count and precision -- never a bare confidence number.

Exactness is never assumed. Decimal literals are read as the exact rationals
they denote -- `0.1` means 1/10, so `0.1 + 0.2 == 0.3` is proved and
`1.0 + 1e-20 == 1.0` is refuted, where deciding over 53-bit doubles would answer
both wrongly while claiming exactness. But a comparison whose operands are
genuine machine floats (`RR(1)`, an `.n()` result, a session value in `RR`) is
reported as `supported` "over inexact machine numbers", never as an exact proof
-- `RR(1) + RR(1)/10^20 == RR(1)` is true only by rounding, and saying `proved`
there would be the false certainty this tool exists to prevent. And the
session's active assumptions are honored, domain declarations included: under
`assume(x, 'integer')` a sampled point of 1/2 is not admissible, so it is never
offered as a counterexample to `x != 1/2`; any verdict that leaned on an
assumption names it in the evidence.

Every tool that runs on a worker accepts the same optional `session` argument.
Omitting it uses the `default` workspace, which is the behaviour of every earlier
version.

**What `session` does, precisely.** It selects which worker process runs the
call, so a long computation in one workspace can be interrupted or cancelled
without disturbing another. It does **not** give the specialised tools access to
variables you defined with `evaluate_sage`: those tools evaluate their input in a
fresh Sage namespace, so `calculate_expression("myvar")` will not see a `myvar`
assigned earlier. Use `evaluate_sage` for anything that has to build on previous
state.

#### MCP Resources

| Resource URI | Scope values | Description |
|-------------|-------------|-------------|
| `resource://sagemath/session/{scope}` | `all` (every workspace this client owns), or a workspace name | Returns JSON with: `session_id` (the workspace name, never the raw MCP session id), `live` (bool), `started_at`, `last_used_at`, `idle_seconds`. Another client's workspaces are never listed. |
| `resource://sagemath/monitoring/{scope}` | `metrics`, `all` | Returns JSON with the process-wide aggregates only: `attempts`, `successes`, `failures`, `security_failures`, `avg_elapsed_ms`, `max_elapsed_ms`, `last_run_at`. Per-failure error text and stdout are not exposed here (they are shared process-global state); see the server logs instead. |
| `resource://sagemath/docs/{scope}` | `all`, `reference`, `tutorial` | Returns documentation link objects with URLs to SageMath documentation. |

---

## How Code Is Interpreted

`evaluate_sage` runs your code through Sage's preparser, exactly as the Sage REPL
does, so it is Sage that you are writing and not Python:

| You send | You get | Note |
|----------|---------|------|
| `2^3` | `8` | `^` is exponentiation. `^^` is XOR |
| `type(2)` | `sage.rings.integer.Integer` | not a machine `int` |
| `K.<a> = NumberField(x^3 - 2)` | works | preparser-only syntax |
| `x`, `y`, `z`, `t` | symbolic | predefined. The REPL gives you only `x`; the tools have always declared four, so caller code does too |

Integers at or above 2^53 travel as **decimal strings** in both directions,
because a JSON number that large has already been rounded by a JavaScript-based
client before the server sees it:

```json
{"operation": "bell", "n": 30}  ->  {"result": "846749014511809332450147"}
```

Interrupting is not cancelling. `interrupt_sage_session` abandons the running
computation and keeps every variable; `cancel_sage_session` restarts the worker
and discards them. Prefer the first.

### Worked example: general relativity through `evaluate_sage`

There is no dedicated tensor tool — deliberately, see ROADMAP.md — because the
whole SageManifolds workflow passes the policy as ordinary `evaluate_sage`
calls, including the preparser-only chart syntax. Curvature of the hyperbolic
plane (the 2D Anti-de Sitter analogue), one call:

```python
H = Manifold(2, 'H', structure='Riemannian')
X.<p,q> = H.chart('p q:(0,+oo)')
g = H.metric('g')
g[0,0] = 1/q^2
g[1,1] = 1/q^2
g.ricci_scalar().expr()   # -> -2, constant negative curvature
```

Lorentzian signatures (`structure='Lorentzian'`), the metric catalog
(`manifolds.Sphere(2).induced_metric()`), Ricci and Riemann tensors and
connections all work the same way; the session keeps the manifold alive across
calls, so the metric can be defined once and interrogated repeatedly.
`tests/test_use_cases.py::test_use_cases_cover_the_sympy_mcp_showcase` pins
this workflow against a real Sage runtime.

## Sage semantics and number handling

### Sage semantics

`evaluate_sage` runs your code through Sage's preparser, exactly as the Sage
REPL does. `2^3` is 8, not 1; integer literals are Sage `Integer`s; generator
syntax such as `K.<a> = NumberField(x^3 - 2)` parses; and `x`, `y`, `z` and `t`
are predefined. Use `^^` for XOR, as in Sage.

Sage's own REPL predefines `x` alone. This server predefines four, because the
specialised tools have always declared `x, y, z, t` in their prelude: with only
`x`, `differentiate_expression("x^2*y^3")` worked while the identical
mathematics through `evaluate_sage` failed.

**In `evaluate_sage`, any other symbol-shaped name is declared for you** —
`w`, `x_2`, `k1`, `alpha`, `α`. SageMath's own rule is stricter (`w + 1` typed
as *code* is a `NameError` there), and this is a deliberate departure: the
specialised tools already declared a symbol on sight, so the two paths
disagreed about which names exist. A name that is *not* symbol-shaped stays an
error, so a typo like `sinn` is reported rather than quietly becoming a symbol.
`var('w')` still works and is never wrong to write.

**The specialised tools declare a symbol on sight,** because they take an
expression as a *string* and that is SageMath's other rule — `SR("a*b + a")`
creates `a` and `b`. So `simplify_expression("w^2 + w^2")` answers `2*w^2`, and
`expand_expression("(θ + φ)^2")` answers in the letters you wrote.

Narrower than `SR` in the way that matters: `SR` invents *any* identifier, so
`SR("sinn(x)")` returns `sinn(x)` and a typo becomes a silent wrong answer.
Only symbol-shaped names are declared — a letter with an optional index (`a`,
`w`, `x_2`), a spelled-out Greek name (`alpha`), or a Greek letter (`α`, `Ω`) —
so `sinn`, `foobar` and `pi2` are still errors. Names SageMath already defines
are never shadowed: `e` stays Euler's number, `I` the imaginary unit, and
`gamma`, `zeta`, `π`, `σ`, `Γ` and `ψ` stay the functions they are.

Only caller code is preparsed. The specialised tools build plain Python around
`sage_eval`, and preparsing those templates would change what they mean.

### Large integers

Mathematics produces integers that JSON numbers cannot carry. Above 2^53 a JSON
number stops being exact, and JavaScript-based MCP clients parse every number as
an IEEE double --- so `bell(30)` arrived in one CLI as `846749014511809388871680`
instead of `846749014511809332450147`. Nothing errored; the number was simply
wrong, which is the worst way for it to fail.

Both directions therefore speak decimal strings past that boundary:

- **In:** integer parameters from 2^53 upward must be passed as decimal strings;
  a numeric literal that large is rejected rather than silently rounded. The
  boundary is JavaScript's `Number.MAX_SAFE_INTEGER` (2^53 - 1), not 2^53:
  2^53 + 1 rounds to exactly 2^53, so those two arrive indistinguishable and
  neither can be trusted.
- Integer arguments also accept a decimal string wrapped in one matching pair
  of literal quotes, for clients that include the quotes in the argument value.
- **Out:** integer results beyond that boundary come back as decimal strings.
  Smaller integers keep their numeric type, so ordinary results are unchanged.
- **Matrices:** entries may be integers, decimal strings or floats. Integer
  entries stay exact rather than being rounded through a double, and an
  integral result past the boundary comes back exact. Float matrices behave
  exactly as before.

```json
{"operation": "bell", "result": "846749014511809332450147"}
{"operation": "binomial", "result": 120}
```

---

## Security model

All code --- whether from `evaluate_sage` or generated internally by helper tools --- passes through an AST-based security validator before execution.

> **What this is, and is not.** The validator is defence in depth against
> accidents and casual misuse. It is **not** a boundary against determined
> adversarial code, and it should not be the only thing standing between an
> untrusted caller and your host. **The container is the security boundary** ---
> run the server in one, and see [Container hardening](#container-hardening).
>
> These are removed from the worker namespace as well as rejected by the
> validator, and by **where they come from** rather than by name: a list of names
> cannot keep up with a namespace thousands deep, and `cython(get_remote_file(url))`
> was download, compile and execute in one expression. `gp('system("id")')` ran a
> shell command. Neither involved a name any rule mentioned.
>
> This section was previously inaccurate: it claimed `subprocess.*`, `pathlib.*`
> and `socket.*` were blocked when none of them were, because a rule required a
> module *and* a specific attribute name to match. Seven further bypasses were
> found and closed at the same time. It was inaccurate a second time, more
> subtly: the forbidden names were rejected only where they were *called*, so
> `f = open` followed by `f("/etc/passwd")` passed --- through the specialised
> tools as well as `evaluate_sage`. Forbidden names are now rejected wherever
> they are read, and the worker's namespace no longer contains them at all.
> The table below is covered by a test that fails if the code stops enforcing
> it, and that test now checks aliases, not just call sites.

**The rule that comes first: an allowlist.**

Caller code may read a name only if it is one this server offers --- the ~1900
mathematical names SageMath preloads, the safe builtins, and whatever the caller
defines itself (assignments, loop variables, function arguments, `var('t')`, and
anything created earlier in the same session). Everything else is refused.

That inversion is the point. Seven sandbox bypasses in two days had one shape
between them: a name nobody had thought to forbid --- `cython`, `sh`, `gp`,
`get_remote_file`, `unpickle_global`. A denylist over a namespace that size is
always one name behind. It does not retroactively catch something dangerous still
sitting in the namespace, but a helper added by a future SageMath release is
denied until someone looks at it, rather than reachable the day it lands. A test
run weekly, and on every push, fails when the two disagree.

The rules below still apply, and now serve as defence in depth behind it.

**What is blocked:**

Names in the first three rows are rejected **anywhere they are read** --- called,
assigned, aliased, defaulted into a `lambda`, placed in a list, or reached through
an attribute chain --- not only in call position. The last of those mattered
more than it sounds: when `sage` was still an allowed root,
`sage.misc.sage_eval.sage_eval("...")` reached the same function that a bare
`sage_eval` could not. `eval`, `input`, `locals` and `vars` are the exception:
the bare names reach nothing (no builtin, worker name or allowlist entry
offers them), so mathematics may use them as variable names (`eval = ...`,
`def f(vars): ...`), and they are refused as *attributes* (`latex.eval`).

| Category | Details |
|----------|---------|
| Dangerous builtins | `eval()`, `exec()`, `compile()`, `__import__()`, `open()`, `input()`, `globals()`, `locals()`, `vars()` |
| Attribute indirection | `getattr()`, `setattr()`, `delattr()` --- these defeat every attribute rule by naming the attribute at runtime |
| Runtime string evaluation | `sage_eval()`, `preparse()`, `sage_input()` --- these evaluate a string *after* the AST has been approved |
| Dunder access | Any `__dunder__` name or attribute, which blocks `().__class__.__bases__[0].__subclasses__()` and `__builtins__` |
| Sage helpers that execute or fetch | `cython()`, `cython_lambda()`, `fortran()` (compile and run code), `sh()` (runs a shell), `get_remote_file()` (downloads), `loads`/`dumps`/`save`/`db_save` (pickle is code execution) |
| External CAS interfaces | `gp`, `maxima`, `gap`, `singular`, `octave`, `magma`, `sage0` and everything else `sage.interfaces.all` exports --- each spawns the real program, and those have shell escapes of their own |
| Names that write, fetch or display | `oeis` (queries oeis.org), `install_doc`, `show`, `view`, `animate`, `html`, `search_src`, `search_doc`, `reference`, `Profiler` --- each demonstrated a file written, a network request or the installation read. `latex` is the exception and is **callable but not reachable into**: `latex(expr)` builds a string and is offered, while `latex.eval()` and `latex.has_file()` run a LaTeX toolchain, so every attribute of it is refused rather than a list of the dangerous ones (item 92). Plot tools are unaffected: they render through `.savefig(BytesIO)`, and LaTeX output imports `latex` from `sage.all` directly rather than from the caller namespace |
| Sage loaders | `load()` and `attach()` execute whatever path they are given, and `load()` accepts a URL |
| String-path attribute access | `attrgetter`, `methodcaller`, `itemgetter`, and the `operator` module that carries them. Every attribute rule here is enforced on the AST, and these take the path as a *runtime string* the AST never sees: `operator.attrgetter("misc.persist.unpickle_global")(sage)` returned the real function, which is arbitrary code execution. `getattr`, `setattr` and `vars` were already refused, which left `operator` as the only way in |
| The `sage` package itself | Caller code may not traverse it **at all** --- not `sage.misc.lazy_import.LazyImport(...)`, not `sage.functions.log.exp(1)`, not a bare `sage`. Until September 2026 the guard was a list of dangerous path segments, and ten of the thirty modules the worker classifies as dangerous had none listed: `sage.misc.lazy_import.LazyImport('os','system')('id')` executed while the bare `LazyImport` was correctly refused. Any list of segments is one Sage release behind, so the root is refused instead. Everything you need has a direct spelling --- write `exp(1)`, not `sage.functions.log.exp(1)` --- and the refusal message says so. It costs about 950 of SageMath's own doctest examples, priced deliberately |
| Forbidden modules | **Every** attribute of `os`, `sys`, `subprocess`, `shutil`, `socket`, `pathlib`, `builtins`, `operator`, `warnings`, `pari`, `oeis` --- at any depth under any offered root, so `codes.databases.os` is caught as well as a bare `os` (a `sage`-rooted spelling is refused one step earlier, by the row above). `pari` is the PARI *library* interface, which the external-CAS scrub missed because it comes from `sage.libs.pari`; `pari('system("id")')` ran a shell command |
| Sage sub-packages that execute | `cython`, `persist`, `remote_file`, `interfaces`, `inline_fortran`, `repl`, `package`, `temporary_file`, `attached_files`, `explain_pickle`, `edit_module`, `dev_tools`, `trace`, `sh` --- at any depth. Blocked as a *path*, so `A.trace()` is still ordinary mathematics and is not refused. Since the root rule above, a `sage`-rooted spelling like `sage.misc.trace.trace(...)` is caught one step earlier; this row still governs the same names under any other offered root |
| Imports | **Refused by default.** An import is how you get back a helper the worker removed, and the namespace already has Sage loaded. Two narrow exceptions change nothing reachable: an import of names already offered, and `from <module> import *` for a curated set of internal SageMath modules whose public names are all ordinary mathematics --- screened clean as a whole and generated into `star_exports.py`, with any re-exported module object dropped so it cannot become a pivot. Nothing is added to the allowlist |
| Scope manipulation | `global` and `nonlocal` statements (configurable) |
| Namespace removal | The worker's `__builtins__` omits `open`, `eval`, `exec`, `compile`, `input`, `breakpoint`, `globals`, `locals`, `vars`, `memoryview`, `help`, `exit` and `quit` outright --- a backstop for spellings the AST pass misses. `__import__` deliberately stays, because Sage imports lazily during ordinary mathematics; it is unreachable from caller code, which cannot name any dunder. |

Caller-supplied expressions passed to the specialised tools are validated as
expressions in their own right before they are embedded in generated code.
Without that, `calculate_expression("__import__('os').getuid()")` reached the
operating system, because the validator saw only a string constant.

**Objects of another interpreter are shown, not handed out.** Some offered
methods return an object that belongs to another interpreter rather than a Sage
value: `E.pari_curve()` a PARI object, `G.gap()` a GAP one, `x._maxima_()` a
Maxima interface element, `x._sympy_()` a SymPy expression. Each one is a door
into its interpreter: a GAP object evaluates an attribute name as GAP code, a
PARI object's methods include ones that read the environment and write files,
an interface element evaluates a string in its program, and SymPy turns a string
into Python. None of those spellings names anything the validator refuses, so
the check happens at runtime instead, where the type is known. After validation
the worker inserts guards into the code it is about to run, including the
specialised tools' generated code and the expressions passed to them, so that:

- any value a call, attribute, subscript, loop or `match` produces that belongs
  to PARI, GAP, an external-program interface, ECL Lisp or SymPy becomes an inert
  view that prints exactly as the object does --- `G.gap()` still shows
  `Sym( [ 1 .. 3 ] )` --- and refuses every other use, with advice naming the Sage
  method that does the same;
- reading an attribute of such an object, `hasattr` on it, and `attrcall` on it
  are refused;
- a method referenced rather than called (`map(type(E).pari_curve, curves)`)
  has its results held the same way;
- a format field that reads an attribute (`"{0.real}".format(z)`) is refused:
  it reads the attribute by a name in a runtime string, past the dunder rule
  and every other attribute rule. Indexing (`"{0[1]}"`), format specs and
  f-strings are unaffected.

PARI is also switched to its `secure` mode in every worker, which refuses
`system()`, `extern()`, `install()` and writing files, and cannot be switched off
again from inside. See REVIEW_ACTIONS.md items 112 and 113.

**A class pattern may not read attributes.** `case Point(x=a)` reads the
attribute `x` of the subject, and no attribute rule sees a pattern, so
`case object(__class__=c)` read a dunder. Keyword sub-patterns in a class pattern
are refused; `case int():`, `case str(s):` and sequence patterns are not.

**Strings Sage evaluates hold only mathematics.** Sage evaluates some strings as
Python itself: `PolynomialRing(QQ, 'a,b')('a*b')` reads its argument with `eval`,
and so do string elements of number fields, fraction fields and finite fields,
`timeit` and `CartanType`. That text never meets the validator, so the worker
judges it where Python evaluates it: it may hold numbers, names, arithmetic and
calls, and no attribute, class pattern, import, class, dunder or withheld name.
`R('a^2/3 + b')` works; `R('a.degree()')` is refused. See REVIEW_ACTIONS.md item 126.

**Names are identifiers.** Sage writes the names of symbols and formal functions
into the source it sends Maxima, GAP and SymPy, so `function('...')` and
`SR.symbol('...')` take only identifiers, as `var()` always has, and so does a
function's `conversions` mapping; a function's name must also be one you could
call as a method, because Sage calls the method of that name on an argument it
cannot convert. A value inside an expression must be written for Maxima as a
number or a constant such as `pi`, not as text of your choosing, and
`SR._force_pyobject` is not offered. A formal function named after a SymPy
helper stays formal when converted (`function('expand')` does not expand); one
named after a SymPy function class (`sin`) becomes it.
See REVIEW_ACTIONS.md item 125.

**Maxima and GAP compute and do nothing else.** Both run inside the worker. Maxima
there cannot start programs (`system`, its plot functions), write or read files,
load packages other than those Sage uses, or reach Lisp (`?name`, `to_lisp`); GAP
cannot start programs, write files, load kernel modules or end, and reads only its
own library and Sage's GAP files. Calculus and group theory are unchanged. See REVIEW_ACTIONS.md item 127.

**Arguments Sage writes as source read as what they are.** Where Sage pastes an
argument into what it sends Maxima, GAP, PARI, Singular or gp, the argument must
read as what the parameter is for: `desolve`'s initial conditions and
`desolve_rk4`'s bounds as numbers, variables as names,
`PermutationGroup(gap_group='SymmetricGroup(3)')` as a group constructor,
`UniversalCyclotomicField()('E(5)')` as a cyclotomic number. Pass Sage numbers
and symbols, as you would anyway; a string holding `;`, quotes or a call to
`system` is refused. A Dokchitser L-series takes its coefficients as a list or an
expression in `k`, not a `pari_precode` program; its private attributes can be
neither read nor written, and a class derived from it starts no gp. A list passed
as such an argument must be a plain list or tuple (or one of Sage's), not one of a
class you define. Names cannot be set on modules or on SageMath's and Python's
classes (subclass one instead), nor on their objects (`a.note = 1` on an algebraic
number); your own objects and functions take attributes, and Sage's option objects
(`Partitions.options.display = 'exp'`) and numpy's own setters (`a.shape = ...`) take
values as before. `copy()` applies an object's state only to an object of its own
class, and `function()` takes no `print_func`, since an expression's printed text is
written into Maxima and GAP source. A class you define cannot supply its own interpreter text (`_gap_init_`,
`_maxima_init_` and the like), the ring of `GL(n, R)` and the variable of `assume` are
SageMath objects, and a name given with `rename()` holds no `;`, `$`, quote, backslash,
`#`, `?`, backtick or line break. See REVIEW_ACTIONS.md items 129 to 132.

**The worker does not inherit the server's environment.** It is started with the
variables that run Python and Sage --- `PATH`, `HOME`, locale, temporary
directories, the Python and library paths, `SAGE_*` and the other variables
`sage.env` reads, and the `SAGEMATH_MCP_SECURITY_*` overrides --- and nothing
else. An API key or a cloud credential in the environment that starts the
server stays with the server, and so does `SAGEMATH_MCP_HTTP_AUTH_TOKEN`.

**What is allowed:**

Everything Sage preloads --- which is the whole library. `factorial(5)`,
`integrate(sin(x), x)`, `matrix(...)`, `EllipticCurve(...)` and the rest need no
import, because the worker starts with `from sage.all import *` already done.

The import allowlist below applies **only to the snippets this server generates**.
Caller code gets a much narrower door --- the imports that would change nothing
(a name already offered, or `from <curated module> import *` expanded to its
screened names), and nothing else --- see the Imports row above:

| Import | Used by |
|--------|---------|
| `sage`, `sage.all` | The generated prelude |
| `base64`, `io` | The plot templates, for in-memory PNG encoding |
| `math`, `cmath`, `statistics` | Helper templates |
| `numpy.random` | Poisson sampling in `distribution_operation` |

### Network exposure

**The server has no authentication.** Anyone who can reach the HTTP endpoint can
evaluate code, which is why every default here is loopback: `--host` defaults to
`127.0.0.1`, the default transport is stdio, the bundled compose file publishes
to `127.0.0.1:8314`, and the Helm service is `ClusterIP`. Putting it on a network
means putting something that authenticates in front of it.

It also answers only `Host` names it knows, which is what keeps a DNS-rebinding
page out, in a container too: a deployment reached by a DNS name lists it in
`FASTMCP_HTTP_ALLOWED_HOSTS` (see the HTTP variables below and
[SECURITY.md](SECURITY.md)).

### Container hardening

The validator narrows what caller code can express. The container is what
actually contains it, so `docker-compose.yml` sets:

| Setting | Why |
|---------|-----|
| `read_only: true` | The root filesystem is immutable. Sage needs only a writable temp dir and its own dot-directory, supplied as the two `tmpfs` mounts below; without them it fails outright, which is how they were sized. |
| `tmpfs: /tmp`, `/home/sage/.sage` | The only writable paths, in memory, capped at 512 MB and 256 MB. |
| `./:/workspace:ro` | The server runs from the package installed in the image; an escaped process should not be able to edit the checkout it reads. |
| `cap_drop: [ALL]` | No Linux capabilities are needed to do mathematics. |
| `security_opt: [no-new-privileges:true]` | Blocks privilege escalation via setuid binaries. |
| `pids_limit: 256` | A fork bomb cannot exhaust the host. |
| `mem_limit: 4g` | Neither can a runaway computation. |

An escape was measured reading all environment variables, reading the mounted
checkout and opening outbound sockets. If the server is exposed to untrusted
callers, also consider `network_mode: none` where the workload allows it, and
avoid passing secrets in the environment of this container.

Two images take these settings unchanged. The primary image
(`ghcr.io/xbp-europe/sagemath-mcp:<tag>`) is built on the monolithic
`sagemath/sagemath` base, which is `linux/amd64` only. The passagemath image
(`<tag>-passagemath`, from `Dockerfile.passagemath`) is the same server on the
pip-installable fork, built natively for `linux/amd64` and `linux/arm64`, with
the same `sage` user (UID/GID 1001), the same two writable paths and the same
security policy — the server selects the passagemath allowlist at import. Pick it
on arm64 hosts; on amd64 the monolithic image stays primary. Compose builds the
primary image by default; `dockerfile: Dockerfile.passagemath` switches it.

The Helm chart applies `runAsNonRoot`, `allowPrivilegeEscalation: false`,
`capabilities.drop: [ALL]` and `readOnlyRootFilesystem: true`, with `emptyDir`
volumes for the same two writable paths and default CPU/memory requests and
limits. Set `image.tag` to a `-passagemath` tag for arm64 nodes; nothing else in
the chart changes. It is close but not identical: compose's `pids_limit` has no direct
chart equivalent (pod PID limits are a kubelet setting), so set one on the node
if you need it.

**Enforced limits:**

| Limit | Default | Env var |
|-------|---------|---------|
| Max source code length | 131,072 chars | `SAGEMATH_MCP_SECURITY_MAX_SOURCE` |
| Max AST node count | 50,000 | `SAGEMATH_MCP_SECURITY_MAX_AST_NODES` |
| Max AST nesting depth | 75 | `SAGEMATH_MCP_SECURITY_MAX_AST_DEPTH` |

**Error handling:** When code violates the security policy, the server returns a clear error message identifying the violation (e.g., "Call to forbidden function 'eval' is blocked") and logs a warning. The session remains alive --- subsequent calls can succeed.

## Verifying the Server
### Automated Tests & Lint
```bash
uv run pytest
uv run ruff check
uv run mypy
```

### Manual Workflow
With the HTTP server running:
```bash
sage -python scripts/exercise_mcp.py
```
This script performs an assignment and a dependent evaluation, then starts a loop that runs until stopped (the server reports progress every 1.5 seconds) twice: it stops the first with `interrupt_sage_session` and checks that the variables survive, and the second with `cancel_sage_session` and checks that they are gone. It exits non-zero when any step fails.

When running via Docker Compose, the same script can target `http://127.0.0.1:8314/mcp`. Under Helm,
use `kubectl port-forward` (see chart `NOTES.txt`) or expose an ingress to reach the MCP endpoint.

## Integrating with MCP Clients

Four clients have a one-command install and two editors a one-click button;
everything else takes the JSON below.

**Claude Desktop and other MCPB hosts.** Download
`sagemath-mcp-<version>.mcpb` from the
[latest release](https://github.com/XBP-Europe/sagemath-mcp/releases/latest) and
open it. See [`packaging/mcpb/README.md`](packaging/mcpb/README.md).

**Claude Code.** This repository is a plugin marketplace, and the plugin in
[`packaging/claude-plugin/`](packaging/claude-plugin/) launches the server pinned
to the release its version names. Inside a session:

```
/plugin install sagemath-mcp --marketplace XBP-Europe/sagemath-mcp
```

`claude mcp add sagemath -- uvx --python 3.12 --from "sagemath-mcp[passagemath]==0.16.0" sagemath-mcp`
does the same without the plugin.

**VS Code (Copilot) and Cursor.** The *Install in VS Code* and *Install in
Cursor* buttons in the [README](README.md#connect-an-mcp-client) add the server
with the same `uvx` command, unpinned.

**Gemini CLI.** The repository is itself an extension:

```bash
gemini extensions install https://github.com/XBP-Europe/sagemath-mcp --ref v0.16.0
```

Pass the release tag you want as `--ref`; without it you get whatever `main`
currently pins. `gemini extensions list` shows it afterwards, `uninstall`
removes it.

**Codex CLI.** Codex's plugin directory lists only hosted servers, so for a
local server it is one command:

```bash
codex mcp add sagemath -- uvx --python 3.12 --from "sagemath-mcp[passagemath]==0.16.0" sagemath-mcp
```

All of these install a Sage runtime along with the server through the
`[passagemath]` extra, which is roughly a 1 GB download the first time and
cached afterwards. They need `uv` on your PATH. If you would rather bring your
own Sage, drop `[passagemath]` from the specification and make sure `sage` is on
the PATH instead; if you want the process isolation, run the container and point
the client at it.

Sample Claude Desktop snippet:
```json
{
  "mcpServers": {
    "sagemath": {
      "command": "uv",
      "args": ["run", "sagemath-mcp"],
      "transport": "stdio"
    }
  }
}
```
For HTTP transports, point the client at `http://HOST:PORT/mcp` and enable streaming to receive progress heartbeats.

## Configuration reference

Every setting is an environment variable, and this is all of them. Ten were
undocumented until 2026-09-21, four of those being security toggles -- an
operator could turn off the deny-by-default allowlist or re-enable imports
with nothing in the documentation saying the switch existed.
`tests/test_docs_settings.py` now fails if a setting is added without a row
here.

### Runtime

| Variable | Default | What it does |
| --- | --- | --- |
| `SAGEMATH_MCP_SAGE_BINARY` | `sage` | The Sage executable the worker is spawned with. Looked up on `PATH`, then beside the server's own Python, so a conda env or venv works without being activated: the worker gets that directory first on its `PATH`, as activation would, because Sage 10.10 runs programs such as `gap` from it. A `sage` installed as a Python console script (conda-forge's) starts the worker on the interpreter it names; a shell launcher gets `sage -python`. |
| `SAGEMATH_MCP_STARTUP` | `from sage.all import *` | Code each new worker namespace runs before any caller code. Setting it *replaces* the default import, so keep `from sage.all import *` in anything you set. |
| `SAGEMATH_MCP_EVAL_TIMEOUT` | `30` | Seconds per evaluation. A tool's `timeout` argument overrides it. |
| `SAGEMATH_MCP_MAX_STDOUT` | `100000` | Characters of captured stdout kept; the rest is truncated. |
| `SAGEMATH_MCP_MAX_SESSIONS` | `128` | Ceiling on live workers. Reaching it refuses new sessions rather than exhausting memory. |
| `SAGEMATH_MCP_IDLE_TTL` | `900` | Seconds before the culler removes an idle session. A session with a computation running is not idle, whatever its `timeout`. |
| `SAGEMATH_MCP_WARM_POOL_SIZE` | `1` | Pre-spawned workers kept ready, to hide Sage's startup cost. |
| `SAGEMATH_MCP_SHUTDOWN_GRACE` | `2.0` | Seconds a worker is given to exit cleanly before it is killed. |
| `SAGEMATH_MCP_FORCE_PYTHON_WORKER` | `false` | Use the pure-Python worker instead of Sage. For the test suite; not a deployment setting. |
| `SAGEMATH_MCP_PURE_PYTHON` | *(unset)* | Set to `1` inside the worker by the setting above; the worker reads it to decide whether Sage is available. Set it yourself only to reproduce the pure-Python suite by hand. |
| `SAGEMATH_MCP_WORKER_DIR` | *(set by the server)* | Not a setting: the directory the server makes for each worker it starts, holding the worker's home and temporary files (the worker may write nowhere else), and removes when the worker is gone. |

### Persistence

Off by default. When enabled, a session's statements are journalled to disk and
replayed when the worker is respawned, which is how a workspace survives a
restart. `reset_sage_session`, `cancel_sage_session` and a timeout discard the
journal together with the variables, in memory and on disk, so what they discard
is not replayed later. So does a worker that crashes or is killed, by the OOM
killer for example: a replay would not rebuild the namespace it lost (random
values come back different), and could rebuild the state that exhausted the
memory. Stopping a session -- `stop_sage_session`, idle culling, the server
shutting down -- saves the journal first and keeps it. The journal holds caller
code, so it belongs on the same storage you would trust with the session itself.

| Variable | Default | What it does |
| --- | --- | --- |
| `SAGEMATH_MCP_PERSIST_SESSIONS` | `false` | Journal session state to disk and replay it on respawn. |
| `SAGEMATH_MCP_PERSIST_DIR` | *(empty)* | Where journals are written. Empty disables persistence even when `SAGEMATH_MCP_PERSIST_SESSIONS` is true, so set both. |

### HTTP

| Variable | Default | What it does |
| --- | --- | --- |
| `SAGEMATH_MCP_HTTP_AUTH_TOKEN` | *(unset)* | Require `Authorization: Bearer <token>` on MCP requests. Unset means no authentication, which is the supported posture for a local run. An empty value does **not** enable it. |
| `FASTMCP_HTTP_ALLOWED_HOSTS` | *(unset)* | `Host` names the server answers besides `localhost`, `127.0.0.1`, `::1` and the address a connection arrived on, as a JSON list (`'["sage.example.org"]'`). Needed by any deployment reached by a DNS name: a reverse proxy, an ingress, a Kubernetes or Compose service name. The Helm chart sets it to its service names and ingress hosts. |
| `FASTMCP_HTTP_ALLOWED_ORIGINS` | *(unset)* | Browser origins accepted besides the request's own, as a JSON list. |

### Security policy

**These weaken the policy.** The defaults are the documented posture, and each
of these moves away from it. `SECURITY.md` describes what the layers are for
before you decide to turn one off.

| Variable | Default | What it does |
| --- | --- | --- |
| `SAGEMATH_MCP_SECURITY_ENABLED` | `true` | Setting it false disables AST validation entirely. Caller code then runs unchecked. |
| `SAGEMATH_MCP_SECURITY_NAME_ALLOWLIST` | `true` | Setting it false turns off deny-by-default: a name is then refused only if some rule names it, which is the enumeration the allowlist replaced. |
| `SAGEMATH_MCP_SECURITY_ALLOW_IMPORTS` | `false` | Setting it true permits import statements. An import is how caller code gets back everything the namespace scrub removed. |
| `SAGEMATH_MCP_SECURITY_ALLOWED_IMPORTS` | *(empty)* | Comma-separated modules a caller may import even while imports are otherwise refused. |
| `SAGEMATH_MCP_SECURITY_ALLOWED_IMPORT_PREFIXES` | *(empty)* | Comma-separated module prefixes, the same but by prefix. |
| `SAGEMATH_MCP_SECURITY_FORBID_GLOBAL` | `false` | Refuse `global` statements. |
| `SAGEMATH_MCP_SECURITY_FORBID_NONLOCAL` | `false` | Refuse `nonlocal` statements. |
| `SAGEMATH_MCP_SECURITY_LOG_VIOLATIONS` | `true` | Log refusals, with the offending snippet. |
| `SAGEMATH_MCP_SECURITY_MAX_SOURCE` | `131072` | Maximum characters of caller source per evaluation. |
| `SAGEMATH_MCP_SECURITY_MAX_AST_NODES` | `50000` | Maximum AST nodes per evaluation. |
| `SAGEMATH_MCP_SECURITY_MAX_AST_DEPTH` | `75` | Maximum AST nesting depth per evaluation. |

**This one strengthens it.**

| Variable | Default | What it does |
| --- | --- | --- |
| `SAGEMATH_MCP_SECURITY_REQUIRE_LANDLOCK` | `false` (`true` in the published container images) | Refuse every evaluation if the worker cannot confine itself with Landlock (macOS, Linux before 5.13, a container whose seccomp profile blocks it). Without it such a worker runs unconfined and says so in the log and in `check_sage_health`; with it the server also says so when it starts, and `/ready` answers 503. Set it to `0` to run the container image on a host without Landlock. |

## Troubleshooting Tips
- **ModuleNotFoundError for `sage`** in the worker: `SAGEMATH_MCP_SAGE_BINARY` (or the `sage` found first) is not the Sage you meant. The worker runs on that Sage's own Python -- `sage -python`, or the interpreter a console-script `sage` names -- so point the variable at the right executable.
- **Long-running jobs**: use `interrupt_sage_session` first — it stops the computation and keeps your variables. `cancel_sage_session` also works but restarts the worker, so everything defined in that session is gone.
- **Idle sessions**: the background culler removes sessions after `SAGEMATH_MCP_IDLE_TTL` seconds (default 900) without a call. Culling discards the session's variables unless persistence is on, and the next call that reads one is told so by name. A computation still running is never culled, so a long `timeout` is safe. Adjust it with `SAGEMATH_MCP_IDLE_TTL`; every setting is listed under [Configuration reference](#configuration-reference) above. (This line used to point at `README.md`, which documents no environment variables at all.)
- **`SecurityViolation` on ordinary-looking code**: caller code is checked
  against an **allowlist**, so the question is not "is this name forbidden" but
  "is this name offered". You get the mathematical names SageMath preloads, the
  safe builtins, and whatever your own code defines — including names bound
  earlier in the same session. Anything else is refused, including a helper a
  future SageMath adds, until someone reviews it.

  What that rules out in practice:

  | Refused | Why, and what to do instead |
  |---|---|
  | `import` of anything | The names are already there without it. Drop the import. |
  | `eval`, `exec`, `compile`, `getattr`, `setattr`, `vars` | Each has executed code in testing. |
  | `attrgetter`, `methodcaller`, `itemgetter`, `operator.*` | They fetch attributes by a runtime string, which defeats every other rule here. |
  | `gp`, `maxima`, `singular`, `pari`, … | Each spawns the real program, and those have shell escapes: `pari('system("id")')` ran one. |
  | `cython()`, `sh()`, `load()`, `attach()`, `save`/`dump`/`export` | Compile, run a shell, execute a path, or write files. |
  | `show`, `view`, `html`, `animate`, `oeis` | Write to disk, launch a viewer or reach the network. **Use the plot tools instead** — `plot_expression` and friends return rendered MCP image content (PNG or SVG) the client displays, which is what you want over an MCP connection anyway. |

  The specialised tools cover most of what people reach for these for.
- **`Reaching into the 'sage' module is not permitted`**: write the name
  directly. `exp(1)` rather than `sage.functions.log.exp(1)`, `Integer(5)`
  rather than `sage.rings.integer.Integer(5)`. Everything SageMath preloads is
  already offered to you by its plain name, so the dotted spelling buys nothing
  and the module tree is the route a sandbox escape took in September 2026. The
  same applies to tool parameters, including fragments written in Sage-only
  syntax such as `[a..b]`.

- **`'n' is larger than 2^53`**: pass that argument as a decimal string. A JSON
  number that large is not exact, so the server refuses it rather than computing
  from a rounded value.
- **`'sinn' is not defined`**: `x`, `y`, `z` and `t` exist without being
  declared, and so does any other **symbol-shaped** name — a letter with an
  optional index, or a Greek name (`w`, `x_2`, `k1`, `alpha`, `α`, `Ω`). Both
  `evaluate_sage` and the specialised tools declare those on sight. What stays
  an error is a name that is not symbol-shaped, which is the point: a typo like
  `sinn(3)` is reported rather than quietly turned into a symbol. `var('w')` is
  never wrong to write, it is simply no longer required.
- **Indented code is fine.** A snippet pasted out of a markdown block with four
  spaces on every line used to fail as a syntax error; the shared indentation is
  now stripped before anything else happens.
- **Permission denied on volume mounts**: the checkout is mounted read-only on purpose, so a write failure there is usually the application trying to write where it should not. If the path really is meant to be writable (a persistence volume), give that single path to UID/GID 1001 — not the whole tree.
