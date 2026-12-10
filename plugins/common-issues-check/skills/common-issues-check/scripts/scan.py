#!/usr/bin/env python3
# Copyright (c) 2026 Bret Woz
# SPDX-License-Identifier: MIT
# Co-authored-by: Claude (Anthropic) <noreply@anthropic.com>
"""List places worth a closer look for the common-issues checklist.

Usage: scan.py [PATH ...] [--changed] [--base REF] [--limit N] [--json]

Pattern hints for Python, shell, systemd and env-template files, grouped by
checklist theme (T1-T10). A hint is a lead, not a finding: read the code
before reporting anything. Many themes can't be found by pattern at all;
the checklist covers those.

  PATH        files or directories to scan (default: the current directory)
  --changed   only files changed in the git work tree (staged, unstaged and
              untracked), or since --base REF
  --limit N   print at most N hints (default 60; 0 = all)
  --json      print the hints as JSON

Exit codes: 0 no hints, 1 hints found, 2 usage or environment error.
Example: scan.py --changed --base origin/main
"""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

THEMES = {
    1: "data store outages",
    2: "untrusted answers",
    3: "secret leaks",
    4: "setup and env files",
    5: "freshness",
    6: "connections and timing",
    7: "error reporting",
    8: "safety rules",
    9: "tests",
    10: "docs drift",
}

SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".tox",
             ".mypy_cache", ".pytest_cache", "build", "dist", "references"}
MAX_FILE_BYTES = 1_000_000


@dataclass(frozen=True, order=True)
class Hint:
    path: str
    line: int
    theme: int
    rule: str
    message: str


@dataclass(frozen=True)
class LineRule:
    """A regex over single lines; `unless` on the same line cancels it."""
    rule: str
    theme: int
    kinds: frozenset
    pattern: re.Pattern
    message: str
    unless: re.Pattern | None = None
    window: int = 0          # `unless` also looks at this many following lines


def _r(p: str) -> re.Pattern:
    return re.compile(p)


PY = frozenset({"py"})
SH = frozenset({"sh"})
UNIT = frozenset({"sh", "unit"})
ENV = frozenset({"sh", "env"})

LINE_RULES = [
    LineRule("requires-db", 1, UNIT, _r(r"^\s*Requires=.*\bpostgresql"),
             "Requires=postgresql stops this service whenever the database "
             "restarts; Wants= + After= if the code holds rows"),
    LineRule("on-conflict-nothing", 1, PY | SH,
             _r(r"(?i)ON\s+CONFLICT\b.*\bDO\s+NOTHING"),
             "ON CONFLICT DO NOTHING drops rows silently: is that wanted?"),
    LineRule("partial-read", 2, PY,
             _r(r"\.content\.read\(\s*[\w.]+\s*\)"),
             "StreamReader.read(n) can return fewer than n bytes: loop "
             "(iter_chunked) to EOF with a cap"),
    LineRule("remote-text-logged", 3, PY,
             _r(r"\b(log\w*|logger)\.\w+\(.*\b(\w+\.text\b|await \w+\.text\(\)|"
                r"\w+\.content\b|\.json\(\))"),
             "remote response text in a log line can echo credentials or "
             "personal data"),
    LineRule("redirect-with-secret", 3, PY,
             _r(r"\.post\(.*(?i:token|auth|login|oauth)"),
             "a POST to an auth endpoint: set allow_redirects=False so a "
             "redirect can't carry the secret elsewhere",
             unless=_r(r"allow_redirects\s*=\s*False"), window=4),
    LineRule("world-readable", 3, SH,
             _r(r"\bchmod\s+(0?6[46][46]|0?7[57][57]|[ago]*\+r)\b.*"
                r"(/etc/default|\.env|key|cert|secret)"),
             "a file that may hold secrets is made readable by others"),
    LineRule("unquoted-env-copy", 4, SH,
             _r(r"\b[A-Z][A-Z0-9_]*(URL|PASSWORD|SECRET|TOKEN|KEY)=\$\{?[A-Za-z_]"),
             "a copied secret or URL is written unquoted: bash expands $ in it "
             "and systemd parses it differently"),
    LineRule("no-timeout-requests", 6, PY,
             _r(r"\brequests\.(get|post|put|delete|head|request)\("),
             "requests call without timeout= can hang forever",
             unless=_r(r"\btimeout\s*="), window=4),
    LineRule("no-timeout-session", 6, PY,
             _r(r"\baiohttp\.ClientSession\("),
             "ClientSession without timeout=: set connect/read/total limits",
             unless=_r(r"\btimeout\s*="), window=3),
    LineRule("no-timeout-connect", 6, PY,
             _r(r"await\s+(asyncio\.open_connection|websockets\.connect)\("),
             "connection without a deadline: wrap in asyncio.wait_for or pass "
             "open_timeout",
             unless=_r(r"wait_for|open_timeout|timeout\s*=")),
]

