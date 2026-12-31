"""Run the real server over HTTP in a subprocess, for tests that need a transport.

What a transport does with a request (which session id a call gets, what a
signal runs) is fastmcp's and the MCP SDK's, so a test of it has to go through
them. The child here:

- gets the developer's environment without any `SAGEMATH_MCP_*` or `FASTMCP_*`
  setting (an exported auth token or path would otherwise fail the test with
  what looks like a server bug), plus the pure-Python worker and what the test
  asks for;
- writes its workers' directories under the test's own `TMPDIR`;
- binds a port the OS chooses, read back from uvicorn's banner, so nothing can
  take it between choosing and binding;
- is stopped with SIGTERM before SIGKILL, so its shutdown runs even when the
  test fails.

The readiness probe goes around any proxy the environment names; a test that
also connects a client should set `no_proxy` for 127.0.0.1.
"""

from __future__ import annotations

import contextlib
import http.client
import os
import re
import signal
import subprocess
import sys
import time
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

# SIGTERM is TerminateProcess on Windows: no handler and no shutdown run.
needs_posix_signals = pytest.mark.skipif(
    os.name == "nt", reason="the server's shutdown on SIGTERM needs POSIX signals"
)

_BANNER = re.compile(rb"Uvicorn running on http://127\.0\.0\.1:(\d+)")
_DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_START_TIMEOUT = 60.0


@dataclass
class Served:
    url: str
    process: subprocess.Popen
    log: Path

    def log_text(self) -> str:
        return self.log.read_text(errors="replace")

    def stop(self, timeout: float = 30.0) -> int:
        """SIGTERM, as a supervisor sends it; the exit status."""
        if self.process.poll() is None:
            self.process.send_signal(signal.SIGTERM)
            try:
                self.process.wait(timeout)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
                pytest.fail(f"the server did not stop within {timeout} s:\n{self.log_text()}")
        return self.process.returncode


def _child_environment(tmp_path: Path, settings: dict[str, str]) -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("SAGEMATH_MCP_", "FASTMCP_"))
    }
    env["SAGEMATH_MCP_FORCE_PYTHON_WORKER"] = "1"
    env["TMPDIR"] = str(tmp_path / "tmp")
    env.update(settings)
    return env


def _wait_for_port(process: subprocess.Popen, log: Path) -> int:
    deadline = time.monotonic() + _START_TIMEOUT
    while time.monotonic() < deadline:
        if found := _BANNER.search(log.read_bytes()):
            return int(found.group(1))
        assert process.poll() is None, f"the server exited early:\n{log.read_text()}"
        time.sleep(0.05)
    pytest.fail(f"the server did not start within {_START_TIMEOUT} s:\n{log.read_text()}")


def _wait_until_ready(served: Served) -> None:
    deadline = time.monotonic() + _START_TIMEOUT
    while time.monotonic() < deadline:
        assert served.process.poll() is None, f"the server exited early:\n{served.log_text()}"
        with contextlib.suppress(OSError, http.client.HTTPException):
            with _DIRECT.open(f"{served.url}/ready", timeout=2) as reply:
                if reply.status == 200:
                    return
        time.sleep(0.05)
    pytest.fail(f"the server was not ready within {_START_TIMEOUT} s:\n{served.log_text()}")


@contextlib.contextmanager
def running_server(
    tmp_path: Path, *, transport: str = "streamable-http", settings: dict[str, str] | None = None
) -> Iterator[Served]:
    """The server on 127.0.0.1, ready to evaluate; stopped on the way out."""
    log = tmp_path / "server.log"
    (tmp_path / "tmp").mkdir(exist_ok=True)
    command = [
        sys.executable, "-c", "from sagemath_mcp.server import main; main()",
        "--transport", transport, "--host", "127.0.0.1", "--port", "0",
    ]
    with log.open("wb") as output:
        process = subprocess.Popen(
            command,
            env=_child_environment(tmp_path, settings or {}),
            stdout=output,
            stderr=subprocess.STDOUT,
        )
    try:
        served = Served(f"http://127.0.0.1:{_wait_for_port(process, log)}", process, log)
        _wait_until_ready(served)
        yield served
    finally:
        if process.poll() is None:
            process.send_signal(signal.SIGTERM)
            try:
                process.wait(10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
