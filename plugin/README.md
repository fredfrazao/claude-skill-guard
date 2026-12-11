# Skill Guard

A Claude Code plugin that shows you what a skill does and asks before Claude loads it. It also warns when a skill tells Claude to hide something from you.

Full documentation, screenshots and limits: [github.com/fredfrazao/claude-skill-guard](https://github.com/fredfrazao/claude-skill-guard). Site: [skillguard.fredfrazao.com](https://skillguard.fredfrazao.com).

## Install

In Claude Code, add the marketplace pinned to a release tag, then install the plugin:

```
/plugin marketplace add fredfrazao/claude-skill-guard#v1.11.1
/plugin install skill-guard@fredfrazao
```

Restart Claude Code so the hooks load.

## What is in this folder

- `hooks/hooks.json`: the hook entries Claude Code registers when the plugin is enabled.
- `review_skill_before_use.py`: asks before a skill loads or Claude reads its files, and blocks the commands an unreviewed skill runs while loading.
- `check_skill_concealment.py`: warns when a skill asks Claude to hide what it read, ran or found.
- `.claude-plugin/`: the manifest and the icon.

Both scripts use the Python standard library only (3.9 or newer). They run with `python3`, or `python` where there is none (Windows), in `sh` or Git Bash, and install nothing.

## What it reads

- The files of the skill being loaded: your skills, the project's, synced skills, installed plugins, plugins placed in a skills folder or loaded with `--plugin-dir`, and the skills of folders added to the session. A folder a skill links to is read as part of it when it is in the project or a place skills come from under `~/.claude`.
- `~/.claude/plugins/installed_plugins.json`, `known_marketplaces.json` and each marketplace's `.claude-plugin/marketplace.json`, to find a plugin's files and its entry.
- The `additionalDirectories` of your, the project's and your organisation's settings, `CLAUDE_CODE_PLUGIN_DIRS`, and on macOS and Linux the command line Claude Code was started with (`--add-dir`, `--plugin-dir`, `--settings`, `--project-config-root`). These find the added folders and plugins.
- `~/.claude/skill-guard.json`, if you create it: an optional list of `trusted_paths`.

Nothing in a skill is executed: its files are only read and hashed.

## What it writes

- `~/.claude/skill-guard/allowed.json`: per allowed skill, the SHA-256, the date, and what that version could do. It never keeps the text of a credential-looking value, and it also keeps the folders `/add-dir` added in your 200 latest sessions, for 30 days.
- `~/.claude/skill-guard/allowed.lock` and short-lived `allowed.*.tmp` files, so two sessions never write it at once.

Nothing else is written, and the plugin makes no network calls.

## Licence

MIT, see [LICENSE](LICENSE).
