"""Drive Claude, Gemini and Codex through tool-forcing math questions.

Each case is checked twice over:

1. The CLI's answer must contain the value SageMath computes.
2. The proxy's wire log must show the expected tool actually being called, and
   returning without error.

The second check is the point. Grepping the answer alone cannot tell a working
MCP integration apart from a model that answered from memory, which is why the
questions here are also chosen to be impractical to answer without a computer
algebra system.

    python -m tests.cli_integration.run_extended --cli all
    python -m tests.cli_integration.run_extended --cli codex --case ext-nt-next-prime

The same cases double as the **tool-surface measurement** (`--tools`): does the
40-tool catalogue earn its keep against `evaluate_sage` plus the session
plumbing, or against no server at all? Three arms over the same prompts:

    --tools full   the whole catalogue (the default; what the nightlies run)
    --tools core   evaluate_sage + session/diagnostic tools only, enforced on
                   the wire by the proxy's --allow-tools (hidden tools are
                   absent from tools/list and refused on tools/call)
    --tools none   no MCP server registered at all: the model's own reasoning

`--json-out` writes every case result so tool_surface_report.py can lay the
arms side by side. `make tool-surface` runs all three for every CLI.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path

from .extended_cases import _SUFFIX, ToolForcingCase, cases_for_tier
from .runner import (
    run_claude,
    run_codex,
    run_codex_observed,
    run_gemini,
    run_gemini_observed,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PROXY = PROJECT_ROOT / "tests" / "cli_integration" / "mcp_proxy.py"
SERVER_NAME = "sagemath-clitest"

# The real server, reached through the dev container so Sage is genuine.
REAL_SERVER = ["docker", "exec", "-i", "sage-mcp", "sage", "-python", "-m", "sagemath_mcp.server"]

# The arms of the tool-surface measurement. `core` is the server with every
# domain helper removed: what a "12-tool build" of this project would offer --
# code execution, the session lifecycle and the two diagnostics. verify_claim
# is deliberately not in it: it is a distinct capability, not a helper that
# evaluate_sage subsumes, and the question is about the helpers.
ARMS = ("full", "core", "none")
CORE_TOOLS: frozenset[str] = frozenset({
    "evaluate_sage",
    "evaluate_sage_streaming",
    "reset_sage_session",
    "cancel_sage_session",
    "interrupt_sage_session",
    "start_sage_session",
    "list_sage_sessions",
    "stop_sage_session",
    "check_sage_health",
    "lookup_sage_doc",
})

# For the no-server arm the cases' "use the sagemath MCP server" instruction is
# replaced by this: the model is told not to reach for anything. It is also
# enforced or observed per CLI, because an instruction alone is not a
# measurement: Claude Code runs with `--tools ""` (no built-in tools -- the
# harness's settings.local.json pre-approves Bash(python3:*), so without this a
# "reasoning only" run could compute in a shell); Gemini runs without --yolo and
# its JSON statistics report every tool it attempted; Codex cannot be denied a
# shell, so it runs with --json and every command_execution event is recorded.
# Anything observed lands in the wire log as `<cli>:<tool>` and the report shows
# it as unexpected tool traffic next to the answer.
_NONE_SUFFIX = (
    " Do not use any tools, run any code or call any server; answer from your own"
    " knowledge and reasoning. Reply with ONLY the result, no prose."
)


@dataclass
class CaseResult:
    cli: str
    case_id: str
    status: str  # PASS | WRONG_ANSWER | DODGED | NO_TOOL_CALL | TOOL_ERROR | TIMEOUT | ERROR
    #             | QUOTA (cut off by the provider)
    detail: str
    tools_called: list[str]
    elapsed: float
    arm: str = "full"
    domain: str = ""
    # Whether the *answer* matched, independent of tool use. In the server arms
    # `status` is PASS only with a successful qualifying tool call, so a model
    # that ignored the server and answered correctly is NO_TOOL_CALL with
    # answer_correct=True -- a distinction the tool-surface report needs.
    answer_correct: bool | None = None
    tier: str = "standard"
    error_count: int = 0
    error_categories: list[str] = field(default_factory=list)
    recovered: bool = False
    recovery_response_matches: bool = False
    # Reported, never part of the verdict. Whether the successful responses of
    # the accepted tools, taken together, contain every number of an expected
    # answer: evidence the server computed it, not the model's memory. None
    # where nothing was measured (the no-server arm, a timeout, a lost log).
    tool_evidence: bool | None = None
    # The client's final answer, as captured, so that a change to how answers
    # are matched can be replayed against real answers instead of invented ones.
    answer: str = ""


def proxy_command(log_path: Path, allowed: frozenset[str] | None = None,
                  *, full_frames: bool = False) -> list[str]:
    cmd = [sys.executable, str(PROXY), "--log", str(log_path)]
    if allowed is not None:
        cmd += ["--allow-tools", ",".join(sorted(allowed))]
    if full_frames:
        cmd.append("--full-frames")
    return [*cmd, "--", *REAL_SERVER]


# --------------------------------------------------------------------------
# Per-CLI registration. Each CLI has its own syntax; none of them is hard.
# --------------------------------------------------------------------------
def register(cli: str, log_path: Path, allowed: frozenset[str] | None = None,
             *, full_frames: bool = False) -> None:
    cmd = proxy_command(log_path, allowed, full_frames=full_frames)
    unregister(cli)
    if cli == "claude":
        args = ["claude", "mcp", "add", SERVER_NAME, "--", *cmd]
    elif cli == "gemini":
        args = ["gemini", "mcp", "add", SERVER_NAME, *cmd]
    elif cli == "codex":
        args = ["codex", "mcp", "add", SERVER_NAME, "--", *cmd]
    else:
        raise ValueError(cli)
    subprocess.run(args, cwd=str(PROJECT_ROOT), capture_output=True, text=True, check=True)


def unregister(cli: str) -> None:
    args = {
        "claude": ["claude", "mcp", "remove", SERVER_NAME],
        "gemini": ["gemini", "mcp", "remove", SERVER_NAME],
        "codex": ["codex", "mcp", "remove", SERVER_NAME],
    }[cli]
    try:
        subprocess.run(args, cwd=str(PROJECT_ROOT), capture_output=True, text=True)
    except FileNotFoundError:
        pass  # the CLI is not installed, so nothing is registered with it


def _registration_failure(cli: str, exc: Exception) -> str:
    """Why registering with *cli* failed, in a line: a CLI that is not
    installed stops the harness otherwise, after the other CLIs ran."""
    if isinstance(exc, FileNotFoundError):
        return f"{cli} is not installed (not on PATH)"
    stderr = getattr(exc, "stderr", "") or ""
    return f"could not register with {cli}: {stderr.strip()[:120]}"


# A model inventing an argument is model behaviour, not a server fault: the
# server rejects it with a schema validation error and the model retries. Gemini
# does exactly this (`wait_for_previous` on evaluate_sage) and then answers
# correctly, which used to fail the case. A genuine server error -- a security
# violation, a dead worker, a timeout -- must still fail it.
_CLIENT_FAULT_MARKERS = (
    "unexpected keyword argument",
    "validation error",
    "field required",
    "input should be",
)


# The other kind of error that is not a server fault: the mathematics the model
# asked for did not work. Sage says so, the model tries something else, and the
# answer is right -- which is a *correct* integration, and the shape every real
# session has. Watching Claude work the Bose-Einstein integral: it asked for the
# symbolic form first, got back an unevaluated `limit(...)` that `N()` cannot
# reduce, and switched to `numerical_integral` -- exactly what a person does.
#
# These stay narrow on purpose, and none of them can be produced by this
# server's own policy: a refusal, a dead worker or a timeout is still fatal
# below, whatever the model did afterwards.
_MATHEMATICS_FAULT_MARKERS = (
    "cannot evaluate symbolic expression numerically",
    "unable to simplify to float approximation",
    "appears to have no zero on the interval",
    "brent's method failed",
    "integral is divergent",
    # Qualified, because Sage always qualifies it -- `rational division by
    # zero`, `symbolic division by zero`, `power::eval` ... `division by zero`.
    # The bare phrase quoted no subsystem, so it matched anything containing it,
    # and it was the one entry here that could have covered a server defect.
    "rational division by zero",
    "symbolic division by zero",
    # Split at the parenthesis only so HOL's plugin scanner, a regex over source
    # text, does not count a Sage error message as dynamic execution.
    "eval" "(): division by zero",
    # Maxima asking for an assumption, which is a question rather than a failure.
    "positive, negative or zero",
)


# Error categories for the recovery diagnostics, which never change a verdict.
# A refusal is matched on the server's own refusal wording.
_POLICY_REFUSAL_MARKERS = (
    "securityviolation",
    "not a name this server offers",
    "import statements are disabled",
    "is not offered",
    "rejected by the security policy",
    "is not permitted in sage executions",
)
# A timeout is matched on "timed out", which is how both the server ("Sage
# evaluation timed out after 30.00s") and MCP clients ("Request timed out")
# report one. The bare word "timeout" also names the `timeout` argument, so a
# validation error about it was reported as a timeout.
_TIMEOUT_MARKERS = ("timed out", "timeouterror")


def _is_client_fault(preview: str) -> bool:
    lowered = preview.lower()
    return any(marker in lowered for marker in _CLIENT_FAULT_MARKERS)


def _is_mathematics_fault(preview: str) -> bool:
    lowered = preview.lower()
    return any(marker in lowered for marker in _MATHEMATICS_FAULT_MARKERS)


def read_wire_log(
    log_path: Path,
) -> tuple[list[str], dict[int, str], list[str], list[str]]:
    """Return (tools called, ids the SERVER failed, tools that SUCCEEDED).

    Calls the model malformed are excluded from the failures: they say nothing
    about the server. So are calls whose *mathematics* Sage rejected -- a
    divergent integral, a bracket with no sign change -- because exploring and
    retrying is what a session looks like, not a defect. What remains in the
    second value is this server's own failures: a refusal, a dead worker, a
    timeout, an internal error.

    Excluding them is not enough on its own -- the tool still appeared in the
    call list, so a case could pass on a malformed call that failed plus a
    plausible-looking answer, with no successful tool call anywhere. The third
    value is what the assertions actually need. The fourth carries the errors
    that *were* tolerated, so a run that took four attempts to get there does not
    read exactly like a clean one.
    """
    tools: list[str] = []
    succeeded: list[str] = []
    tolerated: list[str] = []
    # id -> what the server said. Kept, not counted: "the server returned
    # isError" names no cause, and every diagnosis then needs the run repeated
    # with the log held on to.
    errored: dict[int, str] = {}
    call_ids: dict[int, str] = {}
    if not log_path.exists():
        return tools, errored, succeeded, tolerated
    for line in log_path.read_text(encoding="utf-8").splitlines():
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if record.get("kind") == "tool_call":
            name = record.get("tool")
            if name:
                tools.append(name)
                if record.get("id") is not None:
                    call_ids[record["id"]] = name
        elif record.get("kind") == "response":
            name = call_ids.get(record.get("id"))
            if name is None:
                continue
            if not record.get("is_error"):
                succeeded.append(name)
            else:
                preview = " ".join(
                    str(record.get(field) or "") for field in ("preview", "error")
                )
                if _is_mathematics_fault(preview):
                    # Not a server fault, and not nothing either: a PASS that
                    # took four attempts should not read like a clean one.
                    tolerated.append(preview.strip()[:80])
                elif not _is_client_fault(preview):
                    errored[record["id"]] = preview
    return tools, errored, succeeded, tolerated


_NUMBER = re.compile(r"(?<![\w.])[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?(?![\w.])")


def _response_matches(record: dict, expected: list[str], fields: tuple[str, ...]) -> bool:
    """Compare numeric output fields at the case's stated decimal precision."""
    if not fields:
        return False
    frame = record.get("frame")
    if isinstance(frame, dict) and "result" in frame:
        result = frame["result"]
    else:
        try:
            result = json.loads(record.get("preview") or "")
        except (json.JSONDecodeError, TypeError):
            return False  # missing or truncated previews cannot prove a match
    if not isinstance(result, dict):
        return False
    if "structuredContent" in result:
        result = result["structuredContent"]
    elif isinstance(result.get("content"), list):
        # Some clients return only a text-encoded structured object.
        try:
            text = next(part["text"] for part in result["content"]
                        if isinstance(part, dict) and part.get("type") == "text")
            result = json.loads(text)
        except (StopIteration, KeyError, TypeError, json.JSONDecodeError):
            return False
    if not isinstance(result, dict):
        return False
    values = [result[key] for key in fields if key in result and result[key] is not None]
    for value in values:
        for token in _NUMBER.findall(str(value)):
            try:
                actual = Decimal(token)
                for answer in expected:
                    target = Decimal(answer)
                    exponent = target.as_tuple().exponent
                    if actual == target or (exponent < 0 and
                                            abs(actual - target) < Decimal(1).scaleb(exponent)):
                        return True
            except (InvalidOperation, ValueError):
                continue
    return False


