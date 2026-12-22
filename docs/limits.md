# What skill-guard reads, and where it stops

What skill-guard does not cover, and where its checks stop. <br>
Wherever the checks stop early, that version is asked about each time, because nothing unread is recorded as allowed.

## What it does not do

- It is an English phrase match, not a semantic check. A skill can hide intent in other words, and a harmless line can trip it.
- Text is normalised (NFKC) before it is matched, and about 50 Cyrillic and Greek letters that look Latin are read as Latin. Look-alikes from other scripts (Armenian, Cherokee, symbols) are not, and can hide a phrase or a command.
- A word that mixes Latin letters with those look-alikes shows up as hides content. So does a real mixed word, such as a Latin name with a Russian ending.
- The browser normalises with the Unicode version it ships with, and Python with its own. For letters added in recent Unicode versions, the site can show another result than the plugin.
- The concealment warning runs after the skill is loaded and does not stop it. The phrases are already in the summary you see before it loads, on both paths.
- A skill you type yourself (`/skill`) has no prompt in Claude Code. It is stopped once with the summary, and typing it again within 10 minutes in the same session is your yes.
- So a typed skill you have not allowed stops in `claude -p`, where each run is a new session unless it resumes one. Without a session id, typing it again never allows it.
- A typed skill that could not be read in full, or whose files are not found, runs once and is shown again next time. Its load commands may run for two minutes in that session.
- Claude reading a skill's files with `Read`, `Grep`, `Glob` or a command that names them asks first. A command that builds the path from pieces, or reaches the files through a variable or a script, is not caught.
- A `Grep` over a folder that also holds the project folder or your home folder, such as `~`, is not asked about. Neither is a command over a folder that holds skills, such as `grep -r … ~/.claude`, so that `ls` and `find` there do not ask all day. A skill folder that holds either of them is not guarded on reads, so a project cannot make every read ask.
- Skills your organisation manages are not checked on reads. A symlink deeper inside a commands folder is checked only through its path in that folder.
- A skill folder that is a symlink makes reads of its target folder ask, by any path, since they are the skill's files.
- That check covers the places skills load from, and the marketplaces' copies in `~/.claude/plugins/marketplaces`, which ask on every read. Files outside `skills`, `commands` and `agents` of a copy with no `plugin.json`, and a skill nested in a project subfolder, are read without asking.
- If that check cannot tell whether a path is a skill's, or times out, the read goes ahead: blocking every read would stop Claude working. Once it knows the skill, a failure asks.
- A skill that cannot be read in full asks on every read, and each of those reads waits for the check, up to about 4.5 seconds.
- `allowed.json` can be changed by any program running as you, including a skill that has Bash. It records what you allowed; it is not a lock.

## What is hashed and read

- The SHA-256 covers every file of the skill in full: images, binaries, `node_modules`, and where each symlink points.
- File permissions are not in the SHA-256. A browser cannot read them, and the site has to give the same hash.
- The checks read the first 1 MB of each text file, at most 500 text files and 10 MB per skill. The rest is hashed and listed under "Not read", so that version is asked about each time.
- Files in `node_modules`, `.git`, `__pycache__` and virtual environments are only hashed, except the skill and command files Claude Code loads from there, which are read.
- A skill with more than 10,000 files and folders, or more than 200 MB, is hashed only in part. The site may then show another SHA-256 than the plugin.
- File names and values in the prompt are cleaned of control characters, bidi marks and line separators.
- The site reads `SKILL.md` by that exact name. On a Mac, Claude Code also opens a `skill.md`, so for such a skill the site can show no description.
- A script is a file with a script suffix, one that starts with `#!`, or one marked executable. The site cannot see the executable mark or symlinks, so for those skills it can show another result.
- On Windows, where every file looks executable, a script is known by its suffix (also `.exe`, `.dll`, `.vbs`, `.msi`, `.jar` and the like) or its `#!` line only.

## Symlinks

