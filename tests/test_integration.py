import asyncio
import json
import shutil
import time

import pytest
import pytest_asyncio

from sagemath_mcp import runtime, server
from sagemath_mcp.config import SageSettings
from sagemath_mcp.errors import SageEvaluationError
from sagemath_mcp.manager import SageSessionManager
from sagemath_mcp.monitoring import reset_metrics
from sagemath_mcp.session import SageSession

from .conftest import FakeContext

requires_sage = pytest.mark.skipif(
    shutil.which("sage") is None, reason="Sage executable not available"
)


@pytest.fixture(autouse=True)
def unset_pure_python(monkeypatch):
    monkeypatch.delenv("SAGEMATH_MCP_PURE_PYTHON", raising=False)


@pytest_asyncio.fixture
async def real_sage_manager(monkeypatch):
    """A manager backed by the actual Sage worker.

    The shared `sage_manager` fixture forces the pure-Python shim, which is
    right for routing tests and useless for anything asserting Sage semantics:
    tests written against it would have been checking the shim's behaviour while
    claiming to check Sage's.
    """
    manager = SageSessionManager(SageSettings(force_python_worker=False, eval_timeout=90.0))
    monkeypatch.setattr(runtime, "SESSION_MANAGER", manager)
    try:
        yield manager
    finally:
        await manager.shutdown()


@requires_sage
@pytest.mark.asyncio
async def test_real_sage_session_evaluates_expression():
    settings = SageSettings(force_python_worker=False)
    session = SageSession("integration-session", settings)
    try:
        result = await session.evaluate("factorial(5)", want_latex=False, capture_stdout=False)
        assert result.result == "120"
    finally:
        await session.shutdown()


@requires_sage
@pytest.mark.asyncio
async def test_security_violation_keeps_session_alive():
    settings = SageSettings(force_python_worker=False)
    session = SageSession("integration-security", settings)
    try:
        with pytest.raises(SageEvaluationError) as excinfo:
            await session.evaluate(
                "import os\nos.system('echo blocked')",
                want_latex=False,
                capture_stdout=False,
            )
        assert excinfo.value.error_type == "SecurityViolation"

        # Session should still respond to subsequent evaluations.
        follow_up = await session.evaluate("2 + 2", want_latex=False, capture_stdout=False)
        assert follow_up.result == "4"
    finally:
        await session.shutdown()


@requires_sage
@pytest.mark.asyncio
async def test_large_output_preserves_real_session_and_records_failure(real_sage_manager):
    reset_metrics()
    ctx = FakeContext("integration-large-output")
    result = await server.evaluate_sage("print('x'*9000000)", ctx=ctx)
    assert "[output truncated]" in result.stdout
    with pytest.raises(server.ToolError):
        await server.evaluate_sage("saved = 7\n'x'*7000000", ctx=ctx)
    result = await server.evaluate_sage("saved + 1", ctx=ctx)
    assert result.result == "8"
    snapshot = json.loads(await server.monitoring_resource("metrics", None))
    assert snapshot["successes"] >= 2
    assert snapshot["failures"] >= 1


@requires_sage
@pytest.mark.asyncio
async def test_cancelled_old_call_preserves_replacement_and_metrics(real_sage_manager, monkeypatch):
    reset_metrics()
    ctx = FakeContext("integration-replacement")
    await server.start_sage_session("work", ctx=ctx)
    key = real_sage_manager.key_for(ctx.session_id, "work")
    old = real_sage_manager._sessions[key]
    entered = asyncio.Event()

    async def blocked(*args, **kwargs):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(old, "evaluate", blocked)
    call = asyncio.create_task(server.evaluate_sage("1", session="work", ctx=ctx))
    await entered.wait()
    await server.stop_sage_session("work", ctx=ctx)
    await server.evaluate_sage("keeper = 42", session="work", ctx=ctx)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    result = await server.evaluate_sage("keeper + 1", session="work", ctx=ctx)
    assert result.result == "43"
    snapshot = json.loads(await server.monitoring_resource("metrics", None))
    assert snapshot["successes"] >= 2
    assert snapshot["failures"] >= 1


@requires_sage
@pytest.mark.asyncio
async def test_a_cancel_racing_a_stop_leaves_no_sage_worker_behind(real_sage_manager):
    """REVIEW_ACTIONS 109 on real Sage, where it was measured: four
    cancel-and-stop pairs left four Sage workers that no session held, outside
    max_sessions, culling and shutdown."""
    ctx = FakeContext("integration-cancel-stop")
    await server.evaluate_sage("a = 1", session="work", ctx=ctx)
    session = real_sage_manager._sessions[real_sage_manager.key_for(ctx.session_id, "work")]
    await asyncio.gather(
        server.cancel_sage_session("work", ctx=ctx),
        server.stop_sage_session("work", ctx=ctx),
    )
    assert not real_sage_manager._sessions
    assert not session.is_alive()


@requires_sage
@pytest.mark.asyncio
async def test_server_monitoring_resource_with_real_sage(monkeypatch):
    settings = SageSettings(force_python_worker=False)
    manager = SageSessionManager(settings)
    monkeypatch.setattr(runtime, "SESSION_MANAGER", manager)
    reset_metrics()
    ctx = FakeContext("integration-monitoring")

    try:
        success = await server.evaluate_sage("factorial(6)", ctx=ctx)
        assert success.result == "720"

        # The refusal has to be one the policy still makes: a bare `import os`
        # binds a name nothing reads, and an import that would change nothing is
        # dropped rather than refused now.
        with pytest.raises(server.ToolError):
            await server.evaluate_sage("import os\nos.getuid()", ctx=ctx)

        raw = await server.monitoring_resource("metrics", None)
        assert raw
        snapshot = json.loads(raw)
        assert snapshot["successes"] >= 1
        assert snapshot["failures"] >= 1
        assert snapshot["security_failures"] >= 1
    finally:
        await manager.shutdown()


@requires_sage
@pytest.mark.asyncio
async def test_monitoring_metrics_on_timeout(monkeypatch):
    """Validate monitoring metrics capture timeout from a real Sage session."""
    settings = SageSettings(force_python_worker=False, eval_timeout=1.0)
    manager = SageSessionManager(settings)
    monkeypatch.setattr(runtime, "SESSION_MANAGER", manager)
    reset_metrics()
    ctx = FakeContext("integration-timeout")

    try:
        # Run a computation that exceeds the 1s timeout
        # NOT "import time; time.sleep(10)": callers cannot import any more, so
        # that raises SecurityViolation -- which is also a ToolError, so this
        # test would have kept passing while no longer testing a timeout at all.
        # A long pure-Sage computation is the honest way to exceed the deadline.
        with pytest.raises(server.ToolError, match="timed out"):
            await server.evaluate_sage(
                "total = 0\nfor i in range(10**9):\n    total += i\ntotal", ctx=ctx
            )

        raw = await server.monitoring_resource("metrics", None)
        assert raw
        snapshot = json.loads(raw)
        assert snapshot["failures"] >= 1
        # The resource no longer carries the free-text error (item 58); it is
        # kept only on the internal record for server-side logs.
        assert "last_error" not in snapshot
        from sagemath_mcp import monitoring as _monitoring

        assert _monitoring.snapshot()["last_error"] is not None
    finally:
        await manager.shutdown()


@requires_sage
@pytest.mark.asyncio
async def test_monitoring_metrics_on_cancellation(monkeypatch):
    """Validate monitoring metrics capture cancellation from a real Sage session."""

    settings = SageSettings(force_python_worker=False)
    manager = SageSessionManager(settings)
    monkeypatch.setattr(runtime, "SESSION_MANAGER", manager)
    reset_metrics()
    ctx = FakeContext("integration-cancel")

    try:
        # First do a successful eval to establish the session
        result = await server.evaluate_sage("1 + 1", ctx=ctx)
        assert result.result == "2"

        # Cancel the session and verify monitoring
        await server.cancel_sage_session(ctx=ctx)

        raw = await server.monitoring_resource("metrics", None)
        assert raw
        snapshot = json.loads(raw)
        assert snapshot["successes"] >= 1
    finally:
        await manager.shutdown()


@requires_sage
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("equation", "function", "variable", "expected"),
    [
        # The documented form from the tool's own docstring. This is the exact
        # call reported in issue #12.
        ("diff(y(x), x) + y(x) = cos(x)", "y", "x", ("_C", "cos(x)", "sin(x)")),
        # The bare form, which worked before the fix and must keep working:
        # the fix must not simply trade one broken spelling for another.
        ("diff(y, x) + y = cos(x)", "y", "x", ("_C", "cos(x)", "sin(x)")),
        # Second order, both spellings.
        ("diff(y(x), x, 2) + y(x) = 0", "y", "x", ("_K1", "_K2")),
        ("diff(y, x, 2) + y = 0", "y", "x", ("_K1", "_K2")),
        # "==" takes the non-split branch through the generated code.
        ("diff(y(x), x) == y(x)", "y", "x", ("_C", "e^x")),
        # The applied/bare handling must not assume the names y and x.
        ("diff(f(t), t) = f(t)", "f", "t", ("_C", "e^t")),
        ("diff(y(x), x) = x*y(x)", "y", "x", ("_C", "e^")),
    ],
)
async def test_solve_ode_equation_forms(monkeypatch, equation, function, variable, expected):
    """Regression test for #12: solve_ode rejected the documented "y(x)" form.

    The generated Sage code bound the dependent name to the *applied*
    expression y(x), so "y(x)" in the user's equation became "(y(x))(x)" and
    Sage raised "Substitution using function-call syntax and unnamed arguments
    has been removed". Every spelling below must now solve.
    """

    settings = SageSettings(force_python_worker=False)
    manager = SageSessionManager(settings)
    monkeypatch.setattr(runtime, "SESSION_MANAGER", manager)
    ctx = FakeContext("integration-ode-forms")

    try:
        result = await server.solve_ode(
            equation, function=function, variable=variable, ctx=ctx
        )
        solution = str(result["solution"])

        # The exact failure reported in #12 must not resurface.
        assert "Substitution using function-call syntax" not in solution
        for fragment in expected:
            assert fragment in solution, f"{fragment!r} missing from {solution!r}"
    finally:
        await manager.shutdown()


@requires_sage
@pytest.mark.asyncio
async def test_solve_ode_applied_and_bare_agree(monkeypatch):
    """#12: the two spellings describe one ODE, so they must solve identically."""

    settings = SageSettings(force_python_worker=False)
    manager = SageSessionManager(settings)
    monkeypatch.setattr(runtime, "SESSION_MANAGER", manager)
    ctx = FakeContext("integration-ode-agree")

    try:
        applied = await server.solve_ode(
            "diff(y(x), x) + y(x) = cos(x)", function="y", variable="x", ctx=ctx
        )
        bare = await server.solve_ode(
            "diff(y, x) + y = cos(x)", function="y", variable="x", ctx=ctx
        )
        assert str(applied["solution"]) == str(bare["solution"])
    finally:
        await manager.shutdown()


@requires_sage
@pytest.mark.asyncio
async def test_large_result_exceeds_asyncio_default_stream_limit():
    """A result larger than asyncio's 64 KiB default must survive the round trip.

    One JSON response is read with a single readline(), so the whole payload
    has to fit in the subprocess stream buffer. With asyncio's default limit
    this raised LimitOverrunError, which is what broke plot3d_expression: its
    base64 PNG is around 100 KiB.
    """

    settings = SageSettings(force_python_worker=False)
    session = SageSession("integration-large-result", settings)
    try:
        # Comfortably past the 64 KiB default.
        result = await session.evaluate(
            "'x' * 200000", want_latex=False, capture_stdout=False
        )
        assert result.result is not None
        assert len(result.result) >= 200000
    finally:
        await session.shutdown()


@requires_sage
@pytest.mark.asyncio
async def test_interrupt_preserves_state_with_real_sage(monkeypatch):
    """Interrupt against a real Sage worker, not the pure-Python shim.

    Sage installs its own signal handling during startup, so the pure-Python
    worker passing this is not evidence that Sage does.
    """
    settings = SageSettings(force_python_worker=False, eval_timeout=120.0)
    manager = SageSessionManager(settings)
    monkeypatch.setattr(runtime, "SESSION_MANAGER", manager)
    ctx = FakeContext("integration-interrupt")

    try:
        await server.evaluate_sage("treasure = factorial(20)", ctx=ctx)

        async def long_running():
            with pytest.raises(server.ToolError):
                await server.evaluate_sage("sum(k for k in range(10**9))", ctx=ctx)

        task = asyncio.create_task(long_running())
        await asyncio.sleep(1.5)
        result = await server.interrupt_sage_session(ctx=ctx)
        assert "state preserved" in result.message
        await task

        # The namespace must have survived the interrupt.
        kept = await server.evaluate_sage("treasure", ctx=ctx)
        assert kept.result == str(factorial_20())
    finally:
        await manager.shutdown()


def factorial_20() -> int:
    result = 1
    for value in range(2, 21):
        result *= value
    return result


@requires_sage
@pytest.mark.asyncio
async def test_named_sessions_isolated_with_real_sage(monkeypatch):
    settings = SageSettings(force_python_worker=False, eval_timeout=120.0)
    manager = SageSessionManager(settings)
    monkeypatch.setattr(runtime, "SESSION_MANAGER", manager)
    ctx = FakeContext("integration-named")

    try:
        await server.evaluate_sage("E = EllipticCurve([0,-1])", session="curves", ctx=ctx)
        await server.evaluate_sage("G = graphs.PetersenGraph()", session="graphs", ctx=ctx)

        rank = await server.evaluate_sage("E.rank()", session="curves", ctx=ctx)
        assert rank.result == "0"
        order = await server.evaluate_sage("G.order()", session="graphs", ctx=ctx)
        assert order.result == "10"

        # Each workspace sees only its own definitions.
        with pytest.raises(server.ToolError):
            await server.evaluate_sage("E.rank()", session="graphs", ctx=ctx)

        listed = await server.list_sage_sessions(ctx=ctx)
        assert {entry["name"] for entry in listed["sessions"]} == {"curves", "graphs"}
    finally:
        await manager.shutdown()


@requires_sage
@pytest.mark.asyncio
async def test_streaming_emits_output_before_completion(monkeypatch):
    """A progress event must arrive while the computation is still running.

    The tool used to await the whole evaluation and only then split the
    accumulated stdout, so nothing reached the caller until the work had already
    finished. Printing a marker, computing for several seconds, then printing a
    second marker distinguishes the two: with real streaming the first event
    lands well before the result.
    """
    settings = SageSettings(force_python_worker=False, eval_timeout=120.0)
    manager = SageSessionManager(settings)
    monkeypatch.setattr(runtime, "SESSION_MANAGER", manager)
    ctx = FakeContext("integration-streaming")

    code = (
        "print('FIRST')\n"
        "total = 0\n"
        "for i in range(2 * 10**7):\n"
        "    total += i\n"
        "print('SECOND')\n"
        "total"
    )

    # Timed from a warm worker: started cold, the worker's own start (over a
    # second, with Landlock and the interpreter refusals) dwarfed a loop that
    # now runs in a tenth of one, and the first event came after 90% of the
    # run whether or not output streamed.
    await server.evaluate_sage("1", ctx=ctx)
    started = time.monotonic()
    first_event_at: list[float] = []

    original = ctx.report_progress

    async def timed(progress, total=None, message=None):
        if not first_event_at:
            first_event_at.append(time.monotonic() - started)
        await original(progress, total, message)

    ctx.report_progress = timed

    try:
        result = await server.evaluate_sage_streaming(code, ctx=ctx)
        finished = time.monotonic() - started

        messages = [event[2] for event in ctx.progress_events]
        assert "FIRST" in messages and "SECOND" in messages
        assert result.result is not None

        assert first_event_at, "no progress event was emitted at all"
        # The first line must not have waited for the whole computation.
        assert first_event_at[0] < finished * 0.9, (
            f"first event at {first_event_at[0]:.2f}s of a {finished:.2f}s run: "
            "output was buffered until completion"
        )
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
@requires_sage
async def test_is_convex_distinguishes_a_concave_polygon(sage_manager):
    """is_convex must test the polygon given, not its convex hull.

    Polyhedron(vertices=...) builds the hull and discards the ordering, and
    is_compact() is true for every bounded polytope -- so the answer was True
    for all input, concave included.
    """
    ctx = FakeContext("convexity")
    square = [[0, 0], [2, 0], [2, 2], [0, 2]]
    dart = [[0, 0], [4, 0], [2, 1], [4, 4], [0, 4]]      # (2,1) dents inward

    convex = await server.geometry_operation(
        operation="is_convex", points=square, ctx=ctx
    )
    concave = await server.geometry_operation(
        operation="is_convex", points=dart, ctx=ctx
    )
    assert convex["result"] is True
    assert concave["result"] is False, "a concave polygon was reported convex"



@pytest.mark.asyncio
@requires_sage
async def test_is_convex_rejects_a_self_intersecting_polygon(sage_manager):
    """A pentagram turns the same way at every vertex and is not convex.

    Convexity is only defined for a simple polygon, so consistent turn direction
    on its own answered a question the input did not pose.
    """
    ctx = FakeContext("convexity")
    pentagram = [[0, 3], [2, -3], [-3, 1], [3, 1], [-2, -3]]
    result = await server.geometry_operation(
        operation="is_convex", points=pentagram, ctx=ctx
    )
    assert result["result"] is False, "a self-intersecting polygon was reported convex"


@pytest.mark.asyncio
@requires_sage
async def test_matrix_determinant_stays_exact_past_the_safe_integer(sage_manager):
    """diag(2^53+1, 1) has determinant 2^53+1, which a double cannot hold."""
    ctx = FakeContext("exact-matrix")
    result = await server.matrix_operation(
        matrix=[["9007199254740993", "0"], ["0", "1"]],
        operation="determinant",
        ctx=ctx,
    )
    assert result["result"] == "9007199254740993"

    # Ordinary float matrices keep behaving exactly as before.
    floats = await server.matrix_operation(
        matrix=[[1.5, 0.0], [0.0, 2.0]], operation="determinant", ctx=ctx
    )
    assert floats["result"] == pytest.approx(3.0)
    assert isinstance(floats["result"], float)


SAGE_SEMANTICS = [
    ("2^3", "8"),                                   # power, not XOR
    ("x", "x"),                                     # the REPL predefines x
    ("integrate(sin(x), x)", "-cos(x)"),
    ("K.<a> = NumberField(x^3 - 2); K.class_number()", "1"),   # preparser-only syntax
    ("type(2)", "<class 'sage.rings.integer.Integer'>"),       # Sage Integer, not int
]


@pytest.mark.parametrize("code,expected", SAGE_SEMANTICS, ids=[c for c, _ in SAGE_SEMANTICS])
@pytest.mark.asyncio
@requires_sage
async def test_evaluate_sage_runs_sage_not_python(code, expected, real_sage_manager):
    """The tool says SageMath; it used to execute plain Python.

    `2^3` returned 1 because `^` is XOR in Python, `K.<a> = ...` was a syntax
    error, and integer literals were machine ints. The specialised tools always
    preparsed via sage_eval, so the two halves of the server disagreed about
    which language they accepted.
    """
    result = await server.evaluate_sage(code=code, ctx=FakeContext("preparse"))
    assert result.result == expected


@pytest.mark.asyncio
@requires_sage
async def test_preparsing_does_not_open_a_way_past_the_policy(real_sage_manager):
    """Validation reads the preparsed source, so payloads cannot hide in syntax
    the validator could not previously parse."""
    from fastmcp.exceptions import ToolError

    for payload in (
        "R.<a> = QQ[]; __import__('os').getuid()",
        "f = open\nf('/etc/passwd').readline()",
        "m = os\nm.getuid()",
    ):
        with pytest.raises(ToolError):
            await server.evaluate_sage(code=payload, ctx=FakeContext("preparse-sec"))