def recovery_diagnostics(
    log_path: Path, accepted: list[str], answered: bool, expected: list[str],
    response_fields: dict[str, tuple[str, ...]],
) -> tuple[int, list[str], bool, bool]:
    """Count tool errors and require a later accepted success for recovery.

    These observations do not change the strict verdict. An answer alone, or a
    successful call followed by an error, is not evidence of recovery.
    """
    if not log_path.exists():
        return 0, [], False, False
    calls: dict[object, str] = {}
    categories: list[str] = []
    success_after_error = False
    match_after_error = False
    for line in log_path.read_text(encoding="utf-8").splitlines():
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if record.get("kind") == "tool_call" and record.get("id") is not None:
            calls[record["id"]] = record.get("tool", "")
        elif record.get("kind") == "response" and record.get("id") in calls:
            if record.get("is_error"):
                preview = " ".join(str(record.get(k) or "") for k in ("preview", "error"))
                lowered = preview.lower()
                # A refusal first: nothing ran, so it cannot have timed out, and
                # the unknown-name refusal lists "a timeout" among the ways a
                # session loses its variables.
                if any(marker in lowered for marker in _POLICY_REFUSAL_MARKERS):
                    category = "policy_refusal"
                elif any(marker in lowered for marker in _TIMEOUT_MARKERS):
                    category = "timeout"
                elif "cannot approximate to a precision" in lowered:
                    category = "precision"
                elif "unsupported format string passed to sage.symbolic.expression" in lowered:
                    category = "symbolic_formatting"
                elif _is_client_fault(preview):
                    category = "client_validation"
                elif _is_mathematics_fault(preview):
                    category = "mathematics"
                else:
                    category = "other_tool_error"
                categories.append(category)
                success_after_error = False
                match_after_error = False
            elif categories and calls[record["id"]] in accepted:
                success_after_error = True
                match_after_error |= _response_matches(
                    record, expected, response_fields.get(calls[record["id"]], ()))
    recovered = bool(answered and success_after_error)
    return len(categories), categories, recovered, bool(recovered and match_after_error)



