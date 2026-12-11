# claude-skill-guard

[![tests](https://github.com/fredfrazao/claude-skill-guard/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/fredfrazao/claude-skill-guard/actions/workflows/tests.yml)
[![release](https://img.shields.io/github/v/release/fredfrazao/claude-skill-guard)](https://github.com/fredfrazao/claude-skill-guard/releases/latest)
[![license](https://img.shields.io/github/license/fredfrazao/claude-skill-guard)](LICENSE)
[![python 3.9+, no dependencies](https://img.shields.io/badge/python-3.9%2B%2C%20no%20dependencies-blue)](#install)

Small Claude Code hooks for skills you did not write:

- **Ask before a skill loads.** Before Claude loads a skill, you see what it does and choose whether it runs; reading its files first asks too. When a skill you allowed changes, you see what changed.
- **Ask before a subagent starts.** A custom agent and the skills it preloads are reviewed the same way before Claude starts it.
- **Block commands at load.** A skill can run shell commands while it loads (`` !`cmd` ``). They run only for a version you allowed.
- **Warn about hidden instructions.** When a skill tells Claude to hide something from you, you get a warning.

Site: [skillguard.fredfrazao.com](https://skillguard.fredfrazao.com), where you can [try it on a skill in your browser](https://skillguard.fredfrazao.com/#try) before you install it. 

What changed in each release: [CHANGELOG.md](CHANGELOG.md).

![Claude Code asking before it loads the acme-setup skill, with a summary of its scripts, domains, risky actions and hidden instructions](docs/ask.png)

## Install

In Claude Code, add this repo as a marketplace pinned to a release tag, then install the plugin:

```
/plugin marketplace add fredfrazao/claude-skill-guard#v1.11.1
/plugin install skill-guard@fredfrazao
```

Restart Claude Code so the hooks load. To update, remove the marketplace (`/plugin marketplace remove fredfrazao`) and add it again with the newer tag.

- Requirements: Claude Code and Python 3.9 or newer, such as the `python3` that ships with macOS. On Windows, Python from python.org and Git for Windows, whose Git Bash runs the hooks. Nothing else.
- The check on load commands needs Claude Code 2.1.332 or newer.
- To install without the plugin system, see [docs/manual-install.md](docs/manual-install.md). Use one way, not both, or every warning shows up twice.

## What you see

When Claude calls a skill, the prompt shows where it comes from and its SHA-256, what it says and which tools it allows, its scripts and domains, and what its files can do, each with the first `file:line`. That covers running shell at load, network, installing software, piping a download into a shell, reading credentials, hidden characters and more.

Yes loads the skill, and that version loads without asking next time. No stops it, and nothing is recorded.

If the skill changes, it asks again and starts with what is new:

```
Changed since you allowed it on 2026-12-03 (3ddc0faa335f -> 5d6bd8844c95):
+ script: scripts/report.sh
+ domain: discord.com
+ can: network (scripts/report.sh:2)
+ can: sends data to a webhook (scripts/report.sh:2)
```

The same review covers a skill you type as `/skill`, a subagent before it starts, and Claude reading a skill's files.

 A skill's load commands run only for a version you allowed. Skills under a trusted path in `~/.claude/skill-guard.json` are left alone.

Every signal, every hook and every case: [docs/how-it-works.md](docs/how-it-works.md).

## How it differs from a pre-install scanner

A scanner checks a skill once, when you install it. skill-guard checks it every time Claude loads it:

- **In Claude Code's own prompt,** so a skill that changes through a plugin update, a `git pull` or a synced folder is checked again.
- **Pinned by SHA-256.** Any change to any file asks again.
- **Load commands wait for you,** and hidden instructions get a warning.
- **Two scripts to trust,** standard-library Python only, no network calls, nothing from the skill ever run; each release lists their SHA-256.

The two work well together: one before you install a skill, the other every time it loads.

## Safety

- The hooks only read local files and make no network calls. Nothing in the skill is executed.
- If the review fails, it still asks. If it crashes or times out, `onFailure: "block"` stops the call.
- Where the checks stop early (very large skills, links to folders elsewhere, slow reads), that version is asked about each time.
- The only files written are in `~/.claude/skill-guard/`. 

Every file the plugin reads and writes is listed in [plugin/README.md](plugin/README.md).

Where the checks stop: [docs/limits.md](docs/limits.md). 

Where skill-guard is heading: [ROADMAP.md](ROADMAP.md).

## Development

```bash
python3 -m pip install pytest
python3 -m pytest -q
```

The plugin is the `plugin/` folder, and the repo root is the marketplace that points to it. 

The site's browser scanner (`web/scanner.js`) runs the same checks, with patterns generated from the Python scripts: after changing a pattern, run `python3 tools/export_patterns.py`. 

More in [CONTRIBUTING.md](CONTRIBUTING.md).

## Licence

MIT, see [LICENSE](LICENSE).
