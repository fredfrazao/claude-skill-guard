# Changelog

What changed in each release of claude-skill-guard. Each release on GitHub also lists the SHA-256 of the scripts.

## 1.15.0 (2026-12-28)

Skill Guard now finds code that is downloaded or decoded to a file and run later.

- **New: a file saved from a download or a decoding and run later** shows up as runs downloaded or decoded code. That covers `curl -o f` and `curl -O`, `wget`, `> f` after `curl` or `base64 -d`, PowerShell `-OutFile`, `DownloadFile` and `WriteAllBytes` of base64, and Python `urlretrieve`. It is then run with `sh`, `bash`, `source`, `python3`, `./f`, `& f`, `Start-Process`, `iex (Get-Content f)` or `exec(open(f).read())`.
- The file can be saved in one file of the skill and run from another, such as a script that downloads it and a `SKILL.md` that runs it.
- Variables set in the same file are followed, so `d=/tmp`, `f="$d/x.sh"`, `curl -o "$f"` and then `sh /tmp/x.sh`, or `g=$f` and `bash "$g"`, are found.
- The prompt shows the line that runs the file.
- A file that is only saved, or used as data (`jq`, `cat`, `open`), is not flagged.
- The browser scanner on the site finds the same.

## 1.14.0 (2026-12-18)

Skill Guard now reads text written in look-alike letters.

- **New: text is normalised (Unicode NFKC) before every check.** Fullwidth letters, ligatures such as `ﬁ` and mathematical letters such as `𝐝𝐨` read as the plain ones. A hidden instruction or a `curl | sh` written that way is now found, and so is a domain.
- The browser scanner on the site does the same, so it still gives the same result as the plugin.
- **New: Cyrillic and Greek letters that look Latin**, such as the Cyrillic `е` in `usеr`, are read as the Latin ones in the checks. A word that mixes them with Latin letters shows up as hides content. Text written wholly in Russian or Greek is not flagged.
- The SHA-256 does not change, so the skills you allowed stay allowed.

## 1.13.0 (2026-12-15)

Skill Guard now asks before a command reads a skill's files.

- **New: a Bash or PowerShell command that names a skill's file asks first**, as `Read` and `Grep` already did. That covers `cat`, `head`, `grep`, `less` and any other command. Each skill the command names is checked, so one you allowed does not let another through.
- **New: `Glob` asks too**, by its path and its pattern. `Grep` and `Glob` without a path check the folder they search.
- The marketplaces' own copies of plugins, in `~/.claude/plugins/marketplaces`, ask on every read.
- The hook now runs before every Bash command, which adds about 0.1 seconds to each. If it cannot tell whether a path is a skill's, the command goes ahead.
- The hook entry `Read|Grep` is now `Read|Grep|Glob|Bash|PowerShell`. If you installed by hand, copy the entries from `docs/manual-install.md` again.

## 1.11.1 (2026-12-11)

Skill Guard now runs on Windows.

- **Fixed: on Windows, every skill was blocked.** The hooks started `python3`, which python.org does not install there. They now start `python3` when it runs, else `python`, in `sh` on macOS and Linux and in Git Bash on Windows. Git for Windows is needed.
- The interpreter is checked without the hook's input, and the script then runs once. A Python that crashes after reading the input fails the check, so the skill is still blocked.
- The plugin's folder is read from an environment variable, so the shell never parses its path.
- **Fixed: on Windows, a skill named in a plugin's `node_modules` path loaded without a prompt.** The manifest's path was split with `/` only, so the folder was skipped.
- On Windows, a file counts as a script by its suffix, including `.exe`, `.dll`, `.vbs`, `.msi` and `.jar`, or its `#!` line, since every file there looks executable. A symlink loop is reported as a link out of the skill, as on macOS and Linux.
- Two prompts at once no longer drop each other's approval on Windows: the list of allowed skills is locked there too.
- In a huge folder, `SKILL.md` is read even when listing the folder used up the time, and the review says when the folder was cut at 10,000 entries.
- The tests run on Windows in CI.

## 1.11.0 (2026-12-11)

Skill Guard now reviews subagents, and the skills a worktree loads from the main checkout.

- **New: a subagent is reviewed before Claude starts it.** An agent's file is its prompt, and the skills in its `skills:` field are loaded into it without the Skill tool, so they used to reach Claude without the review.
- The prompt shows where the agent comes from, what it says, its `tools`, `permissionMode`, `mcpServers` and `hooks`, the skills it preloads, and what all those files can do. Allowing it records that version; a change to the agent or to a skill it preloads asks again.
- Agents are found in `~/.claude/agents`, the project's `.claude/agents` and those of added folders, subfolders included, by their frontmatter name. A plugin's agent is reviewed with its whole plugin. Built-in agents have no file and are left alone.
- Reading an agent's file asks first, as for a skill.
- The plugin adds hooks on `PreToolUse` and `PostToolUse` for `Agent|Task`. If you installed by hand, add the new entries from the README.
- **New: in a git worktree, the main checkout's skills and commands are reviewed.** Claude Code also loads `.claude/skills` and `.claude/commands` from the main checkout, even when they are not in git. They used to load without a prompt; now they are asked about like the project's, and reads of their files ask too.
- The prompt says where they come from: "the main checkout's .claude/skills/<name>". A skill there does not hide a command of the same name in the worktree: both are reviewed.
- The main checkout is found from the files git writes (`.git` and `commondir`), without running git. A submodule does not bring in the outer repository.

