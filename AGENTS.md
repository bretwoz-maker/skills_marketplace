# AGENTS.md — skills_marketplace

A plugin marketplace for Claude Code and Codex. Usage and layout are in
[`README.md`](README.md).

## Repository

- **Remote:** `git@github.com:bretwoz-maker/skills_marketplace.git` (public:
  never commit private details: names of people or places, hosts,
  addresses, credentials, logs).
- **Owner:** Bret Woz. **License:** MIT, Copyright (c) 2026 Bret Woz.

## Branches and pull requests

Every change goes on a branch (`<type>/<short-desc>`: `feature`, `fix`,
`docs`, `refactor` or `chore`) and reaches `main` only through a pull
request that the owner merges. Never commit to `main` and never merge a PR
yourself. The PR description says what changed, why, and how it was tested.

## Both agents

Every plugin must work in **both** Claude Code and Codex:

- Each plugin has `.claude-plugin/plugin.json` and `.codex-plugin/plugin.json`
  with the same name and version; the Codex one has `"skills": "./skills/"`.
- Each plugin is listed in both `.claude-plugin/marketplace.json` and
  `.agents/plugins/marketplace.json`.
- `SKILL.md` frontmatter has only `name` (the directory name) and
  `description` (one or two sentences on when to use it, ≤ 1024 chars).
- Skill text names no tool of one agent (`Bash(…)`, `apply_patch`). Where
  the agents differ (e.g. running a long command), say what each one does.
- Scripts are run as `python3 <skill-dir>/scripts/<name>.py`, use only the
  Python standard library where practical, and never prompt.

## Versions

Both CLIs cache a plugin by version and update it only when the version
changes. **Any change to files under `plugins/<plugin>/` bumps that plugin's
version** in all three places: both `plugin.json` files and its entry in
`.claude-plugin/marketplace.json`. Use semantic versions: patch for fixes and
wording, minor for new behaviour, major for a change that breaks how the
skill is used. `scripts/check_versions.py --base origin/main` checks this,
and CI runs it on every pull request.

## Design rules for skills and scripts

- Keep `SKILL.md` lean; long material goes in `references/`, read on demand.
- Prefer a skill that runs a script over a skill that explains a procedure.
- Script output: the answer first, bounded by default (say how much was
  left out), `--json` where a program will parse it, one-line errors on
  stderr. Exit codes: 0 ok, 1 found problems, 2 usage or environment error.
- Deterministic output (sorted, stable), idempotent behaviour, no network
  unless that is the point of the tool, never print secrets.

## Testing

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q tests
scripts/check_versions.py --base origin/main
claude plugin validate .
```

- Every script has tests under `tests/`. Tests never call real agents or the
  network: put stub `claude` / `codex` executables on `PATH`.
- Before a PR, also install the changed plugins into throwaway homes
  (`CLAUDE_CONFIG_DIR=… CODEX_HOME=… scripts/plugins.py install --local`),
  so your own setup isn't touched, and check that both CLIs list them.

## File headers and footers

Python and shell files begin with:

```python
#!/usr/bin/env python3
# Copyright (c) 2026 Bret Woz
# SPDX-License-Identifier: MIT
# Co-authored-by: Claude (Anthropic) <noreply@anthropic.com>
```

Markdown files authored or significantly edited with AI assistance end with
the footer below (in `SKILL.md`, after the body; the frontmatter stays
first). Commits with AI-generated content carry the trailer
`Co-Authored-By: Claude (Anthropic) <noreply@anthropic.com>`.

<!-- Co-authored-by: Claude (Anthropic) <noreply@anthropic.com> -->
