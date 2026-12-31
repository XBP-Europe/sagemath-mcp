import asyncio
import contextlib
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest
from fastmcp import Client

from sagemath_mcp import app, runtime, server
from sagemath_mcp.tools import core as core_tools

from .conftest import FakeContext


@pytest.mark.asyncio
async def test_cull_loop_runs_until_cancelled(monkeypatch):
    calls: list[int] = []

    async def fake_cull_idle():
        calls.append(1)

    monkeypatch.setattr(runtime.SESSION_MANAGER, "cull_idle", fake_cull_idle)

    task = asyncio.create_task(app._cull_loop(interval=0.01))
    await asyncio.sleep(0.03)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task

    assert calls


@pytest.mark.asyncio
async def test_lifespan_starts_and_stops(monkeypatch):
    started: list[float] = []

    async def fake_cull_loop(interval: float = 60.0) -> None:
        started.append(interval)

    monkeypatch.setattr(app, "_cull_loop", fake_cull_loop)

    async with app._lifespan(server.mcp):
        await asyncio.sleep(0)

    assert started == [60.0]


@pytest.mark.asyncio
async def test_lifespan_cancels_running_cull_loop(monkeypatch):
    events: list[str] = []
    stop = asyncio.Event()

    async def fake_cull_loop(interval: float = 60.0) -> None:
        try:
            await stop.wait()
        except asyncio.CancelledError:
            events.append("cancelled")
            raise

    monkeypatch.setattr(app, "_cull_loop", fake_cull_loop)

    async with app._lifespan(server.mcp):
        await asyncio.sleep(0)

    assert events == ["cancelled"]


@pytest.mark.asyncio
async def test_progress_heartbeat_emits(monkeypatch):
    ctx = FakeContext("heartbeat")
    task = asyncio.create_task(core_tools._progress_heartbeat(ctx, interval=0.01))
    await asyncio.sleep(0.03)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task

    assert ctx.progress_events


# ---------------------------------------------------------------------------
# Health check endpoint
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_health_check():
    """Verify the health_check function returns status ok."""
    # We can call the handler directly with a mock request
    response = await server.health_check(None)
    assert response.status_code == 200
    body = json.loads(response.body)
    assert body["status"] == "ok"
    assert body["version"] == server.__version__
    assert "active_sessions" in body


def test_register_health_route_is_idempotent():
    """Registering twice must not fail or duplicate the route.

    This test used to build a FakeApp with a `.routes` list and assert a Route
    was inserted into it. That mock did not resemble FastMCP 3.x, where
    `http_app` is a bound method -- so the test passed against an
    implementation that registered nothing at all. The real assertion is in
    test_the_health_route_reaches_the_built_http_app: ask the app FastMCP
    actually builds.
    """
    from sagemath_mcp.app import mcp

    server._register_health_route()
    server._register_health_route()
    health = [r for r in mcp.http_app().routes if getattr(r, "path", None) == "/health"]
    assert len(health) == 1, f"expected one /health route, found {len(health)}"


@pytest.mark.asyncio
async def test_lifespan_without_cull_task(monkeypatch):
    """Cover branch 102->106: _CULL_TASK is None when lifespan exits."""
    monkeypatch.setattr(app, "_CULL_TASK", None)
    async with app._lifespan(server.mcp):
        # Force _CULL_TASK to None to test the branch
        monkeypatch.setattr(app, "_CULL_TASK", None)


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _wait_until_ready(port: int, process: subprocess.Popen, log: Path) -> None:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        assert process.poll() is None, f"the server exited early:\n{log.read_text()}"
        with contextlib.suppress(OSError):
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/ready", timeout=2) as reply:
                if reply.status == 200:
                    return
        time.sleep(0.1)
    pytest.fail(f"the server was not ready within 60 s:\n{log.read_text()}")


async def _bind_a_variable_in_a_new_workspace(port: int, name: str) -> None:
    async with Client(f"http://127.0.0.1:{port}/mcp") as client:
        started = await client.call_tool("start_sage_session", {"name": name})
        token = started.structured_content["workspace_token"]
        bound = await client.call_tool("evaluate_sage", {"code": "a = 5", "session": token})
        assert not bound.is_error, bound.content


def test_stopping_the_http_server_saves_every_workspace_journal(tmp_path):
    """A SIGTERM to an HTTP server runs the lifespan's shutdown, which saves journals.

    fastmcp 4.2.11 and older ended the process on SIGTERM without running the
    lifespan's cleanup, so with persistence on, a `docker stop` or a pod restart
    saved no workspace's journal (found 2026-12-31; fastmcp 4.2.12 runs it).
    The lifespan tests above call `_lifespan` themselves and cannot see that;
    this one stops the real server the way a supervisor does.
    """
    port = _free_port()
    log = tmp_path / "server.log"
    journals = tmp_path / "journals"
    env = {
        **os.environ,
        "SAGEMATH_MCP_FORCE_PYTHON_WORKER": "1",
        "SAGEMATH_MCP_PERSIST_SESSIONS": "1",
        "SAGEMATH_MCP_PERSIST_DIR": str(journals),
    }
    command = [
        sys.executable, "-c", "from sagemath_mcp.server import main; main()",
        "--transport", "streamable-http", "--host", "127.0.0.1", "--port", str(port),
    ]
    with log.open("wb") as output:
        process = subprocess.Popen(command, env=env, stdout=output, stderr=subprocess.STDOUT)
    try:
        _wait_until_ready(port, process, log)
        asyncio.run(_bind_a_variable_in_a_new_workspace(port, "kept"))
        process.send_signal(signal.SIGTERM)
        process.wait(30)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()

    saved = [json.loads(path.read_text()) for path in journals.rglob("*__kept-*.journal.json")]
    assert saved == [[{"code": "a = 5", "trusted": False}]], log.read_text()


