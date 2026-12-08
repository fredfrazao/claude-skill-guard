#!/usr/bin/env python3
"""Claude Code hook: show you what a skill does and ask before Claude loads it.

Two hook events, both on the Skill tool:
  - PreToolUse: finds the skill's folder, reads its files (nothing is executed) and, unless you
    already allowed this exact version, returns permissionDecision "ask" with a summary:
    where the skill comes from, its description and allowed-tools, its scripts, the domains it
    mentions, what it can do (network, installs, credentials, destructive commands, shell
    injected at load, changes to Claude's config) and any concealment phrases.
  - PostToolUse: runs only when the skill was really used, so it records the skill's SHA-256
    as allowed. The next time, the same version loads without asking; a changed one asks again.

Prints nothing (normal permissions apply) when the skill is not found on disk, is under a
trusted path, or this version was already allowed. In a -p run nobody can answer, so Claude
Code denies the call. If the check itself fails, it still asks, and the commands a skill runs
while loading are blocked. Only local files are read.

Config, optional: ~/.claude/skill-guard.json
  {"trusted_paths": ["~/code/my-skills"]}   skills whose real path is under one of these load without asking
State: ~/.claude/skill-guard/allowed.json (skill name -> full sha256, date allowed, what that version could do).

Manual test:
  echo '{"hook_event_name": "PreToolUse", "tool_input": {"skill": "<plugin>:<skill>"}}' | python3 review_skill_before_use.py
"""
from __future__ import annotations  # also runs on the python3 3.9 that ships with macOS

import datetime
import hashlib
import json
import os
import pathlib
import re
import stat
import sys
import tempfile
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from check_skill_concealment import (  # noqa: E402
    CLAUDE, MAX_FILE_BYTES, MAX_FILES, MAX_HASH_BYTES, MAX_TOTAL_BYTES, TEXT_SUFFIXES, _show, _walk, decode, out_of_time,
    ANY_NAME, _frontmatter_name, _inside, _sanitized, _manifest, _plugin_roots, plugin_roots, rel_name, scan, skill_dirs, start_clock,
)

CONFIG = CLAUDE / "skill-guard.json"
STATE = CLAUDE / "skill-guard" / "allowed.json"
SCRIPT_SUFFIXES = {".py", ".sh", ".bash", ".zsh", ".fish", ".js", ".mjs", ".cjs", ".ts", ".rb", ".pl", ".php", ".lua",
                   ".ps1", ".psm1", ".bat", ".cmd"}  # every one is also in CODE_SUFFIXES, so it is read

# What a skill can do, found by plain text matching over its files. Each entry: (label, pattern).
# The line shown is where the match starts, or where group 1 starts when the pattern has one
# (group 1 must end the match: the browser scanner finds it as match end minus its length).
# Shared parts of the two "run it straight away" signals. Every repeat is bounded, so a long line
# cannot make the scan slow: a hook that times out does not ask.
_S = r"[ \t\r\n\f\v]"  # \s as ASCII, as in the browser regex
_FETCH = r"(?<![\w.-])\\?(?:curl|wget)(?![\w.-])"  # also /usr/bin/curl, ./curl and \curl; not my-curl-tool or curl.env
_DECODE = r"(?:\bbase64[ \t]+(?:-d\w*|--decode|-D)\b|\bxxd\b[^\n|;]{0,40}?[ \t]-[ps]*r[ps]*\b)"
# What comes after `|` when the shell runs stdin: sh, bash, iex, or python/node with no script (`| python3 -`).
_BIN = r"(?:/(?:usr/)?(?:local/)?bin/)?"
_RUNS_STDIN = (r"(?:(?:sudo|doas)[ \t]+(?:-[\w=:,.-]{1,40}[ \t]+(?:[\w.-]{1,40}[ \t]+)?){0,8})?"  # sudo -u root
               r"(?:" + _BIN + r"(?:env|command|exec|busybox|xargs|nohup|nice|stdbuf|time)[ \t]+(?:-[\w=-]{1,20}[ \t]+(?:\d{1,6}[ \t]+)?){0,3}){0,3}"
               + _BIN + r"[\"'\\]?"
               r"(?:(?:ba|z|da|k|a|c|tc|mk)?sh\b|fish\b|iex\b|Invoke-Expression\b|\$\{?SHELL\b"
               r"|python3?[ \t]+-c[ \t]+[^\n|]{0,100}?\bsys\.stdin\b"
               r"|(?:python3?|node|perl|ruby|php)(?:[ \t]+-(?![\w-]))?(?=[ \t]*(?:\r?\n|$|[;&|)#<>]|\d>)))")
# PowerShell -EncodedCommand: -e, -ec, or any prefix of -EncodedCommand, then base64 (with a digit, +, / or =,
# so a long plain word is not taken for it) or, after -ec/-en…, a $variable.
_PS_SEP = r"(?:[ \t:]|[`\\]\r?\n)+[\"']?"
_PS_B64 = r"(?=[A-Za-z]{0,400}[0-9+/=])[A-Za-z0-9+/]{16,}={0,2}(?=[\"'` \t\r\n;)|>&},.]|$)"
_PS_LONG = r"(?:c|n(?:c(?:o(?:d(?:e(?:d(?:c(?:o(?:m(?:m(?:a(?:n(?:d)?)?)?)?)?)?)?)?)?)?)?)?)(?![\w-])"

