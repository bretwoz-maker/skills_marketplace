# Copyright (c) 2026 Bret Woz
# SPDX-License-Identifier: MIT
# Co-authored-by: Claude (Anthropic) <noreply@anthropic.com>
"""Tests for plugins/agent-review/skills/agent-review/scripts/agent_review.py, using stub reviewers."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "plugins" / "agent-review" / "skills" / "agent-review" / "scripts" / "agent_review.py"

spec = importlib.util.spec_from_file_location("agent_review", SCRIPT)
ar = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ar)

# One stub serves as both `claude` and `codex`: it logs its argv and stdin, then
# answers in that tool's output format with the review in $STUB_REVIEW.
STUB = r'''#!/usr/bin/env python3
import json, os, sys
argv = sys.argv[1:]
prompt = sys.stdin.read()
with open(os.environ["STUB_LOG"], "a") as f:
    f.write(json.dumps({"tool": os.path.basename(sys.argv[0]), "argv": argv,
                        "prompt": prompt, "guard": os.environ.get("AGENT_REVIEW_ACTIVE")}) + "\n")
review = json.loads(os.environ["STUB_REVIEW"])
session = os.environ.get("STUB_SESSION", "sess-1")
if os.path.basename(sys.argv[0]) == "claude":
    print(json.dumps({"type": "result", "subtype": "success", "is_error": False,
                      "session_id": session, "result": json.dumps(review),
                      "structured_output": review}))
else:
    out = argv[argv.index("-o") + 1]
    print(json.dumps({"type": "thread.started", "thread_id": session}))
    with open(out, "w") as f:
        f.write(json.dumps(review))
    print(json.dumps({"type": "turn.completed"}))
'''

FINDING = {"id": "F1", "severity": "major", "status": "open", "file": "a.py",
           "line": 2, "title": "Wrong result", "detail": "Returns x instead of y."}


def review(verdict="changes_requested", findings=(FINDING,)):
    return {"verdict": verdict, "summary": "One problem.", "findings": list(findings)}


@pytest.fixture
def repo(tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("claude", "codex"):
        p = bindir / name
        p.write_text(STUB)
        p.chmod(0o755)
    work = tmp_path / "repo"
    work.mkdir()
    run = lambda *a: subprocess.run(["git", *a], cwd=work, check=True, capture_output=True)
    run("init", "-q")
    (work / "a.py").write_text("x = 1\n")
    run("add", ".")
    run("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
    (work / "a.py").write_text("x = 2\n")
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("STUB_LOG", str(tmp_path / "log.jsonl"))
    monkeypatch.setenv("STUB_REVIEW", json.dumps(review()))
    monkeypatch.delenv("AGENT_REVIEW_ACTIVE", raising=False)
    monkeypatch.chdir(work)
    return work


def calls(repo):
    log = Path(os.environ["STUB_LOG"])
    return [json.loads(ln) for ln in log.read_text().splitlines()] if log.exists() else []


def run_script(*args, env=None):
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True,
                          text=True, env=env)


def test_start_codex_reports_findings_and_saves_state(repo):
    p = run_script("start", "--reviewer", "codex", "--context", "Bumps x.")
    assert p.returncode == 1, p.stderr
    assert "session: sess-1  round: 1/5  verdict: changes_requested" in p.stdout
    assert "[F1 major] a.py:2 — Wrong result" in p.stdout
    assert "reply --session sess-1 --message-file -" in p.stdout
    sdir = repo / ".git" / "agent-review" / "sess-1"
    assert json.loads((sdir / "state.json").read_text())["round"] == 1
    assert "Returns x instead of y." in (sdir / "round-1.md").read_text()
    (c,) = calls(repo)
    assert c["argv"][:2] == ["exec", "--json"]
    assert 'sandbox_mode="read-only"' in c["argv"]
    assert c["guard"] == "1"
    assert "Bumps x." in c["prompt"]
    assert "  git diff --cached\n  git diff\n" in c["prompt"]


def test_reply_resumes_same_session_and_approves(repo, monkeypatch):
    run_script("start", "--reviewer", "codex")
    monkeypatch.setenv("STUB_REVIEW", json.dumps(
        review("approved", [dict(FINDING, status="resolved")])))
    p = run_script("reply", "--session", "sess-1", "--message", "F1: fixed.")
    assert p.returncode == 0, p.stderr
    assert "round: 2/5  verdict: approved" in p.stdout
    assert "open findings: 0 (1 resolved/withdrawn not shown)" in p.stdout
    assert "Wrong result" not in p.stdout
    c = calls(repo)[-1]
    assert c["argv"][:3] == ["exec", "resume", "--json"]
    assert c["argv"][-2:] == ["sess-1", "-"]
    assert "F1: fixed." in c["prompt"] and "Round 2" in c["prompt"]
    assert "run: git diff --cached; git diff; git ls-files" in c["prompt"]


def test_open_major_overrides_approved_verdict(repo, monkeypatch):
    monkeypatch.setenv("STUB_REVIEW", json.dumps(review("approved")))
    p = run_script("start", "--reviewer", "claude")
    assert p.returncode == 1
    assert "verdict: changes_requested" in p.stdout


def test_open_nit_allows_approval(repo, monkeypatch):
    monkeypatch.setenv("STUB_REVIEW", json.dumps(
        review("approved", [dict(FINDING, severity="nit")])))
    p = run_script("start", "--reviewer", "claude")
    assert p.returncode == 0
    assert "[F1 nit]" in p.stdout


def test_round_limit(repo):
    p = run_script("start", "--reviewer", "codex", "--max-rounds", "1")
    assert p.returncode == 3
    assert "round limit reached" in p.stdout
    n = len(calls(repo))
    p = run_script("reply", "--session", "sess-1", "--message", "x")
    assert p.returncode == 3
    assert len(calls(repo)) == n  # the reviewer was not called again


def test_claude_command_and_json_output(repo):
    p = run_script("start", "--reviewer", "claude", "--model", "m1", "--effort", "high", "--json")
    out = json.loads(p.stdout)
    assert out["session"] == "sess-1" and out["verdict"] == "changes_requested"
    assert out["open_findings"][0]["id"] == "F1"
    argv = calls(repo)[0]["argv"]
    for flag in ("-p", "--json-schema", "--strict-mcp-config", "--disable-slash-commands"):
        assert flag in argv
    assert argv[argv.index("--permission-mode") + 1] == "dontAsk"
    assert argv[argv.index("--model") + 1] == "m1"
    p = run_script("reply", "--session", "sess-1", "--message", "ok")
    argv = calls(repo)[-1]["argv"]
    assert argv[argv.index("--resume") + 1] == "sess-1"
    assert argv[argv.index("--model") + 1] == "m1"  # kept from the first round


def test_reply_rejects_wrong_reviewer_and_unknown_session(repo):
    run_script("start", "--reviewer", "codex")
    p = run_script("reply", "--session", "sess-1", "--reviewer", "claude", "--message", "x")
    assert p.returncode == 2 and "belongs to codex" in p.stderr
    p = run_script("reply", "--session", "nope", "--message", "x")
    assert p.returncode == 2 and "unknown session" in p.stderr


def test_nothing_to_review(repo):
    subprocess.run(["git", "checkout", "a.py"], cwd=repo, check=True)
    p = run_script("start", "--reviewer", "codex")
    assert p.returncode == 2 and "nothing to review" in p.stderr
    assert calls(repo) == []


def test_guard_blocks_nested_review(repo):
    p = run_script("start", "--reviewer", "codex", env={**os.environ, "AGENT_REVIEW_ACTIVE": "1"})
    assert p.returncode == 2 and "inside a review session" in p.stderr
    assert calls(repo) == []


def test_untracked_files_are_listed(repo):
    (repo / "new.py").write_text("y = 1\n")
    run_script("start", "--reviewer", "codex")
    assert "new.py (untracked)" in calls(repo)[0]["prompt"]
    run_script("start", "--reviewer", "codex", "--no-untracked")
    assert "new.py" not in calls(repo)[-1]["prompt"]


def test_diff_spec_scopes(repo):
    assert ar.diff_spec(repo, "staged", None, True)["cmds"] == ["git diff --cached"]
    spec = ar.diff_spec(repo, "unstaged", None, True)
    assert spec["cmds"][0] == "git diff" and spec["untracked"]
    assert ar.diff_spec(repo, "all", None, False)["cmds"] == ["git diff --cached", "git diff"]
    base = ar.diff_spec(repo, "all", "HEAD", False)
    assert base["cmds"][0].startswith("git diff --cached ") and base["cmds"][1] == "git diff"
    assert "since HEAD" in base["desc"]


def test_diff_spec_without_commits(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    spec = ar.diff_spec(tmp_path, "all", None, True)
    assert spec["cmds"][:2] == [f"git diff --cached {ar.EMPTY_TREE}", "git diff"]


def test_claude_modes(tmp_path):
    sandboxed = ar.claude_settings(tmp_path, True)
    assert sandboxed["sandbox"]["filesystem"]["denyWrite"] == [str(tmp_path)]
    assert sandboxed["sandbox"]["network"]["allowedDomains"] == []
    assert sandboxed["sandbox"]["failIfUnavailable"] is True
    cmd = ar.claude_cmd(tmp_path, None, None, None, True)
    assert cmd[cmd.index("--tools") + 1] == "Read,Grep,Glob,Bash"
    # Without a sandbox there is no Bash at all: no allowlist can stop
    # "read-only" commands from writing (git diff --output=FILE).
    restricted = ar.claude_settings(tmp_path, False)
    assert "sandbox" not in restricted and "allow" not in restricted["permissions"]
    cmd = ar.claude_cmd(tmp_path, None, None, None, False)
    assert cmd[cmd.index("--tools") + 1] == "Read,Grep,Glob"


def test_unsandboxed_reviewer_gets_a_diff_file(repo):
    (repo / "new.py").write_text("y = 1\n")
    top, state_dir = ar.repo_paths()
    spec = ar.diff_spec(top, "all", None, True)
    see, rule, patch = ar.how_to_see(top, spec, False, state_dir)
    assert str(patch) in see
    text = patch.read_text()
    assert patch.parent == state_dir / "patches"
    assert "-x = 1" in text and "+x = 2" in text and "new.py" in text
    assert "cannot run commands" in rule


def test_staged_change_reverted_in_worktree_is_reviewed(repo):
    subprocess.run(["git", "add", "a.py"], cwd=repo, check=True)
    (repo / "a.py").write_text("x = 1\n")  # worktree back to HEAD, index still changed
    p = run_script("start", "--reviewer", "codex")
    assert p.returncode == 1, p.stderr
    assert "a.py" in calls(repo)[0]["prompt"]


def test_sessions_are_per_worktree(repo, tmp_path):
    run_script("start", "--reviewer", "codex")
    subprocess.run(["git", "add", "a.py"], cwd=repo, check=True)
    wt = tmp_path / "wt"
    subprocess.run(["git", "worktree", "add", "-q", str(wt)], cwd=repo, check=True)
    p = subprocess.run([sys.executable, str(SCRIPT), "reply", "--session", "sess-1",
                        "--message", "x"], cwd=wt, capture_output=True, text=True)
    assert p.returncode == 2 and "unknown session" in p.stderr


@pytest.mark.parametrize("bad", [
    {"verdict": "approved"},
    {"verdict": "approved", "summary": "s", "findings": [{"id": "F1"}]},
    {"verdict": "ok", "summary": "s", "findings": []},
    {"verdict": "approved", "summary": "s", "findings": [dict(FINDING, severity="huge")]},
    {"verdict": "approved", "summary": "s", "findings": [FINDING, FINDING]},
])
def test_malformed_review_is_an_error(repo, monkeypatch, bad):
    monkeypatch.setenv("STUB_REVIEW", json.dumps(bad))
    p = run_script("start", "--reviewer", "claude")
    assert p.returncode == 2 and "malformed review" in p.stderr
    assert not (repo / ".git" / "agent-review" / "sess-1").exists()


def test_output_is_capped(repo, monkeypatch):
    many = [dict(FINDING, id=f"F{i}", detail="d" * 3000) for i in range(1, 21)]
    monkeypatch.setenv("STUB_REVIEW", json.dumps(review(findings=many)))
    p = run_script("start", "--reviewer", "codex", "--limit", "3")
    assert p.stdout.count("[F") == 3
    assert "… 17 more open findings" in p.stdout
    assert "(truncated; see full review)" in p.stdout
    assert len(p.stdout) < 6000
    full = (repo / ".git" / "agent-review" / "sess-1" / "round-1.md").read_text()
    assert full.count("## F") == 20 and "d" * 3000 in full


def test_load_json_text_accepts_fenced_json():
    assert ar.load_json_text('```json\n{"a": 1}\n```', "x") == {"a": 1}
    with pytest.raises(ar.ReviewError):
        ar.load_json_text("not json", "x")


def test_reply_message_from_stdin(repo):
    run_script("start", "--reviewer", "codex")
    p = subprocess.run([sys.executable, str(SCRIPT), "reply", "--session", "sess-1",
                        "--message-file", "-"], input="F1: fixed via stdin.",
                       capture_output=True, text=True)
    assert p.returncode == 1, p.stderr
    assert "F1: fixed via stdin." in calls(repo)[-1]["prompt"]


def test_bad_state_and_crashes_exit_2_not_1(repo):
    run_script("start", "--reviewer", "codex")
    state_file = repo / ".git" / "agent-review" / "sess-1" / "state.json"
    state = json.loads(state_file.read_text())
    del state["top"]
    state_file.write_text(json.dumps(state))
    p = run_script("reply", "--session", "sess-1", "--message", "x")
    assert p.returncode == 2 and "lacks top" in p.stderr
    state_file.write_text("{not json")
    p = run_script("reply", "--session", "sess-1", "--message", "x")
    assert p.returncode == 2 and "cannot read" in p.stderr


def test_unexpected_exception_exits_2(monkeypatch, capsys):
    def boom(args):
        raise KeyError("x")
    monkeypatch.delenv("AGENT_REVIEW_ACTIVE", raising=False)
    monkeypatch.setattr(ar, "cmd_start", boom)
    assert ar.main(["start", "--reviewer", "codex"]) == 2
    assert "internal error: KeyError" in capsys.readouterr().err


def test_patch_file_is_removed_after_reviewer_runs(repo, monkeypatch):
    monkeypatch.setattr(ar, "claude_sandbox_available", lambda: False)
    monkeypatch.setattr(ar, "run_reviewer", lambda *a: (_ for _ in ()).throw(ar.ReviewError("x")))
    monkeypatch.chdir(repo)
    assert ar.main(["start", "--reviewer", "claude"]) == 2
    patches = repo / ".git" / "agent-review" / "patches"
    assert patches.is_dir() and list(patches.iterdir()) == []


def test_dropped_blocker_is_carried_forward_and_blocks_approval(repo, monkeypatch):
    blocker = dict(FINDING, severity="blocker")
    monkeypatch.setenv("STUB_REVIEW", json.dumps(review(findings=[blocker])))
    run_script("start", "--reviewer", "codex")
    monkeypatch.setenv("STUB_REVIEW", json.dumps(review("approved", [])))
    p = run_script("reply", "--session", "sess-1", "--message", "done")
    assert p.returncode == 1
    assert "verdict: changes_requested" in p.stdout
    assert "[F1 blocker]" in p.stdout and "carried forward" in p.stdout
    # A later round that resolves it explicitly can approve.
    monkeypatch.setenv("STUB_REVIEW", json.dumps(review("approved", [dict(blocker, status="resolved")])))
    p = run_script("reply", "--session", "sess-1", "--message", "fixed")
    assert p.returncode == 0


def test_summary_and_title_are_capped(repo, monkeypatch):
    long = review(findings=[dict(FINDING, title="t" * 1000)])
    long["summary"] = "s" * 5000
    monkeypatch.setenv("STUB_REVIEW", json.dumps(long))
    p = run_script("start", "--reviewer", "codex")
    assert "s" * 601 not in p.stdout and "t" * 201 not in p.stdout
    out = json.loads(run_script("start", "--reviewer", "codex", "--json").stdout)
    assert len(out["summary"]) < 700


@pytest.mark.parametrize("damage", ["delete", "garbage", "invalid"])
def test_reply_requires_valid_previous_round(repo, damage):
    run_script("start", "--reviewer", "codex")
    prev = repo / ".git" / "agent-review" / "sess-1" / "round-1.json"
    if damage == "delete":
        prev.unlink()
    elif damage == "garbage":
        prev.write_text("{nope")
    else:
        prev.write_text(json.dumps({"verdict": "approved"}))
    n = len(calls(repo))
    p = run_script("reply", "--session", "sess-1", "--message", "x")
    assert p.returncode == 2, p.stdout
    assert "round 1" in p.stderr
    assert len(calls(repo)) == n  # the reviewer was not called


def test_sandbox_check_runs_the_nested_userns_probe(monkeypatch):
    monkeypatch.setattr(ar.platform, "system", lambda: "Linux")
    monkeypatch.setattr(ar.shutil, "which", lambda c: f"/usr/bin/{c}")
    seen = []

    def fake_run(cmd, **kw):
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, rc)

    monkeypatch.setattr(ar.subprocess, "run", fake_run)
    rc = 1
    assert ar.claude_sandbox_available() is False
    rc = 0
    assert ar.claude_sandbox_available() is True
    assert seen[0] == ar.NESTED_USERNS_PROBE
    monkeypatch.setattr(ar.shutil, "which", lambda c: None if c == "socat" else "/x")
    assert ar.claude_sandbox_available() is False


def test_tally_line_and_stats(repo, monkeypatch):
    f1 = dict(FINDING, id="F1", severity="blocker")
    f2 = dict(FINDING, id="F2", severity="minor")
    f3 = dict(FINDING, id="F3", severity="nit")
    monkeypatch.setenv("STUB_REVIEW", json.dumps(review(findings=[f1, f2, f3])))
    p = run_script("start", "--reviewer", "codex")
    assert "tally: 3 findings (blocker 1, minor 1, nit 1); 0 fixed, 0 withdrawn without change, 3 open" in p.stdout
    f4 = dict(FINDING, id="F4", severity="major", status="resolved")
    monkeypatch.setenv("STUB_REVIEW", json.dumps(review("approved", [
        dict(f1, status="resolved"), dict(f2, status="withdrawn"), f3, f4])))
    p = run_script("reply", "--session", "sess-1", "--message", "x")
    assert p.returncode == 0
    p = run_script("stats", "--session", "sess-1")
    assert p.returncode == 0, p.stderr
    lines = p.stdout.splitlines()
    assert "rounds: 2/5  verdict: approved" in lines[0]
    row = lambda name: next(ln.split() for ln in lines if ln.split()[:1] == [name])
    assert row("blocker") == ["blocker", "1", "1", "0", "0"]
    assert row("major") == ["major", "1", "1", "0", "0"]
    assert row("minor") == ["minor", "1", "0", "1", "0"]
    assert row("nit") == ["nit", "1", "0", "0", "1"]
    assert row("all") == ["all", "4", "2", "1", "1"]
    assert "new findings per round: 1: 3, 2: 1" in p.stdout
    s = json.loads(run_script("stats", "--session", "sess-1", "--json").stdout)
    assert s["total"] == 4 and s["withdrawn"] == 1 and s["new_per_round"] == [3, 1]
    assert s["by_severity"]["nit"]["open"] == 1


def test_stats_unknown_session(repo):
    p = run_script("stats", "--session", "nope")
    assert p.returncode == 2 and "unknown session" in p.stderr


def test_stats_without_all_rounds_saved(repo, monkeypatch):
    run_script("start", "--reviewer", "codex")
    run_script("reply", "--session", "sess-1", "--message", "x")
    round1 = repo / ".git" / "agent-review" / "sess-1" / "round-1.json"
    saved = round1.read_text()
    for damage, reason in ((None, "missing"), (b"{nope", "unreadable"),
                           (b"\xff\xfe not utf-8", "unreadable"),
                           (b'{"verdict": "approved"}', "invalid")):
        if damage is None:
            round1.unlink()
        else:
            round1.write_bytes(damage)
        p = run_script("stats", "--session", "sess-1")
        assert p.returncode == 0, p.stderr
        assert f"new findings per round: unavailable (round 1 is {reason})" in p.stdout
        s = json.loads(run_script("stats", "--session", "sess-1", "--json").stdout)
        assert s["new_per_round"] is None and s["history_problem"] == f"round 1 is {reason}"
    round1.write_text(saved)
    s = json.loads(run_script("stats", "--session", "sess-1", "--json").stdout)
    assert s["new_per_round"] == [1, 0] and s["history_problem"] is None