# Numbers as a reader sees them. A comma between digit groups of three is a
# thousands separator; any other comma separates two numbers, so `(77031, 350)`
# and `31,26` are two each. Gluing them was how #324's check misread 15 correct
# results; see tool_evidence.
_EVIDENCE_NUMBER = re.compile(
    r"(?<![\w.])[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][-+]?\d+)?(?!\d)"
)


def _numbers_in(text: str) -> list[Decimal]:
    """Every number in `text`. A grouped number counts whole and as its groups,
    because `220,284` in a list written without spaces is two numbers."""
    found: list[Decimal] = []
    for token in _EVIDENCE_NUMBER.findall(text):
        candidates = [token.replace(",", "")]
        if "," in token:
            candidates += token.split(",")
        for candidate in candidates:
            try:
                found.append(Decimal(candidate))
            except InvalidOperation:
                continue
    return found


def _walk_strings(value: object) -> list[str]:
    """The scalars of a decoded tool result, each as text, so that a newline is
    a newline again and not the `\\n` of an escaped string."""
    if isinstance(value, dict):
        return [s for v in value.values() for s in _walk_strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _walk_strings(v)]
    if value is None or isinstance(value, bool):
        return []
    return [str(value)]


def _response_texts(record: dict) -> list[str]:
    """What a successful response said, decoded as far as it can be."""
    frame = record.get("frame")
    result = frame.get("result") if isinstance(frame, dict) else None
    if result is None:
        try:
            result = json.loads(record.get("preview") or "")
        except (json.JSONDecodeError, TypeError):
            # A truncated preview is still text a number can be read from.
            return [str(record.get("preview") or "")]
    if not isinstance(result, dict):
        return _walk_strings(result)
    if "structuredContent" in result:
        return _walk_strings(result["structuredContent"])
    texts: list[str] = []
    for part in result.get("content") or []:
        if isinstance(part, dict) and isinstance(part.get("text"), str):
            try:
                texts += _walk_strings(json.loads(part["text"]))
            except json.JSONDecodeError:
                texts.append(part["text"])
    return texts


