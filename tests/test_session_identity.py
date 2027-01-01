"""Where a call's client identity comes from, when the transport has none.

fastmcp 4 answers `Context.session_id` with a fresh UUID on every call. That is
not a bug to wait out: the 2026-07-28 MCP protocol era builds a new connection
per request, so nothing the server can read lasts as long as the client
session (`docs/fastmcp4_session_regression.md`). Every stateful tool used to
key its worker on that id, so each call landed in a fresh, empty session.

`runtime.client_scope` is the one place that decides instead:

- on stdio, one process serves one client, so the process is the identity;
- a workspace token resolves on its own, whatever the transport says;
- on the per-request era over HTTP, a call addressed by name is refused with a
  pointer to `start_sage_session`, rather than silently served a new session.

The contexts here rotate their session id on every read, which is what
fastmcp 4 does, so a test that passes is not relying on a stable id by luck.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from types import SimpleNamespace

import pytest
from fastmcp import Client
from fastmcp.client.transports import SSETransport
from fastmcp.exceptions import ToolError

from sagemath_mcp import runtime, server
from sagemath_mcp.manager import WORKSPACE_TOKEN_PREFIX

from .conftest import FakeContext
from .http_server import needs_posix_signals, running_server


class RotatingContext(FakeContext):
    """A context whose session id is new on every read, as under fastmcp 4."""

    def __init__(self, protocol_version: str | None = None):
        super().__init__()
        if protocol_version is not None:
            self.request_context = SimpleNamespace(protocol_version=protocol_version)

    @property
    def session_id(self) -> str:
        return str(uuid.uuid4())

    @session_id.setter
    def session_id(self, _value: str) -> None:
        pass  # FakeContext.__init__ assigns one; the property ignores it


@pytest.fixture
def unanchored(monkeypatch):
    """Serve as HTTP does: no process scope. Restored after the test."""
    monkeypatch.setattr(runtime, "PROCESS_SCOPE", None)


@pytest.fixture
def stdio(monkeypatch):
    """Serve as `main()` does on stdio. Restored after the test."""
    monkeypatch.setattr(runtime, "PROCESS_SCOPE", None)
    runtime.anchor_to_process()


# -- stdio: the process is the client ----------------------------------------


async def test_stdio_keeps_variables_when_the_session_id_changes_every_call(sage_manager, stdio):
    """The case that kept fastmcp capped below 4, on the transport most clients use."""
    await server.evaluate_sage("keeper = 41", ctx=RotatingContext())
    read = await server.evaluate_sage("keeper + 1", ctx=RotatingContext())
    assert read.result == "42"


async def test_stdio_keeps_named_workspaces_on_the_per_request_era_too(sage_manager, stdio):
    """On stdio the era does not matter: the process scope comes first."""
    ctx = RotatingContext(protocol_version=runtime.PER_REQUEST_ERA)
    await server.evaluate_sage("keeper = 1", session="work", ctx=ctx)
    read = await server.evaluate_sage("keeper", session="work", ctx=ctx)
    assert read.result == "1"
    listed = await server.list_sage_sessions(ctx=ctx)
    assert "work" in json.dumps(listed)


def test_each_process_gets_its_own_scope(monkeypatch):
    """Minted, not fixed: two stdio servers side by side, or one restarted,
    must not share a journal file and restore each other's variables. And
    never the key separator, which `key_for` refuses."""
    monkeypatch.setattr(runtime, "PROCESS_SCOPE", None)
    first = runtime.anchor_to_process()
    second = runtime.anchor_to_process()
    assert first != second
    assert runtime.PROCESS_SCOPE == second
    assert "::" not in first


# -- HTTP on the per-request era: refuse names, honour tokens -----------------


async def test_a_named_call_on_the_per_request_era_is_refused(sage_manager, unanchored):
    ctx = RotatingContext(protocol_version=runtime.PER_REQUEST_ERA)
    with pytest.raises(ToolError, match="start_sage_session"):
        await server.evaluate_sage("1 + 1", ctx=ctx)
    with pytest.raises(ToolError, match="workspace_token"):
        await server.list_sage_sessions(ctx=ctx)


async def test_a_token_works_on_the_per_request_era(sage_manager, unanchored):
    """`start_sage_session` mints under this call's throwaway id; the token it
    returns is then the way back in, whatever id later calls arrive with."""
    ctx = RotatingContext(protocol_version=runtime.PER_REQUEST_ERA)
    started = await server.start_sage_session("work", ctx=ctx)
    assert started.workspace_token.startswith(WORKSPACE_TOKEN_PREFIX)
    await server.evaluate_sage("keeper = 41", session=started.workspace_token, ctx=ctx)
    read = await server.evaluate_sage("keeper + 1", session=started.workspace_token, ctx=ctx)
    assert read.result == "42"
    # Raises if the token reached nothing, so returning at all is the check.
    stopped = await server.stop_sage_session(started.workspace_token, ctx=ctx)
    assert stopped.message.endswith("stopped")


async def test_the_session_resource_is_empty_without_an_identity(sage_manager, unanchored):
    """A resource fails closed rather than raising: nothing is this caller's."""
    ctx = RotatingContext(protocol_version=runtime.PER_REQUEST_ERA)
    assert json.loads(await server.session_resource("all", ctx=ctx)) == []


