# Copyright (c) 2026 Bret Woz
# SPDX-License-Identifier: MIT
# Co-authored-by: Claude (Anthropic) <noreply@anthropic.com>
"""scripts/plugins.py with stub `claude` and `codex` commands on PATH."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "plugins.py"
spec = importlib.util.spec_from_file_location("plugins", SCRIPT)
plugins = importlib.util.module_from_spec(spec)
spec.loader.exec_module(plugins)
MP = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text())["name"]
NAMES = [p["name"] for p in json.loads((ROOT / ".claude-plugin" / "marketplace.json")
                                       .read_text())["plugins"]]

# The stub keeps each CLI's state in $STUB_STATE/<cli>.json and logs argv.
STUB = r'''#!/usr/bin/env python3
import json, os, sys
cli = os.path.basename(sys.argv[0]); a = sys.argv[1:]
path = os.path.join(os.environ["STUB_STATE"], cli + ".json")
st = json.load(open(path)) if os.path.exists(path) else {"mps": {}, "installed": {}}
with open(os.path.join(os.environ["STUB_STATE"], "log"), "a") as f:
    f.write(cli + " " + " ".join(a) + "\n")
mp = os.environ["STUB_MP"]; root = os.environ["STUB_ROOT"]
def save(): json.dump(st, open(path, "w"))
if a[:3] == ["plugin", "marketplace", "list"]:
    if cli == "claude":
        print(json.dumps([{"name": n, "source": "directory", "path": s}
                          if s.startswith("/") else {"name": n, "source": "github", "repo": s}
                          for n, s in st["mps"].items()]))
    else:
        print(json.dumps({"marketplaces": [{"name": n, "root": root,
              "marketplaceSource": {"sourceType": "local" if s.startswith("/") else "git",
                                    "source": s if s.startswith("/") else "https://github.com/" + s + ".git"}}
              for n, s in st["mps"].items()]}))
elif a[:3] == ["plugin", "marketplace", "add"]:
    st["mps"][mp] = a[3]; save(); print("added")
elif a[:3] in (["plugin", "marketplace", "update"], ["plugin", "marketplace", "upgrade"]):
    print("refreshed")
elif a[:2] == ["plugin", "list"]:
    if cli == "claude":
        print(json.dumps([{"id": k, "version": v} for k, v in st["installed"].items()]))
    else:
        print(json.dumps({"installed": [{"name": k.split("@")[0], "marketplaceName": mp,
                                         "version": v} for k, v in st["installed"].items()]}))
elif a[:2] in (["plugin", "install"], ["plugin", "add"]):
    name = a[2].split("@")[0]
    v = json.load(open(os.path.join(root, "plugins", name, ".codex-plugin", "plugin.json")))["version"]
    st["installed"][a[2]] = v; save(); print("Installed " + a[2])
elif a[:2] == ["plugin", "update"]:
    print("claude says: " + a[2])
'''


@pytest.fixture
def env(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for cli in ("claude", "codex"):
        (bindir / cli).write_text(STUB)
        (bindir / cli).chmod(0o755)
    state = tmp_path / "state"
    state.mkdir()
    e = dict(os.environ, PATH=f"{bindir}:/usr/bin:/bin", STUB_STATE=str(state),
             STUB_MP=MP, STUB_ROOT=str(ROOT))
    return e, state


def run(env, *args):
    e, _ = env
    r = subprocess.run([sys.executable, str(SCRIPT), *args], env=e,
                       capture_output=True, text=True)
    return r.returncode, r.stdout, r.stderr


def log(env) -> list[str]:
    p = env[1] / "log"
    return p.read_text().splitlines() if p.exists() else []


def test_install_adds_the_github_marketplace_and_every_plugin_to_both(env):
    code, out, _ = run(env, "install")
    assert code == 0
    assert "claude plugin marketplace add bretwoz-maker/skills_marketplace" in log(env)
    assert "codex plugin marketplace add bretwoz-maker/skills_marketplace" in log(env)
    for n in NAMES:
        assert f"claude {n}: installed" in out and f"codex {n}: installed" in out


def test_install_local_uses_this_checkout(env):
    run(env, "install", "--local", "--only", "codex")
    assert f"codex plugin marketplace add {ROOT}" in log(env)
    assert not any(line.startswith("claude ") for line in log(env))


def test_install_twice_changes_nothing(env):
    run(env, "install")
    before = len(log(env))
    code, out, _ = run(env, "install")
    assert code == 0 and "already installed" in out
    assert not any(" add " in l or " install " in l for l in log(env)[before:])


def test_install_local_refuses_a_marketplace_added_from_github(env):
    run(env, "install")
    before = len(log(env))
    code, out, _ = run(env, "install", "--local")
    assert code == 1
    assert f"claude: marketplace {MP} is already added from bretwoz-maker/skills_marketplace" in out
    assert f"remove it first (codex plugin marketplace remove {MP})" in out
    assert not any(" add " in l or " install " in l for l in log(env)[before:])


def test_install_from_github_refuses_a_local_marketplace(env):
    run(env, "install", "--local")
    code, out, _ = run(env, "install")
    assert code == 1 and f"is already added from {ROOT}" in out


@pytest.mark.parametrize("source, same", [
    ("bretwoz-maker/skills_marketplace", True),
    ("https://github.com/bretwoz-maker/skills_marketplace.git", True),
    ("https://github.com/bretwoz-maker/skills_marketplace", True),
    ("https://github.com/Bretwoz-Maker/Skills_Marketplace/", True),
    ("git@github.com:bretwoz-maker/skills_marketplace.git", True),
    ("ssh://git@github.com/bretwoz-maker/skills_marketplace.git", True),
    ("https://github.com/bretwoz-maker/skills_marketplace.git#main", True),
    ("https://github.com/bretwoz-maker/skills_marketplace-fork.git", False),
    ("https://github.com/someone/skills_marketplace.git", False),
    ("https://example.org/bretwoz-maker/skills_marketplace.git", False),
    ("https://github.com.evil/bretwoz-maker/skills_marketplace.git", False),
    ("/home/u/bretwoz-maker/skills_marketplace", False),
    ("", False),
])
def test_only_the_exact_github_repo_counts_as_the_github_source(source, same):
    assert plugins.same_source(source, local=False) is same


def test_update_reinstalls_in_codex_only_when_the_version_changed(env):
    run(env, "install", "--local")
    st = env[1] / "codex.json"
    data = json.loads(st.read_text())
    stale = f"{NAMES[0]}@{MP}"
    data["installed"][stale] = "0.0.1"
    st.write_text(json.dumps(data))
    before = len(log(env))
    code, out, _ = run(env, "update")
    new = log(env)[before:]
    assert code == 0
    assert f"codex plugin add {stale}" in new
    assert sum(1 for l in new if l.startswith("codex plugin add")) == 1
    assert f"codex {NAMES[0]}: updated from 0.0.1 to" in out
    assert "codex plugin marketplace upgrade" not in " ".join(new), "local: no upgrade"
    for n in NAMES:
        assert f"claude plugin update {n}@{MP}" in new
    assert out.rstrip().endswith("Restart Claude Code / Codex to load updated plugins.")


def test_update_upgrades_a_git_marketplace_in_codex(env):
    run(env, "install")
    before = len(log(env))
    run(env, "update")
    assert f"codex plugin marketplace upgrade {MP}" in log(env)[before:]


def test_update_before_install_says_so(env):
    code, out, _ = run(env, "update")
    assert code == 0
    assert f"claude: marketplace {MP} not added; run install first" in out


@pytest.mark.parametrize("args", [["install", "nope"], ["update", NAMES[0]], ["bogus"]])
def test_usage_errors_exit_2(env, args):
    code, _, err = run(env, *args)
    assert code == 2 and err.startswith("plugins.py: ")


def test_no_cli_on_path_is_an_error(env, tmp_path):
    e, _ = env
    r = subprocess.run([sys.executable, str(SCRIPT), "install"],
                       env=dict(e, PATH=str(tmp_path / "empty")),
                       capture_output=True, text=True)
    assert r.returncode == 2 and "neither claude nor codex" in r.stderr
