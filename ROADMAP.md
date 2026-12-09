# Roadmap

Where claude-skill-guard is heading. The themes below are in no particular order, and none of them has a date.

This is a direction, not a commitment. If something here matters to you, or is missing, [open an issue](https://github.com/fredfrazao/claude-skill-guard/issues).

**Last reviewed:** 2026-12-09

## What stays the same

- The hooks only read local files. They never run anything from a skill and never go to the network.
- Python standard library only, Python 3.9 or newer. No dependencies to install.
- The default is to ask. Nothing a skill or a project brings can turn a check off.

## Close what skips the review

Ways a skill can still reach Claude without the prompt, most of them listed in [docs/limits.md](docs/limits.md).

- Skills you start yourself with `/skill` go through the same review as the ones Claude picks.
- Reading the files of a skill you haven't allowed, with `Read` or `Grep`, asks first.
- A symlink that points outside the skill is followed and checked, within the same limits.
- Skills that a git worktree loads from the main checkout are found and reviewed.
- Plugins placed in `~/.claude/skills/` are reviewed as plugins, like the ones installed from a marketplace.

## Better detection and reading

- Text is normalised before matching (Unicode NFKC), with one list of invisible characters for every check.
- Code saved to a file and run later in the same script, such as `base64 -d > f` and then `sh f`.
- A faster scan, so that larger skills are read in full instead of being asked about each time.
- Concealment phrases in Portuguese, Spanish, French and German, each with its own patterns rather than translations.

## The site sees what the plugin sees

- A GitHub link reads each file's mode, so executable bits and symlinks count as they do in the plugin.
- `SKILL.md` is found in any letter case, as Claude Code finds it.

## Usability and teams

- A command line to list, revoke and trust approvals, without editing `allowed.json` by hand.
- Pre-approved SHA-256 lists from your personal settings or your organisation's managed settings.
- An optional warn mode that lets a skill through and adds the summary to the conversation. Only your personal or managed settings can turn it on.
- More forms of a skill's name in its frontmatter, so fewer skills appear in every prompt.

## Distribution and trust

- The plugin declares that it reaches no network hosts.
- CI validates the plugin and the marketplace on every change.
- Releases carry their SHA-256 checksums and build attestations automatically.
- Windows support, tested on a real Windows machine.

## Ideas being explored

Not yet planned. Each one starts as a short study.

- The site reads a whole marketplace from GitHub and shows the result per plugin and per skill.
- Skills managed by an organisation: where they live on disk, so they can be reviewed too.
- A similar guard for MCP servers: what can be checked before a server starts, and before its first tool call.

## Non-goals

- Judging skills with a language model. The checks stay predictable and explainable.
- Running a skill's code, or anything it downloads, to see what it does.
- Reading approvals or settings from a project's repository. A malicious repository could bring a skill and its approval in the same commit.
