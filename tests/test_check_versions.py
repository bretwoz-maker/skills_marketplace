# Copyright (c) 2026 Bret Woz
# SPDX-License-Identifier: MIT
# Co-authored-by: Claude (Anthropic) <noreply@anthropic.com>
"""scripts/check_versions.py on a small throwaway marketplace in git."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_versions.py"


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj))


def set_version(root: Path, name: str, version: str, only: str | None = None) -> None:
    targets = {"claude": root / f"plugins/{name}/.claude-plugin/plugin.json",
               "codex": root / f"plugins/{name}/.codex-plugin/plugin.json"}
    for kind, path in targets.items():
        if only in (None, kind):
            write_json(path, {"name": name, "version": version})
    mp = root / ".claude-plugin/marketplace.json"
    data = json.loads(mp.read_text())
    for p in data["plugins"]:
        if p["name"] == name and only in (None, "entry"):
            p["version"] = version
    mp.write_text(json.dumps(data))


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


@pytest.fixture
def market(tmp_path):
    root = tmp_path / "m"
    (root / "scripts").mkdir(parents=True)
    shutil.copy(SCRIPT, root / "scripts" / "check_versions.py")
    write_json(root / ".claude-plugin/marketplace.json",
               {"name": "mp", "plugins": [{"name": "a", "source": "./plugins/a"}]})
    write_json(root / ".agents/plugins/marketplace.json",
               {"name": "mp", "plugins": [{"name": "a"}]})
    set_version(root, "a", "1.0.0")
    (root / "plugins/a/skills/s").mkdir(parents=True)
    (root / "plugins/a/skills/s/SKILL.md").write_text("one\n")
    git(root, "init", "-q", "-b", "main")
    git(root, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
        "add", "-A")
    git(root, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
        "commit", "-qm", "base")
    return root


def check(root: Path, *args: str):
    r = subprocess.run(["python3", str(root / "scripts" / "check_versions.py"), *args],
                       capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


def test_agreeing_versions_pass(market):
    assert check(market) == (0, "versions ok: a 1.0.0\n")


@pytest.mark.parametrize("only", ["claude", "codex", "entry"])
def test_any_manifest_out_of_step_fails(market, only):
    set_version(market, "a", "1.0.1", only=only)
    code, out = check(market)
    assert code == 1 and "a: versions differ" in out


def test_a_changed_plugin_without_a_bump_fails(market):
    (market / "plugins/a/skills/s/SKILL.md").write_text("two\n")
    code, out = check(market, "--base", "main")
    assert code == 1
    assert "a: files changed since main but the version is still 1.0.0" in out


def test_a_changed_plugin_with_a_bump_passes(market):
    (market / "plugins/a/skills/s/SKILL.md").write_text("two\n")
    set_version(market, "a", "1.1.0")
    assert check(market, "--base", "main")[0] == 0


def test_a_new_untracked_file_counts_as_a_change(market):
    (market / "plugins/a/skills/s/extra.md").write_text("new\n")
    assert check(market, "--base", "main")[0] == 1


def test_a_version_going_down_fails(market):
    (market / "plugins/a/skills/s/SKILL.md").write_text("two\n")
    set_version(market, "a", "0.9.0")
    assert check(market, "--base", "main")[0] == 1


def test_marketplaces_listing_different_plugins_fail(market):
    write_json(market / ".agents/plugins/marketplace.json",
               {"name": "mp", "plugins": [{"name": "a"}, {"name": "b"}]})
    code, out = check(market)
    assert code == 1 and "marketplaces list different plugins" in out


def test_a_file_moved_between_plugins_changes_both(market):
    write_json(market / ".claude-plugin/marketplace.json",
               {"name": "mp", "plugins": [{"name": "a"}, {"name": "b"}]})
    write_json(market / ".agents/plugins/marketplace.json",
               {"name": "mp", "plugins": [{"name": "a"}, {"name": "b"}]})
    set_version(market, "a", "1.0.0")
    set_version(market, "b", "1.0.0")
    (market / "plugins/b/skills/t").mkdir(parents=True)
    git(market, "add", "-A")
    git(market, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
        "commit", "-qm", "two plugins")
    git(market, "mv", "plugins/a/skills/s/SKILL.md", "plugins/b/skills/t/SKILL.md")
    set_version(market, "b", "1.1.0")
    code, out = check(market, "--base", "HEAD")
    assert code == 1 and "a: files changed since HEAD" in out


def test_a_changed_file_with_a_non_ascii_name_counts(market):
    (market / "plugins/a/skills/s/café.md").write_text("x\n")
    git(market, "add", "-A")
    code, out = check(market, "--base", "main")
    assert code == 1 and "a: files changed" in out


def test_a_bad_base_is_a_usage_error(market):
    assert check(market, "--base", "no-such-ref")[0] == 2
