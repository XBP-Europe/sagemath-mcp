# Security Policy

## Supported Versions

We currently support the latest released version of the `sagemath-mcp` package. Security fixes will be applied to `main` and backported only when there is a compelling reason.

| Version | Supported |
| ------- | --------- |
| latest  | ✅        |

## Verifying a release

Three badges at the top of the README claim this project signs and attests what
it publishes. Until now none of them said how to check that, which makes a
signature worth roughly what an unchecked signature is worth. The commands
below name v0.19.0, the current release. They were last run end to end against
v0.18.0 (2026-12-30) -- cosign v3.1.3 on both images (3 entries for the primary,
2 for `-passagemath`), the image and wheel attestations, SLSA provenance and
the SBOM -- and are re-run against each release after it publishes.

Use **cosign v3**. The release signs with it, and v3 stores the signature in
the newer Sigstore bundle format. cosign v2 looks for the older layout by default and
reports `no signatures found` for an image that is signed, which reads exactly
like a missing signature (checked 2026-09-24: v2.6.1 fails, v3.1.3 verifies).
If cosign is not installed, its official image works unchanged:
`docker run --rm ghcr.io/sigstore/cosign/cosign:v3.1.3 verify …`.

Keyless Sigstore signatures need the expected signer spelled out. `cosign
verify` without `--certificate-identity*` refuses to run; with a loose pattern
it passes for *any* Sigstore identity, so the regexp below anchors both ends --
the workflow file that is allowed to sign, and `refs/tags/v`, which is the only
ref the release trigger fires on.

```bash
# Container image. Works on a tag or a digest; the signature covers the digest.
cosign verify ghcr.io/xbp-europe/sagemath-mcp:0.19.0 \
  --certificate-identity-regexp='^https://github\.com/XBP-Europe/sagemath-mcp/\.github/workflows/release\.yml@refs/tags/v' \
  --certificate-oidc-issuer=https://token.actions.githubusercontent.com
```