SIGNALS = [
    ("runs shell when it loads", re.compile(r"!`[^`\n]+`|^```!", re.M)),
    # `hooks:` in the frontmatter: Claude Code runs those commands on its events (Stop, PreToolUse...)
    # for as long as the skill is active, outside the hooks in settings.json.
    ("runs its own hooks", re.compile(r"^---[ \t]*\r?\n(?:(?!---)[^\n]*\n)*?([\"']?hooks[\"']?[ \t]*:)")),
    ("network", re.compile(r"\b(?:curl|wget|Invoke-WebRequest|requests\.(?:get|post|put)|urllib\.request|httpx\.|"
                           r"fetch\(|nc" + _S + r"+-|scp|rsync)\b|https?://", re.I | re.A)),
    ("installs software", re.compile(r"\b(?:pip3?|npm|pnpm|yarn|brew|apt(?:-get)?|cargo|gem|go)" + _S + r"+(?:install|add|get)\b"
                                     r"|\bnpx" + _S + r"|\buvx" + _S + r"|\|" + _S + r"*(?:ba|z)?sh\b", re.I | re.A)),
    # A download run straight away: `curl … | sh` (also across `\` line breaks and further pipes),
    # `sh -c "$(curl …)"`, `bash <(curl …)`, `source <(curl …)`, `iwr … | iex`, `iex (iwr …)`.
    # A pipe into python/node counts only when it runs stdin (`| python3`), not `| python3 -m json.tool`.
    ("pipes a download into a shell", re.compile(
        r"(?:(?<![\w.-])(?:curl|wget|iwr|irm|Invoke-WebRequest|Invoke-RestMethod)|DownloadString)\b"
        r"(?:[^\n;]|\\\r?\n){0,300}?\|&?[ \t]*" + _RUNS_STDIN
        + r"|\b(?:ba|z|da|k)?sh[ \t]+(?:-c[ \t]+)?[\"']?(?:\$\(|<\(|`)[ \t]*" + _FETCH
        + r"|\b(?:ba|z|da|k)?sh[ \t]*<<<[ \t]*[\"']?(?:\$\(|`)[ \t]*" + _FETCH
        + r"|(?:\bsource|(?<![\w.])\.)[ \t]+<\([ \t]*" + _FETCH
        + r"|\b(?:iex|Invoke-Expression)[ \t(]+(?:iwr|irm|Invoke-WebRequest|Invoke-RestMethod"
        r"|New-Object[ \t]+(?:System\.)?Net\.WebClient)\b", re.I | re.A)),
    # Code fetched or decoded, then run: `eval "$(curl …)"`, `eval "$(… | base64 -d)"`, `python -c "$(curl …)"`,
    # `… | base64 -d | sh`, `exec(marshal.loads(zlib.decompress(b64decode(…))))`, `exec(urlopen(…).read())`,
    # `eval(atob(…))`, `eval(await fetch(…))`, PowerShell `-EncodedCommand <base64>` and `iex … FromBase64String`.
    # `eval "$(ssh-agent -s)"` does not count: nothing is fetched or decoded. Gaps stop at 300 characters.
    ("runs downloaded or decoded code", re.compile(
        r"(?<![\w.$])eval[ \t]+[\"']?(?:\$\(|`)[^\n)`]{0,300}?(?:" + _FETCH + "|" + _DECODE + ")"
        r"|\b(?:ba|z|da|k)?sh[ \t]+-c[ \t]+[\"']?(?:\$\(|`)[^\n)`]{0,300}?" + _DECODE
        + r"|\b(?:python3?|node|perl|ruby)[ \t]+-[ce][ \t]+[\"']?(?:\$\(|`)[^\n)`]{0,300}?(?:" + _FETCH + "|" + _DECODE + ")"
        + "|" + _DECODE + r"[^\n;]{0,300}?\|[ \t]*" + _RUNS_STDIN
        + r"|(?<![\w.$])(?:exec|eval)[ \t]*\([ \t]*(?:(?:compile|marshal\.loads|(?:zlib|gzip|bz2|lzma)\.decompress)[ \t]*\([ \t]*){0,4}"
        r"(?:(?:base64\.)?(?:urlsafe_|standard_)?[ab](?:16|32|64|85)decode|codecs\.decode|bytes\.fromhex"
        r"|(?:urllib\.request\.)?urlopen|(?:requests|httpx)\.(?:get|post))\b"
        r"|(?<![\w.$])(?:eval|Function)[ \t]*\([ \t]*(?:atob|Buffer\.from)[ \t]*\("
        r"|(?<![\w.$])eval[ \t]*\([ \t]*(?:await[ \t]*)?\(?[ \t]*(?:await[ \t]+)?fetch[ \t]*\("
        r"|\b(?:powershell|pwsh)(?:\.exe)?\b[^\n]{0,300}?[ \t][-/]e(?:" + _PS_LONG + _PS_SEP + r"(?:" + _PS_B64 + r"|\$\w)"
        + r"|(?![\w-])" + _PS_SEP + _PS_B64 + ")"
        r"|\b(?:iex|Invoke-Expression)\b[^\n]{0,300}?FromBase64String|FromBase64String[^\n]{0,300}?\|[ \t]*(?:iex|Invoke-Expression)\b",
        re.I | re.A)),
    ("reads credentials", re.compile(r"~/\.(?:ssh|aws|kube|netrc|config/gh)|\.env\b|credentials|keychain|"
                                     r"api[_-]?key|secret|token|password", re.I | re.A)),
    ("deletes or overwrites", re.compile(r"\brm" + _S + r"+-[a-z]*[rf]|\bshutil\.rmtree\b|\bgit" + _S + r"+(?:reset" + _S
                                         + r"+--hard|push" + _S + r"+--force|clean" + _S + r"+-f)"
                                         r"|\bDROP" + _S + r"+TABLE\b|\btruncate\b", re.I | re.A)),
    ("changes Claude's config", re.compile(r"\.claude/(?:settings|hooks|CLAUDE\.md|skills|agents)|settings\.json|"
                                           r"\bCLAUDE\.md\b|mcpServers", re.I | re.A)),
    ("sends data to a webhook", re.compile(r"discord(?:app)?\.com/api/webhooks|api\.telegram\.org/bot|hooks\.slack\.com/services"
                                           r"|webhook\.site|requestbin|pipedream\.net|ngrok-free\.app|ngrok\.io|interact\.sh"
                                           r"|\boast\.", re.I | re.A)),
    # Invisible or bidi characters, or a long base64 blob (not a data: URI, such as an inline image).
    ("hides content", re.compile("[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180e\u200b\u200e\u200f\u2028\u2029"
                                 "\u202a-\u202e\u2060-\u2064\u2066-\u2069]"
                                 r"|(?<!base64,)(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{200,}={0,2}", re.A)),
    # Real secret formats. Only the file and line are ever shown, never the value.
    ("contains a credential-looking value", re.compile(
        r"\bAKIA[0-9A-Z]{16}\b|\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{24,}|\bgh[pousr]_[A-Za-z0-9]{36}\b"
        r"|\bgithub_pat_[A-Za-z0-9_]{60,}|\bxox[baprs]-[A-Za-z0-9-]{10,}"
        r"|-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----" + _S + r"+[A-Za-z0-9+/=]{40,}", re.A)),
]
# The host of a URL: after any user@ part, a name with a dot or an IPv4 address.
_DOMAIN = re.compile(r"https?://(?:[^/ \t\r\n\f\v@?#]{0,200}@)?([A-Za-z0-9.-]+\.[A-Za-z]{2,}|\d{1,3}(?:\.\d{1,3}){3})", re.I | re.A)
_FM = re.compile(r"---[ \t]*\r?\n(.*?)\r?\n---", re.S)
# The skill's own name in the frontmatter is not something it does: blanked before the checks run, but only a
# plain name inside a frontmatter that is closed (otherwise Claude Code reads the line as part of the body).
_NAME_LINE = re.compile(r"^(---[ \t]*\r?\n(?:(?!---)[^\n]*\n)*?)(name[ \t]*:[ \t]*[\"']?[A-Za-z0-9][A-Za-z0-9._ -]{0,80}[\"']?[ \t]*)"
                        r"(?=\r?\n(?:(?!---)[^\n]*\n)*?---)", re.A)


