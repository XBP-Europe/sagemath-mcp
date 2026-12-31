"""FastMCP server exposing SageMath as a stateful tool."""

from __future__ import annotations

import argparse
import logging
import time
from typing import TYPE_CHECKING, Any

from fastmcp.exceptions import ToolError  # noqa: F401 - re-exported for callers and tests

from . import (
    __version__,
    runtime,
    tools,  # noqa: F401 - imported for its registration side effect
)
from .app import mcp
from .config import DEFAULT_SETTINGS  # noqa: F401 - part of this module's long-standing surface
from .errors import SageProcessError
from .manager import DEFAULT_SESSION_NAME

if TYPE_CHECKING:
    from starlette.requests import Request
    from starlette.responses import Response

# The tool functions are re-exported here because `sagemath_mcp.server` is the
# documented import surface: the console script, `python -m sagemath_mcp.server`,
# the CLI integration configs and the test suite all reach for it. Importing the
# tools package is what registers them; these names keep the old spelling working.
from .tools.algebra import (  # noqa: F401
    boolean_algebra_operation,
    matrix_multiply,
    matrix_operation,
    polynomial_ring_operation,
    solve_equation,
)
from .tools.calculus import (  # noqa: F401
    differentiate_expression,
    integrate_expression,
    limit_expression,
    series_expansion,
    solve_ode,
    symbolic_sum,
    vector_calculus_operation,
)
from .tools.core import (  # noqa: F401
    calculate_expression,
    evaluate_sage,
    evaluate_sage_streaming,
    expand_expression,
    factor_expression,
    find_root,
    simplify_expression,
)
from .tools.diagnostics import (  # noqa: F401
    check_sage_health,
    lookup_sage_doc,
)
from .tools.discrete import (  # noqa: F401
    coding_theory_operation,
    combinatorics_operation,
    elliptic_curve_operation,
    graph_operation,
    group_operation,
    number_theory_operation,
)
from .tools.plotting import (  # noqa: F401
    geometry_operation,
    plot3d_expression,
    plot_expression,
    plot_multi_expression,
)
from .tools.session import (  # noqa: F401
    cancel_sage_session,
    documentation_resource,
    interrupt_sage_session,
    list_sage_sessions,
    monitoring_resource,
    reset_sage_session,
    session_resource,
    start_sage_session,
    stop_sage_session,
)
from .tools.stats import (  # noqa: F401
    distribution_operation,
    statistics_summary,
)
from .tools.verify import (  # noqa: F401
    verify_claim,
)

LOGGER = logging.getLogger(__name__)

_SESSION_ARG_DESC = (
    "Named workspace to use. Workspaces have independent variables; "
    f"omit for '{DEFAULT_SESSION_NAME}'."
)


# ---------------------------------------------------------------------------
# HTTP health check endpoint (non-MCP, for Kubernetes probes)
# ---------------------------------------------------------------------------


async def health_check(request: Request) -> Response:
    """Liveness: is the server process up and answering HTTP?

    Deliberately shallow. This must not depend on a Sage worker: a liveness
    probe that fails because a computation is wedged tells Kubernetes to kill
    and restart the whole pod, which is the wrong response to a busy backend.
    Readiness -- "can it do mathematics right now?" -- is /ready below.
    """
    from starlette.responses import JSONResponse

    sessions = runtime.SESSION_MANAGER.snapshot()
    return JSONResponse(
        {
            "status": "ok",
            "version": __version__,
            "active_sessions": len(sessions),
        }
    )


# A session key reserved for the readiness probe, so repeated probes reuse one
# warm worker instead of creating a session per call (which would fight the
# idle culler and the session ceiling). It is a normal session otherwise. Its
# `__` prefix is `manager.RESERVED_SCOPE_PREFIX`, which no client key can carry.
_READINESS_SESSION_KEY = "__readiness_probe__"
_READINESS_TIMEOUT_SECONDS = 10.0