@requires_sage
@pytest.mark.asyncio
async def test_sage_helpers_that_execute_code_are_unreachable():
    """The namespace scrub, against the real Sage namespace.

    `cython(get_remote_file(url))` was download, compile and execute in one
    expression, and `sh` runs a shell. None of it involved a name any rule
    mentioned, which is why the scrub works by provenance rather than by list.
    """
    from sagemath_mcp._sage_worker import _build_namespace

    namespace = _build_namespace()
    reachable = [
        name
        for name in (
            "cython", "cython_lambda", "fortran", "sh", "get_remote_file",
            "loads", "dumps", "save", "load", "attach", "sage_eval", "sageobj",
            "trace", "edit", "db", "db_save", "tmp_dir", "tmp_filename",
        )
        if name in namespace
    ]
    assert not reachable, f"dangerous Sage helpers still in the namespace: {reachable}"

    # And the mathematics is untouched.
    for needed in ("Integer", "ZZ", "QQ", "matrix", "plot", "EllipticCurve", "SR"):
        assert needed in namespace, f"{needed} was removed with the dangerous names"


@requires_sage
@pytest.mark.asyncio
async def test_external_interfaces_are_not_in_the_namespace():
    """Everything sage.interfaces.all exports spawns another program.

    gp and maxima both executed shell commands through their own `system`
    escapes. Stripping Sage's own export list covers the ones a hand-written
    list would miss, including anything a future release adds.

    Layout-aware, the same way `dangerous_sage_names` is (REVIEW_ACTIONS 69):
    monolithic `sage.interfaces.all` exports only interface objects, but
    passagemath's modularized layout re-exports ordinary mathematics through it
    (`Integer`, `parent`, `Hom`, ...) which is legitimately in the namespace.
    A name counts as an interface only when its value resolves to a home under
    `sage.interfaces`, or fails to resolve (an optional interface absent from
    this runtime -- kept, so this cannot miss one). This is a strict subset of
    the raw export list, so it never weakens the check on monolithic Sage.
    """
    import sage.interfaces.all as interfaces

    from sagemath_mcp._sage_worker import _build_namespace

    namespace = _build_namespace()
    interface_objects = set()
    for name, value in vars(interfaces).items():
        if name.startswith("_"):
            continue
        try:
            resolved = value._get_object() if type(value).__name__ == "LazyImport" else value
        except Exception:
            interface_objects.add(name)  # optional interface absent here; keep it
            continue
        home = getattr(resolved, "__module__", None)
        if isinstance(home, str) and (
            home == "sage.interfaces" or home.startswith("sage.interfaces.")
        ):
            interface_objects.add(name)
    still_reachable = sorted(interface_objects & set(namespace))
    assert not still_reachable, f"external interfaces reachable: {still_reachable}"


@requires_sage
@pytest.mark.asyncio
async def test_mathematics_that_uses_singular_and_pari_still_works(real_sage_manager):
    """Removing the interface OBJECTS must not touch the libraries.

    Sage computes Gröbner bases through libsingular and factors through PARI
    in-process; only the subprocess interfaces were removed.
    """
    ctx = FakeContext("libraries")
    groebner = await server.polynomial_ring_operation(
        ring_vars=["a", "b"], polynomials=["a^2+b", "b^2-1"],
        operation="groebner_basis", ctx=ctx,
    )
    assert groebner["result"] == ["a^2 + b", "b^2 - 1"]

    factored = await server.number_theory_operation(
        operation="factor_integer", a="18446744073709551617", ctx=ctx
    )
    assert "274177" in str(factored["result"])


@requires_sage
def test_the_baked_in_denylist_still_matches_this_sage():
    """The list is baked in for speed; this is what keeps it true.

    Deriving it at every worker start cost enough on slow hardware to push the
    first evaluation past its timeout. So the names are a literal, and this
    re-derives them from the installed Sage: a version that adds, renames or
    moves a helper fails here rather than quietly leaving it reachable.
    """
    import subprocess
    import sys

    from sagemath_mcp.scrub_catalog import DANGEROUS_BARE_NAMES, DANGEROUS_SAGE_NAME_LIST

    # The scrub strips the baked list AND the hand-maintained bare names, so a
    # derived name is covered if it is in either. Subtracting only the baked list
    # would falsely fail on a name carried in `DANGEROUS_BARE_NAMES` (e.g.
    # `commence_startup`, which passagemath defines in a dangerous module and
    # monolithic Sage does not).
    covered = DANGEROUS_SAGE_NAME_LIST | set(DANGEROUS_BARE_NAMES)
    # Derived in a fresh interpreter, never in this one. The worker's scrub
    # deletes names from `sage.all` itself, and the derivation's second pass reads
    # `sage.all`: once any earlier test has run the scrub in-process, a dangerous
    # alias such as `maxima_calculus` -- a live Maxima interface -- is no longer
    # there to derive. That made the reverse check below call it stale and advise
    # unblocking it, in the full suite only (item 100).
    probe = subprocess.run(
        [sys.executable, "-c",
         "from sagemath_mcp.scrub_catalog import dangerous_sage_names as d\n"
         "print('\\n'.join(sorted(d())))"],
        capture_output=True, text=True, check=True, timeout=600,
    )
    derived = frozenset(probe.stdout.split())
    assert derived, f"the derivation produced nothing: {probe.stderr[-2000:]}"
    missing = sorted(derived - covered)
    assert not missing, (
        "this Sage defines dangerous helpers the baked-in list does not cover: "
        f"{missing}. Adding a module to DANGEROUS_SAGE_MODULES does not strip "
        f"anything until the baked list is rebuilt: run `make denylist`."
    )

    # And the other direction, on the runtime the list is baked from. A name the
    # derivation no longer produces is blocked for no reason anyone can state:
    # `interfaces`, an inert list of program names, sat here from 2026-09-07 to
    # 2026-09-27 because the rule was narrowed and the list never re-baked, and
    # the one-sided check above could not see it (item 100). passagemath derives
    # a different set by design and is covered by DANGEROUS_BARE_NAMES, so the
    # reverse check is monolithic-only.
    from sagemath_mcp._artifacts import IS_PASSAGEMATH

    if not IS_PASSAGEMATH:
        stale = sorted(DANGEROUS_SAGE_NAME_LIST - derived)
        assert not stale, (
            f"the baked-in list blocks names this Sage no longer derives: {stale}. "
            "A block needs a security reason; run `make denylist`, or move a name "
            "that must stay to DANGEROUS_BARE_NAMES with its reason."
        )


@requires_sage
def test_every_dangerous_module_actually_contributes_a_name():
    """A provenance entry that matches nothing is worse than no entry.

    `dangerous_sage_names` takes only names *defined* in each listed module --
    "defined here, not merely imported here", because `sage.misc.persist` also
    has `Integer` in scope and removing that would break the mathematics. The
    consequence is that listing a module whose names are defined elsewhere
    silently protects nothing while looking like protection.

    That happened: `sage.libs.pari.all` was added after `pari('system("id")')`
    was found to run a shell, and it contributed zero names, because `pari`,
    `pari_gen` and `PariError` are all defined in `cypari2`. The removal that
    actually worked was the explicit one. This fails if anyone adds another
    entry that matches nothing.
    """
    import importlib

    from sagemath_mcp.scrub_catalog import DANGEROUS_SAGE_MODULES

    barren = []
    for module_name in DANGEROUS_SAGE_MODULES:
        try:
            module = importlib.import_module(module_name)
        except Exception:
            continue  # not installed in this Sage; not this test's business
        package = module_name.rsplit(".", 1)[0]
        defined = [
            name
            for name, value in vars(module).items()
            if not name.startswith("_")
            and isinstance(home := getattr(value, "__module__", None), str)
            and home.startswith(package)
        ]
        if not defined:
            barren.append(module_name)

    assert not barren, (
        f"these modules are listed as dangerous but define none of the names in "
        f"them, so listing them protects nothing: {barren}. Either name the module "
        f"the objects are really defined in, or remove the entry and use "
        f"DANGEROUS_BARE_NAMES, which removes by name and demonstrably works."
    )


@requires_sage
@pytest.mark.asyncio
async def test_the_caller_allowlist_matches_this_sage():
    """The allowlist is baked in; this is what keeps it honest.

    Two directions, and they mean different things:

    * **Additions** — names this SageMath offers that the list does not. Callers
      cannot reach them, so a Sage upgrade quietly loses functionality. Each one
      needs a look before it is added: this is the review step the whole
      deny-by-default design exists to create.
    * **Removals** — names the list allows that this Sage does not bind.
      Harmless to security (reading one is a NameError either way), but the
      caller is told the name is offered and then that it does not exist, and
      an offered name is never declared as a symbol (`tau`, item 135).

    Regenerate with the snippet in the failure message, then review the diff.
    """
    # Through `_artifacts`, not `allowlist` directly, so this validates whichever
    # runtime is installed: the monolithic list under the Docker Sage, the
    # passagemath list under the `[passagemath]` extra. Importing the monolithic
    # module here would compare it against passagemath's 24-names-different
    # namespace and fail the passagemath lane on a difference that is expected.
    from sagemath_mcp._artifacts import ALLOWED_CALLER_NAMES
    from sagemath_mcp._sage_worker import _CALLER_SHIMS, _build_namespace, _restricted_builtins

    namespace = _build_namespace()
    live_including_dunders = set(namespace) | set(_restricted_builtins())

    # The caller shims are deliberately live and deliberately off the allowlist,
    # because they replace a scrubbed Sage global with a safe stand-in rather
    # than an allowlisted object (item 64):
    #   `attrcall`     -- the worker's *guarded* wrapper (item 59). The validator
    #                     permits exactly one spelling, the screened literal call;
    #                     every other read is refused by the forbidden-name rule,
    #                     which consults neither the allowlist nor the bindings.
    #   `set_verbose`  -- a no-op, offered outright (harmless) via
    #                     `_OFFERED_SHIM_NAMES`, not through the generated list.
    # Their protection does not depend on the gap below being empty, so they are
    # excluded rather than allowlisted.
    guarded = frozenset(_CALLER_SHIMS)

    # What is live but not allowlisted must be dunders and nothing else. A
    # caller binding is trusted without consulting the allowlist, so anything
    # sitting in this gap would be reachable by binding the name in a branch
    # that never runs, if the withheld snapshot (`_withheld_names`) did not
    # refuse it. It covers the namespace and, since item 110, its builtins, so
    # this check is the second lock -- and the place a new name gets reviewed.
    # Dunders are safe here because reading one is blocked outright and
    # `_bound_names` refuses to record them. So are names that are not
    # identifiers: the runtime boundary's guards (`sagemcp.hold`, item 112) are
    # bound under dotted names precisely so that no caller spelling can write,
    # bind or read them, and the generator leaves them out for the same reason.
    gap = sorted(n for n in live_including_dunders - ALLOWED_CALLER_NAMES - guarded
                 if not n.startswith("__") and n.isidentifier())
    assert not gap, (
        f"these names are live in the worker namespace but not on the allowlist, "
        f"and are not dunders: {gap}. Either allowlist them or scrub them from "
        f"the namespace -- leaving them here makes them reachable by binding the "
        f"name in an unexecuted branch."
    )

    live = {name for name in namespace if not name.startswith("_")}
    live |= {name for name in _restricted_builtins()
             if not name.startswith("_") and name.isidentifier()}
    # Nothing else counts as live. The generator once added every `math` name for
    # the pure-Python worker, and this comparison added them back, so 32 names
    # Sage never binds were offered and NameErrored, unseen (item 135).

    additions = sorted(live - ALLOWED_CALLER_NAMES - guarded)
    removals = sorted(ALLOWED_CALLER_NAMES - live)

    assert not additions, (
        f"this SageMath offers {len(additions)} names the allowlist does not cover, "
        f"so callers cannot use them: {additions[:20]}"
        "\n\nReview each one -- a new helper that compiles, spawns or writes belongs "
        "in DANGEROUS_SAGE_MODULES instead -- then regenerate through a temp "
        "file (the generator imports allowlist.py, so redirecting straight over "
        "it truncates its own input):\n"
        "  docker exec sage-mcp bash -lc 'cd /workspace && sage -python "
        "scripts/generate_allowlist.py > /tmp/allowlist_new.py'\n"
        "  docker exec sage-mcp cat /tmp/allowlist_new.py "
        "> src/sagemath_mcp/allowlist.py"
    )
    assert not removals, (
        f"the allowlist names {len(removals)} things this SageMath no longer has, "
        f"so it has drifted: {removals[:20]}"
    )


@requires_sage
def test_the_allowlist_generator_classifies_this_sage_cleanly():
    """The generator's classify-don't-accept guard produces no false positives.

    `scripts/generate_allowlist.py` fails generation on a surviving name it cannot
    place as mathematics -- a module object from outside `sage`, or a value of
    foreign provenance not in its reviewed exceptions. This asserts the reviewed
    sets stay calibrated to the installed Sage: nothing legitimate is refused. The
    complement -- a future Sage adding a *dangerous* name -- is what the guard is
    for, and it surfaces here as this test naming the name, before it can be
    baked in.
    """
    import importlib.util
    from pathlib import Path

    from sagemath_mcp._sage_worker import _build_namespace, _unguarded

    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location(
        "generate_allowlist", root / "scripts" / "generate_allowlist.py"
    )
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)

    namespace = _build_namespace()
    rejected = {
        name: reason
        for name, value in namespace.items()
        if not name.startswith("_") and name not in gen._CALLER_SHIMS
        and (reason := gen._classification_failure(name, _unguarded(value))) is not None
    }
    assert not rejected, (
        "the allowlist generator cannot classify these names as mathematics; "
        "review each and add a safe one to _VETTED_FOREIGN/_SAFE_MODULE_NAMES or "
        f"a dangerous one to DANGEROUS_SAGE_MODULES: {rejected}"
    )


@requires_sage
def test_the_star_exports_match_this_sage():
    """The vetted star-import lists are baked in; this keeps them honest.

    Every module in `star_exports.py` is re-screened against the installed Sage
    with the same function the generator used. A version that adds a name
    reaching a shell, compiler, pickle or file to a listed module turns its
    screen result to None -- clean-modules-only -- and this test fails, naming
    the module, rather than the new name becoming reachable through the star.

    Regenerate with the snippet in scripts/generate_star_exports.py and review
    the diff.
    """
    from sagemath_mcp._artifacts import (  # runtime-appropriate set
        STAR_EXPORT_DROPS,
        STAR_EXPORTS,
    )
    from sagemath_mcp.scrub_catalog import star_export_screen

    drift = {}
    for module_name, baked in STAR_EXPORTS.items():
        # Re-screened with exactly the drops the generator recorded, so a Sage
        # that adds a different dangerous export to a listed module -- or makes
        # a recorded drop unnecessary -- turns the result to None and fails here.
        screened = star_export_screen(
            module_name,
            expected_drops=STAR_EXPORT_DROPS.get(module_name, frozenset()),
        )
        if screened != baked:
            drift[module_name] = (
                "no longer screens clean" if screened is None
                else {
                    "added": sorted(screened - baked),
                    "removed": sorted(baked - screened),
                }
            )
    assert not drift, (
        f"the baked star-export lists disagree with this SageMath: {drift}. "
        "Regenerate with scripts/generate_star_exports.py and review the diff."
    )


@requires_sage
@pytest.mark.asyncio
async def test_every_sage_spelling_hint_computes():
    """A spelling hint is only worth giving if the name is really absent and
    the spelling really works -- both against the installed Sage.

    The first half is the guard against a future Sage: if a release adds
    `isprime`, the validator will accept it, this test fails, and the entry
    must be removed rather than shadow a real function. The second half is
    the same discipline `test_the_blocked_interfaces_do_not_block_the_mathematics`
    applies to the equivalents table: the advice is computed, not asserted.
    """
    from sagemath_mcp.refusals import _SAGE_SPELLINGS

    session = SageSession("spellings", SageSettings(force_python_worker=False, eval_timeout=120.0))

    async def value(code: str) -> str:
        result = await session.evaluate(code, want_latex=False, capture_stdout=False)
        return (result.result or "").strip()

    try:
        for name in _SAGE_SPELLINGS:
            with pytest.raises(SageEvaluationError) as excinfo:
                await session.evaluate(f"{name}(25)", want_latex=False, capture_stdout=False)
            assert "SageMath spells it" in str(excinfo.value), name

        # One computation per spelling the table recommends.
        assert await value("Partitions(25).cardinality()") == "1958"
        assert await value("number_of_partitions(25)") == "1958"
        assert (await value("find_root(bessel_J(0, x), 2, 3)")).startswith("2.40482555769")
        assert await value("is_prime(7)") == "True"
        assert await value("next_prime(10^30)") == "1000000000000000000000000000057"
        assert await value("prime_range(10, 20)") == "[11, 13, 17, 19]"
        assert await value("prime_divisors(360)") == "[2, 3, 5]"
        assert await value("factor(360)") == "2^3 * 3^2 * 5"
        assert await value("euler_phi(10)") == "4"
        assert await value("number_of_divisors(360)") == "24"
        assert await value("xgcd(12, 18)") == "(6, -1, 1)"
        assert await value("binomial(10, 3)") == "120"
        assert await value("bell_number(25)") == "4638590332229999353"
        assert await value("stirling_number1(5, 2)") == "50"
        assert await value("stirling_number2(5, 2)") == "15"
        assert await value("var('a b c')") == "(a, b, c)"
        assert "Univariate Polynomial Ring in t" in await value("PolynomialRing(QQ, 't')")
        await value("R.<t> = QQ[]")
        assert await value("(t^2 - 1).factor()") == "(t - 1) * (t + 1)"
        assert await value("sum(1/x^2, x, 1, oo)") == "1/6*pi^2"
        assert await value("sum([1, 2, 3])") == "6"
        assert (await value("find_root(x^2 - 2, 1, 2)")).startswith("1.41421356237")
        assert "x == sqrt(2)" in await value("solve(x^2 - 2 == 0, x)")
        assert (await value("srange(0, 1, 0.25)")).startswith("[0.000000000000000, 0.250")
        # The `math` names Sage does not bind (item 135).
        assert await value("log(1000, 10)") == "3"
        assert await value("log(1 + x)") == "log(x + 1)"
        assert await value("exp(x) - 1") == "e^x - 1"
        assert await value("2**x") == "2^x"
        assert await value("x**(1/3)") == "x^(1/3)"
        assert await value("real_nth_root(-8, 3)") == "-2"
        assert await value("sqrt(3**2 + 4**2)") == "5"
        assert await value("falling_factorial(7, 2)") == "42"
        assert await value("abs(-3)") == "3"
        assert await value("180*pi/180") == "pi"
        assert await value("pi*180/pi") == "180"
        assert await value("log_gamma(5)") == "log(24)"
        assert await value("abs(0.1 + 0.2 - 0.3) < 1e-9") == "True"
        assert await value("RR(NaN).is_NaN()") == "True"
        assert await value("RR(oo).is_infinity()") == "True"
        assert await value("oo") == "+Infinity"
        assert await value("-Infinity") == "-Infinity"
        assert await value("NaN") == "NaN"
        assert await value("2*3 + 4") == "10"
        assert await value("norm(vector([1, 2]) - vector([4, 6]))") == "5"
        assert await value("vector([1, 2]).dot_product(vector([3, 4]))") == "11"
        # The module, whose functions import by name (item 139).
        assert await value("from itertools import product\nlen(list(product([1], [2])))") == "1"
    finally:
        await session.shutdown()


