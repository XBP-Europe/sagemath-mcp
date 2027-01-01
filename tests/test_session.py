import asyncio
import contextlib
import json
import os
import sys
from dataclasses import replace
from pathlib import Path

import anyio
import pytest

from sagemath_mcp.config import SageSettings
from sagemath_mcp.errors import SageEvaluationError, SageProcessError
from sagemath_mcp.manager import SageSessionManager
from sagemath_mcp.session import SageSession
from sagemath_mcp.tools import core as core_tools


@pytest.fixture(scope="module")
def python_settings():
    return SageSettings(
        sage_binary="sage",
        startup_code="from math import *",
        eval_timeout=5.0,
        idle_ttl=10.0,
        shutdown_grace=1.0,
        max_stdout_chars=1000,
        force_python_worker=True,
    )


@pytest.fixture(autouse=True)
def pure_python_env(monkeypatch):
    monkeypatch.setenv("SAGEMATH_MCP_PURE_PYTHON", "1")


@pytest.mark.asyncio
async def test_session_stateful_evaluation(python_settings):
    session = SageSession("test-session", python_settings)
    try:
        result1 = await session.evaluate("total = 5", want_latex=False, capture_stdout=False)
        assert result1.result_type == "statement"
        result2 = await session.evaluate("total + 7", want_latex=False, capture_stdout=True)
        assert result2.result == "12"
        assert result2.result_type == "expression"
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_session_reset_clears_state(python_settings):
    session = SageSession("reset-session", python_settings)
    try:
        await session.evaluate("x = 10", want_latex=False, capture_stdout=False)
        await session.reset()
        with pytest.raises(SageEvaluationError):
            await session.evaluate("x + 1", want_latex=False, capture_stdout=False)
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_session_manager_snapshot(python_settings):
    manager = SageSessionManager(python_settings)
    session = await manager.get("snapshot-session")
    try:
        await session.evaluate("value = 2", want_latex=False, capture_stdout=False)
        snapshot = manager.snapshot()
        assert any(entry["session_id"] == "snapshot-session" for entry in snapshot)
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_session_manager_cull_idle(python_settings):
    eager_cull_settings = SageSettings(
        sage_binary="sage",
        startup_code="from math import *",
        eval_timeout=5.0,
        idle_ttl=0.0,
        shutdown_grace=1.0,
        max_stdout_chars=1000,
        force_python_worker=True,
    )
    manager = SageSessionManager(eager_cull_settings)
    session = await manager.get("cull-session")
    try:
        await session.evaluate("hit = 1", want_latex=False, capture_stdout=False)
        session.last_used_at -= 5  # force the session to appear idle
        await manager.cull_idle()
        assert manager.snapshot() == []
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_session_cancel_restarts_worker(python_settings):
    session = SageSession("cancel-session", python_settings)
    try:
        await session.evaluate("y = 42", want_latex=False, capture_stdout=False)
        await session.cancel()
        with pytest.raises(SageEvaluationError):
            await session.evaluate("y + 1", want_latex=False, capture_stdout=False)
    finally:
        await session.shutdown()


_LONG_LOOP = "x = 0\nfor i in range(10**9):\n    x += i\nx"


async def _start_long_loop(session: SageSession) -> asyncio.Task:
    """Start a computation that does not end on its own; return once it runs."""
    task = asyncio.create_task(
        session.evaluate(_LONG_LOOP, want_latex=False, capture_stdout=False)
    )
    for _ in range(500):
        if session._in_flight is not None:
            return task
        await asyncio.sleep(0.01)
    task.cancel()
    raise AssertionError("the loop was not running after 5 s")


@pytest.mark.asyncio
async def test_cancelling_a_running_computation_says_so(python_settings):
    """The call a cancel ends is told it was cancelled, not that the worker died.

    It read "Sage worker terminated unexpectedly." -- what a crash says -- for a
    restart the caller had asked for, and did not say that the variables were
    gone or which tool would have kept them. Found once the smoke test stopped
    a computation that was actually running.
    """
    session = SageSession("cancel-running", python_settings)
    try:
        task = await _start_long_loop(session)
        await session.cancel()
        with pytest.raises(SageProcessError) as excinfo:
            await asyncio.wait_for(task, timeout=5)
        message = str(excinfo.value)
        assert "cancel_sage_session" in message
        assert "discarded" in message
        assert "interrupt_sage_session" in message
        assert "unexpectedly" not in message
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_a_restart_cut_short_leaves_no_worker_behind(python_settings):
    """A cancel whose own awaits are cancelled still kills the old worker.

    anyio cancels every await inside a cancelled scope. The restart closed the
    worker's stdin, was cancelled waiting for it to close, and left the live
    worker as `_process` behind the closed pipe, its directory still there.
    """
    session = SageSession("restart-cut-short", python_settings)
    try:
        await session.evaluate("kept = 1", want_latex=False, capture_stdout=False)
        directory = session._worker_directory
        with anyio.CancelScope() as scope:
            scope.cancel()
            await session.cancel()
        assert session._process is None
        assert directory is not None and not _exists(directory)
        result = await session.evaluate("2 + 2", want_latex=False, capture_stdout=False)
        assert result.result == "4"
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_a_cancel_after_a_stop_starts_no_worker(python_settings):
    """A stopped session stays stopped: a late cancel restarts nothing.

    `evaluate_sage` restarting the worker on a cancelled call was the usual way
    here (item 109's cancel racing a stop); a cancel_sage_session that lands
    after a stop takes the same path.
    """
    session = SageSession("cancel-after-stop", python_settings)
    await session.evaluate("kept = 1", want_latex=False, capture_stdout=False)
    await session.shutdown()
    await session.cancel()
    assert not session.is_alive()
    assert session._worker_directory is None


@pytest.mark.asyncio
async def test_shutting_down_a_worker_whose_stdin_is_closed(python_settings):
    """The shutdown request cannot be written; the worker still ends and is cleaned up.

    `drain()` raised "Connection lost" and skipped the wait, the kill and the
    directory: what a cancel cut short (above) used to leave for the server's
    shutdown.
    """
    session = SageSession("closed-stdin", python_settings)
    await session.evaluate("kept = 1", want_latex=False, capture_stdout=False)
    process, directory = session._process, session._worker_directory
    assert process is not None and process.stdin is not None
    process.stdin.close()
    await process.stdin.wait_closed()
    await session.shutdown()
    await asyncio.wait_for(process.wait(), timeout=5)
    assert directory is not None and not _exists(directory)


@pytest.mark.asyncio
async def test_a_shutdown_cut_short_still_ends_the_worker(python_settings):
    """Cancelled while waiting out the grace period, it kills the worker anyway.

    The culler is cancelled when the server stops, possibly while it waits
    here, and the session is out of the manager's table by then, so nothing
    else would end the worker or remove its directory.
    """
    session = SageSession("shutdown-cut-short", replace(python_settings, shutdown_grace=30.0))
    running = await _start_long_loop(session)
    process, directory = session._process, session._worker_directory
    assert process is not None
    with anyio.move_on_after(0.3):
        await session.shutdown()
    await asyncio.wait_for(process.wait(), timeout=5)
    assert directory is not None and not _exists(directory)
    with contextlib.suppress(Exception):
        await asyncio.wait_for(running, timeout=5)


@pytest.mark.asyncio
async def test_a_crash_after_a_cancel_is_still_unexpected(python_settings):
    """The cancel names the call it ended, not every later failure."""
    session = SageSession("crash-after-cancel", python_settings)
    try:
        cancelled = await _start_long_loop(session)
        await session.cancel()
        with pytest.raises(SageProcessError, match="cancel_sage_session"):
            await asyncio.wait_for(cancelled, timeout=5)

        crashed = await _start_long_loop(session)
        assert session._process is not None
        session._process.kill()
        with pytest.raises(SageProcessError, match="terminated unexpectedly"):
            await asyncio.wait_for(crashed, timeout=5)
    finally:
        await session.shutdown()


def test_truncate_stdout():
    pytest.importorskip("sagemath_mcp.server")
    runtime = pytest.importorskip("sagemath_mcp.runtime")
    original_limit = runtime.SESSION_MANAGER.settings.max_stdout_chars
    runtime.SESSION_MANAGER.settings.max_stdout_chars = 8
    try:
        truncated = core_tools._truncate_stdout("0123456789")
        assert truncated.startswith("01234567")
        assert "output truncated" in truncated
    finally:
        runtime.SESSION_MANAGER.settings.max_stdout_chars = original_limit


def test_truncate_stdout_with_non_int_limit(monkeypatch):
    pytest.importorskip("sagemath_mcp.server")
    runtime = pytest.importorskip("sagemath_mcp.runtime")
    import types

    # Patch where _truncate_stdout reads it, which is its own module now.
    monkeypatch.setattr(
        core_tools, "DEFAULT_SETTINGS", types.SimpleNamespace(max_stdout_chars=5)
    )
    monkeypatch.setattr(runtime.SESSION_MANAGER.settings, "max_stdout_chars", 5.5)
    result = core_tools._truncate_stdout("0123456789")
    assert result.endswith("[output truncated]")


class _FakeWriter:
    def __init__(self):
        self.data = bytearray()
        self.closed = False

    def write(self, payload: bytes) -> None:
        self.data.extend(payload)

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True

    def last_request_id(self) -> str | None:
        """The id of the most recent request written, if any."""
        lines = [line for line in bytes(self.data).splitlines() if line.strip()]
        for line in reversed(lines):
            try:
                return json.loads(line.decode("utf-8")).get("id")
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue
        return None

    async def wait_closed(self) -> None:
        return None


class _FakeReader:
    """A stand-in worker stdout.

    *echo_id_from* lets the canned response carry the id of the request that was
    just written, which is what the real worker does. Without it the reader
    answers with a line that belongs to no request, and the session correctly
    refuses to accept it.
    """

    def __init__(self, data: bytes = b"", echo_id_from: "_FakeWriter | None" = None):
        self._data = data
        self._echo_id_from = echo_id_from

    async def readline(self) -> bytes:
        if self._echo_id_from is None:
            return self._data
        request_id = self._echo_id_from.last_request_id()
        if request_id is None:
            return self._data
        message = json.loads(self._data.decode("utf-8"))
        message["id"] = request_id
        return json.dumps(message).encode("utf-8") + b"\n"


class _FakeProcess:
    def __init__(self):
        self.stdin = _FakeWriter()
        self.stdout = _FakeReader()
        self.stderr = None
        self.returncode: int | None = None
        self.pid = 1234
        self.killed = False

    async def wait(self) -> int:
        self.returncode = 0
        return 0

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9


@pytest.mark.asyncio
async def test_session_evaluate_handles_timeout(monkeypatch, python_settings):
    from sagemath_mcp import session as session_module

    session = SageSession("timeout", python_settings)
    fake_process = _FakeProcess()

    async def fake_ensure_started() -> None:
        session._process = fake_process

    monkeypatch.setattr(session, "ensure_started", fake_ensure_started)

    restart_called = False

    async def fake_restart_worker(reason: str) -> None:
        nonlocal restart_called
        restart_called = True

    monkeypatch.setattr(session, "_restart_worker", fake_restart_worker)

    async def fake_wait_for(*args, **kwargs):
        coro = args[0]
        coro.close()
        raise TimeoutError

    monkeypatch.setattr(session_module.asyncio, "wait_for", fake_wait_for)

    with pytest.raises(TimeoutError):
        await session.evaluate("1 + 1", want_latex=False, capture_stdout=False)

    assert restart_called is True


@pytest.mark.asyncio
async def test_session_shutdown_kills_on_timeout(monkeypatch, python_settings):
    from sagemath_mcp import session as session_module

    session = SageSession("shutdown", python_settings)
    fake_process = _FakeProcess()
    session._process = fake_process

    async def fake_wait_for(*args, **kwargs):
        coro = args[0]
        coro.close()
        raise TimeoutError

    monkeypatch.setattr(session_module.asyncio, "wait_for", fake_wait_for)

    await session.shutdown()

    assert fake_process.killed is True
    assert fake_process.stdin.closed is True


@pytest.mark.asyncio
async def test_session_launch_fails_without_sage(monkeypatch, python_settings):
    settings = SageSettings(
        sage_binary="nonexistent-sage-binary",
        startup_code="from math import *",
        eval_timeout=5.0,
        idle_ttl=10.0,
        shutdown_grace=1.0,
        max_stdout_chars=1000,
        force_python_worker=False,
    )
    session = SageSession("no-sage", settings)
    from sagemath_mcp.errors import SageProcessError

    with pytest.raises(SageProcessError, match="Unable to locate Sage"):
        await session.ensure_started()


