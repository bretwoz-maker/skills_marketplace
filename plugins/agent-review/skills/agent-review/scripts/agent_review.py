#!/usr/bin/env python3
# Copyright (c) 2026 Bret Woz
# SPDX-License-Identifier: MIT
# Co-authored-by: Claude (Anthropic) <noreply@anthropic.com>
"""Have a separate Claude or Codex session review uncommitted changes.

  agent_review.py start --reviewer codex [--scope all|staged|unstaged] [--base REF]
                        [--context TEXT | --context-file F|-]
  agent_review.py reply --session ID (--message TEXT | --message-file F|-)
  agent_review.py stats --session ID     counts by severity and outcome

Prints a compact review: session id, round, verdict and the open findings.
The full review of each round is saved under .git/agent-review/<session>/.
Exit: 0 approved, 1 changes requested, 2 error, 3 round limit reached.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

GUARD_ENV = "AGENT_REVIEW_ACTIVE"
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
SEVERITIES = ("blocker", "major", "minor", "nit")
STATUSES = ("open", "resolved", "withdrawn")
VERDICTS = ("approved", "changes_requested")
EXIT_APPROVED, EXIT_CHANGES, EXIT_ERROR, EXIT_LIMIT = 0, 1, 2, 3
STATE_KEYS = {"reviewer", "session", "round", "max_rounds", "top", "spec",
              "model", "effort", "sandboxed"}
# Characters of reviewer text printed to stdout; the full review keeps all of it.
DETAIL_CAP, SUMMARY_CAP, TITLE_CAP = 1500, 600, 200

FINDING_FIELDS = {"id": str, "severity": str, "status": str, "file": (str, type(None)),
                  "line": (int, type(None)), "title": str, "detail": str}

REVIEW_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["verdict", "summary", "findings"],
    "properties": {
        "verdict": {"type": "string", "enum": list(VERDICTS)},
        "summary": {"type": "string"},
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": list(FINDING_FIELDS),
                "properties": {
                    "id": {"type": "string"},
                    "severity": {"type": "string", "enum": list(SEVERITIES)},
                    "status": {"type": "string", "enum": list(STATUSES)},
                    "file": {"type": ["string", "null"]},
                    "line": {"type": ["integer", "null"]},
                    "title": {"type": "string"},
                    "detail": {"type": "string"},
                },
            },
        },
    },
}

# Tools a Claude reviewer may never use. Without a working sandbox it also
# gets no Bash: even read-only commands can write (git diff --output=FILE).
CLAUDE_DENY = ["Edit", "Write", "NotebookEdit", "WebFetch", "WebSearch", "Agent"]

FIRST_PROMPT = """\
You are reviewing code changes as an independent reviewer. The author is \
another AI coding agent. It will fix your findings or reply to them, and send \
its replies back to you in this same session.

Repository: {top}
Changes to review: {scope_desc}.
{how_to_see}
Summary of the changes:
{stat}

What the change is meant to do, according to the author:
{context}

Rules:
- This is a read-only review. Do not create, modify or delete files and do not \
use the network. {command_rule}
- Do not start other agents or review tools.
- Follow the project's conventions in AGENTS.md / CLAUDE.md if present.
- Report real problems: bugs, wrong behavior, security issues, data loss, \
missing error handling, missing or wrong tests, convention violations, and \
code that is unclear enough to cause mistakes. Check each problem against the \
code before reporting it.
- Severity: blocker = must not ship (crash, data loss, security hole, wrong \
results); major = a real defect or missing piece that must be fixed; minor = a \
small defect or risk worth fixing; nit = style, naming, wording or anything \
trivial (optional for the author).
- Each finding has a stable id (F1, F2, ...), the file and line in the current \
working tree (line null when not specific), a one-line title, and a short detail \
saying what is wrong and how to fix it.
- verdict is "approved" when no blocker or major finding is open and every open \
minor finding is one the author may reasonably leave; otherwise \
"changes_requested".
- summary: at most two sentences.
Your final answer is only the JSON object the output schema describes."""

REPLY_PROMPT = """\
Round {round}. The author's response to your review is below. Look at the \
current changes again ({how_to_see}) and update your review:
- status "resolved" for findings now fixed; "withdrawn" for findings the \
author showed were wrong (say why in detail); otherwise keep "open" and answer \
the author's questions or disagreement in detail.
- Keep existing ids; new findings get new ids. List every finding from every \
round with its current status.
- Review any new changes under the same rules as before.
Your final answer is only the JSON object the output schema describes.

