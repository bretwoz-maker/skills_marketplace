# Copyright (c) 2026 Bret Woz
# SPDX-License-Identifier: MIT
# Co-authored-by: Claude (Anthropic) <noreply@anthropic.com>
"""The common-issues-check scanner: each rule, its exceptions, output and exit codes."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = (Path(__file__).resolve().parents[2] / "plugins" / "common-issues-check" /
          "skills" / "common-issues-check" / "scripts" / "scan.py")


def scan(cwd: Path, *args: str):
    r = subprocess.run(["python3", str(SCRIPT), *args], cwd=cwd,
                       capture_output=True, text=True)
    return r.returncode, r.stdout, r.stderr


def rules(cwd: Path, *args: str) -> list[str]:
    code, out, _ = scan(cwd, "--json", *args)
    return sorted(h["rule"] for h in json.loads(out)["hints"])


def put(root: Path, rel: str, text: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


@pytest.mark.parametrize("rel, text, rule", [
    ("svc.service", "[Unit]\nRequires=postgresql.service\n", "requires-db"),
    ("a.py", 'SQL = "INSERT INTO t VALUES ($1) ON CONFLICT DO NOTHING"\n',
     "on-conflict-nothing"),
    ("a.py", "body = await resp.content.read(MAX)\n", "partial-read"),
    ("a.py", "log.warning('failed: %s', await r.text())\n", "remote-text-logged"),
    ("a.py", "log.info(f'using {password}')\n", "secret-in-log"),
    ("a.py", "s.post(TOKEN_URL, data=form)\n", "redirect-with-secret"),
    ("a.py", "requests.get(url)\n", "no-timeout-requests"),
    ("a.py", "aiohttp.ClientSession()\n", "no-timeout-session"),
    ("a.py", "r, w = await asyncio.open_connection(host, port)\n", "no-timeout-connect"),
    ("a.py", "try:\n    x()\nexcept Exception:\n    pass\n", "swallowed"),
    ("a.py", "logging.basicConfig(level=logging.DEBUG)\n", "root-debug"),
    ("a.py", "v = float(raw)\n", "no-isfinite"),
    ("tests/test_review_fixes.py", "def test_x():\n    pass\n", "test-named-after-review"),
    ("setup.sh", "#!/bin/bash\nset -e\necho \"DATABASE_URL=$url\" >> f\n", "unquoted-env-copy"),
    ("setup.sh", "#!/bin/bash\nset -e\nsystemctl enable --now svc\n", "enable-unchecked"),
    ("setup.sh", "#!/bin/bash\nset -e\ncp env /etc/default/svc\n", "env-mode"),
    ("setup.sh", "#!/bin/bash\necho hi\n", "no-errexit"),
    ("setup.sh", "#!/bin/bash\nset -e\nchmod 644 /etc/default/svc\nchmod 600 x\n",
     "world-readable"),
])
def test_each_rule_finds_its_pattern(tmp_path, rel, text, rule):
    put(tmp_path, rel, text)
    assert rule in rules(tmp_path)


@pytest.mark.parametrize("rel, text", [
    ("svc.service", "[Unit]\nWants=postgresql.service\nAfter=postgresql.service\n"),
    ("a.py", "s.post(TOKEN_URL, data=form,\n       allow_redirects=False)\n"),
    ("a.py", "requests.get(\n    url,\n    timeout=10)\n"),
    ("a.py", "aiohttp.ClientSession(timeout=T)\n"),
    ("a.py", "await asyncio.wait_for(asyncio.open_connection(h, p), 5)\n"),
    ("a.py", "try:\n    x()\nexcept Exception:\n    log.exception('x failed')\n"),
    ("a.py", "print(f'tokens saved to {token_file()}')\n"),
    ("a.py", "logging.basicConfig(level=logging.DEBUG)\n"
             "logging.getLogger('lib').setLevel(logging.WARNING)\n"),
    ("a.py", "import math\nv = float(raw)\nok = math.isfinite(v)\n"),
    ("setup.sh", "#!/bin/bash\nset -euo pipefail\n"
                 "grep -q placeholder /etc/default/svc && exit 1\n"
                 "install -m 600 env /etc/default/svc\nsystemctl enable --now svc\n"),
    ("README.md", "Requires=postgresql in prose is not scanned\n"),
    ("tests/test_agent_review.py", "def test_x():\n    assert True\n"),
])
def test_safe_code_gives_no_hint(tmp_path, rel, text):
    put(tmp_path, rel, text)
    assert rules(tmp_path) == []


def test_skips_virtualenvs_and_git(tmp_path):
    put(tmp_path, ".venv/lib/x.py", "requests.get(url)\n")
    put(tmp_path, ".git/hooks/x.py", "requests.get(url)\n")
    assert scan(tmp_path) == (0, "0 hints in 0 files\n", "")


def test_text_output_is_summarised_sorted_and_capped(tmp_path):
    put(tmp_path, "b.py", "requests.get(u)\nrequests.get(u)\nrequests.get(u)\n")
    put(tmp_path, "a.service", "Requires=postgresql.service\n")
    code, out, _ = scan(tmp_path, "--limit", "2")
    lines = out.splitlines()
    assert code == 1
    assert lines[0] == ("4 hints in 2 files: T1 data store outages 1, "
                        "T6 connections and timing 3")
    assert lines[1].startswith("T1 a.service:1 [requires-db]")
    assert lines[2].startswith("T6 b.py:1 [no-timeout-requests]")
    assert lines[3] == "… 2 more; use --limit 0 or narrow the paths"


def test_changed_only_scans_the_work_tree_changes(tmp_path):
    def git(*a):
        subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t",
                        "-c", "user.email=t@example.invalid", *a],
                       check=True, capture_output=True)
    put(tmp_path, "old.py", "requests.get(u)\n")
    git("init", "-q", "-b", "main")
    git("add", "-A")
    git("commit", "-qm", "base")
    put(tmp_path, "new.py", "requests.get(u)\n")
    code, out, _ = scan(tmp_path, "--changed", "--json")
    assert [h["path"] for h in json.loads(out)["hints"]] == ["new.py"]


def test_changed_finds_files_whose_names_git_would_quote(tmp_path):
    def git(*a):
        subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t",
                        "-c", "user.email=t@example.invalid", *a],
                       check=True, capture_output=True)
    put(tmp_path, "keep.txt", "x\n")
    git("init", "-q", "-b", "main")
    git("add", "-A")
    git("commit", "-qm", "base")
    put(tmp_path, "café.py", "requests.get(u)\n")
    put(tmp_path, "tab\tname.py", "requests.get(u)\n")
    code, out, _ = scan(tmp_path, "--changed", "--json")
    assert sorted(h["path"] for h in json.loads(out)["hints"]) == ["café.py", "tab\tname.py"]


def test_a_named_pipe_is_skipped_not_read(tmp_path):
    os.mkfifo(tmp_path / "pipe.py")
    put(tmp_path, "a.py", "requests.get(u)\n")
    r = subprocess.run(["python3", str(SCRIPT), "--json"], cwd=tmp_path,
                       capture_output=True, text=True, timeout=20)
    assert [h["path"] for h in json.loads(r.stdout)["hints"]] == ["a.py"]


@pytest.mark.parametrize("args", [["--limit", "-1"], ["--base", "main"],
                                  ["missing-dir"], ["--bogus"]])
def test_usage_errors_exit_2_with_one_line(tmp_path, args):
    code, out, err = scan(tmp_path, *args)
    assert code == 2 and out == "" and err.startswith("scan.py: ")


def test_changed_outside_git_is_a_usage_error(tmp_path):
    code, _, err = scan(tmp_path, "--changed")
    assert code == 2 and "git work tree" in err