@pytest.mark.asyncio
async def test_session_evaluate_worker_terminated(monkeypatch, python_settings):
    """Worker returns empty bytes (terminated unexpectedly)."""
    from sagemath_mcp.errors import SageProcessError

    session = SageSession("terminated", python_settings)
    fake_process = _FakeProcess()
    fake_process.returncode = -9            # dead, which is why stdout closed

    async def fake_ensure_started():
        session._process = fake_process

    monkeypatch.setattr(session, "ensure_started", fake_ensure_started)

    with pytest.raises(SageProcessError, match="terminated unexpectedly"):
        await session.evaluate("1 + 1", want_latex=False, capture_stdout=False)


@pytest.mark.asyncio
async def test_session_terminate_worker_branches(python_settings):
    """Cover _terminate_worker when there is a process with a running stderr task."""
    session = SageSession("terminate-branches", python_settings)
    await session.ensure_started()
    assert session._process is not None
    assert session._stderr_task is not None

    await session._terminate_worker()

    assert session._process is None
    assert session._stderr_task is None


@pytest.mark.asyncio
async def test_session_terminate_worker_no_process(python_settings):
    """Cover _terminate_worker when there is no process."""
    session = SageSession("terminate-none", python_settings)
    # No process started — should be a no-op
    await session._terminate_worker()
    assert session._process is None


@pytest.mark.asyncio
async def test_manager_reset_and_cancel(python_settings):
    """Cover SageSessionManager.reset() and .cancel() code paths."""
    manager = SageSessionManager(python_settings)
    try:
        session = await manager.get("mgr-ops")
        await session.evaluate("x = 42", want_latex=False, capture_stdout=False)

        await manager.reset("mgr-ops")
        # After reset, x should be undefined
        with pytest.raises(SageEvaluationError):
            await session.evaluate("x + 1", want_latex=False, capture_stdout=False)

        # Re-create state and test cancel
        session = await manager.get("mgr-ops")
        await session.evaluate("y = 10", want_latex=False, capture_stdout=False)
        await manager.cancel("mgr-ops")
        # After cancel (restart), y should be gone
        with pytest.raises(SageEvaluationError):
            session2 = await manager.get("mgr-ops")
            await session2.evaluate("y + 1", want_latex=False, capture_stdout=False)
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_manager_cull_idle_with_shutdown_failure(python_settings):
    """Cover the exception logging branch in cull_idle."""
    eager_settings = SageSettings(
        sage_binary="sage",
        startup_code="from math import *",
        eval_timeout=5.0,
        idle_ttl=0.0,
        shutdown_grace=0.01,
        max_stdout_chars=1000,
        force_python_worker=True,
    )
    manager = SageSessionManager(eager_settings)
    session = await manager.get("cull-fail")
    await session.evaluate("z = 1", want_latex=False, capture_stdout=False)
    session.last_used_at -= 5

    # Patch shutdown to raise
    async def failing_shutdown():
        raise RuntimeError("simulated shutdown failure")

    session.shutdown = failing_shutdown
    # cull_idle uses return_exceptions=True, so the error is caught and logged
    await manager.cull_idle()

    # The session should still have been removed from the manager
    assert manager.snapshot() == []


@pytest.mark.asyncio
async def test_manager_shutdown_with_failure(python_settings):
    """Cover the exception logging branch in manager.shutdown()."""
    manager = SageSessionManager(python_settings)
    session = await manager.get("shutdown-fail")
    await session.evaluate("a = 1", want_latex=False, capture_stdout=False)

    async def failing_shutdown():
        raise RuntimeError("simulated")

    session.shutdown = failing_shutdown

    # shutdown should not propagate the exception (return_exceptions=True)
    await manager.shutdown()
    assert manager.snapshot() == []


@pytest.mark.asyncio
async def test_session_shutdown_noop_when_not_started(python_settings):
    """Cover shutdown early return when no process exists."""
    session = SageSession("noop-shutdown", python_settings)
    await session.shutdown()  # should be a no-op


@pytest.mark.asyncio
async def test_session_is_alive(python_settings):
    session = SageSession("alive-check", python_settings)
    assert session.is_alive() is False
    try:
        await session.ensure_started()
        assert session.is_alive() is True
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_session_should_cull(python_settings):
    session = SageSession("cull-check", python_settings)
    assert session.should_cull() is False
    session.last_used_at -= python_settings.idle_ttl + 1
    assert session.should_cull() is True


@pytest.mark.asyncio
async def test_launch_worker_no_python_interpreter(monkeypatch, python_settings):
    """Cover line 68: no python interpreter found."""
    monkeypatch.setattr(sys, "executable", "")
    import shutil as _shutil

    orig_which = _shutil.which

    def fake_which(name):
        if name in ("python3", "python"):
            return None
        return orig_which(name)

    monkeypatch.setattr(_shutil, "which", fake_which)

    session = SageSession("no-python", python_settings)
    with pytest.raises(SageProcessError, match="Unable to locate a Python interpreter"):
        await session.ensure_started()


@pytest.mark.asyncio
async def test_launch_worker_sage_venv_and_pythonpath(monkeypatch, python_settings):
    """Cover lines 80-82 (SAGE_VENV) and 85 (existing PYTHONPATH)."""
    monkeypatch.setenv("SAGE_VENV", "/fake/sage/venv")
    monkeypatch.setenv("PYTHONPATH", "/existing/path")

    session = SageSession("env-paths", python_settings)
    try:
        await session.ensure_started()
        result = await session.evaluate("2 + 2", want_latex=False, capture_stdout=False)
        assert result.result == "4"
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_reset_worker_terminated(monkeypatch, python_settings):
    """Cover line 172: worker terminated during reset."""
    session = SageSession("reset-terminated", python_settings)
    fake_process = _FakeProcess()
    # readline returns empty bytes = worker died
    fake_process.stdout = _FakeReader()  # default returns b""
    fake_process.returncode = -9

    async def fake_ensure_started():
        session._process = fake_process

    monkeypatch.setattr(session, "ensure_started", fake_ensure_started)

    with pytest.raises(SageProcessError, match="terminated during reset"):
        await session.reset()


@pytest.mark.asyncio
async def test_reset_worker_returns_failure(monkeypatch, python_settings):
    """Cover line 175: worker returns ok=False during reset."""
    import json

    session = SageSession("reset-fail", python_settings)
    fake_process = _FakeProcess()
    fake_process.stdout = _FakeReader(
        json.dumps({"ok": False}).encode() + b"\n", echo_id_from=fake_process.stdin
    )

    async def fake_ensure_started():
        session._process = fake_process

    monkeypatch.setattr(session, "ensure_started", fake_ensure_started)

    with pytest.raises(SageProcessError, match="Failed to reset"):
        await session.reset()


@pytest.mark.asyncio
async def test_confinement_is_asked_of_the_worker(monkeypatch, python_settings):
    """Item 128: the worker confined itself, so the session asks it."""
    import json

    session = SageSession("confinement", python_settings)
    fake_process = _FakeProcess()
    fake_process.stdout = _FakeReader(
        json.dumps({"ok": True, "confinement": "landlock (ABI 6)"}).encode() + b"\n",
        echo_id_from=fake_process.stdin,
    )

    async def fake_ensure_started():
        session._process = fake_process

    monkeypatch.setattr(session, "ensure_started", fake_ensure_started)
    assert await session.confinement() == "landlock (ABI 6)"


@pytest.mark.asyncio
async def test_confinement_of_a_dead_worker_is_an_error(monkeypatch, python_settings):
    session = SageSession("confinement-dead", python_settings)
    fake_process = _FakeProcess()
    fake_process.stdout = _FakeReader()  # b"": the worker died
    fake_process.returncode = -9

    async def fake_ensure_started():
        session._process = fake_process

    monkeypatch.setattr(session, "ensure_started", fake_ensure_started)
    with pytest.raises(SageProcessError, match="terminated during a status request"):
        await session.confinement()


@pytest.mark.asyncio
async def test_terminate_worker_process_still_running(python_settings):
    """Cover lines 225-227: process.returncode is None (still running) during terminate."""
    session = SageSession("terminate-running", python_settings)
    await session.ensure_started()
    assert session._process is not None
    # Ensure returncode is None (process still alive)
    assert session._process.returncode is None

    await session._terminate_worker()
    assert session._process is None


@pytest.mark.asyncio
async def test_cull_idle_no_stale_sessions(python_settings):
    """Cover lines 263->261, 266: cull_idle with no stale sessions (early return)."""
    manager = SageSessionManager(python_settings)
    try:
        session = await manager.get("not-stale")
        await session.evaluate("1+1", want_latex=False, capture_stdout=False)
        # Session is fresh, so nothing should be culled
        await manager.cull_idle()
        assert len(manager.snapshot()) == 1
    finally:
        await manager.shutdown()


# ---------------------------------------------------------------------------
# Code journal and session persistence
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_code_journal_records_evaluations(python_settings):
    """Verify that successful evaluations are recorded in the journal."""
    session = SageSession("journal-test", python_settings)
    try:
        await session.evaluate("x = 42", want_latex=False, capture_stdout=False)
        await session.evaluate("y = x + 1", want_latex=False, capture_stdout=False)
        assert len(session._code_journal) == 2
        assert "x = 42" in session._code_journal[0]
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_code_journal_cleared_on_reset(python_settings):
    """Verify that reset clears the journal."""
    session = SageSession("journal-reset", python_settings)
    try:
        await session.evaluate("a = 1", want_latex=False, capture_stdout=False)
        assert len(session._code_journal) == 1
        await session.reset()
        assert len(session._code_journal) == 0
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_journal_save_and_load(python_settings, tmp_path):
    """Test saving and loading a code journal to/from disk."""
    settings = SageSettings(
        sage_binary="sage",
        startup_code="from math import *",
        eval_timeout=5.0,
        idle_ttl=10.0,
        shutdown_grace=1.0,
        max_stdout_chars=1000,
        force_python_worker=True,
        persist_sessions=True,
        persist_dir=str(tmp_path),
    )
    session = SageSession("persist-test", settings)
    try:
        await session.evaluate("total = 100", want_latex=False, capture_stdout=False)
        await session.evaluate("half = total / 2", want_latex=False, capture_stdout=False)
        session.save_journal()

        journal_path = session._persist_path()
        assert journal_path.exists()

        loaded = SageSession.load_journal(journal_path)
        assert len(loaded) == 2
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_journal_save_noop_when_disabled(python_settings):
    """save_journal is a no-op when persistence is disabled."""
    session = SageSession("no-persist", python_settings)
    try:
        await session.evaluate("x = 1", want_latex=False, capture_stdout=False)
        session.save_journal()  # should not raise
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_restore_from_journal(python_settings):
    """Test replaying a journal to restore session state."""
    session = SageSession("replay-test", python_settings)
    try:
        replayed = await session.restore_from_journal(
            ["val = 99", "val + 1"]
        )
        assert replayed == 2
        result = await session.evaluate("val", want_latex=False, capture_stdout=False)
        assert result.result == "99"
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_restore_from_journal_stops_on_error(python_settings):
    """Journal replay stops at first error and returns partial count."""
    session = SageSession("replay-error", python_settings)
    try:
        replayed = await session.restore_from_journal(
            ["a = 1", "raise ValueError('boom')", "b = 2"]
        )
        assert replayed == 1  # only first entry succeeded
    finally:
        await session.shutdown()


def _persisting(tmp_path) -> SageSettings:
    return SageSettings(
        sage_binary="sage",
        startup_code="from math import *",
        eval_timeout=5.0,
        idle_ttl=10.0,
        shutdown_grace=1.0,
        max_stdout_chars=1000,
        force_python_worker=True,
        persist_sessions=True,
        persist_dir=str(tmp_path),
    )