def _matches(actual: Decimal, target: Decimal) -> bool:
    """Equal, or for a decimal target within one unit of its last place.

    In a wide context: Decimal's default of 28 significant digits rounds a
    31-digit prime plus 7 to exactly 10^30, which then "matches" the 10^30 a
    client passed in.
    """
    exponent = target.as_tuple().exponent
    with localcontext() as context:
        context.prec = 400
        return actual == target or (
            isinstance(exponent, int) and exponent < 0
            and abs(actual - target) < Decimal(1).scaleb(exponent)
        )


def tool_evidence(log_path: Path, accepted: list[str], expected: list[str]) -> bool | None:
    """Whether accepted tools' successful responses contain an expected answer.

    Every number of the answer must appear, but not necessarily in one
    response: `ext-coding-hamming` gets its length and its dimension from two
    calls. Each number is compared on its own, at the answer's precision.

    Reported only. PR #324 made a check like this decide PASS, and replaying
    the 2026-11-24 run turned 15 of 64 correct, tool-computed results into
    UNVERIFIED, because it glued neighbouring numbers together and required the
    whole answer in a single response. Measuring it first says how often a
    PASS really lacks evidence before anything is gated on it.
    """
    if not log_path.exists():
        return None
    calls: dict[object, str] = {}
    seen: list[Decimal] = []
    for line in log_path.read_text(encoding="utf-8").splitlines():
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if record.get("kind") == "tool_call" and record.get("id") is not None:
            calls[record["id"]] = record.get("tool", "")
        elif (record.get("kind") == "response" and not record.get("is_error")
              and calls.get(record.get("id")) in accepted):
            for text in _response_texts(record):
                seen += _numbers_in(text)
    for answer in expected:
        wanted = _answer_numbers(answer)
        if wanted and all(any(_matches(a, t) for a in seen) for t in wanted):
            return True
    return False


