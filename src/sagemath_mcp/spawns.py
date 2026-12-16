"""What evaluated code may start as a process (REVIEW_ACTIONS 121).

Sage runs external programs for some of its mathematics: nauty's `geng` for
`graphs.nauty_geng`, PALP for lattice polytopes, `lcalc` and `sympow` for
L-functions, gfan for Groebner fans. Several of those methods build a shell
command by pasting in a caller's string. `graphs.nauty_geng(options)`,
`LatticePolytope.poly_x(keys)`, `lcalc(args)` and `sympow(args)` all reach
`/bin/sh -c` with text the caller wrote. No validator rule sees a shell
inside a method, and Sage has dozens of such call sites. So the worker judges
every process start where Python announces it: an audit hook on
`subprocess.Popen`, `os.system`, `os.posix_spawn`, `os.exec*` and
`os.spawn*`, whichever Sage function asked. A module that imported `Popen`
before the worker started is judged too.

Every start needs a program that is one of Sage's mathematics programs
(`_PROGRAMS`, read off Sage's feature catalogue and a sweep of its source) and
is not a file in the temporary directories. A shell command is where caller
text arrives, so it must also be a plain one:

- outside quotes, no character outside `_SHELL_SAFE` (so no `;`, `|`, `&`,
  `$`, backquote, `*`, `?` or newline) and no bracket; inside double quotes,
  no `$`, backquote or backslash; a single `-c` command;
- `<` or `>` only into the temporary directories;
- every argument an option or number (`_WORD`), a bracketed list (`_LIST`),
  or a path of plain characters (`_PATH`) inside the temporary directories.

An argument list (`Popen([...])`, `posix_spawn`, and the `exec` with which
pexpect starts Singular or GAP) is one Sage builds itself, from fixed options,
its own temporary files and its installation: gap's `--systemfile`, cdd's
`--redcheck`. Its arguments are not judged; its program is. `os.spawn*` is
refused outright; Sage never uses it.

The temporary directories are the two these programs write into: Sage's own
(`tmp_filename()`, where PALP's input and output go) and the worker's private
working directory, so an argument with no `/` that a program takes as a file
name lands there. Not the whole of `/tmp`: an installation can live under it.

A refused start raises `RefusedProgram`, which is both a `PermissionError`
and a `CalledProcessError`. Sage's own probes (`sage -p`, the package-system
hints, `kpsewhich`) catch one or the other and treat the refusal as the
program failing, which is what happened. Anything else reports it.

The gate does not judge a program's own options, and it does not see a
process that a C library starts without going through Python, or what an
admitted interpreter is later sent (item 112 holds interface objects).
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import string
import subprocess
import sys
from collections.abc import Callable, Sequence
from typing import Any

# What Sage's mathematics starts: the executables Sage's own feature catalogue
# declares for its mathematics (`sage.features.*`: nauty, 4ti2, TOPCOM, lrs,
# cdd, LattE, ...) and those a sweep of its source found started directly. Not
# in it: the TeX toolchain, ImageMagick, ffmpeg, Graphviz, pandoc, java (Jmol),
# compilers, SAT solvers, viewers, and Sage's own `sage-*` scripts and probes.
_PROGRAMS = re.compile(
    "|".join(
        (
            # nauty, under the prefix a distribution may give it
            # (SAGE_NAUTY_BINS_PREFIX): graphs.nauty_*, digraphs (tournaments,
            # directg), posets, hypergraphs
            r"(?:nauty-)?(?:geng|gengL|genbg|genbgL|gentourng|genktreeg|gentreeg"
            r"|directg|genposetg|converseg)",
            # planar graphs, fullerenes, fusenes
            r"plantri|buckygen|benzene",
            # PALP in each dimension: lattice polytopes, the PALP database
            r"(?:poly|nef|class|cws|mori)(?:-\d+d)?\.x",
            # L-functions; Groebner fans
            r"lcalc|sympow|gfan(?:_[a-z]+)?",
            # polyhedra: cdd, lrs, LattE, TOPCOM (triangulations)
            r"cddexec|cddexec_gmp|lrs|lrsnash|redund|count|integrate|points2[a-z]+",
            # 4ti2 (sandpiles, toric ideals)
            r"zsolve|markov|groebner|hilbert|graver|ppi|circuits|minimize|normalform|qsolve|rays",
            # msolve, flatter, CSDP's theta, GUAVA's wtdist, ECM, Frobby, mwrank,
            # Tachyon, the Rubik's cube solvers
            r"msolve|flatter|theta|wtdist|ecm|frobby|mwrank|tachyon",
            r"cu2|cubex|dikcube|mcube|optimal|size222",
            # interpreters Sage's own methods drive: Singular (some ideal
            # methods), GAP (libgap asks it for its kernel paths), gp, Maxima,
            # FriCAS, Giac, QEPCAD, polymake
            r"Singular|gap|gp|maxima|fricas|giac|qepcad|polymake",
            # does LaTeX have this package? (latex.check_file)
            r"kpsewhich",
        )
    )
)
_SHELLS = frozenset({"sh", "bash", "dash"})
# Outside quotes: what sh takes literally, plus `<` and `>`. `shlex.quote`
# leaves `@` and `%` unquoted, and sh gives them no meaning.
_SHELL_SAFE = frozenset(string.ascii_letters + string.digits + " _-.,:=+/<>@%")
# Inside double quotes sh still expands these.
_DOUBLE_QUOTE_EXPANDS = frozenset("$`\\")
_WORD = re.compile(r"[A-Za-z0-9_.,:=+-]+")
_LIST = re.compile(r"\[[0-9,+-]*\]")
# A path argument: what a file name needs, nothing a program could read as
# code. A relative path resolves inside the working directory, one of the
# temporary directories, so without this any text with a slash in it would
# pass as a temporary path.
_PATH = re.compile(r"[A-Za-z0-9_./@%+,-]+")
_REDIRECTIONS = frozenset({"<", ">"})
_EVENTS = frozenset(
    {"subprocess.Popen", "os.system", "os.posix_spawn", "os.exec", "os.spawn"}
)
_ADVICE = (
    "Evaluated code may start only SageMath's mathematics programs (nauty, PALP, "
    "gfan, lcalc, sympow, ...), with plain options and paths inside its temporary "
    "directories."
)


class RefusedProgram(PermissionError, subprocess.CalledProcessError):
    """A process start the gate refused; Sage treats it as the program failing."""

    def __init__(self, command: str, reason: str) -> None:
        message = f"Starting `{command}` is refused: {reason}. {_ADVICE}"
        PermissionError.__init__(self, message)
        # 126 is the shell's "found but cannot execute"; it printed nothing,
        # which `subprocess.getoutput` reads (passagemath's libgap start-up).
        subprocess.CalledProcessError.__init__(self, 126, command, output="", stderr="")
        self.reason = reason

    def __str__(self) -> str:
        return str(self.args[0])


def _shell_syntax(command: str) -> str | None:
    """Why sh would read more into *command* than words and `<`/`>`; None if
    it would not.

    Inside single quotes sh interprets nothing, so an install path that
    `shlex.quote` quoted may hold any character (second review of #364).
    Inside double quotes it still expands `$`, backquotes and backslashes.
    Outside quotes, only `_SHELL_SAFE` is literal, and brackets are patterns.
    A `<` or `>` inside quotes is refused: shlex drops the quotes, so the gate
    would judge it as a redirection that sh never makes, and the word after
    it would skip the argument rules (review of #364 before 0.14.1).
    """
    quote = None
    for char in command:
        if quote is not None and char in "<>":
            return f"a {char!r} inside quotes is a word to sh but a redirection to shlex"
        if quote == "'":
            quote = None if char == "'" else quote
        elif quote == '"':
            if char in _DOUBLE_QUOTE_EXPANDS:
                return f"the shell would interpret {char!r} inside double quotes"
            quote = None if char == '"' else quote
        elif char in "\"'":
            quote = char
        elif char in "[]":
            return "an unquoted bracket is a shell pattern"
        elif char not in _SHELL_SAFE:
            return f"the shell would interpret {char!r}"
    return "a quotation is not closed" if quote is not None else None


class _Gate:
    """The audit hook: judges each process start, raises on a refused one."""

    def __init__(
        self, temporary: Sequence[str], which: Callable[[str], str | None] = shutil.which
    ) -> None:
        self._temporary = tuple(os.path.realpath(root) for root in temporary)
        self._which = which

    def __call__(self, event: str, args: tuple[Any, ...]) -> None:
        if event not in _EVENTS:
            return
        command, reason = self.judge(event, args)
        if reason is not None:
            raise RefusedProgram(command, reason)

    def judge(self, event: str, args: tuple[Any, ...]) -> tuple[str, str | None]:
        """The command as text and why it is refused, or None if it may start."""
        if event == "os.system":
            command = os.fsdecode(args[0])
            return command, self._shell(command, None)
        if event == "os.spawn":
            return os.fsdecode(args[1]), "SageMath's mathematics never starts a program this way"
        # subprocess.Popen: (executable, args, cwd, env); os.posix_spawn and
        # os.exec: (path, argv, env). Popen has already put a shell in front
        # of a `shell=True` command.
        executable = os.fsdecode(args[0])
        argv = [os.fsdecode(item) for item in args[1]]
        cwd = os.fsdecode(args[2]) if event == "subprocess.Popen" and args[2] else None
        if os.path.basename(executable) in _SHELLS:
            if len(argv) == 3 and argv[1] == "-c":
                return argv[2], self._shell(argv[2], cwd)
            return shlex.join(argv), "a shell may run only a single `-c` command"
        return shlex.join(argv), self._program(executable, cwd)

    def _shell(self, command: str, cwd: str | None) -> str | None:
        reason = _shell_syntax(command)
        if reason is not None:
            return reason
        lexer = shlex.shlex(command, posix=True, punctuation_chars="<>")
        lexer.whitespace_split = True
        tokens = list(lexer)
        if not tokens:
            return "the command is empty"
        reason = self._program(tokens[0], cwd)
        if reason is not None:
            return reason
        words: list[str] = []
        rest = iter(tokens[1:])
        for token in rest:
            if token in _REDIRECTIONS:
                target = next(rest, "")
                if set(target) <= set("<>") or not self._inside(target, cwd):
                    return f"`{token}` may redirect only into the temporary directories"
            elif token and set(token) <= set("<>"):
                return f"the redirection `{token}` is not a plain `<` or `>`"
            else:
                words.append(token)
        return self._arguments(words, cwd)

    def _program(self, token: str, cwd: str | None) -> str | None:
        name = os.path.basename(token)
        if not _PROGRAMS.fullmatch(name):
            return f"`{name}` is not one of SageMath's mathematics programs"
        if "/" in token and not token.startswith("/"):
            # A relative path, or an assignment such as `X=/usr/bin/geng`,
            # after which sh runs the next word (review of #364 before 0.14.1).
            return f"`{name}` must be named by an absolute path or by its name alone"
        path = token if "/" in token else self._which(token)
        if path is None:
            return f"`{name}` is not installed"
        if self._inside(path, cwd):
            return f"`{name}` is a file in the temporary directories"
        return None

    def _arguments(self, words: Sequence[str], cwd: str | None) -> str | None:
        for word in words:
            if _WORD.fullmatch(word) or _LIST.fullmatch(word):
                continue
            # Not `=` or `:`, which make it an option's value; a quoted
            # install path is the program's, a quoted temporary file a
            # redirection's, neither an argument's.
            pathlike = "/" in word and not word.startswith("-") and _PATH.fullmatch(word)
            if pathlike and self._inside(word, cwd):
                continue
            return f"the argument {word!r} is not an option, a number or a temporary path"
        return None

    def _inside(self, path: str, cwd: str | None) -> bool:
        real = os.path.realpath(os.path.join(cwd or os.getcwd(), path))
        return any(os.path.commonpath([real, root]) == root for root in self._temporary)


_installed: _Gate | None = None


def install(
    temporary: Sequence[str],
    add: Callable[[Callable[[str, tuple[Any, ...]], None]], None] = sys.addaudithook,
) -> None:
    """Judge every process start from here on; once, and for good.

    An audit hook cannot be removed, which is the point, and also why tests
    pass their own *add* rather than install one in the test process.
    """
    global _installed
    if _installed is not None:
        return
    gate = _Gate(temporary)
    add(gate)
    _installed = gate