@pytest.mark.asyncio
async def test_manager_shutdown_deletes_the_journals_it_owns(tmp_path):
    """No journal outlives the server: no later process can name its keys.

    A token is an alias held in memory and a scope is a connection's or the
    process's, so a journal kept at shutdown was caller code on disk that
    nothing would read or delete. The live workspaces' journals go, and so do
    those of workspaces stopped or culled earlier in the process, which are
    kept while it runs.
    """
    manager = SageSessionManager(_persisting(tmp_path))
    live = await manager.get("shutdown-live")
    await live.evaluate("x = 42", want_latex=False, capture_stdout=False)
    stopped = await manager.get("shutdown-stopped")
    await stopped.evaluate("y = 1", want_latex=False, capture_stdout=False)
    assert await manager.stop("shutdown-stopped", "default")
    assert stopped._persist_path().exists(), "kept while the server runs"
    await manager.shutdown()
    assert sorted(tmp_path.rglob("*.journal.json")) == []


@pytest.mark.asyncio
async def test_a_reserved_keys_journal_is_never_restored(tmp_path):
    """The server's own workspaces start empty, whatever a file on disk holds.

    Their keys are the same in every process, so the readiness probe's was the
    one journal a later process could replay (item 136).
    """
    settings = _persisting(tmp_path)
    planted = SageSession("__readiness_probe__", settings)
    planted._code_journal = [("planted_136 = 1", False)]
    planted.save_journal()
    path = planted._persist_path()
    assert path is not None and path.exists()
    manager = SageSessionManager(settings)
    try:
        probe = await manager.get("__readiness_probe__")
        result = await probe.evaluate("'planted_136' in dir()", want_latex=False,
                                      capture_stdout=False)
        assert result.result == "False"
        assert not path.exists()
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_manager_restores_journal_on_get(tmp_path):
    """Manager.get() replays the journal of a workspace stopped earlier in the process."""
    manager = SageSessionManager(_persisting(tmp_path))
    try:
        first = await manager.get("restore-test")
        await first.evaluate("saved_var = 123", want_latex=False, capture_stdout=False)
        assert await manager.stop("restore-test", "default")

        again = await manager.get("restore-test")
        assert again is not first
        result = await again.evaluate("saved_var", want_latex=False, capture_stdout=False)
        assert result.result == "123"
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_terminate_worker_without_stdin(python_settings):
    """Cover branch 265->269: process exists but stdin is None."""
    session = SageSession("no-stdin", python_settings)
    await session.ensure_started()
    # Simulate stdin already closed
    session._process.stdin = None
    await session._terminate_worker()
    assert session._process is None


@pytest.mark.asyncio
async def test_terminate_worker_already_exited(python_settings):
    """Cover branch 269->272: process already exited (returncode set)."""
    session = SageSession("already-exited", python_settings)
    await session.ensure_started()
    # Kill the process first so returncode is set
    session._process.kill()
    await session._process.wait()
    assert session._process.returncode is not None
    # Now terminate should skip kill() since it already exited
    await session._terminate_worker()
    assert session._process is None


@pytest.mark.asyncio
async def test_manager_get_empty_journal_file(tmp_path):
    """Cover branch 295->301: journal file exists but is empty list."""
    import json

    settings = SageSettings(
        sage_binary="sage",
        startup_code="from math import *",
        eval_timeout=5.0,
        idle_ttl=10.0,
        shutdown_grace=1.0,
        max_stdout_chars=1000,
        force_python_worker=True,
        persist_sessions=True,
        persist_dir=str(tmp_path),
    )
    # Write an empty journal
    (tmp_path / "empty-journal.journal.json").write_text(json.dumps([]))

    manager = SageSessionManager(settings)
    try:
        session = await manager.get("empty-journal")
        # Should not crash, just skip restore
        assert session._code_journal == []
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_manager_shutdown_goes_on_when_a_journal_cannot_be_deleted(
    tmp_path, monkeypatch
):
    """A journal that cannot be deleted is logged; the workers are still stopped."""
    manager = SageSessionManager(_persisting(tmp_path))
    session = await manager.get("delete-fail")
    await session.evaluate("x = 1", want_latex=False, capture_stdout=False)

    def undeletable(self):
        raise SageProcessError("read-only volume")

    monkeypatch.setattr(SageSession, "_discard_persisted_journal", undeletable)
    await manager.shutdown()
    assert manager.snapshot() == []
    assert not session.is_alive()


@pytest.mark.asyncio
async def test_interrupt_preserves_namespace(python_settings):
    """Interrupting must abandon the computation, not the variables.

    This is the difference from cancel(), which restarts the worker and drops
    everything the caller has built up.
    """
    session = SageSession("interrupt-keeps-state", python_settings)
    try:
        await session.evaluate("treasure = 12345", want_latex=False, capture_stdout=False)

        async def long_running():
            with pytest.raises(SageEvaluationError) as excinfo:
                await session.evaluate(
                    "x = 0\nfor i in range(10**9):\n    x += i\nx",
                    want_latex=False,
                    capture_stdout=False,
                )
            return excinfo.value

        task = asyncio.create_task(long_running())
        await asyncio.sleep(0.5)
        assert await session.interrupt() is True
        error = await task
        assert error.error_type == "Interrupted"

        # The whole point: state survived.
        result = await session.evaluate("treasure", want_latex=False, capture_stdout=False)
        assert result.result == "12345"
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_interrupt_reports_when_no_worker(python_settings):
    """Interrupting a session that never started is a no-op, not an error."""
    session = SageSession("interrupt-no-worker", python_settings)
    assert await session.interrupt() is False


@pytest.mark.asyncio
async def test_interrupt_while_idle_leaves_worker_usable(python_settings):
    """A stray interrupt with nothing running must not kill the worker.

    This asserted True until the idle worker was found to wedge under real
    Sage: the SIGINT arrived while it was blocked in readline(), where there is
    no computation to abort, and it could not answer the next request. The
    pure-Python worker swallowed it, which is why only the Sage suite showed it.
    Now nothing is signalled at all and False means "nothing was running".
    """
    session = SageSession("interrupt-idle", python_settings)
    try:
        await session.evaluate("kept = 7", want_latex=False, capture_stdout=False)
        assert await session.interrupt() is False
        await asyncio.sleep(0.3)
        result = await session.evaluate("kept", want_latex=False, capture_stdout=False)
        assert result.result == "7"
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_named_sessions_are_isolated(python_settings):
    """Workspaces under one client must not share variables."""
    manager = SageSessionManager(python_settings)
    try:
        curves = await manager.get(manager.key_for("client", "curves"))
        scratch = await manager.get(manager.key_for("client", "scratch"))
        assert curves is not scratch

        await curves.evaluate("only_here = 1", want_latex=False, capture_stdout=False)
        with pytest.raises(SageEvaluationError):
            await scratch.evaluate("only_here", want_latex=False, capture_stdout=False)
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_default_session_key_is_unchanged(python_settings):
    """The default workspace keys on the bare scope.

    Journal filenames derive from the key, so changing this would orphan every
    previously persisted session.
    """
    manager = SageSessionManager(python_settings)
    assert manager.key_for("client") == "client"
    assert manager.key_for("client", "default") == "client"
    assert manager.key_for("client", "curves") == "client::curves"
    assert manager.split_key("client") == ("client", "default")
    assert manager.split_key("client::curves") == ("client", "curves")


@pytest.mark.asyncio
async def test_list_and_stop_named_sessions(python_settings):
    manager = SageSessionManager(python_settings)
    try:
        await manager.get(manager.key_for("alice", "a"))
        await manager.get(manager.key_for("alice", "b"))
        await manager.get(manager.key_for("bob", "c"))

        listed = await manager.list_for_scope("alice")
        assert [entry["name"] for entry in listed] == ["a", "b"]
        assert all(entry["alive"] for entry in listed)

        assert await manager.stop("alice", "a") is True
        assert [e["name"] for e in await manager.list_for_scope("alice")] == ["b"]
        # Other clients are unaffected.
        assert [e["name"] for e in await manager.list_for_scope("bob")] == ["c"]
        # Stopping something that is not there reports it rather than raising.
        assert await manager.stop("alice", "a") is False
    finally:
        await manager.shutdown()


def test_named_session_journal_filename_is_safe(tmp_path):
    """"::" must not reach the filesystem."""
    settings = SageSettings(
        force_python_worker=True, persist_sessions=True, persist_dir=str(tmp_path)
    )
    session = SageSession("client::curves", settings)
    path = session._persist_path()
    assert path is not None
    assert "::" not in path.name
    assert path.name.startswith("client__curves-")
    assert path.name.endswith(".journal.json")


@pytest.mark.parametrize(
    "name",
    ["a/b", "a?b", "a:b", "a b", "a__b", "a\\b", "ünïcode", "a" * 80, "a.b"],
)
def test_journal_paths_are_unique_per_workspace(tmp_path, name):
    """Distinct workspaces must never share a journal file.

    Replacing unsafe characters with "_" was not injective: "a/b" and "a?b" both
    became "a_b", so one workspace could overwrite another's journal and later
    restore the wrong code into its namespace.
    """
    settings = SageSettings(
        force_python_worker=True, persist_sessions=True, persist_dir=str(tmp_path)
    )
    manager = SageSessionManager(settings)
    key = manager.key_for("client", name)
    path = SageSession(key, settings)._persist_path()
    assert path is not None
    # No separator or traversal may survive into the filename.
    assert "/" not in path.name and "\\" not in path.name
    assert ".." not in path.name


def test_journal_paths_do_not_collide(tmp_path):
    """The specific collision from the review: a/b vs a?b."""
    settings = SageSettings(
        force_python_worker=True, persist_sessions=True, persist_dir=str(tmp_path)
    )
    manager = SageSessionManager(settings)
    names = ["a/b", "a?b", "a:b", "a_b", "a__b", "a b"]
    paths = {
        SageSession(manager.key_for("client", name), settings)._persist_path()
        for name in names
    }
    assert len(paths) == len(names), "distinct workspaces mapped to the same journal file"


@pytest.mark.asyncio
async def test_idle_culling_persists_the_journal(tmp_path):
    """Culling must not silently discard state that persistence promised to keep.

    shutdown() and stop() saved journals; cull_idle did not, so the ordinary
    idle lifecycle threw the state away.
    """
    settings = SageSettings(
        force_python_worker=True,
        persist_sessions=True,
        persist_dir=str(tmp_path),
        idle_ttl=0.0,
    )
    manager = SageSessionManager(settings)
    try:
        session = await manager.get("cull-persist")
        await session.evaluate("survivor = 4321", want_latex=False, capture_stdout=False)
        assert session._code_journal, "journal should hold the assignment"

        await asyncio.sleep(0.05)
        await manager.cull_idle()

        restored = await manager.get("cull-persist")
        result = await restored.evaluate("survivor", want_latex=False, capture_stdout=False)
        assert result.result == "4321", "culling discarded the journal"
    finally:
        await manager.shutdown()


def test_legacy_journal_is_still_found_after_the_rename(tmp_path):
    """Upgrading must not orphan journals written by earlier versions.

    The digest was added so distinct workspaces cannot collide, but it changed
    every filename -- including plain default sessions, whose journal used to be
    named after the session id alone.
    """
    settings = SageSettings(
        force_python_worker=True, persist_sessions=True, persist_dir=str(tmp_path)
    )
    session = SageSession("legacy-client", settings)

    # A journal written by the previous scheme.
    legacy = tmp_path / "legacy-client.journal.json"
    legacy.write_text(json.dumps(["heirloom = 11"]), encoding="utf-8")

    found = session.existing_journal_path()
    assert found == legacy, "the pre-digest journal was not found"
    assert SageSession.load_journal(found) == ["heirloom = 11"]