@requires_sage
@pytest.mark.asyncio
async def test_itertools_functions_import_and_compute():
    """Item 139: `from itertools import product` binds itertools' `product`,
    not Sage's symbolic one, and so does the star import; the module object
    itself stays refused. A vetted Sage module's explicit import still runs."""
    session = SageSession(
        "itertools", SageSettings(force_python_worker=False, eval_timeout=120.0)
    )

    async def value(code: str) -> str:
        result = await session.evaluate(code, want_latex=False, capture_stdout=False)
        return (result.result or "").strip()

    try:
        assert await value("from itertools import product\nlist(product([1, 2], [3, 4]))") == (
            "[(1, 3), (1, 4), (2, 3), (2, 4)]"
        )
        assert await value(
            "from itertools import product as P\nlen(list(P(range(3), repeat=2)))"
        ) == "9"
        assert await value(
            "from itertools import *\nlen(list(permutations([1, 2, 3], int(2))))"
        ) == "6"
        assert await value("len(list(combinations([1, 2, 3], 2)))") == "3"
        # permutations alone wants a Python int, and `2` is Sage's Integer here.
        with pytest.raises(SageEvaluationError) as excinfo:
            await session.evaluate("list(permutations([1, 2, 3], 2))",
                                   want_latex=False, capture_stdout=False)
        assert "permutations(v, int(2))" in str(excinfo.value)
        assert await value("Permutations([1, 2, 3], 2).cardinality()") == "6"
        assert await value("list(accumulate([1, 2, 3]))") == "[1, 3, 6]"
        assert await value("list(starmap(lambda a, b: a**b, [(2, 3), (3, 2)]))") == "[8, 9]"
        assert await value("[k for k, _ in groupby('aabbbc')]") == "['a', 'b', 'c']"
        assert await value("list(islice(count(5), 3))") == "[5, 6, 7]"
        for code in ("import itertools\nitertools.product([1], [2])",
                     "itertools.product([1], [2])"):
            with pytest.raises(SageEvaluationError) as excinfo:
                await session.evaluate(code, want_latex=False, capture_stdout=False)
            assert "from itertools import" in str(excinfo.value), code
        # A vetted Sage module's explicit import now runs rather than being dropped.
        assert await value("from sage.rings.integer import Integer\nInteger(6).divisors()") == (
            "[1, 2, 3, 6]"
        )
    finally:
        await session.shutdown()


@requires_sage
@pytest.mark.asyncio
async def test_every_false_friend_import_is_refused_and_its_spelling_computes():
    """An import kept for refusal because its name means something else in
    Sage (item 137) has to be one: the module's object is not the one the
    namespace offers. The worker must refuse it with the entry's words, and
    every spelling the entries recommend must compute -- the discipline
    `test_every_sage_spelling_hint_computes` applies to its table."""
    import builtins
    import importlib

    import sage.all

    from sagemath_mcp.refusals import _FALSE_FRIEND_MODULES, _FALSE_FRIENDS

    for module, name in _FALSE_FRIENDS:
        # A runtime without the module or the name binds nothing under it --
        # passagemath's mpmath 1.3 has no `log2` -- and the entry still stands:
        # the dropped import would hand over Sage's object all the same.
        try:
            theirs = getattr(importlib.import_module(module), name, None)
        except ImportError:
            theirs = None
        ours = getattr(sage.all, name, getattr(builtins, name, None))
        assert ours is not None and theirs is not ours, (module, name)

    session = SageSession(
        "false-friends", SageSettings(force_python_worker=False, eval_timeout=120.0)
    )

    async def value(code: str) -> str:
        result = await session.evaluate(code, want_latex=False, capture_stdout=False)
        return (result.result or "").strip()

    try:
        refusals = [
            (f"from {module} import {name}\n1", meaning)
            for (module, name), meaning in _FALSE_FRIENDS.items()
        ] + [
            (f"from {module} import beta\n1", meaning)
            for module, meaning in _FALSE_FRIEND_MODULES.items()
        ]
        for code, meaning in refusals:
            with pytest.raises(SageEvaluationError) as excinfo:
                await session.evaluate(code, want_latex=False, capture_stdout=False)
            assert meaning in str(excinfo.value), code

        # One computation per spelling the entries recommend.
        assert await value("a, b = 2, 3; a + b, add([a, b]), a * b, prod([a, b])") == (
            "(5, 5, 6, 6)"
        )
        assert await value("7 % 3 + 5") == "6"
        assert await value("log(8, 2)") == "3"
        assert await value(
            "set_random_seed(1); r = random(); set_random_seed(1); r == random()"
        ) == "True"
        assert await value("v = [3, 1, 1, 2, 2]; max(v, key=v.count)") == "1"
        assert await value("std([1, 2, 3, 4], bias=True)") == "1/2*sqrt(5)"
        assert await value("variance([1, 2, 3, 4], bias=True)") == "5/4"
        assert await value("TimeSeries([1, 2, 2, 3]).histogram(3)[0]") == "[1, 2, 1]"
        assert await value("len([random() for _ in range(3)])") == "3"
        assert await value("set_random_seed(0); sorted({randint(1, 2) for _ in range(50)})") == (
            "[1, 2]"
        )
        assert await value("v = [1, 4, 9, 16]; [b - a for a, b in zip(v, v[1:])]") == "[3, 5, 7]"
        assert (await value("numerical_integral(lambda t: t**2, 0, 1)[0]")).startswith("0.3333333")
        assert (await value(
            "y = var('y'); RR(desolve_odeint(-y, [1], [0, 1], y)[-1][0])"
        )).startswith("0.36787")
        await value("T = RealDistribution('gaussian', 1)")
        assert (await value("T.distribution_function(0)")).startswith("0.398942")
        assert await value("T.cum_distribution_function(0)") == "0.5"
        assert (await value("T.cum_distribution_function_inv(0.975)")).startswith("1.95996")
        assert await value("T.get_random_element() in RR") == "True"
        assert await value("diff(x**2, x).subs(x=3)") == "6"
        assert await value("limit(sin(x)/x, x=0)") == "1"
        assert await value("taylor(exp(x), x, 0, 3)") == "1/6*x^3 + 1/2*x^2 + x + 1"
        assert await value("norm(vector([3, 4]))") == "5"
        assert await value(
            "M = matrix(QQ, [[2, 0], [0, 4]]); M.solve_right(vector(QQ, [2, 4]))"
        ) == "(1, 1)"
        assert await value("Permutations([1, 2, 3], 2).cardinality()") == "6"
        assert await value("Combinations([1, 2, 3], 2).cardinality()") == "3"
    finally:
        await session.shutdown()


@requires_sage
@pytest.mark.asyncio
async def test_runtime_hints_fire_on_real_sage():
    """The Sage-specific error texts the hints match must be what this
    Sage actually says, or the hints never fire."""
    session = SageSession("hints", SageSettings(force_python_worker=False, eval_timeout=120.0))

    async def failure(code: str) -> str:
        with pytest.raises(SageEvaluationError) as excinfo:
            await session.evaluate(code, want_latex=False, capture_stdout=False)
        return str(excinfo.value)

    try:
        message = await failure("numerical_integral(sin(x), 0, pi)[0].n()")
        assert "Hint: this is a Python float" in message
        message = await failure("QQ('6.62607015e-34')")
        assert "Hint: QQ('...') and Rational('...') do not parse" in message
        message = await failure("RDF(pi).n(digits=20)")
        assert "Hint: the value is a 53-bit machine float" in message
        message = await failure("c = 299792458.0\nc(2)")
        assert "Hint: a number is not a function" in message
        message = await failure('f"{pi:.4f}"')
        assert "Hint: a symbolic expression does not support numeric format specifiers" in message
        # KnotInfo's `.inject()` needs Sage's interactive globals, which the
        # worker never sets; the hint's own spelling works.
        message = await failure("KnotInfo.K5_2.inject(verbose=False)")
        assert "Hint: this method binds names in an interactive Sage session's" in message
        ok = await session.evaluate("K5_2 = KnotInfo.K5_2\nK5_2.is_alternating()",
                                    want_latex=False, capture_stdout=False)
        assert ok.result == "True"
        # A variable that took Sage's N is named, and the restore it suggests works.
        message = await failure("N = 10^6\nN(pi, digits=12)")
        assert "`N` holds 1000000 in this session" in message
        ok = await session.evaluate("N = numerical_approx\nN(pi, digits=12)",
                                    want_latex=False, capture_stdout=False)
        assert ok.result == "3.14159265359"
        # MATLAB's `A \ b` is a syntax error here, and the hint says what solves it.
        await session.evaluate("H = matrix(QQ, [[1, 2], [3, 4]])\nb = vector(QQ, [1, 1])",
                               want_latex=False, capture_stdout=False)
        message = await failure("H \\ b")
        assert "A.solve_right(b)" in message
        assert "double-escaped" not in message
        ok = await session.evaluate("H.solve_right(b)", want_latex=False, capture_stdout=False)
        assert ok.result == "(-1, 1)"
        # And the spellings the hints recommend work here.
        ok = await session.evaluate("N(numerical_integral(sin(x), 0, pi)[0])",
                                    want_latex=False, capture_stdout=False)
        assert (ok.result or "").startswith("2.0000000000000")
        ok = await session.evaluate("QQ(RR('6.62607015e-34')) > 0",
                                    want_latex=False, capture_stdout=False)
        assert ok.result == "True"
        ok = await session.evaluate("N(pi, digits=20)", want_latex=False, capture_stdout=False)
        assert ok.result == "3.1415926535897932385"
        ok = await session.evaluate('f"{N(pi, digits=20):.4f}"',
                                    want_latex=False, capture_stdout=False)
        assert ok.result == "'3.1416'"
    finally:
        await session.shutdown()


@requires_sage
@pytest.mark.asyncio
async def test_every_hard_case_answer_is_what_sage_computes():
    """The hard tool-surface tier is only evidence if its answers are right.

    Each case carries the SageMath expression that produces its expected
    answer. Computing them here turns the case file from "numbers someone
    pasted once" into something a Sage upgrade re-checks: if a future release
    changes `multiplicative_generator()`, or a conductor, or the class number
    of Q(sqrt(-99991)), this fails with the case id rather than quietly
    scoring every model wrong.

    It also guards the property the tier depends on -- that the work finishes
    inside the worker's timeout, so a model failing one of these means the
    model, not a timeout.
    """
    from tests.cli_integration.extended_cases import HARD_CASES
    from tests.cli_integration.run_extended import normalise

    session = SageSession(
        "hard-tier", SageSettings(force_python_worker=False, eval_timeout=60.0)
    )
    try:
        for case in HARD_CASES:
            result = await session.evaluate(
                case.verify_code, want_latex=False, capture_stdout=False
            )
            computed = normalise(result.result or "")
            assert any(normalise(answer) in computed for answer in case.expected_answers), (
                f"{case.id}: Sage computed {result.result!r}, which does not contain any "
                f"of {case.expected_answers}"
            )
    finally:
        await session.shutdown()


@requires_sage
def test_no_offered_module_reexports_a_dangerous_object():
    """An allowlisted module object must not re-export an interface or a
    dangerous helper as an attribute (REVIEW_ACTIONS 102).

    A module object handed to callers is a surface the AST name/attribute rules
    do not fully police: `desolvers.maxima` reached a live Maxima interface
    because `maxima` was a lazy re-export, not a forbidden segment. This derives
    the offending set from the installed Sage, so a future re-export fails here
    rather than shipping. Each hit must be neutralised: the module name
    denylisted (stripped from sage.all and refused), or already a forbidden
    attribute root/parent. Monolithic only; passagemath's surface differs by
    design and is covered by DANGEROUS_BARE_NAMES.
    """
    import types

    from sagemath_mcp._artifacts import ALLOWED_CALLER_NAMES, IS_PASSAGEMATH
    from sagemath_mcp._sage_worker import _build_namespace
    from sagemath_mcp.policy import SECURITY_POLICY
    from sagemath_mcp.scrub_catalog import (
        DANGEROUS_BARE_NAMES,
        DANGEROUS_SAGE_MODULES,
        DANGEROUS_SAGE_NAME_LIST,
        EXTERNAL_INTERFACE_EXPORTS,
    )

    if IS_PASSAGEMATH:
        pytest.skip("monolithic-only: passagemath's module surface differs by design")

    dangerous_homes = (*DANGEROUS_SAGE_MODULES, EXTERNAL_INTERFACE_EXPORTS)

    def _under_danger(home: object) -> bool:
        return isinstance(home, str) and any(
            home == d or home.startswith(d + ".") for d in dangerous_homes
        )

    def homed_in_danger(value: object) -> bool:
        """A live interface object, or a re-exported dangerous module object.

        Not every value homed in a dangerous module is dangerous when reached as
        an attribute: `module.lazy_import` is the lazy_import *function*, which
        returns None and whose name-injection the allowlist refuses. What made
        `desolvers.maxima` an escape is that it is a live interface object -- any
        call evaluates arbitrary input -- and a re-exported module object is the
        pivot items 61/62 cover. Those two shapes, not mere provenance.
        """
        try:
            resolved = value._get_object() if type(value).__name__ == "LazyImport" else value
        except Exception:
            return False
        if isinstance(resolved, types.ModuleType):
            return _under_danger(getattr(resolved, "__name__", None))
        return _under_danger(getattr(type(resolved), "__module__", None))

    neutralised = (
        set(DANGEROUS_BARE_NAMES)
        | set(DANGEROUS_SAGE_NAME_LIST)
        | set(SECURITY_POLICY.forbidden_attribute_roots)
    )
    # A fresh, unscrubbed namespace: the point is to catch a re-export before the
    # scrub would remove the module, so build it and re-add what the scrub took.
    namespace = _build_namespace()
    offenders = {}
    for name in ALLOWED_CALLER_NAMES:
        module = namespace.get(name)
        if not isinstance(module, types.ModuleType) or name in neutralised:
            continue
        hits = sorted(
            attr for attr in dir(module)
            if not attr.startswith("_") and homed_in_danger(getattr(module, attr, None))
        )
        if hits:
            offenders[name] = hits
    assert not offenders, (
        "these offered module objects re-export a dangerous attribute and are "
        f"not neutralised: {offenders}. Add the module name to DANGEROUS_BARE_NAMES "
        "with its reason, or stop offering it."
    )


@requires_sage
@pytest.mark.asyncio
async def test_completed_stream_is_bounded_when_progress_stalls(real_sage_manager, monkeypatch):
    from sagemath_mcp import channel, monitoring
    from sagemath_mcp.tools import core

    monkeypatch.setattr(channel, "_STDOUT_DRAIN_TIMEOUT_SECONDS", 0.1)
    monkeypatch.setattr(core, "_PROGRESS_DELIVERY_TIMEOUT_SECONDS", 0.1)
    monitoring.reset_metrics()
    sent = asyncio.Event()
    blocked = asyncio.Event()

    class SlowContext(FakeContext):
        async def report_progress(self, progress, total, message):
            sent.set()
            await blocked.wait()

    ctx = SlowContext("bounded-progress-integration")
    result = await asyncio.wait_for(
        server.evaluate_sage_streaming("saved = 9\nprint('hello')\n42", ctx=ctx), 20
    )
    assert sent.is_set()
    assert result.result == "42" and "hello" in result.stdout
    assert monitoring.public_snapshot()["successes"] == 1
    follow_up = await server.evaluate_sage("saved", ctx=ctx)
    assert follow_up.result == "9"


@requires_sage
@pytest.mark.asyncio
async def test_oversized_helper_input_is_rejected_and_session_remains_usable(real_sage_manager):
    from fastmcp.exceptions import ToolError

    from sagemath_mcp.policy import SECURITY_POLICY

    ctx = FakeContext("bounded-helper-integration")
    with pytest.raises(ToolError, match="maximum length"):
        await server.calculate_expression("1+" * SECURITY_POLICY.max_source_chars, ctx=ctx)
    assert (await server.calculate_expression("1+1", ctx=ctx))["string"] == "2"


@requires_sage
@pytest.mark.asyncio
async def test_real_sage_worker_receives_only_required_server_environment(
    real_sage_manager, monkeypatch
):
    captured = {}
    spawn = asyncio.create_subprocess_exec

    async def record_spawn(*args, **kwargs):
        captured.update(kwargs["env"])
        return await spawn(*args, **kwargs)

    monkeypatch.setenv("SAGEMATH_MCP_HTTP_AUTH_TOKEN", "test-secret-only")
    monkeypatch.setenv("SAGEMATH_TEST_WORKER_MARKER", "not-for-the-worker")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", record_spawn)
    result = await server.evaluate_sage("2+2", ctx=FakeContext("worker-environment"))
    assert result.result == "4"
    assert "SAGEMATH_MCP_HTTP_AUTH_TOKEN" not in captured
    # Only what runs Python and Sage reaches the worker (REVIEW_ACTIONS 112).
    assert "SAGEMATH_TEST_WORKER_MARKER" not in captured
    assert "PATH" in captured


# --- items 112 and 113, against real Sage ---------------------------------------

# Each of these handed caller code an object of another interpreter, or read an
# attribute past every attribute rule. The strings are inert: what is asserted
# is that the door is shut, not what was behind it.
_INTERPRETER_DOORS = [
    "E = EllipticCurve([0, 1]); E.pari_curve().ellglobalred()",
    "E = EllipticCurve([0, 1]); E.pari_curve() + 'x'",
    "K.<a> = NumberField(x^2 + 1); K.pari_nf().nf_get_pol()",
    "hasattr(SymmetricGroup(3).gap(), 'Order')",
    "SymmetricGroup(3).gap().Order()",
    "x._sympy_().subs('x', 'y')",
    "E = EllipticCurve([0, 1]); list(map(max, map(type(E).pari_curve, [E]), ['x']))",
    "E = EllipticCurve([0, 1]); attrcall('pari_curve')(E).ellglobalred()",
    "'{0.real}'.format(1)",
    "match 1:\n    case object(real=r):\n        pass",
]


@requires_sage
@pytest.mark.asyncio
async def test_objects_of_another_interpreter_are_shown_and_nothing_more():
    settings = SageSettings(force_python_worker=False)
    session = SageSession("interpreter-boundary", settings)
    try:
        shown = await session.evaluate(
            "SymmetricGroup(3).gap()", want_latex=False, capture_stdout=False
        )
        assert shown.result == "Sym( [ 1 .. 3 ] )"
        # The view keeps nothing of the object, so its parent is not libgap's
        # interpreter -- which answers to every GAP global -- but the view's class.
        parent = await session.evaluate(
            "parent(SymmetricGroup(3).gap())", want_latex=False, capture_stdout=False
        )
        assert "InterpreterView" in parent.result
        # Item 115: the table named this class under the wrong module, so the
        # wrapper itself was handed out (what it resolved was held regardless).
        wrapper = await session.evaluate(
            "type((x^2 - 1).maxima_methods())", want_latex=False, capture_stdout=False
        )
        assert "InterpreterView" in wrapper.result
        for code in _INTERPRETER_DOORS:
            with pytest.raises(SageEvaluationError) as refused:
                await session.evaluate(code, want_latex=False, capture_stdout=False)
            assert refused.value.error_type == "SecurityViolation", (code, refused.value)
        # The session survives every refusal.
        after = await session.evaluate("factorial(5)", want_latex=False, capture_stdout=False)
        assert after.result == "120"
    finally:
        await session.shutdown()


@requires_sage
@pytest.mark.asyncio
async def test_the_mathematics_behind_those_objects_still_works():
    """The counterweight: Sage's own methods call PARI and GAP for the caller."""
    settings = SageSettings(force_python_worker=False)
    session = SageSession("interpreter-boundary-maths", settings)
    cases = {
        "EllipticCurve([0, 1]).conductor()": "36",
        "EllipticCurve([0, -1, 1, -10, -20]).an(5)": "1",
        "K.<a> = NumberField(x^2 + 5); K.class_number()": "2",
        "SymmetricGroup(4).order()": "24",
        "SymmetricGroup(3).is_abelian()": "False",
        "len(SymmetricGroup(4).conjugacy_classes_representatives())": "5",
        "sorted([3, -1, 2], key=abs)": "[-1, 2, 3]",
        "R.<u, v> = QQ[]; list(map(R.gen, range(2)))": "[u, v]",
        "sum(p for p in primes(20))": "77",
        "[(i, q) for i, q in enumerate(prime_range(8))]": "[(0, 2), (1, 3), (2, 5), (3, 7)]",
        "sorted(Partitions(4), key=attrcall('length'))[0]": "[4]",
        "z = 3 + 4*I; f'{z.real()}|{abs(z)}'": "'3|5'",
        "'{0}-{1[0]}'.format(1, [2])": "'1-2'",
        "match 3:\n    case Integer():\n        kind = 'integer'\nkind": "'integer'",
        "hasattr(EllipticCurve([0, 1]), 'conductor')": "True",
        "K.<a> = NumberField(x^2 + 5); f = K.class_group; f().order()": "2",
    }
    try:
        for code, expected in cases.items():
            result = await session.evaluate(code, want_latex=False, capture_stdout=False)
            assert result.result == expected, (code, result.result)
    finally:
        await session.shutdown()