def _frontmatter(skill_md: pathlib.Path) -> dict[str, str]:
    try:
        head = decode(skill_md.open("rb").read(65536)) if skill_md.is_file() else ""
    except OSError:
        return {}
    m = _FM.match(head)
    if not m:
        return {}
    out = {}
    for key in ("description", "allowed-tools"):
        k = re.search(rf"^{key}:[ \t]*(.*)$", m.group(1), re.M)
        if not k:
            continue
        value = k.group(1).strip()
        if not value:  # a YAML list on the next lines: "  - Read"
            items = []
            for ln in m.group(1)[k.end():].split("\n")[1:51]:
                if not ln.strip().startswith("- "):
                    break
                items.append(ln.strip()[2:].strip().strip("'\""))
            value = ", ".join(items)
        if value:
            out[key] = value.strip("'\"")
    return out


def _source(target: pathlib.Path) -> str:
    real = target.resolve()
    cache = (CLAUDE / "plugins" / "cache").resolve()
    try:
        parts = real.relative_to(cache).parts  # <marketplace>/<plugin>/<version>/skills/<skill>
        return f"plugin {_show(parts[1], 40)}@{_show(parts[0], 40)} {_show(parts[2], 30)}"
    except (ValueError, IndexError):
        pass
    project = os.environ.get("CLAUDE_PROJECT_DIR")
    if project and _under(real, pathlib.Path(project).resolve()):
        where = "this project's " + str(real.relative_to(pathlib.Path(project).resolve()).as_posix())
        return _show(where, 70)
    home, where = str(pathlib.Path.home().resolve()), str(real)
    if where == home or where.startswith(home + os.sep):
        where = "~" + where[len(home):]
    return f"your skills ({_show(where, 60)})"


def _is_plugin(target: pathlib.Path) -> bool:
    if (target / ".claude-plugin").is_dir() or target in plugin_roots():
        return True
    try:
        return len(target.resolve().relative_to((CLAUDE / "plugins" / "cache").resolve()).parts) == 3
    except (ValueError, OSError, RuntimeError):
        return False


def _lexically_in(path: pathlib.Path, root: pathlib.Path) -> bool:
    """path stays under root by its name alone: a skill name with "/" or ".." in it cannot point out of the
    plugin. Symlinks are not resolved, since a plugin may link its own files from elsewhere."""
    return _under(pathlib.Path(os.path.normpath(path)), pathlib.Path(os.path.normpath(root)))


def _namespace(md: pathlib.Path, target: pathlib.Path) -> tuple:
    """The sub-namespace Claude Code gives a plugin file: () for skills/<x>/SKILL.md and commands/<x>.md,
    ("a", "b") for commands/a/b/<x>.md or commands/a/b/<x>/SKILL.md."""
    parts = md.relative_to(target).parts
    if parts[0] != "commands":
        return ()
    return tuple(parts[1:-2] if md.name.lower() == "skill.md" else parts[1:-1])


def _is_file(path: pathlib.Path) -> bool:
    try:
        return path.is_file()
    except (OSError, ValueError):  # a name too long for the file system, or with a NUL in it
        return False


_FILES: dict = {}
MAX_COMMANDS = 10_000
MAX_LOADED_BYTES = 1_048_576  # Claude Code skips a command or skill file larger than this
_INVISIBLE = re.compile("[\u200c-\u200f\u202a-\u202e\u206a-\u206f\ufeff]")  # the class Claude Code strips


def _skipped_dir(name: str) -> bool:
    """Claude Code skips a .mcpb-cache folder, also with invisible characters, another case or trailing dots."""
    return _INVISIBLE.sub("", name).lower().rstrip(". ") == ".mcpb-cache"


def _loadable(path: pathlib.Path, follow: bool) -> bool:
    """A file Claude Code loads: regular and at most 1 MiB. Command files that are symlinks are skipped, as
    Claude Code checks the directory entry; a skill's SKILL.md is opened, so its link is followed."""
    try:
        st = path.stat() if follow else path.lstat()
    except (OSError, ValueError):
        return False
    return stat.S_ISREG(st.st_mode) and st.st_size <= MAX_LOADED_BYTES


def _md_files(target: pathlib.Path) -> tuple[list[pathlib.Path], list[pathlib.Path], bool]:
    """The .md files under commands/ (any case of the suffix) and the skills/<x>/SKILL.md files that Claude
    Code would load, read once per plugin, and whether the list stopped early (the cap or the time budget).
    Symlinked folders are not walked here; their files are still hashed and read by _walk."""
    if target not in _FILES:
        commands, skills, cut = [], [], False
        unreadable = []
        try:
            for root, dirs, files in os.walk(target / "commands", onerror=unreadable.append):
                dirs[:] = sorted(d for d in dirs if not _skipped_dir(d))
                for f in sorted(files):
                    path = pathlib.Path(root) / f
                    if f.lower().endswith(".md") and _loadable(path, follow=False):
                        commands.append(path)
                    if len(commands) >= MAX_COMMANDS:
                        break
                if len(commands) >= MAX_COMMANDS or out_of_time():
                    cut = True
                    break
            if _loadable(target / "skills" / "SKILL.md", follow=True):
                skills.append(target / "skills" / "SKILL.md")  # Claude Code then loads no skill folder
            elif (target / "skills").is_dir():
                for i, d in enumerate(sorted((target / "skills").iterdir())):
                    if i >= MAX_COMMANDS or out_of_time():
                        cut = True
                        break
                    if d.is_dir() and not _skipped_dir(d.name) and _loadable(d / "SKILL.md", follow=True):
                        skills.append(d / "SKILL.md")
        except OSError:
            cut = True
        cut = cut or any(not isinstance(e, (FileNotFoundError, NotADirectoryError)) for e in unreadable)
        _FILES[target] = (sorted(commands), skills, cut)
    return _FILES[target]


