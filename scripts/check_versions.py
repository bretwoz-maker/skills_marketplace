#!/usr/bin/env python3
# Copyright (c) 2026 Bret Woz
# SPDX-License-Identifier: MIT
# Co-authored-by: Claude (Anthropic) <noreply@anthropic.com>
"""Check that plugin versions agree and that every changed plugin was bumped.

Usage: check_versions.py [--base REF]

Claude Code and Codex update an installed plugin only when its version
changes, so:
- each plugin's version must be the same in its .claude-plugin/plugin.json,
  its .codex-plugin/plugin.json and its .claude-plugin/marketplace.json
  entry, and both marketplace files must list the same plugins;
- with --base REF: every plugin with a changed file since REF must have a
  higher version than it had at REF (new plugins pass).

Exit codes: 0 ok, 1 problems found (one line each), 2 usage or git error.
Example: scripts/check_versions.py --base origin/main
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


def load(text: str, where: str) -> dict:
    try:
        return json.loads(text)
    except ValueError as e:
        raise SystemExit(f"{where}: invalid JSON ({e})")


def versions(read) -> tuple[dict[str, dict[str, str]], list[str]]:
    """{plugin: {manifest: version}} and problems, reading files through read()."""
    problems = []
    claude_mp = load(read(".claude-plugin/marketplace.json"), ".claude-plugin/marketplace.json")
    codex_mp = load(read(".agents/plugins/marketplace.json"), ".agents/plugins/marketplace.json")
    claude_names = [p["name"] for p in claude_mp.get("plugins", [])]
    codex_names = [p["name"] for p in codex_mp.get("plugins", [])]
    if claude_mp.get("name") != codex_mp.get("name"):
        problems.append("the two marketplace files have different names")
    if sorted(claude_names) != sorted(codex_names):
        problems.append(f"marketplaces list different plugins: claude {sorted(claude_names)}, "
                        f"codex {sorted(codex_names)}")
    out: dict[str, dict[str, str]] = {}
    for entry in claude_mp.get("plugins", []):
        name = entry["name"]
        v = out.setdefault(name, {})
        v["marketplace entry"] = entry.get("version", "")
        for kind in ("claude", "codex"):
            rel = f"plugins/{name}/.{kind}-plugin/plugin.json"
            try:
                manifest = load(read(rel), rel)
            except FileNotFoundError:
                problems.append(f"{name}: {rel} is missing")
                continue
            v[f"{kind} plugin.json"] = manifest.get("version", "")
            if manifest.get("name") != name:
                problems.append(f"{name}: {rel} names it {manifest.get('name')!r}")
    return out, problems


def git(*args: str) -> str:
    r = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError((r.stderr.strip().splitlines() or ["git failed"])[-1])
    return r.stdout


def git_paths(*args: str) -> list[str]:
    """Path names from a git command run with -z: NUL-separated, never quoted."""
    r = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True)
    if r.returncode != 0:
        err = os.fsdecode(r.stderr).strip()
        raise RuntimeError(err.splitlines()[-1] if err else "git failed")
    return [os.fsdecode(n) for n in r.stdout.split(b"\0") if n]


def key(v: str) -> tuple[int, int, int] | None:
    m = SEMVER.match(v)
    return tuple(int(x) for x in m.groups()) if m else None


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def main(argv: list[str] | None = None) -> int:
    ap = _Parser(add_help=False)
    ap.add_argument("--base")
    ap.add_argument("-h", "--help", action="store_true")
    try:
        a = ap.parse_args(argv)
    except ValueError as e:
        print(f"check_versions.py: {e}\nusage: check_versions.py [--base REF]", file=sys.stderr)
        return 2
    if a.help:
        print(__doc__.strip())
        return 0

    now, problems = versions(lambda rel: (ROOT / rel).read_text())
    current: dict[str, str] = {}
    for name, v in sorted(now.items()):
        values = set(v.values())
        if len(values) != 1:
            problems.append(f"{name}: versions differ: " +
                            ", ".join(f"{k} {x or '(none)'}" for k, x in sorted(v.items())))
        elif key(next(iter(values))) is None:
            problems.append(f"{name}: version {next(iter(values))!r} is not MAJOR.MINOR.PATCH")
        else:
            current[name] = next(iter(values))

    if a.base:
        try:
            # --no-renames: a file moved between plugins changes both of them
            changed = git_paths("diff", "-z", "--name-only", "--no-renames", a.base,
                                "--", "plugins")
            changed += git_paths("ls-files", "-z", "--full-name", "--others",
                                 "--exclude-standard", "--", "plugins")

            def at_base(rel: str) -> str:
                try:
                    return git("show", f"{a.base}:{rel}")
                except RuntimeError:
                    raise FileNotFoundError(rel)
            try:
                old, _ = versions(at_base)
            except FileNotFoundError:
                old = {}
        except RuntimeError as e:
            print(f"check_versions.py: {e}", file=sys.stderr)
            return 2
        touched = sorted({p.split("/")[1] for p in changed if p.count("/") >= 2})
        for name in touched:
            before = old.get(name, {}).get("claude plugin.json")
            if name not in current or before is None:
                continue                       # new plugin, or already reported
            if key(before) is None or key(current[name]) <= key(before):
                problems.append(f"{name}: files changed since {a.base} but the version "
                                f"is still {current[name]} (was {before}); bump it")

    for p in problems:
        print(p)
    if not problems:
        print("versions ok: " + ", ".join(f"{n} {v}" for n, v in sorted(current.items())))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
