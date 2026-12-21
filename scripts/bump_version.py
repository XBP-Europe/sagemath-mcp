#!/usr/bin/env python3
"""Utility for bumping the project version."""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from re import Pattern

PROJECT_ROOT = Path(__file__).resolve().parents[1]
PYPROJECT_PATH = PROJECT_ROOT / "pyproject.toml"
INIT_PATH = PROJECT_ROOT / "src" / "sagemath_mcp" / "__init__.py"
CHART_PATH = PROJECT_ROOT / "charts" / "sagemath-mcp" / "Chart.yaml"
SERVER_JSON_PATH = PROJECT_ROOT / "server.json"
CITATION_PATH = PROJECT_ROOT / "CITATION.cff"
MCPB_MANIFEST_PATH = PROJECT_ROOT / "packaging" / "mcpb" / "manifest.json"
MCPB_PYPROJECT_PATH = PROJECT_ROOT / "packaging" / "mcpb" / "pyproject.toml"
GEMINI_EXTENSION_PATH = PROJECT_ROOT / "gemini-extension.json"
CLAUDE_PLUGIN_PATH = PROJECT_ROOT / "packaging" / "claude-plugin" / ".claude-plugin" / "plugin.json"
# Install examples in the docs that pin a release. They were left out of the
# bump, so USAGE.md and INSTALLATION.md told readers to install 0.8.2 for seven
# releases after it. SECURITY.md is restated by hand: its prose names the release
# its commands were last run against.
DOC_PIN_PATHS = tuple(
    PROJECT_ROOT / name for name in ("USAGE.md", "INSTALLATION.md", "DISTRIBUTION.md")
)
DOC_PIN_PATTERNS: tuple[Pattern[str], ...] = (
    re.compile(r"(sagemath-mcp\[passagemath\]==)\d+\.\d+\.\d+"),
    re.compile(r"(--ref v)\d+\.\d+\.\d+"),
    re.compile(r"(image\.tag=v)\d+\.\d+\.\d+"),
    re.compile(r"(ghcr\.io/xbp-europe/sagemath-mcp:v?)\d+\.\d+\.\d+"),
)

PYPROJECT_VERSION_PATTERN: Pattern[str] = re.compile(
    r'^(version\s*=\s*)"(?P<version>\d+\.\d+\.\d+)"\s*$', re.MULTILINE
)
INIT_VERSION_PATTERN: Pattern[str] = re.compile(
    r'^(\s*__version__\s*=\s*)"(?P<version>\d+\.\d+\.\d+)"\s*$', re.MULTILINE
)
# The chart carries the version twice. Both were left behind by this script,
# so the chart silently drifted from the package at every release.
CHART_VERSION_PATTERN: Pattern[str] = re.compile(
    r"^(version:\s*)(?P<version>\d+\.\d+\.\d+)\s*$", re.MULTILINE
)
CHART_APP_VERSION_PATTERN: Pattern[str] = re.compile(
    r'^(appVersion:\s*)"(?P<version>\d+\.\d+\.\d+)"\s*$', re.MULTILINE
)
# The citation file carries the version and the release date. Both go stale
# the same way the chart did unless the bump rewrites them; Zenodo and GitHub's
# "Cite this repository" box would then name a version that was never released.
CITATION_VERSION_PATTERN: Pattern[str] = re.compile(
    r"^(version:\s*)(?P<version>\d+\.\d+\.\d+)\s*$", re.MULTILINE
)
CITATION_DATE_PATTERN: Pattern[str] = re.compile(
    r"^(date-released:\s*)(?P<version>\d{4}-\d{2}-\d{2})\s*$", re.MULTILINE
)


@dataclass(frozen=True)
class Version:
    major: int
    minor: int
    patch: int

    @classmethod
    def parse(cls, raw: str) -> Version:
        parts = raw.strip().split(".")
        if len(parts) != 3:
            raise ValueError(f"Expected semantic version (major.minor.patch), got '{raw}'")
        try:
            major, minor, patch = (int(part) for part in parts)
        except ValueError as exc:
            raise ValueError(f"Version components must be integers, got '{raw}'") from exc
        return cls(major, minor, patch)

    def bump(self, segment: str) -> Version:
        if segment == "major":
            return Version(self.major + 1, 0, 0)
        if segment == "minor":
            return Version(self.major, self.minor + 1, 0)
        if segment == "patch":
            return Version(self.major, self.minor, self.patch + 1)
        raise ValueError(f"Unsupported segment '{segment}'. Use major, minor, or patch.")

    def __str__(self) -> str:
        return f"{self.major}.{self.minor}.{self.patch}"


