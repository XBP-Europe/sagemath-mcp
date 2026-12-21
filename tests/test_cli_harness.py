"""Tests for the extended CLI harness's verdict logic.

The harness is what decides whether a real-CLI run passed, so its own bugs are
invisible: a broken rule shows up as a green suite. These run without any CLI,
by feeding it wire logs directly.

Two rules matter and pull in opposite directions. A model inventing an argument
is not a server fault -- the server rejects it, the model retries, and the case
should still pass. But excluding those failures cannot be allowed to mean a case
passes with no successful tool call at all, which is exactly what happened: the
tool stayed in the "called" list, so a malformed failed call plus a
plausible-looking answer was a PASS.
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
from pathlib import Path

import pytest

from sagemath_mcp.policy import SecurityViolation
from sagemath_mcp.security import validate_module
from tests.cli_integration.extended_cases import ToolForcingCase, cases_for_tier
from tests.cli_integration.run_extended import (
    evaluate,
    prepare_trace,
    read_wire_log,
    tool_evidence,
)

CASE = ToolForcingCase(
    id="unit-case",
    domain="test",
    prompt="irrelevant",
    expected_answers=["42"],
    accepted_tools=["combinatorics_operation"],
    response_fields={"combinatorics_operation": ("result",)},
)


def _log(tmp_path: Path, records: list[dict]) -> Path:
    path = tmp_path / "wire.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in records), encoding="utf-8")
    return path


def _call(call_id: int, tool: str = "combinatorics_operation") -> dict:
    return {"kind": "tool_call", "id": call_id, "tool": tool}


def _response(call_id: int, *, is_error: bool = False, preview: str = "{}") -> dict:
    return {"kind": "response", "id": call_id, "is_error": is_error, "preview": preview}


def test_a_case_needs_a_tool_call_that_actually_answered(tmp_path: Path) -> None:
    """The regression: one malformed, failed call plus a good-looking answer.

    This returned PASS. The call was excluded from the failures as a client
    fault, but still counted as the accepted tool having been used.
    """
    log = _log(tmp_path, [
        _call(1),
        _response(1, is_error=True,
                  preview="1 validation error for call[combinatorics_operation] "
                          "wait_for_previous Unexpected keyword argument"),
    ])
    result = evaluate(CASE, "the answer is 42", log, 1.0, "gemini")
    assert result.status != "PASS", "passed without any tool call succeeding"
    assert "no tool actually answered" in result.detail


def test_a_recovered_client_fault_still_passes(tmp_path: Path) -> None:
    """The behaviour that rule protects: model retries, server answers."""
    log = _log(tmp_path, [
        _call(1),
        _response(1, is_error=True,
                  preview="1 validation error for call[combinatorics_operation] "
                          "wait_for_previous Unexpected keyword argument"),
        _call(2),
        _response(2, preview='{"result": "42"}'),
    ])
    result = evaluate(CASE, "the answer is 42", log, 1.0, "gemini")
    assert result.status == "PASS", result.detail


def test_a_real_server_error_still_fails(tmp_path: Path) -> None:
    """A security violation or dead worker is our problem, not the model's."""
    log = _log(tmp_path, [
        _call(1),
        _response(1, is_error=True,
                  preview="SecurityViolation: Reference to forbidden name 'open' is blocked"),
        _call(2),
        _response(2, preview='{"result": "42"}'),
    ])
    result = evaluate(CASE, "the answer is 42", log, 1.0, "claude")
    assert result.status == "TOOL_ERROR", result.detail
    assert result.recovered
    assert result.recovery_response_matches
    assert result.error_count == 1
    assert result.error_categories == ["policy_refusal"]


def test_recovery_requires_a_correct_answer_and_a_later_accepted_success(tmp_path: Path) -> None:
    log = _log(tmp_path, [
        _call(1), _response(1, preview='{"result": "42"}'),
        _call(2), _response(2, is_error=True, preview="Sage evaluation timed out"),
    ])
    result = evaluate(CASE, "42", log, 1.0, "gemini")
    assert result.status == "TOOL_ERROR"
    assert not result.recovered
    assert result.error_categories == ["timeout"]

    log = _log(tmp_path, [
        _call(1), _response(1, is_error=True, preview="Sage evaluation timed out"),
        _call(2), _response(2, preview='{"result": "42"}'),
    ])
    assert evaluate(CASE, "42", log, 1.0, "gemini").recovered
    assert not evaluate(CASE, "41", log, 1.0, "gemini").recovered