async def readiness_check(request: Request) -> Response:
    """Readiness: can the server actually evaluate mathematics right now?

    A TCP connect or the shallow /health both pass while the Sage backend is
    unusable -- a worker that cannot spawn, a Sage install that imports but
    cannot compute. This runs the real path (worker spawn, protocol round trip,
    `1 + 1`) and answers 503 when it cannot, so a Service stops routing to a pod
    whose backend is broken instead of sending it traffic it will fail.
    """
    from starlette.responses import JSONResponse

    from .errors import SageEvaluationError

    backend = "pure-python" if runtime.SETTINGS.force_python_worker else "sagemath"
    started = time.perf_counter()
    try:
        sage = await runtime.SESSION_MANAGER.get(_READINESS_SESSION_KEY)
        result = await sage.evaluate(
            "1 + 1",
            want_latex=False,
            capture_stdout=False,
            timeout_seconds=min(_READINESS_TIMEOUT_SECONDS, runtime.SETTINGS.eval_timeout),
        )
        # Nothing to replay: every probe appended its `1 + 1` to the journal of
        # a session that is never idle long enough to be culled, so it grew
        # by one entry per probe for as long as the server ran -- and with
        # persistence on, it was saved and replayed by the next start.
        sage._code_journal.clear()
        ready = result.result == "2"
    except (SageProcessError, SageEvaluationError, TimeoutError) as exc:
        return JSONResponse(
            {"status": "unready", "backend": backend, "reason": str(exc)},
            status_code=503,
        )
    payload = {
        "status": "ready" if ready else "unready",
        "backend": backend,
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
    }
    return JSONResponse(payload, status_code=200 if ready else 503)


_HEALTH_ROUTE_REGISTERED = False


def _register_health_route() -> None:
    """Attach /health to the HTTP app.

    This used to hunt for a Starlette app among mcp.http_app / _app / app and
    insert a Route into its list. Under FastMCP 3.x http_app is a bound method
    that BUILDS the app, so it has no `routes`, the guard was false and this
    registered nothing at all -- silently, because the whole body sat in a
    try/except pass. The documented health endpoint answered 404 in every HTTP
    deployment, and the Kubernetes probes pointed at it.

    custom_route registers with FastMCP itself, so every app it builds has the
    route. Tested against the built app rather than trusted.
    """
    global _HEALTH_ROUTE_REGISTERED
    if _HEALTH_ROUTE_REGISTERED:
        # main() can run more than once in a process, and each call would add
        # another identical route to every app built afterwards.
        return
    mcp.custom_route("/health", methods=["GET"])(health_check)
    mcp.custom_route("/ready", methods=["GET"])(readiness_check)
    _HEALTH_ROUTE_REGISTERED = True
    LOGGER.debug("Registered /health endpoint")


# Addresses that mean "only this machine". Binding anything else on an HTTP
# transport exposes the evaluator beyond the host.
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "::ffff:127.0.0.1"})


def _exposure_warning(host: str, has_auth: bool) -> str | None:
    """The warning to log for an HTTP bind, or None when the bind is safe.

    Binding a non-loopback host publishes an unauthenticated code evaluator to
    whatever can route to it. Inside a container that is the correct bind -- the
    host maps a loopback-published port to it -- but on a bare host it is a hole.
    Warn unless the bind is loopback, or a bearer token is required.
    """
    if has_auth or host in _LOOPBACK_HOSTS:
        return None
    return (
        f"HTTP transport is binding {host!r} with NO authentication -- anyone who "
        "can reach this address can execute code. This is only safe behind a "
        "loopback-published container port or an authenticating proxy. Require a "
        "token with SAGEMATH_MCP_HTTP_AUTH_TOKEN, or bind locally with "
        "--host 127.0.0.1."
    )