def _read_version(path: Path, pattern: Pattern[str]) -> str:
    content = path.read_text(encoding="utf-8")
    match = pattern.search(content)
    if not match:
        raise RuntimeError(f"Unable to find version in {path}")
    return match.group("version")


def _write_version(
    path: Path, pattern: Pattern[str], new_version: str, *, quoted: bool = True
) -> None:
    content = path.read_text(encoding="utf-8")
    if not pattern.search(content):
        raise RuntimeError(f"Unable to locate version declaration in {path}")
    replacement = f'"{new_version}"' if quoted else new_version
    updated = pattern.sub(lambda m: f"{m.group(1)}{replacement}", content)
    path.write_text(updated, encoding="utf-8")


def _write_server_json(new_version: str) -> None:
    """Update both version fields in the MCP registry manifest.

    The release workflow rewrites these in its own temporary checkout, so the
    version committed by the bump pull request stayed stale -- the manifest in
    git disagreed with the package it describes.
    """
    if not SERVER_JSON_PATH.exists():
        return
    manifest = json.loads(SERVER_JSON_PATH.read_text(encoding="utf-8"))
    manifest["version"] = new_version
    for package in manifest.get("packages", []):
        if package.get("registryType") == "oci":
            # An image carries its version as the tag in `identifier`.
            package["identifier"] = re.sub(
                r":\d+\.\d+\.\d+$", f":{new_version}", package["identifier"]
            )
            continue
        package["version"] = new_version
        for argument in package.get("runtimeArguments", []):
            if "value" in argument:
                argument["value"] = _repin(argument["value"], new_version)
    SERVER_JSON_PATH.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


def _write_all(new_version: str) -> None:
    """Update every file that carries the version.

    Keep this list complete: the Helm chart was missing, so it stayed on the
    previous version through every release, and server.json had the same bug.
    """
    _write_version(PYPROJECT_PATH, PYPROJECT_VERSION_PATTERN, new_version)
    _write_version(INIT_PATH, INIT_VERSION_PATTERN, new_version)
    _write_version(CHART_PATH, CHART_VERSION_PATTERN, new_version, quoted=False)
    _write_version(CHART_PATH, CHART_APP_VERSION_PATTERN, new_version)
    _write_server_json(new_version)
    _write_citation(new_version)
    _write_mcpb(new_version)
    _write_gemini_extension(new_version)
    _write_claude_plugin(new_version)
    _write_doc_pins(new_version)


def _write_mcpb(new_version: str) -> None:
    """Update the MCPB bundle's manifest and its pinned dependency.

    The bundle pins `sagemath-mcp[passagemath]==<version>` exactly, so a release
    that bumped everything else would leave desktop users installing the
    previous one. Unlike the conda recipe -- which names a *published* sdist and
    therefore trails by design -- this pin is resolved by the host at launch,
    long after the release is on PyPI, so it moves with the bump.
    """
    if MCPB_MANIFEST_PATH.exists():
        manifest = json.loads(MCPB_MANIFEST_PATH.read_text(encoding="utf-8"))
        manifest["version"] = new_version
        MCPB_MANIFEST_PATH.write_text(
            json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
        )
    if MCPB_PYPROJECT_PATH.exists():
        text = MCPB_PYPROJECT_PATH.read_text(encoding="utf-8")
        text = re.sub(r'^version = "\d+\.\d+\.\d+"$',
                      f'version = "{new_version}"', text, flags=re.MULTILINE)
        text = re.sub(r'"sagemath-mcp\[passagemath\]==\d+\.\d+\.\d+"',
                      f'"sagemath-mcp[passagemath]=={new_version}"', text)
        MCPB_PYPROJECT_PATH.write_text(text, encoding="utf-8")


def _write_gemini_extension(new_version: str) -> None:
    """Update the Gemini CLI extension's version and its pinned install spec.

    `gemini extensions install <url>` reads this from the repository root at a
    git ref, so the pin has to be the version at that ref -- otherwise the
    extension installs a different release than the one it claims to be.
    """
    if not GEMINI_EXTENSION_PATH.exists():
        return
    manifest = json.loads(GEMINI_EXTENSION_PATH.read_text(encoding="utf-8"))
    manifest["version"] = new_version
    for server in manifest.get("mcpServers", {}).values():
        server["args"] = [_repin(arg, new_version) for arg in server.get("args", [])]
    GEMINI_EXTENSION_PATH.write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )


def _repin(arg: str, new_version: str) -> str:
    """Move a `sagemath-mcp[passagemath]==X.Y.Z` launcher pin to the new version."""
    return re.sub(r"^(sagemath-mcp\[passagemath\]==)\d+\.\d+\.\d+$",
                  rf"\g<1>{new_version}", arg)


def _write_claude_plugin(new_version: str) -> None:
    """Update the Claude plugin's version and the release its server launches.

    The Claude directory requires the launcher to pin an exact release, and it
    re-scans each new plugin version, so both move together.
    """
    if not CLAUDE_PLUGIN_PATH.exists():
        return
    manifest = json.loads(CLAUDE_PLUGIN_PATH.read_text(encoding="utf-8"))
    manifest["version"] = new_version
    for server in manifest.get("mcpServers", {}).values():
        server["args"] = [_repin(arg, new_version) for arg in server.get("args", [])]
    CLAUDE_PLUGIN_PATH.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


def _write_doc_pins(new_version: str) -> None:
    """Move the release pinned in the docs' install examples.

    The conda floor (`sagemath-mcp>=0.16.0`) is deliberately not a pin: it names
    the first release with the fixes for REVIEW_ACTIONS items 125-127 and 129-131
    (0.15.0 was the first with items 114, 116-121, 123 and 124, 0.14.0 with items
    112 and 113, and 0.10.1 the first to run on conda-forge's `sage` without its
    environment activated), so it moves only when a release must be ruled out.
    """
    for path in DOC_PIN_PATHS:
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8")
        for pattern in DOC_PIN_PATTERNS:
            text = pattern.sub(rf"\g<1>{new_version}", text)
        path.write_text(text, encoding="utf-8")


def _write_citation(new_version: str) -> None:
    """Update CITATION.cff's version and release date.

    The date is the day of the bump: the tag is pushed right after the bump pull
    request merges, and a day's slack matters less than a date from the previous
    release, which is what an untouched field would carry.
    """
    if not CITATION_PATH.exists():
        return
    _write_version(CITATION_PATH, CITATION_VERSION_PATTERN, new_version, quoted=False)
    today = _dt.datetime.now(_dt.UTC).date().isoformat()
    _write_version(CITATION_PATH, CITATION_DATE_PATTERN, today, quoted=False)


def bump_version(segment: str) -> Version:
    current_raw = _read_version(PYPROJECT_PATH, PYPROJECT_VERSION_PATTERN)
    current = Version.parse(current_raw)
    bumped = current.bump(segment)
    _write_all(str(bumped))
    return bumped


def _refresh_lockfile() -> None:
    """Re-lock so uv.lock carries the new version.

    Without this the lock keeps the previous version, `uv lock --check` fails,
    and `uv sync` installs metadata for a release that does not exist. That is
    exactly what happened at v0.5.0.
    """
    lock = PROJECT_ROOT / "uv.lock"
    if not lock.exists():
        return
    try:
        subprocess.run(
            ["uv", "lock", "--offline"],
            cwd=PROJECT_ROOT,
            check=True,
            capture_output=True,
            timeout=120,
        )
        # Status goes to stderr: the Bump Version workflow captures stdout as
        # the new version and writes it to $GITHUB_OUTPUT, where any other line
        # fails the step ("Invalid format '0.10.0'", 2026-11-09).
        print("Updated uv.lock", file=sys.stderr)
    except (OSError, subprocess.SubprocessError) as exc:
        print(
            f"WARNING: could not update uv.lock ({exc}); run `uv lock` before committing",
            file=sys.stderr,
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bump the project version.")
    parser.add_argument(
        "--segment",
        choices=("major", "minor", "patch"),
        default="patch",
        help="Version segment to increment (default: patch).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview the new version without modifying files.",
    )
    args = parser.parse_args(argv)

    current_raw = _read_version(PYPROJECT_PATH, PYPROJECT_VERSION_PATTERN)
    current = Version.parse(current_raw)
    bumped = current.bump(args.segment)

    if args.dry_run:
        print(bumped)
        return 0

    _write_all(str(bumped))
    _refresh_lockfile()

    print(bumped)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