@pytest.mark.asyncio
async def test_legacy_journal_is_restored_and_migrated(tmp_path):
    settings = SageSettings(
        force_python_worker=True, persist_sessions=True, persist_dir=str(tmp_path)
    )
    (tmp_path / "migrate-me.journal.json").write_text(
        json.dumps(["heirloom = 11"]), encoding="utf-8"
    )

    manager = SageSessionManager(settings)
    try:
        session = await manager.get("migrate-me")
        result = await session.evaluate("heirloom", want_latex=False, capture_stdout=False)
        assert result.result == "11", "legacy state was not restored"

        session.save_journal()
        assert session._persist_path().exists(), "journal was not written under the new name"
        assert not (tmp_path / "migrate-me.journal.json").exists(), (
            "the legacy file should be retired so the two schemes cannot diverge"
        )
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_reset_after_a_cancelled_evaluation_does_not_read_the_stale_response(tmp_path):
    """reset() must match response IDs like evaluate() does.

    A cancelled evaluation leaves its response in the pipe. reset() read the
    next line unconditionally, so it consumed that stale line, saw a response
    for a different request and failed -- and the evaluation after it then had
    to drain the reset's own response.
    """
    settings = SageSettings(force_python_worker=True, eval_timeout=30.0)
    session = SageSession("stale-reset", settings)
    await session.ensure_started()
    try:
        await session.evaluate("marker = 1", want_latex=False, capture_stdout=False)

        # Cancel mid-flight; the worker still answers, into an empty pipe.
        task = asyncio.create_task(
            session.evaluate(
                "total = sum(range(60000000))\ntotal / 0",
                want_latex=False,
                capture_stdout=False,
            )
        )
        await asyncio.sleep(0.2)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

        await session.reset()          # used to raise SageProcessError
        result = await session.evaluate("2 + 2", want_latex=False, capture_stdout=False)
        assert result.result == "4", "the evaluation after reset read a stale response"
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_worker_responses_without_the_expected_id_are_not_accepted(tmp_path):
    """An ID-less line must not be taken as a request's final response."""
    settings = SageSettings(force_python_worker=True, eval_timeout=30.0)
    session = SageSession("id-required", settings)
    await session.ensure_started()
    try:
        reader = session._process.stdout
        original = reader.readline
        lines = [
            json.dumps({"ok": True, "result_type": "expression", "result": "'spoofed'"}).encode()
            + b"\n"
        ]

        async def fake_readline():
            if lines:
                return lines.pop(0)
            return await original()

        reader.readline = fake_readline
        result = await session.evaluate("6 * 7", want_latex=False, capture_stdout=False)
        assert result.result == "42", "an ID-less response was accepted as the answer"
    finally:
        await session.shutdown()


# ---------------------------------------------------------------------------
# Worker protocol edge cases
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_unparsable_worker_lines_are_skipped_not_fatal(tmp_path):
    """Anything non-JSON on the pipe is noise, not this request's answer."""
    settings = SageSettings(force_python_worker=True, eval_timeout=30.0)
    session = SageSession("noisy", settings)
    await session.ensure_started()
    try:
        reader = session._process.stdout
        original = reader.readline
        junk = [b"not json at all\n", b"<<< banner >>>\n"]

        async def fake_readline():
            if junk:
                return junk.pop(0)
            return await original()

        reader.readline = fake_readline
        result = await session.evaluate("6 * 7", want_latex=False, capture_stdout=False)
        assert result.result == "42"
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_a_worker_that_never_answers_this_request_is_abandoned(tmp_path):
    """Waiting for a matching id is unbounded if the peer repeats itself.

    A stub doing exactly that once spun here until the process ran out of
    memory, so the wait gives up after a fixed number of stale lines.
    """
    settings = SageSettings(force_python_worker=True, eval_timeout=30.0)
    session = SageSession("broken-record", settings)
    await session.ensure_started()
    try:
        stale = json.dumps({"ok": True, "id": "someone-else", "result": "'x'"}).encode() + b"\n"

        async def fake_readline():
            return stale

        session._process.stdout.readline = fake_readline
        with pytest.raises(SageProcessError, match="do not answer"):
            await session.evaluate("1 + 1", want_latex=False, capture_stdout=False)
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_interrupt_reports_false_when_the_worker_is_gone(tmp_path, monkeypatch):
    """A dead process cannot be interrupted, and that is not an error."""
    settings = SageSettings(force_python_worker=True, eval_timeout=30.0)
    session = SageSession("gone", settings)
    await session.ensure_started()
    try:
        def boom(_signal):
            raise ProcessLookupError("no such process")

        monkeypatch.setattr(session._process, "send_signal", boom)
        session._in_flight = "pretend-a-request-is-running"
        assert await session.interrupt() is False
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_manager_interrupt_is_false_for_an_unknown_session(tmp_path):
    manager = SageSessionManager(SageSettings(force_python_worker=True))
    try:
        assert await manager.interrupt("never-started") is False
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_culling_still_reclaims_a_worker_when_the_journal_cannot_be_saved(
    tmp_path, monkeypatch
):
    """A persistence failure must not strand the worker it was culling."""
    settings = SageSettings(
        force_python_worker=True, idle_ttl=0.0, persist_sessions=True,
        persist_dir=str(tmp_path),
    )
    manager = SageSessionManager(settings)
    try:
        session = await manager.get("doomed")
        await session.evaluate("kept = 1", want_latex=False, capture_stdout=False)

        def boom():
            raise OSError("disk full")

        monkeypatch.setattr(session, "save_journal", boom)
        await manager.cull_idle()
        assert not session.is_alive(), "the worker survived a failed journal save"
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_stdout_events_are_dropped_when_nobody_is_listening(tmp_path):
    """A non-streaming caller still has to skip the worker's stdout events."""
    settings = SageSettings(force_python_worker=True, eval_timeout=30.0)
    session = SageSession("no-listener", settings)
    await session.ensure_started()
    try:
        reader = session._process.stdout
        original = reader.readline
        held: list[bytes] = []

        async def fake_readline():
            if held:
                return held.pop(0)
            raw = await original()
            request_id = json.loads(raw.decode("utf-8")).get("id")
            held.append(raw)          # give the real answer back next time
            # A stdout event for this very request, with nobody listening.
            return json.dumps(
                {"type": "stdout", "id": request_id, "text": "ignored"}
            ).encode() + b"\n"

        reader.readline = fake_readline
        result = await session.evaluate("11 * 11", want_latex=False, capture_stdout=False)
        assert result.result == "121"
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_interrupting_an_idle_worker_signals_nothing(tmp_path):
    """An idle worker must not be signalled at all.

    It is blocked in readline(), where a SIGINT has no computation to abort.
    Sending one anyway left a real Sage worker unable to answer the next
    request: that evaluation timed out and the worker was restarted, losing
    exactly the namespace the interrupt was supposed to protect -- while the
    tool reported "state preserved".
    """
    manager = SageSessionManager(SageSettings(force_python_worker=True))
    try:
        session = await manager.get("idle")
        await session.evaluate("marker = 1", want_latex=False, capture_stdout=False)

        assert await manager.interrupt("idle") is False, "signalled an idle worker"

        # And the session is still perfectly usable afterwards.
        result = await session.evaluate("marker", want_latex=False, capture_stdout=False)
        assert result.result == "1"
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_interrupting_a_running_computation_keeps_the_namespace(tmp_path):
    """The case interrupt exists for: stop the work, keep the variables."""
    manager = SageSessionManager(SageSettings(force_python_worker=True, eval_timeout=30.0))
    try:
        session = await manager.get("busy")
        await session.evaluate("marker = 2", want_latex=False, capture_stdout=False)

        task = asyncio.create_task(
            session.evaluate("sum(range(80000000))", want_latex=False, capture_stdout=False)
        )
        await asyncio.sleep(0.2)
        assert await manager.interrupt("busy") is True, "a running computation was not signalled"

        with contextlib.suppress(Exception):
            await task
        result = await session.evaluate("marker", want_latex=False, capture_stdout=False)
        assert result.result == "2", "the namespace did not survive the interrupt"
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_stdout_events_reach_the_callback_as_they_arrive(tmp_path):
    """The streaming path: each completed line is dispatched while the code runs."""
    settings = SageSettings(force_python_worker=True, eval_timeout=30.0)
    session = SageSession("streamer", settings)
    seen: list[str] = []

    async def on_stdout(text: str) -> None:
        seen.append(text)

    await session.ensure_started()
    try:
        result = await session.evaluate(
            "for _i in range(3):\n    print(_i)\n",
            want_latex=False,
            capture_stdout=True,
            on_stdout=on_stdout,
        )
        assert seen == ["0", "1", "2"]
        assert result.stdout == "0\n1\n2\n"
    finally:
        await session.shutdown()


# conda-forge's `sage` 10.9, verbatim but for the prefix: a console script for
# `sage.cli`, written by pip as a /bin/sh trampoline. `sage -python` fails on it.
_CONDA_FORGE_SAGE = b"""#!/bin/sh
\'\'\'exec' /opt/conda/envs/s/bin/python "$0" "$@"
' \'\'\'
import sys
from sage.cli.__main__ import main
if __name__ == '__main__':
    sys.argv[0] = sys.argv[0].removesuffix('.exe')
    sys.exit(main())
"""


@pytest.mark.asyncio
async def test_a_missing_sage_binary_is_reported_clearly(monkeypatch):
    """The message has to name the binary and the setting that changes it."""
    import shutil as shutil_module

    settings = SageSettings(force_python_worker=False, sage_binary="definitely-not-sage")
    session = SageSession("no-sage", settings)
    monkeypatch.setattr(shutil_module, "which", lambda _name, path=None: None)
    with pytest.raises(SageProcessError, match="definitely-not-sage"):
        await session.ensure_started()