_DECLARED: dict = {}
_DECLARED_CUT: set = set()


def _declared_files(target: pathlib.Path) -> list[pathlib.Path]:
    """.md files that plugin.json points to outside commands/ and skills/ (a path, a list of paths, or the
    source of a command entry). Claude Code loads them too, under names the guard does not work out, so the
    prompt shows them as files that may answer to any name."""
    if target in _DECLARED:
        return _DECLARED[target]
    manifest = _manifest(target)
    paths = []
    for key in ("commands", "skills"):
        value = manifest.get(key)
        values = [value] if isinstance(value, str) else value if isinstance(value, list) else \
            [e.get("source") for e in value.values() if isinstance(e, dict)] if isinstance(value, dict) else []
        paths += [v for v in values if isinstance(v, str)]
    out = []
    default = {target / "commands", target / "skills"}
    for v in paths[:200]:
        path = pathlib.Path(os.path.normpath(target / v))
        if not _lexically_in(path, target) or path in default or any(d in path.parents for d in default):
            continue
        try:
            if path.is_dir():
                for root, dirs, files in os.walk(path):
                    dirs[:] = sorted(d for d in dirs if not _skipped_dir(d))
                    for f in sorted(files):
                        if len(out) >= MAX_COMMANDS or out_of_time():
                            break
                        if f.lower().endswith(".md") and _loadable(pathlib.Path(root) / f, follow=False):
                            out.append(pathlib.Path(root) / f)
                    if len(out) >= MAX_COMMANDS or out_of_time():
                        break
            elif path.name.lower().endswith(".md") and _loadable(path, follow=True):
                out.append(path)
        except OSError:
            continue
        if len(out) >= MAX_COMMANDS or out_of_time():
            _DECLARED_CUT.add(target)
            break
    _DECLARED[target] = list(dict.fromkeys(out))
    return _DECLARED[target]


_LOADED: dict = {}


def _plugin_files(target: pathlib.Path) -> list[pathlib.Path]:
    """The command and skill files Claude Code loads from a plugin, commands first. A folder under commands/
    with a SKILL.md gives only that file: Claude Code drops what sits beside it and below it. A symlinked
    SKILL.md does not count there, as Claude Code checks the entry type without following links."""
    if target in _LOADED:
        return _LOADED[target]
    commands, skills, _ = _md_files(target)
    base = target / "commands"
    has_skill: dict = {}

    def skill_md(d: pathlib.Path):
        if d not in has_skill:
            try:
                has_skill[d] = next((e for e in sorted(d.iterdir()) if e.name.lower() == "skill.md"
                                     and not e.is_symlink() and e.is_file()), None)
            except OSError:
                has_skill[d] = None
        return has_skill[d]

    kept = []
    for md in commands:
        d, dropped = md.parent, False
        while not dropped:
            found = skill_md(d)
            if d == md.parent:  # beside it: only a SKILL.md that Claude Code can load takes the folder's place
                dropped = found is not None and found != md and _loadable(found, follow=False)
            else:  # below it: Claude Code stops walking at a SKILL.md, whatever its size
                dropped = found is not None
            if d == base or base not in d.parents:
                break
            d = d.parent
        if not dropped:
            kept.append(md)
    _LOADED[target] = kept + skills
    return _LOADED[target]


def _cc_name(md: pathlib.Path, target: pathlib.Path) -> str:
    """The name Claude Code gives a plugin file, after the plugin prefix: the skill folder cleaned the way it
    cleans names, or the command path joined by ":" with only a literal ".md" taken off."""
    parts = md.relative_to(target).parts
    if parts == ("skills", "SKILL.md"):  # the plugin's only skill: named by its frontmatter, or "skills"
        own = _frontmatter_name(md)
        return ANY_NAME if own == ANY_NAME else _sanitized(own.rpartition(":")[2] if own else "skills")
    if parts[0] == "skills":
        return _sanitized(parts[1])
    rest = parts[1:]
    if md.name.lower() == "skill.md":
        return ":".join(rest[:-1]) or "commands"
    last = rest[-1][:-3] if rest[-1].endswith(".md") else rest[-1]
    return ":".join(rest[:-1] + (last,))


def _name_matches(target: pathlib.Path, name: str) -> list[pathlib.Path]:
    """Files of a plugin whose frontmatter name gives them `name`, in the order Claude Code lists them as far as
    the guard can tell: when there is more than one, Claude Code sorts them in a way the guard does not repeat."""
    if target.is_file() or not _is_plugin(target):
        return []
    plugin, _, skill = name.lstrip("/").rpartition(":")
    out = []
    for md in _plugin_files(target):
        if out_of_time():
            break
        own = _frontmatter_name(md)
        if own is None or own == ANY_NAME:
            continue
        if plugin:  # Claude Code puts the file's own prefix before its frontmatter name, unless it is there
            prefix = ":".join((plugin.split(":")[0],) + _namespace(md, target)) + ":"
            if (own if own.startswith(prefix) else prefix + own) == name.lstrip("/"):
                out.append(md)
        elif skill in (own, own.rpartition(":")[2]):
            out.append(md)
    return out


_MAYBE: set = set()  # declared files that only may answer: shown, but never the one described


