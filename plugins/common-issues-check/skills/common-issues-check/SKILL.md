---
name: common-issues-check
description: Check code for the ten defect patterns that recur in small Python services, monitors, pollers and importers (data store outages, untrusted replies, secret leaks, setup/env files, fake freshness, timeouts, error reporting, unenforced safety rules, untested row building, stale docs). Use when asked to check code or a change for common issues, before opening a PR on such code, or when adding a new service or device.
---

# Common-issues check

A targeted review against a fixed checklist of ten themes, drawn from
whole-repo reviews where the same mistakes came up in repo after repo. It
complements a general review (and the `agent-review` skill): it asks the
specific questions those reviews kept having to ask.

## Steps

1. **Scope.** Check what the user named. Otherwise check the change: the
   uncommitted work, or the branch against its base. For a new service or a
   whole-repo request, check every file.
2. **Leads.** Run the scanner from the repository root. It uses only the
   Python standard library (`python3` ≥ 3.10):
   ```bash
   python3 <skill-dir>/scripts/scan.py --changed              # uncommitted work
   python3 <skill-dir>/scripts/scan.py --changed --base main  # a branch
   python3 <skill-dir>/scripts/scan.py path/to/service        # files or dirs
   ```
   `<skill-dir>` is the directory this `SKILL.md` is in. Exit codes:
   0 = no hints, 1 = hints, 2 = usage error. Each line is
   `T<theme> path:line [rule] message`.
   - A hint is a lead, not a finding. Open the code and decide.
   - Most themes can't be found by pattern at all, so a clean scan proves
     nothing.
3. **Checklist.** Read [`references/checklist.md`](references/checklist.md).
   For each of the ten themes that applies to the code in scope:
   - read the relevant code paths (writer, parser, setup script, unit file,
     tests, docs);
   - answer the theme's questions.
   Skip a theme only when the code has nothing it covers (e.g. no data
   store). Respect the project's own documented decisions: a rule in
   `AGENTS.md`, or an accepted trade-off, is not a finding.
4. **Report**, most severe first, using the checklist's severity guide. For
   each finding give:
   - theme, severity, `path:line`;
   - what goes wrong, as a concrete scenario (input or event → wrong
     result);
   - the usual fix, in one or two lines.

   End with one line per theme you checked and found clean, and one line
   listing the themes that didn't apply. Say how many scanner hints you
   dismissed and why, in one line (e.g. "12 hints dismissed: unit
   templates with an accepted `Requires=`").
5. **Don't change code** unless the user asked for fixes. When fixing, add
   a test for each fix that fails on the old code, and update the docs the
   fix touches (theme 10).

<!-- Co-authored-by: Claude (Anthropic) <noreply@anthropic.com> -->