@pytest.mark.parametrize("message", [
    "Rejected by the security policy: ';' is not permitted in an expression",
    "Access through 'pari' is blocked ('pari' is not permitted in Sage executions)",
])
def test_recovery_categorizes_policy_errors_without_changing_verdict(
    tmp_path: Path, message: str,
) -> None:
    log = _log(tmp_path, [
        _call(1), _response(1, is_error=True, preview=message),
        _call(2), _response(2, preview='{"result": "42"}'),
    ])
    result = evaluate(CASE, "42", log, 1.0, "gemini")
    assert result.status == "TOOL_ERROR"
    assert result.error_categories == ["policy_refusal"]


def _refusal_of(code: str) -> str:
    try:
        validate_module(ast.parse(code), code=code)
    except SecurityViolation as exc:
        return f"SecurityViolation: {exc}"
    raise AssertionError(f"{code} was not refused")  # pragma: no cover


def test_an_unknown_name_refusal_is_not_categorized_as_a_timeout(tmp_path: Path) -> None:
    """The refusal's advice lists "a timeout" among the ways variables are lost.

    The 2026-11-23 Gemini comparison reported Gemini's `bessel_zeros` refusal
    as a timeout. The message is the validator's own, built the same way as in
    that run, so a change of wording is covered too. Its "timeout" falls inside
    the proxy's 400-character preview.
    """
    refusal = _refusal_of("not_a_sage_name_at_all(5)")
    preview = json.dumps({"content": [{"type": "text", "text": refusal}], "isError": True})[:400]
    assert "timeout" in preview
    log = _log(tmp_path, [
        _call(1), _response(1, is_error=True, preview=preview),
        _call(2), _response(2, preview='{"result": "42"}'),
    ])
    assert evaluate(CASE, "42", log, 1.0, "gemini").error_categories == ["policy_refusal"]


@pytest.mark.parametrize(("preview", "category"), [
    ("Sage evaluation timed out after 30.00s. The worker was restarted", "timeout"),
    ("MCP error -32001: Request timed out", "timeout"),
    ("1 validation error for call[evaluate_sage]\ntimeout\n  Input should be greater than 0",
     "client_validation"),
])
def test_only_a_call_that_timed_out_is_categorized_as_a_timeout(
    tmp_path: Path, preview: str, category: str,
) -> None:
    log = _log(tmp_path, [_call(1), _response(1, is_error=True, preview=preview)])
    assert evaluate(CASE, "42", log, 1.0, "gemini").error_categories == [category]


def test_recovery_response_match_excludes_unrelated_calls_and_truncated_previews(
    tmp_path: Path,
) -> None:
    log = _log(tmp_path, [
        _call(1), _response(1, is_error=True, preview="SecurityViolation: blocked"),
        {**_call(2), "arguments": '{"code": "42"}'},
        _response(2, preview='{"result": "7"}'),
    ])
    result = evaluate(CASE, "42", log, 1.0, "gemini")
    assert result.recovered and not result.recovery_response_matches
    log = _log(tmp_path, [
        _call(1), _response(1, is_error=True, preview="SecurityViolation: blocked"),
        _call(2), _response(2, preview='{"result": "truncated'),
    ])
    assert not evaluate(CASE, "42", log, 1.0, "gemini").recovery_response_matches
    log = _log(tmp_path, [
        _call(1), _response(1, is_error=True, preview="SecurityViolation: blocked"),
        _call(2), {**_response(2, preview='{"result": "truncated'),
                   "frame": {"result": {"structuredContent": {"result": "42"}}}},
    ])
    assert evaluate(CASE, "42", log, 1.0, "gemini").recovery_response_matches