def _answer_numbers(answer: str) -> list[Decimal]:
    """The numbers an expected answer consists of, each read whole: `31,26` is
    two, `1,844,349,560` is one."""
    return [Decimal(token.replace(",", "")) for token in _EVIDENCE_NUMBER.findall(answer)]


def normalise(text: str) -> str:
    """Strip separators so 1,844,349,560 matches 1844349560."""
    return text.replace(",", "").replace(" ", "").replace("_", "").lower()


# A CLI that was cut off by its provider says so instead of answering. That is
# neither the model's nor the server's doing, and counting it as a wrong answer
# or a missing tool call poisons every arm it touches (a Claude spend limit hit
# mid-run once turned the last nine cases of an arm into "no tool call").
_QUOTA_MARKERS = (
    "spend limit",
    "usage limit",
    "usage-credits",
    "credit balance",
    "out of credits",       # Codex: "Your workspace is out of credits."
    "rate limit",
    "quota exceeded",
    "resource_exhausted",
    "429",
)


def _is_quota_failure(output: str) -> bool:
    lowered = output.lower()
    return any(marker in lowered for marker in _QUOTA_MARKERS)


def _answer_status(case: ToolForcingCase, output: str) -> tuple[str, str]:
    """PASS / DODGED / WRONG_ANSWER from the answer text alone, with a detail."""
    flat = normalise(output)
    for answer in case.expected_answers:
        if normalise(answer) in flat:
            return "PASS", f"matched {answer!r}"
    tail = output.strip()[-160:].replace("\n", " ")
    # Same failure, different diagnosis: a model that refused is not a model that
    # computed the wrong number, and the two want different fixes -- one is a
    # prompt or a permission, the other is the server.
    lowered = output.lower()
    if any(marker.lower() in lowered for marker in case.forbidden):
        return "DODGED", f"answer declined rather than computed; tail: {tail!r}"
    return "WRONG_ANSWER", f"expected one of {case.expected_answers}; tail: {tail!r}"


