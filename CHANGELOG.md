# Changelog

All notable changes to this project are documented here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this
project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- **`from itertools import product` gives itertools' own functions.**
  `itertools` is vetted like the curated SageMath modules: every one of its
  20 functions imports by name, and `from itertools import *` binds them
  all, so `list(product([1, 2], [3, 4]))` is the Cartesian product. An
  explicit import from any vetted module now binds that module's own object
  rather than being dropped for an offered name, except the names the worker
  guards. `import itertools` and `itertools.product` stay refused, and say
  how to import the functions. `permutations(v, 2)` needs `int(2)`, because
  SageMath reads `2` as its own Integer, and the error now says so (item 139).

### Changed

- **The worker's replies and its side of the protocol are modules of their
  own; nothing a client sees changed.** `worker_replies.py` builds the error
  payload with its hints and renders a result and its LaTeX;
  `worker_frames.py` reads a request line, keeps a response below the
  reader's frame limit and captures stdout within the same budget.
  `_sage_worker.py` passes in its mode and its protocol stream and reads
  every name through the module, so a test patch left on the worker fails
  instead of silently missing. The stdout capture classes are now bound where
  their module says, not `__main__`'s as the worker's own classes are, so the
  boundary no longer takes them for caller code's. Every unit and integration
  test keeps its outcome, and the tool inventory, the generated-code snapshot
  and the corpus fingerprint are unchanged.
- **The copy guard and Sage's hardening are modules of their own too;
  nothing a client sees changed.** `copies.py` holds what `copy` may apply as
  an object's state; `sage_hardening.py` PARI's `secure` mode, the refused
  DIMACS solver and Sage's read-only SQL databases. What caller code can hold
  stays in the worker, where a test keeps it: the boundary's verdicts on the
  worker's own functions and classes are keyed on its module being
  `__main__`. Every unit and integration test keeps its outcome and the corpus
  fingerprint is unchanged.

### Fixed

- **An import whose name means something else in SageMath is refused with
  what to write, instead of silently binding SageMath's object.** An import
  that names only offered names is dropped as changing nothing, so
  `from itertools import product` handed over SageMath's symbolic `product`
  and `list(product([1, 2], [3, 4]))` answered `[3, 4, 3, 4]`. Likewise
  `mod` from `operator`, `numpy` or `gmpy2` made `mod(7, 3) + 5` zero,
  NumPy's `std` became the sample deviation, `random.seed(1)` seeded nothing,
  and `beta(2, 3)` from `numpy.random` was the Beta function, not a draw.
  27 such names, and every name from `numpy.random` and `scipy.stats`, are
  now refused with SageMath's meaning and a spelling that works, such as
  `a % n`, `std(v, bias=True)`, `set_random_seed(n)` and `log(x, 2)`. Names
  SageMath computes the same way, exactly, are still dropped
  (`from math import sqrt`), and `operator` gets advice of its own (item
  137). `itertools` imports its own functions now; see Added.

### Security

- **No vetted import binds SageMath's object past the worker's guard on
  `factor` or `sage_wraps` (high).** Two star-export modules re-export
  `factor` and one `sage_wraps`, and their unguarded objects reopened the
  routes items 129 and 124 closed: `from sage.modular.dims import factor,
  CO_delta` and the dotted `sage.modular.dims.factor` bound the module's
  `factor`, whose `dontfactor` reaches Maxima unchecked, and
  `from sage.structure.element import *` bound Sage's own `sage_wraps`. Every
  spelling a star-export list authorizes now leaves the names the worker
  guards to the namespace; the explicit import keeps working with the guarded
  `factor` (item 138).

## [0.19.0] - 2027-01-01

**Fewer wrong refusals, and a server that cleans up after itself.**
`.sage()` on a computed value is no longer refused as the `sage` module, and
32 Python `math` names Sage does not bind are no longer offered, so they are
refused with their Sage spelling instead of failing after validation. Over
SSE a client can no longer choose its own workspace (low). A call the client
cancels keeps its session's variables, a worker's shutdown finishes when it
is cut short, and fastmcp 4.2.12, now the minimum, runs the server's shutdown
on SIGTERM wherever the server is not PID 1. Journals no longer outlive the
server, which could never read them back. Minor, not patch: refusals and
their messages change, and CONTRIBUTING bumps the minor version whenever a
tool's output does. On SageMath 11.0 the corpus verdict fingerprint moves
from 2c8722e7... to 96578a5a... (98.8904%); the tool inventory is as in
0.18.0, and the generated code differs only in declaring `tau` as a symbol.

### Security

- **Over SSE, a client no longer picks its own workspace.** Where the
  transport negotiates no session (`--transport sse`, or stateless HTTP),
  fastmcp reports the request's own `mcp-session-id` header as the session
  id, and that was the workspace scope. Two clients sending the same value
  shared a workspace. A client sending `__readiness_probe__` worked in the
  readiness probe's, where a long computation stalls `/ready` and, with
  persistence on, was replayed at the next start. Such a connection now gets
  a scope the server makes, and no client scope may start with `__`.
  Streamable HTTP, the default, and stdio were not affected.
  `REVIEW_ACTIONS.md` item 136 (low), found by a code review.

### Changed

- **KnotInfo's `.inject()` failure says what to write instead.**
  `KnotInfo.K5_2.inject()` failed with Sage's "the user-space globals
  dictionary has not been initialized. Use initialize_globals() or
  set_globals() ...", naming functions a caller cannot use. The method
  writes into Sage's interactive globals, which the server does not hand to
  Sage, because that would hand it the session's namespace. The error now
  carries a hint: assign the object yourself, `K5_2 = KnotInfo.K5_2`.

- **The Helm chart deploys the release it came with.** `image.tag`
  defaulted to `latest` with `pullPolicy: IfNotPresent`, so a node kept
  whichever `latest` it pulled first, and the pods of one deployment could
  run different releases without saying which. An empty tag now means the
  chart's `appVersion` (`ghcr.io/xbp-europe/sagemath-mcp:X.Y.Z` for chart
  X.Y.Z), which `scripts/bump_version.py` moves with every release; set
  `image.tag` only to deploy a different one.

- **fastmcp 4.2.12 is now the minimum** (it was 4.2.9), in `pyproject.toml`
  and the conda recipe. 4.2.12 runs the server's shutdown on SIGTERM (see
  Fixed). And pip keeps an installed fastmcp for as long as it satisfies the
  requirement, so an environment that had 4.2.9 or 4.2.10 kept what 4.2.11
  fixed: a client-chosen `Mcp-Session-Id` reaching another
  user's session data (GHSA-6hqr-xhrp-282v), background tasks bypassing a
  mounted server's middleware (GHSA-rr78-9cpj-xghq), unbounded OAuth request
  bodies (GHSA-qj57-rjw3-rgx3) and a malicious server steering the FastMCP
  client (GHSA-c2xp-w798-5c6j). None of them reaches what this server uses:
  it keeps no fastmcp session state, and never scopes a workspace by a
  session id the client picked (`REVIEW_ACTIONS.md` items 99 and 136). The
  floor keeps them out of the environment all the same.

- **Journals no longer outlive the server.** With
  `SAGEMATH_MCP_PERSIST_SESSIONS` on, the server kept every workspace's
  journal when it shut down, but a restarted server could never restore one:
  a workspace token is an alias held in memory, and a scope belongs to one
  connection or one process. The files piled up, holding caller code that
  nothing would read or delete. The server now deletes its journals when it
  shuts down. While it runs, a culled or stopped workspace still comes back
  from its journal. USAGE.md and PRIVACY.md no longer say that a workspace
  survives a restart.

- **Dependencies refreshed** (2026-12-31): fastmcp 4.2.12, anyio 4.17.0,
  sse-starlette 5.0.1, typer 0.35.0, cyclopts 5.11.0 and smaller updates in
  the lock, and numpy 2.6.0 in the passagemath export. Tool names, schemas
  and descriptions are unchanged. Sphinx, docutils, mpmath and
  memory-allocator stay where passagemath and Sage hold them.

- **The release job's mcp-publisher moves to v1.8.63**, still checked by
  sha256 before it runs. Its changes since v1.8.53 are to sign-in and
  credential cleanup; the GitHub OIDC login and publish this release uses
  work as before.

### Fixed

- **A call the client cancels keeps the session's variables.**
  `evaluate_sage` interrupted the computation, as every tool does, and then
  also restarted the worker, discarding the variables the interrupt had
  kept. Under the MCP SDK's cancellation that restart was itself cut short
  after it closed the worker's stdin and before it killed the worker, so the
  next call to that workspace failed with "Connection lost", and the worker
  and its temporary directory outlived the server's shutdown. A cancelled
  call now only interrupts.

- **A worker's shutdown finishes when it is cut short.** A shutdown or
  restart cancelled while it waits, as the idle culler is when the server
  stops, still kills the worker and removes its temporary directory, and a
  worker whose stdin is already closed is shut down instead of failing with
  "Connection lost".

- **An HTTP server stopped with SIGTERM shuts its workers down.** Wherever
  the server is not PID 1 (under systemd, a uvx or pip install,
  `docker run --init`), fastmcp ended the process on SIGTERM without running
  the server's shutdown: the workers exited on their own once their pipes
  closed, and their temporary directories stayed behind. fastmcp 4.2.12 runs
  it, and is now the minimum. The official images run the server as PID 1,
  where the kernel ignores the signal uvicorn re-raises, so they were not
  affected. A test now starts the real server, binds a variable through an
  MCP client, sends SIGTERM and checks that no worker directory or journal
  is left.

- **The readiness probe keeps no journal.** Each `/ready` appended its
  `1 + 1` to the journal of a session that is never idle long enough to be
  culled, so the journal grew by one entry per probe for as long as the
  server ran. With persistence on, it was saved at shutdown and replayed by
  the next start's first probe, which grew slower with every day of uptime.
  The probe's journal is now cleared after each probe, and the server never
  restores a journal for one of its own workspaces.

- **The passagemath images carry the OCI labels.** The primary image is
  built with `org.opencontainers.image.source`, `revision`, `version`,
  `licenses` and `description`; the two passagemath builds were built with
  none, so `docker inspect` on `0.18.0-passagemath` named only the MCP
  server, not the commit it came from. Each architecture's build now takes
  the labels from a metadata step with the same inputs as its tags.

- **`.sage()` on a computed value is no longer refused as the `sage`
  module.** `QQ(1).sage()` and `G.gap().sage()` were refused with "Reaching
  into the 'sage' module ... name the function directly: 'sage'", while
  `v = G.gap(); v.sage()` was accepted: with no name at the front of the
  chain, the method read as the module (REVIEW_ACTIONS 134). Both spellings
  are now judged alike, and an interface object's `.sage()` is refused for
  the interface, by the runtime boundary or as an external program, with a
  message that says so. On SageMath 11.0's doctests 35 more examples are
  accepted (98.8904%, 4,255 refused; passagemath 98.9783%, 21 more), and
  101 of the 139 the old rule refused now name the external program they
  call.
- **`log10`, `comb`, `tau` and 29 more Python `math` names are no longer
  offered where Sage does not bind them.** The allowlist generator added
  every `math` name for the unit tests' pure-Python worker, so on Sage
  `log10(100)` passed validation and then failed with "name 'log10' is not
  defined", `from math import log10` included, and `tau + 1` failed in
  `evaluate_sage` while `omega + 1` worked (REVIEW_ACTIONS 135). Both
  allowlists drop those names, and `tau` is now declared as a symbol like
  the other Greek letters. Twenty-one of the names are refused with their
  Sage spelling (`log(x, 10)`, `binomial(n, k)`, `oo`, `RR(x).is_NaN()`,
  ...), and a refused `from math import ...` names them too. The drift test
  now fails on an allowlisted name Sage does not bind. The corpus
  fingerprint is unchanged: Sage's own doctests never read these names.

## [0.18.0] - 2026-12-30

**The SageMath 10.10 fix.** 0.17.0's star-export lists come from SageMath 11.0,
and on 10.10, the `sage` conda-forge ships, two vetted star imports that
worked in 0.16.0 raised ImportError. The worker now imports only the listed
names the installed module has. Minor, not patch: those imports now succeed
where 0.17.0 failed, and CONTRIBUTING bumps the minor version whenever a
tool's output changes. On SageMath 11.0 nothing changes: the corpus verdict
fingerprint (2c8722e7...), the tool inventory, the generated code and the
allowlists are as in 0.17.0.

### Fixed

- **Two vetted star imports work again on SageMath 10.10**, the `sage` that
  conda-forge ships. 0.17.0's star-export lists come from SageMath 11.0, which
  added `graph_from_quotient`, `modular_width` and `quotient_graph` to
  `sage.graphs.graph_decompositions.modular_decomposition` and two names to
  `sage.structure.set_factories_example`. The worker expands a vetted star
  into an explicit import of every listed name, so on 10.10 both star imports
  raised ImportError. It now imports only the listed names the installed
  module has; what the module has can narrow the list, never add to it.

## [0.17.0] - 2026-12-29

**The SageMath 11.0 release.** The container image moves to SageMath 11.0
(Python 3.14), and the allowlist, the star exports and the scrub catalog are
regenerated from it. The rules are unchanged: on SageMath 11.0's own doctests
98.8813% of the in-scope examples are accepted, against 98.8781% on 10.10.
The verdict fingerprint moves (2c8722e7...) because the corpus is 11.0's.
Minor, not patch: 25 names are newly offered and one more helper is stripped,
and CONTRIBUTING bumps the minor version whenever a tool's output changes.
Tool names, schemas and descriptions are unchanged.

### Changed

- **SageMath 11.0.** The container image moves to `sagemath/sagemath:11.0`
  (released 2026-12-23, Python 3.14.4), and the security artifacts are
  regenerated from it: 25 more names are offered (Ed25519 signing and
  verification, Twisted Edwards curves, `root_sum`, `fma`), `get_include_dirs`
  joins the stripped helpers, and five more names come through the vetted star
  exports. On SageMath 11.0's own doctests 98.8813% of the 383,480 in-scope
  examples (440,856 in all) are accepted (10.10: 98.8781%); the rules are
  unchanged. The `sage`
  user is still UID/GID 1001, so Compose and the Helm chart apply as before.
  conda-forge's `sage` is still 10.10: there the 25 new names are offered but
  do not exist. Six security floors go, because the 11.0 image ships those
  packages at or above them (certifi, Pillow, nbconvert, urllib3, setuptools,
  virtualenv), and one comes: docutils 0.23.1, for two advisories
  published 2026-12-04 (one high) against the 0.22.4 the image's Sphinx brings. Nine
  remain. The passagemath image's Python 3.12 base moves to
  a newer digest.
- **Dependencies refreshed again** (2026-12-28): mcp 2.4.1, sse-starlette
  5.0.0, typer 0.30.1, cyclopts 5.10.0 and smaller updates in the lock and the
  passagemath export.
- **passagemath pin moved to 10.8.17** (2026-12-15), on first try. It brings
  editable installs back to passagemath's own build and upgrades GSL to 2.9;
  its Mathilda upgrade and `sage.calculus` feature sit behind extras the
  `[passagemath]` extra does not install. The passagemath allowlist and star
  exports regenerate byte-identical, and the whole suite passes against it.
  The lock also moves fastmcp to 4.2.11 (security fixes in features this
  server does not use: wildcard resource templates, the proxy, OAuth and
  background tasks); the `fastmcp>=4.2.9` floor is unchanged.
- **Dependencies refreshed** (2026-12-23): mcp 2.4.0, starlette 1.11.2,
  sse-starlette 4.0.1, uvicorn 0.58.0 and 20 smaller updates in the lock and
  the passagemath export. Tool names, schemas and descriptions are
  unchanged. Sphinx, docutils, mpmath and memory-allocator stay where
  passagemath and SymPy hold them.
- **`@parallel('multiprocessing')` runs.** Its workers rebuild the function
  from text, which the evaluation gate refuses, so the decorator was refused
  outright. It now runs on Sage's fork backend, which a plain `@parallel`
  uses and which gives the same `((args, kwds), result)` pairs; a function
  that raises still raises.
- **Python 3.15** is tested (the unit suite, not yet required) and listed
  in the classifiers; Python 3.14 joins 3.12 and 3.13 as a required check.
  The `uvx` launchers still ask for Python 3.12.
- **The release job installs a pinned mcp-publisher** (v1.8.53, checked by
  sha256) instead of whatever release was latest, and a test refuses any
  workflow that downloads a `releases/latest` asset.

## [0.16.0] - 2026-12-20

**The interpreter-source release.** Sage writes text into the interpreters it
runs, Maxima, GAP, PARI, Singular and gp, and caller code could choose that
text. Names and wrapped objects went into the source as they were. Caller
strings reached it through Sage's own methods, a subclass or `super()`. An
object of a class defined here answered Sage's interface hooks, and a value
could read one way to a check and another to Sage. Sage itself evaluated
caller strings as Python with the worker's builtins, and Maxima and GAP,
which run inside the worker, could start programs, write files and reach
Lisp. Six of the nine were critical. The worker now judges every name,
string and value Sage writes into another interpreter's source, and refuses
interface hooks on every class caller code makes. It confines Maxima's and
GAP's file, program and Lisp primitives, and on Linux confines itself and
everything it starts with Landlock: it reads what is installed, writes only
a directory of its own, and opens no TCP connection (where the kernel offers
Landlock ABI 4) and no UNIX socket. Those refusals
change what some calls return, which makes this a minor release. Tool
names, schemas and descriptions are unchanged, and so are the generated
code, the allowlists and the star exports. On SageMath 10.10's own doctests
the verdicts are those of 0.15.0: 98.8781% are accepted.

### Security

- **A value's text could change between the check and Sage's reading of
  it.** The checks on text Sage pastes into another interpreter read it
  once, and Sage read it again; an object of a class you define, kept
  inside a word, an `ElementWrapper`, a numpy object array or a symbolic
  expression, answered differently the second time (`desolve_rk4`'s initial
  condition read `1` to the check and `5` to Maxima). Such an argument is
  now refused wherever inside it the object is. `REVIEW_ACTIONS.md` item 133
  (high).
- **An object of a class you define could choose what Sage writes into GAP
  and Maxima.** Sage asks an object for its interpreter text through methods
  such as `_gap_init_` and `_maxima_init_`; `GL(2, R)` and `assume(x,
  'integer')` asked an object of yours for them. Every class you define now
  refuses those interface hooks, however it was made (a class statement,
  `type()`, inside another call), none can be set on an object, a matrix
  group's ring must be one of Sage's rings and an assumption's variable a
  symbolic expression (its feature a plain string), and a name
  `rename()` gives holds letters, digits, spaces and the signs a
  mathematical name uses, and opens no comment (Sage stores the text that
  was checked). `REVIEW_ACTIONS.md` item 132 (high).
- **Caller code could rewrite what one of Sage's own objects writes into
  another interpreter.** Sage's Python-level objects (algebraic numbers,
  quotient ring elements, `oo`, graphs) keep attributes their methods read
  when SageMath writes them into Maxima, GAP or gp: `a._repr_ = ...` or
  `a._maxima_init_ = ...` on `QQbar(2)` changed that text past the argument
  checks. Setting, deleting or augmenting an attribute of an object of one of
  SageMath's or Python's classes is now refused where it would land in the
  object's own dict (your own objects and functions still take attributes,
  and Sage's option objects and numpy's own setters still take values:
  `Partitions.options.display = 'exp'`), `sage_wraps` decorates only your own
  functions, `function()` takes no `print_func`, and an argument
  whose attributes hold an object you made is refused. The checks no longer
  ask a value about itself (its truthiness, its
  `==`, its metaclass's `==`): they compare exact types and identities, and
  so do the boundary's caches of classes; a copy's class is checked after its
  state is applied, and copy applies a checked copy of the state (as given, or
  as a deep copy made it), never an object your code still holds. Present in every release. `REVIEW_ACTIONS.md` item 131
  (critical).
- **A subclass, `super()` or a stored private attribute went around the
  argument checks.** A method read through `super()` was Sage's own, past the
  checks item 129 added (`super(E, e).factor(dontfactor=...)`, and inside a
  class derived from a Dokchitser L-series, the private method that runs its
  argument as a gp program); `copy(L)` replayed a gp program stored in an
  L-series' private attributes, directly or merged in with `sage_wraps`; a
  list whose class chose its own text passed the check on its items; and a
  bare name such as `quit` reached gp. A read through `super()` is now judged
  on the object behind it, an L-series of a class you define starts no gp,
  an L-series' private attributes can be neither written nor copied, such a
  list is refused, and every string argument is judged. The follow-up closes
  three more ways around those refusals: a tuple that reads one way when
  checked and another when Sage unpacks it, a `copy()` whose `__reduce__` sets
  another object's attributes (`copy` now applies state only to an object of
  the copied object's own class), and a class built with `type()` that names
  one of Sage's modules (classes are now known by identity, Sage's run-time
  category classes included). Setting or deleting an attribute of a module,
  or of one of Python's or Sage's classes, is refused: subclass the class
  instead. Present since item 129.
  `REVIEW_ACTIONS.md` item 130 (critical).
- **Sage pasted caller strings into the source it sends Maxima, GAP, PARI,
  Singular and gp.** `desolve` evaluated a string initial condition as Maxima;
  `PermutationGroup(gap_group=...)` and `UniversalCyclotomicField()(...)` gave
  their string to GAP; `groebner_basis('singular:std', **options)` wrote option
  names into Singular, and a Dokchitser L-series handed a gp program to gp.
  Such an argument must now read as what it is for -- a number, a name, an
  expression, a group constructor -- judged on the text the interpreter would
  get, so Sage's numbers and symbols pass and `;`, quotes or `system` do not,
  through the methods, their aliases and the functions that call them, and
  after a tool call as before it. Present in every release.
  `REVIEW_ACTIONS.md` item 129 (critical).
- **The worker, and every process it starts, could read, write and connect
  as the user.** On Linux the worker now confines itself with Landlock once
  Sage has started: it reads what is installed but nothing else in the home
  directory, writes only a directory of its own (and its semaphores in
  `/dev/shm`, which it cannot list), reads its own `/proc` entry but no other
  process's, opens no TCP connection and no UNIX socket, and signals no
  process outside it. The interpreters Sage
  starts as processes (gp, Singular, Maxima) inherit that from the kernel.
  Each worker's directory, made and removed by the server, holds its home
  (`HOME`, `DOT_SAGE` and what `sage-env` derives from it) and its temporary
  files, because what Sage and Maxima keep there runs in every later Sage;
  Maxima's compiled packages are copied in (the images build them once).
  Your GAP packages in `~/.gap` and fonts in your home directory are no
  longer seen by the worker.
  Where Landlock is unavailable (macOS, kernels before 5.13) the worker runs
  as before and says so; `SAGEMATH_MCP_SECURITY_REQUIRE_LANDLOCK=1`, set in
  the published container images, makes that a refusal instead, which the
  server also logs at startup. `check_sage_health` reports the worker's
  `confinement`. `REVIEW_ACTIONS.md` item 128 (high).
- **Maxima and GAP could start programs, write files and reach Lisp.** Both
  run inside the worker and do what the text Sage sends them says, below every
  Python-level gate: Maxima has `system()`, file output, `load` of any file
  and `?name` for raw Lisp; GAP has `Exec`, `Process` and file output. The
  worker now takes those capabilities out of the interpreters by definition,
  so text reaching them by any route cannot use them: Maxima's file, program,
  plot and Lisp functions refuse, `?name` does not parse, and only the
  packages Sage uses load; GAP's kernel primitives for processes, file output,
  kernel modules, profiling and exit refuse, and GAP reads files only from its
  own and Sage's GAP files, never touches its standard streams (where the
  worker's requests arrive) by file number, and asks whether a path exists,
  where it leads or what its checksum is only inside its own files. The mathematics is unchanged. Present in
  every release. `REVIEW_ACTIONS.md` item 127 (critical).
- **Sage evaluated caller strings as Python with the worker's builtins.**
  Building a multivariate polynomial from a string, `R('a*b')`, runs `eval` in
  compiled code, and so do string elements of number fields, fraction fields,
  free algebras, finite fields and more, `timeit`, `CartanType`, `OrderedTree`
  and `desolve_laplace`. That text met neither the validator nor the boundary,
  and it ran with builtins that keep `__import__`. The worker now judges every
  string any library evaluates at runtime, through an audit hook on `exec`:
  it may hold numbers, names, arithmetic and calls, but no attribute, class
  pattern, import, class, dunder or withheld name. What a module evaluates while it is
  imported, and the worker's own code, run as before; `R('a^2/3 + b')` still
  parses. Present in every release. `REVIEW_ACTIONS.md` item 126 (critical).
- **Names and wrapped objects were written into Maxima, GAP and SymPy source.**
  `function('...')` and `SR.symbol('...')` took any string as a name, and Sage
  writes names into the Maxima source it runs in the worker, where a `;` ends
  a statement. A wrapped Python string (`SR._force_pyobject`, or an entry of
  `hypergeometric([...])`) reached Maxima's source, ECL's reader or SymPy's
  `sympify`, and SymPy's converter ran whatever SymPy function a formal
  function was named after (`function('expand')` expanded). Names must now be
  identifiers, as `var()` already required (and a function's name one caller
  code could call as a method, since Sage calls it on arguments it cannot
  convert); the text Sage writes into Maxima for a value must read as a number
  or a constant; a formal function stays formal in SymPy unless SymPy has a
  function class of that name; and `SR._force_pyobject` is not offered.
  Present in every release.
  `REVIEW_ACTIONS.md` item 125 (critical).

## [0.15.0] - 2026-12-16

**The process and file-write release.** Ordinary Sage objects let caller code
reach past the worker. `G.tikz()` and a plot's matplotlib canvas wrote files
wherever they were told, an external SAT solver ran any program the caller
named, and `a.numpy().ctypes` handed out the `ctypes` module. Sage's SQL
databases created files at chosen paths, and offered modules handed out what
they had imported (`lattice_polytope.Popen` was `subprocess.Popen`).
Generator frames reached the real builtins, positional class patterns and
`sage_wraps` read or copied attributes past the dunder rule, and methods such
as `graphs.nauty_geng(options)` and `poly_x(keys)` pasted caller text into
`/bin/sh`. All nine were critical. The worker now judges every process it
starts against the programs Sage's mathematics uses. It holds modules, frames
and file-writing objects at the boundary, opens Sage's databases read-only,
and keeps the session when code exits. Those refusals change what some calls
return, which makes this a minor release. Tool names, schemas and descriptions
are unchanged, and so are the generated code, the allowlists and the star
exports. On SageMath 10.10's own doctests six more examples are refused than
in 0.14.0, all writing files: 98.8781% are accepted, against 98.8797%.

### Security