BROAD_EXCEPT = re.compile(r"^\s*except(\s+(Exception|BaseException))?(\s+as\s+\w+)?:"
                          r"\s*(?P<body>pass|continue)?\s*(#.*)?$")
LOG_CALL = re.compile(r"\b(log\w*|logger|print)\s*(\.\s*\w+\s*)?\(")
FMT_FIELD = re.compile(r"\{([^{}:!]+)[^{}]*\}")
SECRET_WORD = re.compile(r"(?i)pass(word|wd|phrase)?|secret|token|api_?key|local_?key")
NOT_SECRET = re.compile(r"(?i)(file|path|dir|name|url|len|count|age|expir\w*|type|"
                        r"_s|_at|endpoint)\W*$")
ROOT_DEBUG = re.compile(r"basicConfig\(.*logging\.DEBUG|"
                        r"getLogger\(\s*\)\.setLevel\(.*logging\.DEBUG")
PINNED_LIB = re.compile(r"getLogger\(\s*[^)\s][^)]*\)\.setLevel\(\s*logging\."
                        r"(WARNING|ERROR|CRITICAL)")

UNIT_FILE = re.compile(r"\.(service|timer|socket|path)$")
SETUP_ENABLE = re.compile(r"\bsystemctl\s+(enable|start|restart)\b")
PLACEHOLDER_CHECK = re.compile(r"(?i)placeholder|changeme|change_me|your[-_ ]|"
                               r"<[a-z_]+>|-z\s+\"?\$")
ETC_DEFAULT_WRITE = re.compile(r"(>|tee|install|cp).*?/etc/default/")
MODE_600 = re.compile(r"chmod\s+(0?600|u=rw,go=)|install\s+.*-m\s*0?600|umask\s+0?77")
REVIEW_TEST_NAME = re.compile(r"(^|/)tests?/[^/]*(review[_-]?(fixes|findings|round)|"
                              r"round[_-]?\d|_fixes|findings?)[^/]*\.py$")


def kind_of(path: Path) -> str | None:
    name = path.name
    if name.endswith(".py"):
        return "py"
    if name.endswith(".sh"):
        return "sh"
    if UNIT_FILE.search(name):
        return "unit"
    if name.startswith(".env") or name.endswith(".env.example"):
        return "env"
    return None


def file_rules(rel: str, kind: str, lines: list[str]) -> list[Hint]:
    """Rules that need the whole file."""
    hints: list[Hint] = []
    text = "\n".join(lines)
    if kind == "sh":
        m = next((i for i, ln in enumerate(lines, 1) if SETUP_ENABLE.search(ln)), None)
        if m and not PLACEHOLDER_CHECK.search(text):
            hints.append(Hint(rel, m, 4, "enable-unchecked",
                              "the service is enabled or started, but the script "
                              "never checks the env file for empty or placeholder "
                              "values"))
        w = next((i for i, ln in enumerate(lines, 1) if ETC_DEFAULT_WRITE.search(ln)), None)
        if w and not MODE_600.search(text):
            hints.append(Hint(rel, w, 3, "env-mode",
                              "writes under /etc/default/ but never sets mode 600"))
        if lines and lines[0].startswith("#!") and "set -e" not in text:
            hints.append(Hint(rel, 1, 4, "no-errexit",
                              "no `set -euo pipefail`: a failed step goes on"))
    if kind == "py":
        for i, ln in enumerate(lines, 1):
            m = BROAD_EXCEPT.match(ln)
            if m:
                nxt = next((x.strip() for x in lines[i:i + 3] if x.strip()), "")
                if m.group("body") or nxt in ("pass", "continue"):
                    hints.append(Hint(rel, i, 7, "swallowed",
                                      "broad except that drops the error without "
                                      "a log line"))
            if LOG_CALL.search(ln):
                for f in FMT_FIELD.findall(ln):
                    if SECRET_WORD.search(f) and not NOT_SECRET.search(f):
                        hints.append(Hint(rel, i, 3, "secret-in-log",
                                          f"{{{f.strip()}}} looks like a secret "
                                          f"formatted into a log or print line"))
                        break
        d = next((i for i, ln in enumerate(lines, 1) if ROOT_DEBUG.search(ln)), None)
        if d and not PINNED_LIB.search(text):
            hints.append(Hint(rel, d, 3, "root-debug",
                              "DEBUG on the root logger with no library logger "
                              "pinned to WARNING: -v turns on library wire traces"))
        if re.search(r"\bfloat\(", text) and "isfinite" not in text \
                and not REVIEW_TEST_NAME.search(rel) and "/test" not in rel:
            i = next(i for i, ln in enumerate(lines, 1) if "float(" in ln)
            hints.append(Hint(rel, i, 2, "no-isfinite",
                              "float() parsing with no math.isfinite check: NaN "
                              "and Infinity pass"))
        if REVIEW_TEST_NAME.search(rel):
            hints.append(Hint(rel, 1, 9, "test-named-after-review",
                              "test file named after a review or fix; name it for "
                              "what it tests"))
    return hints


