import ast
import builtins
import io
import json
import os
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from sagemath_mcp import scrub_catalog
from sagemath_mcp._sage_worker import _split_code
from sagemath_mcp.policy import SECURITY_POLICY, SecurityViolation


def _run_split(code: str):
    from sagemath_mcp._sage_worker import _restricted_builtins

    compiled = _split_code(code)
    # The builtins the worker runs compiled code with: they carry the guards.
    namespace: dict[str, object] = {"__builtins__": _restricted_builtins()}
    exec(compile(compiled.prefix, "<test>", "exec"), namespace)
    result = None
    if compiled.is_expr and compiled.tail is not None:
        result = eval(compile(compiled.tail, "<test>", "eval"), namespace)
    return compiled, result, namespace


def test_split_code_with_trailing_expression(pure_python_worker):
    compiled, result, namespace = _run_split("x = 6\nx * 7")
    assert compiled.is_expr is True
    assert pytest.approx(result) == 42
    assert namespace["x"] == 6


def test_split_code_without_expression(pure_python_worker):
    compiled, result, _ = _run_split("total = sum(range(3))")
    assert compiled.is_expr is False
    assert compiled.tail is None
    assert result is None


def test_names_the_module_has_keeps_only_what_the_module_binds():
    """A star export list generated from a newer Sage can name what an older
    one lacks; only the names the installed module has are imported."""
    from sagemath_mcp._sage_worker import _names_the_module_has

    names = ["sqrt", "pi", "name_only_a_later_python_has"]
    assert _names_the_module_has("math", names) == ["sqrt", "pi"]


def test_names_the_module_has_leaves_the_list_when_the_module_will_not_import():
    """A module this runtime cannot import keeps its whole list, so running the
    import reports what is wrong with it, as any import would."""
    from sagemath_mcp._sage_worker import _names_the_module_has

    names = ["a", "b"]
    assert _names_the_module_has("sagemath_mcp_no_such_module", names) == names


def test_names_the_module_has_on_a_real_vetted_module():
    """On real Sage: every name this runtime's list holds for the module is
    kept, and a listed name the installed module lacks -- what SageMath 11.0's
    list was on 10.10 -- is dropped."""
    pytest.importorskip("sage.all")
    from sagemath_mcp._artifacts import STAR_EXPORTS
    from sagemath_mcp._sage_worker import _names_the_module_has

    module = "sage.graphs.graph_decompositions.modular_decomposition"
    listed = sorted(STAR_EXPORTS[module])
    assert _names_the_module_has(module, [*listed, "name_only_a_later_sage_has"]) == listed


def test_a_vetted_star_import_binds_what_this_runtime_has(pure_python_worker, monkeypatch):
    """The worker hands the rewrite what the installed module has, so a listed
    name an older Sage lacks is left out instead of failing the import."""
    import dataclasses

    policy = dataclasses.replace(
        SECURITY_POLICY,
        star_export_modules={"math": frozenset({"sqrt", "name_only_a_later_python_has"})},
    )
    monkeypatch.setattr(pure_python_worker, "SECURITY_POLICY", policy)
    compiled = _split_code("from math import *")
    imports = [n for n in ast.walk(compiled.prefix) if isinstance(n, ast.ImportFrom)]
    assert [alias.name for alias in imports[0].names] == ["sqrt"]


def test_split_code_preserves_type_ignores():
    code = "value: list[int] = []  # type: ignore[assignment]\nvalue"
    compiled, result, _ = _run_split(code)
    reference_module = ast.parse(code, mode="exec", type_comments=True)
    prefix_ignores = [
        (ignore.lineno, getattr(ignore, "tag", None))
        for ignore in getattr(compiled.prefix, "type_ignores", [])
    ]
    reference_ignores = [
        (ignore.lineno, getattr(ignore, "tag", None))
        for ignore in getattr(reference_module, "type_ignores", [])
    ]
    assert prefix_ignores == reference_ignores
    assert result == []


def test_split_code_blocks_forbidden_import():
    if SECURITY_POLICY.allow_imports:
        pytest.skip("Policy permits imports; skipping security test")
    with pytest.raises(SecurityViolation):
        _split_code("import os\nos.system('echo unsafe')")


def test_main_handles_multiple_messages(tmp_path, monkeypatch):
    from sagemath_mcp import _sage_worker

    monkeypatch.setenv("SAGEMATH_MCP_PURE_PYTHON", "1")
    monkeypatch.setenv("SAGEMATH_MCP_STARTUP", "from math import *")
    monkeypatch.setattr(_sage_worker, "STARTUP_CODE", "from math import *")
    monkeypatch.setattr(_sage_worker, "PURE_PYTHON", True)

    commands = [
        json.dumps({"type": "execute", "id": "1", "code": "1+1"}),
        json.dumps({"type": "reset", "id": "2"}),
        json.dumps({"type": "foo", "id": "3"}),
        "not-json",
        json.dumps({"type": "shutdown", "id": "4"}),
        "",
    ]
    input_data = "\n".join(commands) + "\n"
    monkeypatch.setattr(_sage_worker.sys, "stdin", io.StringIO(input_data))

    captured = io.StringIO()
    monkeypatch.setattr(_sage_worker.sys, "stdout", captured)

    exit_code = _sage_worker._main()
    assert exit_code == 0

    outputs = []
    for line in captured.getvalue().splitlines():
        outputs.append(json.loads(line))
    assert outputs
    assert outputs[0]["ok"] is True
    assert outputs[0]["id"] == "1"
    assert outputs[1] == {"ok": True, "id": "2"}
    assert outputs[2]["error"]["type"] == "ValueError"
    assert outputs[3]["error"]["type"] == "JSONDecodeError"


def test_execute_returns_error_on_validation_failure(monkeypatch):
    from sagemath_mcp import _sage_worker

    monkeypatch.setenv("SAGEMATH_MCP_PURE_PYTHON", "1")
    monkeypatch.setattr(_sage_worker, "PURE_PYTHON", True)
    # The import has to be *used*. A bare `import os` binds a name nothing reads,
    # and an import that would change nothing is dropped rather than refused --
    # see rewrite_permitted_imports. What must still fail is an import the
    # snippet actually depends on.
    response = _sage_worker._execute("import os\nos.getuid()", False, False, {})
    assert response["ok"] is False
    assert response["error"]["type"] in {"SecurityViolation", "ValueError"}

    # And the dropped form really does run, rather than passing by accident.
    ignored = _sage_worker._execute("import os\n2 + 2", False, False, {})
    assert ignored["ok"] is True
    assert ignored["result"] == "4"


def test_latex_handles_none(monkeypatch):
    from sagemath_mcp import worker_replies

    assert worker_replies.latex(None, pure_python=False) is None

    # Exercise the pure-Python branch with a stub sympy module
    fake_sympy = types.SimpleNamespace(latex=lambda value: str(value))
    monkeypatch.setitem(sys.modules, "sympy", fake_sympy)
    assert worker_replies.latex(2, pure_python=True) == "2"

    # Exercise Sage branch by mocking sage.all.latex
    fake_sage_all = types.SimpleNamespace(latex=lambda value: f"latex({value})")
    fake_sage = types.SimpleNamespace(all=fake_sage_all)
    monkeypatch.setitem(sys.modules, "sage", fake_sage)
    monkeypatch.setitem(sys.modules, "sage.all", fake_sage_all)
    assert worker_replies.latex(3, pure_python=False) == "latex(3)"


def test_build_namespace_without_preload(monkeypatch):
    from sagemath_mcp import _sage_worker

    monkeypatch.setattr(_sage_worker, "PURE_PYTHON", False)
    monkeypatch.setattr(_sage_worker, "STARTUP_CODE", "")
    ns = _sage_worker._build_namespace()
    assert ns["__builtins__"]


def test_execute_statement_only(monkeypatch):
    from sagemath_mcp import _sage_worker

    monkeypatch.setattr(_sage_worker, "PURE_PYTHON", True)
    response = _sage_worker._execute("value = 3", False, False, {})
    assert response["ok"] is True
    assert response["result_type"] == "statement"
    assert response["result"] is None


def test_an_augmented_assignment_last_is_still_a_statement(monkeypatch):
    """The boundary routes `d['a'] += 1` through a guard call; a snippet ending
    in one still has no value to show (fourth review of #363)."""
    from sagemath_mcp import _sage_worker

    monkeypatch.setattr(_sage_worker, "PURE_PYTHON", True)
    namespace = _sage_worker._build_namespace()
    for code in ("d = {'a': 1}\nd['a'] += 1", "class B:\n    pass\nb = B()\nb.n = 1\nb.n += 1"):
        response = _sage_worker._execute(code, False, False, namespace)
        assert response["ok"] is True, response
        assert response["result_type"] == "statement" and response["result"] is None
    assert namespace["d"] == {"a": 2} and namespace["b"].n == 2


def test_an_exit_is_an_error_and_the_session_survives(monkeypatch):
    """`raise SystemExit`, or a library's `sys.exit`, ended the worker and the
    session with it (REVIEW_ACTIONS 122)."""
    from sagemath_mcp import _sage_worker

    monkeypatch.setattr(_sage_worker, "PURE_PYTHON", True)
    namespace = _sage_worker._build_namespace()
    assert _sage_worker._execute("kept = 41", False, False, namespace)["ok"] is True
    for code, shown in (("raise SystemExit", "None"), ("raise SystemExit(3)", "3")):
        response = _sage_worker._execute(code, False, False, namespace)
        assert response["ok"] is False and response["error"]["type"] == "SystemExit"
        assert f"(SystemExit {shown})" in response["error"]["message"]
        assert "variables are kept" in response["error"]["message"]
    assert _sage_worker._execute("kept + 1", False, False, namespace)["result"] == "42"


def test_no_raise_of_any_kind_ends_the_session(monkeypatch):
    """`GeneratorExit`, a bare `BaseException` and a `BaseExceptionGroup` got
    past every handler and ended the worker (second review of #364)."""
    from sagemath_mcp import _sage_worker

    monkeypatch.setattr(_sage_worker, "PURE_PYTHON", True)
    namespace = _sage_worker._build_namespace()
    assert _sage_worker._execute("kept = 41", False, False, namespace)["ok"] is True
    for code, kind in (
        ("raise GeneratorExit", "GeneratorExit"),
        ("raise BaseException('odd')", "BaseException"),
        ("raise BaseExceptionGroup('g', [KeyboardInterrupt()])", "BaseExceptionGroup"),
    ):
        response = _sage_worker._execute(code, False, False, namespace)
        assert response["ok"] is False and response["error"]["type"] == kind, response
    assert _sage_worker._execute("kept + 1", False, False, namespace)["result"] == "42"


def test_what_escapes_execute_costs_one_call(monkeypatch):
    """The main loop's last resort: an interrupt while a snippet is
    validated, say, is an error for that call and the loop goes on."""
    from sagemath_mcp import _sage_worker

    calls: list[str] = []

    def escaping(**kwargs):
        calls.append(kwargs["code"])
        if len(calls) == 1:
            raise KeyboardInterrupt
        return {"ok": True, "result": "2"}

    monkeypatch.setattr(_sage_worker, "PURE_PYTHON", True)
    monkeypatch.setattr(_sage_worker, "_execute", escaping)
    frames = [
        json.dumps({"type": "execute", "id": "1", "code": "1+1"}),
        json.dumps({"type": "execute", "id": "2", "code": "1+1"}),
        json.dumps({"type": "shutdown", "id": "3"}),
    ]
    monkeypatch.setattr(_sage_worker.sys, "stdin", io.StringIO("\n".join(frames) + "\n"))
    captured = io.StringIO()
    monkeypatch.setattr(_sage_worker.sys, "stdout", captured)
    assert _sage_worker._main() == 0
    first, second, last = (json.loads(line) for line in captured.getvalue().splitlines())
    assert first["id"] == "1" and first["error"]["type"] == "KeyboardInterrupt"
    assert second["id"] == "2" and second["result"] == "2" and last == {"ok": True, "id": "3"}


def test_an_interrupt_during_the_reseal_does_not_leave_it_half_done(monkeypatch):
    """A tool's prelude puts back every scrubbed name; the reseal after it
    takes them away again. An interrupt landing inside the reseal used to end
    the worker; with the main loop's last resort it would have kept a session
    whose namespace was half resealed (review of #364 before 0.14.1). The
    reseal runs to the end."""
    from sagemath_mcp import _sage_worker

    monkeypatch.setattr(_sage_worker, "PURE_PYTHON", True)
    namespace = _sage_worker._build_namespace()
    reseal = _sage_worker._reseal_namespace
    calls: list[frozenset[str]] = []

    def interrupted_once(ns, introduced=frozenset()):
        calls.append(introduced)
        if len(calls) == 1:
            raise KeyboardInterrupt
        reseal(ns, introduced)

    monkeypatch.setattr(_sage_worker, "_reseal_namespace", interrupted_once)
    response = _sage_worker._execute("_t = 2\n_t", False, False, namespace, trusted=True)
    assert response["ok"] is True and response["result"] == "2", response
    assert len(calls) == 2 and calls[0] == calls[1] and "_t" in calls[0]