- **Objects and methods wrote files wherever caller code told them to.** `G.tikz()`
  (and `.tikz()` on posets, polyhedra, word paths and Knutson–Tao puzzles)
  returns a `TikzPicture`, whose `tex(filename)` wrote the document to a path
  the caller chose, and whose `pdf`, `png`, `svg` and `dvi` run the TeX
  toolchain and write their output there, opening a viewer with `view=True`. A
  plot's `.matplotlib()` figure did the same through
  `fig.canvas.print_figure(filename)`. Only `save` and `savefig` were refused;
  none of the other names is one the attribute rules know. On real SageMath
  10.10, `tex()` wrote 4,950 bytes and `print_figure` a 14,692-byte PNG into a
  temporary directory; `pdf()` stopped only because the image has no TeX. Part
  of the text is the caller's, and on a local install the worker writes as the
  user running the client. Both classes are now held at the runtime boundary
  like other interpreters' objects: a `TikzPicture` is shown as its LaTeX
  source and nothing else of it is handed out, and the canvas is withheld while
  the figure stays usable, so the plot tools are unaffected. `ndarray.tofile`
  (on what `.numpy()` returns) wrote nothing, but only because numpy looks
  `open` up in the worker's stripped builtins; it is now refused by name. A
  sweep of Sage's source for methods that open a caller-named file found six
  more, refused by name now: `graphviz_to_file_named`, `latex_file`,
  `metapost`, `qmu_save`, `render_dimacs` (each wrote a file on 10.10) and
  `render` (Gfan's, refused on its source). The `Animation` a word path's
  `.animate()` returns is held too: its `apng` wrote a file, and `gif` and
  `ffmpeg` run encoders. Printing a TikZ picture still gives its whole LaTeX
  source. A new integration test checks that every class the
  boundary holds still exists in the installed runtime. Present in every
  release to date.
  `REVIEW_ACTIONS.md` item 114 (critical).
- **An external SAT solver ran whatever program caller code named.**
  `SAT(solver='kissat')`, and every other DIMACS solver, returned a live
  object whose constructor keeps a caller's `filename` and `command`; calling
  it wrote the problem to that file and passed `command` to
  `subprocess.Popen`. Sage's own `solve(algorithm='sat', solver=SAT,
  s_solver='kissat', ...)` built and ran one the same way, out of the
  boundary's sight. On SageMath 10.10 both wrote the file and tried to start
  the solver; the `command` path was read from Sage's source, not run. The
  worker now makes Sage refuse to build any DIMACS solver, whoever asks, and
  the boundary holds one besides. `SAT()` and `SAT(solver='LP')` solve
  in-process and are unaffected.
  Present since `SAT` was offered. `REVIEW_ACTIONS.md` item 116 (critical).
- **An array's ctypes interface handed caller code the `ctypes` module.** On
  what `.numpy()` returns, `a.ctypes._ctypes` was the live `ctypes` module,
  which loads native libraries and reaches raw memory, and `a.ctypes.shape` a
  ctypes object. No validator rule names those attributes, and the runtime
  boundary passed every module through. On SageMath 10.10 the value's repr
  confirmed the module; nothing was called on it. The boundary now holds
  modules: one reaches caller code only if caller code is offered it by name
  anyway (Sage's own, such as `codes`, `designs` and `groups`, and `math` and
  `operator`), and numpy's ctypes interface and every ctypes object are held
  by class. The array's own values, and every module caller code used before,
  work as they did. Present since `.numpy()` was reachable.
  `REVIEW_ACTIONS.md` item 117 (critical).
- **Sage's SQL databases created files wherever caller code chose.**
  `SQLDatabase(path, read_only=False)` created a database file at any path,
  through SQLite's own C code, which stripping `open` cannot reach. A query
  object, `GenericGraphQuery(sql)` or `SQLQuery(db, sql)`, ran any SQL on
  Sage's graph database, whose connection is writable whatever `read_only`
  says, so `ATTACH` created a file at any path. `get_cursor()` and
  `get_connection()` handed out the raw sqlite3 objects. On SageMath 10.10 the
  constructor and `ATTACH` each created a file in a temporary directory. Every
  connection Sage's SQL layer opens in the worker is now read-only with ATTACH
  off, only Sage's own database classes (compared by identity) may open one,
  and the boundary holds
  raw connections and cursors. `GraphQuery` and `CremonaDatabase` read as
  before; a database of the caller's own is no longer offered. Present since
  those names were offered. `REVIEW_ACTIONS.md` item 118 (critical).
- **Offered modules handed out what they had imported.** An attribute read
  on an offered module reached every name the module imported, not just its
  mathematics: `lattice_polytope.Popen` was `subprocess.Popen`,
  `graph_coloring.LazyImport` and `designs.lazy_import` were Sage's lazy
  importer, which binds any function of any module, and `lattice_polytope.sage`
  was the root `sage` package, from which every module was reachable. `type()`
  of any offered lazy-import proxy (`codes`, `groups`) was the lazy importer's
  class too. On SageMath 10.10 each value's repr confirmed it; none was called.
  A value read off one of Sage's modules is now judged by where it comes from,
  and refused if that is a dangerous Sage module or anywhere outside Sage but a
  few vetted places; lazy-import proxies are judged by what they stand for; the
  lazy importer's class is withheld; and the root package, `sage.all` and the
  dangerous modules are held. The same checks apply to a name read by a string
  (`attrcall`) and to the value augmented assignment (`t.name += x`) loads.
  Every catalog's mathematics works as before. Present since those modules
  were offered. `REVIEW_ACTIONS.md` item 119 (critical).
- **Generator frames reached the interpreter's real builtins.** Inside a
  running generator, `me.gi_frame.f_back.f_back.f_builtins` was the worker's own
  builtins dict, with `open` and `__import__` in it, and a Cython function's
  `func_globals` was its module's namespace. On SageMath 10.10 a membership
  test confirmed the real builtins; nothing in them was called. Frames, code
  objects and tracebacks are now held at the runtime boundary, and so is any
  namespace dict. Generators themselves work as before. Present since caller
  code could define generators. `REVIEW_ACTIONS.md` item 120 (critical).
- **Methods of offered objects passed caller text to a shell.** Several of
  Sage's mathematics functions build a `/bin/sh -c` command by pasting in a
  string argument: `graphs.nauty_geng(options)` and the other nauty
  generators, `LatticePolytope.poly_x(keys)` and `nef_x` (PALP), and the
  command-line interfaces `lcalc(args)` and `sympow(args)`. No validator rule
  sees a shell inside a method. The worker now judges every process start
  where Python announces it, whichever function asked. It admits only the
  programs Sage's mathematics uses (nauty, PALP, gfan, cdd, lcalc, sympow,
  Singular, GAP, ...), and a shell command only if it is plain: no shell
  syntax, and paths only inside Sage's temporary directory or the worker's
  own, which the worker now runs in instead of the directory the server was
  started from. Everything those functions compute still works. What is
  refused behaves like a failed program, so Sage's own probes carry on.
  `desolve_mintides` and `desolve_tides_mpfr`, which compile and run C code,
  are refused; `desolve_rk4` and `desolve_odeint` are the alternatives.
  Verified by reading Sage's source and logging the commands its documented
  examples issue. Present in every release to date. `REVIEW_ACTIONS.md` item
  121 (critical).
- **An exit ended the session.** `raise SystemExit`, or a library calling
  `sys.exit` (passagemath's `Graph.tikz()` goes through dot2tex, which does
  when Graphviz is missing), stopped the worker and discarded the session's
  variables. So did `raise GeneratorExit` and `raise BaseException()`. Each is
  now an error in that call, and the session goes on, even if showing the error
  runs code that exits. `REVIEW_ACTIONS.md` item 122 (low).
- **A positional class pattern read any attribute its class named.** `case
  C(p):` binds `p` to the attribute named in `C.__match_args__`. Caller code
  cannot write a dunder, but `type()` takes one as a string key, so a class
  made with it read `Popen` off `lattice_polytope`. Positional sub-patterns are
  now accepted only on the built-in types that match themselves (`case int(n)`,
  `case str(s)`, ...). No Sage class defines `__match_args__`. Present since
  `match` statements were accepted. `REVIEW_ACTIONS.md` item 123 (critical).
- **`sage_wraps` copied a module's namespace onto a caller object.**
  `sage_wraps(lattice_polytope)(c)` put the module's imports on `c`, where no
  module rule judged a read, and `updated=('__globals__',)` merged a Sage
  module's globals, real `__builtins__` included, into the session namespace.
  So did Sage's own decorators built on it (`specialize`, `options`, ...). The
  worker now guards `functools.update_wrapper` itself, through which every
  such copy goes: no module on either side, and no merge but `__dict__`. The
  offered `sage_wraps` takes only its defaults and still writes decorators.
  Present since `sage_wraps` was offered. `REVIEW_ACTIONS.md` item 124
  (critical).
- **The boundary's entry for the Maxima wrapper named the wrong module.** Item
  112 listed `x.maxima_methods()` as closed, but its table looked for
  `MaximaWrapper` in `sage.interfaces.maxima_abstract`, where no such class
  lives, so the wrapper itself was handed out. Everything it resolves was held
  by another entry, so no route into Maxima was open through it. The entry now
  names `sage.symbolic.maxima_wrapper`. Found by item 114's new test.
  `REVIEW_ACTIONS.md` item 115 (low).

### Changed

- **passagemath pin moved to 10.8.16** (2026-12-08), on first try. It carries
  backports from SageMath 11.0.rc0 and a fix for morphisms of
  finite-dimensional modules with bases. Its new Gröbner engine (grobx) and
  Mathilda simplification come through extras (`passagemath-schemes[grobx]`,
  `passagemath-symbolics[mathilda]`) that the `[passagemath]` extra does not
  install, and the Mathilda names stay stripped. The passagemath allowlist and
  star exports regenerate byte-identical, and the package set is unchanged:
  the 48 passagemath packages move from 10.8.15 to 10.8.16, nothing else. The
  whole suite passes on a cold install, and corpus acceptance is 98.9737% of
  434,173 examples, with the same 3,765 refusals as 10.8.15.

## [0.14.0] - 2026-12-13

**The interpreter-boundary release.** Its main fix: methods Sage offers, such
as `E.pari_curve()`, `G.gap()` and `x._sympy_()`, handed caller code the objects
of another interpreter (PARI, GAP, an external-program interface, SymPy), and
those objects run that interpreter's own commands, out of reach of every rule
the validator enforces. They now show their text and nothing more. A class
pattern with keyword sub-patterns read attributes past the dunder rule. Both
were critical. The worker also gets an allowlisted environment instead of the
server's, PARI runs in its secure mode, and on Python 3.13 and later two
builtins the allowlist lacks are withheld. The server no longer asks PyPI for
FastMCP's newest version at startup, and it requires fastmcp 4.2.9. Methods on
those objects, a format field that reads an attribute and keyword class
patterns are now refused; that change in what a call returns makes this a
minor release. Tool names, schemas and descriptions are unchanged, and so is
the generated code; the allowlist loses one name, `libgiac`. On SageMath
10.10's own doctests, the validator gives the same verdict on every example as
0.13.0 did.

### Security

- **On Python 3.13 and later, two builtins the allowlist lacks were
  readable.** A name bound in a branch that never runs counts as the caller's,
  so the worker withholds every live name the allowlist does not offer. It
  looked only at the namespace's own names, not at its builtins. Python 3.13
  added `PythonFinalizationError` and `_IncompleteInputError`, which the
  allowlist, generated on 3.12, does not name, and `if False:
  _IncompleteInputError = 1` followed by reading the name returned the real
  class. Both are harmless exception classes; a builtin a later Python adds
  would have been reachable the same way. The withheld set now covers the
  builtins, and private builtins (one leading underscore, not a dunder) are
  removed from what caller code sees. The published images and `uvx`
  launchers run 3.12 and were not affected; an install on 3.13 or 3.14 was,
  and SageMath 11.0 (Python 3.14) would have been. Verified on SageMath
  11.0.rc0. `REVIEW_ACTIONS.md` item 110 (low).
- **The server asked PyPI for FastMCP's newest version at startup.**
  `PRIVACY.md` and the Claude plugin's README say the server makes no update
  checks and opens no network connections, but FastMCP's startup banner fetched
  `https://pypi.org/pypi/fastmcp/json` (at most every 12 hours) and cached the
  answer under FastMCP's data directory. It did so in every release since
  `PRIVACY.md` was written (0.9.5) and on every install route. No user data was
  sent; PyPI saw the address and the time of the start. `sagemath-mcp` now sets
  FastMCP's `check_for_updates` to `"off"` before the server starts, whatever
  `FASTMCP_CHECK_FOR_UPDATES` says. `REVIEW_ACTIONS.md` item 111 (low).
- **Offered methods handed caller code the objects of other interpreters.**
  `E.pari_curve()`, `K.pari_nf()`, `G.gap()`, `x._maxima_()`, `x._sympy_()` and
  similar return a PARI, GAP, interface or SymPy object, and those objects run
  their interpreter's own commands: a PARI method read the worker's environment,
  a Python string meeting a PARI object was parsed as GP, every GAP global was a
  method of every GAP object, `hasattr` on one handed GAP a string to evaluate,
  and SymPy evaluates string arguments. The worker now inserts runtime guards
  after validation, into caller code, generated code and tool fragments alike:
  such an object is shown as the text it prints and every other use is refused,
  with advice naming the Sage method that does the same. `hasattr`, `attrcall`
  and referenced methods are covered, and a format field that reads an attribute
  (`"{0.real}".format(z)`) is refused. PARI runs in its `secure` mode; the
  worker no longer inherits the server's environment, only the variables that
  run Python and Sage; and `libgiac`, Giac's evaluator, is no longer offered.
  `REVIEW_ACTIONS.md` item 112 (critical).
- **A class pattern read attributes past every attribute rule.**
  `case object(__class__=c)` read a dunder the dunder rule refuses everywhere
  else. Class patterns with keyword sub-patterns are refused; `case int():`,
  `case str(s):` and sequence patterns are unaffected. `REVIEW_ACTIONS.md`
  item 113 (critical).
- **fastmcp 4.2.9, and it is now the floor.** fastmcp published six advisories
  on 2026-12-12 for 4.2.7, the locked version, all fixed in 4.2.8 or 4.2.9.
  None has a path through this server's configuration:
  - **GHSA-j4mm-jcg5-fw93** (regular-expression denial of service in
    resource-template matching) needs several variables in one path segment,
    and each of the three resource templates has one.
  - **GHSA-g3qv-ccc3-7v63** (subjectless tokens shared session state) has no
    second principal to mix up: the static bearer token is the only token the
    server accepts, so everyone who holds it is the same principal already.
  - **The other four** cover authenticated proxies, webhooks and OpenAPI
    tools, none of which this server uses.

  The images and the lock move to 4.2.9 anyway, and `pyproject.toml` and the
  conda recipe now require `fastmcp>=4.2.9,<5`, because pip leaves an installed
  fastmcp in place for as long as it satisfies the requirement. `mcp[cli]` rises
  to 2.3.0, the floor fastmcp 4.2.9 itself sets. 4.2.9's new Host and Origin
  check for loopback binds changes nothing: `main()` already turns strict
  protection on for every HTTP transport. The same lock refresh moves cyclopts
  5.7.5, filelock 4.5.2, idna 3.22, jedi 0.20.2, parso 0.8.8, platformdirs
  4.14.10 and sse-starlette 3.7.2, and, for development, hypothesis and ruff
  0.17.7.

## [0.13.0] - 2026-12-08

**The worker-leak release.** Its main fix: a workspace stopped while its Sage
worker was starting, or while a cancel or a timeout was restarting it, left
that worker running outside `max_sessions`, idle culling and shutdown, at
about 160 MiB each. On real Sage, a cancel and a stop sent together did it
every time. The refusal of a `scipy.constants` import now gives the
constants; that change in what a call returns makes this a minor release.
fastmcp moves to 4.2.7 in a refresh of 34 locked packages, the passagemath pin
to 10.8.15 with its new Mathilda interface stripped, and the Sage image's
filelock floor to 4.3.0. Tool names, schemas and descriptions are unchanged,
and so are both allowlists and the generated code. On SageMath 10.10's own
doctests, the validator gives the same verdict on every example as 0.12.0 did.

### Changed

- **An import of `scipy.constants` is answered with the constants.** Its
  refusal used to suggest scipy's numerical tools (`numerical_integral`,
  `find_root`, ...), which say nothing about constants, and Sage's `units`
  has none either. In the 0.12.0 release gate, Gemini asked for
  `from scipy.constants import h, c, k` in the Wien-peak case and needed
  another call to write them out. The refusal now gives the 2019 SI defining
  constants as exact rationals: `h = 662607015/10**42`, `c = 299792458`,
  `k_B = 1380649/10**29`, `q_e = 1602176634/10**28`. The charge is `q_e`,
  because `e` is Euler's number. Other `scipy` imports keep their advice.
- **The client release gate reports tool evidence for every case.** Its
  summary now says how many passes have the expected answer in the responses
  of the case's own tools. Each number is compared on its own, and the
  numbers may come from several calls. It is reported, never part of the
  verdict. In the 2026-11-24 and 2026-11-29 runs, all 131 passes had
  evidence. `--json-out` also keeps each client's final answer, so a change to
  how answers are matched can be tried on real answers first.
- **passagemath pin moved to 10.8.15** (2026-11-30), with its new CAS interface
  stripped. 10.8.15 backports fixes from SageMath 11.0.beta8 and adds
  `mathilda`/`Mathilda` to `sage.interfaces.all`, an interpreter interface to
  the Mathilda CAS that evaluates whatever input string it is given, through a
  library rather than a subprocess. Three integration tests caught both names
  as reachable and not covered by the scrub. They are now in
  `DANGEROUS_BARE_NAMES` beside `Maxima` and `Mathics3`, and the passagemath
  allowlist and star exports regenerate byte-identical. The `[passagemath]`
  extra does not install `passagemath-mathilda`, so the names did not resolve
  on this runtime; they would wherever someone installs it. The whole suite
  passes on a cold install, and corpus acceptance is 98.9733% of 433,989
  examples (3,765 refused). Also in the group: coverage 7.18.0 and hypothesis
  6.170.27.
- **fastmcp 4.2.7 and a refreshed lock.** Dependabot moves only direct
  dependencies, so 34 locked packages had fallen behind; a `uv lock --upgrade`
  moves them together, 27 of them in the passagemath image: fastmcp and
  fastmcp-slim 4.2.7, cryptography 51.0.1, tornado 6.6.2, certifi 2026.11.20,
  uvicorn 0.56.0, httpx2 and httpcore2 2.18.1, sse-starlette 3.7.1,
  pydantic-settings 2.16.4 and pyyaml 6.0.4 among them. fastmcp 4.2.7 resolves
  a percent-encoded or fragment-carrying resource read to the URI its template
  forwards before authorizing it, so `resource://sagemath/session/al%6C` now
  reaches the handler as `all`. That changes nothing here, because the session
  resource filters on the caller's own identity and `{scope}` only picks a
  workspace name within it; a new test reads six spellings from a second
  client on both protocol eras and finds none of the first client's workspace.
  CI's pinned uv moves to 0.13.13, which exports `requirements-passagemath.txt`
  identically to 0.13.10.

### Security

- **A stopped workspace could leave its Sage worker running.** A stop that
  landed while the workspace's worker was starting, or while a cancel or a
  timeout was restarting it, let the start or the restart finish anyway. The
  worker then ran outside `max_sessions`, idle culling and shutdown until the
  server exited, at about 160 MiB each. On real Sage, `cancel_sage_session` and
  `stop_sage_session` sent together did it every time. A stop now waits for a
  start or restart in progress and reaps what it launched, and a stopped
  workspace launches nothing. Three related races are closed with it. Cancelling
  a call no longer wipes its workspace if that was stopped and started again in
  the meantime. A handle revoked while a call waited can no longer re-create its
  workspace. The server's shutdown clears its table of handles.
  `REVIEW_ACTIONS.md` item 109 (medium), found by an automated review.
- **filelock 4.3.0.** Thirty advisories published 2026-12-04 failed CI's
  security job on every pull request, against filelock 4.2.1, the Sage
  image's floor: lock races, stalls and file overwrites in `ReadWriteLock`,
  `SoftFileLock` and the async locks (5 moderate, among them
  GHSA-22wc-j8c9-7gxg, an overwrite of victim-owned files through a directory
  swap; 25 low, some Windows-only). One is fixed in 4.2.12, the rest in 4.3.0.
  Not reachable: neither the server nor `sage.all` imports filelock, and only
  virtualenv, tox and python-discovery in the image use it. The floor in
  `sage-security-floors.txt` moves to 4.3.0, and `uv.lock` to 4.3.3, where
  filelock is a development dependency only.

## [0.12.0] - 2026-11-29

**The hardening release.** Its main fix closes a hole in the configuration
this project recommends most. In the README's `docker run`, the check that keeps
a DNS-rebinding web page out of the HTTP transports checked nothing. A page
the user visited could evaluate Sage code and read the result. The check now
runs on every connection. An HTTP deployment reached by a DNS name therefore
has to list that name in `FASTMCP_HTTP_ALLOWED_HOSTS`, or it gets 421 (the
Helm chart lists its own names). That change, and tools that now return values
they used to refuse or got wrong, make this a minor release. The automated
reviews that found it also found:
- workspace handles that piled up with every repeated start;
- output too large for one protocol line;
- progress delivery that could hold a finished result;
- inputs past a limit refused with a raw exception;
- the bearer token reaching the worker;
- Poisson sampling, which had never worked.

fastmcp moves to 4.2.6 with its new change-notification streams turned off.
Tool names and schemas are unchanged, and so are both allowlists. The
generated code changes only for Poisson. On SageMath 10.10's own doctests, the
validator gives the same verdict on every example as 0.11.0 did.

### Security

