"""The process-start gate (REVIEW_ACTIONS 121), judged without starting anything.

`_Gate.judge` only parses: these tests hand it the audit events Python raises
and read the verdict. The commands Sage's mathematics really issues, as
SageMath 10.10 logged them, must pass; shell syntax, programs that are not
Sage's mathematics and paths outside the temporary directory must not.
"""

from __future__ import annotations

import shlex
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from sagemath_mcp import spawns


@pytest.fixture
def temporary(tmp_path: Path) -> Path:
    return tmp_path.resolve()


@pytest.fixture
def gate(temporary: Path, tmp_path_factory: pytest.TempPathFactory) -> spawns._Gate:
    # The programs live outside the temporary directory, as Sage's do.
    bin_dir = Path("/opt/sage/local/bin")
    found = {"lcalc", "sympow", "kpsewhich", "geng"}
    return spawns._Gate(
        [str(temporary)], which=lambda name: str(bin_dir / name) if name in found else None
    )


def _shell(command: str, cwd: str | None = None) -> tuple[str, tuple[object, ...]]:
    return "subprocess.Popen", ("/bin/sh", ["/bin/sh", "-c", command], cwd, None)


def _verdict(gate: spawns._Gate, event: tuple[str, tuple[object, ...]]) -> str | None:
    return gate.judge(*event)[1]


# What Sage 10.10 issued for documented examples: nauty, PALP, sympow, lcalc,
# gfan and kpsewhich.
def test_sages_own_commands_are_admitted(gate: spawns._Gate, temporary: Path) -> None:
    sage_tmp = temporary / "sage_abc"
    sage_tmp.mkdir()
    commands = [
        "/opt/sage/local/bin/geng 3",
        "/opt/sage/local/bin/genbgL  -z -d0:0 -D2:2 2 2 ",
        "/opt/sage/local/bin/directg  -q",
        "/opt/sage/local/bin/genposetg 3 o",
        f"/opt/sage/local/bin/poly.x -fp <{sage_tmp}/tmp_in >{sage_tmp}/tmp_out",
        f"/opt/sage/local/bin/nef.x -f -N -V -D -P -p <{sage_tmp}/i >{sage_tmp}/o",
        f"/opt/sage/local/bin/poly-6d.x -fe <{sage_tmp}/i >{sage_tmp}/o",
        'sympow -curve "[0,-1,1,-10,-20]" -analrank',
        "lcalc -z 2 -e --a1 0 --a2 -1 --a3 1 --a4 -10 --a6 -20",
        "kpsewhich article.cls",
        "'/opt/sage/local/bin/geng' 4 0/2",
    ]
    for command in commands:
        assert _verdict(gate, _shell(command, str(temporary))) is None, command
    gfan = ("/opt/sage/local/bin/gfan_bases", ["/opt/sage/local/bin/gfan_bases"], None, None)
    assert _verdict(gate, ("subprocess.Popen", gfan)) is None
    spawn = ("/opt/sage/local/bin/geng", ["geng", "-c", "4"], {})
    assert _verdict(gate, ("os.posix_spawn", spawn)) is None
    # Every nauty program Sage's feature declares, under a distribution's
    # prefix too; TOPCOM through pexpect (first review of #364).
    for program in ("gentourng", "nauty-geng", "nauty-gentourng", "converseg"):
        command = f"/opt/sage/local/bin/{program} 4"
        assert _verdict(gate, _shell(command, str(temporary))) is None, program
    topcom = ("/opt/sage/local/bin/points2triangs", ["points2triangs", "--regular"], {})
    assert _verdict(gate, ("os.exec", topcom)) is None
    assert _verdict(gate, ("os.system", ("sympow -moddeg",))) is None