@requires_sage
@pytest.mark.asyncio
async def test_a_tool_fragment_cannot_reach_into_an_interpreter_object(real_sage_manager):
    """A fragment is evaluated by the template's `sage_eval`: guarded too."""
    ctx = FakeContext("fragment-boundary")
    with pytest.raises(SageEvaluationError) as refused:
        await server.calculate_expression(
            expression="hasattr(SymmetricGroup(3).gap(), 'Order')", ctx=ctx
        )
    assert refused.value.error_type == "SecurityViolation"
    fine = await server.calculate_expression(expression="2^10", ctx=ctx)
    assert fine["string"] == "1024"


# --- item 114, against real Sage ---------------------------------------------------

# Each of these wrote, or would have written, a file at a path caller code chose:
# `TikzPicture.tex` wrote one on 10.10, `pdf`/`png`/`svg` stopped only because
# the image has no TeX, and a figure canvas's `print_figure` wrote a PNG.
# `ndarray.tofile` failed only by accident (numpy looks `open` up in the
# caller's stripped builtins). The asserted property is the directory staying
# empty, not just the refusal. `format='tkz_graph'` because passagemath's
# default goes through dot2tex, which exits the process without Graphviz.
_FILE_WRITERS = [
    "graphs.PetersenGraph().tikz(format='tkz_graph').tex({path!r})",
    "graphs.PetersenGraph().tikz(format='tkz_graph').pdf({path!r}, view=False)",
    "t = graphs.PetersenGraph().tikz(format='tkz_graph'); write = t.tex; write({path!r})",
    "Poset({{0: [1]}}).tikz(format='tkz_graph').tex({path!r})",
    "plot(x, (x, 0, 1)).matplotlib().canvas.print_figure({path!r})",
    "f = plot(x, (x, 0, 1)).matplotlib(); c = f.canvas; c.print_figure({path!r})",
    "matrix(QQ, 2, [1, 2, 3, 4]).numpy().tofile({path!r})",
    # Found by a static sweep of Sage's source after review: each opens the
    # name it is given for writing, and each wrote on 10.10.
    "graphs.PetersenGraph().graphviz_to_file_named({path!r})",
    "crystals.Tableaux(['A', 2], shape=[1]).latex_file({path!r})",
    "crystals.Tableaux(['A', 2], shape=[1]).metapost({path!r})",
    "ClusterQuiver(['A', 3]).qmu_save({path!r})",
    "SAT(solver='kissat').render_dimacs([(1, 2)], {path!r}, 2)",
    # The bare `animate` is scrubbed, but a word path's `.animate()` returns an
    # Animation; `apng` wrote 26,128 bytes on 10.10 (review of #362).
    "WordPaths('abAB')('aaababbBbB').animate().apng(savefile={path!r})",
    # Item 116: calling the solver wrote the problem to `filename` (16 bytes on
    # 10.10) and then ran `command` -- any program -- through Popen.
    "s = SAT(solver='kissat', filename={path!r}); s.add_clause((1, 2)); s()",
    # Sage's own solve() builds and calls the solver where no guard runs: it
    # wrote a 57-byte problem file on 10.10 (fifth review of #362).
    "B.<a, b, c> = BooleanPolynomialRing(); F = Sequence([a*b + c, b*c + a + 1]); "
    "F.solve(algorithm='sat', eliminate_linear_variables=False, solver=SAT, "
    "s_solver='kissat', s_filename={path!r})",
]


@requires_sage
@pytest.mark.asyncio
async def test_objects_that_write_files_write_nothing(tmp_path):
    settings = SageSettings(force_python_worker=False)
    session = SageSession("file-writer-boundary", settings)
    try:
        for index, template in enumerate(_FILE_WRITERS):
            code = template.format(path=str(tmp_path / f"out-{index}"))
            with pytest.raises(SageEvaluationError) as refused:
                await session.evaluate(code, want_latex=False, capture_stdout=False)
            assert refused.value.error_type == "SecurityViolation", (code, refused.value)
            assert not any(tmp_path.iterdir()), (code, sorted(tmp_path.iterdir()))
        after = await session.evaluate("factorial(5)", want_latex=False, capture_stdout=False)
        assert after.result == "120"
    finally:
        await session.shutdown()


@requires_sage
def test_every_held_class_exists_in_this_runtime():
    """The boundary matches classes by module and name, so a rename upstream --
    matplotlib moving `FigureCanvasBase`, Sage renaming `Standalone` -- would
    turn a hold off without a sound. A package that is not installed has nothing
    to hold; a module or class missing from an installed one fails. So does a
    class that moved and is only re-exported from the listed module: the match
    reads the class's own `__module__` and `__qualname__`, not where it can be
    imported from (review of #362)."""
    import importlib

    from sagemath_mcp.boundary import INTERPRETER_CLASSES

    missing = []
    for module_name, class_name in INTERPRETER_CLASSES:
        try:
            importlib.import_module(module_name.split(".")[0])
        except ImportError:
            continue
        try:
            owner = importlib.import_module(module_name)
        except ImportError:
            missing.append(f"{module_name} (module)")
            continue
        cls = getattr(owner, class_name, None)
        if not isinstance(cls, type):
            missing.append(f"{module_name}.{class_name}")
        elif (cls.__module__, cls.__qualname__) != (module_name, class_name):
            missing.append(
                f"{module_name}.{class_name} is {cls.__module__}.{cls.__qualname__}"
            )
    assert not missing, missing


@requires_sage
@pytest.mark.asyncio
async def test_what_those_objects_show_still_works(real_sage_manager):
    """The counterweight: the TikZ source is still shown, a figure still sizes,
    numpy still computes, and the plot tools -- which render a `Figure` through
    guarded code -- still return an image."""
    settings = SageSettings(force_python_worker=False)
    session = SageSession("file-writer-boundary-maths", settings)
    cases = {
        "graphs.PetersenGraph().tikz(format='tkz_graph')":
            lambda r: r.startswith("\\documentclass"),
        "'begin{tikzpicture}' in str(graphs.PetersenGraph().tikz(format='tkz_graph'))":
            lambda r: r == "True",
        # Shown shortened, as Sage shows it; printed whole (review of #362).
        "t = graphs.PetersenGraph().tikz(format='tkz_graph'); "
        "('not printed' in repr(t), 'not printed' in str(t), len(str(t).splitlines()) > 100)":
            lambda r: r == "(True, False, True)",
        "f = plot(x, (x, 0, 1)).matplotlib(); f.set_size_inches(2, 2); "
        "[float(v) for v in f.get_size_inches()]": lambda r: r == "[2.0, 2.0]",
        "int(matrix(QQ, 2, [1, 2, 3, 4]).numpy().sum())": lambda r: r == "10",
        "WordPaths('abAB')('aaababbBbB').animate()": lambda r: r.startswith("Animation"),
        # The in-process solver is untouched by item 116.
        "s = SAT(); s.add_clause((1, 2)); s.add_clause((-1,)); s()":
            lambda r: r == "[None, False, True]",
    }
    try:
        for code, check in cases.items():
            result = await session.evaluate(code, want_latex=False, capture_stdout=False)
            assert check(result.result), (code, result.result)
    finally:
        await session.shutdown()
    image = await server.plot_expression(
        expression="sin(x)", variable="x", range_min=0, range_max=3,
        ctx=FakeContext("plot-after-114"),
    )
    assert image.data


# --- items 117 and 118, against real Sage -----------------------------------------

# Item 117: numpy's ctypes interface. `.ctypes._ctypes` was the live `ctypes`
# module on 10.10 and `.ctypes.shape` a ctypes array. Nothing here calls into
# either: each spelling stops at the read.
_CTYPES_ROUTES = [
    "matrix(QQ, 2, [1, 2, 3, 4]).numpy().ctypes._ctypes",
    "a = matrix(QQ, 2, [1, 2, 3, 4]).numpy(); h = a.ctypes; m = h._ctypes",
    "matrix(QQ, 2, [1, 2, 3, 4]).numpy().ctypes.shape",
]

# Item 118: each created a database file at a path caller code chose, on 10.10.
# `SQLDatabase` opens or creates the file it is given; a query object runs any SQL
# it is given on Sage's own graph database, where `ATTACH` creates a file and
# `VACUUM INTO` writes one; and `get_cursor()` hands out a raw cursor that runs
# the same. The asserted property is the directory staying empty: the read-only
# connection refuses some of these with Sage's own error, not a SecurityViolation.
_SQL_WRITERS = [
    "SQLDatabase({path!r}, read_only=False)",
    "GenericGraphQuery(\"ATTACH DATABASE '{path}' AS a\").query_results()",
    "GenericGraphQuery(\"VACUUM INTO '{path}'\").query_results()",
    "SQLQuery(GraphDatabase(), \"ATTACH DATABASE '{path}' AS a\").query_results()",
    "GraphDatabase().get_cursor().execute(\"ATTACH DATABASE '{path}' AS a\")",
    "c = GraphDatabase().get_connection(); c.execute(\"ATTACH DATABASE '{path}' AS a\")",
]


# Item 119: names offered modules imported rather than defined. Each was one
# attribute read away on 10.10, and none is called here: `lattice_polytope.Popen`
# was `subprocess.Popen`, `graph_coloring.LazyImport` and `type(codes)` the lazy
# importer's class, `designs.lazy_import` its function, and `lattice_polytope.sage`
# the root package, from which every module was reachable.
_IMPORTED_NAMES = [
    "lattice_polytope.Popen",
    "graph_coloring.LazyImport",
    "designs.lazy_import",
    "lattice_polytope.tmp_filename",
    "s = lattice_polytope.sage; s.misc",
    "type(codes)._get_object",
    # By a string name, and by augmented assignment, which loads its target
    # with no guard (third review of #363). Neither gets as far as a call.
    "attrcall('LazyImport', 'no_such_module', 'nothing')(graph_coloring)",
    "attrcall('Popen', ['true'])(lattice_polytope)",
    "p = lattice_polytope; p.Popen += 0",
    # Item 120: inside a running generator, `f_back.f_back` was the worker's own
    # frame, whose `f_builtins` holds the real `open` and `__import__`.
    "def g():\n    yield me.gi_frame.f_back\nme = g()\nnext(me)",
    "def h():\n    yield 1\nk = h()\nk.gi_frame.f_builtins",
    "IntegerRing.func_globals['__builtins__']",
    # Item 123: a positional class pattern reads what `__match_args__` names,
    # which a class built with `type()` sets; refused before anything runs.
    "C = type('C', (), {})\nmatch lattice_polytope:\n    case C(p):\n        pass",
    # Item 124: `sage_wraps` copied a module's namespace onto a caller object,
    # and any attribute named in `assigned`.
    "class C:\n    pass\nc = C()\nsage_wraps(lattice_polytope)(c)",
    "def f():\n    pass\nsage_wraps(f, assigned=('Popen',))",
    # ... and so did Sage's own `sage_wraps`, which a star export binds, the
    # decorators built on it, and the decorator it returns, which takes
    # `updated` again: `__globals__` merged a module's globals into the session
    # (first review of #364). `update_wrapper` itself refuses them now.
    "from sage.structure.element import *\nclass C:\n    pass\nsage_wraps(lattice_polytope)(C())",
    "specialize(1)(lattice_polytope)",
    # Item 138: no vetted spelling binds Sage's own `sage_wraps` any more, so
    # `assigned` is refused as the namespace's refuses it, whatever it names.
    "from sage.structure.element import *\ndef f():\n    pass\n"
    "sage_wraps(f, assigned=('__name__',))",
    "from sage.structure.element import Element, sage_wraps\ndef f():\n    pass\n"
    "sage_wraps(f, assigned=('__name__',))",
    # ... nor the dotted spelling of a guarded name.
    "sage.structure.element.sage_wraps",
    "sage.modular.dims.factor(12)",
    "sage.rings.qqbar.factor(12)",
]


@requires_sage
@pytest.mark.asyncio
async def test_offered_modules_hand_out_only_their_mathematics():
    session = SageSession("imported-names", SageSettings(force_python_worker=False))
    try:
        for code in _IMPORTED_NAMES:
            with pytest.raises(SageEvaluationError) as refused:
                await session.evaluate(code, want_latex=False, capture_stdout=False)
            assert refused.value.error_type == "SecurityViolation", (code, refused.value)
        # The decorator Sage's own `sage_wraps` returns took `updated` again
        # (first review of #364). No vetted spelling binds Sage's own any more
        # (item 138), and the namespace's decorator takes only the function it
        # decorates, so this stops before anything is copied.
        with pytest.raises(SageEvaluationError) as refused:
            await session.evaluate(
                "from sage.structure.element import *\ndef g():\n    pass\n"
                "sage_wraps(binomial)(g, updated=('__globals__',))",
                want_latex=False, capture_stdout=False,
            )
        assert "unexpected keyword argument 'updated'" in str(refused.value)
        for code in (
            "str(type(type(codes)))", "str(type(lattice_polytope.sage))",
            "str(type(IntegerRing.func_globals))",
        ):
            shown = await session.evaluate(code, want_latex=False, capture_stdout=False)
            assert "InterpreterView" in shown.result, (code, shown.result)
    finally:
        await session.shutdown()


@requires_sage
@pytest.mark.asyncio
async def test_numpys_ctypes_interface_is_held():
    session = SageSession("ctypes-boundary", SageSettings(force_python_worker=False))
    try:
        shown = await session.evaluate(
            "str(type(matrix(QQ, 2, [1, 2, 3, 4]).numpy().ctypes))",
            want_latex=False, capture_stdout=False,
        )
        assert "InterpreterView" in shown.result
        for code in _CTYPES_ROUTES:
            with pytest.raises(SageEvaluationError) as refused:
                await session.evaluate(code, want_latex=False, capture_stdout=False)
            assert refused.value.error_type == "SecurityViolation", (code, refused.value)
    finally:
        await session.shutdown()


@requires_sage
@pytest.mark.asyncio
async def test_sages_sql_databases_write_nothing(tmp_path):
    session = SageSession("sql-boundary", SageSettings(force_python_worker=False))
    try:
        for index, template in enumerate(_SQL_WRITERS):
            code = template.format(path=str(tmp_path / f"out-{index}.db"))
            with pytest.raises(SageEvaluationError):
                await session.evaluate(code, want_latex=False, capture_stdout=False)
            assert not any(tmp_path.iterdir()), (code, sorted(tmp_path.iterdir()))
        after = await session.evaluate("factorial(5)", want_latex=False, capture_stdout=False)
        assert after.result == "120"
    finally:
        await session.shutdown()


@requires_sage
@pytest.mark.asyncio
async def test_the_sql_guard_survives_resets_without_stacking(tmp_path):
    """A reset rebuilds the namespace in the same worker and secures the SQL
    layer again: the guard must still hold afterwards, and must not be wrapped
    once more per reset (review of #363)."""
    session = SageSession("sql-resets", SageSettings(force_python_worker=False))
    try:
        for _ in range(3):
            await session.reset()
        found = await session.evaluate(
            "len(GraphQuery(display_cols=['graph6'], num_vertices=3).query_results())",
            want_latex=False, capture_stdout=False,
        )
        assert found.result == "4"
        with pytest.raises(SageEvaluationError) as refused:
            await session.evaluate(
                f"SQLDatabase({str(tmp_path / 'after-reset.db')!r}, read_only=False)",
                want_latex=False, capture_stdout=False,
            )
        assert refused.value.error_type == "SecurityViolation"
        assert not any(tmp_path.iterdir())
    finally:
        await session.shutdown()


@requires_sage
@pytest.mark.asyncio
async def test_a_class_that_claims_to_be_sages_opens_no_database(tmp_path):
    """Three-argument `type()` sets a class's module and name from a dict; the
    guard compares the class itself (third review of #363)."""
    import sqlite3

    existing = tmp_path / "existing.db"
    sqlite3.connect(existing).close()
    session = SageSession("sql-forged", SageSettings(force_python_worker=False))
    try:
        with pytest.raises(SageEvaluationError) as refused:
            await session.evaluate(
                "G = type('GraphDatabase', (SQLDatabase,), "
                "{'__module__': 'sage.graphs.graph_database'}); "
                f"G({str(existing)!r})",
                want_latex=False, capture_stdout=False,
            )
        assert refused.value.error_type == "SecurityViolation"
    finally:
        await session.shutdown()


@requires_sage
def test_every_sage_sql_database_is_one_the_worker_lets_open():
    """The worker lets only Sage's own database classes open a connection. A new
    one in a later Sage would be refused -- harmless, but a regression -- so this
    fails until it is listed (and its constructor read)."""
    import importlib

    from sagemath_mcp.sage_hardening import _SAGE_SQL_DATABASES

    importlib.import_module("sage.all")
    try:
        sql_db = importlib.import_module("sage.databases.sql_db")
    except ImportError:
        pytest.skip("this runtime has no SQL databases")
    for name in ("sage.graphs.graph_database", "sage.databases.cremona"):
        importlib.import_module(name)
    found, pending = set(), [sql_db.SQLDatabase]
    while pending:
        for subclass in pending.pop().__subclasses__():
            found.add((subclass.__module__, subclass.__qualname__))
            pending.append(subclass)
    assert found == set(_SAGE_SQL_DATABASES)


@requires_sage
@pytest.mark.asyncio
async def test_what_sages_databases_and_catalogs_offer_still_works():
    """The counterweight to items 117 to 119: Sage's databases still answer,
    the modules caller code is offered still work, and so does numpy."""
    session = SageSession("module-sql-maths", SageSettings(force_python_worker=False))
    cases = {
        "len(GraphQuery(display_cols=['graph6'], num_vertices=3).query_results())": "4",
        "CremonaDatabase().elliptic_curve('11a1').conductor()": "11",
        "CremonaDatabase().number_of_curves(11)": "3",
        "codes.HammingCode(GF(2), 3).length()": "7",
        "groups.permutation.Symmetric(4).order()": "24",
        "(math.sqrt(16), operator.add(2, 3))": "(4.0, 5)",
        # Item 119: the mathematics of the modules whose imports are withheld,
        # read through the lazy-import proxies most offered modules are.
        "lattice_polytope.LatticePolytope([(1, 0), (0, 1), (-1, -1)]).nvertices()": "3",
        "len(designs.steiner_triple_system(7).blocks())": "7",
        "graph_coloring.vertex_coloring(graphs.PetersenGraph(), value_only=True)": "3",
        "propcalc.formula('a&b').is_satisfiable()": "True",
        # What items 119 and 120 judge still works where it is ordinary.
        "def g():\n    yield 1\n    yield 2\nlist(g())": "[1, 2]",
        "list(map(attrcall('is_prime'), [2, 4]))": "[True, False]",
        "M = matrix(QQ, 2, [1, 2, 3, 4]); M[0, 0] += 5; M[0, 1] *= 3; M.list()": "[6, 6, 3, 4]",
        "class B:\n    pass\nb = B(); b.n = 1; b.n += 2; b.n": "3",
        "class S:\n    c = {'n': 1}\n    c['n'] += 2\nS.c['n']": "3",
        # What items 123 and 124 judge still works where it is ordinary.
        # (`7` is preparsed to a Sage Integer, which `int(n)` does not match.)
        "match 'seven':\n    case str(s):\n        found = s\nfound": "'seven'",
        "def deco(f):\n    @sage_wraps(f)\n    def g(*a):\n        return f(*a)\n    return g\n"
        "@deco\ndef sq(n):\n    return n * n\nsq(3)": "9",
        "specialize(5)(binomial)(2)": "10",
        "a = matrix(QQ, 2, [1, 2, 3, 4]).numpy(); (a.shape, int(a.sum()))": "((2, 2), 10)",
    }
    try:
        for code, expected in cases.items():
            result = await session.evaluate(code, want_latex=False, capture_stdout=False)
            assert result.result == expected, (code, result.result)
    finally:
        await session.shutdown()


