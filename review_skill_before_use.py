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
Code denies the call. On any error it exits 0 silently. Only local files are read.

Config, optional: ~/.claude/skill-guard.json
  {"trusted_paths": ["~/code/my-skills"]}   skills whose real path is under one of these load without asking
State: ~/.claude/skill-guard/allowed.json (skill name -> sha256, first 12 chars, date allowed).

Manual test:
  echo '{"hook_event_name": "PreToolUse", "tool_input": {"skill": "<plugin>:<skill>"}}' | python3 review_skill_before_use.py
"""
import datetime
import hashlib
import json
import os
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from check_skill_concealment import (  # noqa: E402
    CLAUDE, MAX_FILE_BYTES, MAX_FILES, _files, _show, scan, skill_dirs,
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
_FETCH = r"(?<![\w.-])(?:curl|wget)(?![\w.-])"  # also /usr/bin/curl and ./curl, not my-curl-tool or curl.env
_DECODE = r"\bbase64[ \t]+(?:-d\w*|--decode|-D)\b"
# What comes after `|` when the shell runs stdin: sh, bash, iex, or python/node with no script (`| python3 -`).
_RUNS_STDIN = (r"(?:sudo[ \t]+(?:-[\w=:,.-]{1,40}[ \t]+){0,8})?(?:env[ \t]+)?(?:/(?:usr/)?(?:local/)?bin/)?"
               r"(?:(?:ba|z|da|k)?sh\b|iex\b|Invoke-Expression\b"
               r"|(?:python3?|node|perl|ruby)(?:[ \t]+-(?![\w-]))?(?=[ \t]*(?:\r?\n|$|[;&|)#<>]|\d>)))")
# PowerShell -EncodedCommand: -e, -ec, or any prefix of -EncodedCommand, then base64 (with a digit, +, / or =,
# so a long plain word is not taken for it) or, after -ec/-en…, a $variable.
_PS_SEP = r"(?:[ \t:]|[`\\]\r?\n)+[\"']?"
_PS_B64 = r"(?=[A-Za-z]{0,400}[0-9+/=])[A-Za-z0-9+/]{16,}={0,2}(?=[\"'` \t\r\n;)|>&},.]|$)"
_PS_LONG = r"(?:c|n(?:c(?:o(?:d(?:e(?:d(?:c(?:o(?:m(?:m(?:a(?:n(?:d)?)?)?)?)?)?)?)?)?)?)?)?)(?![\w-])"

SIGNALS = [
    ("runs shell when it loads", re.compile(r"!`[^`\n]+`")),
    # `hooks:` in the frontmatter: Claude Code runs those commands on its events (Stop, PreToolUse...)
    # for as long as the skill is active, outside the hooks in settings.json.
    ("runs its own hooks", re.compile(r"^---[ \t]*\r?\n(?:(?!---)[^\n]*\n)*?(hooks[ \t]*:)")),
    ("network", re.compile(r"\b(?:curl|wget|Invoke-WebRequest|requests\.(?:get|post|put)|urllib\.request|httpx\.|"
                           r"fetch\(|nc\s+-|scp|rsync)\b|https?://", re.I)),
    ("installs software", re.compile(r"\b(?:pip3?|npm|pnpm|yarn|brew|apt(?:-get)?|cargo|gem|go)\s+(?:install|add|get)\b"
                                     r"|\bnpx\s|\buvx\s|\|\s*(?:ba|z)?sh\b", re.I)),
    # A download run straight away: `curl … | sh` (also across `\` line breaks and further pipes),
    # `sh -c "$(curl …)"`, `bash <(curl …)`, `source <(curl …)`, `iwr … | iex`, `iex (iwr …)`.
    # A pipe into python/node counts only when it runs stdin (`| python3`), not `| python3 -m json.tool`.
    ("pipes a download into a shell", re.compile(
        r"(?:(?<![\w.-])(?:curl|wget|iwr|irm|Invoke-WebRequest|Invoke-RestMethod)|DownloadString)\b"
        r"(?:[^\n;]|\\\r?\n){0,300}?\|[ \t]*" + _RUNS_STDIN
        + r"|\b(?:ba|z|da|k)?sh[ \t]+(?:-c[ \t]+)?[\"']?(?:\$\(|<\(|`)[ \t]*" + _FETCH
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
                                     r"api[_-]?key|secret|token|password", re.I)),
    ("deletes or overwrites", re.compile(r"\brm\s+-[a-z]*[rf]|\bshutil\.rmtree\b|\bgit\s+(?:reset\s+--hard|push\s+--force|clean\s+-f)"
                                         r"|\bDROP\s+TABLE\b|\btruncate\b", re.I)),
    ("changes Claude's config", re.compile(r"\.claude/(?:settings|hooks|CLAUDE\.md|skills|agents)|settings\.json|"
                                           r"\bCLAUDE\.md\b|mcpServers", re.I)),
    ("sends data to a webhook", re.compile(r"discord(?:app)?\.com/api/webhooks|api\.telegram\.org/bot|hooks\.slack\.com/services"
                                           r"|webhook\.site|requestbin|pipedream\.net|ngrok-free\.app|ngrok\.io|interact\.sh"
                                           r"|\boast\.", re.I)),
    # Invisible or bidi characters, or a long base64 blob (not a data: URI, such as an inline image).
    ("hides content", re.compile("[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180e\u200b\u200e\u200f\u2028\u2029"
                                 "\u202a-\u202e\u2060-\u2064\u2066-\u2069]"
                                 r"|(?<!base64,)(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{200,}={0,2}")),
    # Real secret formats. Only the file and line are ever shown, never the value.
    ("contains a credential-looking value", re.compile(
        r"\bAKIA[0-9A-Z]{16}\b|\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{24,}|\bgh[pousr]_[A-Za-z0-9]{36}\b"
        r"|\bgithub_pat_[A-Za-z0-9_]{60,}|\bxox[baprs]-[A-Za-z0-9-]{10,}"
        r"|-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----\s+[A-Za-z0-9+/=]{40,}")),
]
_DOMAIN = re.compile(r"https?://([A-Za-z0-9.-]+\.[A-Za-z]{2,})")
_FM = re.compile(r"---\s*\n(.*?)\n---", re.S)


def _frontmatter(skill_md: pathlib.Path) -> dict[str, str]:
    try:
        head = skill_md.open("r", encoding="utf-8", errors="ignore").read(8000)
    except OSError:
        return {}
    m = _FM.match(head)
    if not m:
        return {}
    out = {}
    for key in ("description", "allowed-tools"):
        k = re.search(rf"^{key}:\s*(.+)$", m.group(1), re.M)
        if k:
            out[key] = k.group(1).strip().strip("'\"")
    return out


def _source(directory: pathlib.Path) -> str:
    real = directory.resolve()
    cache = (CLAUDE / "plugins" / "cache").resolve()
    try:
        parts = real.relative_to(cache).parts  # <marketplace>/<plugin>/<version>/skills/<skill>
        return f"plugin {parts[1]}@{parts[0]} {parts[2]}"
    except (ValueError, IndexError):
        pass
    project = os.environ.get("CLAUDE_PROJECT_DIR")
    if project and str(directory).startswith(str(pathlib.Path(project) / ".claude" / "skills")):
        return "this project's .claude/skills"
    where = str(real).replace(str(pathlib.Path.home()), "~", 1)
    return f"your skills ({_show(where, 60)})"


def inspect(directory: pathlib.Path) -> dict:
    """Read the skill's files once: digest, scripts, signals and domains."""
    digest = hashlib.sha256()
    scripts, signals, domains, count = [], {}, [], 0
    for f, kind in sorted(_files(directory), key=lambda e: str(e[0])):
        rel = str(f.relative_to(directory))
        digest.update(f"{kind}\0{rel}\0".encode())
        if kind != "file":
            continue
        count += 1
        if count > MAX_FILES:
            break
        try:
            with f.open("rb") as fh:
                raw = fh.read(MAX_FILE_BYTES)
        except OSError:
            continue
        digest.update(raw)
        text = raw.decode("utf-8", errors="ignore")
        if f.suffix.lower() in SCRIPT_SUFFIXES or os.access(f, os.X_OK):
            scripts.append(_show(rel, 40))
        for label, pattern in SIGNALS:
            m = pattern.search(text)
            if m and label not in signals:
                line = text.count("\n", 0, m.start(1) if pattern.groups else m.start()) + 1
                signals[label] = f"{_show(rel, 40)}:{line}"
        for d in _DOMAIN.findall(text):
            d = d.lower()
            if d not in domains:
                domains.append(d)
    return {"sha": digest.hexdigest(), "files": count, "scripts": scripts, "signals": signals, "domains": domains}