@pytest.mark.parametrize(
    ("command", "why"),
    [
        ("/opt/sage/local/bin/geng 3; true", "interpret"),
        ("/opt/sage/local/bin/geng 3 | true", "interpret"),
        ("/opt/sage/local/bin/geng 3 && true", "interpret"),
        ("/opt/sage/local/bin/geng $(true)", "interpret"),
        ("/opt/sage/local/bin/geng `true`", "interpret"),
        ("/opt/sage/local/bin/geng 3\ntrue", "interpret"),
        ("/opt/sage/local/bin/geng *", "interpret"),
        ("sympow -curve [1,2]", "unquoted bracket"),
        ('sympow -curve "[1,2]', "not closed"),
        ("", "empty"),
        ("   ", "empty"),
        ("/opt/sage/local/bin/geng 3 >>out", "not a plain"),
        ("/opt/sage/local/bin/geng 3 <>out", "not a plain"),
        ("/opt/sage/local/bin/geng 3 >/home/someone/out", "redirect only"),
        ("/opt/sage/local/bin/geng 3 >", "redirect only"),
        ("/opt/sage/local/bin/geng 3 /home/someone/out", "argument"),
        ("/opt/sage/local/bin/geng 3 ../../out/x", "argument"),
        ("/opt/sage/local/bin/geng --out=/home/someone/x", "argument"),
        ("/opt/sage/local/bin/geng -o/home/someone/x", "argument"),
        ('/opt/sage/local/bin/geng "a b"', "argument"),
        ('/opt/sage/local/bin/geng "a<b"', "inside quotes"),
        ("gcc -o x x.c", "not one of"),
        ("command -v gcc", "not one of"),
        ("sage -p", "not one of"),
        ("sage-guess-package-system", "not one of"),
        ("plantri 6", "not installed"),
    ],
)
def test_shell_syntax_strangers_and_outside_paths_are_refused(
    gate: spawns._Gate, temporary: Path, command: str, why: str
) -> None:
    reason = _verdict(gate, _shell(command, str(temporary)))
    assert reason is not None and why in reason, (command, reason)


def test_an_install_path_sh_takes_literally_is_admitted(
    gate: spawns._Gate, temporary: Path
) -> None:
    """Sage builds `shlex.quote(path) + options`: inside single quotes sh
    interprets nothing, and `@` and `%` it leaves alone, so an install under
    such a path still runs (second review of #364)."""
    for directory in ("/home/J\u00fcrgen/sage", "/home/me/My Math (2026)", "/home/~me/s#ge",
                      "/srv/sage@2026/100%"):
        command = f"{shlex.quote(directory + '/bin/geng')} 4 0/2"
        assert _verdict(gate, _shell(command, str(temporary))) is None, command
    inside = temporary / "odd (dir)"
    inside.mkdir()
    redirected = f"/opt/sage/local/bin/geng 4 > {shlex.quote(str(inside / 'out'))}"
    assert _verdict(gate, _shell(redirected, str(temporary))) is None
    for command, why in (
        ('/opt/sage/local/bin/geng "$(true)"', "inside double quotes"),
        ('/opt/sage/local/bin/geng "`true`"', "inside double quotes"),
        ('/opt/sage/local/bin/geng "a\\b"', "inside double quotes"),
        ("/opt/sage/local/bin/geng '$(true)'", "argument"),
        ("/opt/sage/local/bin/geng 'a=/etc/x'", "argument"),
        ("/opt/sage/local/bin/geng 'a b'", "argument"),
    ):
        reason = _verdict(gate, _shell(command, str(temporary)))
        assert reason is not None and why in reason, (command, reason)


def test_a_path_argument_is_plain_characters(gate: spawns._Gate, temporary: Path) -> None:
    """A relative path resolves inside the working directory, one of the
    temporary directories, so once quotes admitted any character, any text
    with a slash in it passed as a temporary path -- code an interpreter would
    run included (review of #364 before 0.14.1). An argument path is the
    characters a file name needs; a redirection target may still be any file
    in the temporary directories, and the program any quoted install path."""
    cwd = str(temporary)
    for argument in ("0/2", "out/graphs.g6", "sub-dir/a_b.c,d+e@f%g", str(temporary / "x")):
        command = f"/opt/sage/local/bin/geng 4 {shlex.quote(argument)}"
        assert _verdict(gate, _shell(command, cwd)) is None, command
    for argument in ('f("x")/2', "a/b c", "(1)/2", "x/'y", "~/x", "a/b#c", str(temporary / "a b"),
                     "a b/;touch x", "x/$(id)", "x/\nid", ""):
        command = f"/opt/sage/local/bin/geng 4 {shlex.quote(argument)}"
        reason = _verdict(gate, _shell(command, cwd))
        assert reason is not None and "argument" in reason, (command, reason)
    reason = _verdict(gate, _shell('/opt/sage/local/bin/geng 4 "a b/;id"', cwd))
    assert reason is not None and "argument" in reason