# -- which era a call is on ---------------------------------------------------


@pytest.mark.parametrize(
    ("ctx", "expected"),
    [
        (FakeContext(), False),  # no request context at all
        (SimpleNamespace(request_context=None), False),
        (SimpleNamespace(request_context=SimpleNamespace(protocol_version="2025-11-25")), False),
        (SimpleNamespace(request_context=SimpleNamespace(protocol_version="2026-07-28")), True),
        (SimpleNamespace(request_context=SimpleNamespace(protocol_version="2027-03-01")), True),
    ],
)
def test_the_per_request_era_is_read_off_the_protocol_version(ctx, expected):
    assert runtime.identity_is_per_request(ctx) is expected


def test_on_the_handshake_era_the_transport_id_is_the_scope(unanchored):
    """Unchanged from before this existed: on the handshake era the id is stable."""
    assert runtime.client_scope(FakeContext("client-a"), "work") == "client-a"


# -- minting must not take its scope from anything the client sent -----------


class HeaderChosenContext(FakeContext):
    """A 2026-era request whose session id the client chose.

    On that era over HTTP there is no negotiated session, so fastmcp 4 falls
    back to the raw `mcp-session-id` request header for `Context.session_id`
    -- a value the caller sets to anything it likes, including another
    client's handshake-era session id.
    """

    def __init__(self, chosen: str):
        super().__init__(chosen)
        self.request_context = SimpleNamespace(protocol_version=runtime.PER_REQUEST_ERA)


async def test_minting_does_not_adopt_a_client_chosen_scope(sage_manager, unanchored):
    """A stolen session id must not mint a token into its owner's workspace.

    Reproduced against real fastmcp 4.0.8 over HTTP before the fix: a victim
    on the handshake era stores a value; a 2026-era request carrying the
    victim's id in its `mcp-session-id` header calls
    `start_sage_session("default")`, gets a token for the victim's default
    workspace, and reads the value -- even after the victim's transport
    session has ended, when the id itself is answered with 404.
    """
    await server.evaluate_sage("secret = 7731", ctx=FakeContext("victim-session"))

    attacker = HeaderChosenContext("victim-session")
    started = await server.start_sage_session("default", ctx=attacker)
    read = await server.evaluate_sage(
        "'secret' in dir()", session=started.workspace_token, ctx=attacker
    )
    assert read.result == "False", (
        "a client-chosen session id minted into another client's workspace"
    )


async def test_each_mint_on_the_per_request_era_gets_its_own_workspace(sage_manager, unanchored):
    """Two mints from requests claiming the same id stay apart."""
    first = await server.start_sage_session("work", ctx=HeaderChosenContext("same"))
    await server.evaluate_sage(
        "mine = 1", session=first.workspace_token, ctx=HeaderChosenContext("same")
    )
    second = await server.start_sage_session("work", ctx=HeaderChosenContext("same"))
    probe = await server.evaluate_sage(
        "'mine' in dir()", session=second.workspace_token, ctx=HeaderChosenContext("same")
    )
    assert probe.result == "False"


