# Copyright (c) 2026 Bret Woz
# SPDX-License-Identifier: MIT
# Co-authored-by: Claude (Anthropic) <noreply@anthropic.com>
"""Repository layout: both marketplaces, every plugin and every skill."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CLAUDE_MP = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text())
CODEX_MP = json.loads((ROOT / ".agents" / "plugins" / "marketplace.json").read_text())
PLUGINS = [p["name"] for p in CLAUDE_MP["plugins"]]
SKILLS = sorted((ROOT / "plugins").glob("*/skills/*/SKILL.md"))
FOOTER = "<!-- Co-authored-by: Claude (Anthropic) <noreply@anthropic.com> -->"
PY_HEADER = ["# Copyright (c) 2026 Bret Woz", "# SPDX-License-Identifier: MIT",
             "# Co-authored-by: Claude (Anthropic) <noreply@anthropic.com>"]


def frontmatter(path: Path) -> dict[str, str]:
    text = path.read_text()
    assert text.startswith("---\n"), f"{path}: frontmatter must come first"
    block = text[4:text.index("\n---\n", 4)]
    out = {}
    for line in block.splitlines():
        k, _, v = line.partition(":")
        out[k.strip()] = v.strip()
    return out


def test_both_marketplaces_list_the_same_plugins():
    assert CLAUDE_MP["name"] == CODEX_MP["name"]
    assert sorted(PLUGINS) == sorted(p["name"] for p in CODEX_MP["plugins"])
    assert sorted(PLUGINS) == sorted(p.name for p in (ROOT / "plugins").iterdir())


@pytest.mark.parametrize("plugin", PLUGINS)
def test_each_plugin_has_both_manifests_pointing_at_its_skills(plugin):
    base = ROOT / "plugins" / plugin
    claude = json.loads((base / ".claude-plugin" / "plugin.json").read_text())
    codex = json.loads((base / ".codex-plugin" / "plugin.json").read_text())
    assert claude["name"] == codex["name"] == plugin
    assert codex["skills"] == "./skills/"
    assert list((base / "skills").glob("*/SKILL.md")), "a plugin ships at least one skill"
    entry = next(p for p in CODEX_MP["plugins"] if p["name"] == plugin)
    assert entry["source"] == {"source": "local", "path": f"./plugins/{plugin}"}
    entry = next(p for p in CLAUDE_MP["plugins"] if p["name"] == plugin)
    assert entry["source"] == f"./plugins/{plugin}"


@pytest.mark.parametrize("skill", SKILLS, ids=lambda p: p.parent.name)
def test_skill_frontmatter_works_for_both_agents(skill):
    fm = frontmatter(skill)
    assert set(fm) == {"name", "description"}, "only the fields both agents read"
    assert fm["name"] == skill.parent.name
    assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", fm["name"])
    assert 0 < len(fm["description"]) <= 1024
    assert skill.read_text().rstrip().endswith(FOOTER)


@pytest.mark.parametrize("skill", SKILLS, ids=lambda p: p.parent.name)
def test_skill_files_it_names_exist(skill):
    text = skill.read_text()
    for rel in re.findall(r"<skill-dir>/([\w./-]+)", text) + \
            re.findall(r"\]\(((?:references|scripts)/[\w./-]+)\)", text):
        assert (skill.parent / rel).is_file(), f"{skill}: {rel} is missing"


def test_no_skill_names_a_single_agents_tool():
    """Skills are shared, so they must not depend on one agent's tool names."""
    tool_names = re.compile(r"\b(Bash|Read|Edit|Write|Grep|Glob|TodoWrite)\(|"
                            r"\bshell_command\b|\bapply_patch\b")
    for skill in SKILLS:
        assert not tool_names.search(skill.read_text()), skill


def test_scripts_have_the_header_and_are_executable():
    scripts = [p for p in ROOT.rglob("*.py")
               if ".venv" not in p.parts and "tests" not in p.parts]
    assert scripts
    for p in scripts:
        lines = p.read_text().splitlines()
        assert lines[0] == "#!/usr/bin/env python3", p
        assert lines[1:4] == PY_HEADER, p
        assert os.access(p, os.X_OK), f"{p} is not executable"


def test_markdown_ends_with_the_footer():
    for p in ROOT.rglob("*.md"):
        if ".venv" in p.parts or ".pytest_cache" in p.parts:
            continue
        assert p.read_text().rstrip().endswith(FOOTER), p