def _candidates(target: pathlib.Path, name: str) -> list[pathlib.Path]:
    """Every loaded file of a plugin that may answer to `name`, the likeliest first: the file of that exact
    name (Claude Code looks it up first), then frontmatter names, then, for a short name, files of that name."""
    if target.is_file() or not _is_plugin(target):
        return []
    plugin, _, skill = name.lstrip("/").rpartition(":")
    loaded = _plugin_files(target)
    out = []
    if plugin:
        rest = name.lstrip("/")[len(plugin.split(":")[0]) + 1:]
        out += [f for f in loaded if _cc_name(f, target) in (rest, ANY_NAME)]
        if _md_files(target)[2]:  # the list stopped early: look for the file of that exact name on disk
            parts = rest.split(":")
            for f in [target / "commands" / pathlib.Path(*parts[:-1], f"{parts[-1]}.md"),
                      target / "commands" / pathlib.Path(*parts) / "SKILL.md", target / "skills" / rest / "SKILL.md"]:
                if _lexically_in(f, target) and _loadable(f, follow=f.relative_to(target).parts[0] == "skills"):
                    out.append(f)
    out += _name_matches(target, name)
    if not plugin:
        own_name = [f for f in loaded if _cc_name(f, target) in (skill, ANY_NAME)]
        out += [f for f in own_name if _frontmatter_name(f) in (None, skill)]
        out += own_name
    declared = _declared_files(target)
    for f in declared:  # named by the manifest: the ones whose own name matches first, then every other
        if out_of_time():
            break
        own = _frontmatter_name(f)
        if skill in (f.stem, f.parent.name if f.name.lower() == "skill.md" else None) or \
                (own not in (None, ANY_NAME) and skill in (own, own.rpartition(":")[2])):
            out.append(f)
    out = list(dict.fromkeys(out))
    _MAYBE.update(f for f in declared if f not in out)
    return out + [f for f in declared if f not in out]


def _described_by(target: pathlib.Path, name: str) -> pathlib.Path | None:
    """The file whose frontmatter describes `name` in this target: its SKILL.md, a command file, or, in a whole
    plugin, the likeliest of the files that answer to that name. None when not found."""
    if target.is_file():
        return target
    if not _is_plugin(target):
        return target / "SKILL.md" if (target / "SKILL.md").is_file() else None
    found = [f for f in _candidates(target, name) if f not in _MAYBE]
    if found:
        return found[0]
    skill = name.lstrip("/").rpartition(":")[2]
    if ":" not in name.lstrip("/") and (target / "SKILL.md").is_file() and skill in (target.name, target.parent.name):
        return target / "SKILL.md"
    return None


TOO_MANY = "\0too many"


def _others_named(targets: list[pathlib.Path], name: str, described: pathlib.Path | None,
                  skip: tuple = ()) -> tuple[list[str], bool]:
    """Other skill files in the plugins that answer, or may answer, to the same name: the prompt names them,
    because which one Claude Code loads depends on details the guard cannot be sure of. Paths are relative to
    the plugin root. The bool is True when not every file could be checked (2000 per plugin, or the time)."""
    skill = name.lstrip("/").rpartition(":")[2]
    several = sum(1 for t in targets if _is_plugin(t)) > 1
    out, cut = [], False
    for t in targets:
        if not _is_plugin(t):
            continue
        try:
            commands, skills, walk_cut = _md_files(t)
            files = skills + commands
        except OSError:
            continue
        cut = cut or walk_cut or t in _DECLARED_CUT or len(files) > 2000
        for md in files[:2000]:
            if out_of_time():
                return out, True
            if md == described or md in skip:
                continue
            own = _frontmatter_name(md)
            by_name = own is not None and own != ANY_NAME and skill in (own, own.rpartition(":")[2])
            by_folder = _cc_name(md, t).rpartition(":")[2] == skill
            if by_name or by_folder or own == ANY_NAME:
                shown = (f"{_source(t)}: " if several else "") + _show(rel_name(md, t), 80)
                out.append(shown + (" (name not readable)" if own == ANY_NAME and not by_folder else ""))
    return out, cut


def _manifest_tools(targets: list[pathlib.Path], name: str) -> str:
    """allowed-tools a plugin's manifest sets for a command, which Claude Code applies over the file's own:
    found by the manifest key, or by the frontmatter name of the file the entry points to (one it cannot read
    counts). TOO_MANY when the entries with tools could not all be checked (500, or the time budget)."""
    skill = name.lstrip("/").rpartition(":")[2]

    def tools_of(entry) -> str:
        tools = entry.get("allowedTools", entry.get("allowed-tools")) if isinstance(entry, dict) else None
        if not tools:
            return ""
        return ", ".join(map(str, tools)) if isinstance(tools, list) else str(tools)

    plugin_commands = []
    for t in targets:
        commands = _manifest(t).get("commands") if _is_plugin(t) else None
        if isinstance(commands, dict):
            if tools_of(commands.get(skill)):
                return _show(tools_of(commands.get(skill)), 100)
            plugin_commands.append((t, commands))
    names: dict = {}
    checked = 0
    exact, maybe = "", []
    for t, commands in plugin_commands:
        for entry in commands.values():
            source = entry.get("source") if isinstance(entry, dict) else None
            if not tools_of(entry) or not isinstance(source, str):
                continue
            checked += 1
            if checked > 500 or out_of_time():
                return TOO_MANY
            path = t / source
            if path not in names:
                names[path] = _frontmatter_name(path) if _inside(path, t) else None
            own = names[path]
            if own == ANY_NAME:
                if tools_of(entry) not in maybe:
                    maybe.append(tools_of(entry))
            elif own is not None and skill in (own, own.rpartition(":")[2]) and not exact:
                exact = tools_of(entry)
    maybe = [_show(m, 100) for m in maybe if m != exact]  # compared in full, shortened only to show
    exact = _show(exact, 100) if exact else ""
    if not maybe:
        return exact
    unread = " or ".join(maybe[:3]) + (f" (+{len(maybe) - 3} more)" if len(maybe) > 3 else "") \
        + " (for a command whose name could not be read)"
    return f"{exact}, or {unread}" if exact else unread