# -- the handshake era: a session id only the client sent is not an identity --


class _Connection:
    """The MCP SDK's per-client `Connection`, as far as the scope reads it."""

    def __init__(self, session_id: str | None = None):
        self.session_id = session_id
        self.state: dict[str, object] = {}


def _handshake_call(connection: _Connection, reported: str) -> FakeContext:
    """A handshake-era call whose `Context.session_id` is *reported*.

    With nothing negotiated (SSE, stateless HTTP), fastmcp reports the
    request's own `mcp-session-id` header there: whatever the client sent.
    """
    ctx = FakeContext(reported)
    ctx.request_context = SimpleNamespace(
        protocol_version="2025-11-25", session=SimpleNamespace(_connection=connection)
    )
    return ctx


def test_a_session_id_the_client_sent_is_not_its_scope(unanchored):
    """Item 136: on SSE the scope was the client's own header, any value it liked."""
    connection = _Connection()
    scope = runtime.client_scope(_handshake_call(connection, "__readiness_probe__"))
    assert scope != "__readiness_probe__"
    assert runtime.client_scope(_handshake_call(connection, "something-else")) == scope, (
        "one connection is one client: its scope must not move with what it sends"
    )
    assert runtime.client_scope(_handshake_call(_Connection(), "__readiness_probe__")) != scope


def test_the_session_id_the_transport_negotiated_is_the_scope(unanchored):
    """Streamable HTTP issues the id and answers an unknown one with 404: that one is kept."""
    connection = _Connection(session_id="9b2f61c0d4e54b7f8a3c1e2d5f607182")
    reported = _handshake_call(connection, "9b2f61c0d4e54b7f8a3c1e2d5f607182")
    assert runtime.client_scope(reported) == "9b2f61c0d4e54b7f8a3c1e2d5f607182"


def test_no_client_scope_reaches_the_servers_own_workspaces():
    """The readiness probe's key is out of reach whatever a scope turns out to be."""
    from sagemath_mcp.errors import SageProcessError
    from sagemath_mcp.manager import RESERVED_SCOPE_PREFIX, SageSessionManager

    assert server._READINESS_SESSION_KEY.startswith(RESERVED_SCOPE_PREFIX)
    with pytest.raises(SageProcessError, match="reserved"):
        SageSessionManager.key_for(server._READINESS_SESSION_KEY)
    with pytest.raises(SageProcessError, match="reserved"):
        SageSessionManager.key_for(server._READINESS_SESSION_KEY, "work")


async def _evaluate_over_sse(url: str, sent: str, *code: str):
    """Run each snippet in turn over one SSE connection; the last call's result."""
    transport = SSETransport(f"{url}/sse", headers={"mcp-session-id": sent})
    async with Client(transport) as client:
        for snippet in code:
            result = await client.call_tool(
                "evaluate_sage", {"code": snippet}, raise_on_error=False
            )
        return result


@needs_posix_signals
def test_sse_clients_sending_the_same_session_id_do_not_share_a_workspace(tmp_path, monkeypatch):
    """Item 136, through the real server: what the client sends never picks its workspace.

    Over SSE nothing is negotiated, and fastmcp answers `Context.session_id`
    with the request's `mcp-session-id` header. That was the workspace scope,
    so a client could name another client's workspace if it knew its id, or
    the readiness probe's, `__readiness_probe__`, which every server has.
    """
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    with running_server(tmp_path, transport="sse") as served:
        own = asyncio.run(
            _evaluate_over_sse(served.url, "chosen-136", "kept_136 = 1", "kept_136 + 1")
        )
        assert not own.is_error and '"2"' in str(own.content), (
            f"one connection lost its own variable between calls: {own.content}"
        )
        other = asyncio.run(_evaluate_over_sse(served.url, "chosen-136", "kept_136"))
    assert other.is_error, f"a second client read the first one's variable: {other.content}"
    assert "kept_136" in str(other.content)