Releases publish four tags: `v0.19.0` (the git ref), `0.19.0` (pin a patch),
`0.19` (track the minor line) and `latest`, each with a `-passagemath` twin for
the amd64+arm64 image. All four point at one digest, which is what is signed,
so the tag you verify through does not matter. `0.19` moves only on a `0.19.x`
release, and security fixes usually ship as a minor release (a fix that refuses
something changes a tool's output, see [SUPPORT.md](SUPPORT.md)), so only
`latest` is sure to follow them.

Expect three entries for the primary image -- the cosign signature, the SLSA
provenance and the SPDX SBOM -- and two for `-passagemath`, which carries no
image SBOM.

SLSA provenance is stored with the repository rather than in the signature, so
it is checked with `gh`, which resolves the digest itself:

```bash
gh attestation verify oci://ghcr.io/xbp-europe/sagemath-mcp:0.19.0 --owner XBP-Europe
gh attestation verify sagemath_mcp-0.19.0-py3-none-any.whl --owner XBP-Europe
```

One attestation covers the wheel, the sdist and the `.mcpb` bundle together, so
verifying any one of the three is enough to place all three in the same build.
Add `--format json` to see the subjects and the signing workflow; `gh` prints
nothing when it is not attached to a terminal, and exits 0, so **read the exit
status, not the output**. A file that was modified after the build fails with a
404: there is no attestation for its digest.

PyPI carries its own PEP 740 attestations, shown per file under *Provenance* on
the release page; `pip` does not check them yet.

None of this tells you the code is safe -- only that the artifact is the one
this repository's tagged workflow built. What it protects against is a
substituted image or wheel, which is the one supply-chain threat a local,
unauthenticated deployment cannot otherwise notice.

## Security Model

Read this before reporting: it decides what counts as a vulnerability here, and
it is not obvious from the outside.

This server **evaluates mathematics that a language model wrote**. Execution is
the product, so "code ran" is not by itself a finding. What matters is where it
ran and what it could reach.

There are five layers, and two of them are boundaries, the container and Landlock:

| Layer | What it is | What it is not |
|-------|-----------|----------------|
| **Caller allowlist** (`allowlist.py`) | A caller may read only the names this server offers -- the mathematical names Sage preloads, safe builtins, and whatever they define themselves. Deny-by-default: an unrecognised name is refused rather than assumed harmless | Derived from today's namespace, so it does not retroactively catch something dangerous already in it |
| AST policy (`security.py`, with the policy in `policy.py`) | Rejects disallowed imports, `eval`/`exec`, dunder access, indirection helpers, forbidden modules and known code-executing Sage helpers | **Not a boundary.** It is a denylist over a namespace thousands of names deep, and it has been bypassed and repaired repeatedly |
| Worker namespace scrub (`scrub_catalog.py`, applied by `_sage_worker.py`) | Removes known code-executing Sage helpers and external CAS interfaces from the worker's initial namespace | A backstop for spellings the policy misses, not a guarantee that Sage exposes no other route to the same capability |
| **Landlock** (`landlock.py`, Linux 5.13+) | The worker and every process it starts may read only what is installed, write only a directory of its own (its home and temporary files, so nothing it writes runs in a later Sage or another worker), open no TCP connection and no UNIX socket, and signal no process outside it, enforced by the kernel (and a seccomp filter for UNIX sockets) | Best effort where the kernel or container lacks it, unless `SAGEMATH_MCP_SECURITY_REQUIRE_LANDLOCK=1` (set in the container images); does not limit UDP, or what the allowed directories hold |
| **The container** | With the supplied configuration: a read-only root filesystem and checkout, dropped capabilities, no new privileges, and deployment-specific resource limits | **This is the process and filesystem boundary.** Run it; it does not itself block network egress or make readable secrets safe |

One property of the AST policy is worth stating plainly, because it decides
whether a finding is interesting: **every attribute rule is enforced on the
source text.** The parent and the attribute are both read out of the AST. Any
primitive that fetches an attribute by a *runtime string* therefore defeats all
of them at once, which is why `attrgetter`, `methodcaller`, `itemgetter`,
`getattr`, `setattr` and `vars` are refused as a class rather than as a list.
`operator.attrgetter("misc.persist.unpickle_global")(sage)` returned the real
function on SageMath 10.9 and was arbitrary code execution. If you find another
way to reach an attribute by a name the parser never sees, that is a finding
even if you cannot yet build a payload from it.

One asymmetry follows from the namespace persisting between calls: **you may
delete what you brought, not what the server provided.** Assigning to a
provided name is fine, because shadowing replaces it with your own value for
as long as you want it -- `Integer = 1` is your `Integer`. Deleting one
removes it, and it stays removed for every later call in that session, so
`del Integer` made `2 + 2` fail (the Sage preparser rewrites every integer
literal to `Integer(...)`) and `del x` removed a predefined symbol. Deleting
your own variables is unaffected, and the refusal names the assignment to use
instead.

The practical consequence: **run the container, and do not expose the port.**
Defaults are loopback throughout — stdio transport, `--host 127.0.0.1`, the
compose file publishing to `127.0.0.1:8314`, a `ClusterIP` service — because
there is **no authentication by default**, which is normal for a locally-run MCP
server and is why it must stay local unless you put something authenticating in
front.

**Loopback alone is not a boundary against a browser, so the server also
validates `Host` and `Origin`.** A local bind stops another machine from
connecting; it does not stop a web page the user is already looking at. A page
served from a domain whose DNS rebinds to `127.0.0.1` reaches this server as
same-origin — no preflight, and the response body is readable — which on the
default configuration meant arbitrary evaluation and full result disclosure
from a drive-by page. Verified against a running server in September 2026:
before the fix, a request carrying `Host: attacker.example` was accepted and
the whole protocol chain completed.

The HTTP transports therefore validate `Host` and `Origin` on every request.
A request is answered when its `Host` is `localhost`, `127.0.0.1`, `::1`, the
address the connection arrived on (a pod IP, which is what Kubernetes' probes
use), or a name listed in `FASTMCP_HTTP_ALLOWED_HOSTS` as a JSON list, for
example `FASTMCP_HTTP_ALLOWED_HOSTS='["sage.example.org"]'`. A deployment
reached by a DNS name — a reverse proxy, an ingress, a Kubernetes or Compose
service name — must list it; the Helm chart lists its own service names and
ingress hosts. A browser origin other than the request's own goes in
`FASTMCP_HTTP_ALLOWED_ORIGINS`.

Through 0.11.0 the check ran in fastmcp's `auto` mode, which validates only a
connection that **arrives** on a loopback address. In a container none does:
Docker hands a connection to the published `127.0.0.1:8314` to the container's
own address. So in the configuration this document recommends, the check
checked nothing, and on 2026-11-28 a request under `Host: attacker.example`
completed a `tools/call` against a running container (`REVIEW_ACTIONS.md`
item 107). This matters more here than it would elsewhere, because running
locally with no authentication is a supported posture — there is nothing
behind it.

**Optional bearer-token auth (opt-in).** For anyone who does front the HTTP
endpoint, setting `SAGEMATH_MCP_HTTP_AUTH_TOKEN=<secret>` requires every MCP
request to carry `Authorization: Bearer <secret>`, compared in constant time and
never logged; the `/health` and `/ready` probes stay open for load balancers. It
is a single shared secret — an API key, not an OAuth server, with no rotation,
scopes or per-user identity — and it guards the **transport**, not the process:
it does not replace the container boundary or TLS, which a real deployment still
fronts. The server does not pass this token in the worker environment, but the
worker and server share an OS identity, so this is not a process isolation
boundary. It is off unless set, and the server logs a warning when it binds a
non-loopback host with no token.

**Workspace handles are bearer credentials, not authentication.** A
`workspace_token` from `start_sage_session` grants access to that one workspace
to whoever presents it; its protection is unguessability, which stops discovery
but not copying or disclosure. It identifies no principal and is never bound to
the transport session id. Treat it as a secret — it is kept out of monitoring,
session listings, error messages, server logs and journal filenames — and, like
everything else here, it assumes a single trust domain: an authenticating
deployment should bind handles to its own authenticated principal on top. A
handle addresses a live in-memory workspace only; it is not durable across a
server restart, and it does not make state shared across instances (route a
client back to the instance that holds its workspace).

## Threat Model

### Assets to protect

- The host, container runtime and Kubernetes node from code executed by a Sage
  worker.
- Files, credentials and environment variables available to the server. A
  read-only mount prevents modification, but it does not prevent disclosure.
  The Sage worker is started with only the variables that run Python and Sage
  (REVIEW_ACTIONS item 112), so a credential in the server's environment is not
  in the process that runs caller code; files the container user can read are.
- The confidentiality and integrity of every MCP session, including saved
  variables, journals, pending requests and cancellation state.
- The integrity of mathematical results. A plausible but silently rounded or
  cross-session result is a security-relevant failure even if no shell is
  reached.
- Service availability and the integrity of release artifacts and dependencies.

### Actors and entry points

The operator who selects the image, configuration, mounts, credentials, network
policy and exposure of the HTTP endpoint is trusted. MCP clients, prompts,
model-generated code and every caller-controlled tool argument are untrusted.
Package and image dependencies are trusted only to the extent that they are
pinned, scanned and obtained from the documented release channel.

Untrusted data enters through direct Sage code, specialised-tool parameters,
session and workspace identifiers, cancellation requests, and the unauthenticated
HTTP transport when it is enabled. Specialised tools are not inherently safer:
their generated templates execute as trusted code, so every caller-controlled
fragment must pass the appropriate literal, identifier or expression validator
before interpolation.

### Trust boundaries and data flow

```text
untrusted MCP client
        |
        v
MCP transport and tool routing  (no authentication in this project)
        |
        v
allowlist + AST validation + namespace scrub  (defence in depth, bypassable)
        |
        v
Sage worker in a hardened container  (process/filesystem boundary)
        |
        +----> explicitly mounted files and injected environment
        +----> network destinations allowed by the deployment
```

The container limits host impact; it is not a confidentiality boundary for data
deliberately passed into it. The supplied Compose and Helm configurations do not
deny outbound traffic. Deployments handling sensitive data must therefore avoid
injecting unrelated secrets and apply an external egress policy. A `ClusterIP`
Service limits ordinary exposure but is not authentication or authorization.

Sessions share one server process while evaluations run in per-session workers.
Session routing, journals, response IDs, timeouts and cancellation paths must all
preserve that isolation. A stale response or journal assigned to another session
crosses a trust boundary.

### Threats and security objectives

| Threat | Objective |
|--------|-----------|
| Generated-code injection | Validate every caller-controlled fragment before it reaches a trusted template; reject rather than guess when syntax is outside the accepted subset |
| Direct shell, file, network, loader, compiler, pickle or external-CAS access | Block known routes in the AST policy and worker namespace, test bypasses against real Sage, and contain any missed route in the hardened runtime |
| Attribute access by a name the parser cannot see | Refuse string-path primitives as a class, since each one defeats every AST attribute rule at once |
| Container or node escape | Run as non-root with a read-only root, dropped capabilities, no privilege escalation, the runtime's default seccomp profile, and current runtime/image security fixes. Docker applies seccomp implicitly; Kubernetes does not, so the chart sets it explicitly |
| Credentials reachable from the sandbox | Mount nothing the server does not need. The chart sets `automountServiceAccountToken: false`, since a read-only root does not stop a bypassed sandbox *reading* a projected API token, and takes the bearer token from a Secret rather than a literal `env` value |
| Session crossover or stale responses | Bind requests, responses, journals and cancellation to the correct session and request identifiers |
| Unauthenticated remote use | Keep listeners local by default; require deployment-provided authentication and authorization before broader exposure |
| Resource exhaustion | Enforce evaluation timeouts and deployment resource limits (Compose supplies PID/memory limits; Helm supplies CPU/memory limits (a PID ceiling on Kubernetes is the node's `podPidsLimit`, not a pod-spec field)); cancellation must release worker and queue resources |
| Incorrect or lossy results | Preserve exact values across Sage, Python and JSON boundaries and fail explicitly when exact transport is impossible |
| Supply-chain compromise | Pin dependencies, keep the lockfile reproducible, scan dependencies and verify signed release images |

### Assumptions and deployment responsibilities

- The container runtime or Kubernetes cluster correctly enforces its isolation
  and security context. A bare `uv run sagemath-mcp` process does not provide
  that boundary.
- Operators do not mount the Docker socket, host devices, writable source trees
  or sensitive paths into the worker. Additional mounts and `envFrom` sources
  expand the impact of a sandbox bypass.
- Operators add network policy or another egress control when the server can
  read confidential data. Loopback binding and `ClusterIP` affect inbound reach,
  not outbound access.
- Authentication, TLS, tenant authorization and audit retention are supplied by
  the surrounding platform when this becomes a shared or remotely reachable
  service. The optional `SAGEMATH_MCP_HTTP_AUTH_TOKEN` bearer token is a single
  shared secret for the transport, not a substitute for that platform.
- The documented image and Sage version are used. A Sage upgrade can add new
  helpers or change namespace provenance and must rerun the full security and
  integration suites before release.

### In scope, and wanted

- Escaping the container, or reaching the host from inside it.
- Reading or corrupting another client's session state; anything that crosses
  between MCP sessions.
- Reaching the filesystem, network or a shell **through a tool's parameters** —
  the specialised tools build Sage code around caller input, and a string that
  escapes that construction is a real finding.
- A bypass of the caller allowlist, the AST policy or the namespace scrub. Not a host compromise on its
  own, but each one is a defect we fix and add a regression test for.
- **Silently wrong mathematics.** Unusual for a security file, but it belongs
  here: a wrong number returned with no error is the worst failure this project
  has, because nothing tells the caller. Integers above 2^53 being rounded by a
  JSON client was exactly this.
- Vulnerable dependencies (`pip-audit` runs in CI and weekly, over the lock and
  over the Sage image's security floors). The package
  itself is linted with Ruff's Bandit rules and type-checked with mypy in CI.

### Expected behaviour, not a vulnerability

- Arbitrary mathematics executing **inside the container**. That is the product.
- No authentication on stdio or a loopback HTTP transport.
- Resource exhaustion inside the configured limits — a long computation is
  bounded by `SAGEMATH_MCP_EVAL_TIMEOUT`, while the deployment must supply the
  appropriate process, memory and CPU limits.
- Anything reachable only after setting `SAGEMATH_MCP_SECURITY_ENABLED=false`,
  which disables the policy by explicit request.
- Exposing the port publicly and then being reached through it.

If you are unsure which side of the line a finding falls on, report it. Getting
the classification right is our job, not yours.

## Reporting a Vulnerability

If you discover a security vulnerability, please report it privately to the maintainers
through GitHub's private vulnerability reporting:

- [Report a vulnerability](https://github.com/XBP-Europe/sagemath-mcp/security/advisories/new) (the repository's **Security** tab →
  **Report a vulnerability**). Only you and the maintainers can see the report.
- Or email: 5gxma24v1@mozmail.com

Please include:

1. A description of the issue and its impact.
2. Steps to reproduce or proof-of-concept code, if available. For a sandbox
   finding, the most useful form is the exact code you sent to a tool, the tool
   and parameter you sent it to, and what came back.
3. Any relevant environment details (operating system, Sage version,
   configuration), and whether you were running the container or a bare install.

Past findings are written up in [`REVIEW_ACTIONS.md`](REVIEW_ACTIONS.md) with the
reproduction, the fix and the regression test for each. It is worth a look before
reporting: it shows the shape of finding this project acts on, and several
categories that are already closed.

We aim to acknowledge reports within **3 business days** and provide an initial assessment within **7 business days**.

## Disclosure Policy

1. We will confirm the issue and determine its scope.
2. A fix will be developed and reviewed. When possible we will coordinate with you regarding timelines.
3. A security advisory will be published once a fix is available, and a new release will be tagged.
4. Credit will be given to reporters unless they prefer to remain anonymous.

## PGP / Encryption

If you prefer to encrypt your report, please request our PGP public key via email. We will respond with the key and next steps.

## Guidelines for Responsible Research

- Do not publicly disclose vulnerabilities before we have had a chance to remediate.
- Avoid accessing or modifying data without explicit permission.
- Never use automated scanning in ways that could impact service availability.

Thank you for helping keep SageMath MCP safe for everyone!