def scan_file(path: Path, rel: str) -> list[Hint]:
    kind = kind_of(path)
    if kind is None:
        return []
    try:
        st = path.stat()
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_FILE_BYTES:
            return []                      # a pipe or device would block the read
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    hints = []
    for no, line in enumerate(lines, 1):
        for r in LINE_RULES:
            if kind in r.kinds and r.pattern.search(line) and not (
                    r.unless and any(r.unless.search(x)
                                     for x in lines[no - 1:no + r.window])):
                hints.append(Hint(rel, no, r.theme, r.rule, r.message))
    return hints + file_rules(rel, kind, lines)


def walk(paths: list[Path]) -> list[Path]:
    out = []
    for p in paths:
        if p.is_file():
            out.append(p)
            continue
        for root, dirs, files in os.walk(p):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
            out.extend(Path(root) / f for f in sorted(files))
    return out


def changed_files(base: str | None) -> list[Path]:
    def git(*args: str) -> list[str]:
        r = subprocess.run(["git", *args], capture_output=True)
        if r.returncode != 0:
            err = os.fsdecode(r.stderr).strip()
            raise RuntimeError(err.splitlines()[-1] if err else "git failed")
        # -z: NUL-separated, never quoted, so any file name comes through intact
        return [os.fsdecode(n) for n in r.stdout.split(b"\0") if n]
    top = Path(git("rev-parse", "--show-toplevel")[0].rstrip("\n"))
    names = set(git("diff", "-z", "--name-only", "--no-renames", "--diff-filter=d",
                    base or "HEAD"))
    names |= set(git("ls-files", "-z", "--others", "--exclude-standard", "--full-name"))
    if base is None:
        names |= set(git("diff", "-z", "--name-only", "--no-renames", "--diff-filter=d",
                         "--cached"))
    return [top / n for n in sorted(names) if (top / n).is_file()]


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def main(argv: list[str] | None = None) -> int:
    ap = _Parser(add_help=False)
    ap.add_argument("paths", nargs="*")
    ap.add_argument("--changed", action="store_true")
    ap.add_argument("--base")
    ap.add_argument("--limit", type=int, default=60)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("-h", "--help", action="store_true")
    try:
        a = ap.parse_args(argv)
    except ValueError as e:
        print(f"scan.py: {e}", file=sys.stderr)
        print("usage: scan.py [PATH ...] [--changed] [--base REF] [--limit N] "
              "[--json]", file=sys.stderr)
        return 2
    if a.help:
        print(__doc__.strip())
        return 0
    if a.limit < 0:
        print("scan.py: --limit must be 0 or more", file=sys.stderr)
        return 2
    if a.base and not a.changed:
        print("scan.py: --base needs --changed", file=sys.stderr)
        return 2
    cwd = Path.cwd()
    try:
        if a.changed:
            files = changed_files(a.base)
            if a.paths:
                roots = [Path(p).resolve() for p in a.paths]
                files = [f for f in files if any(
                    f == r or r in f.parents for r in roots)]
        else:
            roots = [Path(p) for p in (a.paths or ["."])]
            missing = [str(p) for p in roots if not p.exists()]
            if missing:
                print(f"scan.py: no such path: {', '.join(missing)}", file=sys.stderr)
                return 2
            files = walk(roots)
    except (RuntimeError, FileNotFoundError) as e:
        print(f"scan.py: --changed needs a git work tree ({e})", file=sys.stderr)
        return 2

    hints: list[Hint] = []
    for f in files:
        try:
            rel = str(f.resolve().relative_to(cwd.resolve()))
        except ValueError:
            rel = str(f)
        hints.extend(scan_file(f, rel))
    hints = sorted(set(hints), key=lambda h: (h.theme, h.path, h.line, h.rule))

    shown = hints if a.limit == 0 else hints[:a.limit]
    if a.json:
        print(json.dumps({"files": len(files), "hints": [asdict(h) for h in shown],
                          "omitted": len(hints) - len(shown)}, indent=1))
    else:
        counts = {}
        for h in hints:
            counts[h.theme] = counts.get(h.theme, 0) + 1
        summary = ", ".join(f"T{t} {THEMES[t]} {n}" for t, n in sorted(counts.items()))
        print(f"{len(hints)} hints in {len(files)} files" + (f": {summary}" if hints else ""))
        for h in shown:
            print(f"T{h.theme} {h.path}:{h.line} [{h.rule}] {h.message}")
        if len(shown) < len(hints):
            print(f"… {len(hints) - len(shown)} more; use --limit 0 or narrow the paths")
    return 1 if hints else 0


if __name__ == "__main__":
    sys.exit(main())