## 1.10.0 (2026-12-10)

Skill Guard now reviews skills it used to miss: folders a skill links to, plugins placed in a skills folder, and skills in folders added to the session.

- **New: a symlink to a folder in another place skills come from is read**, that is the project folder, or `skills`, `commands`, `agents`, `plugins/cache` or `plugins/marketplaces` in `~/.claude` (or `CLAUDE_CONFIG_DIR`). Its files are hashed, checked and shown after the skill's own, so a change there asks again.
- A link to any other folder, such as `~/Documents`, `~/.ssh` or `/etc`, is still not read, and that version is asked about each time. A symlink to a single file is read as before, wherever it points.
- Commands inside a symlinked folder of a plugin are found by their name too, with the same rule.
- A command file is read even when the folder that holds it is reached through a folder that is only hashed, such as `node_modules`.
- **New: a plugin placed in `~/.claude/skills/`, or in the project's `.claude/skills/`, is reviewed as a plugin**, as Claude Code loads it (`<name>@skills-dir`). Its skills and reads of its files ask first, with the whole plugin in the SHA-256.
- **New: skills and commands in folders added to the session are reviewed**: `permissions.additionalDirectories` in settings or `--settings`, `--add-dir`, and `/add-dir` (a new `DirectoryAdded` hook). Plugins loaded with `--plugin-dir` or `CLAUDE_CODE_PLUGIN_DIRS` are reviewed too; that flag, `--add-dir` and `--settings` are read from Claude Code's command line on macOS and Linux.
- **New: one list of invisible characters for every check.** Control characters, a soft hyphen, tag characters, variation selectors and other invisible formatting no longer break a concealment phrase.
- "Hides content" now also flags tag characters, Hangul fillers such as U+3164, and the U+206A–U+206F and U+FFF9–U+FFFB formatting characters. A subdivision flag such as England's is not flagged.
- "Changes Claude's config" now also flags a skill that names `skill-guard.json`, `~/.claude/skill-guard`, `allowed.json` or `trusted_paths`, where the trusted paths and approvals are kept.
- Skills that link to a folder in those places, or reach one folder through two names, are asked about once more, because their SHA-256 now covers it.
- The site's scanner reads a skill whose `SKILL.md` is written in lower case, with the same SHA-256 as the plugin, and the plugin picks the same file when a folder holds several case variants (#27, thanks [@badrisatyam1-ctrl](https://github.com/badrisatyam1-ctrl)).

## 1.9.1 (2026-12-09)

- On macOS and Windows, a skill whose `SKILL.md` is written in lower case (`skill.md`) is read and hashed once. It was read twice, so the plugin showed a different SHA-256 than on Linux and on the site, and could report a concealment phrase twice.
- Skills allowed with 1.9.0 or older on macOS or Windows that have a lower-case `skill.md` are asked about once more.

## 1.9.0 (2026-12-09)

- **New: Claude reading a skill's files asks first.** Before `Read` or `Grep` on a file of a skill you have not allowed, you are asked, because its text would reach Claude without the review.
- It covers your skills and commands, the project's, synced skills and installed plugins, whatever the letter case or symlinks in the path. A `Grep` on a folder that holds skills asks too. An allowed version or a trusted path is read without asking.
- The plugin adds a hook on `PreToolUse` for `Read|Grep`. If you installed by hand, add the new entry from the README.

## 1.8.0 (2026-12-09)

- **New: a skill you type yourself (`/skill`) is reviewed too.** Claude Code has no prompt on that path, so a version you have not allowed is stopped once with the same summary. Typing the command again within 10 minutes, in the same session, allows that version and runs it.
- A skill that Claude may not call (`disable-model-invocation: true`) can now be allowed, by typing it twice.
- An approval from either path counts on the other for the same name, and lets the skill's load commands run.
- A skill that could not be read in full runs once when typed again, with its load commands for two minutes in that session.
- The plugin adds a hook on `UserPromptExpansion`, with `onFailure: "block"`. If you installed by hand, add the new entry from the README.

## 1.7.3 (2026-12-09)

- The plugin's README names its manifest folder instead of the icon file. The directory's scan read an image name in the plugin's text as a file that something might run.

## 1.7.2 (2026-12-09)