def test_a_quoted_angle_bracket_is_refused(gate: spawns._Gate, temporary: Path) -> None:
    """shlex drops the quotes, so a quoted `'<'` reached the gate as a
    redirection while sh passes it on as a word; the word after it then
    skipped every argument rule (review of #364 before 0.14.1)."""
    cwd = str(temporary)
    for command in (
        "/opt/sage/local/bin/geng 4 '<' --out=/etc/passwd",
        '/opt/sage/local/bin/geng 4 ">" -o/etc/passwd',
        "/opt/sage/local/bin/geng 4 'a>b'",
    ):
        reason = _verdict(gate, _shell(command, cwd))
        assert reason is not None and "inside quotes" in reason, (command, reason)
    for command in ("/opt/sage/local/bin/geng 4 > <", "/opt/sage/local/bin/geng 4 >"):
        reason = _verdict(gate, _shell(command, cwd))
        assert reason is not None and "may redirect only" in reason, (command, reason)
    assert _verdict(gate, _shell(f"/opt/sage/local/bin/geng 4 > {temporary}/out", cwd)) is None


def test_a_program_is_named_by_its_name_or_an_absolute_path(
    gate: spawns._Gate, temporary: Path
) -> None:
    """`X=/opt/.../geng rm ..` passed as the program `geng`: sh reads the
    first word as an assignment and runs the second. Only the working
    directory being a temporary one refused it (review of #364 before
    0.14.1)."""
    for command, cwd in (
        ("X=/opt/sage/local/bin/geng 4", "/"),
        ("local/bin/geng 4", "/opt/sage"),
    ):
        reason = _verdict(gate, _shell(command, cwd))
        assert reason is not None and "absolute path" in reason, (command, reason)


def test_a_program_in_the_temporary_directory_is_refused(
    gate: spawns._Gate, temporary: Path
) -> None:
    planted = temporary / "geng"
    reason = _verdict(gate, _shell(f"{planted} 3", str(temporary)))
    assert reason is not None and "temporary directories" in reason
    argv = (str(planted), [str(planted), "3"], None, None)
    assert "temporary directories" in str(_verdict(gate, ("subprocess.Popen", argv)))


def test_every_root_counts_and_only_the_roots(tmp_path: Path) -> None:
    """Sage's temporary directory and the worker's own are both roots; an
    installation elsewhere under the same `/tmp` is not inside either."""
    sage_tmp, workspace, venv = (tmp_path / name for name in ("sage_x", "worker", "venv"))
    for directory in (sage_tmp, workspace, venv):
        directory.mkdir()
    gate = spawns._Gate([str(sage_tmp), str(workspace)])
    geng = venv / "bin" / "geng"
    command = f"{geng} 3 0/2 <{sage_tmp}/in >{workspace}/out"
    assert _verdict(gate, _shell(command, str(workspace))) is None
    reason = _verdict(gate, _shell(f"{geng} 3 >{venv}/out", str(workspace)))
    assert reason is not None and "redirect only" in reason


def test_relative_paths_resolve_against_the_working_directory(
    gate: spawns._Gate, temporary: Path
) -> None:
    """`0/2` is nauty's res/mod: a relative path inside the private directory
    passes, the same text from a directory outside does not."""
    assert _verdict(gate, _shell("/opt/sage/local/bin/geng 4 0/2", str(temporary))) is None
    reason = _verdict(gate, _shell("/opt/sage/local/bin/geng 4 0/2", "/home/someone"))
    assert reason is not None and "argument" in reason


def test_a_shell_runs_only_one_dash_c_command(gate: spawns._Gate) -> None:
    for argv in (["/bin/sh", "script.sh"], ["/bin/sh", "-c", "sympow -moddeg", "x"]):
        event = ("subprocess.Popen", ("/bin/sh", argv, None, None))
        assert "single `-c`" in str(_verdict(gate, event))
    bash = ("subprocess.Popen", ("/bin/bash", ["/bin/bash", "-c", "geng 3; true"], None, None))
    assert "interpret" in str(_verdict(gate, bash))


