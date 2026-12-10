#!/usr/bin/env python3
# Copyright (c) 2026 Bret Woz
# SPDX-License-Identifier: MIT
# Co-authored-by: Claude (Anthropic) <noreply@anthropic.com>
"""Install or update this marketplace's plugins in Claude Code and Codex.

Usage: plugins.py install [--local] [--only claude|codex] [PLUGIN ...]
       plugins.py update  [--only claude|codex]

install  adds the marketplace to each CLI found on PATH (from GitHub by
         default; --local uses this checkout, for trying changes before they
         are merged), then installs the named plugins (default: all).
update   refreshes the marketplace in each CLI and updates every plugin of it
         that is installed there. A plugin updates only when its version
         changed. Restart the CLI afterwards.

Exit codes: 0 ok, 1 a CLI command failed, 2 usage error or no CLI found.
Example: scripts/plugins.py update
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GITHUB_SOURCE = "bretwoz-maker/skills_marketplace"
TIMEOUT_S = 300


def catalog() -> tuple[str, list[str]]:
    data = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text())
    return data["name"], [p["name"] for p in data["plugins"]]


def run(cmd: list[str]) -> tuple[int, str]:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT_S,
                           stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return 124, f"timed out after {TIMEOUT_S} s"
    out = "\n".join(ln for ln in (r.stdout + r.stderr).splitlines()
                    if ln.strip() and not ln.startswith("WARNING:"))
    return r.returncode, out


def last_line(text: str) -> str:
    lines = text.strip().splitlines()
    return lines[-1].strip() if lines else ""


def json_out(cmd: list[str]):
    code, out = run(cmd)
    if code != 0:
        raise RuntimeError(f"{' '.join(cmd[:3])}: {last_line(out)}")
    start = min((i for i in (out.find("["), out.find("{")) if i >= 0), default=-1)
    return json.loads(out[start:]) if start >= 0 else None


class Claude:
    name = "claude"

    def _marketplace(self, mp: str) -> dict | None:
        return next((m for m in json_out(["claude", "plugin", "marketplace", "list",
                                          "--json"]) or [] if m.get("name") == mp), None)

    def marketplaces(self, mp: str) -> bool:
        return self._marketplace(mp) is not None

    def registered(self, mp: str) -> str:
        """Where the marketplace comes from: a local path, or the remote's text."""
        m = self._marketplace(mp) or {}
        if m.get("source") in ("directory", "file"):
            return m.get("path") or m.get("installLocation", "")
        return m.get("url") or m.get("repo") or m.get("source", "")

    def add_marketplace(self, source: str) -> tuple[int, str]:
        return run(["claude", "plugin", "marketplace", "add", source])

    def refresh(self, mp: str) -> tuple[int, str]:
        return run(["claude", "plugin", "marketplace", "update", mp])

    def installed(self, mp: str) -> dict[str, str]:
        return {p["id"].split("@")[0]: p.get("version", "?")
                for p in json_out(["claude", "plugin", "list", "--json"]) or []
                if p.get("id", "").endswith("@" + mp)}

    def install(self, plugin: str, mp: str) -> tuple[int, str]:
        return run(["claude", "plugin", "install", f"{plugin}@{mp}"])

    def update(self, plugin: str, mp: str, _old: str) -> tuple[int, str]:
        return run(["claude", "plugin", "update", f"{plugin}@{mp}"])


class Codex:
    name = "codex"

    def _marketplace(self, mp: str) -> dict | None:
        data = json_out(["codex", "plugin", "marketplace", "list", "--json"]) or {}
        return next((m for m in data.get("marketplaces", []) if m.get("name") == mp), None)

    def marketplaces(self, mp: str) -> bool:
        return self._marketplace(mp) is not None

    def registered(self, mp: str) -> str:
        src = (self._marketplace(mp) or {}).get("marketplaceSource", {})
        return src.get("source", "")

    def add_marketplace(self, source: str) -> tuple[int, str]:
        return run(["codex", "plugin", "marketplace", "add", source])

    def refresh(self, mp: str) -> tuple[int, str]:
        m = self._marketplace(mp)
        if m and m.get("marketplaceSource", {}).get("sourceType") == "local":
            return 0, "local marketplace: read from its folder"
        return run(["codex", "plugin", "marketplace", "upgrade", mp])

    def installed(self, mp: str) -> dict[str, str]:
        data = json_out(["codex", "plugin", "list", "--json"]) or {}
        return {p["name"]: p.get("version", "?") for p in data.get("installed", [])
                if p.get("marketplaceName") == mp}

    def install(self, plugin: str, mp: str) -> tuple[int, str]:
        return run(["codex", "plugin", "add", f"{plugin}@{mp}"])

    def offered_version(self, plugin: str, mp: str) -> str | None:
        m = self._marketplace(mp)
        if not m:
            return None
        manifest = Path(m["root"]) / "plugins" / plugin / ".codex-plugin" / "plugin.json"
        try:
            return json.loads(manifest.read_text()).get("version")
        except (OSError, ValueError):
            return None

    def update(self, plugin: str, mp: str, old: str) -> tuple[int, str]:
        new = self.offered_version(plugin, mp)
        if new is None:
            return 1, "can't read the marketplace's copy of the plugin"
        if new == old:
            return 0, f"already at the latest version ({old})"
        code, out = self.install(plugin, mp)
        return code, (f"updated from {old} to {new}" if code == 0 else out)


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