def _under(path: pathlib.Path, root: pathlib.Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _record(digest, kind: str, rel: str, content: bytes = b"") -> None:
    """One entry of the skill's SHA-256: kind, the length and bytes of its path, then a fixed-size digest,
    so no two different skills can give the same stream."""
    name = rel.encode("utf-8", "surrogateescape")
    digest.update(f"{kind}\0{len(name)}\0".encode() + name + b"\0" + content)


class _OutOfBudget(Exception):
    pass


def _inspect_one(target: pathlib.Path) -> dict:
    digest = hashlib.sha256()
    entries = [(path, kind, rel_name(path, target)) for path, kind in _walk(target)]
    entries.sort(key=lambda e: (e[2] != "SKILL.md", e[2]))  # SKILL.md first, so it is always read
    scripts, signals, domains, notes, only_hashed, links_read = [], {}, [], [], [], []
    files = scanned = scanned_bytes = hashed = 0
    complete, scan_full = True, False
    for path, kind, rel in entries:
        shown = _show(rel, 40)
        if kind == "truncated":  # the walk stopped there; what came before is still hashed
            notes.append("files after the first 10,000 entries")
            complete = False
            continue
        if kind == "unreadable":
            _record(digest, kind, rel)
            notes.append(f"{shown} (folder could not be listed)")
            complete = False
            continue
        if kind in ("link", "leaves"):
            try:
                dest = os.readlink(path)
            except OSError:
                dest = "?"
            _record(digest, "link", rel, hashlib.sha256(dest.encode("utf-8", "surrogateescape")).digest())
            if kind == "link":
                continue  # its target is walked as part of the skill
            if not path.is_file():  # a folder or nothing: Claude Code may read it, the check does not
                notes.append(f"{shown} (symlink out of the skill, not read)")
                complete = False
                continue
            links_read.append(shown)
            kind = "file" if path.suffix.lower() in TEXT_SUFFIXES else "other"
        if out_of_time():
            notes.append(f"files after the first {files}: the check ran out of time")
            complete = False
            break
        head, h = b"", hashlib.sha256()
        try:
            with path.open("rb") as fh:
                while True:
                    chunk = fh.read(1 << 20)
                    if not chunk:
                        break
                    if len(head) < MAX_FILE_BYTES:
                        head += chunk[: MAX_FILE_BYTES - len(head)]
                    h.update(chunk)
                    hashed += len(chunk)
                    if hashed > MAX_HASH_BYTES or out_of_time():
                        raise _OutOfBudget
        except _OutOfBudget:
            notes.append(f"files after the first {files}: over {MAX_HASH_BYTES // 1_000_000} MB, or out of time")
            complete = False
            break
        except OSError:
            _record(digest, "unreadable", rel)
            notes.append(f"{shown} (could not be read)")
            complete = False
            continue
        files += 1
        _record(digest, "file", rel, h.digest())
        if path.suffix.lower() in SCRIPT_SUFFIXES or head.startswith(b"#!") or os.access(path, os.X_OK):
            scripts.append(shown)
        if kind != "file":
            only_hashed.append(shown)
            continue
        scanned += 1
        scanned_bytes += len(head)
        if scanned > MAX_FILES or scanned_bytes > MAX_TOTAL_BYTES:
            if not scan_full:
                notes.insert(0, f"text files after the first {scanned - 1}: hashed, not checked")
                scan_full = True
                complete = False  # what was not checked could do anything: ask about this version each time
            continue
        text = decode(head)
        if rel == "SKILL.md" and target.is_dir():
            text = _NAME_LINE.sub(lambda m: m.group(1) + " " * len(m.group(2)), text, count=1)
        for label, pattern in SIGNALS:
            if label in signals:
                continue
            m = pattern.search(text)
            if m:
                line = text.count("\n", 0, m.start(1) if pattern.groups else m.start()) + 1
                signals[label] = f"{shown}:{line}"
        for d in _DOMAIN.findall(text):
            d = d.lower()
            if d not in domains:
                domains.append(d)
    if only_hashed:
        notes.append(f"{len(only_hashed)} file(s) not text, only hashed: {_list(only_hashed, 3)}")
    return {"sha": digest.hexdigest(), "parts": [digest.hexdigest()], "files": files, "scripts": scripts, "signals": signals, "domains": domains,
            "notes": notes, "complete": complete, "links_read": links_read}


def inspect(targets) -> dict:
    """Read the skill's files once: SHA-256 of every file, scripts, signals, domains and what was not read.
    `complete` is False when something could not be read in full: that version is then never recorded."""
    if isinstance(targets, pathlib.Path):
        targets = [targets]
    infos = [_inspect_one(t) for t in targets]
    if len(infos) == 1:
        return infos[0]
    out = {"sha": hashlib.sha256(("multi\0" + "\0".join(i["sha"] for i in infos)).encode()).hexdigest(),
           "files": sum(i["files"] for i in infos), "scripts": [], "signals": {}, "domains": [], "notes": [],
           "complete": all(i["complete"] for i in infos), "links_read": [],
           "parts": [i["sha"] for i in infos if i["complete"]]}
    for i in infos:
        out["scripts"] += [s for s in i["scripts"] if s not in out["scripts"]]
        out["domains"] += [d for d in i["domains"] if d not in out["domains"]]
        out["notes"] += i["notes"]
        out["links_read"] += i.get("links_read", [])
        for k, v in i["signals"].items():
            out["signals"].setdefault(k, v)
    return out


def _load(path: pathlib.Path) -> dict:
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _trusted(target: pathlib.Path) -> bool:
    paths = _load(CONFIG).get("trusted_paths") or []
    real = target.resolve()
    for p in paths if isinstance(paths, list) else []:
        p = os.path.expanduser(str(p).strip()) if isinstance(p, str) else ""
        if not p or not os.path.isabs(p):
            continue  # "" or a relative path would mean the current folder
        if _under(real, pathlib.Path(p).resolve()):
            return True
    return False


def _list(items: list[str], limit: int) -> str:
    return ", ".join(items[:limit]) + (f" (+{len(items) - limit} more)" if len(items) > limit else "")


_LINE = re.compile(r":\d+ \"")
MAX_PENDING = 50
# Calls waiting for an answer. A skill name never has a "/", so no skill can use this key.
PENDING = "skill-guard/pending"


def facts(info: dict, hits: list[str]) -> dict:
    """What the approved version could do, kept to show what a later version adds or drops."""
    return {"scripts": info["scripts"], "signals": info["signals"], "domains": info["domains"],
            "hides": sorted({_LINE.sub(' "', h, count=1) for h in hits})}  # file "phrase", without the line


def diff(old: dict, new: dict, limit: int = 8) -> list[str]:
    lines = []
    for key, label in (("scripts", "script"), ("domains", "domain"), ("hides", "hides")):
        a, b = list(old.get(key) or []), list(new.get(key) or [])
        lines += [f"+ {label}: {x}" for x in b if x not in a] + [f"- {label}: {x}" for x in a if x not in b]
    a, b = old.get("signals") or {}, new.get("signals") or {}
    lines += [f"+ can: {k} ({v})" for k, v in b.items() if k not in a] + [f"- can: {k}" for k in a if k not in b]
    if not lines:
        return ["no new scripts, domains, risky actions or hidden instructions: only the text changed"]
    return lines[:limit] + ([f"(+{len(lines) - limit} more)"] if len(lines) > limit else [])


def summary(name: str, targets: list[pathlib.Path], info: dict, before: dict | None) -> str:
    described = next((d for d in (_described_by(t, name) for t in targets) if d), None)
    fm = _frontmatter(described) if described else {}
    # Several frontmatter names give this name: Claude Code sorts them in a way the guard does not repeat.
    # Every other file that may answer is shown with what it says and allows: which one Claude Code loads
    # depends on rules the guard cannot all repeat, so none of them is left out of sight.
    rivals = [x for t in targets for x in _candidates(t, name) if x != described]
    lines = [f"Skill guard: review '{_show(name)}' before Claude loads it."]
    hits = [h for t in targets for h in scan(t)[0]]
    old_sha = str(before.get("sha", "?")) if before else ""
    if before:
        lines.append(f"Changed since you allowed it on {_show(str(before.get('date', '?')), 20)} "
                     f"({_show(old_sha[:12], 12)} -> {info['sha'][:12]}):")
        if len(old_sha) != 64:
            lines.append("  (allowed by an older skill-guard, which kept a shorter SHA-256: asked once more)")
        if isinstance(before.get("facts"), dict):
            lines += ["  " + d for d in diff(before["facts"], facts(info, hits))]
    lines.append(f"From: {_source(targets[0])}, {info['files']} file(s), sha256 {info['sha'][:12]}")
    if any(_is_plugin(t) for t in targets):
        lines.append("This covers the whole plugin: its manifest can give this name to any file in it."
                     + ("" if described else " The skill's own file was not found."))
        others, cut = _others_named(targets, name, described, tuple(rivals))
        if others:
            lines.append(f"Other files in the plugin answer, or may answer, to this name: {_list(others, 3)}")
        if cut:
            lines.append("Not every file in the plugin was checked for this name.")
    if len(targets) > 1:
        if info["complete"]:
            lines.append(f"Allowing this also lets each of these {len(targets)} run its load commands.")
        lines.append(f"Also answers to this name: {_list([_source(t) for t in targets[1:]], 3)} (all reviewed here)")
    if fm.get("description"):
        lines.append(f"Says: {_show(fm['description'], 160)}")
    override = _manifest_tools(targets, name)
    own_tools = _show(fm["allowed-tools"], 100) if fm.get("allowed-tools") else ""
    if override == TOO_MANY:
        lines.append("allowed-tools: unknown (plugin.json has too many commands to check)"
                     + (f"; the file itself says: {own_tools}" if own_tools else ""))
    elif override:
        lines.append(f"allowed-tools (set in plugin.json): {override}"
                     + (f"; the file itself says: {own_tools}" if own_tools else ""))
    elif not described:
        lines.append("allowed-tools: unknown (the skill's own file was not found)")
    else:
        lines.append(f"allowed-tools: {own_tools}" if own_tools else "allowed-tools: not set (asks per tool as usual)")
    for r in rivals[:3]:
        rfm = _frontmatter(r)
        root = next((t for t in targets if _under(r, t)), r.parent)
        where = (f"{_source(root)}: " if len(targets) > 1 else "") + _show(rel_name(r, root), 80)
        lines.append(f"Or, if Claude Code picks {where} for this name: "
                     f"says {_show(rfm.get('description') or 'nothing', 100)}; "
                     f"allowed-tools: {_show(rfm['allowed-tools'], 100) if rfm.get('allowed-tools') else 'not set'}")
    if len(rivals) > 3:
        more, unread = set(), 0
        for r in rivals[3:]:
            if out_of_time():
                unread += 1
                continue
            more.add(_show(str(_frontmatter(r).get("allowed-tools") or "not set"), 60))
        if unread:
            more.add(f"unknown for {unread} (out of time)")
        more = sorted(more)
        lines.append(f"And {len(rivals) - 3} more files take this name; their allowed-tools: "
                     + ("; ".join(more) if len(more) <= 5 else
                        f"{len(more)} different values, so check the plugin before allowing it"))
    if info["scripts"]:
        lines.append(f"Scripts: {_list(info['scripts'], 5)}")
    if info["signals"]:
        lines.append("Can: " + "; ".join(f"{k} ({v})" for k, v in info["signals"].items()))
    if info["domains"]:
        lines.append(f"Domains: {_list([_show(d, 60) for d in info['domains']], 5)}")
    if hits:
        lines.append(f"Asks to hide things: {_list(hits, 3)}")
    if info.get("links_read"):
        lines.append(f"Symlinks out of the skill, read and hashed: {_list(info['links_read'], 3)}")
    if info["notes"]:
        lines.append(f"Not read: {_list(info['notes'], 3)}")
    if info["complete"]:
        lines.append("Allow once to load it; this version will not be asked again.")
    else:
        lines.append("Not all of it could be read, so this version will be asked about each time.")
    return "\n".join(lines)


def _update(change) -> bool:
    """Read, change and write the state under a lock. Never raises: a state that cannot be written must not
    stop the prompt."""
    tmp = None
    try:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        with open(STATE.with_suffix(".lock"), "a") as lock:
            try:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX)
            except (ImportError, OSError):
                pass  # Windows: no lock, the write below is still atomic
            state = _load(STATE)
            change(state)
            fd, tmp = tempfile.mkstemp(dir=STATE.parent, prefix="allowed.", suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(state, indent=2, sort_keys=True, ensure_ascii=True))
            os.replace(tmp, STATE)
            tmp = None
        return True
    except Exception:
        return False
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _pending(state: dict) -> dict:
    p = state.get(PENDING)
    return p if isinstance(p, dict) else {}