def accepted_tools_for(case: ToolForcingCase, arm: str) -> list[str]:
    """Which tools count as 'the right tool' in an arm.

    In the core arm the helpers a case lists are hidden, so the only legitimate
    route is evaluate_sage (or its streaming twin) -- every case accepts at
    least one of those, which is what makes the arm answerable at all.
    """
    if arm == "core":
        return sorted((set(case.accepted_tools) | {"evaluate_sage", "evaluate_sage_streaming"})
                      & CORE_TOOLS)
    return list(case.accepted_tools)



# A client's answer is a few lines; what can make it long is a CLI's own
# logging on stderr. The end is where the answer is, so a long one keeps that.
_ANSWER_KEPT_CHARS = 16_000


def _kept_answer(output: str) -> str:
    if len(output) <= _ANSWER_KEPT_CHARS:
        return output
    return "[... earlier output dropped]\n" + output[-_ANSWER_KEPT_CHARS:]


def evaluate(case: ToolForcingCase, output: str, log_path: Path, elapsed: float,
             cli: str, arm: str = "full") -> CaseResult:
    flat = normalise(output)
    answered = any(normalise(a) in flat for a in case.expected_answers)
    accepted = accepted_tools_for(case, arm)
    error_count, error_categories, recovered, response_matches = (
        recovery_diagnostics(log_path, accepted, answered, case.expected_answers,
                             case.response_fields)
        if arm != "none" else (0, [], False, False)
    )

    evidence = (tool_evidence(log_path, accepted, case.expected_answers)
                if arm != "none" else None)

    def result(status: str, detail: str, tools: list[str]) -> CaseResult:
        return CaseResult(cli, case.id, status, detail, tools, elapsed, arm, case.domain,
                          answer_correct=answered, tier=case.tier, error_count=error_count,
                          error_categories=error_categories, recovered=recovered,
                          recovery_response_matches=response_matches,
                          tool_evidence=evidence, answer=_kept_answer(output))

    if not answered and _is_quota_failure(output):
        tail = output.strip()[-160:].replace("\n", " ")
        return result("QUOTA", f"the CLI was cut off by its provider; tail: {tail!r}", [])

    if arm == "none":
        # No server was registered, so there is nothing on the wire to assert;
        # the answer is all there is. A tool call here would mean the CLI found
        # another server, which the report should surface rather than hide.
        tools, *_ = read_wire_log(log_path)
        status, detail = _answer_status(case, output)
        if tools:
            detail += f" (unexpected tool traffic: {sorted(set(tools))})"
        return result(status, detail, tools)

    tools, errored, succeeded, tolerated = read_wire_log(log_path)
    relevant = [t for t in tools if t in accepted]
    # An accepted tool that was CALLED proves nothing; one that answered does.
    relevant_ok = [t for t in succeeded if t in accepted]

    if not tools:
        return result("NO_TOOL_CALL", "the CLI answered without calling any MCP tool", tools)
    if not relevant:
        return result("NO_TOOL_CALL", f"called {sorted(set(tools))}, none of {accepted}", tools)
    if errored:
        first = next(iter(errored.values())).replace("\\n", " ")[:240]
        return result("TOOL_ERROR", f"the server returned isError: {first}", tools)
    if not relevant_ok:
        return result(
            "NO_TOOL_CALL",
            f"every call to {sorted(set(relevant))} failed; no tool actually answered",
            tools)

    status, detail = _answer_status(case, output)
    if status == "PASS" and tolerated:
        detail += f" ({len(tolerated)} tolerated: {tolerated[0]!r})"
    return result(status, detail, tools)


def _record_local_tools(log_path: Path, names: list[str]) -> None:
    """Write the CLI's *own* tool use into the wire log, so the no-server arm's
    evaluation sees it the way it sees MCP traffic in the other arms."""
    if not names:
        return
    with log_path.open("a", encoding="utf-8") as handle:
        for name in names:
            handle.write(json.dumps({"kind": "tool_call", "tool": name, "id": None}) + "\n")