def test_exec_is_judged_by_its_program_and_spawn_is_refused(gate: spawns._Gate) -> None:
    """pexpect starts Singular and GAP with `exec` in its child; nothing in
    Sage uses `os.spawn*`."""
    singular = ("os.exec", (b"/opt/sage/local/bin/Singular", ["Singular", "-t"], {}))
    assert gate.judge(*singular) == ("Singular -t", None)
    shell = ("os.exec", ("/bin/sh", ["sh", "-c", "geng 3; true"], {}))
    assert "interpret" in str(gate.judge(*shell)[1])
    stranger = ("os.exec", ("/usr/bin/python3", ["python3"], {}))
    assert "not one of" in str(gate.judge(*stranger)[1])
    command, reason = gate.judge("os.spawn", (0, "/opt/sage/local/bin/geng", ["geng"], {}))
    assert command == "/opt/sage/local/bin/geng" and "never" in str(reason)


def test_an_argument_list_is_judged_by_its_program(gate: spawns._Gate) -> None:
    """Sage builds argument lists itself (gap's `--systemfile` names a file in
    its installation); only the program decides."""
    systemfile = "/opt/sage/site-packages/sage/ext_data/gap/kernel-info.g"
    gap = ("/opt/sage/local/bin/gap", ["gap", "--systemfile", systemfile], None, None)
    assert _verdict(gate, ("subprocess.Popen", gap)) is None
    cdd = ("/opt/sage/local/bin/cddexec_gmp", ["cddexec_gmp", "--redcheck"], None, None)
    assert _verdict(gate, ("subprocess.Popen", cdd)) is None
    for program in ("/usr/bin/python3", "/usr/bin/latex", "/usr/bin/dot", "/usr/bin/gcc"):
        stranger = (program, [program, "-c", "1"], None, None)
        assert "not one of" in str(_verdict(gate, ("subprocess.Popen", stranger))), program


def test_the_hook_ignores_other_events_and_raises_on_a_refusal(gate: spawns._Gate) -> None:
    gate("open", ("/etc/hosts", "r", 0))
    gate("os.system", ("sympow -moddeg",))
    with pytest.raises(spawns.RefusedProgram) as caught:
        gate("os.system", ("gcc -o x x.c",))
    refusal = caught.value
    # Sage's probes catch one or the other; both must see a failed program.
    assert isinstance(refusal, PermissionError)
    assert isinstance(refusal, subprocess.CalledProcessError)
    assert refusal.returncode == 126 and refusal.cmd == "gcc -o x x.c"
    # As a failed program that printed nothing: `subprocess.getoutput` reads
    # `output` (passagemath's libgap start-up does, through a refused shell).
    assert refusal.output == "" and refusal.stdout == "" and refusal.stderr == ""
    assert "not one of" in refusal.reason
    assert str(refusal).startswith("Starting `gcc -o x x.c` is refused: ")
    assert "mathematics programs" in str(refusal)


def test_install_adds_one_hook_once(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(spawns, "_installed", None)
    added: list[object] = []
    spawns.install([str(tmp_path)], add=added.append)
    spawns.install([str(tmp_path)], add=added.append)
    assert len(added) == 1 and isinstance(added[0], spawns._Gate)
    assert spawns._installed is added[0]


def test_the_installed_hook_refuses_in_a_real_interpreter(tmp_path: Path) -> None:
    """In a child interpreter, so the hook never reaches this test process.
    Nothing it tries exists: a refusal is the only way to pass."""
    script = textwrap.dedent(
        """
        import os, subprocess, sys
        from sagemath_mcp import spawns
        spawns.install([sys.argv[1]])
        try:
            subprocess.run(["sagemcp-absent-program"], check=False)
        except spawns.RefusedProgram as exc:
            print("popen refused:", exc.reason)
        try:
            subprocess.run("sagemcp-absent-program", shell=True, check=True)
        except subprocess.CalledProcessError as exc:
            print("probe saw a failed program:", exc.returncode)
        try:
            os.system("sagemcp-absent-program")
        except OSError as exc:
            print("system refused:", type(exc).__name__)
        print("getoutput:", repr(subprocess.getoutput("sagemcp-absent-program")))
        """
    )
    src = Path(__file__).resolve().parents[1] / "src"
    result = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        capture_output=True,
        text=True,
        check=True,
        env={"PYTHONPATH": str(src), "PATH": "/usr/bin:/bin"},
    )
    assert result.stdout.splitlines() == [
        "popen refused: `sagemcp-absent-program` is not one of SageMath's mathematics programs",
        "probe saw a failed program: 126",
        "system refused: RefusedProgram",
        "getoutput: ''",
    ], result.stderr