- **In a container, the DNS-rebinding check now actually runs.** The HTTP
  transports checked `Host` and `Origin` only for connections arriving on a
  loopback address (fastmcp's `auto` mode). Docker delivers a connection to a
  port published on `127.0.0.1` to the container's own address, so in the
  configuration the README recommends, nothing was checked. A web page whose
  domain rebinds to 127.0.0.1 could evaluate Sage code and read the result.
  This was verified against a running container: `tools/call` completed under
  `Host: attacker.example`. The check now covers every connection (strict
  mode).
  - It accepts `localhost`, `127.0.0.1`, `::1`, the address a connection
    arrived on (so probes by pod IP still work), and the names in
    `FASTMCP_HTTP_ALLOWED_HOSTS`.
  - **Upgrade note:** an HTTP deployment reached by a DNS name gets 421 until
    that name is listed in `FASTMCP_HTTP_ALLOWED_HOSTS` as a JSON list. That
    covers a reverse proxy, an ingress and a Kubernetes or Compose service
    name. The Helm chart now sets the variable to its service names and its
    ingress hosts.
  - The SSE transport now also honours that list.
  - The `~/.sage` tmpfs in the compose file and the README's `docker run`
    lines now belongs to the `sage` user with mode 0700, instead of Docker's
    world-writable default.

  Found by an automated review (PR #324). See `REVIEW_ACTIONS.md` item 107.

- **The Sage worker no longer inherits the HTTP bearer token.** The server
  removes `SAGEMATH_MCP_HTTP_AUTH_TOKEN` from the worker's environment, since
  the worker authenticates nothing. This is defence in depth: no path from
  caller code to the environment is known. The worker and server still run
  as the same OS user, so this is not a process boundary, and `SECURITY.md`
  now says so.

- **Starting a workspace again no longer issues another handle.** Each
  `start_sage_session` for a workspace that already existed added a new
  handle to the server's table. Every handle stayed valid until the workspace
  was stopped or culled, and any evaluation kept the workspace from being
  culled. A client repeating the call could therefore grow the server's
  memory without limit: 20,001 starts of one workspace left 20,001 handles,
  about 157 bytes each. A repeated start now returns the existing handle, so a
  live workspace has one. Stopping the workspace still revokes it, and the
  next start issues a new one. This affected stdio, and HTTP clients on the
  2025-11-25 protocol or older. Over HTTP on the 2026-07-28 protocol, every
  start already creates a new workspace, and `max_sessions` bounds those.
  Found by an automated review (PR #328). See `REVIEW_ACTIONS.md` item 108.

### Added

- **The Claude plugin carries what Anthropic's directory lists it from.** Its
  `plugin.json` now has:
  - an icon, a copy of the project's;
  - links to the usage guide, the support policy and the privacy statement;
  - under `network.hosts`, the hosts it reaches.

  The hosts were measured with a traced first start using a fresh uv cache.
  That start reached `pypi.org` and `files.pythonhosted.org` for the packages,
  and `releases.astral.sh` for Python 3.12. A second start opened no internet
  connections. The plugin's README now names the same three hosts. The
  directory reads the icon only once, when a submission is first saved, so it
  had to be in the plugin before submission. `claude plugin validate` now
  reports nothing.

### Changed

- **Two runtime hints say what actually went wrong.** Both came from the
  2026-11-24 client runs.
  - A session variable that has taken a function's name is now named: after
    `N = 10^6`, `N(s, digits=12)` fails with "`N` holds 1000000 in this
    session, so `N(...)` calls that value". Claude Code made this mistake in
    both runs. For `N` and `n`, the hint adds that `numerical_approx(...)` and
    `.n(...)` still work and that `N = numerical_approx` restores the
    function. Deleting `N` is refused, because the server provides it. Other
    names point to `reset_sage_session`. The general "a number is not a
    function" hint is unchanged when no session variable is involved.
  - MATLAB's `A \ b` is a syntax error in Sage, and its hint said the
    client's newlines were double-escaped. A backslash between two operands
    now suggests `A.solve_right(b)` (or `A.solve_left(b)`). A literal
    backslash-`n` pair keeps the double-escape hint.

- **fastmcp 4.2.6, with change notifications kept off.** fastmcp 4.2.5 began
  serving `subscriptions/listen` on 2026-07-28 connections by default. The
  server then advertised `listChanged` for its tools, prompts and resources
  and `resources.subscribe`, and every client that supports it held a request
  open for as long as it stayed connected. This server never sends a change
  notification, because its tools, prompts and resources are fixed when it
  starts. So the setting is off, and the server advertises what it did on
  4.2.4. On fastmcp 4.2.4 and older, which have no listen streams, the setting
  is left alone. fastmcp 4.2.6 no longer depends on authlib, so the passagemath image
  no longer installs it. CI's pinned uv moves to 0.13.10, which exports
  `requirements-passagemath.txt` identically.

### Fixed

- **`distribution_operation` handles Poisson and Student's t at their edges.**
  - Poisson `sample` failed on every call. Its template drew from a
    `numpy_rng` that nothing defined. It now draws from NumPy's default
    generator.
  - Poisson `cdf` at a negative point returned P(0) instead of 0, because it
    truncated the point toward zero. `pdf` at a non-integer point now returns 0
    instead of a number that mixed the point with its integer part.
  - Poisson `pdf` and `cdf` without `x` returned 0, and a negative rate was
    accepted. Both are now refused with a message.
  - Student's t with two or fewer degrees of freedom refused its pdf, cdf and
    quantile, because the undefined mean or variance was built for every
    operation. Only the undefined moment is refused now.

  Found by an automated review (PR #324).

- **Inputs past a limit get a refusal that names the limit.** These inputs
  were refused before too, and the session kept its variables.
  - Deeply nested code now gets "exceeds maximum AST depth (2004 > 75)".
    Before, it got "maximum recursion depth exceeded", because the depth
    check itself recursed. In a helper tool's expression, that
    `RecursionError` escaped the tool as a raw exception.
  - A tool argument longer than the 128 KiB source limit is refused before it
    is parsed.
  - So is a list argument whose JSON is longer than that limit, such as a
    `statistics_summary` dataset of about 6,500 values or more. The worker
    already refused the generated snippet, but that refusal escaped the tool
    as a raw `SageEvaluationError`.
  - Code refused for its length is no longer written to the log. The log kept
    the first three lines, and a single long line went in whole.
- **A client that stops reading progress events no longer holds a finished
  result.**
  - `evaluate_sage_streaming` now waits at most 5 seconds to deliver the
    queued output lines, then returns the result, which still contains the
    whole output.
  - `evaluate_sage` waits at most 5 seconds for its final progress event, and
    an error sending it no longer replaces the result.
  - Before, a stalled receiver kept the call open and held the session's lock
    indefinitely.

  From PR #327.

- **Large output no longer breaks the session's next call.** The worker sends
  each answer as one line, and the server reads at most 8 MiB of a line.
  - A larger answer, such as a 9 MiB `print` or a 9 MiB result, failed with
    a raw `ValueError`.
  - Non-ASCII output grows when JSON-escaped (`é` becomes six characters):
    printing 3,000,000 `é` made an 18 MB line. The part left in the pipe then
    failed the next call as well.
  - The worker now keeps at most 2 MiB of escaped output, plus the
    "… [output truncated]" marker, and sends at most 1,000 progress lines per
    call. `SAGEMATH_MCP_MAX_STDOUT` still truncates further.
  - An answer still larger than 6 MiB, such as a huge result, becomes an
    ordinary error. The session keeps its variables either way.
  - With `capture_stdout=false`, output is discarded instead of being
    buffered in the worker and then dropped.

  From PR #328.

## [0.11.0] - 2026-11-24

**The client-recovery release.** Two release-gate runs of the extended
client cases traced every failure to the call that caused it. Two were
defects in the test harness (see Fixed) and the rest were the models' own
mistakes, except one, which was the server's: a 31-digit integer argument,
retried as decimal digits wrapped in literal quotes, was refused by the
exact-integer guard although nothing had been rounded. Such an argument is now
accepted, and a tool returning a value where it used to refuse makes this a
minor release. The server instructions, the `evaluate_sage` description and
several refusals now steer clients away from common mistakes: importing NumPy,
the bare `pari` interface, invented Bessel-zero names and formatting a symbolic
value. Floors and locks move past advisories in mistune, soupsieve, tornado,
authlib and fastmcp (see Security). passagemath moves to 10.8.14 and its image
to Debian 13. Tool names, schemas, generated code and both allowlists are
unchanged.

### Security

- **mistune 3.3.4.** Raise the Sage image floor to fix CVE-2026-97698 and
  CVE-2026-97699, two quadratic-time parsing denial-of-service vulnerabilities.
- **fastmcp 4.2.4 and authlib 1.9.10.** FastMCP fixes concurrent redemption
  of OAuth proxy codes and refresh tokens and revoked proxy tokens being
  accepted after refresh; Authlib rejects private keys in registered JWKS that
  can cause expensive RSA key imports. This server uses a static bearer-token
  verifier, not an OAuth proxy or dynamic client registration.
- **soupsieve 4.0 and tornado 6.6.1.** Five advisories published 2026-11-13
  failed CI's security job on every pull request. Four are against soupsieve
  2.9.0, the Sage image's floor: GHSA-6655-6qjp-jx7x and GHSA-mmhr-3c5m-f64f
  (high) and GHSA-4j63-6c4x-wfg4 and GHSA-7g44-g9rc-x53w (moderate), an
  exponential ReDoS, unbounded recursion and polynomial-time matching on
  untrusted selectors or HTML, the last fixed only in 4.0. The fifth is
  GHSA-5cjw-f85j-cv6r (low), an open redirect through triple-slash paths in
  tornado 6.6, fixed in 6.6.1. None is reachable: both are in Sage's Jupyter
  stack, and tornado reaches passagemath through `ipykernel` and
  `jupyter-client`. The server starts no Tornado server and parses no HTML,
  and caller code cannot import either. `sage-security-floors.txt` raises both
  floors. soupsieve 4's breaking changes are selector semantics, not API, and
  on the 10.10 image the floors add no `pip check` conflict and
  BeautifulSoup's `select` still works. `uv.lock` and
  `requirements-passagemath.txt` move to tornado 6.6.1.
- **authlib 1.9.9.** Authlib 1.9.7 to 1.9.9 (2026-11-15 to 17) fix
  GHSA-8cj9-p42v-64gg (high: a JWE JSON message with unbounded `recipients`
  costs one RSA decryption each), GHSA-5mqf-4prf-9r2m (moderate: ECDH-1PU
  decryption accepted any `enc`, so a co-recipient could forge a sender),
  GHSA-4gjv-v7fq-ghfp (moderate: the OAuth 1.0 server accepted HMAC-SHA1 and
  PLAINTEXT signatures from a client with no secret) and GHSA-xjwv-fw68-2chh
  (moderate: on an endpoint that accepts the `none` method, a confidential
  client could authenticate with its client_id alone). OSV listed none of them
  when they were taken, so the audit was still green. Not reachable: authlib
  comes in through fastmcp's OAuth support, and this server's optional bearer
  check is a static-token `TokenVerifier` that decrypts no JWE, serves no
  OAuth 1.0 and runs no authorization server. `uv.lock` and
  `requirements-passagemath.txt` move to 1.9.9, with httpx2 and httpcore2
  2.16.2 and python-multipart 0.0.34.

### Changed

- **An exact integer given as quoted decimal digits is accepted.** In a
  Claude Code run, `next_prime`'s argument for 10^30 first arrived as `1e+30`,
  which the guard rightly refused as already rounded; the retry wrapped the
  digits in a second pair of quotes, `"\"1000…000\""`, and was refused too. Every
  argument parsed as an exact integer now strips one matching pair of `"` or
  `'` before parsing. A JSON number above 2^53, a float and anything that is
  not decimal digits are still refused.
- **PARI guidance** now recommends native Sage functions and a bracketed Bessel
  root calculation instead of suggesting `.pari()` on arbitrary Sage objects.

- **Evaluation guidance** now tells clients to use Sage's available numerical
  primitives without importing NumPy or SciPy, to reset through the session
  tool, and to avoid the blocked bare `pari` interface. A refusal of the
  nonexistent `bessel_J_zero` and `bessel_zero` names now suggests Sage's
  `find_root` spelling. Formatting a symbolic expression with a numeric format
  specifier now includes a hint to evaluate it numerically first.
- **pydantic 2.14.4** replaces 2.14.3 in the dependency lock and the generated
  PassageMath image requirements.
- **Client test diagnostics** report recovered answers, response matches and
  error categories separately from the unchanged strict verdict. Opt-in
  per-case wire traces are written as calls happen, so interruptions keep them;
  a separate sanitizer exports payload-free structural traces.
- **Dependencies refreshed** within their existing ranges: fastmcp 4.1.8
  (4.1.7 and 4.1.8 require patched Authlib and joserfc), authlib 1.9.6,
  numpy 2.5.5, pydantic-settings 2.16.3, cyclopts 5.5.1, and among the
  development tools ruff 0.17.5, pytest-asyncio 1.5.0, coverage 7.17.3 and
  cosmic-ray 8.9.0. CI and `requirements-passagemath.txt` move to uv 0.13.9,
  by way of 0.13.8; neither changes the export apart from versions and hashes.
- **fastmcp 4.2.2**, taken separately from that refresh. 4.2.0's breaking
  changes are in the skills API, which this server does not use, and a Python
  3.11 floor below this package's 3.12. 4.2.1 is a security patch to
  fastmcp's JWT and OAuth handling, none of which this server uses, and 4.2.2
  fixes skills listing. With it comes py-key-value-aio 0.5, the in-memory
  store behind the response-caching middleware's list caching. Tool names,
  schemas and descriptions are unchanged, and fastmcp raises no deprecation
  warning in the suite.
- **passagemath pin moved to 10.8.14** (2026-11-16), the gated bump. It
  carries backports from SageMath 11.0.beta6: bug fixes in
  `DiscreteProbabilitySpace`, `CRT_basis` for moduli that are not pairwise
  coprime, `edge_disjoint_paths`, `IntegerVectors` and polynomial conversion,
  and Matplotlib stylesheet options in `plot`. The passagemath allowlist and
  star exports are byte-identical, and the package set is unchanged. The whole
  suite passes on a cold install, and corpus acceptance is 98.9733% of 433,827
  examples, with the same 3,764 refusals as 10.8.13. That makes three
  consecutive passagemath releases through the gate on first try. 10.8.14
  publishes no Windows-on-ARM wheels for 13 of its packages, a platform this
  project never claimed. Linux x86_64 and aarch64, macOS and Windows x64 keep
  every Python 3.12 wheel.
- **The passagemath image is built on Debian 13 (trixie)**, the current
  stable, instead of Debian 12 (bookworm), still on Python 3.12. A Trivy scan
  of the two base images found 212 known vulnerabilities in trixie's
  system packages against 357 in bookworm's (high: 49 against 100; critical:
  none against 2). Nothing in the image installs a Debian package at runtime.
  On arm64, cysignals 1.12.6 and memory-allocator 0.1.4 have no wheel and are
  compiled in the build stage; both build with trixie's GCC 14. The amd64
  image passes the release's stateful smoke test (both protocol eras, Maxima,
  GAP) and `scripts/exercise_mcp.py` under the README's hardened `docker run`.

### Fixed

- **Per-case client traces work with Codex.** The tracing proxy read its
  output path from an environment variable, and Codex does not pass its
  environment to MCP servers, so `--trace-dir` turned every Codex case into
  `NO_TOOL_CALL`. The path is now a `--log` argument, registered per case.
- **The client cases accept `calculate_expression` wherever they accept
  `evaluate_sage`**, outside the session cases. Codex answered the
  elliptic-curve conductor and twin-prime cases correctly through it, and the
  strict verdict failed it, or would have, for the tool it chose. A test now
  keeps the two lists in step.
- **The README's DOI badge rendered as a broken image.** zenodo.org's badge
  endpoint refuses GitHub's image proxy, so the badge is now a static
  shields.io one, still linking to the concept DOI, and
  `scripts/set_zenodo_doi.py` writes and converts to that form.
- **The denylist and star-export generators no longer warn about a module no
  supported Sage has.** Every run printed "could not import for denylist
  derivation: sage.misc.attached_files". That warning exists to flag a
  dangerous module that has quietly stopped protecting anything, so a
  permanent false one teaches people to ignore it. Neither SageMath 10.10
  nor passagemath 10.8.14 ships that module. Its names (`attach`,
  `attached_files`, `detach`, the load-path helpers) come from
  `sage.repl.attach`, which stays listed, and they are bare-name denylist
  entries as well. The entry is dropped from `DANGEROUS_SAGE_MODULES`. The
  derived danger set is unchanged on both runtimes: 263 names on 10.10 and
  261 on passagemath, each identical before and after.
- **The Bump Version workflow's first real run, for 0.10.1, failed twice
  more** after the fix in 0.10.0. The script re-locks with `uv lock
  --offline`, which needs a warm uv cache; a runner's starts empty, so the
  script only warned and the bump commit left `uv.lock` at the old version,
  which `uv lock --check` refuses. And `gh pr create` failed, because this
  repository does not let GitHub Actions create pull requests. The workflow
  now re-locks online (no `--upgrade`, so only the project's own line moves)
  and checks the lock, then pushes `release/vX.Y.Z` and puts the pull-request
  link and the tag command in the run summary. It no longer asks for
  `pull-requests: write`. A pull request opened with the workflow's token would
  start no CI anyway, so it is opened by a person.

## [0.10.1] - 2026-11-10

**The conda-forge fix.** conda-forge's `sage` moved from 10.9 to 10.10, and
the conda install the README describes stopped working: started from its
environment without activating it, the server failed every Sage-backed tool,
whatever the sagemath-mcp version. The worker now finds the programs of its
Sage's environment (see Fixed). Nothing else changes: tool names, schemas,
descriptions, generated code and every doctest-corpus verdict are as in 0.10.0.

### Fixed

- **conda-forge's Sage 10.10 failed every tool when the server was started
  without activating its environment**, which is how the README registers it
  (`.../envs/sage/bin/sagemath-mcp`). Sage 10.10 runs the `gap` program while
  importing `sage.all`, to read the GAP kernel's root paths, and finds it on
  `PATH`. The worker inherited the client's `PATH`, which has no environment
  directory, so its first import failed with `Startup code failed: [Errno 2] No
  such file or directory: 'gap'`. Sage 10.9 did not run `gap` there, which is
  why 0.9.7 passed the same check. The worker now gets the directory of the
  `sage` it launches first on its `PATH`, as activation would, whenever that
  directory is not already on it. A Sage already on `PATH` (the Docker image)
  is unaffected. Earlier releases work on conda-forge's Sage 10.10 only with
  the environment activated, or with `PATH` set in the client's server entry.

## [0.10.0] - 2026-11-09

**The session-lifecycle release.** A session loses its variables four ways
without being asked to: a cancel, a timeout, a crashed worker and idle culling.
Each had a path that undid the loss or misreported it. With persistence on, a
cancel or a timeout was undone by journal replay (REVIEW_ACTIONS 103). A crashed
worker's journal outlived it and could rebuild what the crash destroyed (104).
Idle culling killed computations that were still running (105). And a snippet
that read a lost variable ran with the name's meaning in a fresh worker, so a
lost `e = 5` came back as Euler's number (106). Each is fixed and measured
against SageMath 10.10 (see Fixed). Tool output changes, which makes this a
minor release: a cancelled call says it was cancelled instead of reporting a
crash, a read of a lost variable is refused with a `NameError` that names what
discarded it, and the refusal for an unknown name says an earlier variable may
be gone. Advisories against authlib, joserfc and tornado are cleared, and so
are three Sage-image floors that were themselves vulnerable. None was reachable,
and the floors are now audited against OSV in CI and weekly (see Security).
Tool names, schemas, descriptions and generated code are unchanged, and so is
every doctest-corpus verdict.

### Security

- **authlib 1.9.1.** pip-audit, which blocks CI, found authlib 1.8.0 under six
  advisories published 2026-10-27/28 (CVE-2026-96760, a JWS signature bypass,
  and CVE-2026-114615 to -114618 and -114620, all fixed in 1.9.0; and
  CVE-2026-114616, an empty HMAC key, fixed in 1.9.1). They cover JOSE
  verification and the OAuth/OpenID server and client helpers. Not reachable:
  authlib comes in through `fastmcp-slim` for its OAuth and JWT providers,
  which this server never configures. The optional bearer check (`auth.py`) is
  a constant-time comparison of its own, and importing the server loads no
  authlib module. `uv.lock` and `requirements-passagemath.txt` move to 1.9.1,
  and nothing else changes. The published 0.9.7 images carry 1.8.0 and pick
  up 1.9.1 with the next release. A fresh `pip install` resolves 1.9.1 already.
- **joserfc 1.7.7.** pip-audit, which blocks CI, found joserfc 1.7.5 under
  CVE-2026-119284, published 2026-10-30 and fixed in 1.7.6. Compact JWS
  parsing copied an attacker-sized payload before its size check rejected it,
  so the limit did not bound memory. Not reachable here. Importing the server
  loads joserfc, through fastmcp's auth module. But the only call that parses
  input with it, `extract_compact`, is in fastmcp's private-key-JWT client
  authenticator for an OAuth `/token` route. This server's optional bearer
  check is a `TokenVerifier`, which mounts no routes. `uv.lock` and
  `requirements-passagemath.txt` move to 1.7.7 (released 2026-10-19, an hour
  after 1.7.6), and nothing else changes.
- **tornado 6.6.** GHSA-pcg2-g6cj-q92c, GHSA-pw9p-v7r6-gx4p and
  GHSA-r4j5-9xpp-3985, published 2026-10-28 and fixed in 6.6, cover quadratic
  CPU on folded HTTP headers, an open redirect in `RedirectHandler` and
  event-loop blocking on bodies with many small chunks. Not reachable: tornado
  is in Sage's Jupyter stack and, for passagemath, comes in through `ipykernel`
  and `jupyter-client`. The server starts no Tornado server, and caller code
  cannot import it. `sage-security-floors.txt` raises the image's floor to 6.6,
  and `uv.lock` and `requirements-passagemath.txt` move to 6.6 with nothing
  else changed. Dependabot's #275 raised the floor alone, which
  `tests/test_sage_security_floors.py` correctly refused: the lock was below it.
- **Three Sage-image floors were themselves vulnerable, and the floors are now
  audited.** `sage-security-floors.txt` promises the lowest version that clears
  every advisory, but pip-audit only ever covered the lock, never the floors.
  `mistune>=3.3.0` sat inside GHSA-6m44-fpc8-c3rq (high, a RecursionError DoS
  introduced in 3.3.0 and fixed in 3.3.3). `virtualenv>=21.14.9` sat inside
  GHSA-cx6f-vjhg-g3cc (high, fixed in 21.14.13) and GHSA-4f8h-vr72-p32c
  (moderate, fixed in 21.14.10). `setuptools>=83.0.0` sat inside
  GHSA-xmj3-9gf7-h52w (low, Windows only, fixed in 84.1.0). The floors move to
  3.3.3, 21.14.13 and 84.1.0. Not reachable: the server runs none of these. In
  practice a fresh image was already above them, because pip installs the
  newest release over a base below a floor. `make audit-floors` now pins each
  floor to its exact version and audits it against OSV, whose data caught the
  virtualenv advisory that pip-audit's default PyPI source missed. CI's
  `security` job and the weekly audit both run it. Dependabot is excluded from
  the file: it treats floors as requirements and lifted six to the newest
  release in #283 (soupsieve across a major), while leaving setuptools below
  its fix.

### Changed

- **The refusal for an unknown name says an earlier variable may be gone.** A
  session's variables are discarded by a reset, a cancel, a timeout, a crash and,
  by default, 15 minutes idle. The first four say so in the call they affect,
  but idle culling tells nobody. The next call that read a lost variable met
  "'secret' is not a name this server offers. If it is a typo, check the
  spelling; ...", which sends the model looking for a typo. The refusal now also
  says that a name holding a value in an earlier call is gone for one of those
  reasons, and to assign it again. The first sentence, which the corpus sweep
  keys on, is unchanged, and so is every verdict. The verdict fingerprint moves,
  because it covers refusal messages in full. A symbol-shaped name such as `M`
  met no refusal, because `evaluate_sage` declared it as a fresh symbol. That is
  fixed below (REVIEW_ACTIONS 106).
- **Dependencies refreshed** (`uv lock --upgrade`, ~70 packages). In the
  runtime set: `fastmcp`/`fastmcp-slim` 4.1.2 → 4.1.6, `starlette` 1.7.0 →
  1.10.0, `sse-starlette` 3.7.0, `pydantic` 2.14.3 (`pydantic-core` 2.50.4),
  `pydantic-settings` 2.16.2, `anyio` 4.16.0, `authlib` 1.9.5, `joserfc` 1.8.0,
  `httpx2` 2.16.0, `websockets` 17.4 and `cachetools` 8.0.0 (a major, through
  fastmcp's key-value store). `keyring` and seven helpers leave the lock,
  because fastmcp-slim 4.1.6 no longer asks for its key-value store's
  `keyring` extra. The passagemath set takes
  `python-dateutil` 4.0.0 and `sphinxcontrib-jsmath` 2.0.0 (majors, through
  `jupyter-client` and `sphinx`), `numpy` 2.5.4 and `ipython` 9.18.1. `cyclopts`
  was held at 5.3.3 while 5.4.0 had been on PyPI for an hour, and followed a
  day later. The passagemath image's `python:3.12-slim-bookworm` base moves to
  Docker's 2026-11-05 rebuild (`935c3c5`, still Python 3.12.16, newer Debian
  packages). Dependabot missed that one: it compares the tag, which did not
  change, and reported "No update needed".
  `requirements-passagemath.txt` is re-exported with the pinned uv. Dependabot
  had been proposing none of this: since hatchling 1.33.0 its weekly grouped
  update has failed on hatchling ("No files have changed!"), and one failing
  member sinks the group. `dependabot.yml` now ignores hatchling, which moves
  with hand refreshes like this one.
- **CI installs uv 0.13.7** (from 0.13.5, pinned in `.tool-versions`, which
  Dependabot cannot bump). With 0.13.7, `uv lock --check` passes and the
  passagemath export is byte-identical, so no lock or export change comes with
  it. The `clean install` job's `ghcr.io/astral-sh/uv:0.13.7-debian-slim` image
  exists.

### Fixed

- **The smoke test never stopped a running computation.** The step in
  `scripts/exercise_mcp.py` meant to cancel a long computation sent
  `import time` and `time.sleep`, which the policy refuses at once: the
  "long-running" call had already failed when `cancel_sage_session` reached an
  idle worker, and the script only printed both outcomes. It now runs a loop the
  policy allows, waits for the server's progress heartbeat, then interrupts it
  and checks that the session's variables survive, and runs it again, cancels
  it and checks that they are gone and the restarted worker answers. Each stop
  must end the call within 60 s. Runs in CI's `smoke` and `clean install`; with
  the old code the script now fails.
- **A cancelled computation reported a crash.** The call that
  `cancel_sage_session` ended came back as "Sage worker terminated
  unexpectedly." -- what a crash says -- because the worker's output closes the
  same way for both. It now says the computation was cancelled by
  `cancel_sage_session`, that the session's variables were discarded, and that
  `interrupt_sage_session` stops a computation while keeping them. A crash still
  reports "terminated unexpectedly", including one after a cancel. Found by the
  smoke test above, which now asserts each stopped call's message.
- **A cancel or a timeout was undone by journal replay** (REVIEW_ACTIONS 103,
  low). With `SAGEMATH_MCP_PERSIST_SESSIONS=1`, both restarted the worker but
  kept the code journal. When the session was culled or stopped and used again,
  the replay restored the variables the caller had been told were discarded.
  Measured against SageMath 10.10, a cancelled `secret` came back after a cull.
  Both paths now clear the journal in memory and on disk, as `reset` does since
  item 84, and fail loudly if the file cannot be deleted. Statements made after
  the restart are still persisted. Off by default, so unaffected without
  persistence.
- **A crashed worker's journal outlived it** (REVIEW_ACTIONS 104, low). A
  worker that died on its own -- a segfault, or the OOM killer, which may pick
  an idle worker for another session's computation -- lost its variables but
  kept its journal. The call it ended said only "Sage worker terminated
  unexpectedly.", `list_sage_sessions` kept counting the dead statements, and
  with persistence on a cull and the next call replayed them, restoring
  variables the crash had destroyed. The journal is now discarded, not
  replayed: a replay gives random values back different, and can rebuild the
  state that ran the worker out of memory. The call says the variables were
  discarded. A worker found dead between calls is handled the same way. Also
  fixed: the call right after a crash often failed with "Connection lost"
  (4 of 5 against SageMath 10.10), because the dead worker's exit had not been
  collected yet. A computation ended by stopping its session now says so
  instead of reporting a crash, and the journal saved by the stop is kept.
- **A stopped session read as alive for a moment.** When a computation outlasted
  `SAGEMATH_MCP_SHUTDOWN_GRACE`, `shutdown()` killed the worker but returned
  before asyncio had collected its exit. A call still holding the session then
  took the dead worker for alive and failed with "Connection lost" instead of
  starting a fresh one. Shutdown now waits for the killed worker. This was the
  cause of an intermittent failure of
  `test_stopping_a_running_session_keeps_the_journal_it_saved`, 2 of 8 runs
  against SageMath 10.10.
- **Idle culling killed long computations** (REVIEW_ACTIONS 105, low). A
  session counted as idle from the moment its last call *finished*, and the
  per-call `timeout` has no ceiling. So a computation given more than
  `SAGEMATH_MCP_IDLE_TTL` (900 s by default) was culled while it ran: shut
  down, killed after the grace period, its variables discarded. A session with
  a computation running is no longer idle. Measured against SageMath 10.10 with
  a 2 s TTL and a computation 4 s in: main culled the session, and the call
  reported "The session was shut down while this computation was running."
  Now the session survives, and an interrupt keeps its variables.
- **A lost variable came back with a different meaning** (REVIEW_ACTIONS 106,
  low). A timeout, a cancel, a crash or idle culling discards a session's
  variables. A later snippet that read one ran with the name's meaning in a
  fresh worker. Measured against SageMath 10.10, after a cancel:
  - a lost `w = 7` became the symbol `w`, so `w + 1` answered `w + 1`;
  - a lost `e = 5` became Euler's number, so `e * 2` answered `2*e`;
  - a lost matrix `M` became a symbol with no `det()`;
  - a lost `n` became Sage's numerical approximation function.

  Such a read is now refused with a `NameError` that names the variable and
  what discarded it, until the variable is assigned again. Idle culling drops
  the session, so the server keeps the record for the session that next opens
  the workspace. With persistence on, a variable the journal replay restores is
  not refused. A name that held only its own symbol, such as `a = var('a')`, is
  not recorded. Neither is anything `reset_sage_session` or
  `stop_sage_session` discards, because both are requested.
- **The Bump Version workflow could never have worked.** Since August,
  `scripts/bump_version.py` printed its re-lock status ("Updated uv.lock", or a
  warning) on stdout, which the workflow captures as the new version and writes
  to `$GITHUB_OUTPUT`. Its first run, for this release, failed with "Invalid
  format '0.10.0'". Every earlier release ran the script by hand, so nothing
  noticed. Status now goes to stderr, a test holds stdout to the version alone,
  and the workflow installs the uv pinned in `.tool-versions` for the re-lock
  instead of whatever uv the runner happens to carry.

## [0.9.7] - 2026-10-26

**The install-route release.** Every `uvx` launcher 0.9.6 published -- the MCP
registry entry, the Claude plugin, the Gemini extension, the README's install
buttons and the documented `claude`/`codex` commands -- named no Python, and so
did the desktop bundle. Where uv found no Python 3.12 it chose its newest, 3.15,
where a passagemath dependency has no wheel and must be compiled, and on a
machine without a C compiler the install failed. Every launcher now asks for
Python 3.12, the version the passagemath lane tests, and a new CI job runs the
registry launcher on a machine with no Python and no compiler (see Fixed). Both
published images also lose the last known-vulnerable packages the scan of 0.9.6
found: filelock in the monolithic image is raised to 4.2.1, and the passagemath
image ships without pip (see Security). CI adds Python 3.14 and pins uv. No
change to the tool surface, the client contract or the security policy's
verdicts.

- **Dependencies refreshed**: the passagemath image's `python:3.12-slim-bookworm`
  base moves to its current digest (#251), and the workflows move to CodeQL
  4.39.1, `gh-action-pypi-publish` 1.14.3, `setup-uv` 10.3.2,
  `claude-code-action` 1.0.259 and `setup-python` 7.1.0 (#252-#256); each pin
  was checked against its release tag, and the image digest against the tag's
  current index.

### Security

- **filelock 4.2.1 in the monolithic image.** Scanning the published 0.9.6
  image found the Sage base's filelock 3.25.2 under three advisories published
  2026-10-23/24 (GHSA-v4x8-3wr5-3wq8, high; two low, Windows-only), which
  cover 3.20.4 up to 4.2.1. `uv.lock` already had 4.2.1, but the base image's
  own copy was not re-scanned before 0.9.6 shipped. Not reachable -- neither
  the server nor `sage.all` imports it; only virtualenv, tox and
  python-discovery use it -- and now a floor in `sage-security-floors.txt`.
- **No pip in the passagemath image.** The same scan of the published 0.9.6
  passagemath image found pip 25.0.1 twice -- seeded into the venv by
  `python -m venv`, and in the base image's own Python -- with a dozen
  advisories between them. Nothing installs at runtime, so both copies are now
  removed rather than upgraded outside the hash-locked set.

### Added

- **Python 3.14 in CI.** `test (3.14)` runs the unit suite with the 100%
  coverage gate. conda-forge builds `sage` for 3.14 and resolves to it, and its
  0.9.6 package was checked end to end there, so 3.14 was already in use
  without a test. Not required yet; the 3.14 classifier is added. The
  `[passagemath]` extra stays tested on 3.12 only: its dependency
  `memory-allocator` 0.1.4 has no wheel past cp312, so on 3.13 and later it
  needs a C compiler.

### Changed

- **CI pins uv.** Every `setup-uv` step reads the version from `.tool-versions`
  (0.13.5) instead of installing the latest. `uv export` worded one marker in
  `requirements-passagemath.txt` differently in 0.13.1 and 0.13.5, so a new uv
  release could turn main red with no change here. A test fails on a step that
  does not read the pin.

### Fixed

- **Every `uvx` launcher failed on a machine with no Python of its own.** The
  registry entry, the Claude plugin, the Gemini extension, the README's install
  buttons and the documented `claude`/`codex` commands named no Python, so uv
  picked its own newest -- 3.15 at the time -- and ignored passagemath's
  `requires-python < 3.15`. `memory-allocator` 0.1.4, a passagemath dependency,
  has no wheel past cp312, so uv tried to compile it and failed without a C
  compiler. Measured on 0.9.6 in a container with neither: the published
  launcher failed; with `--python 3.12` it installed 191 wheels and served
  requests. Every launcher now passes `--python 3.12`, the Python the
  `passagemath` lane tests, and the desktop bundle caps `requires-python` at
  3.12 because its host runs `uv run`, not `uvx`. `tests/test_install_routes.py`
  ties each launcher, including the encoded install buttons, to the lane's
  version, and a new CI job, `clean install`, runs `server.json`'s launcher in a
  container with no Python and no compiler and exercises the server over MCP.
  It is required on `main` since 2026-10-26, after 16 consecutive green runs,
  so branch protection now requires nine checks. Users with a Python 3.12 that
  uv found first were not affected.

## [0.9.6] - 2026-10-24

**The security and passagemath release.** Every package with an open advisory
in what this project ships is raised to a fixed version: Pillow 13.0.0 and
certifi 2026.10.19 in both images and the passagemath runtime, and the
vulnerable packages the Sage base image bundles in the monolithic image, which
the new `sage-security-floors.txt` raises (see Security; none had a path from
the server). `pip install "sagemath-mcp[passagemath]"` is now the recommended
install, after two consecutive passagemath releases passed the cold-install gate
on first try, and it pins passagemath 10.8.13 (Maxima 5.50, FLINT 3.6, HiGHS).
The `passagemath` CI check is required on `main`, so that route cannot regress
unnoticed; the container image stays the route for isolation. No change to the
tool surface or client contract, and the security policy's verdicts are
unchanged (the passagemath allowlist and star-exports are byte-identical to
0.9.5's). The GitHub MCP Registry has listed the server since 2026-10-16.

### Security

- **Pillow 13.0.0 and certifi 2026.10.19 in both images and the passagemath
  runtime.** Pillow 12.x has 28 advisories published 2026-10-20/21 (3
  critical, 16 high: heap overflows in the TIFF and JPEG code, a Ghostscript
  argument injection), all fixed in 13.0.0; certifi before 2026.10.19 trusts
  emSign roots whose intermediate CA keys were compromised
  (GHSA-6q48-6c7w-9gw2, critical). Exposure here was low -- caller code cannot
  reach `PIL` or `matplotlib`, the plot tools only write PNG and SVG, and the
  server makes no outbound TLS connections -- but both shipped in the images.
  `uv.lock` and `requirements-passagemath.txt` move to the fixed versions. The
  monolithic image needed more: it runs on Sage's own environment, which ships
  Pillow 12.1.1 and certifi 2026.02.25 regardless of the lock, so the new
  `sage-security-floors.txt` raises them there, and `make sage-deps` installs
  the same floors so the integration suite runs on what the image ships.
  Installs pinned to 0.9.5 keep a cached environment with the old versions;
  0.9.6 moves every pin, which gives them a fresh one.
- **No known-vulnerable package left in the monolithic image.** Scanning the
  image as built found 11 more packages from the Sage base with open
  advisories: Sage's Jupyter notebook stack (jupyter-server, jupyterlab,
  notebook, nbconvert, mistune, soupsieve, tornado; 100 advisories, up to
  critical), `urllib3` (10) and the build tooling left in the image
  (setuptools, virtualenv, pytest; 20). None is on the server's path -- no
  Jupyter or Tornado server is started, caller code cannot import them, and
  the server makes no outbound HTTP -- so these are raised for a clean image,
  not for a reachable flaw. They are floors in the same file.
- **fastmcp 4.1.2, filelock 4.2.1 and setuptools 84.1.0 in the lock**, for
  advisories published 2026-10-23/24 (Dependabot #240-#243, folded in here).
  Neither fastmcp advisory reaches this server: GHSA-7xgj-8392-5q4r needs
  component-level authorization combined with server transforms, and the
  server uses only a server-level bearer-token check and no transforms;
  GHSA-vqqp-x5qm-5qp4 is in FastMCP's client OAuth helpers, which the server
  does not use. The monolithic image already resolved fastmcp 4.1.3; the lock
  is what the passagemath image installs. filelock is dev-only (pip-audit);
  setuptools comes in under passagemath through `dot2tex`.
- **gitpython 3.2.1** (GHSA-83vg-56qc-22m7, high: code execution through a
  crafted submodule while cloning). Dev-only -- it arrives through
  `cosmic-ray`, the mutation-testing tool, and is in neither image nor any
  install of the server. With it, no package in `uv.lock` has an open advisory.

### Added

- **The Claude plugin ships its own `LICENSE` and `SECURITY.md`.** A plugin is
  installed as its own directory, without the repository around it, so the MIT
  notice and the private reporting channels now travel with it. The `LICENSE`
  is a byte-for-byte copy, and the plugin's policy points to the full one; a
  test fails if either drifts from the root. HOL's `plugin-scanner` had flagged
  both as missing (two low findings); its score for the repository is now 94.

### Changed

- **The `passagemath` CI check is required on `main`** (2026-10-16), next to the
  seven that already were. It cold-installs the pinned passagemath and runs the
  whole suite plus the corpus sweep; now that the `[passagemath]` extra is the
  recommended install, a change that breaks it cannot merge.
- **passagemath pin moved to 10.8.13** (2026-10-11), the gated bump. It brings
  Maxima 5.50, FLINT 3.6 and the HiGHS mixed-integer backend, which
  `passagemath-standard` now installs and Sage picks by default, so a MILP
  answer can differ from GLPK's in its last floating-point digits.
  Smoke-verified on integrate/solve/limit/desolve/maxima/gap/MILP; the
  passagemath allowlist and star-exports are byte-identical; corpus acceptance
  is 98.9730% of 433,687 examples. It is the second consecutive passagemath
  release to pass the cold-install gate on first try, the bar
  `docs/passagemath_evaluation.md` set before recommending it as an install path.
- **The `[passagemath]` extra is the recommended install.** Two consecutive
  passagemath releases (10.8.12, 10.8.13) passed the cold-install gate on first
  try, the bar `docs/passagemath_evaluation.md` set. The README, INSTALLATION.md,
  USAGE.md and SUPPORT.md now lead with `pip install "sagemath-mcp[passagemath]"`
  (or `uvx`), the route every client install already took; the container image
  stays the route for isolation, and each says so where the pip route is offered.
- **Dependencies refreshed**: `pydantic` 2.14.0 → 2.14.1 (with `pydantic-core`
  2.50.1; validation fixes and fewer allocations, no API change) and
  `hypothesis` 6.168.5 → 6.169.4 for the tests (#238). The workflows move to
  CodeQL 4.39.0, `setup-uv` 10.3.0, `sbom-action` 0.24.3 and Scorecard 2.5.0
  (#233-#237); each pin was checked against its release tag.

### Fixed

- **USAGE.md's prerequisites no longer send readers to a separate Sage
  container.** They said to run `sagemath/sagemath:10.10` beside the server,
  which a server on the host cannot reach -- the same advice #226 removed from
  INSTALLATION.md and the README. They now name the routes that work, and its
  checkout install includes the passagemath runtime.

## [0.9.5] - 2026-10-13

**The distribution release.** Installing from the official MCP registry now
gives a working server: the entry used to install the package without Sage, so
every evaluation failed. The registry also lists the signed container image,
and the image carries the label that proves it belongs to this server. The
release also adds a Claude Code plugin with this repository as its marketplace,
a privacy policy and an icon, which plugin directories ask for, and Install in
VS Code / Cursor buttons. No change to the tool surface or client contract, and
every security-policy verdict is unchanged (the doctest corpus fingerprint is
identical to 0.9.4's).

### Added

- **A Claude Code plugin, and this repository as its marketplace.**
  `/plugin install sagemath-mcp --marketplace XBP-Europe/sagemath-mcp` installs
  `packaging/claude-plugin/`, which launches the server through `uvx`, pinned to
  the release the plugin version names (the bump script moves both). The Claude
  directory no longer accepts local servers as `.mcpb` bundles, only inside a
  plugin, so this is also the shape a directory submission takes.
- **Install in VS Code and Install in Cursor buttons** in the README.
- **`PRIVACY.md`**: the server sends nothing anywhere; what it keeps (session
  state in memory, journals only when enabled, logs) and where. Directory
  submissions ask for one.
- **An icon** (`docs/assets/icon.png`), also shipped in the `.mcpb` bundle.
- **The image carries `io.modelcontextprotocol.server.name`**, the label the
  official registry checks before listing an image as this server's.

### Changed

- **The outcome benchmark was re-run on SageMath 10.10, at a tenth of the
  tokens.** `haiku` scored 19/24 by reasoning alone and 24/24 with Sage (+5;
  the 2026-09-07 run on 10.9 read 17 and 24). Two new workflow options make
  that cheap: `cohortBy: 'arm'` gives each arm one solver over the whole set,
  and `score: 'none'` skips the judge agents in favour of
  `benchmarks/score_answers.py`, which applies the judge prompt's rules in Sage
  deterministically -- 2 agents instead of 20, about 80k subagent tokens
  instead of 790k. The scorer reproduces the Sonnet judge's verdict on all 48
  answers of the earlier run. The stats page counts Sage calls from the
  transcript, not from the agent's own report, which claimed 24 for 2.
- The `-passagemath` image is built on a refreshed `python:3.12-slim-bookworm`
  base (#218).

### Fixed

- **Installing from the official MCP registry gave a server with no Sage.** The
  registry entry listed plain `sagemath-mcp` from PyPI, so a client or gallery
  that builds its install command from the registry entry started a server
  whose every evaluation failed with "Unable to locate Sage executable". The
  PyPI package now carries a `uvx --from=sagemath-mcp[passagemath]==<version>`
  hint, and the entry lists the GHCR image as a second package, run with
  `--transport=stdio` (checked end to end against the 0.9.4 image: 40 tools, a
  correct evaluation). The release publishes the entry only after the image
  exists, and pins the version, the `--from` extra and the image tag together.
- USAGE.md and INSTALLATION.md still pinned 0.8.2 in their install examples,
  and DISTRIBUTION.md's `docker pull` line did too. The bump script now moves
  the pins in all three with the version, and `test_version_consistency` fails
  if one is left behind.
- **SECURITY.md named a maintainer address that never received mail**, as the
  only private way to report a vulnerability. Reports now go through GitHub's
  private vulnerability reporting (enabled on the repository, and linked from
  the issue chooser), with 5gxma24v1@mozmail.com as the email alternative; the
  Code of Conduct, CONTRIBUTING and SUPPORT name the same address.

## [0.9.4] - 2026-10-10

**The conda-forge release.** 0.9.3 reached conda-forge but could not start a
worker on conda-forge's own `sage`; this release can, and documents the conda
install. It also type-checks the package with mypy, adds Ruff's Bandit rules
to lint, and refreshes the dependency lock. No change to the tool surface or
client contract, and every security-policy verdict is unchanged (the doctest
corpus fingerprint is identical to 0.9.3's).

### Added

- **The package is on conda-forge.** conda-forge/staged-recipes#34875 merged on
  2026-10-09, conda-forge created
  [`sagemath-mcp-feedstock`](https://github.com/conda-forge/sagemath-mcp-feedstock),
  and 0.9.3 is published as a `noarch` package. The README, USAGE.md and
  DISTRIBUTION.md carry the conda install line -- `"sagemath-mcp>=0.9.4"`, the
  first release that runs on conda-forge's `sage` (see Fixed), so the solver
  refuses rather than installing 0.9.3 -- the README a `conda-forge` badge
  tied by a test to the recipe's package name, and `packaging/conda/README.md`
  now says how the feedstock is kept in step. Closes #101.
- **The package is type-checked.** It has shipped `py.typed` (and a "Typed"
  badge) without anything checking the annotations; `make typecheck` now runs
  mypy over `src/sagemath_mcp` and CI's lint job fails on an error, and a badge
  test ties the claim to that step. The 88 first-run errors are fixed rather
  than ignored: the session mixins declare what `SageSession` provides,
  `require_context` returns the context it checked, `SageSettings.from_env`
  reads typed defaults, and optional values are narrowed before reaching
  `encode_literal`. No behaviour changes.
- **Ruff's Bandit rules (`S`) guard the shipped package.** Scoped to `src/`;
  every remaining finding is a line-level `noqa` with its reason -- the worker's
  `exec`/`eval` are the sandbox's execution point, the asserts only narrow types.

### Changed

- **Dependency lock refreshed** (`uv lock --upgrade`): fastmcp 4.1.0,
  pydantic 2.14.0 (pydantic-core 2.50.0), ruff 0.17.0, cyclopts 5.2.0 and ~15
  other patch updates; `requirements-passagemath.txt` re-exported to match.
  `pip-audit` clean; the unit suite, the cache-isolation tests and lint pass
  unchanged.

### Removed

- **`models.EvaluateRequest`**, a Pydantic model nothing used.

### Fixed

- **The server works with conda-forge's `sage`.** A Sage installed as a Python
  package (conda-forge's 10.9, any meson-built `sagelib`) ships `sage` as a
  console script for `sage.cli`, which has no `-python` flag, so the worker
  launch `sage -python -m sagemath_mcp._sage_worker` exited with "unrecognized
  arguments" and every Sage-backed tool failed with "Sage worker terminated
  unexpectedly". When `sage` is that console script, the worker now starts on
  the interpreter the script names, where Sage is importable; the shell
  launchers (the Docker image, passagemath) keep `sage -python`. And when
  `sage` is not on `PATH` -- an MCP client starting the server by absolute path
  without activating its environment -- the `sage` beside the server's own
  interpreter is used, so a conda or venv install needs no
  `SAGEMATH_MCP_SAGE_BINARY`. Verified on
  conda-forge SageMath 10.9 / Python 3.14: the tools return correct results and
  the sandbox refuses imports, `eval`, dunder access, `sage_eval`, `open` and
  `os` reached through `sage`.

## [0.9.3] - 2026-10-05

**A maintenance release.** Moves the base runtime to SageMath 10.10 (GA) with
its security artifacts regenerated and reviewed, the passagemath pin to the
fixed 10.8.12, and a full dependency-lock refresh. No change to the tool
surface or client contract; no client-side change is needed.

### Changed

- **Base image moved to SageMath 10.10** (now GA, released 2026-09-28). The
  monolithic security artifacts are regenerated from it: the baked denylist
  gained the SnapPy interface names 10.10 adds, and the caller allowlist gained
  seven new mathematical names (Anderson motives, a Montgomery elliptic-curve
  constructor, the plactic/hypoplactic monoids and quasi-ribbon tableaux), each
  reviewed as ordinary mathematics. The star-exports are unchanged. Doctest-corpus
  acceptance is 98.8797% of 438,124 examples (4,259 in-scope refusals). The
  `sage` user is still UID 1001.

- **passagemath pin moved to 10.8.12** (2026-09-24), the gated bump: the Maxima
  library interface and the GAP wheel that 10.8.10/10.8.11 lacked now work,
  smoke-verified on integrate/solve/limit/desolve/maxima/gap before the bump.
  The passagemath security artifacts are unchanged (same mathematical surface);
  its corpus acceptance is 98.9725% of 433,281 examples.
- **Dependency lock refreshed** (`uv lock --upgrade`): cryptography 50.0.2,
  cyclopts 5.1.1, sqlalchemy 2.1.3 and ~20 other transitive updates across the
  fastmcp/MCP/HTTP stack. `pip-audit` clean; no runtime behaviour change.

## [0.9.2] - 2026-09-28

**A security patch for 0.9.1 and every earlier release.** Two critical
sandbox escapes let caller code run arbitrary commands as the worker user
through `evaluate_sage` and the specialized tools (REVIEW_ACTIONS 101, 102).
Upgrade from any earlier version; no client-side change is needed.

### Changed

- **The internals are restructured; nothing a client sees changed.** A
  behaviour-identical refactor (REFACTOR_PLAN.md): `codegen.py` became
  `gates.py`, `numeric.py`, `transport.py` and `prelude.py`; `security.py`
  split into the validator plus `policy.py`, `refusals.py` and `imports.py`,
  and `validate_module` is now a context and 13 node rules registered by AST
  type; `session.py` split into `session.py`, `manager.py`, `journal.py`,
  `channel.py` and `errors.py`; the worker's scrub catalog is
  `scrub_catalog.py`; the `verify_claim` ladder is a Sage source file under
  `sage_code/`; the tool tests live in `tests/tools/`. Proven unchanged by the
  tool inventory snapshot, a new byte-for-byte snapshot of the code every tool
  sends to Sage (139 cases), and a new SHA-256 fingerprint over the validator's
  verdict and message on all 432,878 doctest-corpus examples, identical from the
  first step to the last. Code importing internal modules needs the new paths;
  helpers used across modules lost their leading underscore
  (`_encode_literal` is `encode_literal`, and so on).

### Documentation

- **The verification recipe is restated against the published 0.9.1.** cosign
  v3.1.3 verifies both images (3 entries for the primary, 2 for
  `-passagemath`). SLSA provenance, the image SBOM, the wheel attestation and
  DISTRIBUTION.md's exact-identity recipe all verify.

### Added

- **A Zenodo DOI.** Zenodo archived v0.9.0, so the project is citable:
  concept DOI [10.5281/zenodo.22939422](https://doi.org/10.5281/zenodo.22939422),
  which always resolves to the newest release. It is recorded in
  `CITATION.cff`, the README badge, SUPPORT.md and CONTRIBUTING.md by
  `scripts/set_zenodo_doi.py`. Closes #92.

### Fixed

- **The baked denylist no longer carries a name its rule stopped deriving**
  (REVIEW_ACTIONS 100). `interfaces` -- in SageMath 10.9 an inert list of
  program names -- stayed on the list after the derivation was narrowed on
  2026-09-07, because the drift test checked one direction only. It now checks
  both on monolithic Sage. Nothing a caller sees changes: the name stays
  unavailable, blocked deliberately as the `sage.interfaces` package segment.
- **Two critical sandbox escapes closed** (REVIEW_ACTIONS 101, 102), both
  present since 0.8.4 and found by a security review. `sage_globals()` returned
  the live `sage.all` namespace, whose dict subscript keys the AST rules never
  inspected, reaching `sage_eval` and the real builtins; and the allowlisted
  `desolvers` module re-exported the live Maxima interface as `.maxima`, which
  shells out. Both were reachable through `evaluate_sage` and every specialized
  tool. Both names are now stripped; a new rule refuses `d['__dunder__']`
  subscripts; and a new integration check fails if any offered module
  re-exports an interface. Upgrade from 0.9.1 or earlier.

- **`scripts/set_zenodo_doi.py` was not idempotent on CONTRIBUTING.md.** Its
  replacement pattern also matched the line after the note, so a second run
  (to correct a DOI, say) deleted the blank line and merged the note into the
  next paragraph. The first run was correct; `--check` flagged the second.
  `test_recording_a_doi_twice_changes_nothing` now runs all four updaters
  twice.

## [0.9.1] - 2026-09-24

**A security patch for 0.9.0.** 0.9.0 introduced workspace minting for
clients on the 2026-07-28 protocol, and minted under a scope the client could
choose. Upgrading needs no change on the client side.

### Security

- **Minting a workspace on the 2026-07-28 era no longer takes its scope from
  the client** (REVIEW_ACTIONS 99, low). On that era over HTTP, fastmcp falls
  back to the raw `mcp-session-id` request header for `Context.session_id`,
  and `start_sage_session` minted under it. A client that knew another
  client's session id could mint a token into that client's workspace and
  keep it after the victim's session ended, when the id itself gets a 404.
  Minting now uses a scope the server generates. It shipped in 0.9.0 and was
  found by a review of the identity code that release introduced. Verified
  against real fastmcp 4.0.8 over HTTP.

### Documentation

- **The verification recipe is restated against the published 0.9.0**, and
  now says to use cosign v3. cosign v2 reports `no signatures found` for these
  images by default, because the release signs in the newer Sigstore bundle
  format, and that output reads exactly like an unsigned image. Checked on
  2026-09-24: v2.6.1 fails, v3.1.3 verifies both images (3 entries for the
  primary, 2 for `-passagemath`, as documented). SLSA provenance, the image
  SBOM and the wheel attestation verify with `gh`.

## [0.9.0] - 2026-09-24

**fastmcp 4, and a server that no longer needs the transport to remember who
you are.**

This release moves to fastmcp 4 and the MCP SDK 2. The `<4` cap has held since
2026-09-16 because fastmcp 4 issues a fresh session id on every call, so a
stateful server silently lost a client's variables between calls. That turned
out to be the 2026-07-28 protocol working as designed rather than a bug to
wait out, so the server stopped depending on the id instead.

### Upgrading

- **stdio (Claude Desktop, Claude Code and other local hosts): nothing to do.**
  The server process is the client's identity, so variables persist whatever
  protocol version the client speaks.
- **HTTP, handshake protocol: nothing to do.** Workspaces are still scoped to
  the transport session.
- **HTTP, 2026-07-28 protocol: address workspaces by token.** That protocol
  gives the server no identity that lasts between calls, so a call that names
  a workspace (including the implicit `default`) is refused with a message
  saying so, rather than silently getting an empty session. Call
  `start_sage_session` and pass the returned `workspace_token` as `session`.
- **Log notifications are gone.** Every one repeated a result or error the
  caller already receives; progress notifications are unchanged.
- **Depending on the package:** it now requires `fastmcp>=4.0.8,<5`, which
  brings `mcp` 2.x.

### Changed

- **The server no longer sends MCP log notifications.** The 2026-07-28
  protocol deprecates the logging capability (SEP-2577). On that era a log
  message is delivered only if the client opts in per request, and fastmcp 4
  warned on every call that sent one. None of the twelve messages carried
  anything new: each repeated a tool's result or error ("Started Sage session
  'x'", "SageMath error: …") that the caller already receives. They are
  removed, and progress notifications, which are not deprecated, stay. Server
  operators keep the Python logs, which already recorded the same events. The
  test `FakeContext` no longer has logging methods, so a tool that starts
  logging again fails the suite instead of passing quietly.
- **fastmcp 4: the `<4` cap is lifted, to `fastmcp>=4.0.8,<5`** (with
  `mcp` 2.2). The cap was there because 4.x issues a fresh session id per
  call. The server no longer depends on that id (see *Fixed*), so the upgrade
  is safe. **What a client sees:** over stdio, nothing changes. Over HTTP, a
  client on the handshake era sees nothing new either. A client on the
  2026-07-28 era over HTTP must start a workspace and pass its
  `workspace_token`, and a call by name gets a refusal that says so.
  `tests/test_cache_isolation.py` now runs every test on both eras, with a
  new direct confidentiality test and one that pins fastmcp's in-memory client
  to each era. The CI smoke script had two mcp 2 field renames that would have
  failed it (`serverInfo`, `isError`), and they are fixed. The conda recipe
  follows, but it cannot build a new version until conda-forge carries 4.0.8
  (it had 4.0.7 on 2026-09-24). Dependabot still ignores fastmcp *major*
  bumps, now so that 5.x is adopted by hand.
- **Dependencies refreshed**: `hypothesis` 6.168.0 → 6.168.1 and
  `nest-asyncio2` 1.7.2 → 1.7.3, the only two upgrades available. The
  `fastmcp` cap was re-tested rather than assumed: 4.0.5 is still the newest
  release and still issues a fresh `Context.session_id` per tool call, so the
  cap holds and the ignore rules kept it held through a blanket
  `uv lock --upgrade`.

### Documentation

- **A JOSS paper skeleton** in `paper/` (`paper.md`, `paper.bib`), with every
  section JOSS now requires, including State of the field, Software design,
  Research impact and AI usage disclosure. Figures are read from the committed
  benchmark and corpus artifacts. A `Paper draft` workflow builds it to PDF
  with the Open Journals toolchain when `paper/` changes. It is not ready to
  submit. JOSS requires evidence that others use the software in research,
  which does not exist yet, and it also needs the Zenodo DOI and the author's
  ORCID. `TODO.md` records all three.
- **`ROADMAP.md` quoted 370,323 accepted corpus examples**; the 2026-09-21
  sweep artifact says 370,275, and its totals add up. The percentage and
  refusal count were right, which is why no test caught it: only those two are
  checked.
- **`TODO.md` and `ROADMAP.md` pruned to open work.** `TODO.md` said
  completed items were not kept, then carried 600 lines of ticked boxes,
  release narratives and decided-against ideas; it now holds the five open
  items. `ROADMAP.md` drops the 2026-08-13 competitive snapshot, the adopted
  and shipped survey items, and the "not planned" and niche-domain lists,
  keeping the current state, what is open, the corpus figures and the design
  notes. Shipped work is already in this file or in `REVIEW_ACTIONS.md`, and
  the decisions not to do things stay in git history. `REVIEW_ACTIONS.md` is
  left whole: it is the security record the code and tests cite.
- **`SUPPORT.md` now states what this project does not have.** The OpenSSF
  Scorecard reports `Code-Review 0/10`, and that is accurate rather than a
  scoring artefact: one account opens and merges everything, including every
  security fix. `main` requires seven status checks but no approving review,
  and administrator enforcement is off. The note says so, says what the strict
  automated gates do and do not buy, and cites the case where it already cost
  something -- the v0.8.4 release failed twice on a guard written and merged
  unreviewed, which CI could not catch because the fault was in the release
  workflow itself. `tests/test_support_claims.py` fails if the disclosure is
  deleted while nothing changed, or if it overstates the protection.


### Added

- **One command to record the Zenodo DOI.** Issue #92 has been blocked on the
  GitHub-Zenodo integration; it is now enabled, and Zenodo will mint a concept
  DOI from the next published release (it does not archive retroactively, so
  0.8.4 is not covered). `scripts/set_zenodo_doi.py` writes the number into
  `CITATION.cff`, the README badge, `SUPPORT.md` and `CONTRIBUTING.md` in one
  go, and `tests/test_zenodo_doi.py` fails if the four ever disagree -- four
  hand-maintained copies of a number is the shape that drifted in
  REVIEW_ACTIONS 94 and 97. The tests are meaningful before the DOI exists
  too: they refuse a placeholder, because a placeholder renders as a real
  badge and resolves to someone else's record.


### Fixed

- **The release smoke tests now check both protocol eras.** The first 0.9.0
  dry run failed on all three images: the smoke test addressed its workspace
  by name through fastmcp's default client, which speaks the 2026-07-28
  protocol and is now correctly refused there. The test now checks the
  handshake era by name and the 2026-07-28 era by workspace token. Caught by
  the dry run, before a tag existed.
- **A client's variables no longer depend on the transport's session id.**
  fastmcp 4 answers `Context.session_id` with a new UUID on every call. This
  comes from the 2026-07-28 MCP protocol, where every request is its own
  connection, so every stateful tool landed each call in a fresh, empty
  session. That is what the `fastmcp<4` cap has been guarding against. Every
  stateful tool now resolves its caller through `runtime.client_scope`:
  - on **stdio**, where one process serves one client, the process is the
    identity, minted per process so two servers never share a journal;
  - a **workspace token** resolves on its own, as before;
  - on the **2026-07-28 era over HTTP**, a call addressed by name is refused
    with a pointer to `start_sage_session`, instead of silently getting a new
    session.

  Verified against real fastmcp 4.0.8 over stdio (variables persist in both
  `auto` and `legacy` client modes) and streamable-HTTP (named calls refused
  on the new era, tokens work, legacy unchanged). This is what let the cap
  lift (below).
- **The v0.8.4 release failed on a guard added in 0.8.4 itself.**
  `docker-passagemath-manifest` assembles an index from already-pushed images
  and has never checked the repository out; the tag guard from REVIEW_ACTIONS
  88 called `scripts/check_image_tags.py` into an empty working directory, so
  the job exited 2 and `publish`, `github-release` and `mcp-registry` were
  skipped behind it. The images reached GHCR and PyPI never received 0.8.4.
  The job now checks out, and a test fails when any job runs a repository
  command without one. The dry-run dispatch exists to catch exactly this and
  was not run -- running it then found a *second* bug in the same step, which
  the first had been hiding: `--suffix "$SUFFIX"` passes `-passagemath`, and
  argparse reads a leading dash as an option name. Both are fixed, both have
  tests. See REVIEW_ACTIONS 98.


## [0.8.4] - 2026-09-22

**A security release, and the first one found mostly by machine.**

0.8.3 closed a sandbox escape that a review found. This one closes five things
a *fuzzer* found, in surfaces nothing had generated input for: the AST policy,
the codegen gates, the worker's protocol, the session keys and the monitoring
metrics. Two of them a caller could trigger by accident -- `del Integer` made
`2 + 2` fail for the rest of a session, and a malformed protocol frame killed
the worker outright, taking every variable with it.

The security fix proper is `del`: it was counted as *binding* a name, and
`_bound_names` walks unreachable code, so `if False: del eval` bought the
allowlist exemption for thirteen names. None reached execution -- the
namespace scrub and the restricted builtins held -- which is the layering
`SECURITY.md` describes working as described. The first lock is supposed to
hold too.

Two changes make the policy stricter in exchange for being honest about what
it enumerates. `latex` is callable and no longer reachable into: four of its
thirteen attributes run a LaTeX toolchain, refusing those four by name was the
shape item 79 had to abandon, and deny-by-default costs 48 corpus examples
against the 1,408 calls it keeps. The monitoring redaction became an allowlist
for the same reason.

One change goes the other way. `sage.<module>.<name>` is accepted where the
module is already a permitted star export -- the same object by a longer
name -- which recovered 284 corpus examples. Acceptance lands at **98.8908%**
against an enforced floor of 98.50%.

The rest is infrastructure that should have existed already: continuous
fuzzing of five surfaces, a documented and tested way to verify a release, a
coherent dependency pipeline, and tests that derive the numbers this project
quotes about itself rather than trusting the prose. Three of those numbers
were wrong when checked.

### Security

- **`del` counted as binding a name, which bought the allowlist exemption.**
  `_bound_names` treated `ast.Del` as creating a name, and it walks
  unreachable code, so `if False: del eval` followed by `eval("1")`
  validated -- item 37's trap, closed for the `sage` root and left open for
  every other name. Thirteen names were reachable this way, including `os`,
  `sys`, `subprocess` and `pickle`. **None of them executed:** the namespace
  scrub and the restricted builtins are the second lock and both held, which
  is the layering `SECURITY.md` describes. The first lock is supposed to hold
  too. Found by a new generative fuzz campaign over `validate_code`, not by
  review. See REVIEW_ACTIONS 90.

### Added

- **A structural guard for helpers, not just tools.** The test that keeps
  caller strings out of generated code walked only `@tool`-decorated
  functions, so a tool handing a string to a helper that interpolates it was
  invisible -- and generated code runs under `trusted_policy()`. Four helpers
  interpolate a parameter and all four are safe (three are prompts producing
  text; `_savefig_snippet` takes a dict lookup behind a `Literal`), but a
  fifth would have been found the hard way. Also fuzzes the two codegen gates
  that had not been: `_validated_identifier` and `_encode_literal`.

- **Fuzzing for the codegen gates and the worker protocol**, the two security
  surfaces the first campaign did not reach. The codegen gates are the
  higher-consequence one -- generated templates run under `trusted_policy()`,
  which permits `sage_eval` -- and two of the three return text interpolated
  **verbatim** into generated code, so the harness checks structure: no
  newline, no added statement, no call the fragment did not itself bring.
  150,000 fragments, clean. The import rewriter gained thirteen import shapes
  in the existing campaign (214,844 programs, clean) plus property tests that
  a star expands to exactly the screened names. All three harnesses run in CI
  on changes to `security.py`, `codegen.py` or `_sage_worker.py`, and a test
  fails if a harness exists that CI never runs.

- **Continuous fuzzing of the AST policy.** `fuzz/fuzz_validate.py` asserts
  that `validate_code` never raises anything but `SecurityViolation` and never
  accepts a denied name in a read position, checked against the **parsed
  tree** rather than the source text -- the first campaign to skip that
  reported `f'{{name}}'` as a bypass, which is a literal brace with no name in
  it. It runs on the Python the package requires -- 50,000 programs per pull
  request touching the policy, two million weekly. ClusterFuzzLite was wired
  up first and removed the same day: its base image ships Python 3.11, and
  PEP 701 rewrote f-string parsing in 3.12, so a coverage-guided run there
  would face a different parser for the very construct that produced this
  campaign's one false positive. `tests/test_security_property.py` now
  builds its contexts instead of listing seven of them, and
  `tests/test_fuzz_harness.py` checks the target's oracles fire on planted
  holes, because a fuzz target that cannot fail is worse than none.

- **A documented, tested way to check a release.** Three badges claimed cosign
  signing and SLSA provenance, and `SECURITY.md`'s threat model listed
  "verify signed release images" as a mitigation, but nothing said how --
  which matters more than usual here, because keyless verification fails
  outright without `--certificate-identity*`, and the pattern that makes that
  error go away fastest is `.*`, which passes for every identity Sigstore has
  ever issued. `SECURITY.md` gains *Verifying a release* with commands for the
  image signature and both provenance attestations, each run against the
  published v0.8.3 first, and the signing badges now link to it instead of to
  the workflow source. `tests/test_release_verification.py` applies the
  documented signer pattern to a real release identity and to four it must
  reject, so a loosened pattern fails review.

### Changed

- **The monitoring redaction is an allowlist, not a denylist.**
  `public_snapshot()` popped three named free-text fields and published the
  rest, so a field added to the metrics later would publish itself -- the
  enumeration shape items 79 and 92 had to abandon, guarding the leak that
  already happened twice (items 57, 58). A planted field came straight
  through it. It did not reach the wire, because pydantic ignores unknown
  keys, but that is a default rather than a decision and not the lock the
  docstring claimed. Only the listed aggregate fields are copied out now.
  See REVIEW_ACTIONS 95.

- **`latex` is callable but not reachable into.** It is not a function but an
  object with thirteen public attributes, four of which run a LaTeX
  toolchain -- `latex.has_file` ran `call("kpsewhich %s" % name, shell=True)`
  as the container user on 10.9. Those four were refused by name and the other
  nine accepted, which is the enumeration shape item 79 had to abandon for the
  `sage` tree: the list is only ever as good as the members someone thought
  of. Attribute access on `latex` is now deny-by-default. `latex(expr)` is
  untouched -- the corpus calls it 1,408 times -- and the change costs 48
  examples, all typesetting rather than mathematics (98.9037% → 98.8908%,
  floor 98.50%). **This reverses a prior deliberate relaxation:** the two
  methods `latex.extra_preamble()` and `latex.matrix_delimiters(...)` used to
  validate. See REVIEW_ACTIONS 92.

- **`sage.<module>.<name>` is accepted where the module is already a permitted
  star export.** Item 79 refused every attribute chain rooted at `sage` to
  close a sandbox escape, and that root refusal stays. What changes is a
  spelling: `from sage.rings.ideal import *` was already permitted -- the
  module passes the star-export screen as a whole -- and already binds
  `Katsura`, so `sage.rings.ideal.Katsura` names the same object by a longer
  path and grants nothing new. One table authorizes both forms, so they cannot
  drift apart. Thirteen modules were screened and admitted; `sage.env`,
  `sage.symbolic.constants` and `sage.manifolds.utilities` screened clean and
  were excluded by curation -- `sage.env` exports 75 filesystem paths, which is
  the clearest reminder yet that a clean screen is a floor and not the
  decision. Corpus acceptance 98.8340% → **98.9098%** (284 examples), floor
  98.50%.

### Fixed

- **`ROADMAP.md` said `REVIEW_ACTIONS.md` held 34 items, all closed.** It
  holds 93, numbered to 96, and two are open on purpose -- item 8 accepted,
  item 9 deferred. Wrong by nearly a factor of three and in the flattering
  direction: a reader takes "34, all closed" as finished work rather than a
  running ledger, and "all closed" turns two deliberate decisions into
  oversights. `tests/test_docs_counts.py` now derives the count from the file
  and checks the tool count, which appears in four documents at once. See
  REVIEW_ACTIONS 97.

- **Every Dependabot Python PR was red for the same structural reason.**
  `requirements-passagemath.txt` is a generated export of `uv.lock`, and the
  `pip` ecosystem scans `requirements*.txt` -- so Dependabot edited the
  derived file without touching the lock, contradicting it and failing the
  drift test every time (#141, #144, #150). The update was meaningless on its
  own terms, too: changing the export while the lock stands still makes the
  image install a set the lock does not describe. Python is now managed
  through the **`uv` ecosystem**, which updates `pyproject.toml` and
  `uv.lock`. A dependency bump has a documented second step,
  `make passagemath-lock`, and `CONTRIBUTING.md` says so.

  This fixes the incoherence but **not** the recurring red: the first PR
  after the switch still failed the drift test, because Dependabot
  regenerates the export without the project's flags (2,975 lines against
  the 2,802 a real export produces) and has no way to learn them. The
  remaining options are written up in REVIEW_ACTIONS 96.

- **One click for the second half of a dependency bump.** A
  `workflow_dispatch` workflow runs `make passagemath-lock` on a branch you
  name and pushes if the file changed, so clearing a Dependabot PR's drift
  failure no longer needs a local checkout. It is not a Dependabot event, so
  it runs with an ordinary token -- the alternatives all wanted a stored PAT
  or `pull_request_target`. It refuses to run against the default branch.
  Dependabot is also told not to write the file at all via `exclude-paths`,
  which is the documented option for this and which an earlier note in
  REVIEW_ACTIONS wrongly said did not exist. It may not take effect --
  dependabot-core#15102 reports the uv ecosystem ignoring it -- so the
  workflow is what holds. REVIEW_ACTIONS 96 records the five approaches other
  projects take and why each was not simply copied.

- **The bearer-token verifier raised where it should have refused.** A lone
  surrogate cannot be UTF-8 encoded, so `verify_token` raised
  `UnicodeEncodeError` -- a 500 from the one function whose job is answering
  yes or no. Not reachable over HTTP: header bytes decode as latin-1, and
  every byte sequence tried against a real server returned a clean 401
  (measured). It refuses now. See REVIEW_ACTIONS 94.

- **Two clients could have composed to one storage key.** Keys are
  `scope::name`, and the default workspace keys on the bare scope, so
  `key_for("A", "x")` and `key_for("A::x", "default")` both produced `A::x` --
  one client's named workspace and another's default, sharing a worker and its
  namespace. Not reachable: the scope is the MCP session id, fastmcp issues a
  hex UUID and refuses a client-supplied `Mcp-Session-Id` with 404 (measured).
  But that invariant belongs to a dependency and was asserted nowhere here,
  guarding the only thing the key scheme exists to do. The scope is now
  checked; every existing key shape and journal filename is unchanged. See
  REVIEW_ACTIONS 93.

- **The documentation said `latex` was blocked; it was offered.** `USAGE.md`
  listed it among names that "write, fetch or display" and `ROADMAP.md`
  promised callers "no `show`/`latex`/`html`". Checked name by name, ten of
  the eleven in that list were accurate and `latex` was the exception -- and
  the false claim had survived long enough to be cited as the reason for a
  curation decision in the previous release. Both documents now describe what
  the policy does, and a test fails if they drift back.

- **A star export handed back a call-only name.** The new rule exempted any
  name the caller had bound, on the shadowing principle that `latex = 1` makes
  the attributes yours. But a star export binds the *real* object, and
  `sage.schemes.toric.fano_variety` is on the curated list and re-exports
  `latex` -- so `from sage.schemes.toric.fano_variety import *` followed by
  `latex.engine` returned the genuine bound method. The exemption is now for
  names the caller **assigned**, which is what owning a value means.

- **A malformed protocol frame killed the session.** The worker's loop went
  straight to `message.get("type")`, so any well-formed JSON that is not an
  object -- `[]`, `"s"`, `3`, `null`, `true` -- raised an uncaught
  `AttributeError` and the loop died, discarding every variable in the
  session and leaving the parent a closed pipe with no reason.
  `{"type": "execute"}` with no `code` did the same through a `KeyError`.
  Frames come from `session.py`, so this was not reachable from a caller; it
  was one bug in that file away from a dead session with no diagnosis.
  Parsing is now a pure `_read_frame` that answers instead of raising. See
  REVIEW_ACTIONS 91.

- **`del Integer` broke arithmetic for the rest of the session.** Deleting a
  name the server provides was accepted, and the namespace persists between
  calls -- so after one `del Integer`, `2 + 2` failed with a `NameError`,
  because the Sage preparser rewrites every integer literal to `Integer(...)`.
  `del x` removed a predefined symbol. Deleting a provided name is now
  refused, with a message naming the assignment to use instead; deleting your
  own variables is unchanged. The asymmetry is deliberate: assignment shadows
  a name, deletion removes it. Costs 23 corpus examples, all doctests tidying
  up a local they had just assigned (98.9098% → 98.9037%, floor 98.50%).

- **A refusal that told callers to do the one thing they could not.** The
  module-reach rule said "name the function directly" for every chain, and the
  ceiling beside it recorded as settled fact that "every one of them has a
  direct spelling". Measured for the first time: of the 1,090 examples it
  refuses, **835 reach a leaf offered under no spelling at all** —
  `sage.rings.ideal.Katsura` is mathematics, and there was no `Katsura` to
  name. The message is now conditional: it names the spelling when one exists
  (`name the function directly: 'ZZ'`) and says plainly when none does. The
  one ceiling became three, counting three different things, so the false
  claim cannot re-form inside a number sized for something else. See
  REVIEW_ACTIONS 89.

- **Releases published only `vX.Y.Z` and `latest`.** `docker/metadata-action`
  ran on its defaults in both image jobs, so there was no `0.8.3` to pin a
  deployment to and no `0.8` to track for security patches -- while the chart's
  own comment tells operators to prefer a release tag over `latest`. Both jobs
  now ask for the semver tags, and `scripts/check_image_tags.py` fails the
  release between the metadata step and the push if any required tag is
  missing. The shortfall was invisible from the repository and only observable
  by pulling, and `type=semver` produces nothing on a branch, so the dry-run
  dispatch could not have caught it. v0.8.3's own tags were backfilled by hand
  and verify. See REVIEW_ACTIONS 88.

### Documentation

- **Ten of twenty-five settings were undocumented, four of them security
  toggles.** `SAGEMATH_MCP_SECURITY_NAME_ALLOWLIST` disables deny-by-default
  and `SAGEMATH_MCP_SECURITY_ALLOW_IMPORTS` re-enables imports, and neither
  appeared in any document -- switches an operator could only find by reading
  source. `SAGEMATH_MCP_PERSIST_SESSIONS` and `..._PERSIST_DIR`, which
  journal caller code to disk, were invisible too. `USAGE.md` now carries the
  full configuration reference, and `tests/test_docs_settings.py` fails when
  a setting is added without a row.

- **`USAGE.md` pointed at a `README.md` section that does not exist**, telling
  readers to find environment variables in a document that mentions none.

- **Corpus figures had drifted two releases.** The prose said 98.83% and
  98.92%; the sweep reads **98.8908%** and **98.9740%**, with 4,153 refusals
  rather than 4,366 and a suite of 1,375 tests rather than 1,320.
  `tests/test_docs_corpus_figures.py` now ties the prose to
  `doctest-corpus-stats.md` -- it caught a wrong number on its first run.

## [0.8.3] - 2026-09-20

**A security release. Upgrade if you run the server outside the container.**

An adversarial review of the whole codebase found eight issues; all eight are
fixed here. The one that matters: caller code could execute arbitrary Python
by walking the `sage` module tree, which defeated the deny-by-default policy
entirely. On the pip extra, the desktop bundle and the three client one-liners
that policy is the only boundary, so those installs had none.

Closing it cost 950 doctest-corpus examples — 99.09% to 98.83%, against an
enforced floor of 98.50% — and that trade is deliberate and declared. Every
refused example has a direct spelling, and the refusal message names it.

Two more were reachable without any credential: a second route to the same
module tree through Sage-only syntax, and no `Host`/`Origin` validation, which
let a web page drive a loopback-bound server through DNS rebinding.

A second, independent review of those eight fixes then found three fail-open
error paths **inside them** -- each falling back to the permissive behaviour
the fix had just removed. Those are fixed here too, and the release was held
for them.


### Security

- **Three fail-open error paths in this week's own security fixes.** A second,
  independent review of the eight fixes found that three of them fell back to
  the permissive behaviour when something went wrong:

  - The host/origin guard was **silently absent on the SSE transport**.
    FastMCP's legacy SSE app never reads `host_origin_protection`, so
    `--transport sse` shipped with no validation while the other two
    transports had it. The middleware is now constructed explicitly for that
    transport; a foreign `Host` on `/sse` gets 421 on shipped defaults.
  - A **lazy import that would not resolve reverted to the blind path** the
    fix existed to close: the resolution was wrapped in a suppress, so on
    failure the unresolved proxy was judged instead. It now fails the module.
    Regenerating both artifact sets produces a byte-identical file, so failing
    closed costs nothing.
  - A **reset that could not delete the persisted journal still reported
    success**, leaving the state to be replayed — the exact failure that fix
    had just removed, restored by its own error handler. It now raises and
    names the paths.

  When a security check cannot complete, the fallback must be refusal.
  `contextlib.suppress` around a security decision is the smell. See
  REVIEW_ACTIONS 87.

- **The Helm chart is hardened to match the Compose deployment.** Docker
  supplies several container controls implicitly and Kubernetes supplies none
  of them, so the chart was weaker than the documentation describing both: no
  seccomp profile, meaning pods ran **Unconfined** with the whole syscall table
  exposed to a process that executes model-written code; and the namespace's
  default ServiceAccount token projected into that container, which a
  read-only root filesystem does not stop anything reading.

  Both are now set. The chart also gains `auth.existingSecret` /
  `auth.secretKey`, so the bearer token comes from a Secret rather than a
  literal environment value that would land in the Deployment spec,
  `kubectl describe` and the release Secret — it was previously the only
  shipped deployment that puts the server on a network and had no supported way
  to set the token. Absent unless configured, since no authentication is the
  supported posture for a local run.

  The README credited both deployments with a fork ceiling; Kubernetes has no
  per-pod PID limit in the pod spec, so that sentence is corrected rather than
  a chart field invented. `tests/test_helm_chart.py` renders the chart and
  reads the result. See REVIEW_ACTIONS 86.


- **The star-export screen judged the proxy rather than the object.** It never
  resolved a `LazyImport`, which is not a `ModuleType` however module-like its
  target and proxies no `__module__` — so both of its value-based checks read
  one as harmless. `sage.graphs.generators.distance_regular` exports `codes` as
  a lazy import of a module, and it was baked into the curated star list: the
  screen handed a caller a module object, the one thing that mechanism promises
  never to do. Worse, the provenance check was blind for *every* lazy
  re-export. The screen now resolves lazy imports first, as the namespace scrub
  in the same file already did in two places. Exactly one name leaves the lists
  and there is no corpus cost, because `codes` is separately allowlisted. See
  REVIEW_ACTIONS 85.


- **`reset_sage_session` did not clear state when session persistence is on.**
  It cleared the in-memory journal and left the file on disk, and the next
  worker-backed call replayed it — so a caller who reset specifically to drop
  sensitive intermediates got them back one call later, with no signal. Reset
  now deletes the persisted journal too, legacy paths included. See
  REVIEW_ACTIONS 84.

- **The workspace token could reach an MCP notification.** `evaluate_sage`'s
  cancellation path printed its raw `session` argument, which may be the bearer
  credential `start_sage_session` promises never to expose. The masking helper
  moved to the shared strings module and `evaluate_sage` now uses it. The
  earlier regression test iterated a hand-written list of four tools, which is
  why this was missed; the new one scans every tool module instead.


- **Sage-only syntax smuggled a `sage` chain past the tool-parameter screen.**
  `sage.misc.latex.png(1,'/tmp/x.png')` was refused, but
  `[sage.misc.latex.png(1,'/tmp/x.png')..1]` was accepted: it is not valid
  Python, so it fell through the parsed path to a token screen that mirrored
  two of the policy's forbidden sets and not the third. It then reached
  `sage_eval` under the trusted policy, where `[X..1]` preparses into a range
  call and invokes `X`. Confirmed reaching the evaluator through a real tool
  call. The screen now mirrors all three sets, and `[1..5]` still works. See
  REVIEW_ACTIONS 83.


- **The HTTP transports now validate `Host` and `Origin`.** Binding to loopback
  does not keep a browser out: a page served from a domain whose DNS rebinds to
  `127.0.0.1` reaches the server as same-origin, needs no preflight, and can
  read the response. Verified before the fix — a request carrying
  `Host: attacker.example` was accepted and the whole chain, initialize through
  `tools/call`, completed. On the configuration the README recommends that was
  arbitrary evaluation and full result disclosure from a drive-by page.

  This matters more here than it would elsewhere, because running locally with
  no authentication is a supported posture: there is nothing behind the bind.

  Protection runs in `auto` mode, which validates only when the connection
  arrives over loopback — measured, not assumed, so container and Kubernetes
  deployments reached on a real address are untouched. A reverse proxy that
  talks to the server over localhost while forwarding its own `Host` needs
  `FASTMCP_HTTP_ALLOWED_HOSTS`; `SECURITY.md` documents it. See
  REVIEW_ACTIONS 82.


- **Caller code could execute arbitrary Python through the `sage` module tree.**
  Found by an adversarial review and verified against real SageMath before
  anything changed: `sage.misc.lazy_import.LazyImport('builtins','eval')('6*7')`
  returned 42, `LazyImport('subprocess','run')` handed over the callable,
  `LazyImport('builtins','open')('/etc/hostname').read()` read a file, and
  `LazyImport('os','environ')` disclosed the environment. The bare spellings
  were all correctly refused — deny-by-default worked exactly as designed and
  the dotted path walked around it.

  `sage` is on the caller allowlist, so the tree was live, and the only guard
  was a hand-written list of dangerous path segments. Ten of the thirty modules
  the worker classifies as dangerous had no listed segment and no forbidden
  leaf. The namespace scrub cannot help: it clears names from the session
  namespace and from `sage.all`, never from `sage.misc` or `sage.libs`.

  The root is now refused instead — both as the head of an attribute chain and
  as a bare name, since what comes back is a module object. Any list of segments
  is one Sage release behind; the root is not. Generated code is unaffected.

  **This cost 950 corpus examples, 99.09% → 98.83%**, against an enforced floor
  of 98.50% (passagemath: 99.17% → 98.92%), and the cost is declared with its
  own ceiling rather than absorbed.
  Every refused example has a direct spelling — `exp(1)`, not
  `sage.functions.log.exp(1)` — and the refusal message names it. A boundary,
  not a gap. See REVIEW_ACTIONS 81.

  Anyone running the server outside the container should upgrade: on the pip,
  bundle and CLI install paths this policy is the only boundary.


### Changed

- **Six more internal modules are star-importable, and corpus acceptance
  reaches 99.09%.** Each failed on exactly one re-exported helper —
  `lazy_import`, `pari` or `get_verbose` — with real mathematics behind it,
  including `sage.rings.qqbar` and its 102 names of algebraic number theory.
  That is the case the per-module drop permission was built for, and it had
  simply never been applied to them.

  This corrects the previous pass, which concluded a third was not worth doing.
  That conclusion came from re-screening the ranking and seeing which modules
  came back **clean**; it never asked why the dirty ones were dirty. "Which
  candidates screen clean" and "which candidates could be made clean" are
  different questions, and only the second finds these. Measured on SageMath
  10.9: 370,966 → 371,012 accepted, 3,462 → 3,416 refused, 99.0754% →
  **99.0877%**; on passagemath 10.8.11, 99.12% → **99.17%**. See REVIEW_ACTIONS 80.


### Fixed

- **Documentation audited against the code after three releases in two days.**
  Nineteen findings, verified individually rather than taken on trust. The ones
  that mattered:
  - `MONITORING.md`'s Prometheus exporter could not run. It pointed at a
    `scripts/metrics_exporter.py` that does not exist, passed the transport
    twice to `Client`, never entered the client as a context manager, and then
    indexed and attributed a dict as if it were a list of objects. Corrected
    and checked against a running server, where the monitoring resource returns
    a dict with exactly the six fields the exporter reads.
  - `USAGE.md` and `docs/mcp_quickstart.md` said every symbol other than
    `x, y, z, t` needs `var('w')` in `evaluate_sage`. That stopped being true
    when symbol-shaped names began auto-declaring, and one page contradicted
    itself 490 lines apart.
  - `USAGE.md` documented the plotting tools as returning
    `{"image_base64": ...}`. They return an MCP image content block; the base64
    dict is what was replaced because clients showed a wall of text.
  - `USAGE.md` told readers to make the mounted project directory writable. It
    is mounted read-only, and two other pages say so.
  - `DISTRIBUTION.md` ran `twine` from the `dev` extra, which does not contain
    it, and both it and `CONTRIBUTING.md` said the version bump touches four or
    five files. It touches eight, three of which decide which release a
    one-click install pulls.
  - `TESTING.md` listed seven CI jobs (there are eight; `passagemath` was
    missing) and its suite table omitted fourteen test files.

- **The sdist round-trip test now skips legibly instead of erroring.** With
  `--no-isolation` it builds using whatever backend is installed, and an
  environment carrying an older `hatchling` than `[build-system] requires` —
  the Sage container ships 1.29 — failed inside the build with four errors and
  a wall of log. It now checks the backend version up front and says to run
  `make sage-deps`.


### Security

- **The desktop-bundle packer is pinned.** `release.yml` and `make mcpb` ran
  `npx @anthropic-ai/mcpb@latest`. That tool runs inside the release job, and
  the bundle it produces is signed and attested a few steps later, so an
  unpinned packer meant the signature vouched for whatever npm served at that
  moment — and a format change could reach someone's desktop app without anyone
  deciding to ship it. Now pinned to 2.1.2 in both places, verified to produce
  a bundle identical to the released 0.8.2 one, so the pin changes what is
  trusted and nothing else. A test fails if the two places drift apart or if
  `@latest` comes back. OpenSSF Scorecard does not flag this, because it
  inspects `npm install` rather than `npx`.

  The three `npm install -g` lines in the nightly CLI harness stay deliberately
  unpinned, and the workflow now says why: that job exists to measure how
  today's clients behave, and it publishes nothing.


## [0.8.2] - 2026-09-17

Cut for one reason: the sdist every previous release published could not be
built from. Anyone installing from source, packaging for a distribution, or
reviewing the conda-forge recipe hit it; the wheel on PyPI was always fine, so
most users never did. It also carries a second pass at letting more of
SageMath's own mathematics through.


### Fixed

- **The published sdist could not build a wheel.** Every release since the
  typing marker was added shipped an sdist that fails with `FileNotFoundError:
  Forced include not found: src/sagemath_mcp/py.typed`, which breaks `pip
  install --no-binary :all:`, conda-forge, and any distribution packaging from
  source. The wheel on PyPI was always fine, which is why it went unnoticed:
  CI builds the wheel from the repository, where `src/` exists. `packages` was
  set on `[tool.hatch.build]`, which applies to every target, so the sdist
  rewrote `src/sagemath_mcp` to `sagemath_mcp` and then no longer matched the
  `src/...` paths in `pyproject.toml`. It is now set on the wheel target alone,
  and the sdist uses `only-include` so it keeps the source layout.

  Worth knowing for the next packaging change: simply dropping the
  `force-include` makes the build *succeed* and emit a wheel containing only
  `.dist-info` — no code, installs cleanly, fails at every import.
  `tests/test_sdist_roundtrip.py` now builds the sdist and then a wheel from
  that sdist and looks inside, which catches both. Found by submitting the
  conda-forge recipe. See REVIEW_ACTIONS 79.

### Changed

- **The conda-forge recipe is submitted, and converted to the v1 format.**
  `packaging/conda/meta.yaml` becomes `packaging/conda/recipe.yaml`:
  staged-recipes deprecated the v0 `meta.yaml` format in August 2026 and warns
  that v0 submissions are "less likely to be reviewed in a timely manner".
  Submitted as conda-forge/staged-recipes#34875 with `csteinlxbp` as the listed
  maintainer, confirmed on the pull request as their checklist requires.
  `tests/test_conda_recipe.py` now reads the recipe as YAML rather than by
  regular expression, and asserts the maintainer handle rather than leaving it
  to a copy-paste.


### Changed

- **Eighteen more internal modules are star-importable, and corpus acceptance
  reaches 99.08%.** A second pass over the same ranking item 77 used, now that
  the three big entries are gone. None of these is individually large — the
  biggest is 31 corpus examples — but together they are most of what the
  mechanism can still reach: vector calculus operators (`grad`, `div`, `curl`,
  `laplacian`), generalised quadrangles, set factories, combinatorial species,
  toric varieties and Chow groups, superpartitions, transversal matroids and
  gammoids, spinor genera, and more. Each screens clean as a whole, with no
  drop needed. Measured on SageMath 10.9: 370,837 → 370,966 accepted, 3,591 →
  3,462 refused, 99.0409% → **99.0754%**; on passagemath 10.8.11, 99.12% →
  **99.16%**.

  Three modules that screen clean are excluded anyway, by curation:
  `sage.misc.sageinspect` reads source files and returns filesystem paths,
  `sage.misc.nested_class` exports pickle helpers, and
  `sage.symbolic.random_tests` and friends are Sage's own test scaffolding,
  which would raise the number without giving a caller anything to compute
  with. The reasoning is recorded in the candidate list rather than left to be
  rediscovered. See REVIEW_ACTIONS 78.


## [0.8.1] - 2026-09-17

The first release that carries the one-click desktop bundle, and the first whose
provenance is a file on the release page rather than only a record in GitHub's
attestation store. It also accepts more of SageMath's own mathematics than any
release before it.

### Added

- **Release provenance as a file on the release page.** Every release now
  attaches `sagemath-mcp-<version>.intoto.jsonl`: the Sigstore bundle naming
  the wheel, the sdist and the `.mcpb` as its subjects, copied from the
  attestation step that already signed them and checked to cover all three. It
  verifies an artefact offline —
  `gh attestation verify <file> --owner XBP-Europe --bundle <this file>` makes
  no API call — and it is the only provenance the desktop bundle has, which is
  now attested alongside the Python artefacts. It also gives OpenSSF
  Scorecard's *Signed-Releases* check something to read: that check inspects
  release assets only, so the Cosign signatures on the GHCR digest and the PEP
  740 attestations on PyPI were invisible to it and v0.8.0 scored 0. The score
  averages the last five releases, so it climbs as releases ship rather than
  jumping.

- **README quick-start for all four clients.** *Connect an MCP client* now
  gives one command each for Claude Desktop (the bundle), Claude Code, Gemini
  CLI and Codex CLI, verified by running each `mcp add` against the real CLI.
  The commands carry no version literal, so they cannot go stale; pinning is
  documented in `USAGE.md`. It also states the three things that surprise
  people once, in one place: `uv` is required, the first launch pulls about
  1 GB of Sage wheels, and a local install has your own privileges.
- **A Gemini CLI extension (`gemini-extension.json`).** The repository is now
  installable as one: `gemini extensions install
  https://github.com/XBP-Europe/sagemath-mcp --ref vX.Y.Z`. The manifest lives
  at the root because that is where `gemini extensions install` reads it from a
  git ref, and it pins `sagemath-mcp[passagemath]==<release>` through `uvx`, so
  the extension brings a Sage runtime with the server for the same reason the
  MCPB bundle does. Validated with `gemini extensions validate`, and the `uvx
  --from … sagemath-mcp` invocation was run against the published release.
  Codex CLI has no extension or bundle format — only `codex mcp add` — so
  `USAGE.md` documents the equivalent one-liner instead of pretending otherwise.
  `scripts/bump_version.py` moves the manifest version and its pin, checked by
  `tests/test_version_consistency.py` and `tests/test_gemini_extension.py`.
- **A one-click desktop bundle (`packaging/mcpb`).** `sagemath-mcp-<version>.mcpb`
  is now built and attached to every release, so a desktop MCP host can install
  the server by opening a file. It uses the MCPB **`uv` server type**, which
  keeps the bundle at about 2 KB — three files, no vendored dependencies — and
  lets the host resolve one pin, `sagemath-mcp[passagemath]==<release>`, at first
  launch. That pin is the point: it brings a **Sage runtime** as well as the
  server, where a bundle installing only the server would start cleanly and then
  refuse every evaluation. The cost is stated in the manifest the host shows the
  user: roughly 1 GB on first launch. Platforms are macOS and Linux, excluding
  native Windows on the evidence in `docs/passagemath_evaluation.md`, where
  passagemath's Windows support is partial. `make mcpb` builds it locally;
  `mcpb pack` validates the manifest against the published schema as it packs,
  and it runs in the release's `build` job so a bad manifest fails before
  anything is published. `tests/test_mcpb_bundle.py` covers what a schema
  cannot, and `scripts/bump_version.py` moves the manifest version and the pin
  so a release cannot ship a bundle that installs the previous one.

- **A hard tier for the tool-surface measurement** (`--tier hard`, 14 cases).
  The 2026-09-15 measurement found its own case set no longer forced tools:
  frontier clients answered 60 of 63 with no MCP server at all, from recall, so
  the arms could not be compared on correctness. The new cases resist that by
  construction — long arbitrary answers (a 22-digit determinant, a 69-digit
  partition count), inputs deliberately off round numbers (`nth_prime(9999991)`,
  not `10^7`), every answer deterministic and every computation inside the
  worker's timeout. Each case carries the SageMath expression that produces its
  answer, and `test_every_hard_case_answer_is_what_sage_computes` re-derives all
  fourteen against the installed Sage, so a Sage upgrade that moves one fails
  with the case id instead of quietly scoring every model wrong.
  `EXTENDED_CASES` is unchanged, so `make cli-extended` still checks exactly the
  integration contract it always did; the tier is opted into with `--tier`, and
  `make tool-surface` now runs both. First result, against Claude Code: 4/14
  with no server, 14/14 with core tools, 14/14 with the full catalogue — the
  tier separates server from no server by +10, and shows the full catalogue
  buying nothing over `evaluate_sage` on hard mathematics.

### Changed

- **Three more internal modules are star-importable, and the corpus acceptance
  rises to 99.04%.** `sage.matroids.advanced`, `sage.combinat.matrices.latin`
  and `sage.graphs.generators.distance_regular` are Sage's own public entry
  points for their areas, and each was refused whole because it re-exports one
  piece of import machinery — `lazy_import`, `libgap` — next to the
  mathematics. Between them they accounted for 399 of the 1,642 corpus
  refusals reading *is not a name this server offers*. The screen now takes a
  per-module, reviewed permission naming exactly which helper may be dropped
  from the expansion; a *different* dangerous export still fails the module
  whole, so a future Sage stops the generator with the new name instead of
  dropping it quietly. Dropping costs the caller nothing: the namespace scrub
  deletes those names at worker start and the validator refuses them by name,
  which an integration test asserts after the star import. Measured on
  SageMath 10.9: 370,492 → 370,837 accepted, 3,936 → 3,591 refused, 98.9488%
  → **99.0409%**; on passagemath 10.8.11 the same 345 examples, 99.03% →
  **99.12%**. `scripts/analyse_corpus_refusals.py` is the analysis that
  ranked the candidates and is kept for the next pass. See REVIEW_ACTIONS 77.


- **The conda-forge recipe packages 0.8.0.** `packaging/conda/meta.yaml` now
  pins the 0.8.0 sdist and its hash, which exist on PyPI as of this release. The
  declared metadata is unchanged from 0.7.0 — same `requires-python` and the same
  three runtime dependencies — so only the version and `sha256` moved.
  `tests/test_conda_recipe.py` verifies the hash against PyPI.

### Fixed

- **The bundle step broke every dry run.** It named the output by stripping a
  leading `v` from `GITHUB_REF_NAME`, which on a `workflow_dispatch` is the
  branch: a branch with a slash in it made the path
  `bundle/sagemath-mcp-some/branch.mcpb`, a nested directory, and the `ls` on
  the next line failed the job. The `${VERSION:-0.0.0-dryrun}` fallback never
  applied, because a branch name is not empty. The version now comes from
  `GITHUB_REF_TYPE`. Found by running the dry run, which is the only thing that
  reaches this step before a tag.

- **The desktop bundle would have broken the next PyPI publish.** `mcpb pack`
  wrote `sagemath-mcp-<version>.mcpb` into `dist/`, which the publish job
  uploads with `packages-dir: dist`; twine reads the whole directory and rejects
  anything that is not a distribution (`InvalidDistribution: Unknown
  distribution format`, reproduced locally). The failure would have landed in
  the publish job — after the container images were pushed and signed — and only
  on a real tag, since a dry run skips publishing entirely. The bundle now packs
  into `bundle/` (so does `make mcpb`), the build job fails if anything but a
  wheel or an sdist is in `dist/`, and `tests/test_mcpb_bundle.py` holds both.

- **Restored the tool-surface findings dropped from `TODO.md`.** Merging the
  vendored-HTML removal resolved a rebase conflict by taking one side of a hunk
  that also held the measurement write-up, so the item read as unstarted. The
  text is back, with the hard-tier result appended.

- **SBOM attestation no longer exceeds GitHub's 16 MiB limit.** The v0.8.0 tag's
  first run pushed and signed the container image, attested its provenance, and
  then failed at `Attest image SBOM`: the SPDX document was 21.8 MB, of which
  26,120 per-file entries were 15.1 MB and their package-to-file relationships
  another 5.5 MB. Because every publish depends on that job, PyPI, the MCP
  registry and the GitHub release were skipped — the all-artefacts-or-none rule
  working as designed, on a failure that only a real tag could reveal (the
  attestation steps are gated on a push, so no dry run reaches them).
  `.syft.yaml` now turns off package-file-ownership relationships, which takes
  the same image to 4.07 MB with all 493 packages intact, and each SBOM step in
  `release.yml` checks the size before attesting so a future overflow fails
  early with a message that names the cause.

## [0.8.0] - 2026-09-16

### Security

- **The passagemath image installs with `--require-hashes`.**
  `Dockerfile.passagemath` used a plain `pip install ".[passagemath]"`, the last
  unhashed dependency install in the repository (Scorecard's Pinned-Dependencies
  remainder, #94). It now installs `requirements-passagemath.txt`, exported from
  `uv.lock` by `make passagemath-lock` with every wheel and sdist hash the lock
  knows, so pip installs exactly the locked set on amd64 and arm64 and refuses
  anything else; the project is then installed from the checkout with
  `--no-deps`. `tests/test_passagemath_lock.py` fails whenever the export and
  the lock disagree, so a pin bump or Dependabot update that forgets
  `make passagemath-lock` fails in CI, not in the image. Stated limit: pip does
  not hash-check the build dependencies it fetches for an sdist fallback (the
  arm64 `cysignals` build).
- **Workflows pinned by commit SHA, tokens least-privilege, CodeQL added.**
  The first published OpenSSF Scorecard (5.7) scored Pinned-Dependencies and
  Token-Permissions at zero. Every `uses:` in all eight workflows (73
  references) is now pinned to a commit SHA with a version comment — Dependabot
  keeps SHA pins updated — and the three Dockerfile `FROM` lines are pinned by
  index digest (tag kept for the tests that compare it with the setup scripts
  and README badge). Every workflow declares `permissions: contents: read` at
  the top; write scopes live at job level only where a step uses them
  (`issues: write` left the top level of `audit.yml` and `cli-nightly.yml`).
  A new `codeql.yml` runs CodeQL (`python` + `actions`, security-extended) on
  push, pull request and weekly. Verified with the Scorecard CLI on the tree:
  Token-Permissions 10, Pinned-Dependencies 8 (the remainder is the two `pip`
  lines in `Dockerfile.passagemath` and three `npm -g` lines in the local-only
  CLI nightly, left unpinned by hash deliberately; see TODO.md for the full
  Scorecard plan).
- **The allowlist generator classifies rather than accepts.**
  `scripts/generate_allowlist.py` used to bake in whatever survived the namespace
  scrub, inheriting every gap in it — the root cause shared by four past findings.
  It now classifies each surviving name and **fails generation** on anything it
  cannot place as mathematics: a module object from outside `sage`, or a value of
  foreign provenance not in a small reviewed set. A dangerous helper a future
  SageMath adds now stops the generator with its name, instead of being
  allowlisted silently for a probe to find later. Calibrated against real Sage so
  it is output-neutral — byte-identical output on monolithic 10.9 and passagemath
  10.8.9 — so no allowlist regeneration and no new refusals. Guarded by
  synthetic unit tests and a real-Sage integration test.

### Added

- **A conda-forge recipe, written and verified but not submitted** (#93).
  `packaging/conda/meta.yaml` packages the project for conda-forge, where Sage
  users already live: `noarch: python`, the PyPI sdist pinned by hash, the
  console script as an entry point, and a test section that runs the one command
  which works without a Sage runtime. It deliberately **does not depend on
  `sage`** — the server takes `sage` from `PATH`, the `[passagemath]` extra or
  the container, and a hard dependency would force a multi-gigabyte install on
  everyone. Buildable today: every runtime dependency is on conda-forge,
  including `fastmcp 3.4.7`, the only version satisfying the `<4` cap.
  `tests/test_conda_recipe.py` keeps it from drifting — dependencies, Python
  floor and entry point against `pyproject.toml`, and the sdist hash against
  PyPI when the network is up. Submitting it to `conda-forge/staged-recipes`
  names a maintainer publicly and is left to the repository owner;
  `packaging/conda/README.md` has the steps.
- **Tool-surface measurement (`make tool-surface`, `tool-surface-stats.md`).**
  The roadmap asserted that 40 tools are a differentiator and a reviewer
  doubted it; now it is measured. The CLI harness's 23 tool-forcing cases run
  through Claude Code, Gemini CLI and Codex in three arms: no server (enforced
  per client and observed: Claude `--tools ""`, Gemini's tool statistics, Codex's
  `--json` command-execution events), the server narrowed **on the wire** to
  `evaluate_sage` plus the session and diagnostic tools (`mcp_proxy.py
  --allow-tools` hides the rest from `tools/list` and refuses them on
  `tools/call`; unit-tested), and the full catalogue. `run_extended.py --tools
  {full,core,none} --json-out` produces the per-case results,
  `tool_surface_report.py` lays the arms side by side, comparing only
  client-cases both arms measured; a `QUOTA` status keeps a provider cut-off
  (spend limit, out of credits) from posing as a wrong answer. First result:
  frontier clients answer the set from recall without any server (60/63, Gemini
  wrong-confident 3 times), and the full catalogue is ahead of core tools by a
  few cases because dedicated tools spare the model the Sage-writing friction it
  otherwise hits — a conclusion, and a friction list, recorded in TODO.md and
  ROADMAP.md. Codex's full arm could not be measured (out of credits).
- **A native arm64 container: the passagemath image.** The primary image is
  built on `sagemath/sagemath`, which is published for `linux/amd64` only, so
  Apple-silicon and Graviton hosts ran it under emulation. `Dockerfile.passagemath`
  builds the same server on the pip-installable passagemath runtime from the
  pinned `[passagemath]` extra (`python:3.12-slim` base; a builder stage with a
  C toolchain installs into a venv the runtime stage copies, because not every
  dependency has a wheel on every architecture -- cysignals 1.12.6 shipped none
  for aarch64; the same `sage` UID/GID 1001 and writable paths, so the Compose
  file and Helm chart apply unchanged). The release builds and smoke-tests it **natively
  per architecture** (`ubuntu-latest` and `ubuntu-24.04-arm`, with Maxima and
  GAP probes on top of the stateful assign-and-read), pushes the tested images
  under `<tag>-passagemath-{amd64,arm64}`, assembles the `<tag>-passagemath`
  multi-arch index from exactly those, and signs and attests it like the
  primary image; PyPI publishes only if it succeeded too. It is the optional
  image on amd64, where the monolithic one stays primary, and the native choice
  on arm64. README, USAGE, DISTRIBUTION and SUPPORT say which to pick.
- **Release trust signals: SBOMs, SLSA provenance, explicit PEP 740, Scorecard.**
  The release workflow now generates an SPDX SBOM of the container image (from the
  exact image the smoke test ran against) and of the package's own dependency
  tree (from `uv.lock`), attaches both to the GitHub release, and attests the
  image's build provenance (SLSA, via `actions/attest-build-provenance`) and SBOM
  (`actions/attest-sbom`) to its digest on GHCR next to the Cosign signature.
  The wheel and sdist attached to the release get SLSA provenance too; PyPI's
  PEP 740 attestations, already present on 0.7.0, are now switched on explicitly.
  A new `scorecard.yml` runs the OpenSSF Scorecard weekly and on every push to
  `main`, publishing to scorecard.dev and code scanning. README gained
  Provenance, PyPI-attestations and Scorecard badges, each backed by a test that
  the workflow actually does what the badge says; `DISTRIBUTION.md` documents
  how to verify every artefact (`cosign verify`, `gh attestation verify`,
  `pypi-attestations`). Dry-run dispatches still publish and attest nothing but
  now exercise SBOM generation and check both files parse.
- **Citability and support files.** `CITATION.cff` (GitHub's *Cite this
  repository* box; what Zenodo reads to mint a release DOI) and `SUPPORT.md`
  (what "supported" means: latest release only, Python 3.12/3.13, the two Sage
  runtimes and their guarantees, tag-driven release cadence, the output-change
  minor-bump rule, and honest single-maintainer response expectations). The
  version-bump script now rewrites the citation's `version` and `date-released`,
  and `tests/test_version_consistency.py` includes the file, so a citation can
  never name an unreleased version. GitHub Discussions is enabled for questions;
  the issue-template chooser, README and CONTRIBUTING point there, and the
  README gained a *Citing* section.
- **Optional HTTP bearer-token authentication (opt-in).** Set
  `SAGEMATH_MCP_HTTP_AUTH_TOKEN=<secret>` and every MCP request over the HTTP
  transports must carry `Authorization: Bearer <secret>`; the `/health` and
  `/ready` probes stay open for load balancers. The token is compared in constant
  time (`secrets.compare_digest`) and never logged. No-auth stays the deliberate
  default — the container is the boundary, keep it on loopback (`SECURITY.md`) —
  and the server now logs a loud warning when it binds a non-loopback host with
  no token set, so the Dockerfile's container-internal `--host 0.0.0.0` is an
  explicit, noted choice. It is a single shared secret (an API key, not an OAuth
  server) that guards the transport, not a replacement for the container or TLS.
  See `src/sagemath_mcp/auth.py` and `tests/test_auth.py`.
- **passagemath CI lane and pin smoke gate.** A `passagemath` job in `ci.yml`
  cold-installs the exact `passagemath-standard==10.8.9` pin (no Docker, ~1 min)
  and runs the whole test suite against it — the real worker, the artifact-drift
  tests and the doctest corpus sweep — so it doubles as the smoke gate for
  bumping the pin: a release like 10.8.10, which broke the Maxima backend, would
  fail here rather than in a user's install. On the pin the suite is **1184
  passed / 1 skipped** and the corpus sweep measures **433,201 examples over
  3,232 files at 99.02% acceptance** (monolithic 10.9: 432,878 at 98.86%),
  clearing every floor with margin. This closes blocker (2) of the passagemath
  adoption plan (`docs/passagemath_evaluation.md`).

### Changed

- **Doctest-corpus figures refreshed to what CI measures today.** The README,
  ROADMAP, TESTING and `docs/sage_doctest_corpus.md` quoted three different
  stale acceptance rates (98.6%, 98.59%, 98.86%) for SageMath's 432,878
  documented examples. They now all say what `main` measures: **98.95%**
  (370,492 accepted, 3,936 refused, 58,268 out of scope) on SageMath 10.9 and
  **99.03%** of 433,289 on passagemath 10.8.11, with the ledger of what each
  review item cost or won back completed through items 64–65. The committed
  `doctest-corpus-stats.md` is the report from the 2026-09-14 CI run.
- **passagemath pin moved from 10.8.9 to 10.8.11.** The Maxima regression that
  kept the `[passagemath]` extra on 10.8.9 (passagemath/passagemath#2836) is
  fixed upstream: the broken 10.8.10/10.8.11 `passagemath-ecl` wheels were yanked
  and `10.8.11.post1` ships the fix, which is what `passagemath-standard==10.8.11`
  now resolves to. `solve`/`integrate`/`limit` answer again and `passagemath-gap`
  has its Linux x86_64 wheels, so the pin passes the cold-install smoke gate (the
  `passagemath` CI lane). The passagemath artifact set was regenerated against
  it and reviewed: the allowlist is byte-identical; the
  `sage.rings.polynomial.pbori.pbori` star-export list follows what the module's
  `import *` now binds (gains `ClasscallMetaclass`/`typecall`, loses
  `UniqueRepresentation`), still screened clean by `_star_export_screen`.
  10.8.11 also exports `inline_plots` from `sage.repl.interpreter`, a
  dangerous-provenance module, so it joins `commence_startup` in
  `_DANGEROUS_BARE_NAMES`: the worker strips it on passagemath, it never reaches
  the allowlist, and the entry is a no-op on monolithic Sage. The
  `make allowlist-passagemath`/`star-exports-passagemath` targets now pin Python
  3.12 like the CI lane -- on 3.13 the generator picked up the `fma` and
  `PythonFinalizationError` builtins, which the drift test on 3.12 would reject.
- **README is a front door, not a manual.** Trimmed from ~1,680 lines to ~230:
  what it is, one install-and-run path per audience (the GHCR image first, then
  PyPI, then the passagemath extra), one client config, three example prompts, a
  compact 40-tool index, a condensed architecture and security summary, and links
  out. The full per-tool reference, the "how code is interpreted" notes and the
  complete security model moved into `USAGE.md`, which is now the single manual;
  the embedded changelog is dropped in favour of `CHANGELOG.md`. The doc-honesty
  tests move with the content (every blocked module is now asserted against
  `USAGE.md`), and the tool-count and badge invariants are unchanged.

### Removed

- **The vendored Sage reference HTML (`external_docs/reference_html`).** Seven
  pages copied from doc.sagemath.org (102 KB), added early as offline reference
  material. SageMath's documentation is GPL-2.0-or-later and this repository is
  MIT and says no SageMath source is redistributed here; and nothing read the
  files — `lookup_sage_doc` and the `sagemath/docs/{scope}` resource link to
  doc.sagemath.org directly, and the directory was already kept out of the
  container image. Deleted, no replacement needed (#91).

### Fixed

- **Refusals and runtime errors name the spelling that works.** The 2026-09-15
  tool-surface measurement lost cases to a handful of exchanges in which the
  server was right and unhelpful: `partitions` and `bessel_J_zeros` refused with
  "check the spelling" (Sage never had them), `import mpmath` refused with no
  alternative named, and Sage runtime errors a model does not know how to read —
  `'float' object has no attribute 'n'` on a `numerical_integral` result,
  `unable to convert '6.62607015e-34' to a rational` from `QQ('...')`, `cannot
  approximate to a precision of 70 bits` from `.n(digits=20)` on an `RDF`, a
  `RealLiteral` "not callable" from `2.0(x)`, and the double-escaped-newline
  `SyntaxError`. Three changes: a `_SAGE_SPELLINGS` table (25 names models
  invent — the SymPy/NumPy/SciPy spellings and the two above — each answered
  with the Sage spelling, verified against real Sage by
  `test_every_sage_spelling_hint_computes`, which also fails if a future Sage
  adds one of the names); `mpmath` and `functools` in the import-alternatives
  table; and a `_RUNTIME_HINTS` table in the worker that appends a hint to the
  message of those five error shapes (type and traceback untouched, nothing
  substituted, unit-tested in pure Python and against real Sage). The first
  sentence of every refusal is unchanged, so the doctest-corpus rule table and
  its ceilings are unaffected.
- **The security-artifact drift tests validate the runtime that is installed.**
  `test_the_caller_allowlist_matches_this_sage` and
  `test_the_star_exports_match_this_sage` imported the monolithic
  `allowlist.py`/`star_exports.py` directly, so under passagemath they compared
  its 24-names-different namespace against the wrong baked set; they now go
  through `_artifacts`, which dispatches to the runtime's own set (a strict no-op
  on monolithic). `test_external_interfaces_are_not_in_the_namespace` is now
  layout-aware the same way `_dangerous_sage_names` is (REVIEW_ACTIONS 69): it
  counts a name as an interface only when its value resolves under
  `sage.interfaces`, so passagemath's modularized `sage.interfaces.all`
  re-exporting ordinary mathematics (`Integer`, `parent`, `Hom`, ...) no longer
  reads as a breach — verified no genuine interface is reachable on the pin.
- **The doctest corpus sweep runs under passagemath.** `sage_library()` derived
  the source tree from `sage.__file__`, which is `None` under passagemath's
  namespace-package layout; it now falls back to `sage.__path__`. The sweep also
  models star-imports with the runtime's own vetted set rather than always the
  monolithic one.

## [0.7.0] - 2026-09-07

A survey of the other SageMath MCP servers (a feature comparison and a
code-level read of each peer's source, 2026-08-24) drove this window, and four
rounds of external review hardened it. Nothing here is a breaking change: the
40-tool surface, the deny-by-default sandbox and the stdio/HTTP transports are
unchanged; everything added is additive (the `verify_claim` tool, MCP prompts,
the pre-warmed worker pool, portable workspace handles, image plot responses,
mutation and property testing, an outcome benchmark, and the opt-in passagemath
runtime). Highlights: `verify_claim` for checking the model's own algebra;
`pip install "sagemath-mcp[passagemath]"` as a ~1 GB alternative to the 3 GB
Sage image; and plots that render as images instead of a base64 wall.

### Added

- **passagemath as a selectable runtime (`pip install "sagemath-mcp[passagemath]"`).**
  A pip-installable, modularized fork of SageMath as an alternative to the ~3 GB
  `sagemath/sagemath` Docker image — ~1 GB download, no Docker, no local Sage
  build; `from sage.all import *` and the worker run unmodified. Both runtimes
  work: the server detects which is installed at import
  (`importlib.metadata.version("passagemath-standard")`) and dispatches to the
  matching generated security-artifact set (`_artifacts.py` →
  `allowlist_passagemath.py` / `star_exports_passagemath.py`), so the
  deny-by-default sandbox is identical on both. The extra is pinned exactly
  (`passagemath-standard==10.8.9`) because passagemath's own release QA has
  shipped broken backends (`docs/passagemath_evaluation.md` §4). Landing this
  required making the denylist derivation layout-aware (the modularized
  `sage.interfaces.all` re-exports ordinary maths, which the old derivation
  swallowed — REVIEW_ACTIONS 69) and denylisting three passagemath-only
  interface names (`Maxima`, `Mathics3`, `mathics3`) plus its `commence_startup`
  helper. Verified byte-for-byte no-op on monolithic (artifacts regenerate
  identically, all agreement tests pass) and correct on passagemath (15/15
  star-export modules screen clean, ordinary maths offered, interfaces refused,
  vetted star-imports allowed). `make allowlist-passagemath` /
  `star-exports-passagemath` regenerate its artifacts with no Docker. Remaining
  before it is a recommended path: a passagemath CI lane (integration suite +
  doctest corpus sweep against the pin) and filing the upstream `maxima_lib`
  regression.
- **Outcome benchmark.** `benchmarks/` — a fixed, seeded case set (`cases.json`,
  24 problems in five difficulty tiers, every gold answer verified in the Sage
  10.9 container) and a Workflow (`outcome_benchmark.workflow.js`) that runs it
  through the model twice, reasoning-only vs. with Sage compute, scoring every
  answer for *mathematical equivalence* in Sage (not string-matched) by an
  independent step. It measures the claim the doctest corpus cannot: do models
  get more mathematics *right* with these tools. First run (subject `haiku`,
  judge `sonnet`, `scripts/write_benchmark_stats.py` → `benchmark-stats.md`):
  **17/24 → 24/24**, the entire +7 in the compute-heavy and infeasible tiers —
  a factoring, an 8×8 determinant, a partition count — where reasoning alone
  refused six and answered one *confidently wrong*, while Sage got all ten. On
  the arithmetic/competition/advanced tiers both arms score 100%: the tool does
  not help where the model is already right, and does not hurt. A stronger
  subject model closes the gap on its own — this is as much a measurement of the
  model as of the server, so it is never CI-gated.
- **MCP prompts (3).** `prove_and_verify`, `solve_and_check` and
  `explore_object` — reusable instructions a client surfaces in its prompt
  picker, each steering the model toward what this server is good at: verifying
  its own algebra with `verify_claim`, checking a result before presenting it,
  and building an object once in a session and exploring it in `evaluate_sage`
  rather than the fresh-namespace helper tools. Almost no MCP server ships
  prompts; they are the cheapest way to shape usage.
- **Pre-warmed worker pool.** The cost of a session's first call was ~1s of
  Sage lazy initialisation (the import is cheap; the first *evaluation* is not).
  The server now keeps a small pool of spare workers, each already past that
  init, and a new session adopts one — measured **~980ms → ~2ms** on the first
  call — while the pool refills in the background. Sized by
  `SAGEMATH_MCP_WARM_POOL_SIZE` (default 1, `0` disables), never exceeding
  `SAGEMATH_MCP_MAX_SESSIONS`.
- **Portable workspace handles.** `start_sage_session` now returns a
  `workspace_token` alongside the workspace: a server-issued, unguessable bearer
  handle that addresses that one workspace independently of the transport-level
  MCP session id. Passed as any tool's `session` argument it reaches the same
  state across a reconnect — or a transport that rotates the session id per call
  (which is what the MCP spec's retirement of protocol-level sessions, and
  fastmcp 4, make the norm). Names keep their current transport-scoped behavior,
  so two clients each using `default` stay isolated. The handle is a bearer
  credential, not authentication: possession grants access, so it is unguessable
  and kept out of monitoring, listings, error messages, logs and journal
  filenames; an unknown or revoked handle is refused, never silently turned into
  a fresh workspace; and stopping or culling a workspace invalidates its handles.
  Every stateful tool and lifecycle operation (evaluate, verify, reset,
  interrupt, cancel, stop) resolves a handle through one central path. The
  `fastmcp>=3.4.7,<4` cap stays in place — this is additive, not a lift of it.
- **`verify_claim` (39 → 40).** The checking primitive from the field survey,
  for the dominant failure mode of models doing mathematics: confident wrong
  algebra. A stated claim — `integral(x^2/(e^x-1), x, 0, oo) == 2*zeta(3)` — is
  re-checked independently through a ladder: Sage's symbolic prover, the exact
  difference (`(lhs-rhs).simplify_full().is_zero()`), exact arithmetic over
  `QQbar`/`AA` for constant claims, then certified interval arithmetic and
  numeric sampling over the free variables. Verdicts are `proved`, `refuted`,
  `supported` or `undecided`, and two rules keep them honest: the prover
  returning `False` means *not proved*, never *false* — `refuted` requires an
  exact decision or an exhibited counterexample — and `supported` always
  carries its evidence (sample count, precision), never a bare confidence
  number. Several more honesty rules landed after external review. Decimal
  literals are read as the exact rationals they denote (`0.1` means 1/10, so
  `0.1 + 0.2 == 0.3` is proved and `1.0 + 1e-20 == 1.0` is refuted — deciding
  over 53-bit doubles answered both wrongly while claiming exactness), and a
  second review round closed the deeper case: a comparison whose operands are
  genuine machine floats (`RR(1)`, an `.n()` result, a session value in `RR`) is
  now reported as `supported` over inexact numbers via a new `float_comparison`
  method, never as an exact proof — `RR(1) + RR(1)/10^20 == RR(1)` is true only
  by rounding. The session's active assumptions are honored, now including
  non-substitutable domain declarations: under `assume(x, 'integer')` a sampled
  1/2 is inadmissible and never offered as a counterexample to `x != 1/2` (the
  first pass silently ignored such declarations and refuted falsely), and any
  verdict that relied on an assumption names it in the evidence. No new security
  surface: the claim passes the same fragment gate as every other tool parameter
  before touching generated code.
- **Two diagnostics tools (37 → 39).** `check_sage_health` is an MCP-level
  readiness probe for stdio clients that cannot reach the HTTP `/health` route:
  it spins up (or reuses) the workspace worker, evaluates `1+1`, and reports
  `ok`/backend/latency, reporting failure in its result rather than erroring.
  `lookup_sage_doc` returns upstream documentation links for a Sage name and —
  the part the manual cannot answer — whether this server offers that name to
  `evaluate_sage` caller code.
- **MCP annotations on every tool.** Each tool now declares
  `readOnlyHint`/`destructiveHint`/`idempotentHint`/`openWorldHint`, so a client
  can tell which calls discard state (`cancel`/`reset`/`stop`) from those that
  keep it (`interrupt`). An inventory test pins the memberships.
- **Mutation testing of the security policy.** `make mutation`
  (`scripts/run_mutation_tests.py`) drives cosmic-ray over
  `src/sagemath_mcp/security.py`: it applies each deliberate weakening — a
  flipped comparison, a dropped `not`, a relaxed `and` — and runs the security
  suite, counting how many the tests *catch*. That is a claim line coverage
  cannot make: `security.py` was already at 100% coverage and still let these
  through. The run is parallelised across HTTP workers, each mutating its own
  copy of the tree with `PYTHONPATH` shadowing the editable install, so a
  ~35-minute serial sweep finishes in ~2 minutes (`--workers`, default 8; `1`
  is the serial reference); a weekly, non-gating CI job publishes
  `mutation-stats.md`. New Hypothesis property tests
  (`tests/test_security_property.py`) assert the policy's invariants over
  generated inputs — every forbidden name in every referencing position, any
  attribute on any forbidden module, any import at all — which is what kills the
  behavioural mutants. Nine of these tests were written directly against survivors
  the first run surfaced, closing real gaps: `_is_dunder`'s length boundary and
  its `and` (the shortest path out of the sandbox), the resource limits accepted
  *at* the limit rather than only rejected past it, `forbid_global`/`forbid_nonlocal`
  firing on the right node, and the attribute-chain exemption not shielding a
  forbidden third segment (`operator.abs.os`). Score: **426/696 killed (61.2%)**;
  excluding the 209 equivalent type-annotation mutants (an `X | None` hint is a
  never-evaluated string under `from __future__ import annotations`, so no test
  can kill it), the effective score is **87.5%**. The remaining survivors are
  equivalent or near-equivalent (interned-string `==`/`is`, keyword-only `*`
  markers, `index == last` where `index <= last`), tracked in TODO.

### Changed

- **The evaluation-timeout error now coaches the retry.** Instead of a bare
  "timed out after Ns", it says the worker was restarted and variables were
  discarded, and names the fix: a larger per-call `timeout`,
  `evaluate_sage_streaming` to watch a long computation, or
  `interrupt_sage_session` to stop one while keeping its variables.

### Fixed

- **Non-finite results stay valid JSON and keep their shape** (2026-09-06
  return-shape audit). A `float('inf')`/`nan` serialises to the bare tokens
  `Infinity`/`NaN`, which are not valid JSON — a strict client rejects the whole
  response. And a result *containing* one (calculate_expression's
  `{string, numeric}` for `log(0)`) collapsed entirely to a single
  double-encoded string, because the `-inf` token in its repr defeated result
  reconstruction, dropping the documented `numeric` field. Both are fixed
  centrally, where every helper tool's result passes: reconstruction now accepts
  `inf`/`nan` at any depth via a bounded literal evaluator (no code execution),
  and non-finite floats are sent as the strings `Infinity`/`-Infinity`/`NaN`.
  The rest of the audit was already sound — large integers travel as decimal
  strings, plots as image content, and ordinary string results are fine.
- **Plots now render as images** (2026-09-06 external evaluation).
  `plot_expression`, `plot3d_expression` and `plot_multi_expression` returned
  `{"image_base64": ...}` — a JSON dict a client serialised as text, so a plot
  arrived as a ~200 KB wall of base64 that displayed nothing and ate the context
  window. They now return proper MCP image content (a `fastmcp` `Image` →
  `ImageContent`) the client renders inline, at a bounded canvas/DPI (a PNG
  dropped to ~25 KB), with a new `image_format` argument to choose SVG (vector,
  smaller for line plots) instead of PNG.
- **Slimmer, cache-friendly Docker image** (2026-09-06 external evaluation). The
  Dockerfile did `COPY . /workspace`, pulling the whole repo — tests,
  `external_docs`, the 100 KB+ review file — into the image and busting the
  install layer's cache on every edit to any of them. It now copies only the
  wheel-build inputs (`pyproject.toml`, `README.md`, `LICENSE`, `src/`), so the
  image excludes the working tree and the layer survives doc/test edits.
  Verified the built image still runs the stateful smoke and serves all 40 tools.
- **Tool count reconciled and pinned to the inventory.** The count disagreed
  across files (README 40, GitHub description 40, `server.json` "34");
  `server.json` now says 40, and a new test
  (`test_hardcoded_tool_counts_match_the_inventory`) fails if any stated count
  drifts from `tests/fixtures/tool_inventory.json`, the source of truth — so the
  next added tool points at every place to bump.
- **Honest scope language** (2026-09-06 external review). "full access to
  SageMath", "run any SageMath code" and "arbitrary SageMath code" are replaced
  across the README, USAGE and the `evaluate_sage` tool description with the
  deny-by-default subset the sandbox actually offers. The usability point the
  same review raised is fixed alongside it: that the specialized tools evaluate
  in a fresh namespace and cannot see `evaluate_sage` variables — so stateful
  multi-step work belongs in `evaluate_sage` despite its "LAST RESORT" framing —
  is now stated in the tool description the model reads and at the top of the
  `evaluate_sage` reference, not only in a note far below.
- **Session/worker robustness** (2026-09-06 external review). Four fixes:
  worker startup is now serialized by a per-session lock, closing a race where
  two simultaneous first requests to one session launched two workers and
  leaked one; a configurable ceiling (`SAGEMATH_MCP_MAX_SESSIONS`, default 128)
  bounds concurrently live workers so a client opening a workspace per call
  cannot exhaust the host, while existing sessions stay reachable; the ~30
  helper tools now record the same monitoring counters `evaluate_sage` does,
  where before they evaluated invisibly to the metrics; and readiness moved to
  a new HTTP `/ready` endpoint that evaluates `1+1` on the backend (503 when it
  cannot), with the Helm readiness probe pointed at it, so a pod whose Sage is
  unusable stops receiving traffic. `/health` stays a shallow liveness check on
  purpose — a wedged computation should not restart the pod.
- **The release now validates the artifact it publishes** (2026-09-06 external
  review). The Docker release job builds the image, runs a stateful smoke test
  inside it (assign, read back in the same session — the exact workflow fastmcp
  4.0.3 broke while every signature stayed valid), and only then pushes and
  signs; a manual `dry_run` dispatch used to push and sign a GHCR image anyway
  and now publishes nothing. A second review round found the same class of gap
  on the other destinations: PyPI, the MCP registry and the GitHub release each
  gated on `startsWith(github.ref, 'refs/tags/v')` alone, and a
  `workflow_dispatch` can target a tag ref — so a dry-run dispatch against a tag
  still satisfied them. Every publish now requires the tag **push** event under
  one shared policy, and a static test asserts no ref-only gate returns. The
  Docker job now publishes the exact image the smoke test ran against — it
  retags and pushes the tested candidate and signs it by its registry digest,
  rather than a second build that could differ from the one just verified. The
  CI compose smoke test asserted nothing about its stateful call — it printed
  the result and reported success even when the second call failed — and now
  fails unless the read-back returns 42.
- **The onboarding paths now match the security model** (2026-09-06 external
  review). The README's `docker run` example published the unauthenticated
  evaluator on every host interface while overriding the image's CMD without
  its `--host 0.0.0.0` — unsafe and non-functional at once; it now carries the
  same hardening flags as Compose and publishes on the loopback interface, and
  a lint test holds every README port mapping to that. The dev/test container
  scripts defaulted to the moving `sagemath/sagemath:latest` tag with no
  resource ceilings; they now pin the Dockerfile's Sage release (a test keeps
  the three in step), apply pids/memory limits and `no-new-privileges`, and
  say plainly that they are a development fixture, not a hardened runtime.
- **fastmcp capped below 4.** The requirement was `>=3.4.7` with no upper
  bound, so a fresh install resolved fastmcp 4.0.3 — under which the
  cache-isolation suite fails: a second client's identical tool call is not
  executed in its own session, the cross-client leak
  `tests/test_cache_isolation.py` exists to catch. Now `>=3.4.7,<4`; raising it
  is deliberate work gated on that suite (REVIEW_ACTIONS item 68).
- **Orphaned worker grandchildren.** The worker now leads its own process group
  and every hard kill goes through `os.killpg`, so helper processes Sage forks
  (the pexpect interfaces fork GAP among others) are reaped on cancel or timeout
  instead of being left to run. `interrupt` still signals only the worker, the
  way the Sage REPL forwards Ctrl-C.
- **Protocol-framing corruption from inherited descriptors.** The JSON worker
  protocol moved off descriptor 1: the pipe is duplicated to a private stream and
  descriptor 1 is pointed at stderr, so a child a Sage internal forks — or a C
  library writing to the descriptor directly — surfaces as logged noise rather
  than a corrupted response line.
- **The allowlist generator no longer bakes in the caller shims.** Regenerating
  `allowlist.py` on any Sage version had begun emitting `attrcall` and
  `set_verbose` (installed into the worker namespace after the scrub); both are
  meant to be absent, and three tests enforce it. The generator now subtracts the
  shims.
- **Workspace tokens no longer leak into logs** (2026-09-07 external review,
  REVIEW_ACTIONS 70). `reset`/`interrupt`/`cancel`/`stop` interpolated the
  caller's `session` argument — now a bearer `workspace_token` — into MCP
  notifications and responses, contrary to the secrecy the handle promises. A
  token is shown as the generic label `the workspace`; only names appear.
- **`verify_claim` enforces exactness on every proof path** (2026-09-07
  external review, REVIEW_ACTIONS 71, 73, 75). A rounded result wrapped in a
  list, a symbolic expression, a dict key, a bare predicate
  (`(RR(1)+RR(1)/10^20-RR(1)).is_zero()`), or that predicate wrapped in `== True`
  or a lambda, was still reported `proved/exact`. Exactness is now judged from a
  claim's inputs, not its collapsed value: every value-bearing sub-expression is
  evaluated from its original source (so Python's bit-xor precedence for `^`, and
  UTF-8-byte-vs-character offsets for non-ASCII like `α`, can neither corrupt nor
  crash a claim) and any machine number among them blocks an exact rung. The
  session's active assumptions are attached centrally — a structured
  `assumptions` field and the evidence — so no branch can conceal them.
- **Warm pool holds its ceiling and reclaims cancelled workers** (2026-09-07
  external review, REVIEW_ACTIONS 72, 74, 76). Total-worker accounting (live
  sessions + pool + in-flight refills) is shared, so a refill can no longer
  overshoot `SAGEMATH_MCP_MAX_SESSIONS`; and a cancelled refill's worker is
  reclaimed to completion by a manager-owned cleanup that survives cancellation
  of the request that triggered it — rather than being dropped from tracking
  while still alive — before its slot is reused.

### Removed

- **`smithery.yaml`.** Smithery's post-Arcade.dev publish flow accepts only a
  public HTTPS endpoint, so the GitHub/`smithery.yaml` connect the file existed
  for no longer exists; listing there would require hosting a public,
  authenticated code-execution endpoint against the local-only posture in
  `SECURITY.md`. Distribution is covered by the official MCP registry
  (`io.github.XBP-Europe/sagemath-mcp`) and Glama.

### Tests

- Covered sympy-mcp's entire self-demonstration (calculus, linear algebra, the
  damped oscillator, a coupled two-tank ODE system checked against its algebraic
  steady state, general relativity via SageManifolds, units) and the peer field's
  lattice-reduction and GAP-structure workloads as end-to-end use cases — all
  through `evaluate_sage` in one carried-over session.

## [0.6.1] - 2026-08-16

A security patch on 0.6.0. It closes a critical sandbox escape introduced by the
curated `import *` feature, hardens the validator against the same class, stops a
cross-client information leak in the monitoring resource, and — safely — reduces
how often the guardrails refuse legitimate SageMath mathematics (doctest-corpus
acceptance 98.69% → 98.95%).

### Security

- **Curated `import *` allowed arbitrary command execution (critical).** The
  screen that vets an internal module for `from <module> import *` decided
  provenance from each value's `__module__`, but a module object has none, so a
  re-exported module passed — `sage.modular.dims` exports `dirichlet`. A bound
  module object is a pivot into the whole `sage.*` tree, and the validator's
  terminal-attribute rule then treated `alias.os` under a caller-bound root as a
  benign method, so
  `from sage.modular.dims import *; dirichlet.free_module_element.sage.env.os.system('id')`
  ran a shell as the container user. The screen now drops module-object exports
  and the validator refuses a terminal module name under any root; both are
  covered by regression tests that fail against the unpatched code. (review
  items 61, 62, 63)
- **The monitoring resource leaked another client's inputs and outputs.** The
  `resource://sagemath/monitoring/{scope}` snapshot carried the last failing
  evaluation's error message, rejected code and untruncated stdout, and
  `_METRICS` is a process-global singleton, so any client could read another
  client's data over the shipped HTTP deployment. Those free-text fields are
  dropped before the snapshot leaves the process; only non-identifying aggregate
  counters remain. (review item 58)

### Added

- Caller code may now `from <module> import *` for a curated set of internal
  SageMath modules whose public names are all ordinary mathematics, screened
  clean as a whole and generated into `star_exports.py`. Nothing is added to the
  allowlist. (review items 60, 63)
- `evaluate_sage` auto-declares symbol-shaped free names (`w`, `x_2`, `alpha`)
  as symbols, matching SageMath's SR and the specialised tools, instead of
  refusing them. Narrow and typo-guarded: multi-letter names stay errors, and a
  session variable is never turned back into a symbol. (review item 65)

### Changed

- `set_verbose` is offered to caller code as a no-op — it only sets a global
  verbosity level, which has no surface over MCP — rather than refused. (review
  item 64)
- `inject_shorthands` is simulated so the names it creates are readable in the
  session, and a literal `attrcall('method')` is accepted once its name is
  screened against the same rules the dotted spelling would face. (review item 59)
- `doctest-corpus-stats.md` is tracked in the repository (counts only, never
  corpus text) so a guardrail change's effect on the acceptance rate is visible
  in review.

### Fixed

- The guarded `attrcall` wrapper was stripped by the namespace reseal and never
  reinstalled, so `attrcall` silently stopped working after the first
  specialised-tool call in a session. Caller shims are now reinstalled after
  every reseal. (review item 64)

## [0.6.0] - 2026-08-15

A security and correctness release, and a large one. `evaluate_sage` now
runs SageMath rather than Python, caller code is checked against a
deny-by-default allowlist, and a run of sandbox escapes found over the course
of the work were each closed with a regression test. It is a **minor bump
rather than a patch** because caller-visible behaviour changes: `2^3` is 8,
`x`/`y`/`z`/`t` are predefined, and callers can no longer import, reach the
external CAS interfaces, or call `show`/`view`/`latex`/`html`.

### Security

- **A forbidden attribute could be reached by alias.** The rule fired only when
  the attribute was the callee, so `f = latex.has_file; f(payload)` passed
  validation and ran a shell — as did the list, tuple, dict and lambda-default
  spellings. Reaching the attribute is the capability, so the check moved to the
  attribute node. Older and wider than the `latex` methods: `popen`, `rmtree`
  and the `spawn*` family had been guarded the same call-only way for far
  longer. No new over-block — the doctest corpus still passes.
- **Re-offering `latex` handed over a shell (remote code execution).**
  `Latex.has_file(name)` runs `call("kpsewhich %s" % name, shell=True)`, so
  `latex.has_file('x; id > /tmp/x')` executed a command as the container user;
  `check_file` and `add_package_to_preamble_if_available` reach it too. The name
  had been re-offered on the reasoning that `latex(...)` builds a string — true
  of the call, and not of the object, since allowlisting a name hands over every
  method on it. The three methods are refused by name, `latex(obj)` and its
  string-building methods still work, and the first, broader fix was rejected
  because it refused 56 examples from SageMath's own doctests.
- **A caller could reserve a name for a tool to fill.** Binding a template's
  internal in dead code (`if False: _fig = 1`) marked it as the caller's own, so
  the object a later tool call built arrived under a name already exempt from
  being withheld — a live `matplotlib` Figure, the BytesIO holding the plot PNG,
  and the prelude's symbol table. No capability was reachable through them, but
  holding trusted code's objects is the wrong side of the invariant. Whatever
  trusted execution introduces is now withheld regardless of what the caller
  claimed first — determined from the generated code's own AST as well as from
  a namespace diff, since the diff alone is blind to trusted code *overwriting*
  a name the caller had legitimately created, and the AST alone cannot see what
  `from sage.all import *` brings in.
- **`write_*` methods wrote caller-chosen files.**
  `graphs.PetersenGraph().write_to_eps(path)` and
  `Polyhedron().write_cdd_Hrepresentation(path)` each wrote to disk — the same
  capability `save*`, `dump*` and `export*` were forbidden for, under a name
  none of them covered. `write` is now the fourth forbidden attribute prefix;
  plotting is unaffected, since the templates render through
  `.savefig(BytesIO)` under the trusted policy, which clears these prefixes.
  Found by auditing the factory guard rather than the code it guards: it had
  been skipping every callable whose parameters are all optional, which hid 225
  factories. The guard now covers anything callable with no arguments, matches
  capability words against name segments rather than substrings, and accepts a
  baseline of 37 mathematical collisions so anything new fails.
- **A specialised tool call reopened the scrubbed namespace (remote code
  execution).** The generated prelude runs `from sage.all import *` in the same
  persistent namespace as caller code, restoring every name the startup scrub
  had removed. `unpickle_global` is guarded by that scrub alone, so after any
  tool call a caller who had bound the name in dead code could reach it:
  `unpickle_global('os', 'system')` ran a shell as the container user. The
  namespace is now **resealed after trusted execution** rather than only at
  startup — both scrubs re-applied and the withheld set re-taken — because a
  snapshot cannot cover names that appear later. Caller-created names are
  preserved. The reseal runs in a `finally`, so it covers a tool call that
  raises or is interrupted as well as one that succeeds: the prelude runs first,
  so a failing call has already repopulated the namespace by the time it fails,
  and sealing only on success left every failing call holding the door open.
- **A caller binding can no longer authorize a name that already exists.**
  Binding is judged statically, so `leaked = smuggled(); smuggled = None`
  authorized reading `smuggled` at the start of the module, where it still held
  whatever the namespace had put there — a preloaded object from a custom
  `SAGEMATH_MCP_STARTUP` executed. Splitting it across two calls worked too,
  with the binding in a statement that raised before assigning. The rule is now
  general: a name that is live but not offered is refused whatever authorizes
  it, which is what the earlier dunder-only fix should have been. Not reachable
  by an untrusted caller on a default deployment, since the startup is operator
  configuration — but the same hole opens with no custom startup at all if a
  SageMath upgrade lands before `make allowlist` is rerun.
- **The rich-output subsystem is fully closed.** `get_display_manager` and
  `pretty_print` were the last live names from `sage.repl.rich_output`, joining
  `show` and `view` — removed by provenance this time, which also took
  `DisplayManager` and `restricted_output`. The manager hands back an object
  carrying `switch_backend` and `graphics_from_save`; neither is exploitable on
  10.9 (no backend class is reachable, and `graphics_from_save` can only invoke
  a callable the caller could already call), but none of it has a purpose over
  MCP. Plotting and `want_latex` are unaffected.
- **A structural guard for objects returned by allowlisted factories.** The
  allowlist governs names; an object's methods are governed only by the
  attribute rules, so a factory handing back a rich object is a route no name
  check can see. A test now calls every allowlisted zero-argument factory and
  fails if the result exposes a method matching a capability word.
- **Sage's own string-path primitives are refused.** The previous round blocked
  Python's `operator.attrgetter` and left SageMath's equivalents in place.
  `attrcall('save', path)(M)`, `raw_getattr(M, 'save')(M, path)` and
  `getattr_debug(M, 'save')(path)` each wrote a real file, and `getattr_debug`
  is a full `getattr` equivalent that reached
  `__class__.__base__.__subclasses__()`. A source scan cannot find this class of
  helper — 807 of the 1902 allowlisted names are compiled Cython with no
  readable source — so the fix is by provenance: `sage.misc.call`,
  `sage.cpython.getattr` and `sage.cpython.debug` are scrubbed wholesale, which
  also caught `getattr_from_other_class` and `dir_with_other_class` that nobody
  had named.
- **`make denylist`.** Adding a module to `_DANGEROUS_SAGE_MODULES` used to
  remove nothing until a hand-maintained baked list was updated, and there was
  no command to update it — which is why `sage.misc.call` was added and
  `attrcall` stayed reachable. The drift test now names the command.
- **String-path attribute access is refused.** Every attribute rule in this
  server is enforced on the AST, and `operator.attrgetter` takes its path as a
  runtime string the AST never sees — so
  `operator.attrgetter("misc.persist.unpickle_global")(sage)` returned the real
  function, which is arbitrary code execution, and
  `operator.attrgetter("__builtins__")(warnings)` returned the builtins dict.
  Sage binds 22 module objects including `sage` itself, so one such primitive
  reaches the whole tree; `getattr`, `setattr` and `vars` were already refused,
  which left `operator` as the only way in. `attrgetter`, `methodcaller` and
  `itemgetter` are now forbidden calls and `operator` a forbidden attribute
  parent.
- **A dangerous-module entry that removed nothing.** `sage.libs.pari.all` was
  listed after `pari` was found to run a shell, and contributed zero names: the
  derivation takes only names *defined* in a module, and PARI's are defined in
  `cypari2`. The removal that worked was the explicit one. An integration test
  now fails on any provenance entry matching no names, so an entry that looks
  like protection and is not cannot be added silently.
- **`pari` executed shell commands.** `pari('system("id > /tmp/x")')` wrote a
  file as the container user. The scrub that removed `gp` and `maxima` works
  from `sage.interfaces.all`, and the PARI *library* interface comes from
  `sage.libs.pari`, so it was never covered.
- **`oeis` reached the network**, and `install_doc`, `show`, `view`, `animate`,
  `html` and `latex` each wrote to disk or read the installation. All are
  removed from the caller namespace. Plotting and LaTeX output are unaffected:
  the plot tools render through `.savefig(BytesIO)`, and `latex` is imported
  from `sage.all` inside the worker rather than read from that namespace.
- **Caller code is checked against an allowlist.** A name may be read only if
  this server offers it: the mathematical names SageMath preloads, the safe
  builtins, and whatever the caller defines itself -- including names created
  earlier in the same session, which the worker reports so stateful use keeps
  working. Everything else is refused. Seven bypasses in two days were each a
  name nobody had forbidden, and this changes the default for the next one: a
  helper a future SageMath adds is denied until someone reviews it. An
  integration test, plus a weekly scheduled job, fails when the allowlist and the
  installed Sage disagree.

  Tool *parameters* keep the previous rules and are not allowlisted -- they name
  things valid in a template's context (`HammingCode` inside `codes.`), and the
  denylist, import ban and persistence rules all still apply to them.
- **A caller binding can no longer authorize a dunder.** Names the caller's own
  code binds are trusted without consulting the allowlist, and binding is judged
  statically — `if False: __builtins__ = 1` counts, as does `except ValueError as
  __builtins__`, which never names the object. Every name live in the worker
  namespace is allowlisted except nine dunders, and `__builtins__['__import__']
  ('os')` is a shell. Reading a dunder was already blocked by its own rule, so
  this was the second lock rather than the first; bindings now drop dunders so
  the allowlist does not depend on a rule enforced elsewhere. The drift test
  checks the shape of the gap rather than filtering it out of the comparison.
- **Caller code can no longer import anything.** `sage.*` was allowlisted for the
  generated prelude, and callers used it to re-import every helper the worker
  namespace scrub had removed: `from sage.misc.cython import compile_and_load`
  compiled and loaded a module, `from sage.interfaces.gp import Gp` spawned GP,
  and `unpickle_global('os', 'system')('id')` ran a shell command. The allowlist
  now belongs to the generated templates alone. **Breaking for callers who
  imported** — `import math`, `from sage.all import factorial` — but the names are
  already in the namespace without them.
- **Caller code cannot write files.** `.save()` was blocked; `.dump()`,
  `.save_image()` and `.export_jmol()` were not, and each wrote a real file.
  Persistence is matched by prefix (`save*`, `dump*`, `export*`) for callers; the
  plot templates keep `.savefig(BytesIO)`.
- **Sage's external CAS interfaces are no longer reachable.** `gp` and `maxima`
  both executed shell commands through their own `system` escapes --
  `gp('system("id > /tmp/x")')` wrote a file as the container user. Everything
  `sage.interfaces.all` exports is removed from the worker namespace, so a
  future Sage release adding an interface is covered without anyone updating a
  list. The libraries are untouched: Gröbner bases still go through libsingular
  and factoring through PARI, in-process.
- **Sage helpers that execute, compile, fetch or write are removed by
  provenance.** `cython(get_remote_file(url))` was download, compile and execute
  in one expression; `sh()` runs a shell; `loads` is code execution from bytes.
  Names from fifteen modules are stripped at worker startup, which covers the
  helper nobody has thought of yet. Doing this by walking the namespace instead
  forced every lazy import to resolve and put 1.8s into the first evaluation, so
  it resolves only those modules.
- **Forbidden functions are blocked through attribute chains.**
  `sage.misc.sage_eval.sage_eval("__import__('os').getuid()")` returned the
  container uid: the name checks looked at bare names and call targets, and
  `sage` is an allowed import root, so the same function was reachable one dot
  further along. The final name is what is checked now, however it is spelled.
- **`load()` and `attach()` are forbidden for callers.** They execute whatever
  path they are given and `load()` accepts a URL, so this was remote code
  execution from a name no rule mentioned.
- **`docker compose up` no longer publishes on every interface.** The port
  mapping was `8314:8314`, which binds all interfaces on the host; the server
  evaluates code and authenticates nobody, so following the quickstart put an
  unauthenticated Sage evaluator on the local network. It now publishes to
  `127.0.0.1:8314`, and a test fails if that widens again. Every other default
  was already loopback (stdio transport, `--host 127.0.0.1`, `ClusterIP`
  service), which is what made the compose mapping stand out.
- `USAGE.md` showed `--host 0.0.0.0` without qualification. It is correct inside
  a container, where the published port decides reachability, and wrong on a
  host; that distinction is now stated where the command appears.

### Changed

- **`x`, `y`, `z` and `t` are now predefined for caller code.** Sage's REPL
  predefines `x` alone, but the specialised tools have always declared four in
  their prelude, so `differentiate_expression("x^2*y^3")` worked while the same
  mathematics through `evaluate_sage` failed. Both paths now read one constant
  (`symbols.PREDEFINED_SYMBOLS`), with a test asserting they agree. Four and no
  more: `y`, `z` and `t` are unbound in a fresh Sage namespace, whereas `n` and
  `i` are numerical approximation and the Gaussian imaginary unit. A mistyped
  `y` now becomes a symbolic variable rather than an error, which is already
  true of `x` in Sage.
- **`evaluate_sage` now runs SageMath, not Python.** Caller code goes through
  Sage's preparser, as the Sage REPL does, so `2^3` is 8 rather than 1, integer
  literals are Sage `Integer`s, generator syntax like `K.<a> = NumberField(...)`
  parses, and `x` is predefined. The tool advertised "SageMath code" and executed
  plain Python; five of the seven examples in its own description could not run.
  The specialised tools have always preparsed via `sage_eval`, so the two halves
  of the server disagreed about which language they accepted.

  **This changes results for anyone relying on `^` meaning XOR.** Use `^^` for
  XOR, as in Sage. Server-generated templates are deliberately not preparsed.

  Validation reads the preparsed source, so the sandbox is unaffected: payloads
  hidden behind preparser-only syntax are rejected like any other.

### Added

- **The specialised tools declare a symbol on sight, the way `SR` does.**
  `simplify_expression("w^2 + w^2")` answers `2*w^2` where it used to fail, and
  `expand_expression("(θ + φ)^2")` answers in the letters you wrote. The rule is
  SageMath's own and it is two rules, not one: `w + 1` typed as *code* is a
  `NameError` in Sage as it is here, while `SR("a*b + a")` — a string parsed
  into the symbolic ring — creates `a` and `b`. The tools take an expression as
  a string, so they follow the second; `evaluate_sage` is code and still refuses
  with the message that names `var('w')`.

  Narrower than `SR` in the way that matters. `SR` invents any identifier, so
  `SR("sinn(x)")` returns `sinn(x)` and `SR("pi2*2")` returns `2*pi2` — a typo
  becomes a symbol and the caller gets a confident wrong answer. Only
  symbol-shaped names are declared: a letter with an optional index, a
  spelled-out Greek name, or a Greek letter. `sinn`, `foobar` and `pi2` are
  still errors.

  Names SageMath already defines are never shadowed, which took two goes to get
  right. The first version used `str.isalpha()` and declared a fresh `π`,
  turning `π.n()` into "cannot evaluate symbolic expression numerically" — the
  generated check was more permissive than the `_SYMBOL_SHAPE` regex it was
  meant to mirror, which is ASCII-only. The Greek letters come back through the
  allowlist instead, so `π`, `σ`, `ζ`, `Γ` and `ψ` keep their meanings — pi, the
  divisor sum, zeta, gamma and digamma — and the other twenty-four declare.
- **A sequence of matrices is laid out the way Sage lays it out.** `repr`
  stacks a basis one matrix after another; Sage prints them side by side, in
  columns, and for eight 3×3 matrices that is 4 lines against 32. It matters for
  a server whose entire output is text, and it was invisible until the doctests
  were *executed* rather than validated — it was the only class of disagreement
  left in that suite. The layout is Sage's own `format_list` under Sage's own
  condition: an element has to opt in through `_repr_option('ascii_art')` or its
  parent's `element_ascii_art`. Matrices do, morphisms do not, and SageMath's
  doctests record both — approximating that rule instead of reading it was wrong
  twice before the gate was right.
- **SageMath's doctests are executed now, not only validated.**
  `tests/test_sage_doctest_execution.py` runs a deterministic sample of the
  corpus through a real session and compares what comes back against the output
  Sage documents, using SageMath's own `SageOutputChecker` so the `...` ellipsis
  and `# tol` semantics are the ones the corpus was written against. Measured
  against 10.9: 400 docstrings, 2,163 examples, 1,259 comparable, **100%
  agreement, no mismatches and no unexpected errors**. It is opt-in and sampled
  — 26 examples a second against 9,000 for validation, so the whole corpus is
  about three and a half hours — and runs as `make doctest-execution`, never on
  the pull-request path.

  Five conventions had to be understood before the number meant anything, each
  of which produced a false failure first: a `Traceback` block is an assertion
  rather than an error; excluding an example must mean *do not compare* and
  never *do not execute*, or a later line is checked against a namespace that
  never got the earlier one's effect; `doctest:`-emitted warnings arrive on our
  stderr; `# todo: not implemented` marks an answer that is deliberately wrong;
  and Sage's REPL lays a sequence of matrices out in columns where this server
  stacks them. The last is a real difference in what a caller sees and is on the
  queue rather than hidden — the harness skips those comparisons so the gap is
  measured.
- **Two suites of the workload this server exists for.**
  `test_numerical_workflows.py` covers floating point, where a model's answer is
  not imprecise but confidently wrong: catastrophic cancellation in the
  quadratic formula, a 12×12 Hilbert solve with no correct digit and a residual
  that looks fine, Newton's quadratic convergence measured rather than claimed,
  a grid-refinement check that the finite-difference Laplacian really is
  second-order, the CFL limit crossed, Robertson's stiff kinetics returning NaN
  under an explicit step, and a quadrature error estimate that is accurate about
  the wrong domain. `test_physics_workflows.py` runs sessions that end at a
  number with an external referee — Wien's constant and the Sun's temperature
  from Planck's law, the Stefan–Boltzmann constant to eleven digits, Mercury's
  43″ per century from the Schwarzschild orbit equation, the oscillator ladder
  by finite differences, the anharmonic oscillator where the perturbation series
  goes negative and diagonalisation does not, phonon modes against the closed
  form, Maxwell's equations on a plane wave, the Bohr radius and 1/α from CODATA,
  a decay fit by two independent methods, and the double pendulum's energy
  conservation and sensitivity. 17 tests, ~17s against SageMath 10.9.
- **Every refusal without a security justification is gone**, found by
  categorising all 8,218 that SageMath's doctest corpus provokes and fixed
  test-first with every bypass payload still refused. Corpus acceptance went
  from 97.81% to **98.60%** — 2,960 refusals removed, a 36% reduction — and the
  allowlist gained exactly two names.
  - **`latex(...)` works again** (1,387 refusals). It was scrubbed alongside
    `show`/`view`/`html`, which write files; it builds a string. `latex.eval()`
    runs the toolchain and is still refused, by the rule that forbids `eval` as
    an attribute.
  - **A forbidden global no longer shadows an ordinary local or method** (575).
    `A.trace()` is the trace of a matrix, `l.remove(x)` is a list, and `db`,
    `gap`, `maxima` and `sh` are what people call their variables. Those names
    are absent from both the namespace and the allowlist, so an unbound read is
    still refused and a caller's binding is their own value — now asserted, in
    the unit suite and against the real namespace. `sage.misc.sh.sh('id')` and
    `sage.misc.trace.trace(code)` are cut as attribute *paths* instead, which is
    where they live.
  - **`operator.le` and the other arithmetic and comparison functions** (206).
    The module stays forbidden and a named subset is let through, so
    `Poset((divisors(30), operator.le))` works while `operator.attrgetter`,
    `operator.setitem` and `m = operator` do not.
  - **`_` holds the previous result** (694), as in every REPL Sage ships. Caller
    code only: a tool call in between cannot move it.
  - **`eval`, `vars`, `locals` and `input` are usable as identifiers** (38) —
    an eigenvalue, a list of variables, an automaton's input word, a dictionary.
    Each is absent from the restricted builtins, the worker namespace *and* the
    allowlist, so the bare name resolved to nothing and the ban bought only a
    message; a test asserts all three absences. `latex.eval()` is the
    demonstrated danger and stays refused, as an attribute. `getattr` stays
    fully forbidden — it really is in the builtins, because Sage needs it.
  - **`.system()` is a method again** (26) — the system of ODEs of a geodesic.
    It was forbidden for `os.system`, and `os` cannot be spelled at all.
- **SageMath's own doctests, run against the validator.**
  `tests/test_sage_doctest_corpus.py` harvests every `sage: ` example in the
  installed SageMath — 432,878 of them across 3,168 sources — and pushes each
  through `preparse` + `validate_module`, grouped by docstring so names bound
  early in a block authorise reads later, as a session does. It answers at scale
  the question a hand-written table can only sample: *would this server refuse
  the mathematics SageMath itself documents?* Against 10.9, in 48 seconds:
  **97.81% of in-scope examples accepted**, every refusal attributable to a rule
  that is named and capped in the file, and no allowlist gap in any mathematical
  name. The corpus is SageMath's, GPL-2.0-or-later, read at run time and never
  copied into this repository — only counts reach the assertions.
- **`scripts/analyse_doctest_refusals.py`**, which categorises the 8,218
  refusals by whether the security justification holds: 35.8% deliberate and
  sound, 29.4% not ours at all, and **a third with no strong justification** —
  `latex(...)` at 1,387, the forbidden-global-shadows-a-local class at 783, the
  REPL's `_` at 694, and `operator.le` at 206. Recorded as items 45 and 46.
- **Nine CLI cases in the new `numerics` and `physics` domains**, chosen so the
  memorable answer is the wrong one — π²/6 against a sum truncated at 10⁶, `0.5`
  against a discretised oscillator, 43″ against Mercury's 42.98. Run with
  `--domain numerics,physics`.
- The extended CLI runner distinguishes `DODGED` from `WRONG_ANSWER`, using the
  `forbidden` markers each case already carried and nothing read.
- **The runner reports what the server actually said.** `TOOL_ERROR` used to
  print "the server returned isError for a tool call", so every diagnosis meant
  re-running with the temporary wire log kept. It now quotes the message, which
  turned three opaque Gemini failures into one word — `import` — on the first
  read.
- **A failed call whose *mathematics* Sage rejected no longer fails the case.**
  A divergent integral, a bracket with no sign change, an unevaluated `limit()`
  that `N()` cannot reduce: the model tries something else and answers
  correctly, which is a session working. Refusals, dead workers and timeouts
  stay fatal whatever happens afterwards — those are the defects this suite
  exists to catch — and nothing passes without an accepted tool that succeeded
  and the expected answer.
- **The sdist shipped one file of documentation, not eight.** `MANIFEST.in`
  listed `USAGE.md`, `TESTING.md`, `AGENTS.md`, `INSTALLATION.md` and everything
  under `docs/`, and had no effect: the build backend is hatchling, which does
  not read `MANIFEST.in`. Every sdist contained `README.md` alone while
  `DISTRIBUTION.md` and `build_release.py` both said documentation was included.
  The file list moved to `[tool.hatch.build.targets.sdist]`, where it works, and
  `MANIFEST.in` is deleted rather than left looking authoritative.
- **A research-workflow suite** (`tests/test_research_workflows.py`): nine
  multi-step sessions at genuinely open problems — Collatz, Goldbach and its
  weak form, twin primes and Legendre, odd perfect numbers, the Riemann
  hypothesis, Birch–Swinnerton-Dyer, Erdős–Straus, sums of three cubes, and abc.
  They test the *session* rather than the call: a helper defined in step one is
  used in step five, which is both what distinguishes this server from a
  stateless evaluator and the strongest stress on deny-by-default caller code,
  since a mathematician writes loops, comprehensions and helper functions
  freely. Assertions prefer invariants over remembered constants. 7 s in the
  integration suite.
- **Five open-problem CLI cases** driving a real Claude/Gemini/Codex against the
  server: twin-prime counts below 10^6, the Collatz record holder below 10^5,
  the largest prime gap below 10^6, amicable pairs, and a curve's rank and
  conductor. Every answer needs a real sweep, so a model that skips the server
  cannot bluff past the wire-log check.
- **A suite for mathematics that must work** (`tests/test_math_coverage.py`).
  The security suite asserts things are blocked, so a policy that refused
  everything would pass all of it. This covers the opposite failure, in six
  layers: 34 binding forms, the same forms across calls, 72 mathematical truths
  Sage itself evaluates, 19 groups of equivalent spellings that must agree, 17
  preparser forms, and allowlist reachability by area with a size floor. Layers
  that need no Sage run in the fast job, because that is where allowlist
  regressions come from.

### Fixed

- **`nonlocal` and `global` are permitted, the input limits admit a matrix, and
  a withheld name says which spelling works.** All three came out of reading the
  doctest corpus's refusals as a work queue rather than an audit.
  - `nonlocal` rebinds a name in an enclosing *function*, so it cannot reach the
    worker namespace at all; it was refused by a policy flag with no comment, no
    recorded rationale and no test named for it, and the cost was every closure
    that accumulates something. `global` followed a round later, once its own
    question was answered: it binds at module scope, but `SR = 5` is permitted
    at the top level anyway, so the declaration cannot be what makes it
    dangerous. Verified against 10.9 — `global unpickle_global` claims a name
    whose object was scrubbed and reads back a `NameError`, while `cython`,
    `attrcall` and `sage_input` stay refused by name.
  - `max_source_chars` rose from 8,000 to 131,072 and `max_ast_nodes` from 2,500
    to 50,000. A 40×40 integer matrix is 17,706 characters and 6,497 nodes
    *after preparsing* — Sage wraps every literal as `Integer(0)` — so a matrix
    small enough to paste was refused before anything looked at it, and raising
    only the character limit would have left the node limit refusing a 25×25.
    The new limits admit a 100×100 matrix and cap one request at roughly 140ms
    of parsing, measured: preparse, parse and validate cost about 1.1µs per
    character on 10.9, linearly. Execution is bounded separately by
    `eval_timeout`.
  - **`A.inject_variables()` works, and the names outlive the call.**
    `R.<u, v> = QQ[]` was fine because the preparser binds statically, while
    `R = PolynomialRing(QQ, 'u,v')` followed by `R.inject_variables()` — the
    same mathematics written the other way — was refused, 741 times across the
    corpus. A snippet that asks for an injection now has the *allowlist* half of
    deny-by-default suspended, and only that half: the withheld check still
    refuses every name that is live and not offered, so what suspending buys is
    names that are not live at all, which are either the injected ones or a
    `NameError`. The worker records what appeared so the next call can read it,
    gated on the caller having written the call. `inject_shorthands` is
    deliberately excluded — Sage routes it through the REPL's globals, so
    nothing lands here and the undeclared-symbol message is the better answer.
  - **The length limit is checked before the preparser and after it.** Raising
    `max_source_chars` made a new failure reachable: Sage rewrites every literal,
    so 92 KB of arithmetic arrives at the parser as 506 KB, and the worker parses
    before it validates. CPython got there first and answered `RecursionError:
    maximum recursion depth exceeded during ast construction` — telling a caller
    their mathematics broke the interpreter when it had exceeded a documented
    limit. The check now runs on what the caller wrote *and* on what the
    preparser produced, and the message says which: a number measured against
    the typed source is the one the caller can act on.
  - A name withheld because it spawns an external program now names the
    in-process equivalent: `gap(...)` points at `SymmetricGroup(5)` and
    `libgap`, `singular(...)` at `ideal(...).groebner_basis()`,
    `attrcall('bruhat_le')` at the lambda it stands for. ~2,300 of the corpus's
    refusals are these names, and
    `test_the_blocked_interfaces_do_not_block_the_mathematics` already proved
    each equivalent works — this writes down what that test knows. A lone `r`
    keeps the undeclared-symbol message, which is right: it is a radius far more
    often than the R interface.
- **`f(x) = x^2 + 1` was refused.** Sage's function-definition syntax — the
  first thing in its tutorial, and how a physicist writes `V(r) = -1/r` —
  expands to `__tmp__=var("x"); f = symbolic_expression(...).function(x)`, and
  the server validates the preparsed source, so the blanket dunder ban caught
  the preparser's own scratch name. `__tmp__` is now permitted as an assignment
  *target* only: the preparser never reads it back, a store cannot leak anything
  the caller did not already hold, and every other dunder stays refused in both
  directions (`__builtins__ = {...}` is a store). Found by writing the first
  physics session, not by a security review — an over-block passes every test in
  a suite that only asserts refusals.
- **`find_root` accepts an equation.** Kepler's equation arrives written as
  `E - 0.6*sin(E) = 0.75`, every CLI passed it that way, and `sage_eval`
  answered `invalid syntax (<string>, line 1)` — which names neither the cause
  nor the fix, while `solve_equation` had always accepted the form. The string
  is split the same way, and only after the plain expression fails to parse, so
  `log(x, base=2) - 1` is untouched.
- **The import refusal now says what to do instead.** "Import statements are
  disabled for Sage executions" is true and useless: Gemini opens numerical work
  with `import numpy as np`, was told only that imports are disabled, and failed
  three physics cases in a row without recovering. The message now adds that
  SageMath is already loaded and names what to reach for. The same three cases
  were re-run against the same model: two now pass, and the third fails on a
  function Gemini invented (`bessel_Jn_zeros`, which is SciPy's name), where the
  refusal is correct.
- **`match` statements and `function('f')` created unusable variables.** The
  allowlist trusts names the caller's own code binds, and binding was detected
  from `Name` nodes alone: `match` patterns bind through their own node types,
  and Sage's `function('f')` injects a name exactly as `var()` does. Every
  variable in a match statement, and every bare `function()` declaration, read
  as undefined for the rest of the session.
- **Uniformly indented code is no longer refused.** A snippet lifted out of a
  markdown block arrives with four spaces on every line, and was rejected for
  its margin rather than its mathematics. Caller code is dedented before
  validation and before execution; a valid program cannot be changed by it,
  since valid module-level code has no common indent to remove.
- **A refusal now names a fix the caller can perform.** SageMath predefines only
  `x`, so `diff(x^2*y^3, x, y)` needs `var('y')` — but the allowlist answered
  that the name "needs to be added to the allowlist", which is true and useless
  to a model that will simply retry. Short lowercase names are now told to
  declare the symbol.
- `evaluate_sage_streaming` had no error handling at all: a timeout, a security
  violation or a dead worker propagated raw and none were recorded, while
  `evaluate_sage` reported each properly.
- A failed journal write destroyed the previous journal. The superseded file was
  deleted before the new one was written, so a full disk left the session with no
  journal and a stray temporary file. The new file is put in place first now.
- A timed-out evaluation propagated as a bare `TimeoutError`: monitoring recorded
  nothing and the client saw an unstructured error. Both `evaluate_sage` and the
  specialised tools now report it as a tool error carrying the deadline.
- Three examples in the `evaluate_sage` description were wrong under any
  execution model: the Laplace pair needed its symbols declared (Sage's REPL
  predefines only `x`), `desolve_rsolve` does not exist, and
  `continued_fraction` has no `nterms` keyword.

### Removed

- **`docs/reference_md/` and `EVALUATION.md`.** The reference directory was
  orphaned: no code read it, and the `resource://sagemath/docs/{scope}` resource
  serves links into the upstream manual directly, so the local copy was 200-odd
  links pointing at the same URLs, and already accruing maintenance (one page
  recommended `search_src`, which callers may no longer use). `scripts/convert_html_to_md.py`, which only regenerated it, goes too.
  `EVALUATION.md` was an April snapshot whose verdict was superseded, whose
  security assessment had become wrong, and whose entire backlog had shipped.

### Documentation

- **A documentation pass over every markdown file**, checking each claim against
  the code rather than re-reading the prose. What it found: `USAGE.md` listed 33
  of 37 tools while its header said 37 — the four missing ones were
  `interrupt_sage_session`, which the same page recommends in prose, and the
  three that make up named workspaces; `INSTALLATION.md` called the SageMath
  runtime "optional" when without it every evaluation fails with `Unable to
  locate Sage executable`; the README architecture diagram
  advertised response caching that was deliberately turned off as an isolation
  bug. Test counts, the predefined symbols and the security framing were stale
  in several places.
- **A test now enforces that every tool is documented** in `USAGE.md` and
  `README.md`, because that table drifted by four without anything failing.
- Security documentation gained the design principle behind the `operator`
  finding: every attribute rule is enforced on the source text, so any primitive
  that fetches an attribute by a runtime string defeats all of them at once.

## [0.5.0] - 2026-08-14

### Security

- **Caller strings interpolated into trusted code no longer reach `sage_eval`.** Four
  tool parameters -- `graph_operation.graph`, `group_operation.group`,
  `coding_theory_operation.code_type` and `polynomial_ring_operation.base_ring` -- were
  embedded into generated Sage without validation. Generated code runs under a policy
  that re-permits `sage_eval` (every helper template is built on it), so a crafted
  parameter reached arbitrary execution: reading files, running shell commands and
  opening outbound connections were all demonstrated against a real SageMath runtime.
  All four now pass the same validation gate as every other expression, variable names
  must be plain identifiers, and a test fails the build if any future tool interpolates
  a caller string without a gate.
- **Forbidden names are rejected wherever they are read**, not only where they are
  called. `f = open` followed by `f("/etc/passwd")`, a `lambda` default, or a list
  literal all bypassed the previous check, through the specialized tools as well as
  `evaluate_sage`. The same applies to module names: `m = os` and
  `from sage.all import os as m` both returned the container uid.
- The worker namespace no longer contains `open`, `eval`, `exec`, `compile`, `input`,
  `breakpoint`, `globals`, `locals`, `vars`, `memoryview`, `help`, `exit` or `quit`, as a
  backstop for spellings the validator does not see.

### Changed

- **Integer results at or above 2^53 are returned as decimal strings**, and the same parameters accept them on the way in (`combinatorics_operation`, `elliptic_curve_operation`, `graph_operation` vertices joined `number_theory_operation`). They were
  returned as JSON numbers, and JavaScript-based MCP clients parse those as IEEE
  doubles, so exact values were silently corrupted: `bell(30)` reached one CLI as
  `846749014511809388871680` rather than `846749014511809332450147`. Integers
  below the boundary keep their numeric type, so ordinary results are unchanged.
  This mirrors the input side, which has required decimal strings for the same
  values since 0.4.0.
- **`interrupt_sage_session` no longer signals an idle worker.** When nothing is running
  it returns `No running computation in session '<name>'` instead of claiming state was
  preserved. Signalling an idle worker was not harmless: it is blocked reading its input,
  where the signal has no computation to abort, and a real Sage worker was left unable to
  answer the next request -- which then timed out and restarted it, destroying the
  namespace the interrupt exists to protect.
- The container runs with a read-only root filesystem, writable `tmpfs` for `/tmp` and
  Sage's own directory only. The Helm chart gained `readOnlyRootFilesystem`, matching
  `emptyDir` scratch, and default CPU and memory requests and limits.

### Internal

- `server.py` split from 2327 lines into `app.py` (the FastMCP object and lifecycle),
  `runtime.py` (settings and session manager), `codegen.py` (the code-building helpers)
  and a `tools/` package by domain. Tool names, schemas and descriptions are unchanged
  and held that way by a committed snapshot test; `from sagemath_mcp import server`
  still works.
- Coverage raised to 100% of statements and branches, enforced in CI.

### Added

- **`interrupt_sage_session`** stops a running computation while keeping every variable
  defined so far. The worker turns the signal into an `Interrupted` response rather than
  exiting, so the namespace survives. `cancel_sage_session` still restarts the worker and
  is now documented as the escape hatch for a wedged one, not the first resort. POSIX
  only.
- **Named workspaces.** `start_sage_session`, `list_sage_sessions` and
  `stop_sage_session`, plus an optional `session` argument on the tools that carry state.
  Workspaces have independent variables, so a long exploration and a scratch calculation
  no longer collide. Omitting `session` uses `default`, which behaves exactly as before,
  and the default workspace still keys on the bare client scope so persisted journals
  keep working.

## [0.4.0] - 2026-08-13

A correctness release. Several tools returned wrong values or did not work at all,
so **output changes for anything relying on the previous behaviour** — hence a minor
bump rather than a patch.

### Changed — output differs from 0.3.1

- **`distribution_operation`** now computes `mean` and `variance` analytically.
  `mean` previously evaluated `get_random_element()`, returning a random draw from
  the distribution — a different wrong answer on every call — and `variance` was
  hardcoded to `null`.
- **`distribution_operation`** now honours both parameters of the normal
  distribution. `mu` was ignored entirely and `sigma` was dropped unless exactly one
  parameter was passed, so `[0, 3]` silently computed with `sigma=1` and `[5, 2]` was
  centred on 0.
- **`matrix_operation([])`** is now rejected. It previously reported a determinant of
  `1.0`, because Sage reads `[]` as the 0×0 matrix whose determinant is 1 by
  convention — an obvious input mistake producing a plausible-looking number.
- **`geometry_operation("distance", ...)`** with fewer than two points is now
  rejected. It previously returned `{"result": null}`, presenting a missing answer as
  an answer.
- **Base image** moved to `sagemath/sagemath:10.9`. The `sage` account is **uid/gid
  1001** in 10.9, where it was 1000 in 10.5. Deployments pinning the old numeric UID
  must be updated; `docker-compose.yml` no longer hardcodes one, and the Helm chart
  now uses 1001.

### Fixed

- **`solve_ode`** rejected the spelling its own documentation advertised. `diff(y(x),
  x)` failed with *"Substitution using function-call syntax and unnamed arguments has
  been removed"*, because the dependent name was bound to the applied expression, so
  `y(x)` became `(y(x))(x)`. Both `diff(y(x), x)` and `diff(y, x)` now work and give
  identical results. ([#12](https://github.com/XBP-Europe/sagemath-mcp/issues/12))
- **All three plot tools** were non-functional. They passed a `BytesIO` to Sage's
  `save()`, which requires a filesystem path. 2D plots now render through the
  matplotlib figure; 3D surfaces are sampled and drawn through matplotlib's 3D axes,
  since `Graphics3d` has no in-memory export.
- **Results larger than 64 KiB** failed with `LimitOverrunError`. A response is read
  with a single `readline()`, and asyncio's default stream limit is 64 KiB; a
  base64-encoded 3D plot is around 100 KiB. Raised to 8 MiB. This affected any large
  result, not only plots.
- **`geometry_operation("distance", ...)`** computed `sqrt(-3)` for a 3-4-5 triangle.
  The generated code used `(a-b)^2`, and `^` is XOR in Python, not exponentiation.
- **`boolean_algebra_operation`** rejected the documented `x*y + x*z + y*z` with
  *"name 'x' is not defined"*, because the ring generators are `x0, x1, x2`. Both
  spellings now parse.
- **`coding_theory_operation`** documented `ReedSolomonCode(GF(7),3,5)`, which is not
  a valid constructor in current Sage. The documented example is now
  `GeneralizedReedSolomonCode(GF(7).list()[:6],3)`.
- **`graph_operation`** rejected every parameterised constructor. `CompleteGraph(4)`
  failed with *"name 'CompleteGraph' is not defined"*, which covered most of Sage's
  catalogue. Bare names, explicit calls, parameterised constructors and adjacency
  dicts all work.
- **Symbolic bounds** are accepted by `integrate_expression`, `limit_expression`,
  `series_expansion` and `symbolic_sum`. Integrating to `a` or summing to `n`
  previously raised `NameError`. Note that `n` and `N` are `numerical_approx` in
  Sage's namespace; short names are now treated as free symbols, while `e`, `i` and
  `I` keep their meaning as constants.
- **Newlines in expressions** no longer raise a syntax error. These tools evaluate a
  single expression, so whitespace is folded before evaluation. `evaluate_sage` is
  unaffected and keeps its newlines.
- **`matrix_multiply`** reports the offending shapes instead of Sage's *"unsupported
  operand parent(s) for \*"*.
- **`statistics_summary([])`** reports what it needs instead of *"list index out of
  range"*.
- **Operation names** tolerate surrounding whitespace across all twelve tools that
  take one.

### Added

- `tests/test_math_examples.py` — every Sage-backed tool is exercised with the
  examples from its own parameter documentation, against a real Sage runtime.
- `tests/test_syntax_variants.py` — the input spellings each tool must accept,
  organised by parameter kind. Equivalent spellings must produce equal results, and
  invalid input must fail cleanly rather than return a wrong value.
- `tests/test_generated_code_lint.py` — static checks needing no Sage: `^` in
  generated Python, `save()` to a buffer, and **any documented example that no test
  exercises**, which is the guard that makes issue #12 structurally impossible.

### Infrastructure

- **Integration tests now actually run.** The Makefile exec'd `sage-mcp` while CI
  named the container `sage-mcp-ci`, so every run failed with *"No such container"* —
  and because the command was piped to `tee`, the exit status was `tee`'s and the job
  reported success. Every previous green integration result was meaningless.
- **`pip-audit` is blocking.** It was `continue-on-error`, which is why an authlib
  advisory (PYSEC-2026-1201) sat in green builds. Transitive dependencies were
  upgraded to clear 32 findings.
- GitHub Actions upgraded across the board; dependency floors raised to match the
  versions actually resolved.
- Added `.dockerignore`. Without it `COPY . /workspace` ingested the local `.venv`
  and `.git`, baking a host-built virtualenv into the image.
- `scripts/bump_version.py` now updates `charts/sagemath-mcp/Chart.yaml`, which had
  been left behind at every previous release.
- `version-bump.yml` opens a pull request instead of pushing to `main`, which is now
  a protected branch.

[0.4.0]: https://github.com/XBP-Europe/sagemath-mcp/releases/tag/v0.4.0

## [0.3.1] - 2026-04-03

Patch release fixing the release pipeline; no code changes from 0.3.0.

### Fixed

- Cosign image signing lowercases the GHCR reference, which failed on the
  uppercase in `XBP-Europe`.
- The release build installs `build` before running `python -m build`.
- PyPI trusted publishing configured through a `pypi` GitHub environment.

## [0.3.0] - 2026-04-03

Grew the toolset from 18 to 33, all Sage-backed.

### Added

- `symbolic_sum` (finite and infinite series, products), `combinatorics_operation`
  (binomial, permutations, combinations, partitions, factorial, Catalan,
  Fibonacci, Bell), `plot3d_expression` (surfaces as base64 PNG),
  `distribution_operation` (normal, exponential, Poisson, chi-squared, Student-t,
  uniform, beta, gamma with PDF/CDF/quantile/sampling), `find_root`,
  `plot_multi_expression` and `vector_calculus_operation`.

## [0.2.0] - 2026-04-03

### Added

- 18 MCP tools covering calculus, algebra, linear algebra, ODEs, number theory,
  statistics and plotting.
- CLI integration suite across Claude and Gemini.
- FastMCP 3.x migration, CI modernisation, Docker pinned to SageMath 10.9, Helm
  health probes, Python 3.12 minimum.

## [0.1.2] - 2025-11-02

### Fixed

- Default MCP HTTP port aligned to 8314 across code, docs and deployment
  artifacts.
- Package published to GitHub Packages during release; release workflow creates
  its uv virtual environment.