- A symlink inside the skill is followed, and where it points is part of the hash. A symlink loop is not followed.
- A symlink that leaves the skill to a file is reported. That file is read and hashed wherever it is, because Claude Code reads it too.
- A link to a folder is followed when the folder is in the project, or under `skills`, `commands`, `agents`, `plugins/cache` or `plugins/marketplaces` in `~/.claude` (or `CLAUDE_CONFIG_DIR`). A link to any other folder, or to one that holds the skill, is reported and not read, so that version is asked about each time.
- On Windows, a junction (`mklink /J`) is read as a folder of the skill, wherever it points, as Claude Code loads it. Its files are checked and hashed with the skill's.

## Time

- The review stops reading after 4.5 seconds, within the 15-second hook timeout, also in the middle of a long file. It then says what it did not read.
- Reading takes about 0.6 seconds per MB of text, so a skill with several MB of text runs out of time.
- A file crafted to slow the checks down can make the hook time out. `onFailure: "block"` then stops the call.
- On Windows, antivirus scanning can slow the first read of a large skill. It then runs out of time sooner and is asked about each time.

## Finding the skill

- For a plugin, the version comes from `~/.claude/plugins/installed_plugins.json`, or else the newest folder in the plugin cache.
- A plugin skill or command is reviewed with its whole plugin, `plugin.json` included. Its manifest and marketplace entry can give a name to any file in it, so a smaller review could show the wrong file.
- A change anywhere in a plugin therefore asks again for each of its skills.
- A command in `.claude/commands` keeps its file name: its frontmatter name does not rename it. A skill or command with `fallback` set (`true`, `yes`, `on`, `1`) gives its name up to a plugin skill, so the plugin is reviewed with it.
- A short name reaches a plugin when a frontmatter name, a file or folder name, a key in its manifest or a command written inside the manifest could give it that name.
- A plugin whose manifest cannot be read may be called anything, so it joins every plugin review.
- Allowing one skill of a plugin lets the load commands of all its skills run, as long as nothing in the plugin changes. When one prompt covers several places, the prompt says how many places that covers.
- When one of those places could not be read in full, the load commands wait until each place is allowed on its own.
- In a plugin with more than 500 text files, the skill's own files may be among those not checked. The prompt then says so, and asks each time.
- A marketplace entry can add commands and skills and set a command's allowed tools, from outside the plugin folder. The prompt shows what it and `plugin.json` set, including tools set for a command whose name it cannot read.
- The marketplace entry is part of the plugin's SHA-256, so changing it later asks again. The site does not see it, so for such a plugin it can show another SHA-256.
- When several skills answer to one name and the docs do not say which one loads, the prompt covers all of them.
- Inside a plugin, the prompt also names the other files that answer to the name, or whose name it cannot read.
- When several files answer to the same name (by frontmatter, file or folder name), in a plugin or in your own skill folders, the prompt shows what the first three say and the tools they allow. Past three, it gives how many more there are and their tools.
- Claude Code sorts those files in a way the guard does not repeat, so the prompt cannot say which one loads. Files from every plugin that answers are shown.
- A plugin skill is found by its folder name cleaned the way Claude Code cleans names (`my.skill` becomes `my-skill`). A command is found by its path, with only a literal `.md` taken off.
- A `skills/SKILL.md` at the top of a plugin is its only skill, as in Claude Code. So is a `SKILL.md` at the plugin root when there is no `skills/` folder and `plugin.json` names no skills.
- A command file that is a symlink, and a command or skill file over 1 MiB, are skipped, as in Claude Code. So is a folder called `.mcpb-cache`, also with another case, invisible characters or trailing dots.
- Command files are found with a `.md` suffix in any case. A symlinked `SKILL.md`, or one over 1 MiB, does not hide the command files beside it, as in Claude Code.
- `plugin.json` can name the commands and skills itself. Its `commands` replaces `commands/` in Claude Code, and its `skills` adds folders to `skills/`. A marketplace entry adds its own to those, and for the same command its settings win. A `description` or `allowed-tools` set there is shown instead of the file's.
- Those are read in each form Claude Code takes: a path, a list of paths, a command's `source`, or a command written inside `plugin.json` (`content`). `commands/` is still shown when it is replaced, since more files in the prompt only means more to read.
- Up to 10,000 commands and skills are listed per plugin, and the prompt says when it stopped early.
- Past that cap, a call that names a file exactly (`plugin:name`) still looks for that file on disk.
- `description` and `allowed-tools` are read the same way, plus comments, lists, `>` and `|` blocks and values over several lines. Quoted values are shown with their escapes undone, as YAML reads them. When a value is written in another form (an alias, a tag, an escape YAML does not have), the prompt says it is unknown instead of not set.
- A value with a comment after it on the key's line is shown whole, comment included. Claude Code reads a frontmatter YAML refuses a second time, and then the comment is part of the value.
- A long description or tool list is cut in the prompt, which then says how many characters it left out.
- The frontmatter name is read only from plain `key: value` lines. Anything else (flow syntax, anchors, tags, quoted keys, escapes, comments, an indented mapping, a name over several lines) may hide a name.
- So may a name YAML turns into a number, a date or a boolean (`1e3`, `true`), unless it is quoted.
- Such a skill may answer to any name, so it is added to every prompt in its folder, built-in skills included.
- A plugin skill whose files are not found is asked about, with a note that its contents could not be shown.
- Nested skills (`apps/web/.claude/skills`) are searched for level by level, for at most 1 second and 7 levels down. Hidden folders, `node_modules`, virtual environments and symlinked folders are skipped.
- A nested skill past that is not reviewed. If nothing else has its name, it loads without a prompt and its load commands are blocked.
- Not covered: managed skills, a plugin from a `.zip` or `--plugin-url`, and the command line on Windows (`--add-dir`, `--plugin-dir`, `--settings`; settings files and `/add-dir` count there too). These are not reviewed, and their load commands are blocked when their files are not found.

