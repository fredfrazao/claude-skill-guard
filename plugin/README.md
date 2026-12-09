# Skill Guard

A Claude Code plugin that shows you what a skill does and asks before Claude loads it. It also warns when a skill tells Claude to hide something from you.

Full documentation, screenshots and limits: [github.com/fredfrazao/claude-skill-guard](https://github.com/fredfrazao/claude-skill-guard). Site: [skillguard.fredfrazao.com](https://skillguard.fredfrazao.com).

## Install

In Claude Code, add the marketplace pinned to a release tag, then install the plugin:

```
/plugin marketplace add fredfrazao/claude-skill-guard#v1.7.2
/plugin install skill-guard@fredfrazao
```

Restart Claude Code so the hooks load.

## What is in this folder

- `hooks/hooks.json`: the hook entries Claude Code registers when the plugin is enabled.
- `review_skill_before_use.py`: asks before a skill loads, and blocks the commands an unreviewed skill runs while loading.
- `check_skill_concealment.py`: warns when a skill asks Claude to hide what it read, ran or found.
- `.claude-plugin/plugin.json` and `.claude-plugin/icon.png`: the manifest and the icon.

Both scripts use the Python standard library only (3.9 or newer). They run with `python3` and install nothing.

## What it reads

- The files of the skill being loaded: your skills, the project's, synced skills and installed plugins, under `~/.claude` (or `CLAUDE_CONFIG_DIR`) and the project folder.
- `~/.claude/plugins/installed_plugins.json`, `known_marketplaces.json` and each marketplace's `.claude-plugin/marketplace.json`, to find a plugin's files and its entry.
- `~/.claude/skill-guard.json`, if you create it: an optional list of `trusted_paths`.

Nothing in a skill is executed: its files are only read and hashed.

## What it writes

- `~/.claude/skill-guard/allowed.json`: per allowed skill, the SHA-256, the date, and what that version could do. It never keeps the text of a credential-looking value.
- `~/.claude/skill-guard/allowed.lock` and short-lived `allowed.*.tmp` files, so two sessions never write it at once.

Nothing else is written, and the plugin makes no network calls.

## Licence

MIT, see [LICENSE](LICENSE).