@pytest.mark.asyncio
async def test_the_sage_worker_is_launched_through_the_configured_binary(monkeypatch):
    """Not force_python_worker: the real command is `sage -python -m ...`."""
    import shutil as shutil_module

    from sagemath_mcp import session as session_module

    recorded: dict[str, tuple] = {}

    async def fake_exec(*command, **kwargs):
        recorded["command"] = command
        recorded["kwargs"] = kwargs
        raise SageProcessError("stopped before spawning")

    monkeypatch.setattr(shutil_module, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(session_module.asyncio, "create_subprocess_exec", fake_exec)

    settings = SageSettings(force_python_worker=False, sage_binary="sage")
    session = SageSession("real-sage", settings)
    with pytest.raises(SageProcessError):
        await session.ensure_started()

    assert recorded["command"][:4] == (
        "/usr/bin/sage", "-python", "-m", "sagemath_mcp._sage_worker"
    )


@pytest.mark.asyncio
async def test_a_sage_beside_the_servers_interpreter_is_found_off_path(monkeypatch, tmp_path):
    """A client starts the server by absolute path without activating its
    environment, so `sage` is not on PATH -- but it is next to sys.executable."""
    import shutil as shutil_module

    from sagemath_mcp import session as session_module

    env_bin = tmp_path / "bin"
    env_bin.mkdir()
    sage = env_bin / "sage"
    sage.write_bytes(_CONDA_FORGE_SAGE)
    sage.chmod(0o755)
    recorded: dict[str, tuple] = {}

    async def fake_exec(*command, **kwargs):
        recorded["command"] = command
        raise SageProcessError("stopped before spawning")

    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.setattr(session_module.sys, "executable", str(env_bin / "python"))
    monkeypatch.setattr(session_module.asyncio, "create_subprocess_exec", fake_exec)
    assert shutil_module.which("sage") is None

    session = SageSession("off-path", SageSettings(force_python_worker=False))
    with pytest.raises(SageProcessError, match="stopped before spawning"):
        await session.ensure_started()

    assert recorded["command"][0] == "/opt/conda/envs/s/bin/python"


async def _launch_env(monkeypatch, sage_path: str) -> dict[str, str]:
    """The environment a worker for the `sage` at sage_path is spawned with."""
    import shutil as shutil_module

    from sagemath_mcp import session as session_module

    recorded: dict[str, dict[str, str]] = {}

    async def fake_exec(*command, **kwargs):
        recorded["env"] = kwargs["env"]
        raise SageProcessError("stopped before spawning")

    monkeypatch.setattr(shutil_module, "which", lambda name, path=None: sage_path)
    monkeypatch.setattr(session_module.asyncio, "create_subprocess_exec", fake_exec)
    session = SageSession("launch-env", SageSettings(force_python_worker=False))
    with pytest.raises(SageProcessError, match="stopped before spawning"):
        await session.ensure_started()
    return recorded["env"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("client_path", "worker_path"),
    [
        pytest.param("/usr/bin:/bin", "{env_bin}:/usr/bin:/bin", id="off-path"),
        pytest.param("/usr/bin:{env_bin}:/bin", "/usr/bin:{env_bin}:/bin", id="already-on-path"),
        # Not "{env_bin}:" -- an empty entry is the current directory.
        pytest.param("", "{env_bin}", id="empty-path"),
    ],
)
async def test_the_worker_finds_the_programs_of_its_sages_environment(
    monkeypatch, tmp_path, client_path, worker_path
):
    """Sage 10.10 runs `gap` while importing sage.all, so conda-forge's `sage`
    started off PATH failed every tool with "No such file or directory: 'gap'".
    The worker gets the `sage`'s directory first on PATH, as activation would."""
    env_bin = tmp_path / "env" / "bin"
    env_bin.mkdir(parents=True)
    sage = env_bin / "sage"
    sage.write_bytes(_CONDA_FORGE_SAGE)
    monkeypatch.setenv("PATH", client_path.format(env_bin=env_bin))

    env = await _launch_env(monkeypatch, str(sage))

    assert env["PATH"] == worker_path.format(env_bin=env_bin)


@pytest.mark.asyncio
async def test_the_worker_does_not_put_its_start_directory_on_sys_path(monkeypatch, tmp_path):
    """Review of item 128: `python -m` puts the directory it starts in first
    on `sys.path`, which the worker's Landlock rules open; from the home
    directory that was all of it."""
    sage = tmp_path / "sage"
    sage.write_bytes(_CONDA_FORGE_SAGE)
    env = await _launch_env(monkeypatch, str(sage))
    assert env["PYTHONSAFEPATH"] == "1"


@pytest.mark.parametrize(
    ("script", "expected"),
    [
        pytest.param(_CONDA_FORGE_SAGE, ["/opt/conda/envs/s/bin/python"], id="trampoline"),
        pytest.param(
            _CONDA_FORGE_SAGE.replace(
                b"/opt/conda/envs/s/bin/python", b'"/opt/my envs/s/bin/python"'
            ),
            ["/opt/my envs/s/bin/python"],
            id="quoted-trampoline",
        ),
        pytest.param(
            b"#!/venv/bin/python3.13\nfrom sage.cli.__main__ import main\n",
            ["/venv/bin/python3.13"],
            id="shebang",
        ),
        pytest.param(
            b"#!/usr/bin/env python3\nfrom sage.cli.__main__ import main\n",
            ["/usr/bin/env", "python3"],
            id="env-shebang",
        ),
        # The Docker image's and passagemath's `sage`: a shell script that
        # accepts -python, so the launch stays `sage -python`.
        pytest.param(b"#!/bin/sh\n#\n# Sage: a free open-source ...\n", None, id="shell"),
        pytest.param(b"#!/bin/sh\nexec python -c 'from sage.cli import main'\n", None,
                     id="cli-without-interpreter"),
        pytest.param(b"from sage.cli.__main__ import main\n", None, id="no-shebang"),
    ],
)
def test_a_sage_cli_console_script_names_its_interpreter(tmp_path, script, expected):
    from sagemath_mcp.session import _console_script_interpreter

    sage = tmp_path / "sage"
    sage.write_bytes(script)
    assert _console_script_interpreter(str(sage)) == expected


def test_an_unreadable_sage_falls_back_to_the_shell_launcher(tmp_path):
    from sagemath_mcp.session import _console_script_interpreter

    assert _console_script_interpreter(str(tmp_path / "missing")) is None


@pytest.mark.asyncio
async def test_conda_forge_sage_launches_the_worker_on_its_own_python(monkeypatch, tmp_path):
    """conda-forge's `sage` rejects -python ("unrecognized arguments"), so every
    tool failed on it; the worker is started with the interpreter it names."""
    import shutil as shutil_module

    from sagemath_mcp import session as session_module

    sage = tmp_path / "sage"
    sage.write_bytes(_CONDA_FORGE_SAGE)
    recorded: dict[str, tuple] = {}

    async def fake_exec(*command, **kwargs):
        recorded["command"] = command
        raise SageProcessError("stopped before spawning")

    monkeypatch.setattr(shutil_module, "which", lambda name: str(sage))
    monkeypatch.setattr(session_module.asyncio, "create_subprocess_exec", fake_exec)

    session = SageSession("conda-sage", SageSettings(force_python_worker=False))
    with pytest.raises(SageProcessError):
        await session.ensure_started()

    assert recorded["command"] == (
        "/opt/conda/envs/s/bin/python", "-m", "sagemath_mcp._sage_worker"
    )


def test_a_workspace_with_unsafe_characters_adopts_no_ambiguous_legacy_journal(tmp_path):
    """"a/b" and "a?b" both sanitised to "a_b", so that filename proves nothing."""
    settings = SageSettings(
        force_python_worker=True, persist_sessions=True, persist_dir=str(tmp_path)
    )
    session = SageSession("a/b", settings)
    legacy_names = [path.name for path in session._legacy_persist_paths()]
    assert "a_b.journal.json" not in legacy_names, (
        "adopted a legacy file that could belong to a different workspace"
    )


@pytest.mark.asyncio
async def test_a_slow_stdout_callback_does_not_keep_the_worker_marked_busy(tmp_path):
    """The computing flag must end when the worker's answer arrives.

    A streaming caller's callback is arbitrary code and can be slow. If awaiting
    it blocks the read loop, the worker can finish, print its response and go
    back to waiting for input -- genuinely idle -- while the session still
    believes a computation is running. interrupt() then signals an idle worker,
    which is the exact unsafe path this flag was introduced to close.
    """
    settings = SageSettings(force_python_worker=True, eval_timeout=30.0)
    session = SageSession("slow-callback", settings)
    await session.ensure_started()
    release = asyncio.Event()
    first_line = asyncio.Event()

    async def blocking_on_stdout(text: str) -> None:
        first_line.set()
        await release.wait()          # hold the callback open

    try:
        task = asyncio.create_task(
            session.evaluate(
                "print('one')\nprint('two')\n42\n",
                want_latex=False,
                capture_stdout=True,
                on_stdout=blocking_on_stdout,
            )
        )
        await asyncio.wait_for(first_line.wait(), timeout=10)
        # Give the worker time to finish and answer while the callback is held.
        await asyncio.sleep(0.5)

        assert await session.interrupt() is False, (
            "signalled a worker that had already answered and gone idle"
        )

        release.set()
        result = await asyncio.wait_for(task, timeout=10)
        assert result.result == "42"
    finally:
        release.set()
        await session.shutdown()


@pytest.mark.asyncio
async def test_a_slow_callback_cannot_time_out_a_completed_evaluation(tmp_path):
    """The timeout governs the computation, not the caller's reaction to it.

    Callback delivery was awaited inside the same wait_for as the worker read,
    so a callback slower than eval_timeout turned a finished computation into a
    TimeoutError -- and _handle_timeout then restarted a worker that had already
    answered, destroying the namespace. The previous regression used a 30s
    timeout and a 0.5s block, so it could not see this.
    """
    settings = SageSettings(force_python_worker=True, eval_timeout=0.5)
    session = SageSession("slow-drain", settings)
    await session.ensure_started()
    release = asyncio.Event()
    delivered = asyncio.Event()

    async def slow_on_stdout(text: str) -> None:
        delivered.set()
        await release.wait()

    try:
        await session.evaluate("kept = 3", want_latex=False, capture_stdout=False)

        task = asyncio.create_task(
            session.evaluate(
                "print('line')\n7\n",
                want_latex=False,
                capture_stdout=True,
                on_stdout=slow_on_stdout,
            )
        )
        await asyncio.wait_for(delivered.wait(), timeout=5)
        # Hold the callback well past eval_timeout. The worker has already
        # answered by now, so nothing is computing.
        await asyncio.sleep(1.5)
        release.set()

        result = await asyncio.wait_for(task, timeout=10)
        assert result.result == "7", "a finished computation was reported as timed out"

        survived = await session.evaluate("kept", want_latex=False, capture_stdout=False)
        assert survived.result == "3", "the worker was restarted and lost its namespace"
    finally:
        release.set()
        await session.shutdown()


@pytest.mark.asyncio
async def test_the_timeout_handler_will_not_restart_a_worker_that_already_answered(tmp_path):
    """Defensive guard: a timeout with nothing in flight must keep the worker.

    Unreachable through evaluate() now that callback delivery sits outside the
    timeout, which is precisely why it is exercised directly.
    """
    settings = SageSettings(force_python_worker=True, eval_timeout=5.0)
    session = SageSession("no-restart", settings)
    await session.ensure_started()
    try:
        await session.evaluate("kept = 4", want_latex=False, capture_stdout=False)
        before = session._process

        session._in_flight = None
        await session._handle_timeout()

        assert session._process is before, "the worker was restarted needlessly"
        result = await session.evaluate("kept", want_latex=False, capture_stdout=False)
        assert result.result == "4"
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_a_genuine_timeout_is_raised_even_while_a_callback_is_blocked(tmp_path):
    """A timeout must reach the caller regardless of their callback.

    The drain ran unconditionally in the finally, so a blocked callback held the
    TimeoutError until it was released: the caller waited indefinitely for news
    of a computation that had already been abandoned and its worker restarted.
    On the failure paths the pump is cancelled instead of drained.
    """
    settings = SageSettings(force_python_worker=True, eval_timeout=0.2)
    session = SageSession("genuine-timeout", settings)
    await session.ensure_started()
    release = asyncio.Event()
    delivered = asyncio.Event()

    async def blocked_on_stdout(text: str) -> None:
        delivered.set()
        await release.wait()

    try:
        task = asyncio.create_task(
            session.evaluate(
                "print('tick')\nsum(range(90000000))\n",
                want_latex=False,
                capture_stdout=True,
                on_stdout=blocked_on_stdout,
            )
        )
        await asyncio.wait_for(delivered.wait(), timeout=10)

        # The callback is still held; the timeout must not wait on it. Match the
        # message: a bare TimeoutError here would be this test's own wait_for
        # firing because the evaluation hung, which is the bug, not the fix.
        with pytest.raises(TimeoutError) as excinfo:
            await asyncio.wait_for(task, timeout=8)
        assert "Sage evaluation timed out" in str(excinfo.value), (
            "the session's timeout never surfaced; it was waiting on the callback"
        )
    finally:
        release.set()
        await session.shutdown()


@pytest.mark.asyncio
async def test_cancelling_while_queued_for_the_lock_leaves_no_pump_running(tmp_path):
    """A request cancelled before it starts must not leak its consumer task.

    The pump was created before the lock was acquired, so a request cancelled
    while queued never reached the cleanup that stops it.
    """
    settings = SageSettings(force_python_worker=True, eval_timeout=30.0)
    session = SageSession("queued-cancel", settings)
    await session.ensure_started()
    created: list[asyncio.Task[None]] = []
    original = session._start_stdout_pump

    def recording_start(on_stdout):
        queue, pump = original(on_stdout)
        created.append(pump)
        return queue, pump

    session._start_stdout_pump = recording_start

    async def noop(text: str) -> None:
        return None

    try:
        holder = asyncio.create_task(
            session.evaluate("sum(range(60000000))", want_latex=False, capture_stdout=False)
        )
        await asyncio.sleep(0.2)          # holder owns the lock

        queued = asyncio.create_task(
            session.evaluate("1 + 1", want_latex=False, capture_stdout=True, on_stdout=noop)
        )
        await asyncio.sleep(0.2)          # queued behind the lock
        queued.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await queued

        await asyncio.sleep(0.1)
        leaked = [task for task in created if not task.done()]
        assert not leaked, f"{len(leaked)} stdout pump task(s) left running"
    finally:
        # CancelledError is a BaseException, so suppress(Exception) does not
        # catch it: on 3.13 it escaped the test and failed CI while 3.12 passed.
        holder.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await holder
        await session.shutdown()


@pytest.mark.asyncio
async def test_journal_replay_preserves_the_trust_a_statement_ran_under(tmp_path):
    """Specialized-tool code is trusted; caller code is not, and replay must
    remember which was which.

    The helper templates are built on sage_eval, which the ordinary policy
    forbids. The journal stored bare strings and replay always used the ordinary
    policy, so the first specialized-tool entry was rejected, replay stopped at
    that point, and the next save wrote back only the prefix -- persisted state
    that could never be restored, quietly truncated.
    """
    settings = SageSettings(
        force_python_worker=True, persist_sessions=True, persist_dir=str(tmp_path)
    )
    session = SageSession("trusted-journal", settings)
    try:
        await session.evaluate("caller = 1", want_latex=False, capture_stdout=False)
        # As a specialized tool runs it: trusted, and genuinely reading
        # sage_eval, which the ordinary policy refuses. (Binding it to len keeps
        # the statement runnable under the pure-Python worker; what matters is
        # that the untrusted policy rejects the READ of the name.)
        await session.evaluate(
            "sage_eval = len\nhelper = sage_eval('ab')",
            want_latex=False,
            capture_stdout=False,
            trusted=True,
        )
        session.save_journal()
        await session.shutdown()

        restored = SageSession("trusted-journal", settings)
        journal = SageSession.load_journal(restored.existing_journal_path())
        replayed = await restored.restore_from_journal(journal)
        assert replayed == 2, "replay stopped on the trusted entry"

        # The caller's own binding is readable again after the restore.
        caller_value = await restored.evaluate(
            "caller", want_latex=False, capture_stdout=False
        )
        assert caller_value.result == "1"

        # `helper` was bound by a TRUSTED entry -- a specialised tool's generated
        # code -- and stays invisible to caller code. Generated snippets bind
        # their own internals (_expr, _locals) and those are not the caller's to
        # read, so this is the trust split holding across a restore rather than a
        # gap in it.
        with pytest.raises(SageEvaluationError, match="not a name"):
            await restored.evaluate("helper", want_latex=False, capture_stdout=False)
        await restored.shutdown()
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_a_stalled_callback_cannot_grow_the_queue_without_limit(tmp_path):
    """Progress events are advisory; memory is not.

    The read loop deliberately gives no backpressure, so output produced faster
    than a callback consumes it queued without limit until the process died.
    """
    from sagemath_mcp.channel import _MAX_QUEUED_STDOUT_CHARS

    settings = SageSettings(force_python_worker=True, eval_timeout=30.0)
    session = SageSession("flooded", settings)
    release = asyncio.Event()

    async def stalled(text: str) -> None:
        await release.wait()

    await session.ensure_started()
    try:
        queue, pump = session._start_stdout_pump(stalled)
        line = "x" * 1000
        for _ in range(int(_MAX_QUEUED_STDOUT_CHARS / len(line)) * 3):
            session._offer_stdout_line(queue, line)

        assert session._queued_stdout_chars <= _MAX_QUEUED_STDOUT_CHARS, (
            "the queue held more than its character budget"
        )
        assert session._dropped_stdout_lines > 0, "nothing was recorded as dropped"

        # Blank lines cost no characters but still cost an entry each: the
        # character budget alone let ten thousand of them through.
        from sagemath_mcp.channel import _MAX_QUEUED_STDOUT_LINES

        for _ in range(_MAX_QUEUED_STDOUT_LINES * 10):
            session._offer_stdout_line(queue, "")
        assert queue.qsize() <= _MAX_QUEUED_STDOUT_LINES, (
            f"empty events bypassed the bound: {queue.qsize()} queued"
        )

        # And a single line larger than the whole budget cannot be stored whole.
        session._offer_stdout_line(queue, "z" * (_MAX_QUEUED_STDOUT_CHARS + 5000))
        assert session._queued_stdout_chars <= _MAX_QUEUED_STDOUT_CHARS, (
            "an oversized line was stored in full"
        )

        release.set()
        await session._stop_stdout_pump(pump)
    finally:
        release.set()
        await session.shutdown()


@pytest.mark.asyncio
async def test_a_stalled_callback_does_not_fail_a_completed_streaming_evaluation(tmp_path):
    """End to end: flood the queue, then let the evaluation finish.

    The bound has to be invisible to the result. With a maxsize'd queue the
    sentinel that ends the pump was itself refused once the queue filled, so a
    successful evaluation raised QueueFull -- the memory guard failing the very
    request it was protecting. The earlier test poked _offer_stdout_line directly
    and never drained a real evaluation, which is exactly why it missed this.
    """
    settings = SageSettings(force_python_worker=True, eval_timeout=60.0)
    session = SageSession("flood-e2e", settings)
    release = asyncio.Event()
    seen: list[str] = []

    async def stalled(text: str) -> None:
        seen.append(text)
        await release.wait()

    await session.ensure_started()
    try:
        task = asyncio.create_task(
            session.evaluate(
                "for _i in range(1500):\n    print('y' * 1000)\n7\n",
                want_latex=False,
                capture_stdout=True,
                on_stdout=stalled,
            )
        )
        await asyncio.sleep(1.0)      # let the flood build up behind the callback
        release.set()

        result = await asyncio.wait_for(task, timeout=45)
        assert result.result == "7", "a completed evaluation was lost to the queue bound"
        # The full stdout is on the result regardless of what progress dropped.
        assert result.stdout.count("y" * 1000) == 1500
    finally:
        release.set()
        await session.shutdown()


def test_a_failed_journal_write_keeps_the_previous_one(tmp_path, monkeypatch):
    """A save that fails must not destroy what was already there.

    The legacy file was unlinked first, so a write that failed afterwards left
    the session with no journal at all and a stray .tmp beside it -- the failure
    mode of a backup that deletes before it copies.
    """
    settings = SageSettings(
        force_python_worker=True, persist_sessions=True, persist_dir=str(tmp_path)
    )
    session = SageSession("plain", settings)
    legacy = tmp_path / "plain.journal.json"
    legacy.write_text(json.dumps(["x = 7"]), encoding="utf-8")
    session._code_journal = [("x = 8", False)]

    import os as os_module

    def failing_replace(*args, **kwargs):
        raise OSError("simulated replace failure")

    monkeypatch.setattr(os_module, "replace", failing_replace)
    with pytest.raises(OSError):
        session.save_journal()

    assert legacy.exists(), "the previous journal was destroyed by a failed save"
    assert json.loads(legacy.read_text()) == ["x = 7"]
    strays = list(tmp_path.rglob("*.tmp"))
    assert not strays, f"a temporary file was left behind: {strays}"


def test_a_successful_save_retires_the_legacy_file(tmp_path):
    settings = SageSettings(
        force_python_worker=True, persist_sessions=True, persist_dir=str(tmp_path)
    )
    session = SageSession("plain", settings)
    legacy = tmp_path / "plain.journal.json"
    legacy.write_text(json.dumps(["x = 7"]), encoding="utf-8")
    session._code_journal = [("x = 8", False)]

    session.save_journal()

    assert session._persist_path().exists()
    assert not legacy.exists(), "the superseded journal should be retired on success"


@pytest.mark.asyncio
async def test_timeout_message_coaches_the_retry(python_settings):
    """The timeout error must say what happened to the state and what to do.

    Clients here are models that retry on what they are told. A bare "timed
    out" invites resending the same call, which times out again and discards
    a fresh namespace each round; the message names the per-call `timeout`,
    the streaming tool, and the interrupt-keeps-variables distinction instead.
    """
    session = SageSession("coaching-timeout", python_settings)
    try:
        with pytest.raises(TimeoutError) as excinfo:
            await session.evaluate(
                "sum(range(80000000))",
                want_latex=False,
                capture_stdout=False,
                timeout_seconds=0.3,
            )
        message = str(excinfo.value)
        assert "variables were discarded" in message
        assert "`timeout`" in message
        assert "evaluate_sage_streaming" in message
        assert "interrupt_sage_session" in message
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_worker_leads_its_own_process_group(python_settings):
    """The worker's pid must be its process group id.

    Sage forks helpers of its own (the pexpect interfaces fork GAP and
    friends); a kill that reaches only the worker leaves those orphaned and
    computing. start_new_session makes the worker a group leader so the
    group kill in _kill_worker_group can reap the lot. POSIX only.
    """
    import os

    session = SageSession("pgid-session", python_settings)
    try:
        await session.evaluate("1 + 1", want_latex=False, capture_stdout=False)
        assert session._process is not None
        pid = session._process.pid
        assert os.getpgid(pid) == pid
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_terminate_kills_the_worker_process_group(monkeypatch, python_settings):
    """Termination must target the group, not just the worker pid."""
    import os
    import signal as signal_module

    killed: list[tuple[int, int]] = []
    real_killpg = os.killpg

    def recording_killpg(pgid: int, sig: int) -> None:
        killed.append((pgid, sig))
        real_killpg(pgid, sig)

    session = SageSession("group-kill-session", python_settings)
    try:
        await session.evaluate("1 + 1", want_latex=False, capture_stdout=False)
        assert session._process is not None
        pid = session._process.pid
        monkeypatch.setattr(os, "killpg", recording_killpg)
        await session._terminate_worker()
    finally:
        await session.shutdown()

    assert (pid, signal_module.SIGKILL) in killed


@pytest.mark.asyncio
async def test_reset_clears_the_persisted_journal_too(tmp_path):
    """`reset_sage_session` is annotated destructive and documented as clearing
    state. With persistence on it did not.

    Found by a security review on 2026-09-19 and reproduced: `reset()` cleared
    `_code_journal` in memory but left the file on disk, and `get()` replays
    from disk whenever the in-memory journal is empty. So the next worker-backed
    call -- and every tool call goes through `get()` -- replayed the statements
    the caller had just asked to discard, including any flagged trusted, with no
    signal that it had happened.

    Someone who resets specifically to drop sensitive intermediates got them
    back one call later. That is the failure this pins.
    """
    settings = SageSettings(
        force_python_worker=True, persist_sessions=True, persist_dir=str(tmp_path)
    )
    manager = SageSessionManager(settings)
    try:
        session = await manager.get("resetter")
        await session.evaluate("secret = 4242", want_latex=False, capture_stdout=False)
        session.save_journal()
        assert session.existing_journal_path() is not None, "nothing was persisted"

        await session.reset()

        assert session.existing_journal_path() is None, (
            "reset left the persisted journal on disk; the next get() replays it"
        )
        replayed = await manager.get("resetter")
        with pytest.raises(SageEvaluationError):
            await replayed.evaluate("secret", want_latex=False, capture_stdout=False)
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_reset_reports_failure_if_the_journal_cannot_be_deleted(tmp_path, monkeypatch):
    """A reset that cannot clear persisted state must not report success.

    The item 84 fix deleted the journal under `contextlib.suppress(OSError)`,
    so a read-only mount or a permissions problem left the file in place while
    `reset_sage_session` still reported success -- and the next call replayed
    it, which is the exact failure item 84 was fixing. Silence is the wrong
    answer here: the caller asked to discard state and is entitled to know it
    did not happen (REVIEW_ACTIONS 87).
    """
    settings = SageSettings(
        force_python_worker=True, persist_sessions=True, persist_dir=str(tmp_path)
    )
    session = SageSession("stubborn", settings)
    try:
        await session.evaluate("secret = 4242", want_latex=False, capture_stdout=False)
        session.save_journal()
        assert session.existing_journal_path() is not None

        def refuse(*args, **kwargs):
            raise PermissionError("read-only filesystem")

        monkeypatch.setattr(Path, "unlink", refuse)
        with pytest.raises(SageProcessError, match="journal"):
            await session.reset()
    finally:
        monkeypatch.undo()
        await session.shutdown()


def _persisting(tmp_path, **overrides) -> SageSettings:
    return SageSettings(
        force_python_worker=True, idle_ttl=0.0, persist_sessions=True,
        persist_dir=str(tmp_path), **overrides,
    )


async def _value_of(session: SageSession, name: str) -> str | None:
    """The name's value in the session, or None if the session has no such name."""
    try:
        result = await session.evaluate(name, want_latex=False, capture_stdout=False)
    except SageEvaluationError:
        return None
    return result.result


@pytest.mark.asyncio
async def test_a_cancel_is_not_undone_by_journal_replay(tmp_path):
    """Cancelling discards the variables, and they must stay discarded.

    `cancel()` restarted the worker but kept the code journal, so the statements
    it had just discarded came back as soon as the journal was replayed: the
    session went idle, culling saved the journal, and the next call restored
    `secret` into a namespace the caller had been told was empty. Item 84 fixed
    the same thing for `reset()` and left this path alone.

    Post-cancel work must survive, and a journal already on disk -- this session
    was saved before -- must not be restored by the next `get()` either: that
    replays from disk whenever the in-memory journal is empty, so clearing only
    the memory would bring `secret` back one call later instead.
    """
    manager = SageSessionManager(_persisting(tmp_path))
    try:
        session = await manager.get("canceller")
        await session.evaluate("secret = 4242", want_latex=False, capture_stdout=False)
        session.save_journal()

        await manager.cancel("canceller")
        live = await manager.get("canceller")
        assert await _value_of(live, "secret") is None
        await live.evaluate("kept = 1", want_latex=False, capture_stdout=False)

        await manager.cull_idle()               # saves the journal, then stops
        restored = await manager.get("canceller")
        assert await _value_of(restored, "kept") == "1"
        assert await _value_of(restored, "secret") is None, (
            "the journal replay brought back a variable the cancel discarded"
        )
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_a_timeout_is_not_undone_by_journal_replay(tmp_path):
    """The timeout message says the variables were discarded; replay must agree."""
    manager = SageSessionManager(_persisting(tmp_path, eval_timeout=1.0))
    try:
        session = await manager.get("slow")
        await session.evaluate("secret = 4242", want_latex=False, capture_stdout=False)
        with pytest.raises(TimeoutError, match="discarded"):
            await session.evaluate(_LONG_LOOP, want_latex=False, capture_stdout=False)
        await session.evaluate("kept = 1", want_latex=False, capture_stdout=False)

        await manager.cull_idle()
        restored = await manager.get("slow")
        assert await _value_of(restored, "kept") == "1"
        assert await _value_of(restored, "secret") is None, (
            "the journal replay brought back a variable the timeout discarded"
        )
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_a_cancel_reports_failure_if_the_journal_cannot_be_deleted(
    tmp_path, monkeypatch
):
    """As for reset (REVIEW_ACTIONS 87): a journal that survives must not be silent."""
    session = SageSession("stubborn-cancel", _persisting(tmp_path))
    try:
        await session.evaluate("secret = 4242", want_latex=False, capture_stdout=False)
        session.save_journal()

        def refuse(*args, **kwargs):
            raise PermissionError("read-only filesystem")

        monkeypatch.setattr(Path, "unlink", refuse)
        with pytest.raises(SageProcessError, match="journal"):
            await session.cancel()
    finally:
        monkeypatch.undo()
        await session.shutdown()


async def _crash_a_running_computation(session: SageSession) -> SageProcessError:
    """Kill the worker mid-computation, as the OOM killer would; return the call's error."""
    task = await _start_long_loop(session)
    assert session._process is not None
    session._process.kill()
    with pytest.raises(SageProcessError) as excinfo:
        await asyncio.wait_for(task, timeout=5)
    return excinfo.value


def _exists(path: str) -> bool:
    return os.path.exists(path)


def _is_directory(*parts: str) -> bool:
    return os.path.isdir(os.path.join(*parts))


@pytest.mark.asyncio
async def test_each_worker_has_a_directory_the_server_removes(python_settings):
    """Review of item 128: a worker's home and temporary files live in a
    directory the server made for it, removed however the worker went: a
    SIGKILL after a timeout or a cancel leaves the worker no chance to."""
    session = SageSession("own-directory", python_settings)
    try:
        await session.evaluate("1 + 1", want_latex=False, capture_stdout=False)
        first = session._worker_directory
        assert first is not None and _is_directory(first, "home")
        assert _is_directory(first, "tmp")
        await session.cancel()  # killed and replaced
        second = session._worker_directory
        assert not _exists(first) and second is not None and _is_directory(second)
        await _crash_a_running_computation(session)  # reaped after a crash
        assert not _exists(second) and session._worker_directory is None
        await session.evaluate("2 + 2", want_latex=False, capture_stdout=False)
        third = session._worker_directory
        assert third is not None and _is_directory(third)
    finally:
        await session.shutdown()
    assert not _exists(third) and session._worker_directory is None
    await session.shutdown()  # nothing left to remove


@pytest.mark.asyncio
async def test_the_server_removes_its_running_workers_directories_when_it_exits(
    python_settings,
):
    """A session nobody shut down still has a running worker when the server
    exits; its directory goes with the server (an `atexit` hook)."""
    from sagemath_mcp import session as session_module

    session = SageSession("left-running", python_settings)
    try:
        await session.evaluate("1 + 1", want_latex=False, capture_stdout=False)
        directory = session._worker_directory
        assert directory in session_module._LIVE_WORKER_DIRECTORIES
        session_module._remove_live_worker_directories()
        assert not _exists(directory) and not session_module._LIVE_WORKER_DIRECTORIES
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_a_failed_spawn_leaves_no_directory(monkeypatch, tmp_path):
    from sagemath_mcp import session as session_module

    monkeypatch.setattr(session_module.tempfile, "tempdir", str(tmp_path))
    sage = tmp_path / "sage"
    sage.write_bytes(_CONDA_FORGE_SAGE)
    env = await _launch_env(monkeypatch, str(sage))
    assert env["SAGEMATH_MCP_WORKER_DIR"].startswith(str(tmp_path))
    assert not _exists(env["SAGEMATH_MCP_WORKER_DIR"])


@pytest.mark.asyncio
async def test_a_crash_says_the_variables_are_gone(python_settings):
    """The call a crash ends is told what it cost, as a timeout's and a cancel's are.

    "Sage worker terminated unexpectedly." said nothing about the namespace, so
    the model learned it was empty only from the next refusal -- "'secret' is
    not a name this server offers" -- which reads as a typo.
    """
    session = SageSession("crasher", python_settings)
    try:
        await session.evaluate("secret = 4242", want_latex=False, capture_stdout=False)
        message = str(await _crash_a_running_computation(session))
        assert "terminated unexpectedly" in message
        assert "discarded" in message
        assert await _value_of(session, "secret") is None
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_a_crash_is_not_undone_by_journal_replay(tmp_path):
    """A crash loses the namespace; the journal must not bring it back later.

    The worker died, the next call started a fresh one, and the journal kept
    every statement the dead worker had run. Culling saved it and the next call
    replayed it, restoring `secret` -- along with `list_sage_sessions` counting
    statements no live namespace held. Item 103 fixed the same for a cancel and
    a timeout; a crash restarted the worker by another road.
    """
    manager = SageSessionManager(_persisting(tmp_path))
    try:
        session = await manager.get("crasher")
        await session.evaluate("secret = 4242", want_latex=False, capture_stdout=False)
        session.save_journal()

        await _crash_a_running_computation(session)
        live = await manager.get("crasher")
        assert await _value_of(live, "secret") is None
        await live.evaluate("kept = 1", want_latex=False, capture_stdout=False)
        [listed] = await manager.list_for_scope("crasher")
        assert listed["statements"] == 1

        await manager.cull_idle()
        restored = await manager.get("crasher")
        assert await _value_of(restored, "kept") == "1"
        assert await _value_of(restored, "secret") is None, (
            "the journal replay brought back a variable the crash discarded"
        )
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_a_worker_that_died_between_calls_takes_its_journal_with_it(tmp_path):
    """No call was running to report it, so the restart is where it is noticed.

    The OOM killer picks the biggest process, which need not be the one
    allocating: an idle worker holding a large namespace is killed for another
    session's computation, and its next call quietly started a fresh worker.
    """
    manager = SageSessionManager(_persisting(tmp_path))
    try:
        session = await manager.get("victim")
        await session.evaluate("secret = 4242", want_latex=False, capture_stdout=False)
        session.save_journal()
        assert session._process is not None
        session._process.kill()
        await session._process.wait()

        live = await manager.get("victim")
        assert await _value_of(live, "secret") is None
        await live.evaluate("kept = 1", want_latex=False, capture_stdout=False)

        await manager.cull_idle()
        restored = await manager.get("victim")
        assert await _value_of(restored, "kept") == "1"
        assert await _value_of(restored, "secret") is None
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_a_crash_during_reset_forgets_the_journal(monkeypatch, tmp_path):
    """The reset fails, but the namespace it was asked to discard is gone anyway."""
    session = SageSession("reset-crash", _persisting(tmp_path))
    session._code_journal.append(("secret = 4242", False))
    session.save_journal()
    fake_process = _FakeProcess()
    fake_process.stdout = _FakeReader()     # EOF: the worker died

    async def fake_ensure_started():
        session._process = fake_process

    monkeypatch.setattr(session, "ensure_started", fake_ensure_started)

    with pytest.raises(SageProcessError, match="terminated during reset"):
        await session.reset()
    assert session._code_journal == []
    assert session.existing_journal_path() is None


@pytest.mark.asyncio
async def test_stopping_a_running_session_keeps_the_journal_it_saved(tmp_path):
    """A worker we stopped did not crash: its saved journal is the workspace's.

    `stop()` saves the journal and then shuts the worker down, killing it when
    a computation outlasts the grace period. Read as a crash, that kill would
    delete the journal just saved -- and so would a call still holding the
    stopped session, when it starts the worker again.
    """
    manager = SageSessionManager(_persisting(tmp_path, shutdown_grace=0.2))
    try:
        session = await manager.get("stopper")
        await session.evaluate("secret = 4242", want_latex=False, capture_stdout=False)
        running = await _start_long_loop(session)

        assert await manager.stop("stopper", "default")
        with pytest.raises(SageProcessError, match="shut down while this computation"):
            await asyncio.wait_for(running, timeout=5)
        with pytest.raises(SageProcessError, match="shut down"):
            await session.ensure_started()      # a late call on the stopped session

        restored = await manager.get("stopper")
        assert await _value_of(restored, "secret") == "4242"
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_shutdown_blocks_pending_start(python_settings):
    session = SageSession("pending-start", python_settings)
    await session._startup_lock.acquire()
    start = asyncio.create_task(session.ensure_started())
    await asyncio.sleep(0)
    stop = asyncio.create_task(session.shutdown())
    await asyncio.sleep(0)
    session._startup_lock.release()
    with pytest.raises(SageProcessError, match="shut down"):
        await start
    await stop
    assert not session.is_alive()


@pytest.mark.asyncio
async def test_shutdown_during_restart_does_not_launch_worker(python_settings, monkeypatch):
    session = SageSession("pending-restart", python_settings)
    entered, release = asyncio.Event(), asyncio.Event()

    async def delayed_terminate():
        entered.set()
        await release.wait()

    monkeypatch.setattr(session, "_terminate_worker", delayed_terminate)
    restart = asyncio.create_task(session._restart_worker("cancelled"))
    await entered.wait()
    stop = asyncio.create_task(session.shutdown())
    await asyncio.sleep(0)
    release.set()
    await restart
    await stop
    assert not session.is_alive()


@pytest.mark.asyncio
async def test_a_shutdown_that_kills_the_worker_waits_for_it_to_exit():
    """A worker killed for outlasting the grace period is dead when shutdown returns.

    `shutdown()` sent SIGKILL and returned without waiting, so asyncio had not
    collected the exit yet and the session still read as alive. A late call on
    the stopped session then skipped starting a worker and wrote to the dead
    one: "Connection lost". It made
    test_stopping_a_running_session_keeps_the_journal_it_saved fail now and then.
    """
    session = SageSession(
        "killed-on-shutdown",
        SageSettings(force_python_worker=True, shutdown_grace=0.2, eval_timeout=60.0),
    )
    running = await _start_long_loop(session)
    await session.shutdown()
    assert session._process is not None
    assert session._process.returncode is not None
    assert not session.is_alive()
    with pytest.raises(SageProcessError):
        await asyncio.wait_for(running, timeout=5)


@pytest.mark.asyncio
@pytest.mark.parametrize("returncode", [None, -9])
async def test_the_call_a_crash_ends_waits_for_the_worker_to_exit(
    monkeypatch, python_settings, returncode
):
    """The next call must find the dead worker dead, and start a fresh one.

    The worker's stdout reaches EOF before asyncio collects its exit status.
    Until it does, `ensure_started` takes the worker for alive, and against
    real Sage the call after a crash wrote to its stdin and failed with
    "Connection lost". Its process group is killed only while it is unreaped:
    once collected, its pid may belong to someone else. And only the group:
    Popen.kill() polls first, collecting the exit status asyncio waits for.
    """
    from sagemath_mcp import session as session_module

    session = SageSession("reaped", python_settings)
    fake_process = _FakeProcess()
    fake_process.returncode = returncode
    groups_killed: list[int] = []

    async def fake_ensure_started():
        session._process = fake_process

    monkeypatch.setattr(session, "ensure_started", fake_ensure_started)
    monkeypatch.setattr(
        session_module.os, "killpg", lambda pid, sig: groups_killed.append(pid)
    )

    with pytest.raises(SageProcessError, match="discarded"):
        await session.evaluate("1 + 1", want_latex=False, capture_stdout=False)
    assert fake_process.returncode is not None
    assert groups_killed == ([fake_process.pid] if returncode is None else [])
    assert not fake_process.killed


@pytest.mark.asyncio
async def test_culling_spares_a_session_that_is_computing():
    """Idle means no computation running, not a long time since the last answer.

    `should_cull` compared the idle TTL with `last_used_at`, which moves when a
    call finishes. The per-call `timeout` has no ceiling, so a computation given
    more than SAGEMATH_MCP_IDLE_TTL (900 s by default) was culled while it ran:
    shut down, killed after the grace period, its variables discarded. Once it
    ends, the session is idle again and culling takes it as before.
    """
    settings = SageSettings(force_python_worker=True, idle_ttl=0.0, eval_timeout=60.0)
    manager = SageSessionManager(settings)
    try:
        session = await manager.get("busy")
        await session.evaluate("kept = 1", want_latex=False, capture_stdout=False)
        running = await _start_long_loop(session)

        await manager.cull_idle()
        assert [entry["session_id"] for entry in manager.snapshot()] == ["busy"], (
            "the culler shut down a session mid-computation"
        )
        assert session.is_alive()

        assert await session.interrupt()
        with pytest.raises(SageEvaluationError):
            await asyncio.wait_for(running, timeout=5)
        assert await _value_of(session, "kept") == "1"

        await manager.cull_idle()
        assert manager.snapshot() == []
    finally:
        await manager.shutdown()


async def _refusal_of(session: SageSession, code: str) -> SageEvaluationError:
    """The error a caller snippet fails with."""
    with pytest.raises(SageEvaluationError) as excinfo:
        await session.evaluate(code, want_latex=False, capture_stdout=False)
    return excinfo.value


@pytest.mark.asyncio
async def test_reading_a_variable_a_cancel_lost_names_it_and_the_cancel(python_settings):
    """A read of a lost variable is refused with the name and what discarded it.

    It was not refused at all when the name had a fresh meaning. On real Sage a
    lost `w = 7` came back as the symbol `w`, so `w + 1` answered `w + 1`, and a
    lost `e = 5` as Euler's number, so `e * 2` answered `2*e`. A name with no
    fresh meaning got the generic "not a name this server offers".
    """
    session = SageSession("lost-to-cancel", python_settings)
    try:
        await session.evaluate("total = 5", want_latex=False, capture_stdout=False)
        await session.cancel()
        error = await _refusal_of(session, "total + 1")
        assert error.error_type == "NameError"
        assert str(error) == (
            "'total' held a value earlier in this session, but the session lost "
            "its variables when cancel_sage_session restarted the worker. Assign "
            "it again before using it."
        )
        # Assigning it again makes it the caller's, in the same snippet or later.
        assert await _value_of(session, "total = 6; total + 1") == "7"
        assert await _value_of(session, "total") == "6"
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_reading_a_variable_a_timeout_lost_says_it_was_the_timeout(python_settings):
    session = SageSession("lost-to-timeout", python_settings)
    try:
        await session.evaluate("total = 5", want_latex=False, capture_stdout=False)
        with pytest.raises(TimeoutError):
            await session.evaluate(
                _LONG_LOOP, want_latex=False, capture_stdout=False, timeout_seconds=0.3
            )
        assert "when a timeout restarted the worker" in str(
            await _refusal_of(session, "total + 1")
        )
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_reading_a_variable_a_crash_lost_says_it_was_a_crash(python_settings):
    session = SageSession("lost-to-crash", python_settings)
    try:
        await session.evaluate("total = 5", want_latex=False, capture_stdout=False)
        await _crash_a_running_computation(session)
        assert "when the worker crashed or was killed" in str(
            await _refusal_of(session, "total + 1")
        )
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_a_failed_call_that_bound_a_name_still_reports_it(python_settings):
    """`a = 1; 1/0` fails, but `a` holds 1 afterwards, so losing it is a loss."""
    session = SageSession("failed-binder", python_settings)
    try:
        await _refusal_of(session, "partial = 1\n1/0")
        await session.cancel()
        assert "'partial' held a value" in str(await _refusal_of(session, "partial"))
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_a_reset_is_a_fresh_start_with_nothing_remembered(python_settings):
    """A reset is asked for: reading a name afterwards gets no lost-variable story,
    and neither does a name an earlier cancel had lost."""
    session = SageSession("reset-forgets", python_settings)
    try:
        await session.evaluate("early = 1", want_latex=False, capture_stdout=False)
        await session.cancel()
        await session.evaluate("late = 2", want_latex=False, capture_stdout=False)
        await session.reset()
        for name in ("early", "late"):
            error = await _refusal_of(session, f"{name} + 1")
            assert error.error_type == "SecurityViolation"
            assert "held a value earlier" not in str(error)
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_generated_code_is_not_held_to_the_callers_lost_names(python_settings):
    """The record guards what the caller reads. A tool's own snippet binds and
    reads its own names, and is not sent the record at all."""
    session = SageSession("trusted-after-loss", python_settings)
    try:
        await session.evaluate("total = 5", want_latex=False, capture_stdout=False)
        await session.cancel()
        result = await session.evaluate(
            "total = 40\ntotal + 2", want_latex=False, capture_stdout=False, trusted=True
        )
        assert result.result == "42"
        assert session._lost == {"total": "cancel_sage_session restarted the worker"}
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_reading_a_variable_idle_culling_lost_says_it_was_idle():
    """Culling drops the session object, so the manager keeps the record for the
    session that next opens the workspace. With persistence off -- the default --
    this is how most sessions lose their variables."""
    manager = SageSessionManager(SageSettings(force_python_worker=True, idle_ttl=0.0))
    try:
        session = await manager.get("idle")
        await session.evaluate("total = 5", want_latex=False, capture_stdout=False)
        await manager.cull_idle()
        assert manager.snapshot() == []

        fresh = await manager.get("idle")
        assert fresh is not session
        assert "when it went unused for longer than the idle limit" in str(
            await _refusal_of(fresh, "total + 1")
        )
        assert "idle" not in manager._lost_variables       # handed over once
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_a_variable_the_journal_restores_after_culling_is_not_lost(tmp_path):
    """With persistence on, culling saves the journal and the next session
    replays it: the variable is back, and the record must not refuse it."""
    manager = SageSessionManager(SageSettings(
        force_python_worker=True, idle_ttl=0.0,
        persist_sessions=True, persist_dir=str(tmp_path),
    ))
    try:
        session = await manager.get("persisted")
        await session.evaluate("total = 5", want_latex=False, capture_stdout=False)
        await manager.cull_idle()
        fresh = await manager.get("persisted")
        assert await _value_of(fresh, "total + 1") == "6"
        assert fresh._lost == {}
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_stopping_a_culled_workspace_forgets_what_it_lost():
    manager = SageSessionManager(SageSettings(force_python_worker=True, idle_ttl=0.0))
    key = manager.key_for("client", "work")
    try:
        session = await manager.get(key)
        await session.evaluate("total = 5", want_latex=False, capture_stdout=False)
        await manager.cull_idle()
        assert key in manager._lost_variables
        assert await manager.stop("client", "work") is False
        assert key not in manager._lost_variables
    finally:
        await manager.shutdown()


def test_the_manager_keeps_a_bounded_number_of_lost_records(monkeypatch):
    from sagemath_mcp import manager as manager_module

    monkeypatch.setattr(manager_module, "_LOST_RECORDS_KEPT", 2)
    manager = SageSessionManager(SageSettings(force_python_worker=True))
    manager._keep_lost_record("a", {"n": "why"})
    manager._keep_lost_record("b", {"n": "why"})
    manager._keep_lost_record("a", {"m": "why"})    # refreshed, now the newest
    manager._keep_lost_record("c", {"n": "why"})    # evicts the oldest: b
    assert manager._lost_variables == {"a": {"m": "why"}, "c": {"n": "why"}}


def test_a_session_keeps_the_record_its_predecessor_left():
    session = SageSession("heir", SageSettings(force_python_worker=True))
    session._names = frozenset({"restored"})
    session._lost = {"earlier": "a timeout restarted the worker"}
    session.inherit_lost_variables({
        "restored": "idle",                 # the replay bound it again
        "earlier": "idle",                  # the first record of it stands
        "gone": "idle",
    })
    assert session._lost == {"earlier": "a timeout restarted the worker", "gone": "idle"}
    assert session.variables_lost_to("stopped") == {
        "earlier": "a timeout restarted the worker", "gone": "idle", "restored": "stopped",
    }


@pytest.mark.asyncio
async def test_completed_streaming_request_releases_a_stalled_callback(monkeypatch):
    from sagemath_mcp import channel

    monkeypatch.setattr(channel, "_STDOUT_DRAIN_TIMEOUT_SECONDS", 0.1)
    session = SageSession("bounded-drain", SageSettings(force_python_worker=True))
    delivered = asyncio.Event()
    never = asyncio.Event()

    async def stalled(line):
        delivered.set()
        await never.wait()

    try:
        await session.evaluate("saved = 9", want_latex=False, capture_stdout=False)
        task = asyncio.create_task(session.evaluate(
            "print('hello')\n42", want_latex=False, capture_stdout=True, on_stdout=stalled
        ))
        await asyncio.wait_for(delivered.wait(), 5)
        result = await asyncio.wait_for(task, 3)
        assert result.result == "42"
        assert "hello" in result.stdout
        saved = await session.evaluate("saved", want_latex=False, capture_stdout=False)
        assert saved.result == "9"
    finally:
        never.set()
        await session.shutdown()


@pytest.mark.asyncio
async def test_worker_does_not_inherit_server_bearer_token(monkeypatch):
    captured = {}
    spawn = asyncio.create_subprocess_exec

    async def record_spawn(*args, **kwargs):
        captured.update(kwargs["env"])
        return await spawn(*args, **kwargs)

    monkeypatch.setenv("SAGEMATH_MCP_HTTP_AUTH_TOKEN", "test-secret-only")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", record_spawn)
    session = SageSession("environment-test", SageSettings(force_python_worker=True))
    try:
        await session.ensure_started()
        assert "SAGEMATH_MCP_HTTP_AUTH_TOKEN" not in captured
        assert (await session.evaluate("2+2", want_latex=False, capture_stdout=False)).result == "4"
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_the_worker_inherits_only_what_sage_needs(monkeypatch):
    """The server's environment stays with the server (REVIEW_ACTIONS 112).

    The worker used to get a copy of everything, minus one token: an API key or
    cloud credential in the shell that started the client sat in the process
    that runs caller code, one escape away -- and a PARI object read it through
    an environment expansion. It now gets the variables that run Python and
    Sage, and nothing else.
    """
    kept = {
        "PATH": "/usr/bin:/bin", "HOME": "/home/sage", "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8", "TZ": "UTC", "TMPDIR": "/tmp/w",
        "SAGE_ROOT": "/opt/sage", "SAGE_NUM_THREADS": "2", "DOT_SAGE": "/tmp/.sage",
        "MAXIMA_FAS": "/opt/maxima.fas", "GRAPHS_DATA_DIR": "/opt/graphs",
        "LD_LIBRARY_PATH": "/opt/lib", "VIRTUAL_ENV": "/opt/venv",
        "CONDA_PREFIX": "/opt/conda", "MPLCONFIGDIR": "/tmp/mpl",
        "OMP_NUM_THREADS": "1", "SAGEMATH_MCP_SECURITY_MAX_SOURCE": "5000",
        "SAGEMATH_MCP_STARTUP": "from sage.all import *",
    }
    dropped = {
        "SAGEMATH_TEST_WORKER_MARKER": "x", "OPENAI_API_KEY": "sk-test",
        "AWS_SECRET_ACCESS_KEY": "secret", "GITHUB_TOKEN": "ghp", "HTTPS_PROXY": "p",
        "SAGEMATH_MCP_HTTP_AUTH_TOKEN": "t", "SAGEMATH_MCP_PERSIST_DIR": "/data",
        "SHELL": "/bin/bash", "PWD": "/somewhere",
    }
    for name, value in {**kept, **dropped}.items():
        monkeypatch.setenv(name, value)

    env = await _launch_env(monkeypatch, "/opt/sage/bin/sage")

    for name, value in kept.items():
        if name == "PATH":
            assert env[name].endswith(value)
        else:
            assert env.get(name) == value, name
    for name in dropped:
        assert name not in env, name


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
async def test_large_worker_output_is_bounded_and_session_remains_usable(stream):
    from sagemath_mcp.errors import SageEvaluationError

    session = SageSession("large-output", SageSettings(force_python_worker=True))
    progress = []

    async def on_stdout(line):
        progress.append(line)

    try:
        output = await session.evaluate(
            "print('x'*9000000)", want_latex=False, capture_stdout=True,
            on_stdout=on_stdout if stream else None,
        )
        assert bool(progress) is stream
        assert len(output.stdout) < 3 * 1024 * 1024
        assert "[output truncated]" in output.stdout
        with pytest.raises(SageEvaluationError, match="response limit"):
            await session.evaluate("saved = 7\n'x'*7000000", want_latex=False, capture_stdout=True)
        result = await session.evaluate("saved + 1", want_latex=False, capture_stdout=False)
        assert result.result == "8"
    finally:
        await session.shutdown()