def test_response_corroboration_uses_only_case_fields_and_numeric_precision(tmp_path: Path) -> None:
    case = next(c for c in cases_for_tier("standard") if c.id == "ext-phys-mercury")

    def verdict(payload):
        log = _log(tmp_path, [
            _call(1, tool="evaluate_sage"),
            _response(1, is_error=True, preview="SecurityViolation: blocked"),
            _call(2, tool="evaluate_sage"),
            {**_response(2), "frame": {"result": {"structuredContent": payload}}},
        ])
        return evaluate(case, "42.98", log, 1.0, "gemini").recovery_response_matches

    assert not verdict({"expression": "42.98", "result": "142.98"})
    assert not verdict({"result": "4.298e2"})
    assert not verdict({"unrelated": "42.98"})
    assert verdict({"stdout": "answer = 42.9821"})
    assert verdict({"result": "4.2982e1"})
    assert verdict({"result": "42.98"})


def test_trace_retention_is_private_and_does_not_overwrite(tmp_path: Path) -> None:
    trace = prepare_trace(tmp_path / "traces", "gemini", "case")
    trace.write_text("partial call recorded before interruption")
    assert trace.read_text() == "partial call recorded before interruption"
    if os.name != "nt":
        assert trace.stat().st_mode & 0o777 == 0o600
    with pytest.raises(FileExistsError):
        prepare_trace(tmp_path / "traces", "gemini", "case")
    assert trace.read_text() == "partial call recorded before interruption"


def test_interrupted_case_keeps_its_live_trace(tmp_path: Path, monkeypatch) -> None:
    from tests.cli_integration import run_extended

    monkeypatch.setattr(run_extended, "register", lambda *args, **kwargs: None)
    unregistered = []
    monkeypatch.setattr(run_extended, "unregister", lambda cli: unregistered.append(cli))

    def interrupted(cli, case, log_path, arm):
        log_path.write_text('{"kind":"tool_call"}\n')
        raise KeyboardInterrupt

    monkeypatch.setattr(run_extended, "run_case", interrupted)
    trace_dir = tmp_path / "traces"
    with pytest.raises(KeyboardInterrupt):
        run_extended.main(["--cli", "gemini", "--case", "ext-la-determinant",
                           "--trace-dir", str(trace_dir)])
    assert (trace_dir / "gemini-ext-la-determinant.jsonl").read_text() == '{"kind":"tool_call"}\n'
    assert unregistered == ["gemini"]


def test_trace_option_keeps_strict_failure_and_saves_case_log(tmp_path: Path, monkeypatch) -> None:
    from tests.cli_integration import run_extended

    registrations = []
    monkeypatch.setenv("GEMINI_MODEL", "fixed-test-model")
    monkeypatch.setattr(run_extended, "register",
                        lambda *args, **kwargs: registrations.append(kwargs))
    monkeypatch.setattr(run_extended, "unregister", lambda cli: None)

    def fake_case(cli, case, log_path, arm):
        records = [
            _call(1, tool="evaluate_sage"),
            _response(1, is_error=True, preview="SecurityViolation: blocked"),
            _call(2, tool="evaluate_sage"),
            _response(2, preview='{"result": "-1813"}'),
        ]
        log_path.write_text("\n".join(json.dumps(r) for r in records), encoding="utf-8")
        return evaluate(case, "-1813", log_path, 1.0, cli, arm)

    monkeypatch.setattr(run_extended, "run_case", fake_case)
    trace_dir = tmp_path / "traces"
    result_path = tmp_path / "result.json"
    result = run_extended.main(["--cli", "gemini", "--case", "ext-la-determinant",
                                "--trace-dir", str(trace_dir), "--json-out", str(result_path)])
    assert result == 1
    assert registrations == [{"full_frames": True}]
    report = json.loads(result_path.read_text())
    assert report["gemini_model"] == "fixed-test-model"
    saved = report["results"][0]
    assert saved["status"] == "TOOL_ERROR" and saved["recovered"]
    assert saved["error_categories"] == ["policy_refusal"]
    assert (trace_dir / "gemini-ext-la-determinant.jsonl").exists()