def test_the_health_route_reaches_the_built_http_app() -> None:
    """The probe target has to exist on the app FastMCP actually serves.

    The previous implementation looked for a Starlette app on the FastMCP
    object and inserted a Route. Under FastMCP 3.x `http_app` is a bound method
    that builds the app, so the guard never matched and nothing was registered
    -- inside a bare `except: pass`, so it failed in total silence while the
    README advertised the endpoint and the Helm chart probed it.
    """
    from sagemath_mcp.app import mcp

    server._register_health_route()
    paths = {getattr(route, "path", None) for route in mcp.http_app().routes}
    assert "/health" in paths, f"/health missing; app serves {sorted(p for p in paths if p)}"
    assert "/ready" in paths, f"/ready missing; app serves {sorted(p for p in paths if p)}"


@pytest.mark.asyncio
async def test_the_health_endpoint_answers_with_the_server_state() -> None:
    from sagemath_mcp import __version__

    response = await server.health_check(object())
    payload = json.loads(bytes(response.body).decode("utf-8"))
    assert payload["status"] == "ok"
    assert payload["version"] == __version__
    assert "active_sessions" in payload


@pytest.mark.asyncio
async def test_final_progress_delivery_is_bounded(sage_manager, monkeypatch):
    monkeypatch.setattr(core_tools, "_PROGRESS_DELIVERY_TIMEOUT_SECONDS", 0.1)
    blocked = asyncio.Event()

    class BlockedContext(FakeContext):
        async def report_progress(self, progress, total, message):
            await blocked.wait()

    ctx = BlockedContext("bounded-final-progress")
    result = await asyncio.wait_for(server.evaluate_sage("42", ctx=ctx), timeout=5)
    assert result.result == "42"


@pytest.mark.asyncio
async def test_final_progress_failure_does_not_mask_result(sage_manager):
    class DisconnectedContext(FakeContext):
        async def report_progress(self, progress, total, message):
            raise OSError("notification unavailable")

    ctx = DisconnectedContext("broken-progress")
    result = await server.evaluate_sage("42", ctx=ctx)
    assert result.result == "42"
    from fastmcp.exceptions import ToolError

    with pytest.raises(ToolError, match="division by zero"):
        await server.evaluate_sage("1/0", ctx=ctx)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_the_server_advertises_no_change_notifications_it_never_sends(mode):
    """fastmcp 4.2.5 began serving `subscriptions/listen` on 2026-07-28 connections
    by default, advertising `listChanged` everywhere and `resources.subscribe`.
    This server's tools, prompts and resources never change while it runs, so
    it turns that off in app.py, and each client would otherwise hold a request
    open for nothing. `mode="auto"` negotiates 2026-07-28 against this server;
    the handshake era (`legacy`) is unaffected by the setting either way.
    """
    from fastmcp import Client

    async with Client(server.mcp, mode=mode) as client:
        capabilities = client.server_capabilities
        era = client.protocol_version
    assert capabilities.resources.subscribe is False
    if mode == "auto":
        assert era == "2026-07-28"
        assert capabilities.tools.list_changed is False
        assert capabilities.prompts.list_changed is False
        assert capabilities.resources.list_changed is False
    # No listen bus. Older fastmcp has no such attribute, which means the same.
    assert getattr(server.mcp._mcp_server, "subscriptions", None) is None


def test_the_listen_setting_is_skipped_where_fastmcp_lacks_it() -> None:
    """fastmcp 4.2.4 and older have no `enable_subscriptions_listen`, and
    `pyproject.toml` allows them. Assigning it there raised a ValidationError
    at import, so the server could not start (found by the 0.12.0 release run,
    on fastmcp 4.1.4). They have no listen streams, so nothing is turned off."""
    from pydantic import BaseModel, ConfigDict

    class OlderSettings(BaseModel):
        model_config = ConfigDict(validate_assignment=True, extra="forbid")
        log_level: str = "INFO"

    class NewerSettings(OlderSettings):
        enable_subscriptions_listen: bool = True

    older = OlderSettings()
    app._disable_listen_streams(older)
    assert older.model_dump() == {"log_level": "INFO"}
    newer = NewerSettings()
    app._disable_listen_streams(newer)
    assert newer.enable_subscriptions_listen is False


def test_main_switches_off_fastmcp_update_check(monkeypatch):
    """PRIVACY.md promises no update checks and no outbound connections.

    fastmcp's startup banner asks pypi.org for fastmcp's newest release unless
    its `check_for_updates` setting is "off", and caches the answer under its
    data directory (REVIEW_ACTIONS 111). The banner runs inside `mcp.run`, so
    the stand-in runs the real banner where `mcp.run` would have.
    """
    import fastmcp
    from fastmcp.utilities import cli as fastmcp_cli
    from fastmcp.utilities import version_check

    monkeypatch.setattr(fastmcp.settings, "check_for_updates", "stable")

    def no_network(*args, **kwargs):
        raise AssertionError("fastmcp asked PyPI for its newest version")

    monkeypatch.setattr(version_check, "get_latest_version", no_network)
    ran = []

    def run(**kwargs):
        fastmcp_cli.log_server_banner(server.mcp)
        ran.append(kwargs["transport"])

    monkeypatch.setattr(server.mcp, "run", run)
    monkeypatch.setattr(runtime, "anchor_to_process", lambda: "anchored")
    server.main(["--transport", "stdio"])
    assert ran == ["stdio"]
    assert fastmcp.settings.check_for_updates == "off"