def _host_origin_kwargs(transport: str) -> dict[str, object]:
    """The host/origin protection this transport actually honours.

    Binding to loopback does not keep a browser out, and this server's
    supported posture is local with no authentication -- so there is no second
    line behind it. Without a guard, a request carrying
    `Host: attacker.example` was accepted and the whole chain completed: a page
    served from a domain that rebinds to 127.0.0.1 is same-origin to the
    browser, needs no preflight, and can read the response (REVIEW_ACTIONS 82).

    Strict (`True`), not `"auto"`. Auto validates only when the connection
    ARRIVES on a loopback address, and in the container the README recommends
    it never does: `-p 127.0.0.1:8314:8314` keeps other machines out, but
    Docker delivers the connection to the container's own address, so auto
    validated nothing and a rebinding page completed `tools/call` there
    (REVIEW_ACTIONS 107). Strict still accepts the loopback names and the
    address the connection arrived on, which covers a local client, a pod IP
    and Kubernetes' probes. A DNS name -- an ingress, a reverse proxy, a
    Kubernetes service, a Compose service -- must be listed in
    `FASTMCP_HTTP_ALLOWED_HOSTS`; the Helm chart lists its own.

    **The legacy SSE app ignores the flag.** `create_sse_app` never reads
    `host_origin_protection`, so passing it there installs nothing -- the
    control was silently absent on one supported transport for a day
    (REVIEW_ACTIONS 87). For SSE the same middleware is therefore constructed
    and passed explicitly, with the arguments the streamable path uses, rather
    than trusting a keyword that transport drops on the floor.
    """
    if transport != "sse":
        return {"host_origin_protection": True}
    from fastmcp import settings as fastmcp_settings
    from fastmcp.server.http import HostOriginGuardMiddleware
    from starlette.middleware import Middleware

    # Built by hand, so it reads the allowlists the other transports get from
    # fastmcp's settings (`FASTMCP_HTTP_ALLOWED_HOSTS` and `..._ORIGINS`).
    return {
        "middleware": [
            Middleware(
                HostOriginGuardMiddleware,
                allowed_hosts=fastmcp_settings.http_allowed_hosts,
                allowed_origins=fastmcp_settings.http_allowed_origins,
                mode="strict",
            )
        ]
    }


def main(argv: list[str] | None = None) -> None:  # pragma: no cover - CLI entrypoint
    parser = argparse.ArgumentParser(description="Run the SageMath MCP server.")
    parser.add_argument(
        "--transport",
        choices=["stdio", "http", "streamable-http", "sse"],
        default="stdio",
        help="Transport protocol to use.",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Host for HTTP transports.")
    parser.add_argument("--port", type=int, default=8314, help="Port for HTTP transports.")
    parser.add_argument(
        "--path",
        default=None,
        help="HTTP path when using streamable-http or SSE transports.",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        help="Root logging level (default: INFO).",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(level=getattr(logging, args.log_level.upper(), logging.INFO))

    # PRIVACY.md promises no update checks and no outbound connections, but
    # fastmcp's startup banner asks pypi.org for fastmcp's newest release (at
    # most every 12 hours, caching the answer under its data directory) unless
    # this is "off". Set here rather than through the environment, so a
    # FASTMCP_CHECK_FOR_UPDATES left in a user's shell cannot turn it back on
    # (REVIEW_ACTIONS 111).
    from fastmcp import settings as fastmcp_settings

    fastmcp_settings.check_for_updates = "off"

    # The published image requires Landlock; where the host does not offer it,
    # say so now rather than only in each refused call (review of item 128).
    from . import landlock

    if (problem := landlock.startup_problem()) is not None:
        LOGGER.error(problem)

    transport_kwargs: dict[str, Any] = {}
    if args.transport == "stdio":
        # One client for the life of the process, so the process is its
        # identity. Under fastmcp 4 the transport's session id changes every
        # call, and this is what keeps a stdio client's variables regardless.
        runtime.anchor_to_process()
    else:
        transport_kwargs.update({"host": args.host, "port": args.port})
        # Binding to loopback does not keep a browser out, and this server's
        # supported posture is local with no authentication -- so there is no
        # second line behind it. Without this, a request carrying
        # `Host: attacker.example` was accepted and the whole chain
        # (initialize, initialized, tools/call) completed: a page served from a
        # domain that rebinds to 127.0.0.1 is same-origin to the browser, needs
        # no preflight, and can read the response. Arbitrary evaluation and full
        # result disclosure from a drive-by page (REVIEW_ACTIONS 82).
        #
        # Strict, not "auto": auto validated only connections arriving on
        # loopback, and in a container they arrive on the container's own
        # address however the port is published (REVIEW_ACTIONS 107).
        transport_kwargs.update(_host_origin_kwargs(args.transport))
        if args.path:
            transport_kwargs["path"] = args.path
        _register_health_route()
        has_auth = mcp.auth is not None
        if has_auth:
            LOGGER.info("HTTP bearer-token authentication is enabled.")
        warning = _exposure_warning(args.host, has_auth)
        if warning:
            LOGGER.warning(warning)

    mcp.run(transport=args.transport, **transport_kwargs)


if __name__ == "__main__":  # pragma: no cover
    main()