Author's response:
<<<
{message}
>>>"""


class ReviewError(Exception):
    """A failure to report in one line with exit code 2."""


class RoundError(ReviewError):
    """A saved round that cannot be used; reason is missing|unreadable|invalid."""

    def __init__(self, message: str, reason: str):
        super().__init__(message)
        self.reason = reason


# ---------------------------------------------------------------- git

def git(*args: str, cwd: Path | None = None, check: bool = True) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if check and proc.returncode != 0:
        raise ReviewError(f"git {' '.join(args)}: {proc.stderr.strip() or 'failed'}")
    return proc.stdout


def repo_paths() -> tuple[Path, Path]:
    """Return (worktree top level, this worktree's state directory).

    State lives in the worktree's own git dir, not the common one, so linked
    worktrees never share sessions.
    """
    try:
        top = Path(git("rev-parse", "--show-toplevel").strip())
    except ReviewError:
        raise ReviewError("not inside a git repository") from None
    git_dir = Path(git("rev-parse", "--absolute-git-dir", cwd=top).strip())
    return top, git_dir / "agent-review"


def has_head(top: Path) -> bool:
    return subprocess.run(["git", "rev-parse", "--verify", "-q", "HEAD"], cwd=top,
                          capture_output=True).returncode == 0


def diff_spec(top: Path, scope: str, base: str | None, untracked: bool) -> dict:
    """Return the git diffs that show the changes, and a description.

    Staged and unstaged changes are separate diffs (index vs base, worktree vs
    index): a single `git diff HEAD` hides a staged change that was reverted in
    the worktree.
    """
    head = has_head(top)
    staged = ["--cached"] if head else ["--cached", EMPTY_TREE]
    if base:
        mb = git("merge-base", base, "HEAD", cwd=top).strip()
        diffs = [["--cached", mb], []]
        desc = f"all changes since {base} (merge base {mb[:12]}): committed and staged, then unstaged"
    elif scope == "staged":
        diffs, desc, untracked = [staged], "staged changes", False
    elif scope == "unstaged":
        diffs, desc = [[]], "unstaged changes"
    else:
        diffs, desc = [staged, []], "all uncommitted changes: staged, then unstaged"
    if untracked:
        desc += ", plus untracked files"
    cmds = [" ".join(["git diff", *d]) for d in diffs]
    if untracked:
        cmds.append("git ls-files --others --exclude-standard   # untracked: read them in full")
    return {"diffs": diffs, "untracked": untracked, "cmds": cmds, "desc": desc}


def untracked_files(top: Path) -> list[str]:
    return git("ls-files", "--others", "--exclude-standard", "-z", cwd=top).split("\0")[:-1]


def change_stat(top: Path, spec: dict) -> str:
    lines = []
    for d in spec["diffs"]:
        lines += git("diff", "--stat=100", *d, cwd=top).rstrip("\n").splitlines()[:-1]
    if spec["untracked"]:
        lines += [f" {f} (untracked)" for f in untracked_files(top)]
    if len(lines) > 60:
        lines = lines[:60] + [f" … {len(lines) - 60} more files"]
    return "\n".join(lines)


def write_patch(top: Path, spec: dict, state_dir: Path) -> Path:
    """Write the changes to a file for a reviewer that cannot run commands."""
    parts = []
    for d, cmd in zip(spec["diffs"], spec["cmds"]):
        parts.append(f"### {cmd}\n{git('diff', *d, cwd=top)}")
    if spec["untracked"]:
        files = untracked_files(top)
        parts.append("### untracked files (read them in full)\n" + "\n".join(files) + "\n")
    path = state_dir / "patches" / f"{uuid.uuid4().hex}.patch"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(parts))
    return path


# ---------------------------------------------------------------- reviewers

# Claude Code's Linux sandbox runs commands in bubblewrap and then needs a nested
# user namespace for its seccomp helper. Ubuntu's AppArmor userns restriction
# (kernel.apparmor_restrict_unprivileged_userns=1) allows the first and refuses
# the second, so having bwrap and socat installed is not enough: try it.
NESTED_USERNS_PROBE = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
                       "--unshare-user", "--unshare-pid", "--",
                       "unshare", "--user", "--map-root-user", "true"]


def claude_sandbox_available() -> bool:
    if platform.system() == "Darwin":
        return True
    if platform.system() != "Linux" or not all(shutil.which(c) for c in ("bwrap", "socat", "unshare")):
        return False
    try:
        return subprocess.run(NESTED_USERNS_PROBE, capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def claude_settings(top: Path, sandboxed: bool) -> dict:
    settings: dict = {"permissions": {"deny": CLAUDE_DENY}}
    if sandboxed:
        settings["sandbox"] = {
            "enabled": True, "failIfUnavailable": True,
            "autoAllowBashIfSandboxed": True, "allowUnsandboxedCommands": False,
            "filesystem": {"denyWrite": [str(top)]},
            "network": {"allowedDomains": []},
        }
    return settings


def claude_cmd(top: Path, session: str | None, model: str | None, effort: str | None,
               sandboxed: bool) -> list[str]:
    tools = "Read,Grep,Glob,Bash" if sandboxed else "Read,Grep,Glob"
    cmd = ["claude", "-p", "--output-format", "json",
           "--json-schema", json.dumps(REVIEW_SCHEMA),
           "--tools", tools, "--permission-mode", "dontAsk",
           "--settings", json.dumps(claude_settings(top, sandboxed)),
           "--strict-mcp-config", "--disable-slash-commands"]
    if session:
        cmd += ["--resume", session]
    if model:
        cmd += ["--model", model]
    if effort:
        cmd += ["--effort", effort]
    return cmd


def parse_claude(stdout: str) -> tuple[str, dict]:
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError:
        raise ReviewError(f"claude: unreadable output: {stdout.strip()[:200]}") from None
    if data.get("is_error") or data.get("subtype") != "success":
        raise ReviewError(f"claude: {data.get('subtype')}: {str(data.get('result', ''))[:200]}")
    review = data.get("structured_output")
    if review is None:
        review = load_json_text(str(data.get("result", "")), "claude")
    if not data.get("session_id"):
        raise ReviewError("claude: no session id in output")
    return data["session_id"], review


def codex_cmd(session: str | None, model: str | None, effort: str | None,
              schema_file: Path, last_file: Path) -> list[str]:
    cmd = ["codex", "exec"]
    if session:
        cmd += ["resume"]
    cmd += ["--json", "-c", 'sandbox_mode="read-only"',
            "--output-schema", str(schema_file), "-o", str(last_file)]
    if model:
        cmd += ["-m", model]
    if effort:
        cmd += ["-c", f'model_reasoning_effort="{effort}"']
    if session:
        cmd += [session]
    return cmd + ["-"]


def parse_codex(stdout: str, last_file: Path) -> tuple[str, dict]:
    session, errors = None, []
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") == "thread.started":
            session = event.get("thread_id")
        elif event.get("type") in ("error", "turn.failed"):
            err = event.get("message") or event.get("error", {})
            errors.append(err.get("message", str(err)) if isinstance(err, dict) else str(err))
    if errors:
        raise ReviewError(f"codex: {errors[-1][:200]}")
    if not session:
        raise ReviewError("codex: no session id in output")
    text = last_file.read_text() if last_file.exists() else ""
    return session, load_json_text(text, "codex")


def load_json_text(text: str, who: str) -> dict:
    text = text.strip()
    if text.startswith("```"):
        text = text.strip("`").removeprefix("json").strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        raise ReviewError(f"{who}: review is not JSON: {text[:200]}") from None


def run_reviewer(reviewer: str, top: Path, prompt: str, session: str | None,
                 model: str | None, effort: str | None, timeout: int,
                 sandboxed: bool) -> tuple[str, dict]:
    if not shutil.which(reviewer):
        raise ReviewError(f"{reviewer} is not on PATH")
    env = dict(os.environ, **{GUARD_ENV: "1", "PYTHONDONTWRITEBYTECODE": "1"})
    with tempfile.TemporaryDirectory(prefix="agent-review-") as tmp:
        if reviewer == "claude":
            cmd = claude_cmd(top, session, model, effort, sandboxed)
        else:
            schema_file, last_file = Path(tmp, "schema.json"), Path(tmp, "last.txt")
            schema_file.write_text(json.dumps(REVIEW_SCHEMA))
            cmd = codex_cmd(session, model, effort, schema_file, last_file)
        try:
            proc = subprocess.run(cmd, cwd=top, input=prompt, capture_output=True,
                                  text=True, env=env, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise ReviewError(f"{reviewer} did not finish within {timeout} s") from None
        if reviewer == "claude":
            if proc.returncode != 0 and not proc.stdout.strip():
                raise ReviewError(f"claude: {last_line(proc.stderr)}")
            session_id, review = parse_claude(proc.stdout)
        else:
            if proc.returncode != 0 and "thread.started" not in proc.stdout:
                raise ReviewError(f"codex: {last_line(proc.stderr)}")
            session_id, review = parse_codex(proc.stdout, last_file)
    validate_review(review, reviewer)
    return session_id, review


def last_line(text: str) -> str:
    lines = [ln for ln in text.strip().splitlines() if ln.strip()]
    return lines[-1][:200] if lines else "failed with no output"


# ---------------------------------------------------------------- review handling

def validate_review(review: object, who: str) -> None:
    """Reject anything that does not match REVIEW_SCHEMA exactly."""
    def bad(why: str) -> ReviewError:
        return ReviewError(f"{who}: malformed review: {why}")

    if not isinstance(review, dict) or set(review) != {"verdict", "summary", "findings"}:
        raise bad("expected exactly verdict, summary, findings")
    if review["verdict"] not in VERDICTS:
        raise bad(f"verdict {review['verdict']!r}")
    if not isinstance(review["summary"], str) or not isinstance(review["findings"], list):
        raise bad("summary must be a string and findings a list")
    ids = set()
    for i, f in enumerate(review["findings"]):
        if not isinstance(f, dict) or set(f) != set(FINDING_FIELDS):
            raise bad(f"finding {i} has the wrong fields")
        for key, kind in FINDING_FIELDS.items():
            if not isinstance(f[key], kind) or (key == "line" and isinstance(f[key], bool)):
                raise bad(f"finding {i} field {key}")
        if f["severity"] not in SEVERITIES or f["status"] not in STATUSES:
            raise bad(f"finding {f['id']} severity/status")
        if f["id"] in ids:
            raise bad(f"duplicate id {f['id']}")
        ids.add(f["id"])


def normalize(review: dict) -> dict:
    findings = review["findings"]
    if any(f["status"] == "open" and f["severity"] in ("blocker", "major") for f in findings):
        review["verdict"] = "changes_requested"
    order = {s: i for i, s in enumerate(SEVERITIES)}
    findings.sort(key=lambda f: (f["status"] != "open", order[f["severity"]]))
    return review


def location(f: dict) -> str:
    if not f.get("file"):
        return "(general)"
    return f"{f['file']}:{f['line']}" if f.get("line") else f["file"]


def render_full(state: dict, review: dict) -> str:
    out = [f"# Review round {state['round']} — {state['reviewer']} session {state['session']}",
           "", f"**Verdict:** {review['verdict']}", "", review["summary"], ""]
    for f in review["findings"]:
        out += [f"## {f['id']} [{f['severity']}, {f['status']}] {location(f)}",
                "", f"**{f['title']}**", "", f["detail"], ""]
    return "\n".join(out)


def shown_findings(review: dict, limit: int) -> tuple[list[dict], int]:
    """Open findings to print (detail capped), and how many were left out."""
    open_f = [f for f in review["findings"] if f["status"] == "open"]
    shown = [dict(f, detail=clip(f["detail"], DETAIL_CAP), title=clip(f["title"], TITLE_CAP),
                  file=f["file"] and clip(f["file"], TITLE_CAP), id=clip(f["id"], 20))
             for f in open_f[:limit]]
    return shown, len(open_f) - len(shown)


def clip(text: str, cap: int) -> str:
    text = text.strip()
    return text if len(text) <= cap else text[:cap].rstrip() + " … (truncated; see full review)"


CARRIED = "(carried forward: the reviewer did not re-report this finding) "


def tally(findings: list[dict]) -> dict:
    """Counts by severity and by status (resolved = fixed, withdrawn = no change)."""
    counts = {s: {"total": 0, "resolved": 0, "withdrawn": 0, "open": 0} for s in SEVERITIES}
    for f in findings:
        counts[f["severity"]]["total"] += 1
        counts[f["severity"]][f["status"]] += 1
    totals = {k: sum(c[k] for c in counts.values()) for k in ("total", "resolved", "withdrawn", "open")}
    return {"by_severity": counts, **totals,
            "carried_forward": sum(f["detail"].startswith(CARRIED) for f in findings)}


def tally_line(findings: list[dict]) -> str:
    t = tally(findings)
    sev = ", ".join(f"{s} {t['by_severity'][s]['total']}" for s in SEVERITIES if t["by_severity"][s]["total"])
    return (f"tally: {t['total']} findings ({sev or 'none'}); {t['resolved']} fixed, "
            f"{t['withdrawn']} withdrawn without change, {t['open']} open")


def render_compact(state: dict, review: dict, shown: list[dict], omitted: int,
                   full_path: Path, limit_hit: bool) -> str:
    n_open = len(shown) + omitted
    closed = len(review["findings"]) - n_open
    out = [f"reviewer: {state['reviewer']}  session: {state['session']}  "
           f"round: {state['round']}/{state['max_rounds']}  verdict: {review['verdict']}",
           f"commands: {commands_desc(state['sandboxed'])}",
           f"summary: {clip(review['summary'], SUMMARY_CAP)}",
           tally_line(review["findings"]),
           f"open findings: {n_open}" + (f" ({closed} resolved/withdrawn not shown)" if closed else "")]
    for f in shown:
        out.append(f"[{f['id']} {f['severity']}] {location(f)} — {f['title']}")
        out += [f"  {ln}" for ln in f["detail"].splitlines()]
    if omitted:
        out.append(f"… {omitted} more open findings in the full review (or use --limit)")
    out.append(f"full review: {full_path}")
    if limit_hit:
        out.append("round limit reached: stop and ask the user how to proceed")
    elif review["verdict"] == "changes_requested":
        out.append(f"next: address each open finding, then run agent_review.py reply "
                   f"--session {state['session']} --message-file - <<EOF ... EOF")
    return "\n".join(out)


def carry_forward(review: dict, previous: list[dict]) -> None:
    """Keep earlier findings the reviewer left out, so none can silently vanish.

    A dropped open blocker or major stays open and normalize() then refuses
    approval.
    """
    ids = {f["id"] for f in review["findings"]}
    for f in previous:
        if f["id"] not in ids:
            review["findings"].append(dict(f, detail=CARRIED + f["detail"].removeprefix(CARRIED)))


def load_round(state_dir: Path, session: str, round_no: int) -> dict:
    """Load and validate a saved round; reply cannot go on without it."""
    path = state_dir / session / f"round-{round_no}.json"
    where = f"round {round_no} of session {session} ({path})"
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise RoundError(f"{where} is missing; start a new review", "missing") from None
    except (OSError, ValueError) as e:  # ValueError covers bad JSON and bad UTF-8
        raise RoundError(f"cannot read {where}: {type(e).__name__}; start a new review",
                         "unreadable") from None
    try:
        validate_review(saved, f"saved round {round_no}")
    except ReviewError as e:
        raise RoundError(f"{e}; start a new review", "invalid") from None
    return saved


def finish(state: dict, review: dict, state_dir: Path, as_json: bool, limit: int,
           previous: dict | None = None) -> int:
    sdir = state_dir / state["session"]
    if previous:
        carry_forward(review, previous["findings"])
    review = normalize(review)
    sdir.mkdir(parents=True, exist_ok=True)
    full_path = sdir / f"round-{state['round']}.md"
    full_path.write_text(render_full(state, review))
    (sdir / f"round-{state['round']}.json").write_text(json.dumps(review, indent=2))
    (sdir / "state.json").write_text(json.dumps(state, indent=2))
    limit_hit = review["verdict"] == "changes_requested" and state["round"] >= state["max_rounds"]
    shown, omitted = shown_findings(review, limit)
    if as_json:
        print(json.dumps({**{k: state[k] for k in ("reviewer", "session", "round", "max_rounds")},
                          "verdict": review["verdict"], "summary": clip(review["summary"], SUMMARY_CAP),
                          "tally": tally(review["findings"]),
                          "open_findings": shown, "open_findings_omitted": omitted,
                          "full_review": str(full_path), "round_limit_reached": limit_hit}))
    else:
        print(render_compact(state, review, shown, omitted, full_path, limit_hit))
    if limit_hit:
        return EXIT_LIMIT
    return EXIT_APPROVED if review["verdict"] == "approved" else EXIT_CHANGES


# ---------------------------------------------------------------- commands

def commands_desc(sandboxed: bool) -> str:
    if sandboxed:
        return "sandboxed (read-only, no network)"
    return ("none: reviewer reads a diff file (Claude's sandbox is unavailable here: needs "
            "bubblewrap, socat and nested user namespaces; see README)")


def how_to_see(top: Path, spec: dict, sandboxed: bool,
               state_dir: Path) -> tuple[str, str, Path | None]:
    """Return (where to find the changes, the rule about commands, patch file).

    The caller deletes the patch file once the reviewer has finished.
    """
    if sandboxed:
        return ("See them with:\n" + "\n".join(f"  {c}" for c in spec["cmds"]),
                "You may run read-only commands and tests; if one fails because of the "
                "sandbox, say so only if it matters and carry on.", None)
    patch = write_patch(top, spec, state_dir)
    return (f"The diffs are in {patch} (read it with the Read tool); read untracked "
            "files listed there in full.",
            "You cannot run commands; read files instead.", patch)


def run_with_patch(patch: Path | None, *args) -> tuple[str, dict]:
    try:
        return run_reviewer(*args)
    finally:
        if patch:
            patch.unlink(missing_ok=True)


def read_text_arg(text: str | None, path: str | None, what: str) -> str | None:
    if path == "-":
        return sys.stdin.read()
    if path:
        try:
            return Path(path).read_text()
        except OSError as e:
            raise ReviewError(f"cannot read {what} file: {e}") from None
    return text


def cmd_start(args: argparse.Namespace) -> int:
    top, state_dir = repo_paths()
    spec = diff_spec(top, args.scope, args.base, not args.no_untracked)
    stat = change_stat(top, spec)
    if not stat.strip():
        raise ReviewError(f"nothing to review: no {spec['desc']}")
    context = read_text_arg(args.context, args.context_file, "context")
    sandboxed = args.reviewer == "codex" or claude_sandbox_available()
    see, command_rule, patch = how_to_see(top, spec, sandboxed, state_dir)
    prompt = FIRST_PROMPT.format(
        top=top, scope_desc=spec["desc"], how_to_see=see, command_rule=command_rule,
        stat=stat, context=(context or "").strip() or "(not given: infer it from the code)")
    session, review = run_with_patch(patch, args.reviewer, top, prompt, None, args.model,
                                     args.effort, args.timeout, sandboxed)
    state = {"reviewer": args.reviewer, "session": session, "round": 1,
             "max_rounds": args.max_rounds, "top": str(top), "spec": spec,
             "model": args.model, "effort": args.effort, "sandboxed": sandboxed}
    return finish(state, review, state_dir, args.json, args.limit)


def cmd_reply(args: argparse.Namespace) -> int:
    top, state_dir = repo_paths()
    state = load_state(state_dir, args.session, top)
    if args.reviewer and args.reviewer != state["reviewer"]:
        raise ReviewError(f"session {args.session} belongs to {state['reviewer']}, not {args.reviewer}")
    if args.max_rounds:
        state["max_rounds"] = args.max_rounds
    if state["round"] >= state["max_rounds"]:
        print(f"round limit reached ({state['round']}/{state['max_rounds']}): "
              "stop and ask the user how to proceed", file=sys.stderr)
        return EXIT_LIMIT
    message = read_text_arg(args.message, args.message_file, "message")
    if not (message or "").strip():
        raise ReviewError("empty reply: give --message or --message-file")
    previous = load_round(state_dir, state["session"], state["round"])
    state["round"] += 1
    for key in ("model", "effort"):
        if getattr(args, key):
            state[key] = getattr(args, key)
    see, _, patch = how_to_see(top, state["spec"], state["sandboxed"], state_dir)
    if state["sandboxed"]:
        see = "run: " + "; ".join(c.split("   #")[0] for c in state["spec"]["cmds"])
    prompt = REPLY_PROMPT.format(round=state["round"], message=message.strip(), how_to_see=see)
    session, review = run_with_patch(patch, state["reviewer"], top, prompt, state["session"],
                                     state["model"], state["effort"], args.timeout,
                                     state["sandboxed"])
    if session != state["session"]:
        raise ReviewError(f"{state['reviewer']} answered in a different session ({session})")
    return finish(state, review, state_dir, args.json, args.limit, previous)


def load_state(state_dir: Path, session: str, top: Path) -> dict:
    state_file = state_dir / session / "state.json"
    if not state_file.exists():
        raise ReviewError(f"unknown session {session} in this worktree (no {state_file})")
    try:
        state = json.loads(state_file.read_text())
    except (OSError, json.JSONDecodeError) as e:
        raise ReviewError(f"cannot read {state_file}: {e}") from None
    missing = STATE_KEYS - set(state)
    if missing:
        raise ReviewError(f"session {session} state lacks {', '.join(sorted(missing))} "
                          "(made by an older version?); start a new review")
    if state["top"] != str(top):
        raise ReviewError(f"session {session} was started in {state['top']}, not {top}")
    return state


def cmd_stats(args: argparse.Namespace) -> int:
    top, state_dir = repo_paths()
    state = load_state(state_dir, args.session, top)
    last = load_round(state_dir, state["session"], state["round"])
    t = tally(last["findings"])
    first_seen: dict[str, int] = {}
    per_round: list[int] | None = []
    history_problem = ""
    for n in range(1, state["round"] + 1):
        try:
            saved = load_round(state_dir, state["session"], n)
        except RoundError as e:
            # Without every round, "new in round n" is unknowable; say which and why.
            per_round, history_problem = None, f"round {n} is {e.reason}"
            break
        for f in saved["findings"]:
            first_seen.setdefault(f["id"], n)
    if per_round is not None:
        per_round = [sum(1 for r in first_seen.values() if r == n)
                     for n in range(1, state["round"] + 1)]
    stats = {"reviewer": state["reviewer"], "session": state["session"],
             "rounds": state["round"], "max_rounds": state["max_rounds"],
             "verdict": last["verdict"], **t, "new_per_round": per_round,
             "history_problem": history_problem or None}
    if args.json:
        print(json.dumps(stats))
        return EXIT_APPROVED
    rows = [f"  {'':8} {'total':>5} {'fixed':>5} {'withdrawn':>9} {'open':>4}"]
    for s in SEVERITIES:
        c = t["by_severity"][s]
        rows.append(f"  {s:8} {c['total']:>5} {c['resolved']:>5} {c['withdrawn']:>9} {c['open']:>4}")
    rows.append(f"  {'all':8} {t['total']:>5} {t['resolved']:>5} {t['withdrawn']:>9} {t['open']:>4}")
    print("\n".join([
        f"reviewer: {state['reviewer']}  session: {state['session']}  "
        f"rounds: {state['round']}/{state['max_rounds']}  verdict: {last['verdict']}",
        f"findings: {t['total']}  (fixed = changed in response; withdrawn = no change, "
        "the author's explanation was accepted; open = left as is)",
        *rows,
        "new findings per round: " + (", ".join(f"{n}: {c}" for n, c in enumerate(per_round, 1))
                                      if per_round is not None else f"unavailable ({history_problem})"),
    ] + ([f"carried forward after the reviewer dropped them: {t['carried_forward']}"]
         if t["carried_forward"] else [])))
    return EXIT_APPROVED


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="agent_review.py",
        description="Have a separate Claude or Codex session review uncommitted changes. "
                    "Exit (start/reply): 0 approved, 1 changes requested, 2 error, "
                    "3 round limit. stats exits 0, or 2 on error.",
        epilog="example: agent_review.py start --reviewer codex --context 'Adds retry to the uploader'")
    sub = p.add_subparsers(dest="command", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--model", help="reviewer model (default: the tool's own default)")
    common.add_argument("--effort", help="reviewer reasoning effort, e.g. low|medium|high")
    common.add_argument("--timeout", type=int, default=1800, help="seconds (default 1800)")
    common.add_argument("--limit", type=int, default=15,
                        help="open findings to print (default 15; all are in the full review)")
    common.add_argument("--json", action="store_true", help="print JSON instead of text")

    s = sub.add_parser("start", parents=[common], help="start a review in a new session")
    s.add_argument("--reviewer", required=True, choices=["claude", "codex"])
    s.add_argument("--scope", choices=["all", "staged", "unstaged"], default="all",
                   help="which uncommitted changes (default all)")
    s.add_argument("--base", help="review everything since this ref's merge base instead")
    s.add_argument("--no-untracked", action="store_true", help="leave out untracked files")
    s.add_argument("--context", help="what the change is meant to do (no conversation history)")
    s.add_argument("--context-file", help="file with the context; - for stdin")
    s.add_argument("--max-rounds", type=int, default=5, help="default 5")
    s.set_defaults(func=cmd_start)

    r = sub.add_parser("reply", parents=[common], help="answer the review in the same session")
    r.add_argument("--session", required=True)
    r.add_argument("--reviewer", choices=["claude", "codex"], help="optional check")
    r.add_argument("--message", help="response to the findings, by id")
    r.add_argument("--message-file", help="file with the response; - for stdin")
    r.add_argument("--max-rounds", type=int, help="raise the limit (only if the user asks)")
    r.set_defaults(func=cmd_reply)

    st = sub.add_parser("stats", help="counts of findings by severity and outcome")
    st.add_argument("--session", required=True)
    st.add_argument("--json", action="store_true", help="print JSON instead of text")
    st.set_defaults(func=cmd_stats)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if os.environ.get(GUARD_ENV):
        print("agent_review: refusing to run inside a review session", file=sys.stderr)
        return EXIT_ERROR
    try:
        return args.func(args)
    except ReviewError as e:
        print(f"agent_review: {e}", file=sys.stderr)
        return EXIT_ERROR
    except Exception as e:  # never let a crash look like exit 1 (changes requested)
        if os.environ.get("AGENT_REVIEW_DEBUG"):
            raise SystemExit(EXIT_ERROR) from e
        print(f"agent_review: internal error: {type(e).__name__}: {e} "
              "(set AGENT_REVIEW_DEBUG=1 for a traceback)", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
