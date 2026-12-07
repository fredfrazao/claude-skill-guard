# Changelog

What changed in each release of claude-skill-guard. Each release on GitHub also lists the SHA-256 of the scripts.

## 1.7.0 (2026-12-07)

- **New signal: runs downloaded or decoded code.** `eval "$(curl …)"`, `… | base64 -d | sh`, `exec(base64.b64decode(…))`, `eval(atob(…))`, PowerShell `-EncodedCommand` and `iex (… FromBase64String …)` are listed under "Can" with the file and the line.
- An `eval` with nothing fetched or decoded is not flagged, so `eval "$(ssh-agent -s)"` and `eval "$(brew shellenv)"` stay quiet.
- `source <(curl …)` and `. <(curl …)` now count as "pipes a download into a shell".
- **Fix: long lines.** A crafted line could make a scan take many seconds, and a hook that times out does not ask. Every search is now bounded, and 200 KB of one keyword takes under a second.
- The patterns use ASCII case folding in Python, as the browser does.

## 1.6.1 (2026-12-07)

- **Fix: more script types are read.** `.mjs`, `.cjs`, `.zsh`, `.fish`, `.rb`, `.pl`, `.php`, `.lua`, `.ps1`, `.psm1`, `.bat` and `.cmd` were skipped, so they were never listed, hashed or scanned.
- A skill you allowed that ships one of these files gets a new SHA-256, so Claude Code asks about it once more.

## 1.6.0 (2026-12-07)

- **New signal: pipes a download into a shell.** `curl … | sh`, `wget … | sudo bash`, `sh -c "$(curl …)"`, `bash <(curl …)` and `iwr … | iex`.
- A pipe into `python3` or `node` counts only when it runs stdin, so `curl … | python3 -m json.tool` is not flagged.

## 1.5.0 (2026-12-04)

- **New signal: runs its own hooks.** A `hooks:` key in the frontmatter is listed under "Can", with its line.

## 1.4.0 (2026-12-03)

- **What changed.** When a skill you allowed changes, the prompt starts with what the new version adds or drops.
- **New signals:** sends data to a webhook, hides content (invisible or bidi characters, long base64), contains a credential-looking value.
- **Commands at load.** A skill's `` !`cmd` `` runs only for a version you allowed (`PreSkillShellCommand`, Claude Code 2.1.332 or newer).

## 1.3.1 (2026-12-03)

- The site can check a skill in your browser: paste a `SKILL.md` or pick a folder. Nothing is uploaded.
- The browser scanner uses patterns generated from the Python scripts, and a parity test keeps both in step. The hooks are unchanged.

## 1.3.0 (2026-12-03)

- **Ask before a skill loads.** `review_skill_before_use.py` runs on `PreToolUse` and adds a summary to the permission prompt: source, description, scripts, domains, risky actions and hidden instructions.
- Say yes and that version's SHA-256 is recorded. A changed skill asks again, and trusted paths skip the prompt.

## 1.2.0 (2026-11-12)

- Install it as a Claude Code plugin from the `fredfrazao` marketplace. The script is unchanged.

## 1.1.0 (2026-11-11)

- Skills you start yourself (`/skill`, `/plugin:skill`) are checked too, through `UserPromptExpansion`.

## 1.0.0 (2026-11-11)

- First release: a `PostToolUse` hook on `Skill` that warns when a skill tells Claude to hide something from you.