## Subagents

- A subagent is reviewed when Claude starts it with the Agent tool. The session's own agent (`--agent`, or `agent` in settings) and agents passed as JSON with `--agents` are not reviewed.
- An agent is found by its frontmatter name, or its file name when it has none, in up to 5,000 `.md` files per agents folder. One past that starts without a prompt.

## What the summary means

The summary is a text match, not a review:

- "network" means a URL or `curl` appears in a file, not that the skill will call it.
- "pipes a download into a shell" needs the download and the shell in one command (`\` line breaks count). A download saved to a file and run later in the same file shows up as runs downloaded or decoded code.
- "runs downloaded or decoded code" needs the fetch or the decoding in the same expression as `eval`, `exec` or the shell, within 300 characters on one line (for a pipe, before any `;`). Two steps, such as `base64 -d > f` and then `sh f`, are caught too: see below.
- For those two steps, the file's last part is compared, after putting in the variables the same file sets (`d=/tmp`, `f="$d/x.sh"`, `g=$f`). Between two files of the skill, only a file name with a dot (`x.sh`) counts, since a variable such as `$f` belongs to its own script. A name a program computes (`$(mktemp)`, `os.path.join(…)`) is followed only through the variable that holds it, in the same file.

## Other cases

- A skill with `disable-model-invocation: true` cannot go through the prompt, because Claude cannot call it. You allow it by typing it twice.
- A skill whose scripts write into its own folder (a cache, `__pycache__`) changes its SHA-256, so it is asked about again after it runs, also by each command that names its files.
- Opening a skill folder in Finder can add a `.DS_Store` file, which changes the SHA-256 too.
- With `onFailure: "block"`, if neither `python3` nor `python` starts, or Git Bash is missing on Windows, the Skill tool and every load command are blocked until it is fixed.
- Besides the allowed versions, `allowed.json` keeps the last 50 calls that were asked about, to match a load command and the approval to your answer.