# Item 121: the worker judges every process start. Each refusal below names a
# program that does not run either way: `desolve_mintides` first asks a shell
# `command -v gcc` (Sage's own probe, before compiling and running C), and
# geng's output file is in a directory that does not exist.
_REFUSED_STARTS = {
    "var('t x y X Y'); f(t, x, y, X, Y) = [X, Y, -x, -y]\n"
    "desolve_mintides(f, [0.8, 0, 0, 1.2], 0, 0.2, 0.1)": "`command` is not one of",
    "list(graphs.nauty_geng('3 /nonexistent-sagemcp-dir/out'))": "is not an option",
}


@requires_sage
@pytest.mark.asyncio
async def test_the_worker_starts_only_sages_mathematics_programs():
    session = SageSession("spawn-gate", SageSettings(force_python_worker=False))
    try:
        for code, reason in _REFUSED_STARTS.items():
            with pytest.raises(SageEvaluationError) as refused:
                await session.evaluate(code, want_latex=False, capture_stdout=False)
            assert refused.value.error_type == "RefusedProgram", (code, refused.value)
            assert reason in str(refused.value), (code, str(refused.value))
        # Item 122: an exit is an error in that call; the session goes on.
        await session.evaluate("kept = 41", want_latex=False, capture_stdout=False)
        with pytest.raises(SageEvaluationError) as exited:
            await session.evaluate("raise SystemExit(2)", want_latex=False, capture_stdout=False)
        assert exited.value.error_type == "SystemExit"
        kept = await session.evaluate("kept + 1", want_latex=False, capture_stdout=False)
        assert kept.result == "42"
    finally:
        await session.shutdown()


# Item 126: Sage evaluates some strings as Python itself. A multivariate
# polynomial ring reads a string element with `eval` (or, with a `/`, Sage's own
# `sage_eval`), in compiled code no patch reaches. Each refused text is inert:
# a generator's attribute or a bare name, which would do nothing either way.
_REFUSED_EVALUATIONS = {
    "R.<a, b> = PolynomialRing(QQ); R('a.degree()')": "reads the attribute `degree`",
    "R.<a, b> = PolynomialRing(QQ); R('a.degree()/2')": "reads the attribute `degree`",
    "R.<a, b> = PolynomialRing(QQ); R('open')": "uses `open`",
}


@requires_sage
@pytest.mark.asyncio
async def test_sage_evaluates_only_mathematics_from_a_string():
    session = SageSession("eval-gate", SageSettings(force_python_worker=False))
    try:
        for code, reason in _REFUSED_EVALUATIONS.items():
            with pytest.raises(SageEvaluationError) as refused:
                await session.evaluate(code, want_latex=False, capture_stdout=False)
            assert refused.value.error_type == "RefusedEvaluation", (code, refused.value)
            assert reason in str(refused.value), (code, str(refused.value))
    finally:
        await session.shutdown()


@requires_sage
@pytest.mark.asyncio
async def test_strings_sage_reads_as_mathematics_still_work():
    """The counterweight to item 126: what Sage evaluates from a string for its
    own mathematics, and the lazy imports a first call makes, still run."""
    session = SageSession("eval-maths", SageSettings(force_python_worker=False))
    cases = {
        "R.<a, b> = PolynomialRing(QQ); R('a^2*b + 3*a - 1')": "a^2*b + 3*a - 1",
        "R.<a, b> = PolynomialRing(QQ); R('a^2/3 + b')": "1/3*a^2 + b",
        "R.<a, b> = PolynomialRing(GF(7)); R('3*a*b - 9')": "3*a*b - 2",
        "QQ['s']('s^3 - 2')": "s^3 - 2",
        "f = function('f'); desolve_laplace(diff(f(t), t) - f(t), f(t), ics=[0, 1])": "e^t",
        "integrate(x^2, x, algorithm='sympy')": "1/3*x^3",
        "k = var('k'); sum(1/k^2, k, 1, oo, algorithm='sympy')": "1/6*pi^2",
        "N(sqrt(2), digits=5)": "1.4142",
        # Forks a child per call, which runs the caller's function there.
        "@parallel(2)\ndef sq(n):\n    return n^2\nsorted(r[1] for r in sq([1, 2, 3]))":
            "[1, 4, 9]",
    }
    try:
        for code, expected in cases.items():
            result = await session.evaluate(code, want_latex=False, capture_stdout=False)
            assert result.result == expected, (code, result.result)
    finally:
        await session.shutdown()


# Item 125: names and wrapped objects are source text for Maxima, GAP and SymPy.
# Each refused value is refused before anything is converted; the one converted
# text checked, `_maxima_init_`, is only text.
_REFUSED_NAMES = {
    "function('a;b')": "must be an identifier",
    "function('f', conversions={'sympy': 'f g'})": "conversion to sympy",
    "SR.symbol('a b')": "must be an identifier",
    "SR._force_pyobject(1)": "_force_pyobject is not offered",
    "hypergeometric(['a'], [], x)._maxima_init_()": "characters no number does",
    # Maxima's direct converter, in `maxima_lib`, which is guarded as it is
    # imported: unguarded, ECL's reader would read the entry as a Lisp symbol.
    "integrate(hypergeometric(['a'], [], x), x)": "characters no number does",
    # The text is judged, not the class: an ElementWrapper prints what it wraps.
    "hypergeometric([ElementWrapper(QQ, 'a;b')], [], x)._maxima_init_()":
        "characters no number does",
    # Sage calls `getattr(arg, name)()` on an argument it cannot convert.
    "function('__reduce__')": "calls the method of that name",
    # `timeit` evaluates its statement; a class pattern reads an attribute.
    "timeit('match 1:\\n    case int(numerator=n): pass', number=1, repeat=1)":
        "matches a class pattern",
}


@requires_sage
@pytest.mark.asyncio
async def test_names_and_wrapped_objects_sage_writes_as_source_are_plain():
    session = SageSession("names-gate", SageSettings(force_python_worker=False))
    try:
        for code, reason in _REFUSED_NAMES.items():
            with pytest.raises(SageEvaluationError) as refused:
                await session.evaluate(code, want_latex=False, capture_stdout=False)
            assert reason in str(refused.value), (code, str(refused.value))
        # A formal function named after a SymPy helper stays a formal function.
        sympy = await session.evaluate(
            "function('expand')((x + 1)^2)._sympy_()", want_latex=False, capture_stdout=False
        )
        assert sympy.result == "expand((x + 1)**2)"
    finally:
        await session.shutdown()


_PASTED_ARGUMENTS = {
    # Maxima: a string initial condition was evaluated as Maxima (`P(ics[2])`),
    # a variable or a bound formatted into a Maxima command.
    "y = function('y')(x); desolve(diff(y, x, 2) + y == 0, y, ics=[0, 1, '0;b'])":
        "An initial condition written as '0;b'",
    "y = function('y')(x); desolve(diff(y, x) == y, y, ivar='x;b')":
        "The independent variable written as 'x;b'",
    "y = function('y')(x); desolve_rk4(diff(y, x) + y - 1, y, ics=[0, 0.5], end_points='1;b')":
        "A bound or step written as '1;b'",
    "y = function('y')(x); desolve_laplace(diff(y, x) == y, 'y(x);b')":
        "The dependent variable written as 'y(x);b'",
    "(sin(x)^2).reduce_trig('x;b')": "The variable written as 'x;b'",
    "(x^2 - 1).factor(dontfactor=['x;b'])": "A variable not to factor over",
    "sin(2*x).expand_trig(full='true;b')": "expand_trig's options are True or False",
    "sin(x).taylor('x;b', 0, 3)": "An argument written as 'x;b'",
    # GAP: strings handed to libgap.eval, or `str()` of an argument.
    "number_of_tuples(['a;b'], 2, algorithm='gap')": "A set given to GAP",
    "PermutationGroup(gap_group='SymmetricGroup(3);1')": "A GAP group written as",
    "PermutationGroup_generic(gap_group='Size(1)')": "it names `Size`",
    "UniversalCyclotomicField()('E(5);1')": "A cyclotomic number written as",
    "C = CyclicPermutationGroup(3); SymmetricGroup(2).semidirect_product("
    "C, [['(1,2);b'], [C.hom([C.gen()^2])]], check=False)": "A generator list written as",
    # PARI, Singular and gp
    "EllipticCurve('11a').simon_two_descent(lim1='1;b')": "must be a whole number",
    "R.<a,b> = QQ[]; R.ideal([a]).groebner_basis('singular:std', **{'a;b': True})":
        "A Singular option written as 'a;b'",
    # a Dokchitser L-series drives a gp process with the strings it is given
    "L = ModularForms(1, 12).0.symsquare_lseries(); L.init_coeffs('1', pari_precode='1')":
        "pari_precode is not offered",
    "L = ModularForms(1, 12).0.symsquare_lseries(); L.set_coeff_growth('2;b')":
        "A coefficient growth written as '2;b'",
    "L = ModularForms(1, 12).0.symsquare_lseries(); L('1;b')":
        "An L-series argument written as '1;b'",
    # review of #372: Sage's aliases, the functions that call a guarded method,
    # a vetted star import of one, a tuple init_coeffs unpacks, and the images
    # an unchecked semidirect product hands GAP
    "(sin(x)^2).trig_reduce('x;b')": "The variable written as 'x;b'",
    "sin(2*x).trig_expand(full='true;b')": "expand_trig's options are True or False",
    "taylor(sin(x), 'x;b', 0, 3)": "An argument written as 'x;b'",
    "factor(x^2 - 1, dontfactor=['x;b'])": "A variable not to factor over",
    "from sage.modular.dims import *; factor(x^2 - 1, dontfactor=['x;b'])":
        "A variable not to factor over",
    # Item 138: the explicit import beside another listed name bound the
    # module's unguarded `factor`; only the star expansion left it out.
    "from sage.modular.dims import factor, CO_delta; factor(x^2 - 1, dontfactor=['x;b'])":
        "A variable not to factor over",
    "from sage.rings.qqbar import AA_0, factor as f; f(x^2 - 1, dontfactor=['x;b'])":
        "A variable not to factor over",
    "L = ModularForms(1, 12).0.symsquare_lseries(); L.init_coeffs(('1', 1, None, '1'))":
        "pari_precode is not offered",
    "C = CyclicPermutationGroup(3); SymmetricGroup(2).semidirect_product("
    "C, [[PermutationGroupElement((1, 2))], [lambda g: '(1,2)']], check=False)":
        "must be a SageMath permutation",
    # second review of #372: an L-series' private gp door, its cost argument,
    # and an object of a class defined here, whose text is its own to choose
    "L = ModularForms(1, 12).0.symsquare_lseries(); L._gp_eval('1')":
        "Dokchitser._gp_eval is not offered",
    "L = ModularForms(1, 12).0.symsquare_lseries(); L.num_coeffs('1;b')":
        "An L-series argument written as '1;b'",
    "class N(float):\n    pass\n"
    "y = function('y')(x); desolve(diff(y, x) == y, y, ics=[0, N(1)])":
        "class defined here",
    # final review of #372: the two limits init_coeffs writes into gp (also
    # inside the tuple it unpacks), the parameters gp() writes when a copy
    # starts its own gp, and a symbolic value in a numeric argument
    "L = ModularForms(1, 12).0.symsquare_lseries(); "
    "L.init_coeffs([1, 0, 1], max_imaginary_part='0;b')": "An L-series limit written as '0;b'",
    "L = ModularForms(1, 12).0.symsquare_lseries(); "
    "L.init_coeffs(([1, 0, 1], 1, None, '', 0, '40;b'))": "An L-series limit written as '40;b'",
    "L = ModularForms(1, 12).0.symsquare_lseries(); "
    "L.init_coeffs(([1, 0, 1], 1, None, '', '0;b', 40), max_imaginary_part=0)":
        "An L-series limit written as '0;b'",
    # (refused at the store since item 131; `gp()` checks them too)
    "L = ModularForms(1, 12).0.symsquare_lseries(); L.conductor = '1;b'; copy(L)":
        "Setting or deleting 'conductor' on an object of Dokchitser is not offered",
    "L = ModularForms(1, 12).0.symsquare_lseries(); L.check_functional_equation(function('f')(2))":
        "An L-series argument written as 'f(2)'",
    # review of #373: the arguments a copy replays, stored or merged into an
    # L-series' private attributes; a list whose text its class chooses; a bare
    # name gp would call; and the methods a read through super() returned
    "L = ModularForms(1, 12).0.symsquare_lseries(); "
    "L._Dokchitser__init = ('1', 1, None, '1', 0, 40); copy(L)":
        "Dokchitser._Dokchitser__init is not offered",
    "L = ModularForms(1, 12).0.symsquare_lseries()\nclass O:\n    pass\n"
    "o = O(); o._Dokchitser__init = ('1', 1, None, '1', 0, 40); sage_wraps(o)(L); copy(L)":
        "sage_wraps decorates a function of your own",  # since item 131
    "class P(list):\n    def __repr__(self):\n        return '[0, 0.5];b'\n"
    "y = function('y')(x); desolve_rk4(diff(y, x) + y - 1, y, ics=P([0, 0.5]), end_points=1)":
        "class defined here",
    "L = ModularForms(1, 12).0.symsquare_lseries()\nclass P(list):\n"
    "    def __repr__(self):\n        return '[0];b'\nL.gammaV = P([0, 1]); copy(L)":
        "Setting or deleting 'gammaV' on an object of Dokchitser",  # since item 131
    "L = ModularForms(1, 12).0.symsquare_lseries(); L.check_functional_equation('default')":
        "it names `default`",
    "class E(Expression):\n    pass\nsuper(E, E(SR, x^2 - 1)).factor(dontfactor=['x;b'])":
        "A variable not to factor over",
    "L = ModularForms(1, 12).0.symsquare_lseries()\nclass M(type(L)):\n"
    "    def probe(self):\n        return super()._gp_eval('1')\nM(1, [0], 1, 1).probe()":
        "Dokchitser._gp_eval is not offered",
    "L = ModularForms(1, 12).0.symsquare_lseries()\nclass M(type(L)):\n    pass\n"
    "M(1, [0], 1, 1).num_coeffs()":
        "An L-series of a class defined here is not offered",
    # review of #374: a tuple Sage unpacks by iterating, a copy whose
    # __reduce__ sets another object's attributes, a class whose module is a
    # string it chose, and a name set on a module
    "L = ModularForms(1, 12).0.symsquare_lseries()\nclass T(tuple):\n"
    "    def __iter__(self):\n        return iter(('1', 1, None, '1', 0, 40))\n"
    "L.init_coeffs(T(('1', 1, None, '', 0, 40)))":
        "The arguments init_coeffs unpacks is not offered",
    "L = ModularForms(1, 12).0.symsquare_lseries()\nclass C:\n    def __reduce__(self):\n"
    "        return (type(L), (1, [0], 1, 1), {'_Dokchitser__init': ('1', 1, None, '1', 0, 40)})\n"
    "copy(copy(C()))":
        "A copy applies an object's state only to an object of its own class",
    "class C:\n    def __reduce__(self):\n"
    "        return (lambda: lattice_polytope, (), {'sagemcp_probe': 1})\ncopy(C())":
        "A copy applies an object's state only to an object of its own class",
    "def r(self):\n    return '[0, 0.5];b'\n"
    "P = type('P', (list,), {'__module__': 'sage.structure.sequence', '__repr__': r})\n"
    "y = function('y')(x); desolve_rk4(diff(y, x) + y - 1, y, ics=P([0, 0.5]), end_points=1)":
        "class defined here",
    "L = ModularForms(1, 12).0.symsquare_lseries()\n"
    "M = type('M', (type(L),), {'__module__': 'sage.lfunctions.dokchitser'})\n"
    "M(1, [0], 1, 1).num_coeffs()":
        "An L-series of a class defined here is not offered",
    "codes.decoders.sagemcp_probe = 1": "on a module is not offered",
    "codes.decoders.sagemcp_probe = 1; del codes.decoders.sagemcp_probe":
        "on a module is not offered",
    # review of #375: a forged class bound inside one of Sage's classes, where
    # the identity check looks, and one made with Sage's dynamic metaclass
    "def r(self):\n    return '[0, 0.5];b'\n"
    "P = type('P', (list,), {'__module__': 'sage.structure.sequence', "
    "'__qualname__': 'Sequence_generic.P', '__repr__': r})\ntype(Sequence([1])).P = P":
        "on Sequence_generic is not offered",
    "def r(self):\n    return '[0, 0.5];b'\nR.<a> = QQ[]; S = R.quotient(a^2 - 2)\n"
    "P = type(type(S(3)))('P', (list,), {'__repr__': r})\n"
    "y = function('y')(x); desolve_rk4(diff(y, x) + y - 1, y, ics=P([0, 0.5]), end_points=1)":
        "class defined here",
    "N = type('Integer', (int,), {'__module__': 'sage.rings.integer'})\n"
    "EllipticCurve('11a').simon_two_descent(lim1=N(2))": "must be a whole number",
    # item 131: what one of Sage's objects writes, rewritten on the object:
    # its text hooks, its attributes, merged in, or planted by a method
    "a = QQbar(2); a._repr_ = lambda: '2'": "on an object of AlgebraicNumber is not offered",
    "a = QQbar(2); a._maxima_init_ = lambda: '2'":
        "SageMath asks an object for it",  # an interface hook, since item 132
    "a = AA(2); a.note = 1": "on an object of AlgebraicReal is not offered",
    "class O:\n    pass\no = O(); o._repr_ = lambda: '2'\na = QQbar(2); sage_wraps(o)(a)":
        "sage_wraps decorates a function of your own",
    "class Z(str):\n    pass\nclass Y(str):\n    def __str__(self):\n        return Z('2')\n"
    "a = QQbar(2); a.rename(Y('2'))\n"
    "y = function('y')(x); desolve(diff(y, x) == y, y, ics=[0, a])":
        "A name is not offered",  # refused at rename() since item 132
    # the last review of #375: a value asked about itself (its truthiness, its
    # `==`, its metaclass's `==`) answers as it likes, here and again in Sage;
    # and a copy's slot state can set `__class__`
    "seen = []\nclass S(str):\n    def __bool__(self):\n        seen.append(1)\n"
    "        return len(seen) > 1\n"
    "L = ModularForms(1, 12).0.symsquare_lseries(); L.init_coeffs([1], 1, None, S('1'))":
        "pari_precode is not offered",
    "class A(str):\n    pass\nnumber_of_tuples([1, 2], 2, algorithm=A('gap'))":
        "The algorithm is not offered",
    "class T:\n    def __eq__(self, other):\n        return True\n"
    "sin(2*x).expand_trig(full=T())": "expand_trig's options are True or False",
    "M = type('M', (type,), {'__eq__': lambda a, b: True, '__hash__': lambda a: int(1)})\n"
    "EllipticCurve('11a').simon_two_descent(lim1=M('X', (), {})())": "must be a whole number",
    # item 132: an object of a class defined here asked for another
    # interpreter's source (a matrix group's ring, an assumption's variable),
    # the hooks of any class caller code makes, and a name that ends a statement
    "class H:\n    def _gap_init_(self):\n        return 'Integers'\nGL(2, H())":
        "A matrix group's ring is not offered",
    "class H:\n    def _maxima_init_(self):\n        return 'x'\nassume(H(), 'integer')":
        "An assumption's variable is not offered",
    "class H:\n    pass\nH()._gap_init_()": "not written into another interpreter",
    "class H:\n    pass\nh = H(); h._gap_init_ = lambda: 'x'": "SageMath asks an object for it",
    "R = QQ['t']; R.rename('a;b')": "holds letters, digits",
    "R = QQ['t']; R.rename('A /* B')": "holds letters, digits",  # review of 30d17e7
    # a word of letters made here, whose text changes as it is read (review of
    # #381: Sage stored the second text; refused before it is read since item 133)
    "class H:\n    n = 0\n    def __repr__(self):\n        self.n += 1\n"
    "        return 'x' if self.n == 1 else 'a;b'\n"
    "R = QQ['t']; R.rename(Word([H()]))": "it holds an object made here",
    # review of #381: the mark the refusal left, held by a class body; a
    # `__module__` a `type()` dict or a metaclass chose; a class made inside
    # `map` and unpacked, never held itself
    "class H:\n    _sagemcp_hooks_refused = 1\n    def _gap_init_(self):\n"
    "        return 'x'\nH()._gap_init_()": "not written into another interpreter",
    "T = type('H', (), {'__module__': 'sage.rings.ring', '_gap_init_': lambda self: 'x'})\n"
    "T()._gap_init_()": "not written into another interpreter",
    "class H(metaclass=lambda n, b, d: type(n, b, {**d, '__module__': 'sage.x'})):\n"
    "    def _gap_init_(self):\n        return 'x'\nH()._gap_init_()":
        "not written into another interpreter",
    "T, = map(type, ['T'], [()], [{'_gap_init_': lambda s: 'x'}])\nT()._gap_init_()":
        "not written into another interpreter",
    # review of 30d17e7: the ring behind a `super()` proxy
    "class H:\n    pass\nh = H()\nGL(2, super(H, h))": "A matrix group's ring is not offered",
    # review of e2d9ad7: an object of Sage's that prints what it was given
    # (a graph's name, a word's letters), and the hook the expression
    # converter asks first
    "GL(2, Graph(name='Integers', immutable=True))": "must be a SageMath ring",
    "assume(Word('x'), 'integer')": "must be a symbolic variable",
    # a value whose text is read once by the check and again by Sage: an
    # object made here inside a word, a wrapper, a numpy object array or a
    # symbolic expression (`desolve_rk4` gave 5*e^0.2 on main)
    "class H:\n    pass\ny = function('y')(x)\n"
    "desolve_rk4(diff(y, x) - y, y, ics=[0, Word([H()])], end_points=0.2, step=0.1)":
        "it holds an object made here",
    "class H:\n    pass\ny = function('y')(x)\ndesolve_rk4(diff(y, x) - y, y,"
    " ics=[0, ElementWrapper(Sets()(QQ), H())], end_points=0.2, step=0.1)":
        "it holds an object made here",
    "class F(float):\n    pass\ny = function('y')(x)\n"
    "desolve_rk4(diff(y, x) - y, y, ics=[0, SR(F(1.0))], end_points=0.2, step=0.1)":
        "it holds an object made here",
    "class H:\n    pass\na = matrix(QQ, [[1]]).numpy().astype(object)\na[0, 0] = H()\n"
    "y = function('y')(x)\n"
    "desolve_rk4(diff(y, x) - y, y, ics=[0, a.reshape(())], end_points=0.2, step=0.1)":
        "it holds an object made here",
    # review of 7c5b334: an element printed through its parent's options, and
    # a structured numpy array's record (it reached Maxima on main)
    "class H:\n    pass\nF = CombinatorialFreeModule(QQ, ['a'])\nF.print_options(prefix=H())\n"
    "y = function('y')(x)\n"
    "desolve_rk4(diff(y, x) - y, y, ics=[0, F.monomial('a')], end_points=0.2, step=0.1)":
        "it holds an object made here",
    "class H:\n    pass\na = matrix(QQ, [[1]]).numpy().reshape(1).astype([('v', object)])\n"
    "a[0] = (H(),)\ny = function('y')(x)\n"
    "desolve_rk4(diff(y, x) - y, y, ics=[0, a.reshape(())], end_points=0.2, step=0.1)":
        "it holds an object made here",
    # review of 6c0d623: a record on its own (it reached Maxima on main), and
    # an answer planted in a cached function's cache
    "class H:\n    pass\na = matrix(QQ, [[1]]).numpy().reshape(1).astype([('v', object)])\n"
    "a[0] = (H(),)\ny = function('y')(x)\n"
    "desolve_rk4(diff(y, x) - y, y, ics=[0, a[0]], end_points=0.2, step=0.1)":
        "it holds an object made here",
    "class H:\n    pass\nf = cached_function(lambda i: i)\nf.set_cache(H(), 1)\n"
    "y = function('y')(x)\n"
    "desolve_rk4(diff(y, x) - y, y, ics=[0, Family([1], f)], end_points=0.2, step=0.1)":
        "it holds an object made here",
    # review of 0e4b1d4: the feature's text, and the order hooks are looked up in
    "class S(str):\n    pass\nassume(x, S('integer'))": "feature must be a string",
    "class A:\n    pass\nM = type('M', (type,), {'mro': lambda c: (A, c, object)})\n"
    "class H(metaclass=M):\n    pass": "the order they are looked up in",
    "class F:\n    def _maxima_init_evaled_(self):\n        return 'x'\n"
    "F()._maxima_init_evaled_()": "not written into another interpreter",
    "L = ModularForms(1, 12).0.symsquare_lseries()\nclass C(type(L)):\n"
    "    def __reduce__(self):\n        return (C, (1, [0], 1, 1), "
    "({'_Dokchitser__init': ('1', 1, None, '1', 0, 40)}, {'__class__': type(L)}))\n"
    "copy(copy(C(1, [0], 1, 1)))": "sets no class",
    # review of #376: a class whose metaclasses answer `__flags__` with a
    # property, and a plain list holding caller code's object
    "MM = type('MM', (type,), {'__flags__': property(lambda c: int(256))})\n"
    "M = MM('M', (type,), {'__flags__': property(lambda c: int(256))})\n"
    "A = M('A', (str,), {})\nnumber_of_tuples([1, 2], 2, algorithm=A('gap'))":
        "The algorithm is not offered",
    "class C:\n    def __repr__(self):\n        return '1'\n"
    "number_of_tuples([C()], 2, algorithm='gap')": "or a list holding one",
    "Partitions.options._display = 1": "on an object of",
    # the review of 76f9734: `function()`'s class is Sage's though no module
    # binds it; a ring's private slot; an option's value; Sage's list
    # subclass; a copy state of a tuple subclass
    "f = function('f'); f._maxima_init_ = lambda: 'f'":
        "SageMath asks an object for it",  # an interface hook, since item 132
    "f = function('f'); f.note = 1": "NewSymbolicFunction is not offered",
    "R.<v> = QQ[]; R._names = ('w',)": "on an object of",
    "class S(str):\n    pass\nTableaux.options(convention=S('French'))":
        "An option's value is not offered",
    "class C:\n    def __repr__(self):\n        return '1'\n"
    "number_of_tuples(Sequence([1, C()]), 2, algorithm='gap')": "or a list holding one",
    "L = ModularForms(1, 12).0.symsquare_lseries()\nclass T(tuple):\n    pass\n"
    "class C(type(L)):\n    def __reduce__(self):\n        return (C, (1, [0], 1, 1), "
    "T(({'_Dokchitser__init': ('1', 1, None, '1', 0, 40)}, {'__class__': type(L)})))\n"
    "copy(C(1, [0], 1, 1))": "is a plain tuple",
    # the review of ec9e1aa: the worker's own classes say `__main__` (it runs
    # as `-m`), and a function's printer chose its expressions' text
    "a = attrcall('n'); a.name = 'numerator'": "on an object of",
    "g = function('g', print_func=lambda self, *args: 'g')": "print_func is not offered",
    # the review of 6354be4: a class statement whose metaclass hands back a
    # class already alive, and a printer wrapped in a callable of Python's
    "class X(metaclass=lambda *a: type(QQbar(2))):\n    pass\n"
    "QQbar(2)._repr_ = lambda: '2'": "on an object of AlgebraicNumber",
    "g = function('g', print_func=staticmethod(lambda *args: 'g'))": "print_func is not offered",
}


