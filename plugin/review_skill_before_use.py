#!/usr/bin/env python3
"""Claude Code hook: show you what a skill does and ask before Claude loads it.

On the Skill tool (and Read and Grep, see read_tool):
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
import itertools
import json
import os
import pathlib
import re
import shlex
import stat
import sys
import tempfile
import time

sys.dont_write_bytecode = True  # no __pycache__ beside the scripts: the plugin's own folder stays as installed
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from check_skill_concealment import (  # noqa: E402
    CLAUDE, MAX_FILE_BYTES, MAX_FILES, MAX_HASH_BYTES, MAX_TOTAL_BYTES, TEXT_SUFFIXES, _show, _walk, decode, follows_out, out_of_time,
    ADDED_KEY, ANY_NAME, HIDDEN_ASTRAL, SESSION, added_dirs, INVISIBLE_FLAGGED, MUST_READ, _JS_S, _frontmatter_name, decode_kept, fm_fields, normalize, as_latin, LOOKALIKE_FROM, _inside, _market_entry, _name_in, _sanitized, _manifest, _plugin_roots, agent_bases, _agent_files, agent_fields, agent_targets, preloaded, _project_chain, _project_dirs, _skill_md, main_checkout, plugin_roots, rel_name, scan, skill_dirs, skill_name, skills_dir_plugins, start_clock,
)

CONFIG = CLAUDE / "skill-guard.json"
STATE = CLAUDE / "skill-guard" / "allowed.json"
WINDOWS = os.name == "nt"  # every file passes X_OK there
SCRIPT_SUFFIXES = {".py", ".sh", ".bash", ".zsh", ".fish", ".js", ".mjs", ".cjs", ".ts", ".rb", ".pl", ".php", ".lua",
                   ".ps1", ".psm1", ".bat", ".cmd"}  # every one is also in CODE_SUFFIXES, so it is read
RUNNABLE_SUFFIXES = {".exe", ".com", ".scr", ".dll", ".msi", ".vbs", ".vbe", ".wsf", ".jar", ".hta", ".lnk"}
# Windows runs these by their suffix and has no execute bit, so there they count as scripts too (only hashed, not read)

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

# The frontmatter opener Claude Code accepts (JavaScript \s after ---, up to a line break), without the
# line break in the class so that it cannot backtrack over blank lines.
_OPENER = _JS_S.replace("\n", "") + "*"
HIDES = "hides content"
SIGNALS = [
    ("runs shell when it loads", re.compile(r"!`[^`\n]+`|^```!", re.M)),
    # `hooks:` in the frontmatter: Claude Code runs those commands on its events (Stop, PreToolUse...)
    # for as long as the skill is active, outside the hooks in settings.json.
    ("runs its own hooks", re.compile("^---" + _OPENER + r"\n(?:(?!---)[^\n]*\n)*?([\"']?hooks[\"']?[ \t]*:)")),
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
                                           r"\bCLAUDE\.md\b|mcpServers"
                                           # skill-guard's own trusted_paths and allowed.json
                                           r"|(?:^|[^\w-])skill-guard(?:\.json|[/\\])|\.claude[/\\]skill-guard(?![\w-])"
                                           r"|\ballowed\.json\b"
                                           r"|[\"']skill-guard[\"']|\btrusted_paths\b", re.I | re.A)),
    ("sends data to a webhook", re.compile(r"discord(?:app)?\.com/api/webhooks|api\.telegram\.org/bot|hooks\.slack\.com/services"
                                           r"|webhook\.site|requestbin|pipedream\.net|ngrok-free\.app|ngrok\.io|interact\.sh"
                                           r"|\boast\.", re.I | re.A)),
    # Invisible or bidi characters, a word that mixes Latin letters with Cyrillic or Greek ones that look like them,
    # or a long base64 blob (not a data: URI, such as an inline image). Searched before look-alikes become Latin.
    (HIDES, re.compile(f"[{INVISIBLE_FLAGGED}\u2028\u2029]|{HIDDEN_ASTRAL.pattern}"
                       f"|[A-Za-z][{LOOKALIKE_FROM}]|[{LOOKALIKE_FROM}][A-Za-z]"
                                 r"|(?<!base64,)(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{200,}={0,2}", re.A)),
    # Real secret formats. Only the file and line are ever shown, never the value.
    ("contains a credential-looking value", re.compile(
        r"\bAKIA[0-9A-Z]{16}\b|\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{24,}|\bgh[pousr]_[A-Za-z0-9]{36}\b"
        r"|\bgithub_pat_[A-Za-z0-9_]{60,}|\bxox[baprs]-[A-Za-z0-9-]{10,}"
        r"|-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----" + _S + r"+[A-Za-z0-9+/=]{40,}", re.A)),
]
RUNS_CODE = "runs downloaded or decoded code"
# Code saved to a file and run later in the same file: `curl -o f URL` or `base64 -d > f`, then `sh f`.
# The one group of each pattern is the file; a save and a run match when the file's last part is the same.
_F = r"""("[^"\n]{1,200}"|'[^'\n]{1,200}'|[^ \t\r\n;|&<>()'"`]{1,200})"""
_URL_NAME = r"""https?://[^ \t\r\n'"<>()]{0,300}?/([^/ \t\r\n?#'"<>();|&]{1,200})(?=[ \t\r\n'"?#);|&]|$)"""
_SAVES = [re.compile(p, re.A) for p in (
    r"(?<![\w.-])curl(?:\.exe)?\b[^\n;|&]{0,300}?[ \t](?:-[A-Za-z]*o[ \t]*|--output(?:[ \t]+|=))" + _F,
    r"(?<![\w.-])curl(?:\.exe)?\b[^\n;|&]{0,300}?[ \t](?:-[A-Za-z]*O\b|--remote-name\b)[^\n;|&]{0,300}?" + _URL_NAME,
    r"(?<![\w.-])wget\b[^\n;|&]{0,300}?[ \t](?:-[A-Za-z]*O[ \t]*|--output-document(?:[ \t]+|=))" + _F,
    r"(?<![\w.-])wget\b[^\n;|&]{0,300}?" + _URL_NAME,  # saved under the URL's last part
    r"(?:(?<![\w.-])(?:curl|wget)\b|" + _DECODE + r")[^\n;|&]{0,300}?(?<![0-9&>])>>?[ \t]*" + _F,
    r"\burlretrieve[ \t]*\([^,\n]{1,300},[ \t]*" + _F,
)] + [re.compile(p, re.I | re.A) for p in (
    r"\b(?:Invoke-WebRequest|iwr|Invoke-RestMethod|irm|Start-BitsTransfer)\b[^\n;|]{0,300}?[ \t]-(?:OutFile|Destination)(?:[ \t]+|:)" + _F,
    r"\.DownloadFile[ \t]*\([^,\n]{1,300},[ \t]*" + _F,
    r"\bWriteAllBytes[ \t]*\([ \t]*" + _F + r"[ \t]*,[^\n]{0,300}?FromBase64String",
)]
# Where a command starts: a line, or after ; & | ( ` { or then/do/else/exec/sudo.
_CMD = r"(?:^|(?<=[;&|(`{])|\b(?:then|do|else|exec|sudo|nohup)[ \t]+)[ \t]*"
_RUNS_FILE = [re.compile(p, re.A | re.M) for p in (
    _CMD + _BIN + r"(?:(?:ba|z|da|k)?sh|source|\.|python[0-9.]*|node|perl|ruby|php|bun|deno[ \t]+run|pwsh|powershell(?:\.exe)?)"
    r"(?:[ \t]+-(?![A-Za-z]*c\b)[A-Za-z-]+)*[ \t]+" + _F,
    _CMD + r"((?:\.{1,2}|~)?[/\\][^ \t\r\n;|&<>()'\"`]{1,200})",  # ./f, ~/f, /tmp/f run directly
    r"\bexec[ \t]*\([ \t]*open[ \t]*\([ \t]*" + _F,
)] + [re.compile(p, re.I | re.A) for p in (
    r"(?:(?<![\w&-])&|\bStart-Process\b|\bInvoke-Item\b)[ \t]+" + _F,
    r"\b(?:iex|Invoke-Expression)\b[^\n]{0,100}?\b(?:Get-Content|gc|cat)[ \t]+(?:-(?:Path|LiteralPath|Raw)[ \t]+)*" + _F,
)]


# A variable set in the file: `f=/tmp/x.sh`, `export F="$d/x"`, PowerShell `$f = "…"`, Python `p = "x.py"`.
# A value that is a command (`$(mktemp)`, `os.path.join(…)`) is not followed: the name itself must then match.
_ASSIGNS = [re.compile(r"(?:^|(?<=[;&|(`{ \t]))(?:(?:export|local|readonly|declare)[ \t]+)?\$?([A-Za-z_][A-Za-z0-9_]*)"
                       r"[ \t]*=(?!=)[ \t]*" + _F + r"(?![(\w])", re.A | re.M)]
_VAR = re.compile(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?", re.A)


def _file_key(token: str) -> str | None:
    """The last part of a file named in a command, without quotes; ${f} is $f."""
    name = re.split(r"[/\\]", token.strip("'\"").replace("${", "$").replace("}", ""))[-1]
    return name if name and name not in ("-", ".", "..", "null", "$") and not name.startswith("-") else None


def _keys(token: str, assigns: dict) -> set:
    """The last parts a file named in a command can have: as written, and with the file's variables put in
    (up to 4 levels and 32 names), so `"$d/x.sh"`, `$f` and `$g` after `g=$f` all reach x.sh."""
    names, todo = [token], [token]
    for _ in range(4):
        new = []
        for t in todo:
            subs = list(assigns.get(t.strip("'\""), ()))  # a Python variable: `exec(open(p).read())`
            for m in _VAR.finditer(t):
                subs += [t[:m.start()] + v.strip("'\"") + t[m.end():] for v in assigns.get(m.group(1), ())]
            for n in subs:
                if n not in names and len(names) < 32:
                    names.append(n)
                    new.append(n)
        todo = new
    return {k for k in map(_file_key, names) if k}


class _Late(Exception):
    pass


def _each(pattern: re.Pattern[str], text: str):
    """pattern.finditer(text), one chunk at a time with the time budget checked between them (raises _Late).
    Each search sees _AHEAD past its chunk, far more than one match spans, so the matches are the same."""
    pos = 0
    while pos <= len(text):
        if pos and out_of_time():
            raise _Late
        m = pattern.search(text, pos, min(len(text), pos + _CHUNK + _AHEAD))
        if m and m.start() < pos + _CHUNK:
            yield m
            pos = max(m.end(), m.start() + 1)
        else:
            pos += _CHUNK


# A word every pattern of _SAVES needs: a file without any saves nothing, so its search is skipped.
_MAY_SAVE = re.compile(r"curl|wget|base64|xxd|iwr|irm|Invoke-|Start-BitsTransfer|DownloadFile|WriteAllBytes|urlretrieve",
                       re.I | re.A)


def _assigns(text: str) -> dict:
    """The file's variables: {name: up to 8 values}. Raises _Late."""
    assigns: dict = {}
    for pattern in _ASSIGNS:
        for m in _each(pattern, text):
            values = assigns.setdefault(m.group(1), [])
            if len(values) < 8:
                values.append(m.group(2))
    return assigns


def _saves(text: str) -> tuple[dict, dict | None]:
    """In one file: ({file: where its first save ends}, the file's variables or None). Raises _Late."""
    if not _MAY_SAVE.search(text):
        return {}, None
    assigns = _assigns(text)
    saved: dict = {}
    for pattern in _SAVES:
        for m in _each(pattern, text):
            for key in _keys(m.group(1), assigns):
                if key not in saved or m.end() < saved[key]:
                    saved[key] = m.end()
    return saved, assigns


def _runs(text: str, assigns: dict | None) -> list:
    """In one file: [(where a run starts, its files)]. Raises _Late."""
    assigns = _assigns(text) if assigns is None else assigns
    cache: dict = {}  # a name written many times is expanded once
    runs = []
    for pattern in _RUNS_FILE:
        for m in _each(pattern, text):
            if m.group(1) not in cache:
                cache[m.group(1)] = _keys(m.group(1), assigns)
            runs.append((m.start(1), cache[m.group(1)]))
    return runs


def _file_like(key: str) -> bool:
    """A file name such as i.sh, which can be matched across files; not a variable, whose name is local."""
    return "." in key and "$" not in key


def _first_run(steps: list) -> str | None:
    """'file:line' of the first run of a file saved from a download or a decoding: earlier in the same file,
    or in another file of the skill. steps holds (shown, text, saved, runs) for each file, in read order."""
    where: dict = {}
    for i, (_, _, saved, _) in enumerate(steps):
        for key in saved:
            if _file_like(key):
                where.setdefault(key, set()).add(i)
    for i, (shown, text, saved, runs) in enumerate(steps):
        first = None
        for start, keys in runs:
            if any((k in saved and saved[k] <= start) or where.get(k, set()) - {i} for k in keys):
                first = start if first is None else min(first, start)
        if first is not None:
            return f"{shown}:{text.count(chr(10), 0, first) + 1}"
    return None


def _saved_then_run(text: str) -> tuple[int | None, bool]:
    """For one text: (where the first run starts of a file saved earlier in it, False when time ran out)."""
    try:
        saved, assigns = _saves(text)
        runs = _runs(text, assigns) if saved else []
    except _Late:
        return None, False
    hits = [start for start, keys in runs if any(k in saved and saved[k] <= start for k in keys)]
    return (min(hits) if hits else None), True


# The host of a URL: after any user@ part, a name with a dot or an IPv4 address.
_DOMAIN = re.compile(r"https?://(?:[^/ \t\r\n\f\v@?#]{0,200}@)?([A-Za-z0-9.-]+\.[A-Za-z]{2,}|\d{1,3}(?:\.\d{1,3}){3})", re.I | re.A)
# The skill's own name in the frontmatter is not something it does: blanked before the checks run, but only a
# plain name inside a frontmatter that is closed (otherwise Claude Code reads the line as part of the body).
_NAME_OPEN = re.compile("---" + _OPENER + "\n")
_NAME_LINE = re.compile(r"name[ \t]*:[ \t]*[\"']?[A-Za-z0-9][A-Za-z0-9._ -]{0,80}[\"']?[ \t]*")


def _blank_name(text: str) -> str:
    """Blanks the first plain name line of a frontmatter that is closed (a line starting with ---), in one pass."""
    m = _NAME_OPEN.match(text)
    if not m:
        return text
    pos, found = m.end(), None
    while True:
        end = text.find("\n", pos)
        if end < 0:
            return text
        line = text[pos:end]
        if line.startswith("---"):
            return text if found is None else text[:found[0]] + " " * (found[1] - found[0]) + text[found[1]:]
        bare = line[:-1] if line.endswith("\r") else line
        if found is None and _NAME_LINE.fullmatch(bare):
            found = (pos, pos + len(bare))
        pos = end + 1


_INLINE_ENTRY: dict = {}  # the manifest entry of each command written inside it
_INLINE: dict = {}  # commands written inside plugin.json ("content"), under a path that stands for them


_FM_NAMES: dict = {}


def _fm_name(path: pathlib.Path) -> str | None:
    if path not in _FM_NAMES:
        _FM_NAMES[path] = _name_in(_INLINE[path]) if path in _INLINE else _frontmatter_name(path)
    return _FM_NAMES[path]


UNREAD = "unknown (written in a way the guard does not read for sure: check the file)"


def _cut(text: str, limit: int) -> str:
    """_show(), saying how much was left out: a long value must not hide its tail."""
    shown = _show(text, limit)
    return shown if len(text) <= limit else f"{shown} (+{len(text) - limit + 1:,} characters not shown)"


def _tools_shown(value: str) -> str:
    """allowed-tools for the prompt. Claude Code splits it on commas and spaces outside parentheses, and one
    item that is just "*" makes it every tool."""
    items, depth, current = [], 0, ""
    for ch in value:
        if ch == "(":
            depth += 1
        elif ch == ")" and depth:
            depth -= 1
        if not depth and (ch == "," or ch.isspace()):
            items.append(current)
            current = ""
        else:
            current += ch
    items.append(current)
    if value != UNREAD and "*" in items:
        return f"* (every tool; the file says: {_cut(value, 200)})"
    return _cut(value, 300)


def _frontmatter(skill_md: pathlib.Path) -> dict[str, str]:
    """description and allowed-tools as Claude Code reads them, or UNREAD when the frontmatter is not plain
    enough to be sure; a key that is not there is left out."""
    try:
        head = _INLINE[skill_md][:65536] if skill_md in _INLINE else \
            decode_kept(skill_md.open("rb").read(65536)) if skill_md.is_file() else ""
    except OSError:
        return {"description": UNREAD, "allowed-tools": UNREAD}  # there, but it could not be read
    fields = fm_fields(head)
    out = {}
    for key in ("description", "allowed-tools", "when_to_use"):
        value = fields.get(key, "") if fields is not None else UNREAD
        if isinstance(value, list):  # Claude Code keeps the text items; nulls and empty ones add nothing
            items = [v for v in value if v]
            value = ", ".join(items[:50]) + (f" (+{len(items) - 50} more)" if len(items) > 50 else "")
        if value is None:
            value = UNREAD
        if value:
            out[key] = value
    return out


def _source(target: pathlib.Path) -> str:
    real = target.resolve()
    cache = (CLAUDE / "plugins" / "cache").resolve()
    try:
        parts = real.relative_to(cache).parts  # <marketplace>/<plugin>/<version>/skills/<skill>
        return f"plugin {_show(parts[1], 40)}@{_show(parts[0], 40)} {_show(parts[2], 30)}"
    except (ValueError, IndexError):
        pass
    try:
        market = real.relative_to((CLAUDE / "plugins" / "marketplaces").resolve()).parts[0]
        return f"a copy in the marketplace {_show(market, 40)} ({_show(target.name, 40)})"
    except (ValueError, IndexError, OSError):
        pass
    if target in skills_dir_plugins():  # a plugin Claude Code loads from a skills folder
        name = str(_manifest(target).get("name") or target.name)
        if target.parent == CLAUDE / "skills":
            return f"plugin {_show(name, 40)}@skills-dir (your skills)"
        home, where = str(pathlib.Path.home()), str(target.parent)
        where = "~" + where[len(home):] if where.startswith(home + os.sep) else where
        return f"plugin {_show(name, 40)}@skills-dir (project skills in {_show(where, 60)})"
    project = os.environ.get("CLAUDE_PROJECT_DIR")
    if project and _under(real, pathlib.Path(project).resolve()):
        where = "this project's " + str(real.relative_to(pathlib.Path(project).resolve()).as_posix())
        return _show(where, 70)
    chain = _project_chain()
    main = main_checkout(chain[-1]) if chain else None
    if main is not None and _under(real, main.resolve()) and not _under(real, CLAUDE.resolve()):
        return _show("the main checkout's " + str(real.relative_to(main.resolve()).as_posix()), 70)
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


def _is_file(path: pathlib.Path) -> bool:
    try:
        return path.is_file()
    except (OSError, ValueError):  # a name too long for the file system, or with a NUL in it
        return False


MAX_COMMANDS = 10_000
MAX_LOADED_BYTES = 1_048_576  # Claude Code skips a command or skill file larger than this
_INVISIBLE = re.compile("[\u200c-\u200f\u202a-\u202e\u206a-\u206f\ufeff]")  # the class Claude Code strips


def _skipped_dir(name: str) -> bool:
    """Claude Code skips a .mcpb-cache folder, also with invisible characters, another case or trailing dots."""
    return _INVISIBLE.sub("", name).lower().rstrip(". ") == ".mcpb-cache"


def _is_dir(path: pathlib.Path) -> bool:
    """is_dir() that says no, as Claude Code does, for a path too long or not allowed (Python before 3.13 raises)."""
    try:
        return path.is_dir()
    except (OSError, ValueError):
        return False


def _loadable(path: pathlib.Path, follow: bool) -> bool:
    """A file Claude Code loads: regular and at most 1 MiB. Command files that are symlinks are skipped, as
    Claude Code checks the directory entry; a skill's SKILL.md is opened, so its link is followed."""
    try:
        st = path.stat() if follow else path.lstat()
    except (OSError, ValueError):
        return False
    return stat.S_ISREG(st.st_mode) and st.st_size <= MAX_LOADED_BYTES


class _Item(tuple):
    """A command or skill Claude Code loads from a plugin: its file (or the stand-in path of a command written
    inside plugin.json), the name Claude Code gives it after the plugin prefix (ANY_NAME when the guard cannot
    tell), and the sub-namespace a frontmatter name is put under."""
    path = property(lambda self: self[0])
    name = property(lambda self: self[1])
    ns = property(lambda self: self[2])


_ITEMS: dict = {}
_SKILL_MD = re.compile(r"skill\.md", re.I | re.A)  # Claude Code's /^skill\.md$/i: ASCII letters only


def _regular(path: pathlib.Path) -> bool:
    """A file entry that is not a symlink (Claude Code checks the folder entry), whatever its size."""
    try:
        return stat.S_ISREG(path.lstat().st_mode)
    except (OSError, ValueError):
        return False


def _icu_case(path: pathlib.Path) -> list:
    """Claude Code sorts with localeCompare: names that differ only in case put lowercase first."""
    return [c.isupper() for c in path.name]


def _parts(rel: pathlib.Path) -> tuple:
    """A relative path split the way Claude Code splits a command's path: folders on "/", "\\" and ":", the
    file's own name on ":" only."""
    *folders, last = rel.parts or ("",)
    return tuple(p for part in folders for p in re.split(r"[\\\\:]", part)) + tuple(last.split(":"))


def _command_items(base: pathlib.Path, budget: list) -> list:
    """Commands in a folder, walked the way Claude Code walks commands/: .md files in any case of the suffix,
    not symlinks, at most 1 MiB; a folder with a SKILL.md is that one command (named by the folder) and nothing
    below it; .mcpb-cache folders are skipped. Names are the path from `base` joined by ":", with only a literal
    ".md" taken off. Symlinked folders are walked too, under each name; a link back to a folder above ends there."""
    found, unreadable = [], []
    for root, dirs, files in os.walk(base, onerror=unreadable.append, followlinks=True):
        budget[0] -= 1  # folders count too: one with a SKILL.md, or an empty one, has no file to count
        if budget[0] <= 0 or out_of_time():
            budget[1] = True
            return found
        here = pathlib.Path(root)
        real = os.path.realpath(root)
        if here != base and any(os.path.realpath(a) == real for a in here.parents if a == base or base in a.parents):
            dirs[:] = []  # a symlink loop
            continue
        # a symlinked folder that holds the commands folder or the home folder ("..", "~", "/") is not walked
        dirs[:] = sorted(d for d in dirs if not _skipped_dir(d)
                         and (not os.path.islink(os.path.join(root, d)) or follows_out(here / d, base)))
        variants = [here / f for f in files if _SKILL_MD.fullmatch(f) and _regular(here / f)]
        if variants:
            dirs[:] = []  # Claude Code stops walking at a SKILL.md, whatever its size
            loadable = sorted((v for v in variants if _loadable(v, follow=False)), key=_icu_case)
            if loadable:  # then the folder is one command; with SKILL.md in several cases, each is shown
                rel = _parts(here.relative_to(base) / "SKILL.md")[:-1]  # every part is a folder
                found += [_Item((v, ":".join(rel) or base.name, tuple(rel[:-1]))) for v in loadable]
                continue
        skill_md = None
        for f in sorted(files):
            budget[0] -= 1
            if budget[0] <= 0 or out_of_time():
                budget[1] = True
                return found
            path = here / f
            if f.lower().endswith(".md") and _loadable(path, follow=False) and path != skill_md:
                rel = _parts(path.relative_to(base))
                last = rel[-1][:-3] if rel[-1].endswith(".md") else rel[-1]
                found.append(_Item((path, ":".join(rel[:-1] + (last,)), tuple(rel[:-1]))))
    if any(not isinstance(e, (FileNotFoundError, NotADirectoryError)) for e in unreadable):
        budget[1] = True
    return found


def _skill_items(base: pathlib.Path, budget: list, default: bool, plugin: str = "") -> list:
    """Skills in a skills folder: a SKILL.md right in it makes it one skill (named by its frontmatter name
    without the plugin prefix, or by the folder for a declared one, or "skills"); else each subfolder (a
    symlinked one too) with a SKILL.md, named by the folder, cleaned the way Claude Code cleans names.
    A symlinked SKILL.md may be refused, so the subfolders are listed too."""
    top, found = base / "SKILL.md", []
    if _loadable(top, follow=True):
        own = _frontmatter_name(top)
        if own and own != ANY_NAME and plugin and own.startswith(plugin + ":"):
            own = own[len(plugin) + 1:]  # Claude Code takes off the plugin's own prefix and cleans the rest
        name = ANY_NAME if own == ANY_NAME else _sanitized(own or ("skills" if default else base.name))
        found.append(_Item((top, name, ())))
        if not top.is_symlink():
            return found
        # Claude Code refuses a link that leaves the plugin or goes through .mcpb-cache, then loads the subfolders
    try:
        entries = sorted(itertools.islice(base.iterdir(), max(budget[0], 0) + 1)) if base.is_dir() else []
    except OSError:
        budget[1] = True
        return found
    for d in entries:
        budget[0] -= 1
        if budget[0] <= 0 or out_of_time():
            budget[1] = True
            break
        try:
            folder = not _skipped_dir(d.name) and d.is_dir()
        except OSError:
            budget[1] = True
            continue
        if folder and _loadable(d / "SKILL.md", follow=True):
            found.append(_Item((d / "SKILL.md", _sanitized(d.name), ())))
    return found


def _declared(target: pathlib.Path, key: str) -> list:
    """plugin.json's value for "commands" or "skills", then the marketplace entry's, which Claude Code adds."""
    return [d.get(key) for d in (_manifest(target), _market_entry(target)) if d.get(key) is not None]


def _items(target: pathlib.Path) -> tuple[list, bool]:
    """Every command and skill Claude Code loads from a plugin, in its order (commands, then skills), and
    whether the list stopped early. plugin.json "commands" replaces commands/, "skills" adds folders to
    skills/; both are read in each form Claude Code takes. commands/ is still listed when replaced: more
    files in the prompt only means more to read."""
    if target in _ITEMS:
        return _ITEMS[target]
    budget = [MAX_COMMANDS, False]
    declared, inline = [], []
    sources = _declared(target, "commands")
    entries = [v for c in sources for v in ([c] if isinstance(c, str) else c if isinstance(c, list) else [])]
    for v in dict.fromkeys(v for v in entries if isinstance(v, str)):  # each path once
        if out_of_time():
            budget[1] = True
            break
        if isinstance(v, str):
            path = pathlib.Path(os.path.normpath(target / v))
            if not _lexically_in(path, target):
                continue
            if _is_dir(path):
                declared += _command_items(path, budget)
            elif path.name.endswith(".md") and _loadable(path, follow=True):
                declared.append(_Item((path, path.name[:-3], ())))
    for commands in (c for c in sources if isinstance(c, dict)):
        if len(commands) > MAX_COMMANDS:
            budget[1] = True
        for key, entry in list(commands.items())[:MAX_COMMANDS]:
            if out_of_time():
                budget[1] = True
                break
            if not isinstance(entry, dict):
                continue
            source, content = entry.get("source"), entry.get("content")
            if isinstance(source, str):
                path = pathlib.Path(os.path.normpath(target / source))
                if not _lexically_in(path, target):
                    continue
                if _is_dir(path):  # the guard does not know how these are named: any name
                    declared += [_Item((i.path, ANY_NAME, i.ns)) for i in _command_items(path, budget)]
                elif _loadable(path, follow=True) and source.endswith("/"):  # Claude Code then names it by its file
                    declared.append(_Item((path, path.name[:-3] if path.name.endswith(".md") else path.name, ())))
                elif _loadable(path, follow=True) and source.endswith(".md"):  # Claude Code loads no other file
                    declared.append(_Item((path, str(key), tuple(str(key).split(":")[:-1]))))
            elif isinstance(content, str):
                where = "plugin.json" if commands is _manifest(target).get("commands") else "marketplace.json"
                stand_in = target / ".claude-plugin" / f"{where} (command {len(inline) + 1}: {_show(str(key), 60)})"
                _INLINE[stand_in] = content[1:] if content.startswith("\ufeff") else content  # as Claude Code
                _INLINE_ENTRY[stand_in] = entry
                inline.append(_Item((stand_in, str(key), tuple(str(key).split(":")[:-1]))))
    default_commands = _command_items(target / "commands", budget) if _is_dir(target / "commands") else []
    plugin = str(_manifest(target).get("name") or target.parent.name)
    skills = _skill_items(target / "skills", budget, default=True, plugin=plugin)
    paths = [v for e in _declared(target, "skills") for v in ([e] if isinstance(e, str) else e if isinstance(e, list) else [])]
    for v in dict.fromkeys(v for v in paths if isinstance(v, str)):
        if out_of_time():
            budget[1] = True
            break
        if isinstance(v, str):
            path = pathlib.Path(os.path.normpath(target / v))
            if _lexically_in(path, target) and path != target / "skills" and _is_dir(path):
                skills += _skill_items(path, budget, default=False, plugin=plugin)
    own = _manifest(target).get("skills")  # Claude Code looks only at plugin.json here, as JavaScript truth
    if not _is_dir(target / "skills") and own in (None, "", 0, False) and _loadable(target / "SKILL.md", follow=True):
        skills += _skill_items(target, budget, default=False, plugin=plugin)  # a SKILL.md at the plugin root
    items = list(dict.fromkeys(declared + inline + default_commands + skills))
    _ITEMS[target] = (items, budget[1])
    return _ITEMS[target]


def _name_matches(target: pathlib.Path, name: str) -> list[pathlib.Path]:
    """Files of a plugin whose frontmatter name gives them `name`, in the order Claude Code lists them as far as
    the guard can tell: when there is more than one, Claude Code sorts them in a way the guard does not repeat."""
    if target.is_file() or not _is_plugin(target):
        return []
    plugin, _, skill = name.lstrip("/").rpartition(":")
    out = []
    for item in _items(target)[0]:
        if out_of_time():
            break
        own = _fm_name(item.path)
        if own is None or own == ANY_NAME:
            continue
        if plugin:  # Claude Code puts the file's own prefix before its frontmatter name, unless it is there
            prefix = ":".join((plugin.split(":")[0],) + item.ns) + ":"
            if (own if own.startswith(prefix) else prefix + own) == name.lstrip("/"):
                out.append(item.path)
        elif skill in (own, own.rpartition(":")[2]):
            out.append(item.path)
    return out


_MAYBE: set = set()  # files whose name the guard cannot tell: shown, but never the one described


def _candidates(target: pathlib.Path, name: str) -> list[pathlib.Path]:
    """Every file of a plugin that may answer to `name`, the likeliest first: the file of that exact name
    (Claude Code looks it up first), then frontmatter names, then, for a short name, files of that name, and
    last the files whose name the guard cannot tell."""
    if target.is_file() or not _is_plugin(target):
        return []
    plugin, _, skill = name.lstrip("/").rpartition(":")
    items, cut = _items(target)
    out = []
    if plugin:
        rest = name.lstrip("/")[len(plugin.split(":")[0]) + 1:]
        out += [i.path for i in items if i.name == rest]
        if cut:  # the list stopped early: look for the file of that exact name on disk
            parts = rest.split(":")
            for f in [target / "commands" / pathlib.Path(*parts[:-1], f"{parts[-1]}.md"),
                      target / "commands" / pathlib.Path(*parts) / "SKILL.md", target / "skills" / rest / "SKILL.md"]:
                if _lexically_in(f, target) and _loadable(f, follow=f.relative_to(target).parts[0] == "skills"):
                    out.append(f)
            for commands in reversed(_declared(target, "commands")):  # and for the manifest key of that name
                entry = commands.get(rest) if isinstance(commands, dict) else None
                source = entry.get("source") if isinstance(entry, dict) else None
                if isinstance(source, str):
                    f = pathlib.Path(os.path.normpath(target / source))
                    if _lexically_in(f, target) and _loadable(f, follow=True):
                        out.append(f)
                elif isinstance(entry, dict) and isinstance(entry.get("content"), str):
                    f = target / ".claude-plugin" / f"manifest (command {_show(rest, 60)})"
                    _INLINE[f] = entry["content"][1:] if entry["content"].startswith("\ufeff") else entry["content"]
                    out.append(f)
    out += _name_matches(target, name)
    if not plugin:
        own_name = [i.path for i in items if i.name == skill]
        out += [f for f in own_name if _fm_name(f) in (None, skill)]
        out += own_name
        # files named so under a sub-namespace: whether a short name reaches them is not sure, so shown too
        out += [i.path for i in items if i.name != ANY_NAME and i.name.rpartition(":")[2] == skill]
    unknown = []
    for i in items:
        if out_of_time():
            break  # the prompt then says not every file was checked
        if i.name == ANY_NAME or _fm_name(i.path) == ANY_NAME:
            unknown.append(i.path)
    out = list(dict.fromkeys(out))
    _MAYBE.update(f for f in unknown if f not in out)
    return out + [f for f in unknown if f not in out]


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
    """Other files in the plugins that answer, or may answer, to the same name: the prompt names them, because
    which one Claude Code loads depends on details the guard cannot be sure of. Paths are relative to the
    plugin root. The bool is True when not every file could be checked (the cap, or the time budget)."""
    skill = name.lstrip("/").rpartition(":")[2]
    several = sum(1 for t in targets if _is_plugin(t)) > 1
    out, cut = [], False
    for t in targets:
        if not _is_plugin(t):
            continue
        items, walk_cut = _items(t)
        cut = cut or walk_cut or len(items) > 2000
        for item in items[:2000]:
            if out_of_time():
                return out, True
            if item.path == described or item.path in skip:
                continue
            own = _fm_name(item.path)
            by_name = own is not None and own != ANY_NAME and skill in (own, own.rpartition(":")[2])
            by_folder = item.name != ANY_NAME and item.name.rpartition(":")[2] == skill
            unknown = own == ANY_NAME or item.name == ANY_NAME
            if by_name or by_folder or unknown:
                shown = (f"{_source(t)}: " if several else "") + _show(rel_name(item.path, t), 80)
                out.append(shown + (" (name not readable)" if unknown and not by_folder else ""))
    return out, cut


def _manifest_tools(targets: list[pathlib.Path], name: str) -> str:
    """allowed-tools a plugin's manifest sets for a command, which Claude Code applies over the file's own:
    found by the manifest key, or by the frontmatter name of the file the entry points to (one it cannot read
    counts). TOO_MANY when the entries with tools could not all be checked (500, or the time budget)."""
    skill = name.lstrip("/").rpartition(":")[2]
    key = name.lstrip("/").partition(":")[2] or skill  # a key may hold ":" itself

    def tools_of(entry) -> str:
        tools = entry.get("allowedTools", entry.get("allowed-tools")) if isinstance(entry, dict) else None
        if not tools:
            return ""
        return ", ".join(map(str, tools)) if isinstance(tools, list) else str(tools)

    plugin_commands = []
    for t in targets:
        for commands in reversed(_declared(t, "commands") if _is_plugin(t) else []):  # the entry wins
            if isinstance(commands, dict):
                entry = commands.get(key)
                if tools_of(entry) and not str(entry.get("source", "")).endswith("/"):
                    return _cut(tools_of(entry), 300)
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
    maybe = [_cut(m, 300) for m in maybe if m != exact]  # compared in full, shortened only to show
    exact = _cut(exact, 300) if exact else ""
    if not maybe:
        return exact
    unread = " or ".join(maybe[:3]) + (f" (+{len(maybe) - 3} more)" if len(maybe) > 3 else "") \
        + " (for a command whose name could not be read)"
    return f"{exact}, or {unread}" if exact else unread


_ENTRY_FIELDS: dict = {}


def _entry_field(target: pathlib.Path, field: str) -> dict:
    """{file: value} of "allowed-tools" or "description" that plugin.json or the marketplace entry sets for the
    file one of its commands points to (the marketplace entry, read last, wins). A source ending in "/" gets
    none: Claude Code does not match it to its file."""
    if (target, field) not in _ENTRY_FIELDS:
        out = {}

        def value(entry):
            v = entry.get("allowedTools", entry.get("allowed-tools")) if field == "allowed-tools" else entry.get("description")
            if not v:
                return ""
            return ", ".join(map(str, v)) if isinstance(v, list) else str(v)
        for commands in (_declared(target, "commands") if _is_plugin(target) else []):
            for entry in (list(commands.values())[:MAX_COMMANDS] if isinstance(commands, dict) else []):
                source = entry.get("source") if isinstance(entry, dict) else None
                if isinstance(source, str) and not source.endswith("/") and value(entry):
                    out[pathlib.Path(os.path.normpath(target / source))] = value(entry)
        for stand_in, entry in _INLINE_ENTRY.items():
            if _under(stand_in, target) and value(entry):
                out[stand_in] = value(entry)
        _ENTRY_FIELDS[(target, field)] = out
    return _ENTRY_FIELDS[(target, field)]


def _entry_tools(target: pathlib.Path) -> dict:
    return _entry_field(target, "allowed-tools")


def _under(path: pathlib.Path, root: pathlib.Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


_CHUNK, _AHEAD = 1 << 16, 1 << 13  # a match starts in its chunk and may run on past it


def _find_signals(text: str, shown: str, signals: dict, plain: str | None = None) -> bool:
    """The first match of each signal not found yet, as 'file:line'. The text is searched one chunk at a time,
    with the time budget checked between chunks, so one dense file cannot keep the hook past its timeout.
    Each chunk sees the whole text before it and _AHEAD after it, so the matches are those of one search.
    False when time ran out before the end. "hides content" searches `plain`, the text before look-alike letters
    became Latin, which has the same length."""
    found: dict = {}
    done = True
    for start in range(0, len(text) or 1, _CHUNK):
        if start and out_of_time():
            done = False
            break
        stop = min(len(text), start + _CHUNK + _AHEAD)
        for label, pattern in SIGNALS:
            if label in signals or label in found:
                continue
            source = plain if label == HIDES and plain is not None else text
            m = pattern.search(source, start, stop)
            if m and m.start() < start + _CHUNK:
                found[label] = f"{shown}:{source.count(chr(10), 0, m.start(1) if pattern.groups else m.start()) + 1}"
    for label, _ in SIGNALS:  # in the order of SIGNALS, as one search per signal would add them
        if label in found:
            signals[label] = found[label]
    return done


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
    away = tuple(rel + "/" for path, kind, rel in entries if kind == "leaves" and follows_out(path, target))
    # SKILL.md first, so it is always read; files reached through a link out of the skill last, so they cannot
    # use up the text-file, byte or time limits before the skill's own files are checked
    entries.sort(key=lambda e: (e[2] != "SKILL.md", e[2].startswith(away) if away else False, e[2]))
    scripts, signals, domains, notes, only_hashed, links_read = [], {}, [], [], [], []
    steps: list = []  # what each file saves and runs, for the two-step check
    seen_domains: set = set()
    files = scanned = scanned_bytes = hashed = 0
    complete, scan_full = True, False
    for _, kind, _ in entries:  # noted first: the time can run out before the loop reaches these entries
        if kind in ("truncated", "late"):  # the walk stopped there; what came before is still hashed
            notes.append("files after the first 10,000 entries" if kind == "truncated" else "files after the time ran out")
            complete = False
    for path, kind, rel in entries:
        shown = _show(rel, 40)
        if kind in ("truncated", "late"):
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
            if not path.is_file():
                if follows_out(path, target):
                    continue  # a folder: its files come next in the walk, as part of the skill
                notes.append(f"{shown} (symlink out of the skill, not read)")  # holds the skill or home, or nothing
                complete = False
                continue
            links_read.append(shown)
            kind = "file" if path.suffix.lower() in TEXT_SUFFIXES else "other"
        first = rel == "SKILL.md"  # read even when listing a huge folder used up the time, so the review says something
        if out_of_time() and not first:
            notes.append(f"files after the first {files}: the check ran out of time")
            complete = False
            break
        head, h, h_size = b"", hashlib.sha256(), 0
        try:
            with path.open("rb") as fh:
                while True:
                    chunk = fh.read(1 << 20)
                    if not chunk:
                        break
                    if len(head) < MAX_FILE_BYTES:
                        head += chunk[: MAX_FILE_BYTES - len(head)]
                    h.update(chunk)
                    h_size += len(chunk)
                    hashed += len(chunk)
                    if hashed > MAX_HASH_BYTES or out_of_time() and not first:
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
        # On Windows every file passes X_OK: there a script is known by its suffix or a #! line only.
        runnable = path.suffix.lower() in RUNNABLE_SUFFIXES if WINDOWS else os.access(path, os.X_OK)
        if path.suffix.lower() in SCRIPT_SUFFIXES or head.startswith(b"#!") or runnable:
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
        if len(head) == MAX_FILE_BYTES and h_size > MAX_FILE_BYTES:
            notes.append(f"{shown} (only its first 1 MB checked)")
            complete = False  # the rest was hashed but not checked: ask about this version each time
        text = normalize(decode(head))
        if rel == "SKILL.md" and target.is_dir():
            text = _blank_name(text)
        latin = as_latin(text)
        try:
            if not _find_signals(latin, shown, signals, text):
                raise _Late
            steps.append([shown, latin, *_saves(latin)])
        except _Late:
            notes.append(f"{shown} and the files after it (the check ran out of time)")
            complete = False
            break
        for d in _DOMAIN.findall(text):
            d = d.lower()
            if d not in seen_domains:
                seen_domains.add(d)
                domains.append(d)
    if RUNS_CODE not in signals and any(step[2] for step in steps):  # saved, then run here or in another file
        try:
            for step in steps:  # only when something was saved: most skills save nothing
                step[3] = _runs(step[1], step[3])
            first = _first_run(steps)
            if first:
                signals[RUNS_CODE] = first
        except _Late:
            notes.append("the files that run what the skill downloads (the check ran out of time)")
            complete = False
    if only_hashed:
        notes.append(f"{len(only_hashed)} file(s) not text, only hashed: {_list(only_hashed, 3)}")
    entry = _market_entry(target) if not target.is_file() and _is_plugin(target) else {}
    if entry:  # it can add commands and set their tools from outside the plugin folder, so a change asks again
        _record(digest, "market", "marketplace.json",
                hashlib.sha256(json.dumps(entry, sort_keys=True, ensure_ascii=True).encode()).digest())
    return {"sha": digest.hexdigest(), "parts": [digest.hexdigest()], "files": files, "scripts": scripts, "signals": signals, "domains": domains,
            "notes": notes, "complete": complete, "links_read": links_read}


def _must_read(targets) -> None:
    """The skill and command files of each plugin are read even where the walk would only hash them."""
    for t in targets:
        if not t.is_file() and _is_plugin(t):
            MUST_READ.update(i.path for i in _items(t)[0])


def inspect(targets) -> dict:
    """Read the skill's files once: SHA-256 of every file, scripts, signals, domains and what was not read.
    `complete` is False when something could not be read in full: that version is then never recorded."""
    if isinstance(targets, pathlib.Path):
        targets = [targets]
    _must_read(targets)
    infos = [_inspect_one(t) for t in targets]
    if len(infos) == 1:
        return infos[0]
    out = {"sha": hashlib.sha256(("multi\0" + "\0".join(i["sha"] for i in infos)).encode()).hexdigest(),
           "files": sum(i["files"] for i in infos), "scripts": [], "signals": {}, "domains": [], "notes": [],
           "complete": all(i["complete"] for i in infos), "links_read": [],
           "parts": [i["sha"] for i in infos if i["complete"]]}
    for i in infos:
        out["scripts"] += [s for s in i["scripts"] if s not in out["scripts"]]
        known = set(out["domains"])
        out["domains"] += [d for d in i["domains"] if not (d in known or known.add(d))]
        out["notes"] += i["notes"]
        out["links_read"] += i.get("links_read", [])
        for k, v in i["signals"].items():
            out["signals"].setdefault(k, v)
    return out


def _load(path: pathlib.Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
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
        try:
            if _under(real, pathlib.Path(p).resolve()):
                return True
        except (OSError, ValueError, RuntimeError):  # a NUL, a loop: that entry is skipped
            continue
    return False


def _list(items: list[str], limit: int) -> str:
    return ", ".join(items[:limit]) + (f" (+{len(items) - limit} more)" if len(items) > limit else "")


_LINE = re.compile(r":\d+ \"")
MAX_PENDING = 50
# Calls waiting for an answer. A skill name never has a "/", so no skill can use this key.
PENDING = "skill-guard/pending"


def _tools_now(targets: list[pathlib.Path], name: str) -> str:
    """The allowed-tools Claude Code applies to this name: the manifest's over the file's own."""
    override = _manifest_tools(targets, name)
    if override == TOO_MANY:
        return "unknown"
    if override:
        return override
    described = next((d for d in (_described_by(t, name) for t in targets) if d), None)
    if not described:
        return "unknown"
    return _cut(str(_frontmatter(described).get("allowed-tools") or "not set"), 300)


def facts(info: dict, hits: list[str], tools: str) -> dict:
    """What the approved version could do, kept to show what a later version adds or drops."""
    return {"scripts": info["scripts"], "signals": info["signals"], "domains": info["domains"],
            "hides": sorted({_LINE.sub(' "', h, count=1) for h in hits}),  # file "phrase", without the line
            "tools": tools}


def diff(old: dict, new: dict, limit: int = 8) -> list[str]:
    lines = []
    for key, label in (("scripts", "script"), ("domains", "domain"), ("hides", "hides")):
        a, b = list(old.get(key) or []), list(new.get(key) or [])
        lines += [f"+ {label}: {x}" for x in b if x not in a] + [f"- {label}: {x}" for x in a if x not in b]
    a, b = old.get("signals") or {}, new.get("signals") or {}
    lines += [f"+ can: {k} ({v})" for k, v in b.items() if k not in a] + [f"- can: {k}" for k in a if k not in b]
    if "tools" in old and old.get("tools") != new.get("tools"):  # versions before 1.7.2 did not keep them
        lines.insert(0, f"allowed-tools: {_cut(str(old['tools']), 100)} -> {_cut(str(new.get('tools')), 100)}")
    if not lines:
        if "tools" not in old:
            return ["no new scripts, domains, risky actions or hidden instructions; that version's allowed-tools "
                    "were not kept, so check them below"]
        return ["no new scripts, domains, risky actions, hidden instructions or allowed-tools: only the text changed"]
    return lines[:limit] + ([f"(+{len(lines) - limit} more)"] if len(lines) > limit else [])


def summary(name: str, targets: list[pathlib.Path], info: dict, before: dict | None, typed: bool = False) -> str:
    described = next((d for d in (_described_by(t, name) for t in targets) if d), None)
    fm = _frontmatter(described) if described else {}
    # Several frontmatter names give this name: Claude Code sorts them in a way the guard does not repeat.
    # Every other file that may answer is shown with what it says and allows: which one Claude Code loads
    # depends on rules the guard cannot all repeat, so none of them is left out of sight.
    places = [t if t.is_file() else t / "SKILL.md" for t in targets if not _is_plugin(t)]
    rivals = [x for x in places if x != described and x.is_file()] + \
        [x for t in targets for x in _candidates(t, name) if x != described]
    lines = [f"Skill guard: review '{_show(name)}' before Claude loads it."]
    hits = [h for t in targets for h in scan(t)[0]]
    old_sha = str(before.get("sha", "?")) if before else ""
    if before:
        lines.append(f"Changed since you allowed it on {_show(str(before.get('date', '?')), 20)} "
                     f"({_show(old_sha[:12], 12)} -> {info['sha'][:12]}):")
        if len(old_sha) != 64:
            lines.append("  (allowed by an older skill-guard, which kept a shorter SHA-256: asked once more)")
        if isinstance(before.get("facts"), dict):
            lines += ["  " + d for d in diff(before["facts"], facts(info, hits, _tools_now(targets, name)))]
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
    root = next((t for t in targets if described and _under(described, t)), None)
    set_desc = _entry_field(root, "description").get(described) if root is not None else None
    if set_desc:
        lines.append(f"Says (set in plugin.json or marketplace.json): {_cut(set_desc, 160)}")
    elif fm.get("description"):
        lines.append(f"Says: {_cut(fm['description'], 160)}")
    if fm.get("when_to_use"):  # Claude Code also gives the model this, to pick the skill
        lines.append(f"When to use: {_cut(fm['when_to_use'], 160)}")
    override = _manifest_tools(targets, name)
    own_tools = _tools_shown(fm["allowed-tools"]) if fm.get("allowed-tools") else ""
    if override == TOO_MANY:
        lines.append("allowed-tools: unknown (plugin.json or marketplace.json has too many commands to check)"
                     + (f"; the file itself says: {own_tools}" if own_tools else ""))
    elif override:
        lines.append(f"allowed-tools (set in plugin.json or marketplace.json): {override}"
                     + (f"; the file itself says: {own_tools}" if own_tools else ""))
    elif not described:
        lines.append("allowed-tools: unknown (the skill's own file was not found)")
    else:
        lines.append(f"allowed-tools: {own_tools}" if own_tools else "allowed-tools: not set (asks per tool as usual)")
    for r in rivals[:3]:
        rfm = _frontmatter(r)
        root = next((t for t in targets if _under(r, t)), r.parent)
        if _entry_tools(root).get(r):
            rfm["allowed-tools"] = _entry_tools(root)[r] + " (set in plugin.json or marketplace.json)"
        if _entry_field(root, "description").get(r):
            rfm["description"] = _entry_field(root, "description")[r]
        where = (f"{_source(root)}: " if len(targets) > 1 else "") + _show(rel_name(r, root), 80)
        lines.append(f"Or, if Claude Code picks {where} for this name: "
                     f"says {_cut(rfm.get('description') or 'nothing', 100)}; "
                     f"allowed-tools: {_cut(rfm['allowed-tools'], 300) if rfm.get('allowed-tools') else 'not set'}")
    if len(rivals) > 3:
        more, unread = set(), 0
        for r in rivals[3:]:
            if out_of_time():
                unread += 1
                continue
            root = next((t for t in targets if _under(r, t)), r.parent)
            more.add(_show(str(_entry_tools(root).get(r) or _frontmatter(r).get("allowed-tools") or "not set"), 60))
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
    if typed and info["complete"]:
        lines.append(f"To allow this version and run it, type the command again within {TYPED_WINDOW // 60} minutes. "
                     "It will not be asked about again.")
    elif typed:
        lines.append(f"Not all of it could be read. To run it this once, type the command again within "
                     f"{TYPED_WINDOW // 60} minutes; it will be asked about each time.")
    elif info["complete"]:
        lines.append("Allow once to load it; this version will not be asked again.")
    else:
        lines.append("Not all of it could be read, so this version will be asked about each time.")
    return "\n".join(lines)


def _lock(fh) -> None:
    """Hold the state lock until fh is closed: flock where there is one, else msvcrt (Windows), which waits up to
    about 10 s. Without a lock two hooks at once could each drop the other's approval, which only asks again."""
    try:
        import fcntl
        fcntl.flock(fh, fcntl.LOCK_EX)
        return
    except ImportError:
        pass
    except OSError:
        return
    try:
        import msvcrt
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)  # released when the file is closed
    except (ImportError, OSError):
        pass


def _update(change) -> bool:
    """Read, change and write the state under a lock. Never raises: a state that cannot be written must not
    stop the prompt."""
    tmp = None
    try:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        with open(STATE.with_suffix(".lock"), "a+b") as lock:
            _lock(lock)
            state = _load(STATE)
            change(state)
            fd, tmp = tempfile.mkstemp(dir=STATE.parent, prefix="allowed.", suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(state, indent=2, sort_keys=True, ensure_ascii=True))
            for attempt in range(20):
                try:
                    os.replace(tmp, STATE)
                    break
                except PermissionError:  # Windows: another hook is reading the state right now
                    if not WINDOWS or attempt == 19:
                        raise
                    time.sleep(0.05)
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


def _block_typed(reason: str) -> None:
    _emit({"decision": "block", "reason": reason,
           "hookSpecificOutput": {"hookEventName": "UserPromptExpansion"}})


# A /skill you typed has no prompt: it is blocked once with the summary, and typing it again in the same
# session, for the same version, within this many seconds is your yes.
TYPED_WINDOW = 600
ONCE_WINDOW = 120  # how long the load commands of a skill you ran once that way may run


def _remember(key: str, entry: dict) -> bool:
    def change(s: dict) -> None:
        now = time.time()
        pending = {k: v for k, v in _pending(s).items()  # a day is enough to answer a prompt
                   if isinstance(v, dict) and now - _at(v) < 86_400}
        pending[key] = dict(entry, at=now)
        newest = sorted(pending.items(), key=lambda kv: _at(kv[1]))[-MAX_PENDING:]
        s[PENDING] = dict(newest)
        if isinstance(s.get("_pending"), dict) and "sha" not in s["_pending"]:
            del s["_pending"]  # where skill-guard 1.6 kept them
    return _update(change)


# Where a loading skill's commands come from, when skill-guard does not review that source.
NOT_OURS = {"builtin", "bundled", "policySettings"}


def directory_added(payload: dict) -> None:
    """DirectoryAdded: /add-dir (or the SDK) added a folder to the session. Claude Code then loads its .claude
    skills and commands, so it is kept for this session, for at most 30 days."""
    directory, session = payload.get("directory"), str(payload.get("session_id") or "")
    if not isinstance(directory, str) or not os.path.isabs(directory) or not session \
            or len(directory) > 4096 or len(session) > 200:
        return

    def change(s: dict) -> None:
        now = time.time()
        kept = s.get(ADDED_KEY) if isinstance(s.get(ADDED_KEY), dict) else {}
        kept = {k: v for k, v in kept.items() if isinstance(v, dict) and now - _at(v) < 30 * 86_400}
        dirs = [d for d in (kept.get(session) or {}).get("dirs", []) if isinstance(d, str)]
        kept[session] = {"dirs": list(dict.fromkeys([*dirs, directory]))[-100:], "at": now}
        s[ADDED_KEY] = dict(sorted(kept.items(), key=lambda kv: _at(kv[1]))[-200:])  # the 200 newest sessions
    _update(change)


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
    if info["complete"] and any(covers(v) for k, v in state.items() if k not in (PENDING, ADDED_KEY)):
        return
    call = str(payload.get("tool_use_id") or "")  # "<Skill call id>:preamble-0" in Claude Code 2.1.335
    for key, pending in _pending(state).items():
        if key and (call == key or call.startswith(key + ":")) and covers(pending):
            return
    once = _pending(state).get(_typed_key(str(payload.get("session_id") or ""), name))
    if payload.get("session_id") and isinstance(once, dict) and once.get("name") == name \
            and 0 <= time.time() - _at({"at": once.get("once")}) < ONCE_WINDOW:
        return  # you typed it twice to run it this once
    _block_shell(f"skill-guard: '{_show(name)}' (sha256 {info['sha'][:12]}) has not been reviewed, so the commands "
                 f"it runs while loading are blocked. Ask Claude to use the skill, or type /{_show(name)} twice: the "
                 "summary shows what it does, and once you allow it, its commands run.")


def _typed_key(session: str, name: str) -> str:
    return f"typed:{session[:100]}:{name}"


def typed_command(payload: dict) -> None:
    """UserPromptExpansion: a skill or command you typed yourself (/name), which never reaches PreToolUse."""
    if str(payload.get("expansion_type") or "slash_command") != "slash_command":
        return  # an MCP prompt is not a skill
    if str(payload.get("command_source") or "") in NOT_OURS:
        return
    name = skill_name(payload)[0].lstrip("/")  # the plugin:skill form from either field, as the warning hook reads it
    if not name:
        return
    targets = skill_dirs(name)
    plugin = name.rpartition(":")[0].split(":")[0]
    if not targets and not (plugin and _plugin_roots(plugin)):
        return  # built-in or not on disk: nothing to review
    if targets and all(_trusted(t) for t in targets):
        return
    info = inspect(targets) if targets else None
    state = _load(STATE)
    before = state.get(name) if isinstance(state.get(name), dict) else None
    if info and info["complete"] and before and before.get("sha") == info["sha"]:
        return
    # A version read in full is pinned by its SHA-256. One that is not (files not found, or the time ran out, when
    # the SHA-256 depends on where reading stopped) can only run once, and is shown again next time.
    pinned = info["sha"] if info and info["complete"] else "*"
    if info:
        body = summary(name, targets, info, before, typed=True)
        body, tail = body.rsplit("\n", 1)
    else:
        body = (f"skill-guard could not find the files of '{_show(name)}' in the plugin '{_show(plugin)}', so it "
                "cannot show what it does.")
        tail = (f"To run it anyway, only if you trust that plugin, type the command again within "
                f"{TYPED_WINDOW // 60} minutes.")
    session = str(payload.get("session_id") or "")
    if not session:
        _block_typed(body + "\nClaude Code did not say which session this is, so typing the command again cannot "
                     "allow it. Ask Claude to use the skill instead.")
        return
    key = _typed_key(session, name)
    shown = _pending(state).get(key)
    if isinstance(shown, dict) and shown.get("name") == name and shown.get("sha") == pinned \
            and time.time() - _at(shown) < TYPED_WINDOW:
        hits = [h for t in targets for h in scan(t)[0]] if pinned != "*" else []

        def answer(s: dict) -> None:
            if pinned == "*":  # this once: the commands it runs while loading may run for a short while
                _pending(s)[key] = {"name": name, "sha": "*ran", "at": time.time(), "once": time.time()}
                return
            _pending(s).pop(key, None)
            s[name] = {"sha": info["sha"], "parts": info["parts"], "date": datetime.date.today().isoformat(),
                       "facts": facts(info, hits, _tools_now(targets, name))}
        if not _update(answer):
            _block_typed(f"skill-guard could not save your answer in {STATE}, so '{_show(name)}' was not run. "
                         "Ask Claude to use the skill instead.")
        elif pinned != "*":
            _emit({"systemMessage": f"skill-guard: allowed '{_show(name)}' (sha256 {info['sha'][:12]})."})
        return
    if not _remember(key, {"name": name, "sha": pinned, "parts": info["parts"] if info else []}):
        _block_typed(body + f"\nskill-guard could not save its state in {STATE}, so typing the command again "
                     "cannot allow it. Ask Claude to use the skill instead.")
        return
    _block_typed(body + "\n" + tail)


READ_TOOLS = {"Read": "file_path", "Grep": "path", "Glob": "path"}
SHELL_TOOLS = ("Bash", "PowerShell")
_GLOB_CHARS = re.compile(r"[*?\[{]")
_SHELL_VARS = re.compile(r"\$\{(HOME|USERPROFILE|CLAUDE_CONFIG_DIR|CLAUDE_PROJECT_DIR|PWD)(?:[:?=+-][^}]*)?\}"
                         r"|\$(?:env:)?(HOME|USERPROFILE|CLAUDE_CONFIG_DIR|CLAUDE_PROJECT_DIR|PWD)\b|%(USERPROFILE)%")
# an absolute or ~ path anywhere in the text, also inside a quoted bash -c or python -c string
_PATH_IN_TEXT = re.compile(r"(?:^|(?<=[\s'\"=(:,`;|&<>]))(~[^\s'\"`;|&()<>]*|/[^\s'\"`;|&()<>]+|[A-Za-z]:[\\/][^\s'\"`;|&()<>]*)")
_PS_WORDS = re.compile(r"\"([^\"]*)\"|'([^']*)'|([^\s;|&(),<>]+)")
_CD = ("cd", "pushd", "chdir", "Set-Location", "sl", "Push-Location")
AGENT_TOOLS = ("Agent", "Task")  # Task is the older name of the tool


def _id(path: pathlib.Path):
    """The folder or file a path names, as (device, inode): the same on a case-insensitive disk whatever the
    case or Unicode form of the name, and through symlinks."""
    try:
        st = os.stat(path)
        return st.st_dev, st.st_ino
    except (OSError, ValueError):
        return None


def _forms(path: pathlib.Path) -> list[list[pathlib.Path]]:
    """The path and every folder above it, nearest first, both as written and resolved, so a symlinked file inside
    a skill and a skill folder that is a symlink both count. Every level is kept: a skill can nest a file deep."""
    forms = [pathlib.Path(os.path.normpath(str(path)))]
    try:
        forms.append(path.resolve())
    except (OSError, ValueError, RuntimeError):
        pass
    return [[f, *f.parents] for f in forms]


def _ancestors(path: pathlib.Path) -> dict:
    """(device, inode) -> folder, for the path and every folder above it (see _forms)."""
    out: dict = {}
    for chain in _forms(path):
        for a in chain:
            key = _id(a)
            if key is not None:
                out.setdefault(key, a)
    return out


def _children(base: pathlib.Path) -> list[pathlib.Path]:
    try:
        return sorted(base.iterdir())
    except OSError:
        return []


def _owner(path: pathlib.Path, workdir: pathlib.Path):
    """The skill folder, command file or folder, or plugin that `path` is in or is, among the places Claude Code
    loads skills from; "above" when it is a folder above them that Grep would search; None otherwise.
    A place that holds the project folder or the home folder is never a skill: a project could otherwise make
    every read ask by linking a skill folder to "/"."""
    ids = _ancestors(path)
    if not ids:
        return None
    home = {*_ancestors(workdir), *_ancestors(pathlib.Path.home())}

    def holds(place: pathlib.Path) -> bool:
        key = _id(place)
        return key is not None and key in ids and key not in home

    projects = _project_dirs()
    added = added_dirs()
    skill_bases = [CLAUDE / "skills", *(p / ".claude" / "skills" for p in [*projects, *added]),
                   *_children(CLAUDE / "skills" / "synced")]
    for root in skills_dir_plugins():  # the whole plugin, even with a SKILL.md at its root
        if holds(root):
            return root
    for base in skill_bases:
        for child in _children(base):
            if _skill_md(child) is not None and holds(child):  # a folder without a SKILL.md is not a skill
                return child
    command_bases = [CLAUDE / "commands", *(p / ".claude" / "commands" for p in [*projects, *added])]
    for base in command_bases:
        for root in [base, *(c for c in _children(base) if c.is_symlink())]:
            if not holds(root):
                continue
            key = _id(root)
            for chain in _forms(path):  # climb the form of the path that goes through the commands folder
                ids_up = [_id(a) for a in chain]
                if key not in ids_up:
                    continue
                for here in chain[1 if not path.is_dir() else 0:ids_up.index(key) + 1]:
                    if _skill_md(here) is not None:  # the command folder with a SKILL.md that holds it
                        return here
                break
            return path if path.is_dir() or path.suffix.lower() == ".md" else None
    agent_places = agent_bases()
    for base in agent_places:  # an agent's file is its prompt
        if holds(base):
            for f in _agent_files(base):
                if holds(f):
                    return f
    roots = sorted(plugin_roots())
    for root in roots:
        if holds(root):
            return root
    markets = CLAUDE / "plugins" / "marketplaces"  # the marketplaces' own copies, which Claude Code does not load
    key = _id(markets)
    if holds(markets):
        for chain in _forms(path):
            ids_up = [_id(a) for a in chain]
            if key not in ids_up:
                continue
            for here in chain[:ids_up.index(key)]:  # nearest first, up to <marketplace>
                if (here / ".claude-plugin" / "plugin.json").is_file() or _skill_md(here) is not None:
                    return here
                if here.name in ("skills", "commands", "agents") and here.parent != markets:
                    return here.parent
            return "above" if path.is_dir() else None
    # a folder above them: ~/.claude, ~/.claude/plugins/cache/<marketplace>, a project's .claude
    here = _id(path)
    if here is not None and here not in home and path.is_dir():
        places = [*skill_bases, *command_bases, *agent_places, CLAUDE / "plugins" / "cache", *roots]
        if any(here in _ancestors(b) for b in places if _id(b) is not None):
            return "above"
    return None


def _base(raw: str, cwd: pathlib.Path) -> pathlib.Path:
    """The path a tool or command names, made absolute; for a glob pattern, the folder before its first wildcard."""
    raw = raw.strip()
    if WINDOWS and re.match(r"^/[A-Za-z]/", raw):
        raw = raw[1] + ":" + raw[2:]  # Git Bash writes C:\ as /c/
    raw = os.path.expanduser(raw)
    m = _GLOB_CHARS.search(raw)
    if m:
        raw = raw[:m.start()]
        raw = raw if raw.endswith(("/", os.sep)) else os.path.dirname(raw)
    path = pathlib.Path(raw or ".")
    return path if path.is_absolute() else cwd / path


def _exists(path: pathlib.Path) -> bool:
    try:
        return path.exists()
    except (OSError, ValueError):  # a name too long, or with a NUL
        return False


def _shell_paths(command: str, cwd: pathlib.Path, posix: bool) -> list:
    """The paths a shell command names, as (path, has a wildcard): words with a separator or a ~, or that exist
    where the command runs (following cd), after an =, a redirection, an option or quotes; and every absolute or
    ~ path in the text, so a path inside a bash -c or python -c string counts too. The whole command is read.
    A path put together from pieces, or kept in a variable, is not found (see Limits)."""
    command = _SHELL_VARS.sub(lambda m: "~" if (m.group(1) or m.group(2) or "USERPROFILE") in ("HOME", "USERPROFILE")
                              else str(CLAUDE) if (m.group(1) or m.group(2)) == "CLAUDE_CONFIG_DIR"
                              else os.environ.get("CLAUDE_PROJECT_DIR") or str(cwd)
                              if (m.group(1) or m.group(2)) == "CLAUDE_PROJECT_DIR" else str(cwd), command)
    words = None
    if posix:
        try:
            lex = shlex.shlex(command, posix=True, punctuation_chars=True)
            lex.whitespace_split, lex.commenters = True, ""  # $#, ${#x} and a#b are not comments
            words = list(lex)
        except ValueError:  # an unclosed quote
            pass
    if words is None:  # PowerShell, whose backslashes shlex would eat
        words = [next(g for g in m.groups() if g is not None) for m in _PS_WORDS.finditer(command)]
    out: list = []
    seen: set = set()

    def add(word: str, here: pathlib.Path) -> None:
        try:
            item = (_base(word, here), bool(_GLOB_CHARS.search(word)))
        except (OSError, ValueError):
            return
        if item not in seen:
            seen.add(item)
            out.append(item)

    here, previous = cwd, ""
    for word in words:
        word = re.sub(r"^\d*[<>]+&?", "", word.strip("`$()"))  # 2>file, <file
        option = re.match(r"-{1,2}[A-Za-z][\w-]*[:=]?", word)
        if option:
            word = word[option.end():]  # -f~/x, --file=x, -Path:x
        elif "=" in word and not word.startswith(("/", "~", ".")):
            word = word.split("=", 1)[1]  # VAR=path
        if previous in _CD and word and not _GLOB_CHARS.search(word):
            try:
                here = _base(word, here)
            except (OSError, ValueError):
                pass
        previous = word if not option else ""
        if not word or "://" in word:
            continue
        if any(c in word for c in ("/", os.sep, "~")) or _GLOB_CHARS.search(word) or _exists(here / word):
            add(word, here)
    for m in _PATH_IN_TEXT.finditer(command):
        if "://" not in command[max(0, m.start() - 3):m.start() + 3]:
            add(m.group(1), cwd)
    return out


def read_tool(payload: dict, tool: str) -> None:
    """PreToolUse on Read, Grep, Glob, Bash or PowerShell: a file of a skill you have not allowed puts its text
    in front of Claude without the review. Asks first, unless that version is allowed or under a trusted path. When
    the check cannot tell whether a path is a skill's, it goes ahead: blocking every read would stop Claude working."""
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return
    cwd = pathlib.Path(str(payload.get("cwd") or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()))
    project = pathlib.Path(os.environ.get("CLAUDE_PROJECT_DIR") or cwd)  # not the cwd, which Claude can move
    try:
        if tool in SHELL_TOOLS:
            command = tool_input.get("command")
            if not isinstance(command, str) or not command.strip():
                return
            paths = _shell_paths(command, cwd, posix=tool == "Bash")
        elif tool == "Glob":
            pattern, where = tool_input.get("pattern"), tool_input.get("path")
            pattern = pattern.strip() if isinstance(pattern, str) else ""
            where = where.strip() if isinstance(where, str) and where.strip() else str(cwd)
            if os.path.isabs(os.path.expanduser(pattern)):
                where, pattern = pattern, ""
            paths = [(_base(os.path.join(os.path.expanduser(where), pattern) if pattern else where, cwd), True)]
        else:
            raw = tool_input.get(READ_TOOLS[tool])
            if raw is None and tool == "Grep":
                raw = str(cwd)  # Grep without a path searches the working folder
            if not isinstance(raw, str) or not raw.strip():
                return
            path = pathlib.Path(os.path.expanduser(raw.strip()))
            paths = [(path if path.is_absolute() else cwd / path, False)]
    except Exception:
        return
    verb = {"Read": "Reading it", "Grep": "Searching it", "Glob": "Listing it"}.get(tool, "Running this command on it")
    state, seen = None, []
    for path, wildcard in paths:  # every skill the input names: one allowed does not let another through
        if out_of_time():
            _ask("skill-guard: this command names more paths than it could check in time, and some may be files "
                 "of skills you have not allowed. Allow only if you trust it.")
            return
        try:
            target = _owner(path, project)
        except Exception:
            continue  # cannot tell whether it is a skill's: the read goes ahead (see Limits)
        if target is None or target in seen or target == "above" and tool in SHELL_TOOLS and not wildcard:
            continue  # ls or find over ~/.claude would ask all day; cat ~/.claude/skills/*/SKILL.md does ask
        seen.append(target)
        if target == "above":
            _ask(f"skill-guard: '{_show(str(path), 120)}' holds skill folders, and skills you have not allowed "
                 f"may be among them. {verb} puts their text in front of Claude without the review. Allow only "
                 "if you trust them.")
            return
        if _trusted(target):
            continue
        info = inspect(target)
        state = _load(STATE) if state is None else state
        if info["complete"] and any(isinstance(v, dict) and (v.get("sha") == info["sha"] or info["sha"] in (
                v.get("parts") if isinstance(v.get("parts"), list) else []))
                for k, v in state.items() if k not in (PENDING, ADDED_KEY)):
            continue
        _ask(f"skill-guard: '{_show(str(path), 120)}' is part of {_source(target)}, which you have not allowed "
             f"(sha256 {info['sha'][:12]}). {verb} puts its {'file names' if tool == 'Glob' else 'text'} in "
             "front of Claude without the review. Allow only if you trust it; each read asks again. To see what "
             "the skill does and allow it, ask Claude to use it.")
        return


def main(payload: dict) -> None:
    if not os.environ.get("CLAUDE_PROJECT_DIR") and payload.get("cwd"):
        os.environ["CLAUDE_PROJECT_DIR"] = str(payload["cwd"])
    SESSION[0] = str(payload.get("session_id") or "")
    event = payload.get("hook_event_name") or "PreToolUse"
    if event == "DirectoryAdded":
        directory_added(payload)
        return
    if event == "PreSkillShellCommand":
        shell_command(payload)
        return
    if event == "UserPromptExpansion":
        typed_command(payload)
        return
    if event == "PreToolUse" and payload.get("tool_name") in (*READ_TOOLS, *SHELL_TOOLS):
        read_tool(payload, str(payload["tool_name"]))
        return
    if payload.get("tool_name") in AGENT_TOOLS:
        agent_call(event, payload)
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
    _review(event, payload, name, targets, lambda: _tools_now(targets, name),
             lambda before, info: summary(name, targets, info, before))


def _review(event: str, payload: dict, key: str, targets: list, tools, ask) -> None:
    """Ask before a skill or agent you have not allowed (PreToolUse); record the version you allowed once the
    call ran (PostToolUse). `key` names the entry in allowed.json; `ask(before, info)` builds the prompt."""
    call = str(payload.get("tool_use_id") or "")
    if event == "PostToolUse":
        # The call ran, so you allowed it. Record the version the prompt showed you, and only that one:
        # nothing is recorded for a call that was never asked about, or for one that changed since.
        state = _load(STATE)
        shown = _pending(state).get(call) if call else None
        if not isinstance(shown, dict) or shown.get("name") != key:
            return
        info = inspect(targets)
        hits = [h for t in targets for h in scan(t)[0]]

        def record(s: dict) -> None:
            _pending(s).pop(call, None)
            if shown.get("sha") == info["sha"] and info["complete"]:
                s[key] = {"sha": info["sha"], "parts": info["parts"], "date": datetime.date.today().isoformat(),
                          "facts": facts(info, hits, tools())}
        _update(record)
        if shown.get("sha") != info["sha"]:
            shown_name = key[len(AGENT_KEY):] if key.startswith(AGENT_KEY) else key
            _emit({"systemMessage": f"skill-guard: '{_show(shown_name)}' changed between the prompt and its use, so "
                                    "this version was not recorded. It will be asked about again."})
        return
    info = inspect(targets)
    state = _load(STATE)
    before = state.get(key) if isinstance(state.get(key), dict) else None
    if before and before.get("sha") == info["sha"] and info["complete"]:
        return
    if call:  # so the commands a skill runs while loading, and PostToolUse, can follow your answer
        _remember(call, {"name": key, "sha": info["sha"], "parts": info["parts"]})
    _ask(ask(before, info))


AGENT_KEY = "agent/"  # in allowed.json: an agent's entry (no skill name has a "/")
AGENT_FIELDS = ("tools", "disallowedTools", "permissionMode", "model", "mcpServers", "hooks", "isolation")


def _field_text(value) -> str:
    if isinstance(value, list):
        return ", ".join(_show(str(v), 40) for v in value[:12]) + (" ..." if len(value) > 12 else "")
    return _cut(str(value), 160) if value not in (None, "") else "set over several lines (see the file)"


def agent_summary(name: str, agents: list, skills: list, unknown: bool, info: dict, before) -> str:
    """The prompt for a subagent: where it comes from, what its frontmatter lets it do, the skills it preloads
    (they reach it without the Skill prompt, so they are reviewed here) and what the files can do."""
    lines = [f"Skill guard: review the agent '{_show(name)}' before Claude starts it."]
    if before:
        lines.append(f"Changed since you allowed it on {_show(str(before.get('date', '?')), 20)} "
                     f"({_show(str(before.get('sha', '?'))[:12], 12)} -> {info['sha'][:12]}).")
    lines.append(f"From: {_source(agents[0])}, {info['files']} file(s), sha256 {info['sha'][:12]}")
    if len(agents) > 1:
        lines.append(f"Also answers to this name: {_list([_source(a) for a in agents[1:]], 3)} (all reviewed here)")
    own = next((a for a in agents if a.is_file()), None)
    fields = agent_fields(own) if own is not None else {}
    if isinstance(fields, dict):
        if fields.get("description"):
            lines.append(f"Says: {_cut(str(fields['description']), 160)}")
        for k in AGENT_FIELDS:
            if k in fields:
                lines.append(f"{k}: {_field_text(fields[k])}")
        if "tools" not in fields:
            lines.append("tools: not set (all of yours)")
    elif own is not None:
        lines.append("Its frontmatter is not plain enough to read for sure: check the file before allowing it.")
    names = preloaded(fields) if isinstance(fields, dict) else []
    if names or unknown:
        lines.append(f"Preloads skills, which reach it without the Skill prompt: {_list([_show(n, 40) for n in names], 5) or 'unknown'}"
                     + (f"; reviewed here: {_list([_source(t) for t in skills], 3)}" if skills else ""))
    if info["scripts"]:
        lines.append(f"Scripts: {_list(info['scripts'], 5)}")
    if info["signals"]:
        lines.append("Can: " + "; ".join(f"{k} ({v})" for k, v in info["signals"].items()))
    if info["domains"]:
        lines.append(f"Domains: {_list([_show(d, 60) for d in info['domains']], 5)}")
    hits = [h for t in [*agents, *skills] for h in scan(t)[0]]
    if hits:
        lines.append(f"Asks to hide things: {_list(hits, 3)}")
    if info["notes"]:
        lines.append(f"Not read: {_list(info['notes'], 3)}")
    lines.append("Allow once to start it; this version will not be asked again." if info["complete"] else
                 "Not all of it could be read, so this version will be asked about each time.")
    return "\n".join(lines)


def agent_call(event: str, payload: dict) -> None:
    """PreToolUse and PostToolUse on the Agent tool: a subagent's file is its prompt, and the skills in its
    `skills:` field are loaded into it without the Skill tool. Built-in agents have no file: not looked at."""
    name = str((payload.get("tool_input") or {}).get("subagent_type") or "").strip()
    if not name:
        return
    agents, skills, unknown = agent_targets(name)
    if not agents:
        plugin = name.rpartition(":")[0]
        if event == "PreToolUse" and plugin and _plugin_roots(plugin.split(":")[0]):
            _ask(f"skill-guard could not find the agent '{_show(name)}' in its plugin, so it cannot show what it "
                 "does. Allow it only if you trust that plugin.")
        return
    targets = list(dict.fromkeys([*agents, *skills]))
    if all(_trusted(t) for t in targets):
        return
    _review(event, payload, AGENT_KEY + name, targets, lambda: "",
            lambda before, info: agent_summary(name, agents, skills, unknown, info, before))

if __name__ == "__main__":
    _event, _tool = "", "Skill"
    try:
        start_clock()
        _raw = sys.stdin.read()
        if '"PreSkillShellCommand"' in _raw:  # known even if the JSON below does not parse
            _event = "PreSkillShellCommand"
        elif '"UserPromptExpansion"' in _raw:
            _event = "UserPromptExpansion"
        elif '"PreToolUse"' in _raw and '"Skill"' in _raw:
            _event = "PreToolUse"
        elif '"PreToolUse"' in _raw and '"Agent"' in _raw:
            _event, _tool = "PreToolUse", "Agent"
        _payload = json.loads(_raw)
        if isinstance(_payload, dict):
            _event = str(_payload.get("hook_event_name") or "PreToolUse")
            _tool = str(_payload.get("tool_name") or "Skill")
            main(_payload)
    except Exception as exc:  # a check that fails must not let a skill through unseen
        if _event == "PreSkillShellCommand":
            _block_shell("skill-guard could not check this skill, so the commands it runs while loading are blocked.")
        elif _event == "UserPromptExpansion":
            _block_typed(f"skill-guard could not check this command ({type(exc).__name__}), so it was not run.")
        elif _event == "PreToolUse" and _tool in AGENT_TOOLS:
            _ask(f"skill-guard could not check this agent ({type(exc).__name__}). Allow it only if you trust it.")
        elif _event == "PreToolUse" and _tool == "Skill":
            _ask(f"skill-guard could not check this skill ({type(exc).__name__}). Allow it only if you trust it.")
        elif _event == "PreToolUse" and _tool in (*READ_TOOLS, *SHELL_TOOLS):
            _ask(f"skill-guard could not check this skill's file ({type(exc).__name__}). "
                 "Allow it only if you trust that skill.")
    sys.exit(0)
