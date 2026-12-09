# Security policy

claude-skill-guard is a security tool, so a way to get past it is a vulnerability. That includes a skill that loads, runs its commands or has its files read without the prompt, and a summary that hides what a skill can do.

## Reporting

Report privately through [GitHub's private vulnerability reporting](https://github.com/fredfrazao/claude-skill-guard/security/advisories/new). Please don't open a public issue for a bypass.

Include the Claude Code version, the operating system and a minimal skill or plugin that shows the problem. You get a first answer within 7 days.

## Supported versions

Only the latest release gets fixes. Each release lists the SHA-256 of both scripts, so you can check what you run.

## Known limits

What the guard does not cover by design is listed in [docs/limits.md](docs/limits.md). A way around one of those limits is welcome as an issue, unless it is worse than the page says.