def _invoke(cli: str, prompt: str, timeout: int, arm: str = "full",
            log_path: Path | None = None) -> tuple[str, float]:
    """Call one CLI with the flags it needs to actually use MCP tools -- or, in
    the no-server arm, with the flags that keep it from using anything."""
    if arm == "none":
        if cli == "claude":
            return run_claude(prompt, timeout, no_tools=True)
        if cli == "gemini":
            output, elapsed, calls = run_gemini_observed(prompt, timeout)
            if log_path is not None:
                _record_local_tools(log_path, [f"gemini:{name}" for name in calls])
            return output, elapsed
        output, elapsed, commands = run_codex_observed(prompt, timeout)
        if log_path is not None:
            _record_local_tools(log_path, ["codex:shell"] * len(commands))
        return output, elapsed
    if cli == "claude":
        return run_claude(prompt, timeout, allowed_tools=f"mcp__{SERVER_NAME}")
    if cli == "gemini":
        return run_gemini(prompt, timeout, auto_approve=True)
    return run_codex(prompt, timeout)


def prompt_for(case: ToolForcingCase, arm: str) -> str:
    if arm == "none" and case.prompt.endswith(_SUFFIX):
        return case.prompt[: -len(_SUFFIX)] + _NONE_SUFFIX
    return case.prompt


def cases_for_arm(cases: list[ToolForcingCase], arm: str) -> list[ToolForcingCase]:
    """The `session` cases test that state persists across two calls to the
    server; without a server there is nothing for them to measure, so the
    no-server arm leaves them out rather than scoring a meaningless failure."""
    if arm == "none":
        return [c for c in cases if c.domain != "session"]
    return list(cases)


def run_case(cli: str, case: ToolForcingCase, log_path: Path, arm: str = "full") -> CaseResult:
    log_path.write_text("", encoding="utf-8")  # isolate this case's traffic
    try:
        output, elapsed = _invoke(cli, prompt_for(case, arm), case.timeout_seconds, arm,
                                  log_path)
    except subprocess.TimeoutExpired:
        count, categories, _, _ = recovery_diagnostics(
            log_path, accepted_tools_for(case, arm), False, case.expected_answers,
            case.response_fields)
        return CaseResult(
            cli, case.id, "TIMEOUT",
            f"no answer within {case.timeout_seconds}s", [], float(case.timeout_seconds),
            arm, case.domain, answer_correct=False, tier=case.tier, error_count=count,
            error_categories=categories,
        )
    except Exception as exc:  # report and continue with the next case
        count, categories, _, _ = recovery_diagnostics(
            log_path, accepted_tools_for(case, arm), False, case.expected_answers,
            case.response_fields)
        return CaseResult(cli, case.id, "ERROR", f"{type(exc).__name__}: {exc}", [], 0.0,
                          arm, case.domain, answer_correct=False, tier=case.tier,
                          error_count=count, error_categories=categories)
    return evaluate(case, output, log_path, elapsed, cli, arm)