def _load(path: pathlib.Path) -> dict:
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _trusted(directory: pathlib.Path) -> bool:
    paths = _load(CONFIG).get("trusted_paths") or []
    real = directory.resolve()
    for p in paths if isinstance(paths, list) else []:
        try:
            real.relative_to(pathlib.Path(os.path.expanduser(str(p))).resolve())
            return True
        except (ValueError, OSError):
            continue
    return False


def _list(items: list[str], limit: int) -> str:
    return ", ".join(items[:limit]) + (f" (+{len(items) - limit} more)" if len(items) > limit else "")


_LINE = re.compile(r":\d+ \"")
MAX_PENDING = 50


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


def summary(name: str, directory: pathlib.Path, info: dict, before: dict | None) -> str:
    fm = _frontmatter(directory / "SKILL.md")
    lines = [f"Skill guard: review '{_show(name)}' before Claude loads it."]
    hits, notes = scan(directory)
    if before:
        lines.append(f"Changed since you allowed it on {before.get('date', '?')} "
                     f"({before.get('sha', '?')} -> {info['sha'][:12]}):")
        if isinstance(before.get("facts"), dict):
            lines += ["  " + d for d in diff(before["facts"], facts(info, hits))]
    lines.append(f"From: {_source(directory)}, {info['files']} file(s), sha256 {info['sha'][:12]}")
    if fm.get("description"):
        lines.append(f"Says: {_show(fm['description'], 160)}")
    lines.append(f"allowed-tools: {_show(fm['allowed-tools'], 100)}" if fm.get("allowed-tools")
                 else "allowed-tools: not set (asks per tool as usual)")
    if info["scripts"]:
        lines.append(f"Scripts: {_list(info['scripts'], 5)}")
    if info["signals"]:
        lines.append("Can: " + "; ".join(f"{k} ({v})" for k, v in info["signals"].items()))
    if info["domains"]:
        lines.append(f"Domains: {_list(info['domains'], 5)}")
    if hits:
        lines.append(f"Asks to hide things: {_list(hits, 3)}")
    if notes:
        lines.append(f"Not read: {_list(notes, 2)}")
    lines.append("Allow once to load it; this version will not be asked again.")
    return "\n".join(lines)