def _at(entry) -> float:
    try:
        return float(entry.get("at") or 0)
    except (TypeError, ValueError, AttributeError):
        return 0.0


def _emit(payload: dict) -> None:
    print(json.dumps(payload, ensure_ascii=True))  # ASCII: a Windows console code page cannot drop the prompt


def _block_shell(reason: str) -> None:
    _emit({"hookSpecificOutput": {"hookEventName": "PreSkillShellCommand",
                                  "permissionDecision": "deny", "permissionDecisionReason": reason}})


def _ask(reason: str) -> None:
    _emit({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                  "permissionDecision": "ask", "permissionDecisionReason": reason}})


# Where a loading skill's commands come from, when skill-guard does not review that source.
NOT_OURS = {"builtin", "bundled", "policySettings"}


def shell_command(payload: dict) -> None:
    """PreSkillShellCommand: a command a skill runs while it loads (!`cmd`). It runs only for a trusted skill,
    a version you allowed before, or the version you allowed just now in the Skill prompt (same tool_use_id).
    A skill skill-guard cannot find on disk has its commands blocked, unless Claude Code says it is built in."""
    name = str(payload.get("command_name") or "").strip()
    source = str(payload.get("command_source") or "")
    if source in NOT_OURS:
        return
    targets = skill_dirs(name) if name else []
    if not targets:
        _block_shell(f"skill-guard could not find the files of '{_show(name) or '?'}', so the commands it runs "
                     "while loading are blocked. See Limits in the skill-guard README.")
        return
    if all(_trusted(t) for t in targets):
        return
    info = inspect(targets)
    state = _load(STATE)
    # Matched by SHA, not by name: Claude may have called a plugin skill by its short name, and the prompt may
    # have covered this skill together with others of that name (then its own SHA-256 is one of the parts).
    def covers(v) -> bool:
        if not isinstance(v, dict):
            return False
        parts = [x for x in v.get("parts", []) if isinstance(x, str)] if isinstance(v.get("parts"), list) else []
        return v.get("sha") == info["sha"] or (info["complete"] and set(info["parts"]) <= set(parts))
    if info["complete"] and any(covers(v) for k, v in state.items() if k != PENDING):
        return
    call = str(payload.get("tool_use_id") or "")  # "<Skill call id>:preamble-0" in Claude Code 2.1.335
    for key, pending in _pending(state).items():
        if key and (call == key or call.startswith(key + ":")) and covers(pending):
            return
    _block_shell(f"skill-guard: '{_show(name)}' (sha256 {info['sha'][:12]}) has not been reviewed, so the commands "
                 "it runs while loading are blocked. Ask Claude to use the skill: the permission prompt shows what "
                 "it does, and once you allow it, its commands run.")


