# skills_marketplace

A plugin marketplace for **Claude Code** and **Codex**. Each plugin ships
one or more Agent Skills (`SKILL.md`), and both CLIs install the same files.

| Plugin | Skill | What it does |
|---|---|---|
| `agent-review` | `agent-review` | Asks the *other* agent (Claude ↔ Codex) for an independent review of your changes, then works through its findings in the same reviewer session until it approves. |
| `common-issues-check` | `common-issues-check` | Checks code against ten defect patterns that recurred in reviews of small Python services and monitors, with a pattern scanner (`scripts/scan.py`) for leads. |

## Install

You need `python3` ≥ 3.10 and either CLI, or both. From a clone of this repo:

```bash
scripts/plugins.py install            # both CLIs, from GitHub
scripts/plugins.py install --local    # from this checkout, to try unmerged changes
```

Or by hand:

```bash
claude plugin marketplace add bretwoz-maker/skills_marketplace
claude plugin install agent-review@bretwoz-skills
claude plugin install common-issues-check@bretwoz-skills

codex plugin marketplace add bretwoz-maker/skills_marketplace
codex plugin add agent-review@bretwoz-skills
codex plugin add common-issues-check@bretwoz-skills
```

Restart the CLI afterwards. If you used to link `agent-review` into
`~/.claude/skills` or `~/.codex/skills`, remove that link, so the skill
isn't loaded twice.

## Update

```bash
scripts/plugins.py update
```

This refreshes the marketplace in each CLI and updates every installed
plugin whose version changed. Restart the CLI afterwards. By hand:

- **Claude Code:** `claude plugin marketplace update bretwoz-skills`, then
  `claude plugin update <plugin>@bretwoz-skills`.
- **Codex:** `codex plugin marketplace upgrade bretwoz-skills`, then
  `codex plugin add <plugin>@bretwoz-skills`.

Both CLIs cache a plugin by its version, so **a change reaches users only
when the plugin's version goes up**. CI enforces this on every pull request
(`scripts/check_versions.py`).

## Layout

```
.claude-plugin/marketplace.json      Claude Code marketplace
.agents/plugins/marketplace.json     Codex marketplace (same plugins)
plugins/<plugin>/
  .claude-plugin/plugin.json         Claude Code manifest
  .codex-plugin/plugin.json          Codex manifest (same name and version)
  skills/<skill>/SKILL.md            the skill, shared by both
  skills/<skill>/scripts/            scripts the skill runs
  skills/<skill>/references/         material the skill reads on demand
scripts/plugins.py                   install / update in both CLIs
scripts/check_versions.py            version agreement and bump check
tests/                               pytest suite (no network, no real agents)
```

## Development

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q tests
scripts/check_versions.py --base origin/main
claude plugin validate .
```

See [`AGENTS.md`](AGENTS.md) for the rules every change follows.

## License

MIT, Copyright (c) 2026 Bret Woz. See [`LICENSE`](LICENSE).

<!-- Co-authored-by: Claude (Anthropic) <noreply@anthropic.com> -->