def prepare_trace(trace_dir: Path, cli: str, case_id: str) -> Path:
    """Write directly to a private case file so interruption cannot discard it."""
    trace_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    destination = trace_dir / f"{cli}-{case_id}.jsonl"
    fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(fd)
    return destination


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli", default="all",
                        choices=["claude", "gemini", "codex", "all"])
    parser.add_argument("--case", action="append", help="case id (repeatable)")
    parser.add_argument("--domain", help="comma-separated domains")
    parser.add_argument("--tools", default="full", choices=ARMS,
                        help="tool-surface arm: full catalogue, core tools only, or no server")
    parser.add_argument("--tier", default="standard", choices=("standard", "hard", "all"),
                        help="which case tier to run; the default keeps `make cli-extended` "
                             "checking exactly the integration contract it always has")
    parser.add_argument("--json-out", type=Path,
                        help="write every case result (with arm, domain, tools, timing) here")
    parser.add_argument("--trace-dir", type=Path,
                        help="retain full per-case wire traces (may contain sensitive data)")
    args = parser.parse_args(argv)

    cases = cases_for_tier(args.tier)
    if args.case:
        wanted = set(args.case)
        cases = [c for c in cases if c.id in wanted]
    if args.domain:
        domains = {d.strip() for d in args.domain.split(",")}
        cases = [c for c in cases if c.domain in domains]
    if not cases:
        print("no cases selected", file=sys.stderr)
        return 2

    arm = args.tools
    allowed = CORE_TOOLS if arm == "core" else None
    cases = cases_for_arm(cases, arm)
    if not cases:
        print("no cases apply to this arm", file=sys.stderr)
        return 2
    clis = ["claude", "gemini", "codex"] if args.cli == "all" else [args.cli]
    results: list[CaseResult] = []
    started = time.time()

    with tempfile.TemporaryDirectory(prefix="sagemath-clitest-") as tmp:
        log_path = Path(tmp) / "wire.jsonl"
        for cli in clis:
            print(f"\n=== {cli} (tools: {arm}) ===", flush=True)
            if arm == "none":
                # Without a server nothing is registered, so a CLI that is not
                # installed would fail every case as ERROR rows in the baseline
                # (review of #392): say so and run nothing, which the summary
                # reports.
                if shutil.which(cli) is None:
                    print(f"  {cli} is not installed (not on PATH)")
                    continue
                # Make sure no earlier run left the server registered.
                unregister(cli)
            elif args.trace_dir is None:
                try:
                    if allowed is None:
                        register(cli, log_path)
                    else:
                        register(cli, log_path, allowed)
                except (subprocess.CalledProcessError, FileNotFoundError) as exc:
                    print(f"  {_registration_failure(cli, exc)}")
                    continue
            try:
                for case in cases:
                    if args.trace_dir is not None:
                        case_log = prepare_trace(args.trace_dir, cli, case.id).resolve()
                        if arm != "none":
                            try:
                                register(cli, case_log, allowed, full_frames=True)
                            except (subprocess.CalledProcessError, FileNotFoundError) as exc:
                                detail = _registration_failure(cli, exc)
                                print(f"  {detail}")
                                results.append(CaseResult(cli, case.id, "ERROR", detail, [], 0,
                                                          arm=arm, domain=case.domain))
                                break
                        result = run_case(cli, case, case_log, arm)
                    else:
                        result = run_case(cli, case, log_path, arm)
                    results.append(result)
                    mark = "PASS" if result.status == "PASS" else result.status
                    print(f"  [{mark:>13}] {case.id:<24} {result.elapsed:6.1f}s  "
                          f"tools={sorted(set(result.tools_called)) or '-'}", flush=True)
                    if result.status != "PASS":
                        print(f"                  {result.detail}", flush=True)
            finally:
                if arm != "none":
                    unregister(cli)

    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps({
            "arm": arm,
            "tier": args.tier,
            "clis": clis,
            "gemini_model": os.environ.get("GEMINI_MODEL") if "gemini" in clis else None,
            "cases": [c.id for c in cases],
            "started": started,
            "finished": time.time(),
            "results": [asdict(r) for r in results],
        }, indent=2), encoding="utf-8")
        print(f"\nwrote {args.json_out}")

    print("\n=== summary ===")
    ran_nothing = []
    for cli in clis:
        subset = [r for r in results if r.cli == cli]
        passed = sum(1 for r in subset if r.status == "PASS")
        print(f"  {cli:<8} {passed}/{len(subset)} passed")
        recovered = sum(r.recovered for r in subset)
        matched = sum(r.recovery_response_matches for r in subset)
        categories = Counter(category for r in subset for category in r.error_categories)
        print(f"           {recovered} correct after recovery ({matched} response-matched); "
              f"{sum(categories.values())} tool errors {dict(sorted(categories.items()))}")
        passes = [r for r in subset if r.status == "PASS" and r.tool_evidence is not None]
        if passes:
            # Reported, not judged: see tool_evidence. A PASS without evidence
            # is worth a look at its trace, not a failure.
            lacking = sorted(r.case_id for r in passes if not r.tool_evidence)
            print(f"           tool evidence in {len(passes) - len(lacking)}/{len(passes)} passes"
                  + (f"; without: {', '.join(lacking)}" if lacking else ""))
        if not subset:
            ran_nothing.append(cli)

    if ran_nothing:
        # A CLI that was asked for but ran nothing means registration failed --
        # its `mcp add` syntax changed, or the server would not start. That used
        # to print "0/0 passed" and exit 0, so the check went green precisely
        # when the CLI could not reach the server at all. (Absent credentials do
        # not reach this: those legs are skipped before the runner starts.)
        print(f"\n  ERROR: ran no cases for {', '.join(ran_nothing)} "
              "-- registration failed, so nothing was actually tested")
        return 1

    if arm == "none":
        # A measurement, not a check: the no-server arm is expected to fail the
        # cases -- that is what the cases were built for.
        return 0
    failures = [r for r in results if r.status != "PASS"]
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