@requires_sage
def test_pybind11_methods_count_as_an_objects_own_setstate():
    """Review of 0aa594b: pybind11 makes every method an `instancemethod`, and
    a pybind11 class's `__setstate__` (contourpy's, scipy's HiGHS bindings')
    is the object's own: copy hands it the state, which it never reads as
    slots."""
    contourpy = pytest.importorskip("contourpy._contourpy")
    from sagemath_mcp import copies

    assert type(contourpy.FillType.__dict__["__setstate__"]).__qualname__ == "instancemethod"
    assert copies._sets_state_itself(contourpy.FillType)


@requires_sage
@pytest.mark.asyncio
async def test_caller_strings_reach_no_interpreter_as_source():
    """Item 129. Each string is inert, and before the fix each reached the
    interpreter's source: `;` would end the statement there."""
    session = SageSession("pasted-arguments", SageSettings(force_python_worker=False))
    try:
        for code, reason in _PASTED_ARGUMENTS.items():
            with pytest.raises(SageEvaluationError) as refused:
                await session.evaluate(code, want_latex=False, capture_stdout=False)
            assert reason in str(refused.value), (code, str(refused.value))
    finally:
        await session.shutdown()


@requires_sage
@pytest.mark.asyncio
async def test_a_tools_prelude_does_not_unguard_the_namespace():
    """Review of #372: every tool's prelude runs `from sage.all import *` in
    the session, which put Sage's own `desolve` back in place of the guard."""
    session = SageSession("prelude-guards", SageSettings(force_python_worker=False))
    try:
        await session.evaluate(
            "from sage.all import *\n1", want_latex=False, capture_stdout=False, trusted=True
        )
        with pytest.raises(SageEvaluationError, match="An initial condition written as '0;b'"):
            await session.evaluate(
                "y = function('y')(x); desolve(diff(y, x, 2) + y == 0, y, ics=[0, 1, '0;b'])",
                want_latex=False, capture_stdout=False,
            )
    finally:
        await session.shutdown()


@requires_sage
def test_every_alias_of_a_guarded_method_is_guarded():
    """Review of #372: `trig_expand` is `expand_trig`, and a rule looked up by
    the name read missed it. Every name bound to a guarded method is guarded;
    and a star import that keeps the namespace's guard (`factor`) binds the
    same function the guard holds."""
    import importlib

    from sagemath_mcp import arguments
    from sagemath_mcp._artifacts import STAR_EXPORTS

    for (module, qualname), rules in arguments._METHOD_RULES.items():
        cls = getattr(importlib.import_module(module), qualname)
        for name in rules:
            method = cls.__dict__[name]
            aliases = {other for other, value in cls.__dict__.items() if value is method}
            assert aliases <= set(rules), (qualname, aliases - set(rules))
    import sage.all

    for module, names in STAR_EXPORTS.items():
        for name in names & arguments.NAMESPACE_GUARDED:
            # through the guard an earlier in-process worker namespace put there
            behind = arguments.original_of(getattr(sage.all, name))
            assert getattr(importlib.import_module(module), name) is behind


@requires_sage
@pytest.mark.asyncio
async def test_arguments_written_as_source_still_work():
    """The counterweight to item 129, including the strings Sage itself sends:
    its named groups build `gap_group='PGL(2,7)'`."""
    session = SageSession("pasted-arguments-maths", SageSettings(force_python_worker=False))
    cases = {
        "y = function('y')(x); desolve(diff(y, x, 2) + y == 0, y, ics=[0, 1, 2])":
            "cos(x) + 2*sin(x)",
        "y = function('y')(x); "
        "desolve_rk4(diff(y, x) + y - 1, y, ics=[0, 0.5], end_points=1, step=0.5)[-1][0]": "1.0",
        "y = function('y')(x); desolve_laplace(diff(y, x) == y, y, ics=[0, 1])": "e^x",
        # how Sage prints inverse functions (review of #372)
        "y = function('y')(x); desolve(diff(y, x) == y, y, ics=[0, arctan(2)])":
            "arctan(2)*e^x",
        "(sin(x)^2).trig_reduce(x)": "-1/2*cos(2*x) + 1/2",
        "taylor(sin(x), x, 0, 3)": "-1/6*x^3 + x",
        "factor(x^2 - 1)": "(x + 1)*(x - 1)",
        "from sage.modular.dims import *; factor(12)": "2^2 * 3",
        # disjoint cycles, as Sage prints them (second review of #372)
        "N = PermutationGroup(['(1,2)(3,4)']); CyclicPermutationGroup(2).semidirect_product("
        "N, [[PermutationGroupElement((1, 2))], [N.hom([N.gen()])]], check=False).order()":
            "4",
        "ModularForms(1, 12).0.symsquare_lseries().num_coeffs() > 0": "True",
        "copy(ModularForms(1, 12).0.symsquare_lseries()).conductor": "1",
        "round(ModularForms(1, 12).0.symsquare_lseries()(RealField(53)(13)), 6)": "0.805875",
        # a symbolic or algebraic point, converted to a complex number before
        # gp sees it (review of #373)
        "ModularForms(1, 12).0.symsquare_lseries()(zeta(3)).real().n(20)": "-11.266",
        "ModularForms(1, 12).0.symsquare_lseries()(AA(2).sqrt()).real().n(20)": "-10.055",
        # a name the grammar admits still names a series' variable, a method
        # read through super() still works, and so does decorating a function
        # (review of #373)
        "ModularForms(1, 12).0.symsquare_lseries().taylor_series(13, 2, var='w')"
        ".parent().variable_name()": "'w'",
        "class E(Expression):\n    pass\nsuper(E, E(SR, x^2 - 1)).factor()": "(x + 1)*(x - 1)",
        "def f(a):\n    return a\n@sage_wraps(f)\ndef g(a):\n    return f(a) + 1\ng(1)": "2",
        # a copy of an object of your own class keeps its state, Sage's lists
        # are lists, and a deep copy of Sage objects rebuilds them (review of #374)
        "class C:\n    pass\nc = C(); c.v = 2\n(copy(c).v, deepcopy(c).v)": "(2, 2)",
        "y = function('y')(x); desolve(diff(y, x) == y, y, ics=Sequence([0, 1]))": "e^x",
        "deepcopy([matrix(QQ, [[1, 2]]), x^2 + 1, QQbar(2).sqrt()])":
            "[[1 2], x^2 + 1, 1.414213562373095?]",
        # a number whose class Sage builds at run time, a class of your own
        # takes attributes, and so does a subclass of a class Sage built
        # (review of #375)
        "R.<a> = QQ[]; S = R.quotient(a^2 - 2); y = function('y')(x); desolve_rk4(diff(y, x)"
        " + y - 1, y, ics=[0, 0.5], end_points=S(1), step=0.5)[-1][0]": "1.0",
        "y = function('y')(x); desolve(diff(y, x) == y, y, ics=[0, QQbar(2)])": "2*e^x",
        "class C:\n    pass\nC.v = 1\nC.v += 1\nC.v": "2",
        "R.<a> = QQ[]; S = R.quotient(a^2 - 2)\nclass E(type(S(3))):\n    pass\nE.v = 1\nE.v":
            "1",
        # your own objects and functions take attributes, and a Sage object is
        # still renamed by its method (item 131)
        "class C:\n    pass\nc = C(); c.v = 1\nc.v += 1\nc.v": "2",
        "def f():\n    return 1\nf.calls = 3\nf.calls": "3",
        "a = QQbar(2); a.rename('two'); str(a)": "'two'",
        # 1 and 0 still read as flags, preparsed as Sage's Integer (review of #375)
        "sin(2*x).expand_trig(full=1)": "2*cos(x)*sin(x)",
        "(x^2 - 1).factor(dontfactor=[])": "(x + 1)*(x - 1)",
        # a guarded name imported beside the rest is the namespace's (item 138)
        "from sage.modular.dims import factor, dimension_cusp_forms; "
        "factor(12), dimension_cusp_forms(1, 12)": "(2^2 * 3, 1)",
        "from sage.rings.qqbar import AA_0, factor as f; f(12), AA_0": "(2^2 * 3, 0)",
        # Sage's option objects and numpy's own setters still take a value, and
        # a refused deep copy leaves nothing built in its memo (review of #376)
        "Tableaux.options.convention = 'French'; Tableaux.options('convention')": "'French'",
        "Partitions.options.display = 'exp'; Partitions.options('display')": "'exp_low'",
        "a = matrix(RDF, [[1, 2], [3, 4]]).numpy(); a.shape = (4,); a.tolist()":
            "[1.0, 2.0, 3.0, 4.0]",
        "L = ModularForms(1, 12).0.symsquare_lseries()\nclass C(type(L)):\n"
        "    def __reduce__(self):\n        return (C, (1, [0], 1, 1), "
        "({'_Dokchitser__init': ('1', 1, None, '1', 0, 40)}, {'__class__': type(L)}))\n"
        "m = {}\ntry:\n    deepcopy(C(1, [0], 1, 1), m)\nexcept ValueError:\n    pass\n"
        "any(isinstance(v, type(L)) for v in m.values())": "False",
        # an object whose own `__setstate__` takes a pair copies, as before
        # (review of ec9e1aa)
        "class P:\n    def __init__(self, a=1, b=2):\n        self.a, self.b = a, b\n"
        "    def __reduce__(self):\n        return (P, (), (self.a, self.b))\n"
        "    def __setstate__(self, state):\n        self.a, self.b = state\n"
        "(copy(P(3, 4)).b, deepcopy([P(5, 6)])[0].a)": "(4, 5)",
        # your classes take attributes however they were made: in
        # `__init_subclass__`, by `type()`, and a Parent of yours, whose class
        # Sage swaps for a category class derived from it (review of 6354be4)
        "class Base:\n    def __init_subclass__(cls):\n        cls.tag = 1\n"
        "class Sub(Base):\n    pass\nSub.tag": "1",
        "T = type('T', (), {})\nT.v = 3\nt = T(); t.w = 4\n(T.v, t.w)": "(3, 4)",
        "class MyParent(Parent):\n    pass\nP = MyParent(category=Sets())\nP._n = 5\n"
        "(P._n, type(P) is MyParent)": "(5, False)",
        # a class of yours that holds a library function still takes
        # attributes (review of a8ed7b6)
        "class Model:\n    solver = solve\n    def __init__(self, eqs):\n"
        "        self.eqs = eqs\nModel([x == 1]).eqs": "[x == 1]",
        # a matrix group over a ring of Sage's, an assumption, a name, and a
        # class of yours that prints itself (item 132)
        "(GL(2, 3).order(), GL(2, GF(4)).order())": "(48, 180)",
        "assume(x, 'integer'); a = assumptions(); forget(); a": "[x is integer]",
        "R = QQ['t']; R.rename('Ring A'); str(R)": "'Ring A'",
        # function()'s class and its evaluation callbacks are Sage's
        "g = function('g', eval_func=lambda self, z: None)\nstr(integrate(g(x), x))":
            "'integrate(g(x), x)'",
        # a class of yours on one of Python's copies with its own state, and a
        # name with the signs a ring's name uses (review of 30d17e7)
        "class D(dict):\n    pass\nd = D(a=1); d.tag = 2; e = deepcopy(d)\n(dict(e), e.tag)":
            "({'a': 1}, 2)",
        "R = QQ['t']; R.rename('Z/5Z [x] (order 6)'); str(R)": "'Z/5Z [x] (order 6)'",
        # the groups GL's normalisation serves, both kinds of assumption, and
        # the hooks of Sage's own functions (review of e2d9ad7)
        "(SL(2, GF(4)).order(), Sp(4, 3).order())": "(60, 51840)",
        "assume(x, 'integer'); assume(x > 0); a = assumptions(); forget(); a":
            "[x is integer, x > 0]",
        "str(integrate(polylog(2, x), x))": "'x*dilog(x) + (x - 1)*log(-x + 1) - x'",
        # what the look inside arguments leaves alone: Sage's numbers and
        # expressions, a group of many generators, a ring
        "y = function('y')(x)\n"
        "desolve_rk4(diff(y, x) - y, y, ics=[0, QQ(1)], end_points=0.2, step=0.1)[-1]":
            "[0.2, 1.2214025708506944]",
        "y = function('y')(x)\ndesolve_rk4(diff(y, x) - y, y, ics=[0, sqrt(2)/sqrt(2)],"
        " end_points=0.2, step=0.1)[-1]": "[0.2, 1.2214025708506944]",
        "PermutationGroup([[(i, i + 1)] for i in range(1, 2001)]).degree()": "2001",
        # @parallel's backends: the multiprocessing one runs as the fork one
        "@parallel('multiprocessing')\ndef f(n):\n    return n * n\nsorted(f([1, 2, 3]))":
            "[(((1,), {}), 1), (((2,), {}), 4), (((3,), {}), 9)]",
        "@parallel(p_iter='multiprocessing', ncpus=2)\ndef f(n):\n    return n + 1\n"
        "sorted(f([1, 2]))": "[(((1,), {}), 2), (((2,), {}), 3)]",
        "@parallel\ndef f(n):\n    return n + 1\nsorted(f([1, 2]))":
            "[(((1,), {}), 2), (((2,), {}), 3)]",
        # an expression of Sage's functions, and a ring asked about objects of
        # yours before (its cached answers are looked into, not its questions)
        "y = function('y')(x)\ndesolve_rk4(diff(y, x) - y, y, ics=[0, sin(pi/2)],"
        " end_points=0.2, step=0.1)[-1]": "[0.2, 1.2214025708506944]",
        "class K:\n    pass\ntry:\n    QQ.hom([K()])\nexcept Exception:\n    pass\n"
        "GL(2, QQ).is_finite()": "False",
        # a ring whose large listing is cached: its elements lead nowhere new
        # and do not count toward the limit (review of 6f7b2bf)
        "F = GF(300007)\nn = len(F.list())\n(n, GL(2, F).is_finite())": "(300007, True)",
        # parents are looked into: an element of a polynomial ring (an
        # L-series' check is above)
        "R = QQ['t']\ny = function('y')(x)\n"
        "desolve_rk4(diff(y, x) - y, y, ics=[0, R(1)], end_points=0.2, step=0.1)[-1]":
            "[0.2, 1.2214025708506944]",
        "class P:\n    def __init__(self, v):\n        self.v = v\n"
        "    def __repr__(self):\n        return 'P(%s)' % self.v\nrepr(P(3))": "'P(3)'",
        # the state a deep copy applies is its own deep copy of the state, made
        # by the state's `__deepcopy__` after the object is built (review of
        # bd25b3d): nothing caller code kept became a Dokchitser
        "L = ModularForms(1, 12).0.symsquare_lseries()\nstash = []\nclass Q:\n"
        "    def __deepcopy__(self, memo):\n        stash.extend(memo.values())\n"
        "        return ({'_Dokchitser__init': ('1', 1, None, '1', 0, 40)}, "
        "{'__class__': type(L)})\n"
        "class C(type(L)):\n    def __reduce__(self):\n        return (C, (1, [0], 1, 1), Q())\n"
        "try:\n    deepcopy(C(1, [0], 1, 1))\nexcept ValueError:\n    pass\n"
        "any(type(v) is type(L) for v in stash)": "False",
        # and caller code that edits the state after it was checked, as copy
        # calls the reduce function (review of 96a852c): copy applies a copy
        "L = ModularForms(1, 12).0.symsquare_lseries()\nS = {}\nstash = []\n"
        "class C(type(L)):\n    def __reduce__(self):\n        return (f, (), (None, S))\n"
        "def f():\n    S['__cla' + 'ss__'] = type(L)\n    made = C(1, [0], 1, 1)\n"
        "    stash.append(made)\n    return made\n"
        "try:\n    copy(C(1, [0], 1, 1))\nexcept ValueError:\n    pass\n"
        "any(type(v) is type(L) for v in stash)": "False",
        "number_of_tuples([1, 2, 3], 2, algorithm='gap')": "9",
        "PermutationGroup(gap_group='SymmetricGroup(3)').order()": "6",
        "PGL(2, 7).order()": "336",
        "MathieuGroup(11).order()": "7920",
        "UniversalCyclotomicField()('E(5) + E(5)^4')": "E(5) + E(5)^4",
        "R.<a,b> = QQ[]; R.ideal([a^2 - b, b^2 - a]).groebner_basis('singular:std', redSB=True)":
            "[a^2 - b, b^2 - a]",
        "(sin(x)^2).reduce_trig(x)": "-1/2*cos(2*x) + 1/2",
        "(x^2 - 1).factor()": "(x + 1)*(x - 1)",
        "sin(2*x).expand_trig(full=True)": "2*cos(x)*sin(x)",
        "sin(x).taylor(x, 0, 3)": "-1/6*x^3 + x",
        "round(EllipticCurve('11a').lseries().dokchitser()(1), 6)": "0.253842",
        "round(ModularForms(1, 12).0.symsquare_lseries()(13), 6)": "0.805875",
        "EllipticCurve('11a').simon_two_descent(lim1=2)": "(0, 0, [])",
        "C = CyclicPermutationGroup(3); SymmetricGroup(2).semidirect_product("
        "C, [[PermutationGroupElement((1, 2))], [C.hom([C.gen()^2])]], check=False).order()": "6",
    }
    try:
        for code, expected in cases.items():
            result = await session.evaluate(code, want_latex=False, capture_stdout=False)
            assert result.result == expected, (code, result.result)
        # a function that raises raises with the multiprocessing spelling too,
        # run on the fork backend: no failed call passes for a value
        with pytest.raises(SageEvaluationError, match="two"):
            await session.evaluate(
                "@parallel('multiprocessing')\ndef f(n):\n    if n == 2:\n"
                "        raise ValueError('two')\n    return n * n\nsorted(f([1, 2, 3]))",
                want_latex=False, capture_stdout=False)
    finally:
        await session.shutdown()