- **The plugin now lives in `plugin/`.** That folder holds only what runs: the hooks, the two scripts, a README, the licence and the icon. The tests and their fixtures stay outside it.
- **To update by hand, take the scripts from `plugin/`.** The marketplace install finds the new folder by itself.
- **Fix: a change to a skill's allowed tools is named.** The summary of what changed said "only the text changed" when only `allowed-tools` changed, in the file or in the marketplace entry. Now it shows the old and new value.
- For a skill you allowed before 1.7.2, the summary says the old allowed tools were not kept, so you check them yourself.
- The plugin has an icon, and `plugin/README.md` lists every file the plugin reads and writes.

## 1.7.1 (2026-12-09)

- **Fix: a change to a plugin's marketplace entry asks again.** The entry can add commands and set their allowed tools from outside the plugin folder, and it was not in the SHA-256. Plugin skills from a marketplace are asked about once more.
- **Fix: one dense file can no longer hold the review past its time.** The checks now stop inside a file when time runs out, and that version is asked about each time.
- A command source in `plugin.json` that is not a `.md` file is no longer shown as the command, since Claude Code does not load it.
- A backslash in a command file's name stays in its name, as in Claude Code.
- The prompt shows `when_to_use`, which Claude Code also gives the model. A lone `*` in `allowed-tools` is shown as every tool.
- File names and values in the prompt are cleaned of bidi marks and line separators too.
- The hooks no longer write `__pycache__` beside the scripts.
- The site reads emoji, `\r` and line separators as the hooks do.

## 1.7.0 (2026-12-07)

- **New signal: runs downloaded or decoded code.** `eval "$(curl …)"`, `… | base64 -d | sh`, `exec(base64.b64decode(…))`, `eval(atob(…))`, PowerShell `-EncodedCommand` and `iex (… FromBase64String …)` are listed under "Can" with the file and the line.
- An `eval` with nothing fetched or decoded is not flagged, so `eval "$(ssh-agent -s)"` and `eval "$(brew shellenv)"` stay quiet.
- More forms of "pipes a download into a shell": `source <(curl …)`, `| sudo -u root bash`, `| env bash`, `| fish`, `sh <<< "$(curl …)"` and others.
- **Fix: the SHA-256 covers every file in full.** Images, binaries, `node_modules`, bytes past 1 MB and where symlinks point were left out, so they could change without a new prompt. A file a symlink points to outside the skill is now read too.
- **Fix: approvals keep the full SHA-256.** Only 12 characters were kept, which a skill author could match with a second version. Skills you allowed before are asked about once more.
- **Fix: only the version you saw is recorded.** A skill that changed between the prompt and its use, or that was never asked about, was recorded as allowed.
- **Fix: a check that fails no longer lets a skill through.** The hooks set `onFailure: "block"`, stop reading after 4.5 seconds and still ask, and a state file that cannot be written no longer drops the prompt.
- **Fix: the right skill is reviewed.** The plugin version comes from `installed_plugins.json`, and names with spaces or accents, frontmatter names, nested skills and `.claude/commands` are found.
- A load command whose skill is not found is blocked. A plugin skill whose files are not found is asked about.
- A plugin skill or command is reviewed with its whole plugin, `plugin.json` included, so its manifest cannot point the name at a file the prompt did not show.
- **Fix: the prompt describes the file Claude Code loads.** Plugin commands and skills are found the way Claude Code finds them: from `plugin.json`, the marketplace entry, `commands/` and `skills/`, with Claude Code's own names and order. Every other file that answers to the name is shown with what it says and allows.
- A description or allowed tools set in `plugin.json` or the marketplace entry are shown, and say where they come from.
- **Fix: the frontmatter is read as YAML reads it.** Quotes, escapes, comments, lists and `>` or `|` blocks are read, on the hook and on the site. A value written in a form the guard cannot be sure of is shown as unknown instead of not set.
- A value with a comment after it is shown whole, since Claude Code keeps the comment when it parses the frontmatter a second time.
- A long description or tool list says how much the prompt left out, and empty list items are left out.
- A text file over 1 MB is listed under "Not read", and that version is asked about each time.
- The concealment check says when it could not walk the whole skill.
- Commands in folders (`.claude/commands/deploy/SKILL.md`) are found.
- Allowing several skills of one name in a single prompt lets each of them run its load commands.
- A file that starts with `#!` is listed as a script.
- When the frontmatter name is not written plainly, the skill is added to the prompt of any name it could have.
- A symlink loop no longer stops the review.
- `.DS_Store` files are hashed like any other file, so opening a skill folder in Finder can ask again.
- Commands in `.claude/commands` are reviewed like skills, so their load commands wait for your answer too.
- `` ```! `` blocks, `allowed-tools` as a YAML list, a quoted `hooks:` key and a file that starts with a BOM are read correctly. "network" no longer fires on the skill's own name.
- Runs on Python 3.9, the `python3` that ships with macOS.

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
- **New signals.** Sends data to a webhook, hides content (invisible or bidi characters, long base64), contains a credential-looking value.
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