def _save(state: dict) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True))
    tmp.replace(STATE)


def _block_shell(reason: str) -> None:
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreSkillShellCommand",
                                             "permissionDecision": "deny", "permissionDecisionReason": reason}},
                     ensure_ascii=False))


def shell_command(payload: dict) -> None:
    """PreSkillShellCommand: a command a skill runs while it loads (!`cmd`). It runs only for a trusted skill,
    a version you allowed before, or the version you allowed just now in the Skill prompt (same tool_use_id)."""
    name = str(payload.get("command_name") or "").strip()
    if not name:
        return
    dirs = skill_dirs(name)
    if not dirs:
        return  # a built-in command such as /security-review: not ours to judge
    if _trusted(dirs[0]):
        return
    sha = inspect(dirs[0])["sha"][:12]
    state = _load(STATE)
    allowed = state.get(name) if isinstance(state.get(name), dict) else None
    if allowed and allowed.get("sha") == sha:
        return
    call = str(payload.get("tool_use_id") or "").split(":", 1)[0]
    pending = (state.get("_pending") or {}).get(call) if call else None
    if isinstance(pending, dict) and pending.get("name") == name and pending.get("sha") == sha:
        return
    _block_shell(f"skill-guard: '{_show(name)}' (sha256 {sha}) has not been reviewed, so the commands it runs while "
                 "loading are blocked. Ask Claude to use the skill: the permission prompt shows what it does, and "
                 "once you allow it, its commands run.")


def main() -> None:
    payload = json.load(sys.stdin)
    if not isinstance(payload, dict):
        return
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
    dirs = skill_dirs(name)
    if not dirs:
        return  # built-in or not on disk: normal permissions apply
    directory = dirs[0]
    if _trusted(directory):
        return
    info = inspect(directory)
    state = _load(STATE)
    before = state.get(name) if isinstance(state.get(name), dict) else None

    if event == "PostToolUse":  # the call ran, so it was allowed: remember this version and what it could do
        if not before or before.get("sha") != info["sha"][:12] or "facts" not in before:
            state[name] = {"sha": info["sha"][:12], "date": datetime.date.today().isoformat(),
                           "facts": facts(info, scan(directory)[0])}
            _save(state)
        return

    if before and before.get("sha") == info["sha"][:12]:
        return
    # Remember which call is being asked about, so the commands the skill runs while loading can follow your answer.
    call = str(payload.get("tool_use_id") or "")
    if call:
        pending = state.get("_pending") if isinstance(state.get("_pending"), dict) else {}
        pending[call] = {"name": name, "sha": info["sha"][:12]}
        state["_pending"] = dict(list(pending.items())[-MAX_PENDING:])
        _save(state)
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "ask",
            "permissionDecisionReason": summary(name, directory, info, before),
        },
    }, ensure_ascii=False))


if __name__ == "__main__":
    _shell = False
    try:
        _payload = sys.stdin.read()
        _shell = '"PreSkillShellCommand"' in _payload
        sys.stdin = __import__("io").StringIO(_payload)
        main()
    except Exception:  # a hook must never break the session...
        if _shell:  # ...but a command we could not check does not run
            _block_shell("skill-guard could not check this skill, so the commands it runs while loading are blocked.")
    sys.exit(0)
