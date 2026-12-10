---
name: agent-review
description: Get an independent code review of the current uncommitted changes from the other AI agent (Claude asks Codex, Codex asks Claude) and work through its findings in the same reviewer session until it approves. Use when the user asks for an agent review, cross-review or second-opinion review of changes.
---

# Agent review

`scripts/agent_review.py` (in this skill's directory) starts a separate,
read-only reviewer session, returns its findings and the reviewer's session id,
and continues that session when you reply. Run it from inside the repository.

## Rules

- **Reviewer:** always the *other* agent. If you are Claude, use
  `--reviewer codex`; if you are Codex, use `--reviewer claude`.
- **Model / effort:** add `--model` or `--effort` only when the user asks for a
  particular reviewer model or effort.
- **Confidentiality:** the reviewer must not see your conversation. Never pass on
  the user's messages, your earlier reasoning, plans or transcript. The
  `--context` is your own one-to-three-sentence summary of what the change is
  meant to do. Replies discuss only the code and the findings.
- **Do not save messages in the repository.** Pass context and replies with a
  heredoc (`--context-file -` / `--message-file -`); a file in the worktree
  would become part of the review.
- **Running the command:** a round takes from under a minute to many minutes,
  and it starts another agent CLI that needs network access and writes review
  state under `.git/`.
  - Claude Code: run it in the background (`run_in_background`) and wait for
    the completion notice; the foreground limit of 10 minutes is too short.
  - Codex: request escalated permissions (run outside the sandbox), because the
    sandbox blocks the network and makes `.git` read-only; set a timeout of at
    least 30 minutes.

## Loop

1. Start (reviews staged + unstaged + untracked; `--scope staged|unstaged`,
   `--base <ref>` for a branch, `--no-untracked` to narrow it):
   ```bash
   python3 <skill-dir>/scripts/agent_review.py start --reviewer codex --context-file - <<'EOF'
   Adds retry with backoff to the uploader so transient 5xx errors don't fail a sync.
   EOF
   ```
2. Act on the exit code:
   - `0` approved: only nits or acceptable minor findings remain. Stop.
   - `1` changes requested: address the open findings (step 3).
   - `3` round limit (5) reached: stop and ask the user how to proceed.
   - `2` error: report the one-line error to the user.
3. For every open finding, do one of: fix it; explain why it is wrong; or ask a
   question. Nits may be left without comment. Then reply in the same session,
   one line or short paragraph per finding id:
   ```bash
   python3 <skill-dir>/scripts/agent_review.py reply --session <id> --message-file - <<'EOF'
   F1: fixed — even-length input now averages the two middle values.
   F2: disagree — callers validate input first (see sync.py:40); raising here would duplicate that.
   F3: question — do you mean the timeout in upload() or in the retry loop?
   EOF
   ```
   Go back to step 2.

The output lists only open findings; the complete review of each round is in
the `full review:` file under `.git/agent-review/<session>/`. Read it only if
you need the resolved findings. `--json` gives the same result as JSON.

## When done

Whatever the outcome (approved, round limit or stopped), get the counts:

```bash
python3 <skill-dir>/scripts/agent_review.py stats --session <id>
```

Report to the user, using those numbers rather than your own count:

- reviewer, session id, rounds used and final verdict;
- findings by severity (blocker / major / minor / nit), and how many were
  **fixed**, **withdrawn** (no change: the reviewer accepted your explanation)
  and **left open** (with the severity of each, normally nits);
- one line per disputed finding saying how it ended;
- what you changed, in a sentence or two.

Do not commit unless the user asked you to.

<!-- Co-authored-by: Claude (Anthropic) <noreply@anthropic.com> -->