GITHUB_FORMS = re.compile(
    r"^(?:https://github\.com/|ssh://git@github\.com/|git@github\.com:)?"
    r"(?P<repo>[\w.-]+/[\w.-]+?)(?:\.git)?/?(?:#.*)?$", re.IGNORECASE)


def github_repo(source: str) -> str | None:
    """'owner/repo' for a GitHub source in any form the CLIs report, else None."""
    m = GITHUB_FORMS.match(source.strip())
    return m.group("repo").lower() if m else None


def same_source(registered: str, local: bool) -> bool:
    """Is a registered marketplace the one this install asked for?"""
    if local:
        return bool(registered) and Path(registered).resolve() == ROOT
    return github_repo(registered) == GITHUB_SOURCE.lower()


def main(argv: list[str] | None = None) -> int:
    ap = _Parser(add_help=False)
    ap.add_argument("action", nargs="?", choices=["install", "update"])
    ap.add_argument("plugins", nargs="*")
    ap.add_argument("--local", action="store_true")
    ap.add_argument("--only", choices=["claude", "codex"])
    ap.add_argument("-h", "--help", action="store_true")
    try:
        a = ap.parse_args(argv)
    except ValueError as e:
        print(f"plugins.py: {e}", file=sys.stderr)
        print("usage: plugins.py install|update [--local] [--only claude|codex] "
              "[PLUGIN ...]", file=sys.stderr)
        return 2
    if a.help or not a.action:
        print(__doc__.strip())
        return 0 if a.help else 2
    mp, names = catalog()
    unknown = [p for p in a.plugins if p not in names]
    if unknown or (a.plugins and a.action == "update"):
        print("plugins.py: " + (f"unknown plugin: {', '.join(unknown)}" if unknown
                                else "update takes no plugin names"), file=sys.stderr)
        return 2
    clis = [c for c in (Claude(), Codex())
            if (a.only in (None, c.name)) and shutil.which(c.name)]
    if not clis:
        print("plugins.py: neither claude nor codex is on PATH", file=sys.stderr)
        return 2

    status = 0
    for cli in clis:
        try:
            if a.action == "install":
                if cli.marketplaces(mp):
                    have_src = cli.registered(mp)
                    if not same_source(have_src, a.local):
                        want = str(ROOT) if a.local else GITHUB_SOURCE
                        print(f"{cli.name}: marketplace {mp} is already added from "
                              f"{have_src or 'another source'}, not {want}; remove it "
                              f"first ({cli.name} plugin marketplace remove {mp})")
                        status = 1
                        continue
                else:
                    code, out = cli.add_marketplace(str(ROOT) if a.local else GITHUB_SOURCE)
                    if code:
                        print(f"{cli.name}: adding the marketplace failed: {last_line(out)}")
                        status = 1
                        continue
                have = cli.installed(mp)
                for p in a.plugins or names:
                    if p in have:
                        print(f"{cli.name} {p}: already installed ({have[p]})")
                        continue
                    code, out = cli.install(p, mp)
                    print(f"{cli.name} {p}: " + ("installed" if code == 0 else
                                                 f"failed: {last_line(out)}"))
                    status |= code != 0
            else:
                if not cli.marketplaces(mp):
                    print(f"{cli.name}: marketplace {mp} not added; run install first")
                    continue
                code, out = cli.refresh(mp)
                if code:
                    print(f"{cli.name}: refreshing the marketplace failed: {last_line(out)}")
                    status = 1
                    continue
                have = cli.installed(mp)
                if not have:
                    print(f"{cli.name}: no plugins of {mp} installed")
                for p, old in sorted(have.items()):
                    code, out = cli.update(p, mp, old)
                    print(f"{cli.name} {p}: {last_line(out)}")
                    status |= code != 0
        except (RuntimeError, ValueError, KeyError) as e:
            print(f"{cli.name}: {e}")
            status = 1
    if a.action == "update" and status == 0:
        print("Restart Claude Code / Codex to load updated plugins.")
    return status


if __name__ == "__main__":
    sys.exit(main())