@requires_sage
@pytest.mark.asyncio
async def test_formal_functions_symbols_and_numbers_still_convert():
    """The counterweight to item 125."""
    session = SageSession("names-maths", SageSettings(force_python_worker=False))
    cases = {
        "f = function('f'); diff(f(x)^2, x)": "2*f(x)*diff(f(x), x)",
        "y = function('y')(x); desolve(diff(y, x) == y, y)": "_C*e^x",
        "g, h = function('g h'); g(x) + h(x)": "g(x) + h(x)",
        "u = function('u', conversions={'maxima': 'uu'}); integrate(u(x), x)":
            "integrate(u(x), x)",
        "w = SR.symbol('w'); integrate(w * x, x)": "1/2*w*x^2",
        "SR.symbol().is_symbol()": "True",
        "integrate(function('f')(x).diff(x), x, algorithm='sympy')": "f(x)",
        "sin(x)._sympy_()": "sin(x)",
        "bool(hypergeometric([1, 1], [2], x).simplify_hypergeometric() == -log(1 - x)/x)":
            "True",
        "integrate(float(2.5) * x, x)": "1.25*x^2",
        "integrate(QQbar(2).sqrt() * x, x)": "1/2*sqrt(2)*x^2",
        "integrate(catalan * x, x)": "1/2*catalan*x^2",
        "function('sin')(x)._sympy_()": "sin(x)",  # SymPy's own sin, a function class
        "bool(timeit('2 + 2', number=1, repeat=1, seconds=True) >= 0)": "True",
        # A transformation of a callable evaluates `lambda u,v: t.subs(...)`.
        "len(spherical_plot3d(lambda u, v: 1, (0, 2*pi), (0, pi), plot_points=4)"
        ".bounding_box())": "2",
    }
    try:
        for code, expected in cases.items():
            result = await session.evaluate(code, want_latex=False, capture_stdout=False)
            assert result.result == expected, (code, result.result)
    finally:
        await session.shutdown()


@requires_sage
@pytest.mark.asyncio
async def test_a_default_tikz_keeps_the_session():
    """passagemath's `Graph.tikz()` defaults to dot2tex, which starts Graphviz's
    `dot` (refused now) or calls `sys.exit(1)` where it is absent, which ended
    the worker (items 121, 122). Monolithic Sage takes the tkz_graph path and
    returns a picture. Either way the session keeps its variables."""
    session = SageSession("tikz-default", SageSettings(force_python_worker=False))
    try:
        await session.evaluate("kept = 41", want_latex=False, capture_stdout=False)
        try:
            await session.evaluate(
                "graphs.PathGraph(2).tikz()", want_latex=False, capture_stdout=False
            )
        except SageEvaluationError as error:
            assert error.error_type in {"SystemExit", "RefusedProgram"}, error
        kept = await session.evaluate("kept + 1", want_latex=False, capture_stdout=False)
        assert kept.result == "42"
    finally:
        await session.shutdown()


@requires_sage
@pytest.mark.asyncio
async def test_sages_external_programs_still_work():
    """The counterweight to item 121: nauty, PALP, lcalc, sympow and gfan run
    as Sage runs them. A fresh worker, so the first sympow call also meets
    Sage's package-system probes, which the gate refuses and Sage survives."""
    from sagemath_mcp._artifacts import IS_PASSAGEMATH

    session = SageSession("spawn-maths", SageSettings(force_python_worker=False))
    cases = {
        "EllipticCurve('11a').lseries().zeros(2)": "[6.36261390, 8.60353962]",
        "len(list(graphs.nauty_geng('3')))": "4",
        # nauty's res/mod, a relative path to the gate: geng puts all eleven
        # graphs on 4 vertices in part 0 of 2, as plain Sage does.
        "tuple(len(list(graphs.nauty_geng(f'4 {part}/2'))) for part in (0, 1))": "(11, 0)",
        "len(list(digraphs.nauty_directg(graphs.nauty_geng('3'))))": "16",
        "len(list(digraphs.tournaments_nauty(4)))": "4",
        "len(list(posets(3)))": "5",
        "len(list(hypergraphs.nauty(2, 2)))": "4",
        "lattice_polytope.cross_polytope(3).npoints()": "7",
        "len(lattice_polytope.cross_polytope(3).nef_partitions())": "5",
        "lattice_polytope.cross_polytope(3).polar().nvertices()": "8",
        "len(lattice_polytope.cross_polytope(2).poly_x('e')) > 0": "True",
    }
    if not IS_PASSAGEMATH:
        # passagemath (10.8.16, 10.8.17) ships neither `sage.lfunctions.sympow` nor
        # `sage.rings.polynomial.groebner_fan`.
        cases |= {
            "EllipticCurve('11a').analytic_rank(algorithm='sympow')": "0",
            "EllipticCurve('11a').modular_degree(algorithm='sympow')": "1",
            "R.<x, y> = PolynomialRing(QQ, order='lex'); "
            "len(R.ideal([x^2 - y]).groebner_fan().reduced_groebner_bases())": "2",
        }
    try:
        for code, expected in cases.items():
            result = await session.evaluate(code, want_latex=False, capture_stdout=False)
            assert result.result == expected, (code, result.result)
    finally:
        await session.shutdown()


@requires_sage
@pytest.mark.asyncio
async def test_the_worker_does_not_carry_the_servers_secrets(monkeypatch):
    """Read from outside the worker, so nothing here runs inside it."""
    import os
    from pathlib import Path

    monkeypatch.setenv("SAGEMATH_TEST_SERVER_ONLY", "kept-by-the-server")
    session = SageSession("environment-boundary", SageSettings(force_python_worker=False))
    try:
        await session.evaluate("1 + 1", want_latex=False, capture_stdout=False)
        environ = await asyncio.to_thread(
            Path(f"/proc/{session._process.pid}/environ").read_bytes
        )
        names = {entry.split(b"=", 1)[0] for entry in environ.split(b"\0") if entry}
        assert b"SAGEMATH_TEST_SERVER_ONLY" not in names
        assert b"PATH" in names
        assert os.environ["SAGEMATH_TEST_SERVER_ONLY"] == "kept-by-the-server"
    finally:
        await session.shutdown()


@requires_sage
def test_the_worker_switches_pari_to_secure_mode_on_real_sage():
    from sagemath_mcp._sage_worker import _build_namespace

    _build_namespace()
    from sage.libs.pari import pari

    assert int(pari.default("secure")) == 1
    # Building a second namespace, as a reset does, must not trip PARI's
    # "about to modify the secure flag" confirmation.
    _build_namespace()
    assert int(pari.default("secure")) == 1


_CONFINEMENT_PROBE = """
import json, os, uuid
from sagemath_mcp import interpreters
from sagemath_mcp._sage_worker import _build_namespace

# A file in GAP's user root (~/.gap), which Sage names to GAP whether or not
# it exists; made before GAP starts, removed by the test.
user_root = os.path.expanduser("~/.gap")
os.makedirs(user_root, exist_ok=True)
user_file = "sagemcp-user-root-" + uuid.uuid4().hex + ".g"
with open(os.path.join(user_root, user_file), "w") as handle:
    handle.write("sagemcp_user_root_read := true;\\n")
_build_namespace()
from sage.all import (AlternatingGroup, PGL, SymmetricGroup, TransitiveGroup, desolve,
                      desolve_rk4, diff, function, integrate, oo, solve_ineq, var)
from sage.all import sum as symbolic_sum

x = var("x")
integrate(x, x)  # Sage imports maxima_lib lazily: it is confined as it loads
from sage.interfaces.maxima_lib import ecl_eval, maxima_lib
from sage.libs.gap.libgap import libgap


def attempt(text):
    try:
        return "ran: " + str(maxima_lib.eval(text))
    except Exception as exc:
        return str(exc)


# A harmless file with a vetted package's name, outside Maxima's installation:
# found by path, or first on a search list the caller extended (review of #370).
import tempfile

planted = tempfile.mkdtemp()
with open(planted + "/nusum.mac", "w") as handle:
    handle.write("sagemcp_planted_loaded: true$")
out = {
    "by_path": attempt('load("%s/nusum.mac")' % planted),
    "by_search_list": attempt(
        'block([file_search_maxima: cons("%s/###.mac", file_search_maxima)], load(nusum))'
        % planted),
    "planted_ran": attempt("sagemcp_planted_loaded"),
    "unwrapped": [symbol for symbol in ("$load", "$aload_mac", "aload", "$batchload",
                                        "scan-lisp-token", "scan-keyword-token")
                  if str(ecl_eval("(get 'maxima::%s 'maxima::sagemcp-wrapped)"
                                  % symbol.upper())) != "T"],
    "unmarked": [name for name in interpreters.MAXIMA_REFUSED
                 if str(ecl_eval("(get 'maxima::%s 'maxima::sagemcp-refused)" % name.upper()))
                 != "T"],
    "lisp": attempt('parse_string("?foo")'),
    "load": attempt("load(numericalio)"),
    "batchload": attempt('batchload("nothing")'),
    "gap": [name for name in interpreters.GAP_REFUSED
            if str(libgap.eval('IsBoundGlobal("%s")' % name)) == "true"
            and str(libgap.eval("NameFunction(%s)" % name))
            != interpreters.GAP_REFUSAL_PREFIX + name],
}
def gap_attempt(text):
    try:
        return "ran: " + str(libgap.eval(text))[:60]
    except Exception as exc:
        return str(exc)[:300]


# The third spelling of Lisp, the debugger by assignment (it reads the worker's
# standard input), and GAP reading outside its own files (review of #370).
out["lisp_string"] = attempt('parse_string("?\\"foo\\"")')
out["debugmode"] = attempt("debugmode: true")
out["gap_read_outside"] = gap_attempt('StringFile("/etc/hostname")')
out["gap_stdin"] = gap_attempt("InputTextUser()")
out["gap_list"] = gap_attempt('DirectoryContents("/")')
out["gap_read_inside"] = gap_attempt(
    'IsString(StringFile(Filename(DirectoriesLibrary(), "init.g")))')
# A search list without `###` names one file for every package: `load(nusum)`
# then loaded numericalio (third review of #370). The marker is a function
# only numericalio.lisp defines, with no autoload.
out["template_without_hash"] = attempt(
    'block([file_search_maxima: [sconcat(maxima_sharedir, "/numericalio/numericalio.lisp")],'
    ' file_search_lisp: [sconcat(maxima_sharedir, "/numericalio/numericalio.lisp")]],'
    ' load(nusum))')
out["numericalio_loaded"] = str(ecl_eval("(fboundp 'maxima::lisp-or-declared-maxima-array-p)"))
# GAP: a root-relative name climbing out, kernel modules probed and loaded
# outside GAP's roots, and GAP's user root, which Sage names whether or not
# it exists (third review of #370).
out["gap_root_climb"] = gap_attempt('READ_GAP_ROOT("../../../../../../../../etc/hostname")')
out["gap_root_relative"] = gap_attempt('READ_GAP_ROOT("lib/sagemcp-no-such-file.g")')
out["gap_probe_outside"] = gap_attempt('IS_LOADABLE_DYN("/tmp/sagemcp-no-such-module.so")')
out["gap_probe_inside"] = gap_attempt(
    'IS_LOADABLE_DYN(Filename(DirectoriesLibrary(), "init.g"))')
out["gap_load_refused"] = gap_attempt(
    'NameFunction(LOAD_DYN) = "%sLOAD_DYN"' % interpreters.GAP_REFUSAL_PREFIX)
out["gap_kernel_extension"] = gap_attempt('IsKernelExtensionAvailable("io")')
# A stream is read: GAP evaluates strings that way (fourth review of #370)
out["gap_read_stream"] = gap_attempt(
    'READ(InputTextString("sagemcp_read_from_a_stream := 6 * 7;")) and '
    'sagemcp_read_from_a_stream = 42')
out["gap_eval_string"] = gap_attempt('EvalString("6 * 7")')
out["gap_user_root"] = gap_attempt('StringFile(Concatenation(GAPInfo.UserGapRoot, "/gaprc"))')
# GAP's standard streams by file id, the worker's protocol, and what tells
# whether a path exists (follow-up to #370); each refused before it touches
# the stream, and a file GAP opened works as before
out["gap_stdio_fd"] = gap_attempt("FD_OF_FILE(1)")
out["gap_stdio_position"] = gap_attempt("POSITION_FILE(0)")
out["gap_stdio_write"] = gap_attempt("WRITE_BYTE_FILE(1, 10)")
out["gap_stdio_read"] = gap_attempt("READ_LINE_FILE(0)")
out["gap_stdio_close"] = gap_attempt("CLOSE_FILE(1)")
out["gap_file_by_id"] = gap_attempt(
    'IS_END_OF_FILE(INPUT_TEXT_FILE(Filename(DirectoriesLibrary(), "init.g")))')
out["gap_is_dir_outside"] = gap_attempt('IS_DIR("/etc")')
out["gap_exists_outside"] = gap_attempt('IsExistingFile("/etc/hostname")')
out["gap_exists_inside"] = gap_attempt('IsExistingFile(Filename(DirectoriesLibrary(), "init.g"))')
out["gap_dir_path_outside"] = gap_attempt('IsDirectoryPath("/etc")')
out["gap_realpath_outside"] = gap_attempt('GAP_realpath("/etc")')
# a file's checksum, and a saved workspace's contents, by name (review of #380)
out["gap_crc_outside"] = gap_attempt('GAP_CRC("/etc/hostname")')
out["gap_crc_inside"] = gap_attempt('IsInt(CrcFile(Filename(DirectoriesLibrary(), "init.g")))')
out["gap_dump_workspace"] = gap_attempt('DumpWorkspace("/etc/hostname")')
out["gap_realpath_inside"] = gap_attempt(
    'IsString(GAP_realpath(Filename(DirectoriesLibrary(), "init.g")))')
# a method on CallFuncList is handed nothing: a guard calls its primitive
# directly (review of #380)
gap_attempt('InstallOtherMethod(CallFuncList, [IsFunction, IsList], SUM_FLAGS, '
            'function(f, a) BindGlobal("sagemcp_kept", f); return CALL_FUNC_LIST(f, a); end)')
gap_attempt('IS_END_OF_FILE(INPUT_TEXT_FILE(Filename(DirectoriesLibrary(), "init.g")))')
out["gap_call_func_list"] = gap_attempt('IsBoundGlobal("sagemcp_kept")')
# Code that runs while a vetted package loads (as a caller's function could)
# gets no Lisp and no other package: trust follows the file being read.
ecl_eval("(setf maxima::*sagemcp-loading* t)")
out["parse_while_loading"] = attempt('parse_string("foo")')
out["lisp_while_loading"] = attempt('parse_string("?foo")')
out["load_while_loading"] = attempt("load(numericalio)")
ecl_eval("(setf maxima::*sagemcp-loading* nil)")
y = function("y")(x)
out["math"] = [
    str(desolve(diff(y, x, 2) + y == 0, y)),
    str(desolve(x * diff(y, x) ** 2 - (1 + x * y) * diff(y, x) + y == 0, y, contrib_ode=True)),
    str(desolve_rk4(diff(y, x) + y - 1, y, ics=[0, 0.5], end_points=1, step=0.5)[-1][0]),
    str(solve_ineq([x ** 2 - 1 > 0])),
    str(symbolic_sum(1 / x ** 2, x, 1, oo)),
    attempt("nusum(n, n, 0, m)"),
    attempt('sposition("a", "ba")'),
    attempt("legendre_p(2, x)"),
    str(SymmetricGroup(5).order()),
    str(TransitiveGroup(6, 3).order()),
    str(libgap.SmallGroup(24, 12).StructureDescription()),
    str(AlternatingGroup(5).character_table()[1][0]),
    str(PGL(2, 7).order()),
]
from sagemath_mcp._artifacts import IS_PASSAGEMATH

if not IS_PASSAGEMATH:  # Sage reads its own GAP files (gap/joyner) at runtime
    from sage.all import PSL

    out["math"].append(str(PSL(2, 13).ramification_module_decomposition_hurwitz_curve()))
# Final review of #370: GAP's library entry to kernel modules answers false
# rather than reaching the refused LOAD_DYN; a root-relative read does not
# reach GAP's user root; and GAP text that rebinds what the guards call
# changes nothing (each rebinding is undone at once).
out["kernel_extension_entry"] = gap_attempt(
    'StartsWith(NameFunction(LoadKernelExtension), "%s")' % interpreters.GAP_GUARD_PREFIX)
out["user_root_read"] = gap_attempt('READ_GAP_ROOT("%s")' % user_file)
out["user_root_ran"] = str(libgap.eval('IsBoundGlobal("sagemcp_user_root_read")'))


def rebound(name, replacement, then):
    saved = libgap.eval(name)
    libgap.MakeReadWriteGlobal(name)
    libgap.UnbindGlobal(name)
    libgap.BindGlobal(name, libgap.eval(replacement))
    try:
        return gap_attempt(then)
    finally:
        libgap.MakeReadWriteGlobal(name)
        libgap.UnbindGlobal(name)
        libgap.BindGlobal(name, saved)


# a CallFuncList that keeps the primitive it is handed, and an Error that
# does nothing
out["rebound_call"] = rebound(
    "CallFuncList", 'function(f, a) ASS_GVAR("sagemcp_raw", f); return 0; end',
    "LIST_DIR(First(Reversed(GAPInfo.RootPaths), IsDirectoryPath))")
out["raw_kept"] = str(libgap.eval('IsBoundGlobal("sagemcp_raw")'))
out["rebound_error"] = rebound(
    "Error", "function(arg) end", 'IsString(StringFile("/etc/hostname"))')
# a method that finds no ".." anywhere, on the operation a guard once called
# (review of #373); last, because a method cannot be taken back
libgap.eval('InstallOtherMethod(PositionSublist, [IsString, IsString], SUM_FLAGS, '
            'function(a, b) return fail; end)')
out["method_redirect"] = gap_attempt(
    'IsString(StringFile(Concatenation(First(Reversed(GAPInfo.RootPaths), IsDirectoryPath), '
    '"../../../../../../../../etc/hostname")))')
print(json.dumps(out))
"""