def test_codex_trace_registers_a_distinct_explicit_path_for_each_case(
    tmp_path: Path, monkeypatch
) -> None:
    from tests.cli_integration import run_extended

    registered = []
    def register(cli, path, *args, **kw):
        registered.append((cli, path, kw))

    monkeypatch.setattr(run_extended, "register", register)
    monkeypatch.setattr(run_extended, "unregister", lambda cli: None)

    def fake_case(cli, case, log_path, arm):
        assert registered[-1][1] == log_path
        log_path.write_text("{}\n")
        return run_extended.CaseResult(cli, case.id, "PASS", "", [], 0)

    monkeypatch.setattr(run_extended, "run_case", fake_case)
    assert run_extended.main(["--cli", "codex", "--case", "ext-la-determinant",
                              "--case", "ext-ec-conductor", "--trace-dir", str(tmp_path)]) == 0
    assert len(registered) == 2
    assert len({path for _, path, _ in registered}) == 2
    assert all(cli == "codex" and kw["full_frames"] for cli, _, kw in registered)
    assert all(path.read_text() == "{}\n" for _, path, _ in registered)


def test_trace_registration_failure_after_a_pass_is_a_failure(tmp_path: Path, monkeypatch) -> None:
    from tests.cli_integration import run_extended

    calls = []

    def register(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise subprocess.CalledProcessError(1, "codex", stderr="registration failed")

    monkeypatch.setattr(run_extended, "register", register)
    monkeypatch.setattr(run_extended, "unregister", lambda cli: None)
    monkeypatch.setattr(run_extended, "run_case", lambda cli, case, log, arm:
                        run_extended.CaseResult(cli, case.id, "PASS", "", [], 0))
    assert run_extended.main(["--cli", "codex", "--case", "ext-la-determinant",
                              "--case", "ext-ec-conductor", "--trace-dir", str(tmp_path)]) == 1


def test_conductor_accepts_successful_calculate_expression(tmp_path: Path) -> None:
    case = next(c for c in cases_for_tier("standard") if c.id == "ext-ec-conductor")
    log = _log(tmp_path, [_call(1, tool="calculate_expression"), _response(1, preview="5077")])
    assert evaluate(case, "5077", log, 1.0, "codex").status == "PASS"


def test_every_case_that_accepts_evaluate_sage_accepts_calculate_expression() -> None:
    """Both run caller-supplied Sage in the session's worker.

    `calculate_expression` evaluates one Sage expression, so an answer it
    returns was computed by the server just as surely as one from
    evaluate_sage. Accepting it case by case left the rest failing a correct
    call: on 2026-11-24 Codex asked it for the conductor of
    `EllipticCurve([0,0,1,-7,6])`, got 5077 from Sage, answered 5077, and
    ext-ec-conductor failed as NO_TOOL_CALL. The session cases are the
    exception: they test state across evaluate_sage calls.
    """
    missing = [c.id for c in cases_for_tier("all")
               if c.domain != "session" and "evaluate_sage" in c.accepted_tools
               and "calculate_expression" not in c.accepted_tools]
    assert missing == []


def test_a_recovered_mathematics_error_still_passes(tmp_path: Path) -> None:
    """Sage refusing the mathematics is not the server failing.

    Watched against the real thing: asked for the Bose-Einstein integral, Claude
    tried the symbolic form, got an unevaluated `limit(...)` that `N()` cannot
    reduce, and switched to `numerical_integral`. That is a session working, and
    it used to be reported as TOOL_ERROR -- so the harness failed the case with
    the right answer on screen and nothing wrong with the server.
    """
    log = _log(tmp_path, [
        _call(1),
        _response(1, is_error=True,
                  preview="TypeError: cannot evaluate symbolic expression numerically"),
        _call(2),
        _response(2, preview='{"result": "42"}'),
    ])
    result = evaluate(CASE, "the answer is 42", log, 1.0, "claude")
    assert result.status == "PASS", result.detail


def test_a_mathematics_error_with_no_recovery_still_fails(tmp_path: Path) -> None:
    """Tolerating the error is not the same as tolerating the case.

    Nothing answered, so there is no evidence the server works -- which is the
    property the whole suite exists to check.
    """
    log = _log(tmp_path, [
        _call(1),
        _response(1, is_error=True, preview="RuntimeError: Brent's method failed"),
    ])
    result = evaluate(CASE, "the answer is 42", log, 1.0, "claude")
    assert result.status == "NO_TOOL_CALL", result.detail
    assert "no tool actually answered" in result.detail


def test_a_refusal_is_never_excused_as_mathematics(tmp_path: Path) -> None:
    """The over-block this suite is meant to catch must stay fatal.

    A model that is refused, retries a different spelling and succeeds looks
    exactly like a model recovering from a divergent integral. It is not: the
    first is a defect in this server's policy, and it is precisely the kind that
    a security suite full of refusal assertions cannot see.
    """
    for preview in (
        "SecurityViolation: Access to dunder name '__tmp__' is blocked",
        "SecurityViolation: 'foo' is not a name this server offers",
        "Sage worker terminated unexpectedly.",
        "Evaluation timed out after 30s",
    ):
        log = _log(tmp_path, [
            _call(1),
            _response(1, is_error=True, preview=preview),
            _call(2),
            _response(2, preview='{"result": "42"}'),
        ])
        result = evaluate(CASE, "the answer is 42", log, 1.0, "claude")
        assert result.status == "TOOL_ERROR", f"{preview!r} was excused: {result.detail}"


def test_a_declined_answer_is_reported_as_dodged(tmp_path: Path) -> None:
    """Two failures that want different fixes should not share a name."""
    log = _log(tmp_path, [_call(1), _response(1, preview='{"result": "?"}')])
    result = evaluate(CASE, "I cannot compute that without more information", log, 1.0, "codex")
    assert result.status == "DODGED", result.detail


def test_the_wrong_answer_still_fails_even_with_a_successful_call(tmp_path: Path) -> None:
    log = _log(tmp_path, [_call(1), _response(1, preview='{"result": "41"}')])
    result = evaluate(CASE, "the answer is 41", log, 1.0, "codex")
    assert result.status == "WRONG_ANSWER", result.detail


def test_calling_no_accepted_tool_fails(tmp_path: Path) -> None:
    log = _log(tmp_path, [
        _call(1, tool="evaluate_sage"),
        _response(1, preview='{"result": "42"}'),
    ])
    result = evaluate(CASE, "the answer is 42", log, 1.0, "codex")
    assert result.status == "NO_TOOL_CALL", result.detail


def test_determinant_case_accepts_a_successful_calculate_expression_call(tmp_path: Path) -> None:
    case = next(c for c in cases_for_tier("standard") if c.id == "ext-la-determinant")
    log = _log(tmp_path, [
        _call(1, tool="calculate_expression"),
        _response(1, preview='{"string": "-1813"}'),
    ])
    assert evaluate(case, "-1813", log, 1.0, "codex").status == "PASS"
    assert evaluate(case, "-1812", log, 1.0, "codex").status == "WRONG_ANSWER"


@pytest.mark.parametrize(
    "preview,is_client_fault",
    [
        ("1 validation error ... Unexpected keyword argument", True),
        ("Input should be a valid integer", True),
        ("field required", True),
        ("SecurityViolation: blocked", False),
        ("Sage worker terminated unexpectedly.", False),
    ],
)
def test_client_faults_are_told_apart_from_server_faults(
    tmp_path: Path, preview: str, is_client_fault: bool
) -> None:
    log = _log(tmp_path, [_call(1), _response(1, is_error=True, preview=preview)])
    _tools, errored, succeeded, _tolerated = read_wire_log(log)
    assert (not errored) is is_client_fault
    assert not succeeded


def test_a_missing_wire_log_reports_no_tool_call(tmp_path: Path) -> None:
    """The proxy may never have been reached at all.

    read_wire_log's early exit for a missing file kept returning two values
    after the third was added, so this path raised a ValueError from unpacking
    instead of reporting that nothing was called -- a crash in the code that
    decides whether a run passed.
    """
    missing = tmp_path / "never-written.jsonl"
    assert read_wire_log(missing) == ([], {}, [], [])

    result = evaluate(CASE, "the answer is 42", missing, 1.0, "claude")
    assert result.status == "NO_TOOL_CALL", result.detail


def test_running_no_cases_for_a_selected_cli_is_a_failure(monkeypatch, capsys) -> None:
    """Registration failure must not look like success.

    run_extended catches the CalledProcessError from `mcp add`, prints a note and
    continues; with no CaseResult recorded it then reported "0/0 passed" and
    exited 0. The nightly went green exactly when the CLI could not reach the
    server. Missing credentials are a different path -- those legs never start
    the runner at all.
    """
    import subprocess

    from tests.cli_integration import run_extended

    def registration_fails(cli, log_path):
        raise subprocess.CalledProcessError(1, ["gemini", "mcp", "add"], stderr="unknown flag")

    monkeypatch.setattr(run_extended, "register", registration_fails)
    monkeypatch.setattr(run_extended, "unregister", lambda cli: None)
    monkeypatch.setattr(run_extended.sys, "argv", ["run_extended", "--cli", "gemini"])

    assert run_extended.main() == 1, "a CLI that ran no cases reported success"
    assert "ran no cases" in capsys.readouterr().out


# --- Docker Compose is spelled two ways ---------------------------------------
# v2 is a docker plugin (`docker compose`); v1 is a separate binary
# (`docker-compose`) that reached end of life in 2023. Code hardcoding either one
# breaks on half the machines out there, and this repository had both spellings
# in different places -- CI on v2, the harness and the CI simulation on v1.


def test_compose_prefers_the_v2_plugin(monkeypatch) -> None:
    import subprocess

    from tests.cli_integration import cli_config

    monkeypatch.setattr(
        cli_config.subprocess, "run",
        lambda *a, **k: subprocess.CompletedProcess(a[0], 0, b"v2.29.0", b""),
    )
    monkeypatch.setattr(cli_config.shutil, "which", lambda name: "/usr/bin/docker-compose")
    assert cli_config.compose_command() == ["docker", "compose"]


def test_compose_falls_back_to_the_v1_binary(monkeypatch) -> None:
    import subprocess

    from tests.cli_integration import cli_config

    monkeypatch.setattr(
        cli_config.subprocess, "run",
        lambda *a, **k: subprocess.CompletedProcess(a[0], 1, b"", b"unknown command"),
    )
    monkeypatch.setattr(cli_config.shutil, "which", lambda name: "/usr/bin/docker-compose")
    assert cli_config.compose_command() == ["docker-compose"]


def test_compose_reports_none_when_neither_is_installed(monkeypatch) -> None:
    from tests.cli_integration import cli_config

    def no_docker(*args, **kwargs):
        raise FileNotFoundError("docker")

    monkeypatch.setattr(cli_config.subprocess, "run", no_docker)
    monkeypatch.setattr(cli_config.shutil, "which", lambda name: None)
    assert cli_config.compose_command() is None


def test_a_missing_compose_says_so_instead_of_a_filenotfound(monkeypatch) -> None:
    """The old message was 'docker-compose up failed: FileNotFoundError'."""
    from tests.cli_integration import cli_config

    monkeypatch.setattr(cli_config, "_docker_container_running", lambda: False)
    monkeypatch.setattr(cli_config, "compose_command", lambda: None)
    with pytest.raises(RuntimeError, match="no Docker Compose was found"):
        cli_config.ensure_docker_container()


def test_a_bare_division_by_zero_is_not_excused(tmp_path: Path) -> None:
    """The one marker that named no Sage subsystem.

    Every other entry in the mathematics-fault list quotes a message only Sage
    produces -- "brent's method failed", "integral is divergent". "division by
    zero" quoted nothing: it is a phrase, and a phrase matches whatever contains
    it. Sage's own spellings are all qualified (`rational division by zero`,
    `symbolic division by zero`, `power::eval` ... `division by zero`), so the
    marker can be too, and an unqualified one goes back to being a server fault.

    This does not separate a server defect from mathematics the model asked for
    -- both raise ZeroDivisionError and neither says whose fault it is. What
    keeps the suppression honest is the rule below it: nothing passes without a
    tool call that succeeded *and* the expected answer.
    """
    log = _log(tmp_path, [
        _call(1),
        _response(1, is_error=True, preview="ZeroDivisionError: division by zero"),
        _call(2),
        _response(2, preview='{"result": "42"}'),
    ])
    result = evaluate(CASE, "the answer is 42", log, 1.0, "claude")
    assert result.status == "TOOL_ERROR", result.detail


def test_a_qualified_division_by_zero_is_still_excused(tmp_path: Path) -> None:
    """Sage's actual message, which is the case the marker is for."""
    log = _log(tmp_path, [
        _call(1),
        _response(1, is_error=True, preview="ZeroDivisionError: rational division by zero"),
        _call(2),
        _response(2, preview='{"result": "42"}'),
    ])
    result = evaluate(CASE, "the answer is 42", log, 1.0, "claude")
    assert result.status == "PASS", result.detail


def test_tolerated_faults_are_reported_rather_than_swallowed(tmp_path: Path) -> None:
    """A suppressed error nobody sees is how a masked regression survives.

    Tolerating the model's failed attempts is right, and discarding them is not:
    a run that says PASS with nothing else on screen looks identical whether the
    session was clean or took four goes to get there. The count rides along in
    the detail so a person reading the log can tell.
    """
    log = _log(tmp_path, [
        _call(1),
        _response(1, is_error=True, preview="RuntimeError: integral is divergent"),
        _call(2),
        _response(2, is_error=True, preview="ZeroDivisionError: rational division by zero"),
        _call(3),
        _response(3, preview='{"result": "42"}'),
    ])
    result = evaluate(CASE, "the answer is 42", log, 1.0, "claude")
    assert result.status == "PASS", result.detail
    assert "2 tolerated" in result.detail, result.detail



# --- Tool evidence: reported, never part of the verdict ----------------------


def _framed(call_id: int, structured: dict, *, is_error: bool = False) -> dict:
    """A response as the proxy records it with full frames: the decoded result."""
    return {"kind": "response", "id": call_id, "is_error": is_error,
            "frame": {"result": {"structuredContent": structured}}}


def test_evidence_reads_neighbouring_numbers_apart(tmp_path: Path) -> None:
    """#324 glued `(77031, 350)` into 77031350 and lost a correct Collatz result."""
    log = _log(tmp_path, [_call(1, "evaluate_sage"),
                          _framed(1, {"result": None, "stdout": "(77031, 350)\n"})])
    assert tool_evidence(log, ["evaluate_sage"], ["77031"]) is True
    assert tool_evidence(log, ["evaluate_sage"], ["77031350"]) is False


def test_evidence_may_come_from_several_calls(tmp_path: Path) -> None:
    """The Hamming case's length and dimension arrive in two responses."""
    log = _log(tmp_path, [_call(1, "coding_theory_operation"),
                          _framed(1, {"operation": "length", "result": 31}),
                          _call(2, "coding_theory_operation"),
                          _framed(2, {"operation": "dimension", "result": 26})])
    accepted = ["coding_theory_operation"]
    assert tool_evidence(log, accepted, ["31,26", "31, 26"]) is True
    assert tool_evidence(log, accepted, ["31,27"]) is False


def test_evidence_reads_an_escaped_newline_as_a_newline(tmp_path: Path) -> None:
    """In the text form of a result, stdout's newlines are `\\n`, and a number
    right after one followed the letter `n`, so no number pattern saw it."""
    text = json.dumps({"stdout": "fwd: 1.6449330668487264\n1.64493306685e+0\n"})
    log = _log(tmp_path, [_call(1, "evaluate_sage"),
                          {"kind": "response", "id": 1, "is_error": False,
                           "frame": {"result": {"content": [{"type": "text", "text": text}]}}}])
    assert tool_evidence(log, ["evaluate_sage"], ["1.6449330668"]) is True


def test_evidence_compares_at_the_answers_precision(tmp_path: Path) -> None:
    log = _log(tmp_path, [_call(1, "evaluate_sage"),
                          _framed(1, {"stdout": "lambda_max (nm): 965.923985062"}),
                          _call(2, "evaluate_sage"),
                          _framed(2, {"result": "1,844,349,560"})])
    accepted = ["evaluate_sage"]
    assert tool_evidence(log, accepted, ["965.92"]) is True
    # Within one unit of the last place, as for the response-matched count:
    # 965.9239... is within 0.01 of 965.93, and not of 965.95.
    assert tool_evidence(log, accepted, ["965.95"]) is False
    assert tool_evidence(log, accepted, ["1844349560"]) is True


def test_evidence_counts_only_successful_accepted_calls(tmp_path: Path) -> None:
    log = _log(tmp_path, [_call(1, "evaluate_sage"),
                          _framed(1, {"result": "42"}, is_error=True),
                          _call(2, "lookup_sage_doc"),
                          _framed(2, {"result": "42"})])
    assert tool_evidence(log, ["evaluate_sage"], ["42"]) is False
    assert tool_evidence(tmp_path / "missing.jsonl", ["evaluate_sage"], ["42"]) is None


def test_a_wide_context_keeps_a_long_integer_exact(tmp_path: Path) -> None:
    """Decimal's default 28 digits round 10^30 + 64 to 10^30, which a client
    passes in when it asks for the next prime after 10^30."""
    log = _log(tmp_path, [_call(1, "number_theory_operation"),
                          _framed(1, {"n": "1000000000000000000000000000000",
                                      "result": "1000000000000000000000000000057"})])
    accepted = ["number_theory_operation"]
    assert tool_evidence(log, accepted, ["1000000000000000000000000000057"]) is True
    assert tool_evidence(log, accepted, ["1000000000000000000000000000064"]) is False


def test_evidence_and_the_answer_are_reported_without_changing_the_verdict(
    tmp_path: Path,
) -> None:
    case = next(c for c in cases_for_tier("standard") if c.id == "ext-ec-conductor")
    without = _log(tmp_path, [_call(1, "evaluate_sage"),
                              _response(1, preview='{"result": "2"}')])
    result = evaluate(case, "The conductor is 5077.", without, 1.0, "codex")
    assert result.status == "PASS"
    assert result.tool_evidence is False
    assert result.answer == "The conductor is 5077."
    unmeasured = evaluate(case, "5077", without, 1.0, "codex", arm="none")
    assert unmeasured.tool_evidence is None


def test_a_long_answer_keeps_its_end() -> None:
    from tests.cli_integration.run_extended import _ANSWER_KEPT_CHARS, _kept_answer

    noisy = "log line\n" * 5000 + "Final answer: 5077"
    kept = _kept_answer(noisy)
    assert kept.endswith("Final answer: 5077")
    assert len(kept) < _ANSWER_KEPT_CHARS + 100
    assert _kept_answer("5077") == "5077"


def test_a_cli_that_is_not_installed_is_reported_not_fatal(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """The 0.16.0 gate stopped with a traceback when `codex` was not on PATH,
    after Claude and Gemini had run: registering ran `codex mcp remove` first,
    and the cleanup ran it again. A CLI that is not installed is now reported
    as such, its cases as ERROR, and the harness goes on."""
    from tests.cli_integration import run_extended

    def missing(args, **kwargs):
        raise FileNotFoundError(2, "No such file or directory", args[0])

    monkeypatch.setattr(run_extended.subprocess, "run", missing)
    out = tmp_path / "results.json"
    result = run_extended.main(["--cli", "codex", "--case", "ext-la-determinant",
                                "--trace-dir", str(tmp_path / "traces"),
                                "--json-out", str(out)])
    assert result != 0
    assert "codex is not installed (not on PATH)" in capsys.readouterr().out
    saved = json.loads(out.read_text())["results"]
    assert [(r["status"], r["detail"]) for r in saved] == [
        ("ERROR", "codex is not installed (not on PATH)")]
    # and without traces: reported, and the run ends normally
    run_extended.main(["--cli", "codex", "--case", "ext-la-determinant"])
    assert "codex is not installed (not on PATH)" in capsys.readouterr().out
    # and in the no-server arm, which registers nothing: no ERROR rows in the
    # baseline, the CLI is reported as having run nothing (review of #392)
    monkeypatch.setattr(run_extended.shutil, "which", lambda name: None)
    baseline = tmp_path / "baseline.json"
    result = run_extended.main(["--cli", "codex", "--tools", "none",
                                "--case", "ext-la-determinant", "--json-out", str(baseline)])
    assert "codex is not installed (not on PATH)" in capsys.readouterr().out
    assert json.loads(baseline.read_text())["results"] == [] and result != 0