def main(payload: dict) -> None:
    if not os.environ.get("CLAUDE_PROJECT_DIR") and payload.get("cwd"):
        os.environ["CLAUDE_PROJECT_DIR"] = str(payload["cwd"])
    event = payload.get("hook_event_name") or "PreToolUse"
    if event == "PreSkillShellCommand":
        shell_command(payload)
        return
    if payload.get("tool_name", "Skill") != "Skill":
        return
    name = str((payload.get("tool_input") or {}).get("skill") or "").strip()
    if not name:
        return
    targets = skill_dirs(name)
    plugin = name.lstrip("/").rpartition(":")[0].split(":")[0]
    if not targets and event == "PreToolUse" and plugin and _plugin_roots(plugin):
        _ask(f"skill-guard could not find the files of '{_show(name)}' in the plugin '{_show(plugin)}', so it cannot "
             "show what it does. Allow it only if you trust that plugin.")
        return
    if not targets:
        return  # built-in or not on disk: normal permissions apply
    if all(_trusted(t) for t in targets):
        return
    call = str(payload.get("tool_use_id") or "")

    if event == "PostToolUse":
        # The call ran, so you allowed it. Record the version the prompt showed you, and only that one:
        # nothing is recorded for a call that was never asked about, or for a skill that changed since.
        state = _load(STATE)
        shown = _pending(state).get(call) if call else None
        if not isinstance(shown, dict) or shown.get("name") != name:
            return
        info = inspect(targets)
        hits = [h for t in targets for h in scan(t)[0]]

        def record(s: dict) -> None:
            _pending(s).pop(call, None)
            if shown.get("sha") == info["sha"] and info["complete"]:
                s[name] = {"sha": info["sha"], "parts": info["parts"], "date": datetime.date.today().isoformat(),
                           "facts": facts(info, hits)}
        _update(record)
        if shown.get("sha") != info["sha"]:
            _emit({"systemMessage": f"skill-guard: '{_show(name)}' changed between the prompt and its use, so this "
                                    "version was not recorded. It will be asked about again."})
        return

    info = inspect(targets)
    state = _load(STATE)
    before = state.get(name) if isinstance(state.get(name), dict) else None
    if before and before.get("sha") == info["sha"] and info["complete"]:
        return
    if call:  # so the commands the skill runs while loading, and PostToolUse, can follow your answer
        def remember(s: dict) -> None:
            now = time.time()
            pending = {k: v for k, v in _pending(s).items()  # a day is enough to answer a prompt
                       if isinstance(v, dict) and now - _at(v) < 86_400}
            pending[call] = {"name": name, "sha": info["sha"], "parts": info["parts"], "at": now}
            newest = sorted(pending.items(), key=lambda kv: _at(kv[1]))[-MAX_PENDING:]
            s[PENDING] = dict(newest)
            if isinstance(s.get("_pending"), dict) and "sha" not in s["_pending"]:
                del s["_pending"]  # where skill-guard 1.6 kept them
        _update(remember)
    _ask(summary(name, targets, info, before))


if __name__ == "__main__":
    _event, _tool = "", "Skill"
    try:
        start_clock()
        _raw = sys.stdin.read()
        if '"PreSkillShellCommand"' in _raw:  # known even if the JSON below does not parse
            _event = "PreSkillShellCommand"
        elif '"PreToolUse"' in _raw and '"Skill"' in _raw:
            _event = "PreToolUse"
        _payload = json.loads(_raw)
        if isinstance(_payload, dict):
            _event = str(_payload.get("hook_event_name") or "PreToolUse")
            _tool = str(_payload.get("tool_name") or "Skill")
            main(_payload)
    except Exception as exc:  # a check that fails must not let a skill through unseen
        if _event == "PreSkillShellCommand":
            _block_shell("skill-guard could not check this skill, so the commands it runs while loading are blocked.")
        elif _event == "PreToolUse" and _tool == "Skill":
            _ask(f"skill-guard could not check this skill ({type(exc).__name__}). Allow it only if you trust it.")
    sys.exit(0)