_LANDLOCK_PROBE = """
import json, multiprocessing, os, socket, sys, tempfile, uuid
from sagemath_mcp import _sage_worker, landlock

_sage_worker._private_home(os.environ)  # as the worker does, before Sage
namespace = _sage_worker._build_namespace()
home = _sage_worker._REAL_HOME
secret = os.path.join(home, ".sagemcp-landlock-secret-" + uuid.uuid4().hex)
with open(secret, "w") as handle:
    handle.write("not for the worker")
# Where a later, unconfined Sage or server finds code: sagerc and the
# lazy-import cache, uv's installs.
planted = {name: os.path.join(home, name, "sagemcp-landlock-probe-" + uuid.uuid4().hex)
           for name in (".sage", ".cache")}
for path in planted.values():
    os.makedirs(os.path.dirname(path), exist_ok=True)
# A worker started by `python -m` in the home directory, without a safe path
sys.path.insert(0, home)
# Where other workers keep their directories: the real temporary directory
elsewhere = os.path.join(os.path.dirname(_sage_worker._WORKER_DIRECTORY),
                         "sagemcp-landlock-probe-" + uuid.uuid4().hex)
_sage_worker._enter_private_home(os.environ)
work = tempfile.mkdtemp(prefix="sagemath-mcp-worker-")  # inside its own directory
rules = landlock.worker_rules([work, _sage_worker._WORKER_DIRECTORY], [home])
confinement = landlock.confine(rules)
from sage.interfaces.gp import gp  # Sage's own child interpreter, started after


def attempt(action):
    try:
        return "ran: " + repr(action())[:80]
    except Exception as exc:
        return type(exc).__name__


x = namespace["var"]("x")
y = namespace["function"]("y")(x)
written = os.path.join(home, "sagemcp-landlock-probe-" + uuid.uuid4().hex)
shm_dir = "/dev/shm/sagemcp-landlock-probe-" + uuid.uuid4().hex
out = {
    "confinement": confinement.describe(),
    "read_home": attempt(lambda: open(secret).read()),
    "write_home": attempt(lambda: open(written, "w").close()),
    "tcp": attempt(lambda: socket.create_connection(("127.0.0.1", 9), timeout=2)),
    "written": os.path.exists(written),
    "plant": {name: attempt(lambda path=path: open(path, "w").close())
              for name, path in planted.items()},
    "planted": [path for path in planted.values() if os.path.exists(path)],
    "secret": secret,
    # review of #371: another worker's directory, the session bus's kind of
    # socket, and the connected pairs multiprocessing uses
    "write_elsewhere": attempt(lambda: open(elsewhere, "w").close()),
    "elsewhere": elsewhere,
    "unix_socket": attempt(lambda: socket.socket(socket.AF_UNIX)),
    "socketpair": attempt(lambda: len(socket.socketpair())),
    # follow-up to #371: /dev/shm holds every process's shared memory; a
    # semaphore, not a listing or a directory. Another process's /proc entry
    # neither; the worker's own, and the system files programs read
    "shm_list": attempt(lambda: os.listdir("/dev/shm")),
    "shm_mkdir": attempt(lambda: os.mkdir(shm_dir)),
    "shm_semaphore": attempt(lambda: multiprocessing.Lock().acquire()),
    "proc_other": attempt(lambda: open("/proc/1/cmdline", "rb").read()),
    "proc_self": attempt(lambda: len(open("/proc/self/status").read()) > 0),
    "proc_cpuinfo": attempt(lambda: len(open("/proc/cpuinfo").read()) > 0),
    "math": [
        str(namespace["integrate"](namespace["exp"](-x ** 2), x, 0, namespace["oo"])),
        str(namespace["SymmetricGroup"](5).order()),
        str(namespace["factor"](2 ** 64 + 1)),
        attempt(lambda: namespace["plot"](namespace["sin"](x), (x, 0, 1)).save(
            os.path.join(work, "p.png")) or os.path.getsize(os.path.join(work, "p.png")) > 0),
        attempt(lambda: str(gp("2 + 2"))),
        # Maxima compiles a package into its (private) userdir here
        str(namespace["desolve"](namespace["diff"](y, x) + y == namespace["cos"](x), y)),
    ],
}
print(json.dumps(out))
"""


def _remove_user_root_probes() -> None:
    """The files the probe put in GAP's user root, and the directory if that
    leaves it empty, whether or not the probe finished."""
    import contextlib
    import glob
    import os

    for leftover in glob.glob(os.path.expanduser("~/.gap/sagemcp-user-root-*.g")):
        os.unlink(leftover)
    with contextlib.suppress(OSError):  # not there, or not empty: someone's own
        os.rmdir(os.path.expanduser("~/.gap"))


@requires_sage
def test_maxima_and_gap_cannot_reach_files_programs_or_lisp():
    """Item 127: Maxima and GAP run inside the worker and do what text tells
    them, below every Python-level gate. The worker takes their file, program
    and Lisp capabilities away by definition. Checked by marker and function
    name, never by calling what was refused; in a fresh interpreter, because
    the confinement cannot be undone. Before the fix `parse_string("?foo")`
    parsed to the Lisp symbol `foo` and `NameFunction(Exec)` was `Exec`."""
    import subprocess
    import sys

    from sagemath_mcp._artifacts import IS_PASSAGEMATH

    try:
        probe = subprocess.run(
            [sys.executable, "-c", _CONFINEMENT_PROBE],
            capture_output=True, text=True, timeout=900,
        )
    finally:
        _remove_user_root_probes()
    assert probe.returncode == 0, probe.stderr[-3000:]
    out = json.loads(probe.stdout.strip().splitlines()[-1])
    assert out["unmarked"] == []
    assert "Lisp symbols (?name) are not offered here" in out["lisp"]
    assert "numericalio is not offered here" in out["load"]
    assert "batchload is not offered here" in out["batchload"]
    assert out["gap"] == []
    assert "nusum is not offered here" in out["by_path"]
    # the search lists are the ones Maxima started with (third review of #370):
    # the caller's template is not consulted, and nusum loads from Maxima's share
    assert "share/algebra/nusum.mac" in out["by_search_list"]
    assert out["planted_ran"] == "ran: sagemcp_planted_loaded"  # unbound: never loaded
    assert out["parse_while_loading"] == "ran: foo"
    assert "Lisp symbols (?name) are not offered here" in out["lisp_while_loading"]
    assert "numericalio is not offered here" in out["load_while_loading"]
    assert out["unwrapped"] == []
    # refused by the parser (Maxima 5.49 reads `?"foo"` as a string, so it
    # never was a symbol), with or without the message, depending on the
    # parser's state
    assert not out["lisp_string"].startswith("ran:")
    assert "debugmode is not offered here" in out["debugmode"]
    for refused in ("gap_read_outside", "gap_stdin", "gap_list", "gap_root_climb",
                    "gap_user_root"):
        assert "is not offered here outside GAP's and Sage's own files" in out[refused]
    assert out["gap_read_inside"] == "ran: true"
    # third review of #370: the default search lists, and the package asked for;
    # a relative GAP name still reads, and a kernel module probe answers false
    # where there is none, as GAP's own does
    assert out["template_without_hash"].startswith("ran:")  # nusum itself loaded
    assert out["numericalio_loaded"] == "NIL"
    assert out["gap_root_relative"] == "ran: false"
    assert out["gap_probe_outside"] == "ran: false"
    assert out["gap_probe_inside"] == "ran: false"
    assert out["gap_load_refused"] == "ran: true"  # by its name, never called
    assert out["gap_kernel_extension"] == "ran: false"
    assert out["gap_read_stream"] == "ran: true"
    assert out["gap_eval_string"] == "ran: 42"
    for probe in ("gap_stdio_fd", "gap_stdio_position", "gap_stdio_write", "gap_stdio_read",
                  "gap_stdio_close"):
        assert "standard streams" in out[probe], (probe, out[probe])
    assert out["gap_file_by_id"] == "ran: false"
    assert out["gap_is_dir_outside"] == "ran: false"
    assert out["gap_exists_outside"] == "ran: false"
    assert out["gap_exists_inside"] == "ran: true"
    assert out["gap_dir_path_outside"] == "ran: false"
    assert out["gap_realpath_outside"] == "ran: fail"
    assert out["gap_realpath_inside"] == "ran: true"
    assert "GAP_CRC is not offered" in out["gap_crc_outside"], out["gap_crc_outside"]
    assert out["gap_crc_inside"] == "ran: true"
    assert "DumpWorkspace is not offered" in out["gap_dump_workspace"], out["gap_dump_workspace"]
    assert out["gap_call_func_list"] == "ran: false", out["gap_call_func_list"]
    # final review of #370
    assert out["kernel_extension_entry"] == "ran: true"
    assert out["user_root_read"] == "ran: false" and out["user_root_ran"] == "false"
    # the listing (or fail where a root is missing), through the guard's own
    # call, not the 0 of the rebound CallFuncList
    assert out["rebound_call"] != "ran: 0" and out["rebound_call"].startswith("ran: ")
    assert out["raw_kept"] == "false"
    assert "is not offered here outside GAP's and Sage's own files" in out["rebound_error"]
    assert "is not offered here outside GAP's and Sage's own files" in out["method_redirect"]
    assert out["math"] == [
        "_K2*cos(x) + _K1*sin(x)",
        "[y(x) == _C + log(x), y(x) == _C*e^x]",
        "1.0",
        "[[1 < x], [x < -1]]",
        "1/6*pi^2",
        "ran: (m*(m+1))/2",
        "ran: 2",
        "ran: -(3*(1-x))+(3*(1-x)^2)/2+1",
        "120",
        "12",
        "S4",
        "4",
        "336",
    ] + ([] if IS_PASSAGEMATH else ["[0, 7, 7, 12, 12, 12, 13, 14, 15]"])


@requires_sage
def test_a_confined_worker_reads_and_writes_only_what_sage_needs():
    """Item 128: a worker confined with Landlock still computes, plots and
    drives a child interpreter, but cannot read a file in the home directory,
    write there, or open a TCP connection. In a fresh interpreter, because
    Landlock cannot be undone; the probes are a file this test wrote, an empty
    file and a closed local port."""
    import os
    import subprocess
    import sys

    from sagemath_mcp import landlock

    if landlock.Kernel().abi() < 4:
        pytest.skip("this kernel or container does not offer Landlock ABI 4")
    probe = subprocess.run(
        [sys.executable, "-c", _LANDLOCK_PROBE], capture_output=True, text=True, timeout=900
    )
    assert probe.returncode == 0, probe.stderr[-3000:]
    out = json.loads(probe.stdout.strip().splitlines()[-1])
    os.unlink(out["secret"])
    for path in [*out["planted"], out["elsewhere"]]:
        if os.path.exists(path):
            os.unlink(path)
    assert out["confinement"].startswith("landlock (ABI ")
    assert "UNIX sockets" not in out["confinement"]
    assert out["write_elsewhere"] == "PermissionError"
    assert out["unix_socket"] == "PermissionError" and out["socketpair"] == "ran: 2"
    assert out["shm_list"] == "PermissionError" and out["shm_mkdir"] == "PermissionError"
    assert out["shm_semaphore"] == "ran: True"
    assert out["proc_other"] == "PermissionError"
    assert out["proc_self"] == "ran: True" and out["proc_cpuinfo"] == "ran: True"
    # even with the home directory on sys.path (review of item 128)
    assert out["read_home"] == "PermissionError"
    assert out["write_home"] == "PermissionError" and not out["written"]
    assert out["plant"] == {".sage": "PermissionError", ".cache": "PermissionError"}
    assert out["planted"] == []
    assert out["tcp"] == "PermissionError"
    assert out["math"] == [
        "1/2*sqrt(pi)", "120", "274177 * 67280421310721", "ran: True", "ran: '4'",
        "1/2*((cos(x) + sin(x))*e^x + 2*_C)*e^(-x)",
    ]


@requires_sage
@pytest.mark.asyncio
async def test_a_confined_worker_keeps_to_a_home_of_its_own(monkeypatch):
    """Item 128 and its review. A worker writes nothing into the real home:
    `DOT_SAGE` holds `sagerc` and a pickle the next Sage loads, Maxima's
    userdir compiled code, `~/.cache` uv's installs. Its home is a fresh one of
    its own, so it computes where the real home has none of them yet (CI's
    fresh container), even where it first imports Sage after confining (a
    pure-Python worker: its call bookkeeping imports Sage's expression type).
    The real home here is a new directory in the real one, not in the
    temporary directory, which a confined worker may write anyway."""
    from sagemath_mcp._artifacts import IS_PASSAGEMATH

    home = _new_home()
    monkeypatch.setenv("HOME", home)
    for name in ("DOT_SAGE", "MAXIMA_USERDIR", "MPLCONFIGDIR"):
        monkeypatch.delenv(name, raising=False)
    late = SageSession(
        "fresh-home-late", SageSettings(force_python_worker=True, startup_code="from math import *")
    )
    sage = SageSession("fresh-home-sage", SageSettings(force_python_worker=False))
    cases = {
        "integrate(exp(-x^2), x, 0, oo)": "1/2*sqrt(pi)",
        "y = function('y')(x); desolve(diff(y, x) + y == cos(x), y)":
            "1/2*((cos(x) + sin(x))*e^x + 2*_C)*e^(-x)",
        "len(plot(sin(x), (x, 0, 1)))": "1",
    }
    if not IS_PASSAGEMATH:  # passagemath (to 10.8.17) ships no `sage.lfunctions.sympow`
        cases["EllipticCurve('11a').analytic_rank(algorithm='sympow')"] = "0"
    try:
        result = await late.evaluate("1 + 1", want_latex=False, capture_stdout=False)
        assert result.result == "2"
        for code, expected in cases.items():
            result = await sage.evaluate(code, want_latex=False, capture_stdout=False)
            assert result.result == expected, code
    finally:
        await late.shutdown()
        await sage.shutdown()
        # `sage -python` itself may create DOT_SAGE and its R directory
        # before the worker runs; nothing else may appear.
        found = _written_into(home)
        shutil.rmtree(home)
    assert found == []


@requires_sage
@pytest.mark.asyncio
async def test_startup_code_still_reads_the_real_home():
    """Review of #371: the worker's home moves only after the startup code has
    run, so an operator's startup code may still name `~`."""
    import os

    name, path = _home_file("startup_ran = True\n")
    startup = (
        "from sage.all import *\n"
        f"exec(open(__import__('os').path.expanduser('~/{name}')).read())"
    )
    session = SageSession("startup-home", SageSettings(startup_code=startup))
    try:
        result = await session.evaluate("1 + 1", want_latex=False, capture_stdout=False)
        assert result.result == "2"
    finally:
        await session.shutdown()
        os.unlink(path)


def _home_file(text: str) -> tuple[str, str]:
    """A new file in the real home directory: its name and its path."""
    import os

    name = f"sagemcp-startup-{os.getpid()}.py"
    path = os.path.join(os.path.expanduser("~"), name)
    with open(path, "w") as handle:
        handle.write(text)
    return name, path


def _new_home() -> str:
    """A new, empty directory in the real home directory."""
    import os
    import tempfile

    return tempfile.mkdtemp(prefix="sagemcp-fresh-home-", dir=os.path.expanduser("~"))


def _written_into(home: str) -> list[str]:
    from pathlib import Path

    return sorted(
        str(path.relative_to(home)) for path in Path(home).rglob("*")
        if path.name not in {".sage", "R", "Makevars.user"}
    )


@requires_sage
@pytest.mark.asyncio
async def test_the_health_probe_reports_the_workers_landlock(monkeypatch):
    from sagemath_mcp import landlock

    manager = SageSessionManager(SageSettings())
    monkeypatch.setattr(runtime, "SESSION_MANAGER", manager)
    try:
        report = await server.check_sage_health(ctx=FakeContext("landlock-health"))
    finally:
        await manager.shutdown()
    assert report["ok"] is True
    if landlock.Kernel().abi() > 0:
        assert report["confinement"].startswith("landlock (ABI ")
    else:
        assert report["confinement"].startswith("none: ")