def test_what_escapes_a_trusted_call_still_ends_the_worker(monkeypatch):
    """After a trusted call the namespace may still hold what its prelude put
    back, if the reseal never ran; losing the session is the safe outcome
    there, as it was before the last resort (review of #364 before 0.14.1)."""
    from sagemath_mcp import _sage_worker

    def escaping(**kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(_sage_worker, "PURE_PYTHON", True)
    monkeypatch.setattr(_sage_worker, "_execute", escaping)
    frame = json.dumps({"type": "execute", "id": "1", "code": "1+1", "trusted": True})
    monkeypatch.setattr(_sage_worker.sys, "stdin", io.StringIO(frame + "\n"))
    monkeypatch.setattr(_sage_worker.sys, "stdout", io.StringIO())
    with pytest.raises(KeyboardInterrupt):
        _sage_worker._main()


def test_an_error_that_cannot_be_shown_still_keeps_the_session(monkeypatch):
    """Formatting an error runs caller code; an exit raised there left the
    worker (first review of #364). A fixed message is given instead."""
    from sagemath_mcp import _sage_worker

    monkeypatch.setattr(_sage_worker, "PURE_PYTHON", True)
    namespace = _sage_worker._build_namespace()
    setup = (
        "kept = 41\n"
        "def boom(self):\n    raise SystemExit(9)\n"
        "Loud = type('Loud', (), {'__repr__': boom, '__str__': boom})\n"
        "Odd = type('Odd', (Exception,), {'__str__': boom})"
    )
    assert _sage_worker._execute(setup, False, False, namespace)["ok"] is True
    exited = _sage_worker._execute("raise SystemExit(Loud())", False, False, namespace)
    assert exited["error"]["type"] == "SystemExit"
    assert "(SystemExit a value that cannot be shown)" in exited["error"]["message"]
    odd = _sage_worker._execute("raise Odd()", False, False, namespace)
    assert odd["error"] == {
        "type": "Odd", "message": "Odd (its message could not be shown)", "traceback": "",
    }
    assert _sage_worker._execute("kept + 1", False, False, namespace)["result"] == "42"


def test_the_worker_hardens_itself_once_its_namespace_is_built(monkeypatch, tmp_path):
    """The real hooks, chdir and Landlock would outlive this test process, so
    all are recorded instead (REVIEW_ACTIONS 121, 126, 128)."""
    from sagemath_mcp import _sage_worker, evals, landlock, spawns

    moves: list[str] = []
    installs: list[list[str]] = []
    gates: list[str] = []
    guarded: list[list[object]] = []
    monkeypatch.setattr(_sage_worker.os, "chdir", moves.append)
    monkeypatch.setattr(spawns, "install", installs.append)
    monkeypatch.setattr(evals, "install", lambda: gates.append("evals"))
    monkeypatch.setattr(_sage_worker, "_guard_attribute_copiers", guarded.append)
    confined: list[landlock.Rules] = []
    monkeypatch.setattr(
        landlock, "confine", lambda rules: confined.append(rules) or landlock.Confinement(6)
    )
    monkeypatch.setattr(_sage_worker.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(_sage_worker, "_WORKSPACE", None)
    monkeypatch.setattr(_sage_worker, "PURE_PYTHON", True)
    # Where the worker started, read before its startup code ran: a startup
    # that changes directory must not move it (review of #364 before 0.14.1).
    monkeypatch.setattr(_sage_worker, "_STARTUP_DIRECTORY", "/where/it/started")
    _sage_worker._harden_process()
    assert _sage_worker._STARTUP_DIRECTORY == "/where/it/started"
    workspace = _sage_worker._WORKSPACE
    assert workspace is not None and moves == [workspace.name]
    assert os.path.dirname(workspace.name) == str(tmp_path) and installs == [[workspace.name]]
    assert gates == ["evals"]
    assert os.path.basename(workspace.name).startswith("sagemath-mcp-worker-")
    assert len(guarded) == 1 and sys.modules["sys"] in guarded[0]
    # Landlock last, with the private directory writable
    assert len(confined) == 1 and (workspace.name, landlock.WRITE) in confined[0].entries
    assert _sage_worker._CONFINEMENT == landlock.Confinement(6)
    workspace.cleanup()

    # With Sage, its own temporary directory too: PALP's files are there.
    monkeypatch.setattr(_sage_worker, "PURE_PYTHON", False)
    sage_base = SimpleNamespace(name="/tmp/sage_base")
    fake = types.ModuleType("sage.misc.temporary_file")
    fake.TMP_DIR_FILENAME_BASE = sage_base  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sage.misc.temporary_file", fake)
    assert _sage_worker._sage_temporary_directory() == ["/tmp/sage_base"]
    del fake.TMP_DIR_FILENAME_BASE  # type: ignore[attr-defined]
    assert _sage_worker._sage_temporary_directory() == []

    # With a directory of its own, the confinement keeps the real home out.
    monkeypatch.setattr(_sage_worker, "PURE_PYTHON", True)
    monkeypatch.setattr(_sage_worker, "_WORKER_DIRECTORY", str(tmp_path / "own"))
    monkeypatch.setattr(_sage_worker, "_REAL_HOME", str(tmp_path / "real"))
    seen: list[tuple[list[str], list[str]]] = []
    monkeypatch.setattr(
        landlock, "worker_rules", lambda writable, kept: seen.append((writable, kept)) or []
    )
    _sage_worker._harden_process()
    assert seen[-1][0][1] == str(tmp_path / "own") and seen[-1][1] == [str(tmp_path / "real")]
    cast(Any, _sage_worker._WORKSPACE).cleanup()

    order: list[str] = []
    monkeypatch.setattr(_sage_worker, "_private_home", lambda env: order.append("home"))
    monkeypatch.setattr(_sage_worker, "_build_namespace", lambda: order.append("namespace") or {})
    monkeypatch.setattr(_sage_worker, "_enter_private_home", lambda env: order.append("enter"))
    monkeypatch.setattr(_sage_worker, "_harden_process", lambda: order.append("harden"))
    monkeypatch.setattr(_sage_worker.sys, "stdin", io.StringIO(""))
    assert _sage_worker._main(harden=True) == 0
    # the startup code runs with the real HOME, as an operator wrote it
    assert order == ["home", "namespace", "enter", "harden"]


def test_the_worker_gets_a_home_of_its_own(monkeypatch, tmp_path):
    """Review of item 128: `sage-env` sources `DOT_SAGE/sagerc`, Sage unpickles
    its lazy-import cache from `DOT_SAGE/cache` and puts `DOT_SAGE/local` on
    `sys.path`, Maxima loads compiled packages from its userdir, and
    `~/.cache` holds uv's installs. The worker points all of it, and its
    temporary directory, into the directory the server made for it, and copies
    Maxima's compiled packages over, read-only at their source. `HOME` moves
    only once the startup code has run."""
    from sagemath_mcp import _sage_worker

    real = tmp_path / "real"
    compiled = real / ".sage" / "maxima" / "binary" / "5_49_0" / "ecl"
    compiled.mkdir(parents=True)
    (compiled / "lu.fas").write_bytes(b"compiled")
    image = tmp_path / "image-seed" / "5_49_0" / "ecl"
    image.mkdir(parents=True)
    (image / "mring.fas").write_bytes(b"built into the image")
    monkeypatch.setattr(_sage_worker, "MAXIMA_BINARY_SEED", str(tmp_path / "image-seed"))
    monkeypatch.setattr(_sage_worker.tempfile, "tempdir", str(tmp_path))
    for name in ("_WORKER_DIRECTORY", "_HOME", "_REAL_HOME", "_OWN_DIRECTORY"):
        monkeypatch.setattr(_sage_worker, name, None)
    given = tmp_path / "given"
    given.mkdir()
    environ = {
        "HOME": str(real),
        "DOT_SAGE": f"{real}/.sage/",  # sage-env adds the slash
        "MAXIMA_USERDIR": f"{real}/.sage/maxima",
        "MPLCONFIGDIR": f"{real}/.sage/matplotlib-1.5.1",
        "PYTHONUSERBASE": f"{real}/.sage/local",
        "XDG_CACHE_HOME": f"{real}/.cache",
        "XDG_RUNTIME_DIR": "/run/user/1000",
        "SAGE_ROOT": f"{real}/sage",  # Sage installed in the home: not moved
        "PATH": "/usr/bin",
        "SAGEMATH_MCP_WORKER_DIR": str(given),
    }
    _sage_worker._private_home(environ)
    home = f"{given}/home"
    assert _sage_worker._WORKER_DIRECTORY == str(given) and _sage_worker._HOME == home
    assert _sage_worker._REAL_HOME == str(real) and _sage_worker._OWN_DIRECTORY is None
    assert environ == {
        "HOME": str(real),  # until the startup code has run
        "DOT_SAGE": f"{home}/.sage/",
        "MAXIMA_USERDIR": f"{home}/.sage/maxima",
        "MPLCONFIGDIR": f"{home}/.sage/matplotlib-1.5.1",
        "PYTHONUSERBASE": f"{home}/.sage/local",
        "XDG_CACHE_HOME": f"{home}/.cache",
        "XDG_CONFIG_HOME": f"{home}/.config",
        "XDG_DATA_HOME": f"{home}/.local/share",
        "XDG_STATE_HOME": f"{home}/.local/state",
        "SAGE_ROOT": f"{real}/sage",
        "PATH": "/usr/bin",
        "TMPDIR": f"{given}/tmp",
    }
    assert _sage_worker.tempfile.tempdir == f"{given}/tmp"
    binary = Path(home) / ".sage" / "maxima" / "binary" / "5_49_0" / "ecl"
    assert (binary / "lu.fas").read_bytes() == b"compiled"
    assert (binary / "mring.fas").read_bytes() == b"built into the image"
    _sage_worker._enter_private_home(environ)
    assert environ["HOME"] == home

    # A worker started without one (by hand, or by a test) makes its own; and
    # without sage-env (conda's `sage`, passagemath) Maxima defaults to
    # ~/.maxima, an operator's userdir is not shared, and nothing to copy is
    # no error.
    monkeypatch.setattr(_sage_worker, "MAXIMA_BINARY_SEED", str(tmp_path / "none"))
    monkeypatch.setattr(_sage_worker.tempfile, "tempdir", str(tmp_path))
    environ = {"HOME": str(real), "MAXIMA_USERDIR": "/srv/maxima"}
    _sage_worker._private_home(environ)
    own = cast(Any, _sage_worker._OWN_DIRECTORY).name
    assert os.path.dirname(own) == str(tmp_path) and _sage_worker._WORKER_DIRECTORY == own
    assert environ["DOT_SAGE"] == f"{own}/home/.sage"
    assert environ["MAXIMA_USERDIR"] == f"{own}/home/.maxima"
    assert environ["MPLCONFIGDIR"] == f"{own}/home/.config/matplotlib"
    cast(Any, _sage_worker._OWN_DIRECTORY).cleanup()
    monkeypatch.setattr(_sage_worker, "_HOME", None)
    environ = {"HOME": "/kept"}
    _sage_worker._enter_private_home(environ)
    assert environ == {"HOME": "/kept"}

def test_a_reset_after_hardening_runs_the_startup_where_it_first_ran(monkeypatch):
    """The startup code first ran before the worker moved into its private
    directory and installed the process gate. A reset runs it again in the
    directory it ran in, under the gate, so it binds fresh objects; if it
    cannot run there now, what it bound the first time is reused (first and
    second reviews of #364)."""
    from sagemath_mcp import _sage_worker

    runs: list[str] = []
    failure: BaseException | None = None

    def counting_exec(code, namespace):
        # Compiled under the name the evaluation gate knows as the worker's
        # own (item 126), so a reset's run under the gate is not judged.
        runs.append(code.co_filename)
        if failure is not None:
            raise failure
        exec(code, namespace)  # the test's own startup code

    moves: list[str] = []
    monkeypatch.setattr(_sage_worker, "exec", counting_exec, raising=False)
    monkeypatch.setattr(_sage_worker.os, "chdir", moves.append)
    monkeypatch.setattr(_sage_worker, "PURE_PYTHON", False)
    monkeypatch.setattr(_sage_worker, "STARTUP_CODE", "fresh = []")
    monkeypatch.setattr(_sage_worker, "_STARTUP_NAMESPACE", None)
    monkeypatch.setattr(_sage_worker, "_WORKSPACE", None)
    monkeypatch.setattr(_sage_worker, "_STARTUP_DIRECTORY", "/where/it/started")
    first = _sage_worker._build_namespace()
    assert runs == ["<sagemcp-startup>"] and moves == []

    monkeypatch.setattr(_sage_worker, "_WORKSPACE", SimpleNamespace(name="/private"))
    again = _sage_worker._build_namespace()
    assert runs == ["<sagemcp-startup>"] * 2 and moves == ["/where/it/started", "/private"]
    assert again["fresh"] == [] and again["fresh"] is not first["fresh"]

    # Refused by the gate, or interrupted or exited (review of #364 before
    # 0.14.1): the first namespace is reused, and the worker goes on.
    for case in (PermissionError("refused by the gate"), KeyboardInterrupt(), SystemExit(3)):
        failure = case  # what `counting_exec` raises
        fallback = _sage_worker._build_namespace()
        assert runs[-1] == "<sagemcp-startup>" and moves[-2:] == ["/where/it/started", "/private"]
        assert fallback["fresh"] is first["fresh"]
        assert fallback["__builtins__"] is not __builtins__  # restricted, as after a run
    assert len(runs) == 5


def test_sage_wraps_copies_only_a_routines_metadata(monkeypatch):
    """`sage_wraps(module)(c)` copied the module's namespace onto `c`, and a
    custom `assigned` copied any attribute by name (item 124). The shim keeps
    the decorator use and refuses both."""
    import functools

    from sagemath_mcp import _sage_worker, arguments

    def real(wrapped, assigned=functools.WRAPPER_ASSIGNMENTS, updated=functools.WRAPPER_UPDATES):
        return functools.partial(functools.update_wrapper, wrapped=wrapped,
                                 assigned=assigned, updated=updated)

    monkeypatch.setattr(_sage_worker, "_SAGE_WRAPS", None)
    namespace = {"sage_wraps": real}
    _sage_worker._capture_sage_wraps(namespace)
    _sage_worker._capture_sage_wraps({"sage_wraps": _sage_worker._guarded_sage_wraps})
    assert _sage_worker._SAGE_WRAPS is real
    # The allowlist generator classifies Sage's function, not the guard.
    assert _sage_worker._unguarded(_sage_worker._guarded_sage_wraps) is real
    assert _sage_worker._unguarded(real) is real
    _sage_worker._install_caller_shims(namespace)
    assert namespace["sage_wraps"] is _sage_worker._guarded_sage_wraps

    def square(n):
        """Square n."""
        return n * n

    def wrapper(*args):
        return square(*args)

    # this file's functions stand for caller code's: only its own take the
    # wrapped one's names and attributes (item 131)
    with pytest.raises(SecurityViolation, match="decorates a function of your own"):
        _sage_worker._guarded_sage_wraps(square)(wrapper)
    monkeypatch.setattr(arguments, "CALLER_FILENAMES",
                        arguments.CALLER_FILENAMES | {wrapper.__code__.co_filename})
    wrapped = _sage_worker._guarded_sage_wraps(square)(wrapper)
    assert wrapped(3) == 9 and wrapped.__doc__ == "Square n." and wrapped.__name__ == "square"
    # The decorator it returns takes the wrapper and nothing else: Sage's own
    # takes `assigned` and `updated` again (first review of #364).
    with pytest.raises(TypeError):
        _sage_worker._guarded_sage_wraps(square)(wrapper, updated=("__globals__",))
    with pytest.raises(SecurityViolation, match="module"):
        _sage_worker._guarded_sage_wraps(types.ModuleType("sage.geometry.lattice_polytope"))
    for keywords in ({"assigned": ("Popen",)}, {"updated": ()}):
        with pytest.raises(SecurityViolation, match="default"):
            _sage_worker._guarded_sage_wraps(square, **keywords)

    # Without Sage there is no sage_wraps to guard, and nothing is installed.
    monkeypatch.setattr(_sage_worker, "_SAGE_WRAPS", None)
    bare: dict[str, object] = {}
    _sage_worker._install_caller_shims(bare)
    assert "sage_wraps" not in bare
    guard = _sage_worker._guarded_sage_wraps
    assert _sage_worker._unguarded(guard) is guard


def test_update_wrapper_copies_nothing_from_or_onto_a_module(monkeypatch):
    """Every copy by name goes through `update_wrapper`: `functools.wraps`,
    Sage's `sage_wraps` and the decorators built on it. The guard refuses a
    module on either side and any merge but `__dict__` (first review of #364)."""
    import copy
    import functools

    from sagemath_mcp import _sage_worker

    # the installer guards `copy` too; restored after the test (review of #375)
    monkeypatch.setattr(copy, "_reconstruct", copy._reconstruct)

    guard = _sage_worker._guarded_update_wrapper
    module = types.ModuleType("sage.geometry.lattice_polytope")

    def source():
        """Doc."""

    def target():
        pass

    for wrapper, wrapped in ((target, module), (module, source)):
        with pytest.raises(SecurityViolation, match="module"):
            guard(wrapper, wrapped)
    with pytest.raises(SecurityViolation, match="__dict__"):
        guard(target, source, updated=("__globals__",))
    assert guard(target, source) is target and target.__doc__ == "Doc."
    assert guard(target, source, assigned=("__name__",), updated=()) is target
    # nor onto or from an object whose private attributes are withheld: the
    # merge set what a Dokchitser copy replays (review of #373)
    withheld = type("Dokchitser", (), {"__module__": "sage.lfunctions.dokchitser"})()
    for wrapper, wrapped in ((withheld, source), (target, withheld)):
        with pytest.raises(SecurityViolation, match=r"Dokchitser\.__dict__ is not offered"):
            guard(wrapper, wrapped)
    # nor onto one of Python's or Sage's classes, which it would rename (review of #375)
    with pytest.raises(SecurityViolation, match="cannot copy attributes onto int"):
        guard(int, source)

    # Installed over functools' own and over each loaded module's copy of it.
    monkeypatch.setattr(functools, "update_wrapper", functools.update_wrapper)
    holder = types.ModuleType("sage.misc.decorators")
    holder.update_wrapper = _sage_worker._UPDATE_WRAPPER  # type: ignore[attr-defined]
    other = types.ModuleType("sage.misc.other")
    other.update_wrapper = len  # type: ignore[attr-defined]
    _sage_worker._guard_attribute_copiers([holder, other, None])
    assert functools.update_wrapper is guard and holder.update_wrapper is guard
    assert other.update_wrapper is len
    with pytest.raises(SecurityViolation, match="module"):
        functools.wraps(module)(target)


def test_a_copy_applies_state_only_to_its_own_class(monkeypatch):
    """Review of #374: `copy` applies what `__reduce__` returned as state to
    whatever its callable built, `y.__dict__.update(state)`, past every check
    on a store; caller code writes its own class's `__reduce__`."""
    import copy
    import functools

    from sagemath_mcp import _sage_worker, copies

    monkeypatch.setattr(copy, "_reconstruct", copy._reconstruct)
    monkeypatch.setattr(functools, "update_wrapper", functools.update_wrapper)
    _sage_worker._guard_attribute_copiers([])
    assert copy._reconstruct is copies.guarded_reconstruct

    target = types.ModuleType("sage.coding.decoders_catalog")

    class Planting:
        def __reduce__(self):
            return (lambda: target, (), {"planted": 1})

    for copier in (copy.copy, copy.deepcopy):
        with pytest.raises(SecurityViolation, match="only to an object of its own class"):
            copier(Planting())
    assert not hasattr(target, "planted")

    class Own:
        def __init__(self):
            self.items = [1]

    mine = Own()
    assert copy.copy(mine).items == [1] and copy.deepcopy(mine).items == [1]
    class Other:
        pass

    class Swapping:
        def __reduce__(self):  # a slot state sets `__class__` (review of #375)
            return (Swapping, (), ({"planted": 1}, {"__class__": Other}))

    for copier in (copy.copy, copy.deepcopy):
        with pytest.raises(SecurityViolation, match="sets no class"):
            copier(Swapping())  # refused before anything is built (review of #376)

    class Pair(tuple):
        pass

    class Slots(dict):
        pass

    class Shaped:
        def __reduce__(self):  # copy's own test for a pair is looser
            return (Shaped, (), Pair(({"planted": 1}, {"z": 1})))

    with pytest.raises(SecurityViolation, match="is a plain tuple"):
        copy.copy(Shaped())
    # slots of a dict subclass are copied into an exact dict before copy reads them
    Shaped.__reduce__ = lambda self: (Shaped, (), ({"planted": 1}, Slots(z=1)))  # type: ignore
    assert copy.copy(Shaped()).z == 1
    # slots that are no dict at all, which copy would read with `.items()`
    Shaped.__reduce__ = lambda self: (Shaped, (), ({}, [("z", 1)]))  # type: ignore
    with pytest.raises(SecurityViolation, match="sets no special attribute"):
        copy.copy(Shaped())

    class Slotted:
        __slots__ = ("z",)

    slotted = Slotted()
    slotted.z = 1
    assert copy.copy(slotted).z == 1  # Python's own slot state passes

    class Paired:  # a pair for its own `__setstate__`, which copy never reads as slots
        def __init__(self, a=1, b=2):
            self.a, self.b = a, b

        def __reduce__(self):
            return (Paired, (), (self.a, self.b))

        def __setstate__(self, state):
            self.a, self.b = state

    assert (copy.copy(Paired(3, 4)).b, copy.deepcopy([Paired(5, 6)])[0].a) == (4, 5)

    # a `__setstate__` copy may not find after all: a property can hide it, and
    # a `__getattribute__` of caller code's can answer otherwise (review of
    # 6354be4); then the pair is read as slots, and judged as such
    class Hidden:
        __setstate__ = property(lambda self: 1 / 0)

        def __reduce__(self):
            return (Hidden, (), ({}, {"__weakref__": 1}))

    space: dict[str, object] = {"__name__": "__main__"}  # caller code's own class
    exec(compile(
        "class Answering:\n"
        "    def __reduce__(self):\n        return (Answering, (), ({}, {'__weakref__': 1}))\n"
        "    def __setstate__(self, state):\n        pass\n"
        "    def __getattribute__(self, name):\n"
        "        return object.__getattribute__(self, name)\n",
        "<sagecell>", "exec"), space)
    # and a descriptor whose metaclass fakes the flags of a C-made one (review
    # of a8ed7b6): not taken for a method copy will call
    faking = type("Faking", (type,), {"__flags__": property(lambda c: 1 << 8)})
    posing = faking("Posing", (), {"__get__": lambda self, obj, kind=None: 1 / 0})

    class Posed:
        __setstate__ = posing()

        def __reduce__(self):
            return (Posed, (), ({}, {"__weakref__": 1}))

    for odd in (Hidden, space["Answering"], Posed):
        with pytest.raises(SecurityViolation, match="special attribute"):
            copy.copy(odd())

    # a deep copy applies a deep copy of the state, which the state's own
    # `__deepcopy__` makes after the object is built (review of bd25b3d)
    stash: list[object] = []

    class Q:
        def __deepcopy__(self, memo):
            stash.extend(memo.values())
            return ({"planted": 1}, {"__class__": Other})

    class Deep:
        def __reduce__(self):
            return (Deep, (), Q())

    with pytest.raises(SecurityViolation, match="sets no class"):
        copy.deepcopy(Deep())
    assert not any(type(kept) is Other for kept in stash)  # nothing changed its class

    class Plain:
        def __init__(self):
            self.v = [1]

    assert copy.deepcopy(Plain()).v == [1]  # a state that passes is applied as before

    # caller code that runs between the check and copy's use of the state
    # (review of 96a852c): what copy applies is a copy it never held
    kept: dict[str, object] = {}

    class Editing:
        def __reduce__(self):
            return (Editing, (), Kept())

        def __getattr__(self, name):  # reached by copy's `hasattr(y, '__setstate__')`
            if name == "__setstate__":
                kept["__class__"] = Other
                stash.append(self)
            raise AttributeError(name)

    class Kept:
        def __deepcopy__(self, memo):
            return ({}, kept)

    copy.deepcopy(Editing())
    assert not any(type(held) is Other for held in stash)

    class Lying(tuple):
        calls = 0

        def __len__(self):
            Lying.calls += 1
            return 3 if Lying.calls == 1 else 2

    class Lied:
        def __deepcopy__(self, memo):
            return Lying(({}, {"__class__": Other}))

    class Told:
        def __reduce__(self):
            return (Told, (), Lied())

    with pytest.raises(SecurityViolation, match="is a plain tuple"):
        copy.deepcopy(Told())

    shared: dict[str, object] = {}

    class Built:
        pass

    def making():  # copy calls it after the state was checked
        shared["__class__"] = Other
        made = Built()
        stash.append(made)
        return made

    Built.__reduce__ = lambda self: (making, (), (None, shared))  # type: ignore[method-assign]
    assert type(copy.copy(Built())) is Built
    assert not any(type(held) is Other for held in stash)

    # with an own `__setstate__`, a pair is that method's, its dicts copied
    class Owning:
        def __reduce__(self):
            return (Owning, (), ({"v": 1}, [2]))

        def __setstate__(self, state):
            self.state = state

    assert copy.copy(Owning()).state == ({"v": 1}, [2])
    Owning.__reduce__ = lambda self: (Owning, (), Lying(([1], 2)))  # type: ignore
    assert copy.copy(Owning()).state == ([1], 2)  # no dict in it: that method's as it is

    # a dict of another class is checked as a dict, on either path, and a tuple
    # subclass holding one refused for an own `__setstate__` (review of 8942333)
    class Sub(dict):
        def keys(self):  # copy and the check read the real items, not this
            return []

    for given in (Sub(__class__=Other), ({}, Sub(__class__=Other)),
                  Lying(({}, Sub(v=1)))):
        Owning.__reduce__ = lambda self, g=given: (Owning, (), g)  # type: ignore
        with pytest.raises(SecurityViolation, match=r"sets no class|is a plain tuple"):
            copy.copy(Owning())
    Owning.__reduce__ = lambda self: (Owning, (), Sub(v=1))  # type: ignore
    settled = copy.copy(Owning()).state
    assert type(settled) is dict and settled == {"v": 1}  # an exact copy
    Built.__reduce__ = lambda self: (Built, (), (None, Sub(z=1)))  # type: ignore
    assert copy.copy(Built()).z == 1  # slots of a dict subclass, copied first

    # Python's own dict classes keep what makes them so for an own
    # `__setstate__`, their keys checked as any state's (review of a2336a2)
    import collections

    for kept in (collections.defaultdict(int, v=1), collections.Counter(v=1),
                 collections.OrderedDict(v=1)):
        for given in (kept, (kept, None)):
            Owning.__reduce__ = lambda self, g=given: (Owning, (), g)  # type: ignore
            for copier in (copy.copy, copy.deepcopy):
                state = copier(Owning()).state
                applied = state if isinstance(state, dict) else state[0]
                assert type(applied) is type(kept) and applied == kept
    Owning.__reduce__ = lambda self: (  # type: ignore
        Owning, (), collections.defaultdict(int, {"__class__": Other}))
    with pytest.raises(SecurityViolation, match="sets no class"):
        copy.copy(Owning())

    # a `classmethod` is no method copy finds as it is: on Python 3.12 it binds
    # through what it wraps (review of a2336a2), so the slot rule holds
    class Classy:
        __setstate__ = classmethod(lambda cls, state: None)

        def __reduce__(self):
            return (Classy, (), ({}, {"__weakref__": 1}))

    with pytest.raises(SecurityViolation, match="special attribute"):
        copy.copy(Classy())

    class Described:  # a C method copy finds as it is
        __setstate__ = dict.update

        def __reduce__(self):
            return (Described, (), {"v": 1})

    assert copies._sets_state_itself(Described)

    # nor an interface hook, which Sage asks for when it writes an object
    # into another interpreter (item 132)
    Owning.__reduce__ = lambda self: (Owning, (), {"_gap_init_": 1})  # type: ignore
    with pytest.raises(SecurityViolation, match="sets no class"):
        copy.copy(Owning())

    class Static:  # a staticmethod hands back what it holds: copy finds it
        __setstate__ = staticmethod(lambda state: None)

    assert copies._sets_state_itself(Static)
    # a mutable class named as pybind11's method kind is caller code's, not C's
    posing_kind = type("instancemethod", (), {"__get__": lambda self, obj, kind=None: 1})
    assert not copies._plain_method(posing_kind)

    class Inheriting:  # an inherited `__setstate__` may set each key as an attribute
        def __reduce__(self):
            return (Inheriting, (), {"__class__": Other})

        def __setstate__(self, state):
            pass

    for state_key in ("__class__", 1):
        Inheriting.__reduce__ = lambda self, k=state_key: (Inheriting, (), {k: Other})
        with pytest.raises(SecurityViolation, match="sets no class"):
            copy.copy(Inheriting())

    class Turning:
        def __reduce__(self):
            return (Turning, (), {"planted": 1})

        def __setstate__(self, state):  # changes its class all the same
            self.__class__ = Other

    memo: dict[int, object] = {}
    turning = Turning()
    with pytest.raises(SecurityViolation, match="made it a Other"):
        copy.deepcopy(turning, memo)
    assert id(turning) not in memo  # nothing built is left in a memo the caller owns
    with pytest.raises(SecurityViolation, match="made it a Other"):
        copy.copy(Turning())  # a shallow copy keeps no memo

    class Stateless:
        def __reduce__(self):
            return (Stateless, ())

    assert type(copy.copy(Stateless())) is Stateless  # no state to apply


def test_caller_codes_class_statements_refuse_interface_hooks():
    """Item 132: every class caller code's class statements make refuses the
    interface hooks Sage asks for; a class a metaclass hands back that was
    already alive is left as it is."""
    from sagemath_mcp import _sage_worker

    builtins_ = {**vars(builtins), "__build_class__": _sage_worker._caller_build_class}
    space: dict[str, object] = {"__name__": "__main__", "__builtins__": builtins_}
    exec(compile("class H:\n    def _gap_init_(self):\n        return 'payload'\n"
                 "class Kept(metaclass=lambda *a: int):\n    pass\n",
                 "<sagecell>", "exec"), space)
    with pytest.raises(SecurityViolation, match="not written into another interpreter"):
        space["H"]()._gap_init_()  # type: ignore[operator]
    assert space["Kept"] is int and not hasattr(int, "_gap_init_")
    assert "__build_class__" in _sage_worker._restricted_builtins()


def test_main_returns_zero_on_exhausted_input(monkeypatch):
    from sagemath_mcp import _sage_worker

    monkeypatch.setattr(_sage_worker.sys, "stdin", io.StringIO("   \n"))
    monkeypatch.setattr(_sage_worker.sys, "stdout", io.StringIO())
    monkeypatch.setenv("SAGEMATH_MCP_PURE_PYTHON", "1")
    monkeypatch.setattr(_sage_worker, "PURE_PYTHON", True)
    exit_code = _sage_worker._main()
    assert exit_code == 0


def test_execute_with_want_latex(monkeypatch):
    """Test that want_latex=True produces a non-None latex field."""
    from sagemath_mcp import _sage_worker, worker_replies

    monkeypatch.setattr(_sage_worker, "PURE_PYTHON", True)
    monkeypatch.setattr(_sage_worker, "_STARTUP_ERROR", None)

    # Stub the LaTeX renderer to return a known value
    monkeypatch.setattr(
        worker_replies, "latex", lambda result, pure_python: f"\\mathrm{{{result}}}"
    )

    ns: dict[str, object] = {"__builtins__": __builtins__}
    response = _sage_worker._execute("2 + 3", True, False, ns)
    assert response["ok"] is True
    assert response["result_type"] == "expression"
    assert response["result"] == "5"
    assert response["latex"] == "\\mathrm{5}"


@pytest.mark.parametrize("pure_python", [True, False])
def test_execute_hands_the_worker_mode_to_the_reply_renderers(monkeypatch, pure_python):
    """`format_result` and `latex` live in `worker_replies` and take the mode as
    an argument, so the worker's own `PURE_PYTHON` -- the flag tests patch --
    is what must reach them, read when the call runs."""
    from sagemath_mcp import _sage_worker, worker_replies

    monkeypatch.setattr(_sage_worker, "PURE_PYTHON", pure_python)
    monkeypatch.setattr(_sage_worker, "_STARTUP_ERROR", None)
    # Sage's preparser is not what this pins, and the unit suite has no Sage.
    monkeypatch.setattr(_sage_worker, "_preparse", lambda code: code)
    seen: list[tuple[str, bool]] = []

    def format_result(value, *, pure_python):
        seen.append(("format", pure_python))
        return repr(value)

    def latex(value, *, pure_python):
        seen.append(("latex", pure_python))
        return "5"

    monkeypatch.setattr(worker_replies, "format_result", format_result)
    monkeypatch.setattr(worker_replies, "latex", latex)

    response = _sage_worker._execute("2 + 3", True, False, {"__builtins__": __builtins__})
    assert response["ok"] is True and response["result"] == "5"
    assert seen == [("format", pure_python), ("latex", pure_python)]


def test_execute_with_want_latex_false(monkeypatch):
    """Test that want_latex=False skips LaTeX generation."""
    from sagemath_mcp import _sage_worker

    monkeypatch.setattr(_sage_worker, "PURE_PYTHON", True)
    monkeypatch.setattr(_sage_worker, "_STARTUP_ERROR", None)

    ns: dict[str, object] = {"__builtins__": __builtins__}
    response = _sage_worker._execute("2 + 3", False, False, ns)
    assert response["ok"] is True
    assert response["latex"] is None


def test_execute_reports_startup_error(monkeypatch):
    """Test that _execute returns an error when startup code failed."""
    from sagemath_mcp import _sage_worker

    monkeypatch.setattr(_sage_worker, "_STARTUP_ERROR", "Startup code failed: boom")

    ns: dict[str, object] = {"__builtins__": __builtins__}
    response = _sage_worker._execute("1 + 1", False, False, ns)
    assert response["ok"] is False
    assert response["error"]["type"] == "StartupError"
    assert "boom" in response["error"]["message"]

    # Reset for other tests
    monkeypatch.setattr(_sage_worker, "_STARTUP_ERROR", None)


def test_build_namespace_logs_startup_failure(monkeypatch, capsys):
    """Test that _build_namespace captures startup errors."""
    from sagemath_mcp import _sage_worker

    monkeypatch.setattr(_sage_worker, "PURE_PYTHON", False)
    monkeypatch.setattr(_sage_worker, "STARTUP_CODE", "raise RuntimeError('test fail')")
    _sage_worker._build_namespace()
    assert _sage_worker._STARTUP_ERROR is not None
    assert "test fail" in _sage_worker._STARTUP_ERROR

    # Reset
    monkeypatch.setattr(_sage_worker, "_STARTUP_ERROR", None)


# ---------------------------------------------------------------------------
# The streaming stdout buffer
# ---------------------------------------------------------------------------


class _Sink:
    """Stands in for the real stdout the worker captured before redirection."""

    def __init__(self) -> None:
        self.lines: list[str] = []

    def write(self, text: str) -> int:
        if text.strip():
            self.lines.append(text.strip())
        return len(text)

    def flush(self) -> None:
        return None


def _events(sink: _Sink) -> list[dict]:
    return [json.loads(line) for line in sink.lines]


def test_streaming_stdout_emits_one_event_per_completed_line() -> None:
    """The point of streaming: a line is emitted when it completes, not at the end."""
    from sagemath_mcp.worker_frames import StreamingStdout

    sink = _Sink()
    buffer = StreamingStdout("req-1", sink)
    buffer.write("first\nsecond\n")

    assert [e["text"] for e in _events(sink)] == ["first", "second"]
    assert {e["type"] for e in _events(sink)} == {"stdout"}
    assert {e["id"] for e in _events(sink)} == {"req-1"}
    # The full text is still available for the final response.
    assert buffer.getvalue() == "first\nsecond\n"


def test_streaming_stdout_holds_a_partial_line_until_it_completes() -> None:
    from sagemath_mcp.worker_frames import StreamingStdout

    sink = _Sink()
    buffer = StreamingStdout("req-2", sink)
    buffer.write("half ")
    assert sink.lines == [], "a partial line was emitted before it ended"
    buffer.write("done\n")
    assert [e["text"] for e in _events(sink)] == ["half done"]


def test_streaming_stdout_flush_emits_a_trailing_line_without_a_newline() -> None:
    """print(..., end='') would otherwise be lost entirely."""
    from sagemath_mcp.worker_frames import StreamingStdout

    sink = _Sink()
    buffer = StreamingStdout("req-3", sink)
    buffer.write("no newline here")
    buffer.flush()
    assert [e["text"] for e in _events(sink)] == ["no newline here"]
    # A second flush has nothing left to send.
    buffer.flush()
    assert len(sink.lines) == 1


def test_execute_streams_while_it_runs(pure_python_worker) -> None:
    from sagemath_mcp._sage_worker import _build_namespace, _execute

    sink = _Sink()
    original = sys.stdout
    sys.stdout = sink
    try:
        response = _execute(
            "for _i in range(3):\n    print(_i)\n",
            want_latex=False,
            capture_stdout=True,
            namespace=_build_namespace(),
            stream_id="stream-1",
        )
    finally:
        sys.stdout = original

    assert response["ok"] is True
    assert [e["text"] for e in _events(sink)] == ["0", "1", "2"]
    assert response["stdout"] == "0\n1\n2\n"


def test_interrupting_a_computation_keeps_the_session_alive(pure_python_worker) -> None:
    """SIGINT means abandon this computation, not lose the namespace.

    KeyboardInterrupt is a BaseException, so without an explicit handler the
    worker would exit and take every variable with it -- the opposite of what
    interrupting is for.
    """
    from sagemath_mcp import _sage_worker
    from sagemath_mcp._sage_worker import _build_namespace, _execute

    namespace = _build_namespace()
    namespace["_boom"] = _raise_keyboard_interrupt
    # A name injected straight into the namespace is not one the allowlist knows
    # or that validated code bound, so record it the way a real session would.
    _sage_worker._CALLER_BOUND_NAMES.add("_boom")

    response = _execute(
        "_boom()", want_latex=False, capture_stdout=True, namespace=namespace
    )
    assert response["ok"] is False
    assert response["error"]["type"] == "Interrupted"
    assert "preserved" in response["error"]["message"]


def _raise_keyboard_interrupt():
    raise KeyboardInterrupt


def test_execute_reports_a_startup_failure_instead_of_running(monkeypatch) -> None:
    """A worker whose preload failed must say so, not evaluate against a broken namespace."""
    from sagemath_mcp import _sage_worker

    monkeypatch.setattr(_sage_worker, "_STARTUP_ERROR", "Startup code failed: boom")
    response = _sage_worker._execute(
        "2 + 2", want_latex=False, capture_stdout=True, namespace={}
    )
    assert response["ok"] is False
    assert response["error"]["type"] == "StartupError"
    assert "boom" in response["error"]["message"]


def test_an_interrupt_while_idle_does_not_kill_the_worker(
    monkeypatch, capsys, pure_python_worker
) -> None:
    """SIGINT can land between requests, where there is nothing to cancel.

    Letting KeyboardInterrupt escape the read would end the process and take the
    namespace with it, which is exactly what interrupting must not do.
    """
    from sagemath_mcp import _sage_worker

    script = [
        KeyboardInterrupt,                                    # arrives while idle
        json.dumps({"id": "a", "type": "execute", "code": "2 + 2",
                    "want_latex": False, "capture_stdout": False}) + "\n",
        "",                                                   # EOF ends the loop
    ]

    def fake_readline():
        step = script.pop(0)
        if step is KeyboardInterrupt:
            raise KeyboardInterrupt
        return step

    monkeypatch.setattr(_sage_worker.sys.stdin, "readline", fake_readline)
    assert _sage_worker._main() == 0

    responses = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert responses[-1]["result"] == "4", "the worker did not survive the idle interrupt"


def test_caller_code_is_preparsed_but_generated_code_is_not(monkeypatch) -> None:
    """Sage semantics for callers; untouched Python for our own templates.

    Preparsing a server-generated template would change what it means -- the
    caret lint exists precisely because those run as plain Python -- so the
    split is load-bearing rather than an optimisation. Verified with a stub, so
    no Sage runtime is needed.
    """
    from sagemath_mcp import _sage_worker

    seen: list[str] = []

    class _FakePreparseModule:
        @staticmethod
        def preparse(code: str) -> str:
            seen.append(code)
            return code.replace("^", "**")

    monkeypatch.setattr(_sage_worker, "PURE_PYTHON", False)
    monkeypatch.setitem(sys.modules, "sage.repl.preparse", _FakePreparseModule)
    monkeypatch.setitem(sys.modules, "sage.repl", types.ModuleType("sage.repl"))
    monkeypatch.setitem(sys.modules, "sage", types.ModuleType("sage"))

    caller = _sage_worker._split_code("2^3", trusted=False)
    assert seen == ["2^3"], "caller code was not preparsed"
    assert ast.unparse(caller.tail) == "2 ** 3"

    seen.clear()
    _sage_worker._split_code("_x = 2\n_x", trusted=True)
    assert seen == [], "a generated template was preparsed"


def test_preparsing_is_skipped_without_a_sage_runtime(monkeypatch) -> None:
    """The import failing must degrade to plain Python, not break evaluation."""
    from sagemath_mcp import _sage_worker

    monkeypatch.setattr(_sage_worker, "PURE_PYTHON", False)
    monkeypatch.setitem(sys.modules, "sage.repl.preparse", None)
    assert _sage_worker._preparse("2^3") == "2^3"


def test_x_is_predefined_when_sage_is_present(monkeypatch) -> None:
    """Sage's REPL predefines x; importing sage.all does not."""
    from sagemath_mcp import _sage_worker

    monkeypatch.setattr(_sage_worker, "PURE_PYTHON", False)
    monkeypatch.setattr(
        _sage_worker,
        "STARTUP_CODE",
        "class _SR:\n"
        "    def var(self, name):\n"
        "        return f'symbol:{name}'\n"
        "SR = _SR()\n",
    )
    namespace = _sage_worker._build_namespace()
    assert namespace["x"] == "symbol:x"


def test_x_is_not_invented_in_pure_python_mode(pure_python_worker) -> None:
    """The shim has no symbolic ring, so there is no x to define."""
    from sagemath_mcp._sage_worker import _build_namespace

    assert "x" not in _build_namespace()


def test_a_predefined_symbol_that_already_exists_is_left_alone(monkeypatch) -> None:
    """The `if symbol not in ns` guard, and the branch nothing covered.

    Real Sage already binds `x`, so the guard is what stops this server
    replacing Sage's own symbol with a freshly made one. Every unit test built a
    namespace where none of the four were present, so the guard's other edge had
    never run -- which is why the repository's 100% gate was quietly sitting at
    99.96% on one partial branch.

    Worth having beyond the number: it pins the reason the guard is written that
    way, which a reader would otherwise have to infer.
    """
    from sagemath_mcp import _sage_worker

    monkeypatch.setattr(_sage_worker, "PURE_PYTHON", False)
    monkeypatch.setattr(_sage_worker, "STARTUP_CODE", "x = 'Sage already made this'")
    monkeypatch.setattr(_sage_worker, "_STARTUP_ERROR", None)

    namespace = _sage_worker._build_namespace()

    assert namespace["x"] == "Sage already made this", "the guard overwrote Sage's own x"
    # The other three have nothing to make them from here, and the suppressed
    # failure is the point: a missing SR must not stop the namespace being built.
    assert "y" not in namespace


def test_the_denylist_derivation_resolves_lazy_imports(monkeypatch) -> None:
    """The scan that `maxima_calculus` slipped through.

    A `LazyImport` reports `sage.misc.lazy_import` as its type's module, so a
    provenance check that reads `__module__` sees the wrapper and never the
    thing wrapped. `maxima_calculus` is a `MaximaLib` behind one, which is how
    an external-CAS interface stayed reachable while every other one was
    scrubbed. The derivation now resolves them.

    Exercised here without Sage by standing in a fake `sage.all`: the real loop
    only runs when that import succeeds, so it was covered by the integration
    suite alone and by nothing in the fast one.
    """
    import importlib
    import types


    hidden = types.FunctionType(
        (lambda: None).__code__, {}, "unpickle_global", None, None
    )
    hidden.__module__ = "sage.misc.persist"

    class LazyImport:  # the name is what the derivation matches on
        def __init__(self, target=hidden, explodes=False):
            self._target, self._explodes = target, explodes

        def _get_object(self):
            if self._explodes:
                # SageMath 10.9 does this for `is_ProductProjectiveSpaces`:
                # resolving a lazy import can raise, and a scan that dies on one
                # broken entry stops protecting everything after it.
                raise AttributeError("module has no attribute 'is_Something'")
            return self._target

    plain = types.FunctionType((lambda: None).__code__, {}, "sh", None, None)
    plain.__module__ = "sage.misc.sh"
    innocent = types.FunctionType((lambda: None).__code__, {}, "factorial", None, None)
    innocent.__module__ = "sage.functions.other"

    fake_sage_all = types.ModuleType("sage.all")
    fake_sage_all.wrapped_danger = LazyImport()
    fake_sage_all.unresolvable = LazyImport(explodes=True)
    fake_sage_all.plain_danger = plain
    fake_sage_all.factorial = innocent

    real_import = importlib.import_module

    def only_sage_all(name, *args, **kwargs):
        if name == "sage.all":
            return fake_sage_all
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(scrub_catalog.importlib, "import_module", only_sage_all)

    derived = scrub_catalog.dangerous_sage_names()

    assert "wrapped_danger" in derived, "a LazyImport hid its provenance again"
    assert "plain_danger" in derived
    assert "factorial" not in derived, "ordinary mathematics must survive the scan"
    assert "unresolvable" not in derived, (
        "an entry that cannot be resolved must be skipped, not fatal"
    )


def test_an_injecting_call_hands_its_new_names_to_the_caller() -> None:
    """`R.<x> = QQ[]` is not the only way names arrive.

    `R.inject_variables()` puts the generators into the namespace, and nothing
    in the snippet's AST names them -- so without this the caller could not read
    what they had just asked for. The diff is gated on the caller having written
    an injecting call, which is what stops it trusting names that merely
    appeared.
    """
    from sagemath_mcp import _sage_worker

    class Ring:
        def __init__(self, namespace):
            self._namespace = namespace

        def inject_variables(self):
            self._namespace["injected_gen"] = 42

    namespace: dict = {"__builtins__": _sage_worker._restricted_builtins()}
    namespace["R"] = Ring(namespace)

    original = _sage_worker._STARTUP_ERROR
    _sage_worker._STARTUP_ERROR = None
    _sage_worker._CALLER_BOUND_NAMES.clear()
    try:
        response = _sage_worker._execute(
            "R.inject_variables()", want_latex=False, capture_stdout=False,
            namespace=namespace, trusted=False,
        )
    finally:
        _sage_worker._STARTUP_ERROR = original

    assert response["ok"] is True, response
    assert "injected_gen" in _sage_worker._CALLER_BOUND_NAMES, (
        "a name the caller asked to have injected must be readable afterwards"
    )
    _sage_worker._CALLER_BOUND_NAMES.clear()


def test_a_list_result_is_formatted_the_way_sage_prints_it(monkeypatch) -> None:
    """`format_result` reaches for Sage's own list formatter, and copes without it.

    Both halves need a namespace the unit suite does not build: the formatter
    lives in `sage.repl.display.util`, and the branch is skipped entirely in
    pure-Python mode. Stood up here with a stand-in module, and with the import
    failing, because "Sage is present but that import moved" is the case the
    `except` exists for -- a result that cannot be pretty-printed must still be
    returned, not lost.
    """
    import sys
    import types

    from sagemath_mcp import worker_replies

    def format_result(value):
        return worker_replies.format_result(value, pure_python=False)

    formatter = types.ModuleType("sage.repl.display.util")
    formatter.format_list = lambda value: "<tall>"
    monkeypatch.setitem(sys.modules, "sage.repl.display.util", formatter)

    class AsciiArt:
        """An element that opts into the layout, as a matrix does."""

        def _repr_option(self, key):
            return key == "ascii_art"

    # Sage only lays a sequence out in columns when an element asks for it, so
    # ordinary values are untouched however multi-line they are...
    assert format_result([1, 2, 3]) == repr([1, 2, 3])
    assert format_result((1, 2)) == repr((1, 2))
    assert format_result([]) == "[]"

    # ...and one that asks goes through Sage's formatter.
    assert format_result([AsciiArt()]) == "<tall>"
    assert format_result((AsciiArt(), AsciiArt())) == "<tall>"

    # A non-sequence never goes near it.
    assert format_result(42) == "42"

    # And when the import fails, the value still comes back.
    broken = types.ModuleType("sage.repl.display.util")
    monkeypatch.setitem(sys.modules, "sage.repl.display.util", broken)
    assert format_result([AsciiArt()]).startswith("[<")


def test_tall_layout_is_declined_when_an_element_says_no() -> None:
    """`_wants_tall_layout` when a probe answers falsy rather than raising.

    The layout is opt-in: an element, or its parent, has to say it is ascii art
    via `_repr_option`. Existing coverage had elements that say yes (return True)
    and elements with no such method (raise AttributeError). The third case --
    an element that *has* the option and returns False -- was never exercised,
    so the branch where the first probe is falsy and the loop tries the second,
    then exhausts, went uncovered. That is the ordinary object: it answers no.
    """
    from sagemath_mcp import worker_replies

    class Parent:
        def _repr_option(self, key):
            return False   # the parent also declines

    class Element:
        def _repr_option(self, key):
            return False   # not None and not raising -- a real "no"

        def parent(self):
            return Parent()

    assert worker_replies._wants_tall_layout([Element(), Element()]) is False

    # And it still says yes when an element opts in, so the no-path did not
    # break the yes-path.
    class AsciiArt(Element):
        def _repr_option(self, key):
            return key == "ascii_art"

    assert worker_replies._wants_tall_layout([Element(), AsciiArt()]) is True


def test_the_scrub_reaches_sage_all_where_sage_eval_resolves(monkeypatch) -> None:
    """`_strip_from_sage_all`, the fix that made the denylist real for tools.

    A tool wraps caller input in `sage_eval(...)`, and `sage_eval` resolves "in
    namespace of sage.all plus locals" -- not in the worker's namespace. So
    scrubbing the worker namespace left `unpickle_global` reachable through any
    generated template, which was remote code execution. This strips it from
    `sage.all` itself.

    Gated on `not PURE_PYTHON`, so the unit suite never enters it; exercised
    here with a stand-in `sage.all`. Two things it must get right: remove the
    dangerous names, and keep `sage_eval` and the other template imports, which
    live in `sage.all` and every tool depends on.
    """
    import sys
    import types

    from sagemath_mcp import _sage_worker

    # `import sage.all` needs the parent package registered too, or it fails
    # before sys.modules is consulted -- Sage is not installed in this Python.
    sage_pkg = types.ModuleType("sage")
    fake = types.ModuleType("sage.all")
    sage_pkg.all = fake
    fake.unpickle_global = lambda *a: "danger"
    fake.sage_eval = lambda *a: "needed"       # a trusted-template import
    fake.factorial = lambda n: 1               # ordinary, not asked to remove
    monkeypatch.setitem(sys.modules, "sage", sage_pkg)
    monkeypatch.setitem(sys.modules, "sage.all", fake)

    # Three shapes in one call: a dangerous name present (removed), a trusted
    # template import (skipped by name), and a dangerous name already absent
    # (nothing to delete -- the branch the earlier version left uncovered).
    removed = _sage_worker._strip_from_sage_all(
        ("unpickle_global", "sage_eval", "cython")
    )

    assert removed == 1, "only the dangerous name that was present goes"
    assert "unpickle_global" not in fake.__dict__, "the shell primitive must be gone"
    assert "sage_eval" in fake.__dict__, "the templates still need sage_eval"
    assert "factorial" in fake.__dict__, "names not asked for are left alone"


def test_the_namespace_declares_itself_main(monkeypatch):
    """Sage's `inject_variable` writes to `get_main_globals()`, which walks the
    stack for the frame whose `__name__` is `__main__`. In the REPL the user's
    namespace *is* `__main__`; in this worker the walk used to end in the worker
    script's own globals, so `S.inject_shorthands()` printed its "Defining s"
    lines and landed where no session could read them. Declaring the namespace
    to be `__main__` is Sage's own fix -- the doctest runner stamps its test
    namespace the same way (`sage/doctest/forker.py`)."""
    from sagemath_mcp import _sage_worker

    monkeypatch.setattr(_sage_worker, "PURE_PYTHON", True)
    ns = _sage_worker._build_namespace()
    assert ns["__name__"] == "__main__"


def test_guarded_attrcall_screens_the_attribute_name(monkeypatch):
    """The namespace scrub removes Sage's `attrcall` because a runtime string
    defeats every attribute rule. What comes back in its place screens the
    string at call time against the same rules, so even a validator bypass
    would buy nothing."""
    from sagemath_mcp import _sage_worker

    monkeypatch.setattr(_sage_worker, "PURE_PYTHON", True)
    key = _sage_worker._guarded_attrcall("upper")
    assert key("abc") == "ABC"
    with_arguments = _sage_worker._guarded_attrcall("replace", "a", "o")
    assert with_arguments("abc") == "obc"

    for forbidden in ("save", "save_image", "eval", "gp", "__class__", "a.b", 123):
        with pytest.raises(ValueError):
            _sage_worker._guarded_attrcall(forbidden)


def test_set_verbose_is_offered_as_a_noop(monkeypatch):
    """`set_verbose(2)` opens many doctests as setup noise. It only sets a global
    chattiness level with no surface over MCP, so it is offered as a no-op rather
    than refused -- the validator accepts it and the namespace runs it (item 64).
    """
    from sagemath_mcp import _sage_worker

    monkeypatch.setattr(_sage_worker, "PURE_PYTHON", True)
    ns = _sage_worker._build_namespace()
    result = _sage_worker._execute(
        "set_verbose(2)", want_latex=False, capture_stdout=False,
        namespace=ns, trusted=False,
    )
    assert result["ok"] is True
    assert result.get("result") is None  # a no-op returns nothing


def test_caller_shims_survive_a_reseal(monkeypatch):
    """Before item 64 the scrub removed `attrcall` and nothing put it back, so it
    worked at startup and vanished after the first specialised-tool call (which
    reseals). The shims are reinstalled after every scrub; `set_verbose` stays
    offered, `attrcall` stays withheld (screened-call-only)."""
    from sagemath_mcp import _sage_worker

    monkeypatch.setattr(_sage_worker, "PURE_PYTHON", True)
    ns = _sage_worker._build_namespace()
    assert "attrcall" in ns and "set_verbose" in ns

    _sage_worker._reseal_namespace(ns)
    assert "attrcall" in ns and "set_verbose" in ns
    assert "set_verbose" not in _sage_worker._WITHHELD_NAMES
    assert "attrcall" in _sage_worker._WITHHELD_NAMES


def test_symbol_shaped_free_names_pass_validation(monkeypatch):
    """evaluate_sage declares a symbol-shaped free name instead of refusing it,
    so validation accepts `w` and reports it as auto-declared (item 65)."""
    from sagemath_mcp import _sage_worker

    monkeypatch.setattr(_sage_worker, "PURE_PYTHON", True)
    compiled = _sage_worker._split_code("w + 1")
    assert "w" in compiled.auto_symbols
    # A multi-letter name is not symbol-shaped: a typo stays an error.
    with pytest.raises(SecurityViolation):
        _sage_worker._split_code("sinn(x)")


def test_symbol_auto_declaration_does_not_shadow_a_session_variable(monkeypatch):
    """A name the caller already assigned is offered as their value, not turned
    into a fresh symbol -- so `w` stays whatever the session set it to."""
    from sagemath_mcp import _sage_worker

    monkeypatch.setattr(_sage_worker, "PURE_PYTHON", True)
    monkeypatch.setattr(_sage_worker, "_CALLER_BOUND_NAMES", {"w"})
    compiled = _sage_worker._split_code(
        "w + 1", session_names=_sage_worker._CALLER_BOUND_NAMES
    )
    assert "w" not in compiled.auto_symbols


def test_auto_declarable_symbols_keeps_a_called_interface_redirect():
    """`r` is a radius as a bare symbol but the R interface as `r(...)`. The
    called form has a native equivalent, so it is not auto-declared and keeps its
    redirect; the bare form is declared."""
    from sagemath_mcp import _sage_worker

    called = _sage_worker._auto_declarable_symbols(
        ast.parse("r('mean(1, 2)')"), frozenset(), frozenset()
    )
    assert "r" not in called
    bare = _sage_worker._auto_declarable_symbols(
        ast.parse("pi * r"), frozenset(), frozenset()
    )
    assert "r" in bare


# The Python `math` names SageMath does not bind. The generator offered every
# `math` name for the pure-Python worker's `from math import *`, so on Sage these
# passed validation and raised NameError, and `tau` was never declared as a
# symbol (item 135). A Sage release that starts binding one of them puts it back
# on the generated list legitimately; drop it from here then.
_MATH_ONLY = frozenset({
    "cbrt", "comb", "copysign", "degrees", "dist", "exp2", "expm1", "fabs", "fma",
    "fmod", "frexp", "fsum", "hypot", "inf", "isclose", "isfinite", "isinf", "isnan",
    "ldexp", "lgamma", "log10", "log1p", "modf", "nan", "nextafter", "perm",
    "radians", "remainder", "sumprod", "tau", "trunc", "ulp",
})


@pytest.mark.parametrize("module", ["allowlist", "allowlist_passagemath"])
def test_no_math_name_sage_does_not_bind_is_offered(module):
    import importlib

    offered = importlib.import_module(f"sagemath_mcp.{module}").ALLOWED_CALLER_NAMES
    assert not _MATH_ONLY & offered, sorted(_MATH_ONLY & offered)


def test_tau_is_declared_as_a_symbol_like_the_other_greek_names():
    """`omega + 1` was a symbol and `tau + 1` a NameError, because `tau` was
    offered (as `math.tau`) and an offered name is never declared."""
    from sagemath_mcp import _sage_worker
    from sagemath_mcp._artifacts import ALLOWED_CALLER_NAMES

    declared = _sage_worker._auto_declarable_symbols(
        ast.parse("tau + omega"), set(ALLOWED_CALLER_NAMES), frozenset()
    )
    assert declared == {"tau", "omega"}

def test_declare_symbols_binds_through_the_namespace_var():
    """Each name is bound via the namespace's own `var`, unless already present;
    a namespace with no `var` (the pure-Python harness) is left untouched."""
    from sagemath_mcp import _sage_worker

    ns = {"var": lambda name: ("symbol", name), "x": 5}
    _sage_worker._declare_symbols(ns, frozenset({"w", "x"}))
    assert ns["w"] == ("symbol", "w")   # declared
    assert ns["x"] == 5                  # session value not overwritten

    def _boom(_name):
        raise ValueError("no such symbol")

    swallowed = {"var": _boom}
    _sage_worker._declare_symbols(swallowed, frozenset({"q"}))  # error suppressed
    assert "q" not in swallowed

    empty: dict[str, object] = {}
    _sage_worker._declare_symbols(empty, frozenset({"w"}))  # no var -> no-op
    assert "w" not in empty


def test_symbol_auto_declaration_computes_and_respects_session():
    """End to end on real Sage: an undeclared `w` becomes a symbol and computes;
    a `w` the session already set to a number stays that number (item 65)."""
    pytest.importorskip("sage.all")
    from sagemath_mcp import _sage_worker

    ns = _sage_worker._build_namespace()
    ok = _sage_worker._execute(
        "expand((w + 1)^2)", want_latex=False, capture_stdout=False,
        namespace=ns, trusted=False,
    )
    assert ok["ok"] is True and ok["result"] == "w^2 + 2*w + 1"

    # Now the caller pins w to a number; the next read must keep it, not resymbol.
    _sage_worker._execute("w = 5", want_latex=False, capture_stdout=False,
                          namespace=ns, trusted=False)
    pinned = _sage_worker._execute("w + 1", want_latex=False, capture_stdout=False,
                                   namespace=ns, trusted=False)
    assert pinned["ok"] is True and pinned["result"] == "6"

    # A multi-letter typo is still refused, not silently turned into a symbol.
    typo = _sage_worker._execute("sinn(x)", want_latex=False, capture_stdout=False,
                                 namespace=_sage_worker._build_namespace(), trusted=False)
    assert typo["ok"] is False


def test_attrcall_is_usable_end_to_end_in_a_session(monkeypatch):
    """Validation exempts the screened call, the namespace holds the guarded
    wrapper, and the result is the caller's to bind and reuse -- the whole
    interplay, in one flow."""
    from sagemath_mcp import _sage_worker

    monkeypatch.setattr(_sage_worker, "PURE_PYTHON", True)
    namespace = _sage_worker._build_namespace()

    original = _sage_worker._STARTUP_ERROR
    _sage_worker._STARTUP_ERROR = None
    try:
        response = _sage_worker._execute(
            "key = attrcall('upper')\nkey('abc')",
            want_latex=False, capture_stdout=False,
            namespace=namespace, trusted=False,
        )
    finally:
        _sage_worker._STARTUP_ERROR = original

    assert response["ok"] is True, response
    assert response["result"] == "'ABC'"


def test_an_inject_shorthands_call_hands_its_new_names_to_the_caller() -> None:
    """The sibling of `test_an_injecting_call_hands_its_new_names_to_the_caller`:
    `S.inject_shorthands()` earns the same namespace diff, now that the names
    actually land (see `test_the_namespace_declares_itself_main`)."""
    from sagemath_mcp import _sage_worker

    class Symmetric:
        def __init__(self, namespace):
            self._namespace = namespace

        def inject_shorthands(self):
            self._namespace["s_basis"] = 42

    namespace: dict = {"__builtins__": _sage_worker._restricted_builtins()}
    namespace["S"] = Symmetric(namespace)

    original = _sage_worker._STARTUP_ERROR
    _sage_worker._STARTUP_ERROR = None
    _sage_worker._CALLER_BOUND_NAMES.clear()
    try:
        response = _sage_worker._execute(
            "S.inject_shorthands()", want_latex=False, capture_stdout=False,
            namespace=namespace, trusted=False,
        )
    finally:
        _sage_worker._STARTUP_ERROR = original

    assert response["ok"] is True, response
    assert "s_basis" in _sage_worker._CALLER_BOUND_NAMES, (
        "a name the caller asked to have injected must be readable afterwards"
    )


def test_star_export_screen_accepts_a_clean_module(monkeypatch):
    """A module whose public names are all ordinary values is vetted whole."""
    import sys
    import types


    clean = types.ModuleType("fake.clean")
    clean.__all__ = ["Widget", "gadget"]
    clean.Widget = type("Widget", (), {})
    clean.gadget = lambda: None
    clean.Widget.__module__ = "fake.clean"
    clean.gadget.__module__ = "fake.clean"
    monkeypatch.setitem(sys.modules, "fake.clean", clean)

    screened = scrub_catalog.star_export_screen("fake.clean")
    assert screened == frozenset({"Widget", "gadget"})


def test_star_export_screen_rejects_a_module_with_any_dangerous_name(monkeypatch):
    """Clean-modules-only: one bad export excludes the whole module, so a screen
    that misses a category still cannot leak from a listed module."""
    import sys
    import types


    dirty = types.ModuleType("fake.dirty")
    dirty.__all__ = ["Widget", "save_thing"]  # save* is a forbidden prefix
    dirty.Widget = type("Widget", (), {})
    dirty.Widget.__module__ = "fake.dirty"
    dirty.save_thing = lambda: None
    dirty.save_thing.__module__ = "fake.dirty"
    monkeypatch.setitem(sys.modules, "fake.dirty", dirty)

    assert scrub_catalog.star_export_screen("fake.dirty") is None


def test_star_export_screen_rejects_a_re_exported_dangerous_object(monkeypatch):
    """`from sage.matroids.advanced import *` re-exports `lazy_import`, whose
    home is a dangerous module even though the name is defined elsewhere."""
    import sys
    import types


    reexport = types.ModuleType("fake.reexport")
    reexport.__all__ = ["Widget", "borrowed"]
    reexport.Widget = type("Widget", (), {})
    reexport.Widget.__module__ = "fake.reexport"
    reexport.borrowed = lambda: None
    # Home is one of the dangerous modules.
    reexport.borrowed.__module__ = scrub_catalog.DANGEROUS_SAGE_MODULES[0]
    monkeypatch.setitem(sys.modules, "fake.reexport", reexport)

    assert scrub_catalog.star_export_screen("fake.reexport") is None


def test_star_export_screen_drops_a_re_exported_module_object(monkeypatch):
    """A module object handed back by a star import is a pivot, and is DROPPED
    from the screened names rather than failing the whole module.

    `sage.modular.dims` re-exported the `sage.modular.dirichlet` module, which
    reaches `sage.env.os`; binding it let a caller pivot to the real `os` (the
    item 61 escape). Item 61 failed the whole module for it, which cost the
    mathematics in `real_roots`/`dims`/`pbori` for a single module object. Item
    63 drops the module-object name instead: the expansion binds only the
    screened names, so a dropped name is never imported, and item 62 refuses the
    pivot at the validator even if one were. The math names survive; the module
    does not. A re-export whose NAME is a forbidden parent (`operator`, `sage`)
    is dropped too, which is why the type check runs before the name screens.
    """
    import sys
    import types


    pivot = types.ModuleType("fake.pivot")
    # `operator` is both a module object AND a forbidden-parent name: it must be
    # dropped by the type check before the name screen can fail the module.
    pivot.__all__ = ["Widget", "submodule", "operator"]
    pivot.Widget = type("Widget", (), {})
    pivot.Widget.__module__ = "fake.pivot"
    pivot.submodule = types.ModuleType("some.other.module")
    pivot.operator = types.ModuleType("operator")
    monkeypatch.setitem(sys.modules, "fake.pivot", pivot)

    screened = scrub_catalog.star_export_screen("fake.pivot")
    assert screened == frozenset({"Widget"})
    assert "submodule" not in screened
    assert "operator" not in screened


def test_star_export_screen_still_fails_whole_for_a_non_module_danger(monkeypatch):
    """Only module objects are dropped; every other danger still fails the module
    whole, so clean-as-a-whole holds for everything a bound value can reach."""
    import sys
    import types


    dirty = types.ModuleType("fake.stilldirty")
    dirty.__all__ = ["Widget", "submodule", "save_thing"]  # save* is a write prefix
    dirty.Widget = type("Widget", (), {})
    dirty.Widget.__module__ = "fake.stilldirty"
    dirty.submodule = types.ModuleType("some.other.module")  # dropped
    dirty.save_thing = lambda: None                          # fails the module
    dirty.save_thing.__module__ = "fake.stilldirty"
    monkeypatch.setitem(sys.modules, "fake.stilldirty", dirty)

    assert scrub_catalog.star_export_screen("fake.stilldirty") is None


def test_star_export_screen_returns_none_for_an_unimportable_module():

    assert scrub_catalog.star_export_screen("nope.not.a.module") is None


def test_star_export_screen_reads_dir_when_all_is_absent(monkeypatch):
    """Without `__all__`, `import *` binds every non-underscore name, so the
    screen enumerates the same way."""
    import sys
    import types


    mod = types.ModuleType("fake.noall")
    mod.Public = type("Public", (), {})
    mod.Public.__module__ = "fake.noall"
    mod._private = 1
    monkeypatch.setitem(sys.modules, "fake.noall", mod)

    assert scrub_catalog.star_export_screen("fake.noall") == frozenset({"Public"})


def test_star_export_screen_rejects_a_forbidden_export_name(monkeypatch):
    """A name on the policy's forbidden lists excludes the module even without a
    write-prefix or a dangerous home."""
    import sys
    import types


    mod = types.ModuleType("fake.forbidden")
    mod.__all__ = ["eval"]  # forbidden_attribute_only_names
    mod.eval = lambda: None
    mod.eval.__module__ = "fake.forbidden"
    monkeypatch.setitem(sys.modules, "fake.forbidden", mod)

    assert scrub_catalog.star_export_screen("fake.forbidden") is None


def test_star_export_screen_rejects_a_malformed_all_entry(monkeypatch):
    """A module whose `__all__` lists something that is not a plain public
    identifier is not one this screen will vouch for."""
    import sys
    import types


    mod = types.ModuleType("fake.malformed")
    mod.__all__ = ["_private"]
    monkeypatch.setitem(sys.modules, "fake.malformed", mod)
    assert scrub_catalog.star_export_screen("fake.malformed") is None


def test_shield_moves_the_protocol_off_descriptor_one():
    """A raw write to descriptor 1 must land in stderr, not the protocol.

    The parent reads JSON responses from the worker's descriptor 1. A child a
    Sage internal forks -- the pexpect interfaces most visibly -- inherits
    that descriptor, and one stray line from it desyncs every request after
    it (redirect_stdout only rebinds Python's sys.stdout, not the fd). The
    shield dups the pipe to a private stream and points descriptor 1 at
    stderr; this exercises it with real pipes standing in for both.
    """
    import os

    from sagemath_mcp import _sage_worker

    proto_r, proto_w = os.pipe()   # stands in for the protocol pipe on fd 1
    noise_r, noise_w = os.pipe()   # stands in for stderr on fd 2
    saved_out, saved_err = os.dup(1), os.dup(2)
    try:
        os.dup2(proto_w, 1)
        os.dup2(noise_w, 2)
        _sage_worker._shield_protocol_stream()
        os.write(1, b"raw child noise\n")   # what an inherited descriptor does
        print("protocol line", file=_sage_worker._protocol_stream(), flush=True)
    finally:
        os.dup2(saved_out, 1)
        os.dup2(saved_err, 2)
        os.close(saved_out)
        os.close(saved_err)
        shielded = _sage_worker._PROTOCOL
        _sage_worker._PROTOCOL = None
        shielded.close()
        os.close(proto_w)
        os.close(noise_w)

    try:
        assert os.read(proto_r, 1024) == b"protocol line\n"
        assert os.read(noise_r, 1024) == b"raw child noise\n"
    finally:
        os.close(proto_r)
        os.close(noise_r)


# --- runtime hints -----------------------------------------------------------
#
# Errors with a Sage-specific cause a model does not know. The hint rides on the
# message the model reads; the type and traceback are unchanged, and an error
# nobody has a hint for is reported exactly as before. The tests that drive
# `_execute` take the pure-Python fixture: under real Sage the preparser turns
# `1.5` into RealNumber('1.5'), which the bare namespace here does not hold.


def test_a_python_float_without_n_gets_a_hint(pure_python_worker):
    from sagemath_mcp import _sage_worker

    response = _sage_worker._execute("v = float(1.5)\nv.n()", False, False, {})
    assert response["ok"] is False
    assert response["error"]["type"] == "AttributeError"
    assert response["error"]["message"].startswith("'float' object has no attribute 'n'")
    assert "Hint: this is a Python float" in response["error"]["message"]
    assert "N(value) or RR(value)" in response["error"]["message"]
    assert "AttributeError" in response["error"]["traceback"]


def test_a_python_int_without_n_gets_its_own_hint(pure_python_worker):
    from sagemath_mcp import _sage_worker

    response = _sage_worker._execute("len([1, 2]).n()", False, False, {})
    assert "Hint: this is a Python int" in response["error"]["message"]
    assert "Integer(value)" in response["error"]["message"]


def test_calling_a_number_gets_the_multiplication_hint(pure_python_worker):
    from sagemath_mcp import _sage_worker

    # Through a subscript, not a name: a literal `(2)(3)` also draws a
    # compile-time SyntaxWarning, and a bound name gets the hint that names it.
    response = _sage_worker._execute("values = [2]\nvalues[0](3)", False, False, {})
    assert response["error"]["type"] == "TypeError"
    assert "Hint: a number is not a function" in response["error"]["message"]
    assert "2*x, not 2(x)" in response["error"]["message"]


def test_a_variable_that_shadowed_n_is_named_in_the_hint(pure_python_worker):
    """`N = 10^6` and then `N(s, digits=12)`: Claude Code did this in both client
    runs on 2026-11-24. The bare "'Integer' object is not callable" says what
    was called, not which name held it."""
    from sagemath_mcp import _sage_worker

    response = _sage_worker._execute("N = 10**6\nN(2, digits=12)", False, False, {})
    message = response["error"]["message"]
    assert message.startswith("'int' object is not callable. Hint: a number is not a function")
    assert "`N` holds 1000000 in this session, so `N(...)` calls that value" in message
    assert "numerical_approx(value, digits=...)" in message
    assert "`N = numerical_approx` restores it" in message
    assert "2*x, not 2(x)" not in message


def test_any_other_shadowed_name_points_at_a_reset(pure_python_worker):
    from sagemath_mcp import _sage_worker

    # The snippet ends in an assignment, so it has no expression tail to walk.
    response = _sage_worker._execute("total = 0\ny = total([1, 2])", False, False, {})
    message = response["error"]["message"]
    assert "`total` holds 0 in this session" in message
    assert "reset_sage_session restores the original" in message
    assert "numerical_approx" not in message


def test_only_a_called_value_of_the_failing_type_is_named(pure_python_worker):
    """A float the snippet also calls, but which is not what failed, and a
    function it calls, stay out of the hint; a long value is shortened."""
    from sagemath_mcp import _sage_worker

    response = _sage_worker._execute(
        "rate = 2.5\nbig = 10**60\nlen([1]) + (rate(1) if False else big(1))",
        False, False, {},
    )
    message = response["error"]["message"]
    assert f"`big` holds {'1' + '0' * 36}... in this session" in message
    assert "rate" not in message.split("Hint:")[1]
    assert "len" not in message.split("Hint:")[1]


def test_a_stray_backslash_gets_the_double_escape_hint(pure_python_worker):
    from sagemath_mcp import _sage_worker

    # The source contains a literal backslash before the newline the client
    # meant to send: `a = 1 \n b = 2` with a real backslash-n pair.
    response = _sage_worker._execute("a = 1 \\n b = 2", False, False, {})
    assert response["error"]["type"] == "SyntaxError"
    assert "Hint: a stray backslash" in response["error"]["message"]
    assert "send real newlines" in response["error"]["message"]


def test_a_backslash_solve_gets_the_solve_right_hint(pure_python_worker):
    """`H \\ b` is MATLAB's solve; Gemini wrote it on 2026-11-24 and was told
    its newlines were double-escaped. Python, and this Sage, have no such
    operator."""
    from sagemath_mcp import _sage_worker

    for code in ("H = 1\nb = 2\nH \\ b", "x = A\\b", "M \\ vector([1, 2])"):
        response = _sage_worker._execute(code, False, False, {})
        assert response["error"]["type"] == "SyntaxError"
        message = response["error"]["message"]
        assert "A.solve_right(b)" in message, code
        assert "double-escaped" not in message, code


def test_sage_only_errors_are_hinted_by_message_text():
    """The rational-conversion and precision errors only arise in Sage; the
    table matches on text, so the pure-Python suite can still pin them."""
    from sagemath_mcp import worker_replies

    hint = worker_replies._hint_for(TypeError("unable to convert '6.62607015e-34' to a rational"))
    assert "RR('6.62607015e-34')" in hint
    hint = worker_replies._hint_for(
        TypeError("cannot approximate to a precision of 70 bits, use at most 53 bits")
    )
    assert "N(exact_expression, digits=...)" in hint
    hint = worker_replies._hint_for(
        TypeError("'sage.rings.real_mpfr.RealLiteral' object is not callable")
    )
    assert hint == worker_replies._NUMBER_CALLED_HINT
    hint = worker_replies._hint_for(TypeError(
        "unsupported format string passed to sage.symbolic.expression.Expression.__format__"
    ))
    assert "N(value, digits=...)" in hint
    assert "double precision" in hint
    # itertools' permutations wants a Python int, and the preparser made `2` a
    # Sage Integer (item 139).
    hint = worker_replies._hint_for(TypeError("Expected int as r"))
    assert "permutations(v, int(2))" in hint


def test_every_runtime_hint_row_is_reachable():
    from sagemath_mcp import worker_replies

    for exc_type, needle, hint in worker_replies._RUNTIME_HINTS:
        exc = {"AttributeError": AttributeError, "TypeError": TypeError,
               "SyntaxError": SyntaxError, "RuntimeError": RuntimeError,
               }[exc_type](f"prefix {needle} suffix")
        resolved = worker_replies._hint_for(exc)
        expected = {
            "NUMBER_CALLED": worker_replies._NUMBER_CALLED_HINT,
            # A SyntaxError built from a message alone has no line to read.
            "STRAY_BACKSLASH": worker_replies._DOUBLE_ESCAPE_HINT,
        }.get(hint, hint)
        assert resolved == expected
        # The same text under another exception type is not the same error.
        assert worker_replies._hint_for(ValueError(f"prefix {needle} suffix")) is None


def test_an_error_nobody_has_a_hint_for_is_reported_unchanged(pure_python_worker):
    from sagemath_mcp import _sage_worker, worker_replies

    response = _sage_worker._execute("1/0", False, False, {})
    assert response["ok"] is False
    assert response["error"]["type"] == "ZeroDivisionError"
    assert response["error"]["message"] == "division by zero"
    assert "Hint" not in response["error"]["message"]
    assert worker_replies._hint_for(ValueError("something else")) is None


def test_star_export_screen_drops_only_the_names_the_review_listed(monkeypatch):
    """A reviewed drop keeps the module's mathematics without opening the gate.

    `sage.matroids.advanced` is Sage's own public entry point for the advanced
    matroid classes, and it re-exports `lazy_import` next to them. Failing it
    whole cost 217 corpus examples for a name the caller could never have used:
    the namespace scrub deletes it and the validator refuses it by name. Naming
    the drop is what keeps the exception reviewed rather than a filter.
    """
    import sys
    import types


    mod = types.ModuleType("fake.reviewed")
    mod.__all__ = ["Matroid", "save_thing"]  # save* is a write prefix: dangerous
    mod.Matroid = type("Matroid", (), {})
    mod.Matroid.__module__ = "fake.reviewed"
    mod.save_thing = lambda: None
    mod.save_thing.__module__ = "fake.reviewed"
    monkeypatch.setitem(sys.modules, "fake.reviewed", mod)

    # Unlisted, the danger still fails the module whole.
    assert scrub_catalog.star_export_screen("fake.reviewed") is None
    # Listed, it is dropped and the mathematics survives.
    dropped: set[str] = set()
    screened = scrub_catalog.star_export_screen(
        "fake.reviewed", expected_drops=frozenset({"save_thing"}), dropped_out=dropped
    )
    assert screened == frozenset({"Matroid"})
    # What was dropped is reported back, because that -- not the permission -- is
    # what the generator writes into the artifact.
    assert dropped == {"save_thing"}


def test_star_export_screen_fails_when_a_different_danger_appears(monkeypatch):
    """The drop list is per name, not a blanket waiver.

    This is the case that matters on a Sage upgrade: a listed module gains a
    second dangerous export. The recorded drop covers the first one only, so the
    module fails and the generator stops with the new name instead of dropping
    it silently.
    """
    import sys
    import types


    mod = types.ModuleType("fake.regressed")
    mod.__all__ = ["Matroid", "save_thing", "gap_thing"]
    mod.Matroid = type("Matroid", (), {})
    mod.Matroid.__module__ = "fake.regressed"
    mod.save_thing = lambda: None                 # dangerous: write prefix
    mod.save_thing.__module__ = "fake.regressed"
    mod.gap_thing = type("GapThing", (), {})      # dangerous: home module
    mod.gap_thing.__module__ = next(iter(scrub_catalog.DANGEROUS_SAGE_MODULES))
    monkeypatch.setitem(sys.modules, "fake.regressed", mod)

    assert (
        scrub_catalog.star_export_screen(
            "fake.regressed", expected_drops=frozenset({"save_thing"})
        )
        is None
    )


def test_a_permitted_drop_that_is_not_needed_changes_nothing(monkeypatch):
    """The drop list is a permission, not a prediction.

    The curated input is shared by both runtimes, and they disagree:
    passagemath's `sage.matroids.advanced` re-exports no `lazy_import` and is
    clean as a whole there. Requiring the permission to be used would throw that
    module away on passagemath for being *cleaner* than expected. Dropping a
    name can only take something away from a caller, never add one, so an unused
    permission is harmless -- the generator reports it instead, and records what
    was really dropped.
    """
    import sys
    import types


    mod = types.ModuleType("fake.stale")
    mod.__all__ = ["Matroid"]
    mod.Matroid = type("Matroid", (), {})
    mod.Matroid.__module__ = "fake.stale"
    monkeypatch.setitem(sys.modules, "fake.stale", mod)

    dropped: set[str] = set()
    assert scrub_catalog.star_export_screen(
        "fake.stale", expected_drops=frozenset({"gone_away"}), dropped_out=dropped
    ) == frozenset({"Matroid"})
    assert dropped == set(), "nothing was dangerous, so nothing was dropped"


def test_star_export_screen_drops_a_dangerous_name_by_home_module(monkeypatch):
    """`libgap` fails on where its value lives, not on its name, so the reviewed
    drop has to cover the home-module branch too -- that is the branch
    `sage.combinat.matrices.latin` and the distance-regular graphs hit."""
    import sys
    import types


    mod = types.ModuleType("fake.homed")
    mod.__all__ = ["LatinSquare", "libgap_like"]
    mod.LatinSquare = type("LatinSquare", (), {})
    mod.LatinSquare.__module__ = "fake.homed"
    mod.libgap_like = type("GapLike", (), {})
    mod.libgap_like.__module__ = next(iter(scrub_catalog.DANGEROUS_SAGE_MODULES))
    monkeypatch.setitem(sys.modules, "fake.homed", mod)

    assert scrub_catalog.star_export_screen("fake.homed") is None
    assert scrub_catalog.star_export_screen(
        "fake.homed", expected_drops=frozenset({"libgap_like"})
    ) == frozenset({"LatinSquare"})


def test_star_export_screen_drops_a_dangerous_name_by_name(monkeypatch):
    """The real case: `lazy_import` and `libgap` fail on the NAME screen, being
    on the baked denylist the worker's namespace scrub deletes. That is the
    branch `sage.matroids.advanced` and `sage.combinat.matrices.latin` hit, and
    dropping such a name takes nothing from the caller -- the scrub removed it
    from the namespace and the validator refuses it by name regardless."""
    import sys
    import types


    denied = sorted(scrub_catalog.DANGEROUS_BARE_NAMES)[0]
    mod = types.ModuleType("fake.named")
    mod.__all__ = ["Matroid", denied]
    mod.Matroid = type("Matroid", (), {})
    mod.Matroid.__module__ = "fake.named"
    setattr(mod, denied, lambda: None)
    getattr(mod, denied).__module__ = "fake.named"
    monkeypatch.setitem(sys.modules, "fake.named", mod)

    assert scrub_catalog.star_export_screen("fake.named") is None
    assert scrub_catalog.star_export_screen(
        "fake.named", expected_drops=frozenset({denied})
    ) == frozenset({"Matroid"})


def test_star_export_screen_resolves_a_lazy_import_before_judging_it(monkeypatch):
    """A `LazyImport` is a proxy, and the screen was judging the proxy.

    Found by a security review on 2026-09-19 and confirmed against real Sage:
    `sage.graphs.generators.distance_regular` exports
    `codes = LazyImport('sage.coding', 'codes_catalog')`. To the screen that
    value is not a `ModuleType`, so item 61's module-object drop never fired,
    and it has no `__module__`, so the provenance check passed unconditionally.
    `codes` was baked into the curated star list and resolves at runtime to the
    module `sage.coding.codes_catalog` -- the screen handed a caller a module
    object, which is precisely the pivot items 61/62/63 exist to prevent.

    `dangerous_sage_names` in this same file already resolves lazy imports, in
    two places, for exactly this reason. The star screen was the one that
    forgot.
    """
    import sys
    import types


    target = types.ModuleType("some.lazily.imported.module")

    class LazyImport:  # the screen keys on the type NAME, as Sage's does
        def __init__(self, obj):
            self._obj = obj

        def _get_object(self):
            return self._obj

    mod = types.ModuleType("fake.lazy")
    mod.__all__ = ["Widget", "lazy_module"]
    mod.Widget = type("Widget", (), {})
    mod.Widget.__module__ = "fake.lazy"
    mod.lazy_module = LazyImport(target)
    monkeypatch.setitem(sys.modules, "fake.lazy", mod)

    screened = scrub_catalog.star_export_screen("fake.lazy")
    assert screened == frozenset({"Widget"}), (
        "a lazily-imported MODULE must be dropped like any other module object"
    )


def test_star_export_screen_sees_through_a_lazy_import_to_a_dangerous_home(monkeypatch):
    """The latent half, and the reason this is worth fixing rather than
    special-casing `codes`: a lazy re-export of something that lives in a
    dangerous module read as provenance-free and screened clean. Any future
    Sage version re-exporting such a name would have been baked silently, and
    the drift test would not object because it re-runs the same screen."""
    import sys
    import types


    dangerous_home = next(iter(scrub_catalog.DANGEROUS_SAGE_MODULES))
    unpickler = type("Unpickler", (), {})
    unpickler.__module__ = dangerous_home

    class LazyImport:
        def __init__(self, obj):
            self._obj = obj

        def _get_object(self):
            return self._obj

    mod = types.ModuleType("fake.lazydanger")
    mod.__all__ = ["Widget", "looks_harmless"]
    mod.Widget = type("Widget", (), {})
    mod.Widget.__module__ = "fake.lazydanger"
    mod.looks_harmless = LazyImport(unpickler)
    monkeypatch.setitem(sys.modules, "fake.lazydanger", mod)

    assert scrub_catalog.star_export_screen("fake.lazydanger") is None, (
        "a lazy re-export whose target lives in a dangerous module must fail "
        "the module, exactly as the eager spelling does"
    )


def test_star_export_screen_fails_the_module_when_a_lazy_import_will_not_resolve(monkeypatch):
    """Suppressing the resolution error reverted to the blind path.

    Item 85 resolved `LazyImport` before judging it, but wrapped the call in
    `contextlib.suppress(Exception)` -- so when resolution FAILED the proxy was
    judged instead, which is exactly the blind spot the item was fixing. The
    commit message called that "the conservative direction"; it is the opposite.
    Resolution failure is realistic, not theoretical: resolving a lazy import
    at generation time can hit a circular import, as it did while this was
    being investigated.

    `dangerous_sage_names` in this file gets the same situation right -- on
    failure it ADDS the name to the danger set. A screen must fail closed
    (REVIEW_ACTIONS 87).
    """
    import sys
    import types


    class LazyImport:
        def _get_object(self):
            raise ImportError("circular import during generation")

    mod = types.ModuleType("fake.unresolvable")
    mod.__all__ = ["Widget", "looks_harmless"]
    mod.Widget = type("Widget", (), {})
    mod.Widget.__module__ = "fake.unresolvable"
    mod.looks_harmless = LazyImport()
    monkeypatch.setitem(sys.modules, "fake.unresolvable", mod)

    assert scrub_catalog.star_export_screen("fake.unresolvable") is None, (
        "a lazy import that will not resolve cannot be screened, so the module "
        "must fail rather than be judged on its proxy"
    )


# --- Protocol frames --------------------------------------------------------


@pytest.mark.parametrize(
    "line",
    ["[]", '"str"', "3", "null", "true", "1.5", "[1, 2]"],
)
def test_a_frame_that_is_not_an_object_is_refused_not_fatal(line: str) -> None:
    """`[].get("type")` is an AttributeError, and nothing caught it: one
    malformed frame killed the worker and took the session's whole namespace
    with it, leaving the parent a closed pipe and no reason.

    The frames come from `session.py`, so this was not reachable from a
    caller -- it was one bug in that file away from a dead session with no
    diagnosis. Found by fuzzing the protocol (REVIEW_ACTIONS 91).
    """
    from sagemath_mcp.worker_frames import read_frame

    frame, error = read_frame(line)
    assert frame is None
    assert error is not None and error["ok"] is False
    assert error["error"]["type"] == "InvalidFrame"


def test_an_execute_frame_without_code_is_refused_not_fatal() -> None:
    """The same crash by a different route: the loop indexed `message["code"]`
    directly, so a frame missing it raised KeyError out of the loop."""
    from sagemath_mcp.worker_frames import read_frame

    frame, error = read_frame('{"type": "execute", "id": 7}')
    assert frame is None
    assert error is not None and error["error"]["type"] == "InvalidFrame"
    assert error["id"] == 7, "the refusal must be attributable to the request"


@pytest.mark.parametrize("line", ["", "   ", "\n"])
def test_a_blank_line_is_skipped(line: str) -> None:
    """Neither a frame nor an error: the loop reads on. A blank line answered
    with an error frame would desynchronise the parent's request/response
    pairing."""
    from sagemath_mcp.worker_frames import read_frame

    assert read_frame(line) == (None, None)


def test_a_well_formed_frame_still_passes() -> None:
    """The counter-property. A parser that refused everything would satisfy
    every test above."""
    from sagemath_mcp.worker_frames import read_frame

    frame, error = read_frame('{"type": "execute", "code": "1+1", "id": 3}')
    assert error is None
    assert frame == {"type": "execute", "code": "1+1", "id": 3}


def test_the_protocol_fuzz_target_runs() -> None:
    """The harness is exercised on every unit run, so it cannot rot."""
    import importlib.util
    from pathlib import Path

    target = Path(__file__).resolve().parents[1] / "fuzz" / "fuzz_protocol.py"
    spec = importlib.util.spec_from_file_location("fuzz_protocol", target)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.campaign(2000, seed=3) == 0


_TIMEOUT = "a timeout restarted the worker"


def test_reading_a_lost_variable_is_refused_with_how_it_was_lost(pure_python_worker):
    with pytest.raises(NameError) as excinfo:
        _split_code("total + 1", lost={"total": _TIMEOUT})
    assert str(excinfo.value) == (
        "'total' held a value earlier in this session, but the session lost its "
        "variables when a timeout restarted the worker. Assign it again before "
        "using it."
    )


def test_a_lost_symbol_shaped_name_is_refused_not_redeclared(monkeypatch):
    """The case that answered wrongly: a lost `w = 7` became the symbol `w`."""
    from sagemath_mcp import _sage_worker

    monkeypatch.setattr(_sage_worker, "PURE_PYTHON", True)
    assert "w" in _sage_worker._split_code("w + 1").auto_symbols
    with pytest.raises(NameError, match="'w' held a value"):
        _sage_worker._split_code("w + 1", lost={"w": _TIMEOUT})


def test_a_lost_name_the_caller_binds_again_is_theirs(monkeypatch):
    """Bound in the snippet -- by assignment, as a parameter, by var() -- or
    bound since the loss: either way the name holds the caller's new value."""
    from sagemath_mcp import _sage_worker

    monkeypatch.setattr(_sage_worker, "PURE_PYTHON", True)
    lost = {"n": _TIMEOUT}
    for code in ("n = 2\nn + 1", "f = lambda n: n + 1", "[n for n in range(3)]",
                 "var('n')\nn"):
        _sage_worker._split_code(code, lost=lost)
    _sage_worker._split_code("n + 1", lost=lost, session_names=frozenset({"n"}))
    # Names that are not read are no concern, whatever the record says.
    _sage_worker._split_code("1 + 1", lost=lost)


def test_lost_names_are_grouped_by_how_they_were_lost():
    from sagemath_mcp import _sage_worker

    error = _sage_worker._lost_variables_error({
        "n": _TIMEOUT, "M": _TIMEOUT, "w": "the worker crashed or was killed",
    })
    assert str(error) == (
        "'M', 'n' held values earlier in this session, but the session lost its "
        "variables when a timeout restarted the worker. 'w' held a value earlier "
        "in this session, but the session lost its variables when the worker "
        "crashed or was killed. Assign them again before using them."
    )


class _FakeSymbol:
    """Stands in for Sage's Expression: a symbol prints as its own name."""

    def __init__(self, text: str, symbol: bool = True) -> None:
        self.text, self.symbol = text, symbol

    def is_symbol(self) -> bool:
        if self.text == "broken":
            raise RuntimeError("cannot tell")
        return self.symbol

    def __str__(self) -> str:
        return self.text


def test_caller_names_set_apart_names_that_only_hold_their_own_symbol(monkeypatch):
    """`a = var('a')` is what a fresh worker gives back for `a`, so losing it
    loses nothing; `b = var('a')`, `p = a + 1` and `w = 7` are values."""
    from sagemath_mcp import _sage_worker

    monkeypatch.setattr(_sage_worker, "_symbol_type", lambda: _FakeSymbol)
    monkeypatch.setattr(
        _sage_worker, "_CALLER_BOUND_NAMES", {"a", "b", "p", "w", "odd", "unbound"}
    )
    namespace = {
        "a": _FakeSymbol("a"),
        "b": _FakeSymbol("a"),
        "p": _FakeSymbol("a + 1", symbol=False),
        "w": 7,
        "odd": _FakeSymbol("broken"),       # a value whose kind cannot be told
    }
    assert _sage_worker._caller_names(namespace) == {
        "names": ["a", "b", "odd", "p", "w"],   # `unbound` failed before binding
        "symbols": ["a"],
    }


def test_caller_names_treat_everything_as_a_value_without_sage(monkeypatch):
    from sagemath_mcp import _sage_worker

    # A None entry makes the import fail, with or without Sage installed.
    monkeypatch.setitem(sys.modules, "sage.symbolic.expression", None)
    assert _sage_worker._symbol_type() is None
    monkeypatch.setattr(_sage_worker, "_CALLER_BOUND_NAMES", {"a"})
    assert _sage_worker._caller_names({"a": _FakeSymbol("a")}) == {
        "names": ["a"], "symbols": [],
    }


def test_symbol_type_is_sages_expression(monkeypatch):
    module = types.SimpleNamespace(Expression=_FakeSymbol)
    monkeypatch.setitem(sys.modules, "sage", types.SimpleNamespace(symbolic=None))
    monkeypatch.setitem(sys.modules, "sage.symbolic", types.SimpleNamespace(expression=module))
    monkeypatch.setitem(sys.modules, "sage.symbolic.expression", module)
    from sagemath_mcp import _sage_worker

    assert _sage_worker._symbol_type() is _FakeSymbol


def test_the_protocol_carries_lost_names_in_and_live_names_out(pure_python_worker, monkeypatch):
    """The parent sends what was lost with each caller snippet, and every
    execute response reports the caller's live names for the parent to keep."""
    _sage_worker = pure_python_worker
    frames = [
        {"type": "execute", "id": "1", "code": "kept = 1"},
        {"type": "execute", "id": "2", "code": "gone + kept", "lost": {"gone": _TIMEOUT}},
        {"type": "shutdown", "id": "3"},
    ]
    monkeypatch.setattr(
        _sage_worker.sys, "stdin", io.StringIO("".join(json.dumps(f) + "\n" for f in frames))
    )
    captured = io.StringIO()
    monkeypatch.setattr(_sage_worker.sys, "stdout", captured)
    assert _sage_worker._main() == 0
    bound, refused, _ = (json.loads(line) for line in captured.getvalue().splitlines())
    assert bound["ok"] is True
    assert bound["names"] == ["kept"] and bound["symbols"] == []
    assert refused["error"]["type"] == "NameError"
    assert "'gone' held a value" in refused["error"]["message"]
    assert refused["names"] == ["kept"]


def test_a_symbol_named_after_itself_is_not_a_value_on_real_sage():
    """On real Sage: `a = var('a')` and the predefined-style `f(x) = ...` binding
    of `x` hold only their own symbol; `w = 7` and the function `f` are values."""
    pytest.importorskip("sage.all")
    from sagemath_mcp import _sage_worker

    ns = _sage_worker._build_namespace()
    ran = _sage_worker._execute(
        "a = var('a')\nw = 7\nf(x) = x^2", want_latex=False, capture_stdout=False,
        namespace=ns, trusted=False,
    )
    assert ran["ok"] is True
    reported = _sage_worker._caller_names(ns)
    assert {"a", "f", "w"} <= set(reported["names"])
    assert "a" in reported["symbols"]
    assert not {"f", "w"} & set(reported["symbols"])


def test_stdout_capture_has_an_encoded_budget(monkeypatch):
    from sagemath_mcp import worker_frames as worker

    monkeypatch.setattr(worker, "_MAX_CAPTURED_STDOUT_JSON_BYTES", 12)
    buffer = worker.BoundedStdout()
    assert buffer.write("ab😀cd") == 5
    assert buffer.getvalue() == "ab" + worker._CAPTURE_TRUNCATION_MARKER
    assert buffer.write("xyz") == 3
    assert buffer.getvalue() == "ab" + worker._CAPTURE_TRUNCATION_MARKER
    with pytest.raises(TypeError):
        buffer.write(None)


def test_streamed_stdout_stays_within_the_encoded_budget(monkeypatch):
    from sagemath_mcp import worker_frames as worker

    monkeypatch.setattr(worker, "_MAX_CAPTURED_STDOUT_JSON_BYTES", 8)
    sink = _Sink()
    buffer = worker.StreamingStdout("req", sink)
    assert buffer.write("abc\ndefghijkl") == 13
    buffer.flush()
    assert [event["text"] for event in _events(sink)] == ["abc", "def"]
    assert buffer.getvalue() == "abc\ndef" + worker._CAPTURE_TRUNCATION_MARKER


def test_discarded_stdout_is_not_buffered():
    from sagemath_mcp.worker_frames import DiscardStdout

    buffer = DiscardStdout()
    assert buffer.write("x" * 10000) == 10000
    assert buffer.getvalue() == ""
    with pytest.raises(TypeError):
        buffer.write(None)


def test_the_stdout_capture_is_the_workers_never_caller_codes():
    """The capture classes live in `worker_frames`, bound where their module
    says. Defined in the worker they were `__main__`'s when it runs -- the
    module caller code's classes report too -- so the boundary's refusal
    checks took them for caller code's. It now takes them for the worker's
    whichever way it asks, and still lets nothing store on them."""
    from sagemath_mcp import arguments, worker_frames

    captures = (
        worker_frames.BoundedStdout(),
        worker_frames.DiscardStdout(),
        worker_frames.StreamingStdout("req", _Sink()),
    )
    for capture in captures:
        assert arguments.certainly_theirs(type(capture))
        assert not arguments.caller_made(capture)
        assert not arguments.made_here(capture)


def test_what_caller_code_can_hold_stays_in_the_workers_module():
    """The worker runs as `-m`, so what it defines is `__main__`'s, and the
    boundary's verdicts on what holds it are keyed on that: a `__main__`
    class holding a function of the worker's is the worker's, not caller
    code's (`arguments._from_the_worker`), and the `attrcall` class, defined
    in a function, is never spared, so an expression holding one is looked
    into. So what caller code can hold or reach -- the shims, `sage_wraps`
    and its decorator, the guarded `update_wrapper`, the class `attrcall`
    builds, the caller's `__build_class__`, its builtins and the templates'
    `sage_eval` -- stays in the worker's own module. Moving one means
    reviewing those checks first (REFACTOR_PLAN.md)."""
    from sagemath_mcp import _sage_worker

    held = [
        *_sage_worker._CALLER_SHIMS.values(),
        _sage_worker._bounded_attrcall_class,
        _sage_worker._guarded_sage_wraps,
        _sage_worker._guarded_update_wrapper,
        _sage_worker._caller_build_class,
        _sage_worker._restricted_builtins,
        _sage_worker._guarded_sage_eval,
    ]
    for function in held:
        assert function.__module__ == _sage_worker.__name__, function


def test_what_the_worker_installs_from_its_modules_is_withheld_off_a_sage_module():
    """The copy guard and the Sage hardening live in modules of their own, so
    what they install -- `copy._reconstruct`, the read-only `sqlite3` Sage's
    SQL layer holds -- comes from `sagemath_mcp`, not `__main__`. Read off one
    of Sage's modules, either origin is withheld, as anything from outside
    Sage but a vetted few is (item 119)."""
    import sqlite3

    from sagemath_mcp import boundary, copies, sage_hardening

    workers: dict[str, Any] = {"__name__": "__main__"}
    exec(compile("def f():\n    pass\nclass C:\n    pass", "/srv/_sage_worker.py", "exec"),
         workers)
    assert boundary._withheld_origin(workers["f"]) == "__main__"
    assert boundary._withheld_origin(workers["C"]()) == "__main__"
    assert boundary._withheld_origin(copies.guarded_reconstruct) == "sagemath_mcp.copies"
    read_only = sage_hardening._ReadOnlySQLite(sqlite3)
    assert boundary._withheld_origin(read_only) == "sagemath_mcp.sage_hardening"


def test_streamed_stdout_limits_progress_events(monkeypatch):
    from sagemath_mcp import worker_frames as worker

    monkeypatch.setattr(worker, "_MAX_STDOUT_EVENTS", 2)
    sink = _Sink()
    buffer = worker.StreamingStdout("req", sink)
    buffer.write("a\nb\nc\nd\n")
    buffer.write("e\n")
    buffer.flush()
    assert [event["text"] for event in _events(sink)] == ["a", "b"]
    assert buffer.getvalue() == "a\nb\nc\nd\ne\n"


def test_worker_bounds_protocol_responses_without_losing_small_metadata(monkeypatch):
    from sagemath_mcp import worker_frames as worker

    monkeypatch.setattr(worker, "_MAX_RESPONSE_JSON_BYTES", 200)
    small = {"ok": True, "id": "req", "result": "2", "names": ["x"], "symbols": []}
    assert json.loads(worker.encode_response(small)) == small
    oversized = {**small, "result": "x" * 1000}
    limited = json.loads(worker.encode_response(oversized))
    assert limited["error"]["type"] == "OutputTooLarge"
    assert limited["names"] == ["x"] and limited["symbols"] == []
    oversized["names"] = ["x" * 1000]
    assert "names" not in json.loads(worker.encode_response(oversized))


# --- item 112: the runtime boundary around interpreter objects -----------------


def _bind(worker, namespace, **values):
    """Put values in the namespace the way a session that bound them would."""
    namespace.update(values)
    worker._CALLER_BOUND_NAMES.update(values)


def test_the_worker_shows_an_interpreter_value_and_refuses_its_methods(
    pure_python_worker,
) -> None:
    from tests.test_boundary import Curve

    worker = pure_python_worker
    namespace = worker._build_namespace()
    _bind(worker, namespace, curve=Curve())

    shown = worker._execute("curve.pari_curve()", False, True, namespace)
    assert shown["ok"] is True and shown["result"] == "<Gen value>"

    for code in (
        "curve.pari_curve().Strexpand('x')",
        "curve.pari_curve() + 'payload'",
        "hasattr(curve.pari_curve(), 'Strexpand')",
        "list(map(max, map(type(curve).pari_curve, [curve]), ['payload']))",
    ):
        refused = worker._execute(code, False, True, namespace)
        assert refused["ok"] is False, code
        assert refused["error"]["type"] == "SecurityViolation", (code, refused)
    assert worker._execute("curve.order()", False, True, namespace)["result"] == "6"


def test_the_previous_result_is_the_view_not_the_object(pure_python_worker) -> None:
    from sagemath_mcp.boundary import InterpreterView
    from tests.test_boundary import Curve

    worker = pure_python_worker
    namespace = worker._build_namespace()
    _bind(worker, namespace, curve=Curve())
    worker._execute("curve.pari_curve()", False, True, namespace)
    assert isinstance(namespace["_"], InterpreterView)


def test_generated_code_is_guarded_too(pure_python_worker) -> None:
    """A tool fragment is interpolated into its template, so the template is guarded."""
    from tests.test_boundary import Curve

    worker = pure_python_worker
    namespace = worker._build_namespace()
    namespace["curve"] = Curve()
    response = worker._execute(
        "curve.pari_curve() + 'payload'", False, True, namespace, trusted=True
    )
    assert response["error"]["type"] == "SecurityViolation"


def test_a_format_field_reading_an_attribute_is_refused_in_the_worker(
    pure_python_worker,
) -> None:
    worker = pure_python_worker
    namespace = worker._build_namespace()
    refused = worker._execute("'{0.real}'.format(1)", False, True, namespace)
    assert refused["error"]["type"] == "SecurityViolation"
    assert worker._execute("'{0}'.format(1)", False, True, namespace)["result"] == "'1'"


def test_caller_builtins_carry_the_guards(pure_python_worker) -> None:
    from sagemath_mcp import boundary

    builtins_for_callers = pure_python_worker._restricted_builtins()
    assert builtins_for_callers["hasattr"] is boundary.guarded_hasattr
    for name, guard in boundary.GUARDS.items():
        assert builtins_for_callers[name] is guard


def test_the_number_called_hint_still_names_the_variable(pure_python_worker) -> None:
    """The guards wrap the callee; the hint must look through them."""
    worker = pure_python_worker
    namespace = worker._build_namespace()
    worker._execute("N = 10", False, True, namespace)
    response = worker._execute("N(2)", False, True, namespace)
    assert "`N` holds 10" in response["error"]["message"]


def test_attrcall_holds_what_it_returns_and_reaches_nothing_it_should_not(
    pure_python_worker,
) -> None:
    from tests.test_boundary import Curve, Gen

    worker = pure_python_worker
    namespace = worker._build_namespace()
    _bind(worker, namespace, curve=Curve(), gen=Gen())
    shown = worker._execute("attrcall('pari_curve')(curve)", False, True, namespace)
    assert shown["result"] == "<Gen value>"
    # A raw interpreter value that leaked some other way is still not reached.
    with pytest.raises(SecurityViolation):
        worker._guarded_attrcall("Strexpand")(Gen())
    # A name an offered module imported is refused by a string as by a dot
    # (third review of #363): attrcall read it with plain getattr and called it.
    from tests.test_boundary import _lattice_polytope

    assert worker._guarded_attrcall("LatticePolytope")(_lattice_polytope()) == 3
    with pytest.raises(SecurityViolation, match="imported"):
        worker._guarded_attrcall("Popen", ["true"])(_lattice_polytope())


def test_attrcall_on_sage_holds_and_reaches(monkeypatch) -> None:
    """The Sage branch: Sage's AttrCallObject, behind the same two guards."""
    from sagemath_mcp import _sage_worker as worker
    from tests.test_boundary import Curve, Gen

    class AttrCallObject:
        def __init__(self, name, args, kwds):
            self.name, self.args, self.kwds = name, args, kwds

        def __call__(self, x, *args):
            return getattr(x, self.name)(*(self.args + args), **self.kwds)

        def __eq__(self, other):
            return self.__class__ == other.__class__ and self.__dict__ == other.__dict__

    call_module = types.ModuleType("sage.misc.call")
    call_module.AttrCallObject = AttrCallObject
    monkeypatch.setitem(sys.modules, "sage.misc.call", call_module)
    monkeypatch.setattr(worker, "PURE_PYTHON", False)
    # Built once per process: drop a class from Sage or another stand-in.
    worker._bounded_attrcall_class.cache_clear()

    held = worker._guarded_attrcall("pari_curve")(Curve())
    assert repr(held) == "<Gen value>"
    # Sage's own object -- sort keys, equality and family mapping are Sage's.
    degree = worker._guarded_attrcall("order", 2, key=1)
    assert isinstance(degree, AttrCallObject)
    assert (degree.name, degree.args, degree.kwds) == ("order", (2,), {"key": 1})
    # Sage's equality compares classes: one class, so equal calls stay equal.
    assert worker._guarded_attrcall("order", 2, key=1) == degree
    from tests.test_boundary import _lattice_polytope

    assert worker._guarded_attrcall("LatticePolytope")(_lattice_polytope()) == 3
    # the name is screened again as it is read, not only when it is given
    # (review of ec9e1aa: a store renamed it to a dunder)
    renamed = worker._guarded_attrcall("order")
    renamed.name = "__subclasses__"
    with pytest.raises(ValueError, match="Blocked attrcall"):
        renamed(Curve())
    with pytest.raises(SecurityViolation, match="imported"):
        worker._guarded_attrcall("Popen", ["true"])(_lattice_polytope())
    worker._bounded_attrcall_class.cache_clear()
    with pytest.raises(SecurityViolation):
        worker._guarded_attrcall("Strexpand")(Gen())


def _fake_sage_all(monkeypatch):
    package = types.ModuleType("sage")
    sage_all = types.ModuleType("sage.all")
    package.all = sage_all
    monkeypatch.setitem(sys.modules, "sage", package)
    sage_all.sage_eval = lambda *args, **kwargs: "the unguarded one"
    preparse_module = types.ModuleType("sage.repl.preparse")
    preparse_module.preparse = lambda source: source.replace("^", "**")
    monkeypatch.setitem(sys.modules, "sage.all", sage_all)
    monkeypatch.setitem(sys.modules, "sage.repl.preparse", preparse_module)
    return sage_all


def test_the_templates_sage_eval_is_guarded(monkeypatch) -> None:
    """Tool fragments reach Sage through `sage_eval`, which evaluates a string."""
    from sagemath_mcp import _sage_worker as worker
    from sagemath_mcp.boundary import InterpreterView
    from tests.test_boundary import Curve

    sage_all = _fake_sage_all(monkeypatch)
    worker._install_guarded_sage_eval()
    guarded = sage_all.sage_eval
    assert guarded is worker._guarded_sage_eval

    assert guarded("2^3") == 8
    assert isinstance(guarded("E.pari_curve()", locals={"E": Curve()}), InterpreterView)
    assert guarded(" E.order()", {"E": Curve()}, preparse=False) == 6
    with pytest.raises(SecurityViolation):
        guarded("E.pari_curve() + 'payload'", locals={"E": Curve()})
    # The fragment sees caller builtins, not the worker's own.
    with pytest.raises(NameError):
        guarded("open")
    with pytest.raises(TypeError):
        guarded(["cmds", "1"])
    with pytest.raises(TypeError):
        guarded("1", cmds="x = 1")


def test_the_worker_switches_pari_to_secure_mode(monkeypatch) -> None:
    """PARI's own `secure` default refuses system(), extern(), writes and install()."""
    from sagemath_mcp import sage_hardening

    class Pari:
        def __init__(self, secure):
            self.secure = secure
            self.calls = []

        def default(self, name, value=None):
            self.calls.append((name, value))
            if value is None:
                return self.secure
            self.secure = value
            return None

    pari_module = types.ModuleType("sage.libs.pari")
    monkeypatch.setitem(sys.modules, "sage.libs.pari", pari_module)

    pari_module.pari = Pari(0)
    sage_hardening.secure_pari()
    assert pari_module.pari.secure == 1

    # Already secure: setting it again would ask PARI for a confirmation it
    # cannot get in library mode, so it is left alone.
    pari_module.pari = Pari(1)
    sage_hardening.secure_pari()
    assert pari_module.pari.calls == [("secure", None)]


def test_the_worker_refuses_to_build_an_external_sat_solver(monkeypatch) -> None:
    """Item 116: a DIMACS solver writes its problem to a file it is given and
    runs a command it is given. Sage's own `solve(algorithm='sat', solver=SAT,
    s_solver='kissat', s_command=...)` builds and calls one where no guard
    runs, so the constructor itself refuses, whoever calls it."""
    from sagemath_mcp import sage_hardening
    from sagemath_mcp.policy import SecurityViolation

    class DIMACS:
        def __init__(self, command=None, filename=None, **kwds):
            self.command = command

    class Kissat(DIMACS):
        pass

    dimacs = types.ModuleType("sage.sat.solvers.dimacs")
    dimacs.DIMACS = DIMACS
    monkeypatch.setitem(sys.modules, "sage.sat.solvers.dimacs", dimacs)
    monkeypatch.setattr(DIMACS, "__init__", DIMACS.__init__)  # restored afterwards
    sage_hardening.refuse_external_sat_solvers()
    for cls in (DIMACS, Kissat):
        with pytest.raises(SecurityViolation, match=r"SAT\(\)"):
            cls(command="prog {input}", filename="out.cnf")


def test_the_worker_opens_sages_sql_databases_read_only(monkeypatch, tmp_path) -> None:
    """Item 118: `SQLDatabase` created a database file at any path it was
    given, and a query object ran any SQL on Sage's own graph database, where
    `ATTACH` created one. Every connection Sage's SQL layer opens is now
    read-only, with ATTACH off -- which stops `VACUUM INTO` too -- and only
    Sage's own database classes may open one."""
    import sqlite3

    from sagemath_mcp import sage_hardening
    from sagemath_mcp.policy import SecurityViolation

    shipped = tmp_path / "graphs.db"
    setup = sqlite3.connect(shipped)
    setup.execute("create table graph_data (graph6 text)")
    setup.execute("insert into graph_data values ('Bw')")
    setup.commit()
    setup.close()

    sql_db = types.ModuleType("sage.databases.sql_db")
    sql_db.sqlite = sqlite3

    class SQLDatabase:
        def __init__(self, filename=None, read_only=None, skeleton=None):
            self.connection = sql_db.sqlite.connect(filename, check_same_thread=False)

    class GraphDatabase(SQLDatabase):
        def __init__(self):
            SQLDatabase.__init__(self, str(shipped))

    GraphDatabase.__module__ = "sage.graphs.graph_database"
    GraphDatabase.__qualname__ = "GraphDatabase"

    class Mine(GraphDatabase):
        """A caller's subclass: not one of Sage's database classes."""

    sql_db.SQLDatabase = SQLDatabase
    monkeypatch.setitem(sys.modules, "sage.databases.sql_db", sql_db)
    graph_database = types.ModuleType("sage.graphs.graph_database")
    graph_database.GraphDatabase = GraphDatabase
    monkeypatch.setitem(sys.modules, "sage.graphs.graph_database", graph_database)
    # A class that only claims to be Sage's: three-argument `type()` sets its
    # module and name from a dict (third review of #363).
    Forged = type(
        "GraphDatabase", (SQLDatabase,), {"__module__": "sage.graphs.graph_database"}
    )
    sage_hardening.secure_sql_databases()
    guard = SQLDatabase.__init__
    # A reset rebuilds the namespace in the same worker and runs this again; a
    # second wrapper per reset would stack until GraphQuery hit the recursion
    # limit (review of #363).
    sage_hardening.secure_sql_databases()
    assert SQLDatabase.__init__ is guard

    for build in (
        lambda: SQLDatabase(str(tmp_path / "caller.db"), read_only=False),
        lambda: SQLDatabase(),
        lambda: Mine(),
        lambda: Forged(str(shipped)),
    ):
        with pytest.raises(SecurityViolation, match="GraphQuery"):
            build()
    database = GraphDatabase()
    try:
        rows = database.connection.execute("select graph6 from graph_data").fetchall()
        assert rows == [("Bw",)]
        for sql in (
            "create table t (x)",
            f"ATTACH DATABASE '{tmp_path / 'attached.db'}' AS a",
            f"VACUUM INTO '{tmp_path / 'copy.db'}'",
        ):
            with pytest.raises(sqlite3.OperationalError):
                database.connection.execute(sql)
    finally:
        database.connection.close()
    assert sorted(path.name for path in tmp_path.iterdir()) == ["graphs.db"]
    assert sql_db.sqlite.OperationalError is sqlite3.OperationalError


def test_the_worker_starts_on_a_python_without_sqlite() -> None:
    """`sqlite3` is an optional extension. Only the step that secures Sage's SQL
    layer needs it, and that step runs only where Sage's SQL layer imported --
    so a worker on a Python built without it still starts (review of #363)."""
    import subprocess

    code = (
        "import sys; sys.modules['sqlite3'] = None; sys.modules['_sqlite3'] = None; "
        "import sagemath_mcp._sage_worker"
    )
    finished = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False,
        env={**os.environ, "SAGEMATH_MCP_PURE_PYTHON": "1"},
    )
    assert finished.returncode == 0, finished.stderr


def test_a_runtime_without_pari_or_sage_all_skips_those_steps(monkeypatch) -> None:
    from sagemath_mcp import _sage_worker as worker
    from sagemath_mcp import sage_hardening

    monkeypatch.setitem(sys.modules, "sage", None)
    monkeypatch.setitem(sys.modules, "sage.libs.pari", None)
    monkeypatch.setitem(sys.modules, "sage.all", None)
    monkeypatch.setitem(sys.modules, "sage.sat.solvers.dimacs", None)
    monkeypatch.setitem(sys.modules, "sage.databases.sql_db", None)
    sage_hardening.secure_pari()
    worker._install_guarded_sage_eval()
    sage_hardening.refuse_external_sat_solvers()
    sage_hardening.secure_sql_databases()


def test_a_worker_without_landlock_says_so_and_can_be_made_to_refuse(monkeypatch, capsys):
    """Item 128: best effort by default; SAGEMATH_MCP_SECURITY_REQUIRE_LANDLOCK=1
    turns a missing Landlock into a refusal of every call. Landlock itself is
    never applied in this process."""
    from sagemath_mcp import _sage_worker, landlock

    workspace = SimpleNamespace(name="/tmp/sagemath-mcp-worker-x")
    monkeypatch.setattr(_sage_worker, "_WORKSPACE", workspace)
    monkeypatch.setattr(_sage_worker, "PURE_PYTHON", True)
    monkeypatch.setattr(_sage_worker, "_CONFINEMENT_ERROR", None)
    monkeypatch.setattr(landlock, "confine", lambda rules: landlock.Confinement(0, "no Landlock"))
    monkeypatch.delenv(landlock.REQUIRE_VARIABLE, raising=False)
    _sage_worker._confine_worker()
    assert "worker runs without Landlock: no Landlock" in capsys.readouterr().err
    assert _sage_worker._CONFINEMENT_ERROR is None
    assert _sage_worker._execute("1 + 1", False, False, {})["ok"]

    monkeypatch.setenv(landlock.REQUIRE_VARIABLE, "1")
    _sage_worker._confine_worker()
    refused = _sage_worker._execute("1 + 1", False, False, {})
    assert refused["error"]["type"] == "StartupError"
    assert "requires Landlock" in refused["error"]["message"]
    assert "no Landlock" in refused["error"]["message"]


def test_the_worker_reports_its_confinement(monkeypatch):
    from sagemath_mcp import _sage_worker, landlock

    monkeypatch.setattr(_sage_worker, "_build_namespace", dict)
    monkeypatch.setattr(_sage_worker, "_CONFINEMENT", landlock.Confinement(4))
    monkeypatch.setattr(
        _sage_worker.sys, "stdin", io.StringIO('{"type": "status", "id": "s1"}\n')
    )
    out = io.StringIO()
    monkeypatch.setattr(_sage_worker, "_protocol_stream", lambda: out)
    assert _sage_worker._main() == 0
    assert json.loads(out.getvalue()) == {
        "ok": True, "id": "s1", "confinement": "landlock (ABI 4)"
    }


def test_the_guarded_names_are_every_guard_the_worker_installs():
    """`imports.GUARDED_NAMES` keeps vetted imports from binding Sage's object
    over one of the worker's guards (item 138). A guard or shim added to the
    namespace without it would be bypassable through any vetted module that
    re-exports the name."""
    from sagemath_mcp import _sage_worker
    from sagemath_mcp.arguments import NAMESPACE_GUARDED
    from sagemath_mcp.imports import GUARDED_NAMES

    assert GUARDED_NAMES == (
        NAMESPACE_GUARDED | frozenset(_sage_worker._CALLER_SHIMS) | {"sage_wraps"}
    )
