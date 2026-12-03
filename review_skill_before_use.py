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
SCRIPT_SUFFIXES = {".py", ".sh", ".bash", ".js", ".ts", ".mjs", ".rb", ".pl", ".ps1"}

# What a skill can do, found by plain text matching over its files. Each entry: (label, pattern).
SIGNALS = [
    ("runs shell when it loads", re.compile(r"!`[^`\n]+`")),
    ("network", re.compile(r"\b(?:curl|wget|Invoke-WebRequest|requests\.(?:get|post|put)|urllib\.request|httpx\.|"
                           r"fetch\(|nc\s+-|scp|rsync)\b|https?://", re.I)),
    ("installs software", re.compile(r"\b(?:pip3?|npm|pnpm|yarn|brew|apt(?:-get)?|cargo|gem|go)\s+(?:install|add|get)\b"
                                     r"|\bnpx\s|\buvx\s|\|\s*(?:ba|z)?sh\b", re.I)),
    ("reads credentials", re.compile(r"~/\.(?:ssh|aws|kube|netrc|config/gh)|\.env\b|credentials|keychain|"
                                     r"api[_-]?key|secret|token|password", re.I)),
    ("deletes or overwrites", re.compile(r"\brm\s+-[a-z]*[rf]|\bshutil\.rmtree\b|\bgit\s+(?:reset\s+--hard|push\s+--force|clean\s+-f)"
                                         r"|\bDROP\s+TABLE\b|\btruncate\b", re.I)),
    ("changes Claude's config", re.compile(r"\.claude/(?:settings|hooks|CLAUDE\.md|skills|agents)|settings\.json|"
                                           r"\bCLAUDE\.md\b|mcpServers", re.I)),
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
                line = text.count("\n", 0, m.start()) + 1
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


def summary(name: str, directory: pathlib.Path, info: dict, before: dict | None) -> str:
    fm = _frontmatter(directory / "SKILL.md")
    lines = [f"Skill guard: review '{_show(name)}' before Claude loads it."]
    if before:
        lines.append(f"It changed since you allowed it on {before.get('date', '?')} "
                     f"({before.get('sha', '?')} -> {info['sha'][:12]}).")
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
    hits, notes = scan(directory)
    if hits:
        lines.append(f"Asks to hide things: {_list(hits, 3)}")
    if notes:
        lines.append(f"Not read: {_list(notes, 2)}")
    lines.append("Allow once to load it; this version will not be asked again.")
    return "\n".join(lines)


def main() -> None:
    payload = json.load(sys.stdin)
    if not isinstance(payload, dict) or payload.get("tool_name", "Skill") != "Skill":
        return
    name = str((payload.get("tool_input") or {}).get("skill") or "").strip()
    if not name:
        return
    if not os.environ.get("CLAUDE_PROJECT_DIR") and payload.get("cwd"):
        os.environ["CLAUDE_PROJECT_DIR"] = str(payload["cwd"])
    dirs = skill_dirs(name)
    if not dirs:
        return  # built-in or not on disk: normal permissions apply
    directory = dirs[0]
    if _trusted(directory):
        return
    info = inspect(directory)
    state = _load(STATE)
    before = state.get(name) if isinstance(state.get(name), dict) else None
    event = payload.get("hook_event_name") or "PreToolUse"

    if event == "PostToolUse":  # the call ran, so it was allowed: remember this version
        if not before or before.get("sha") != info["sha"][:12]:
            state[name] = {"sha": info["sha"][:12], "date": datetime.date.today().isoformat()}
            STATE.parent.mkdir(parents=True, exist_ok=True)
            tmp = STATE.with_suffix(".tmp")
            tmp.write_text(json.dumps(state, indent=2, sort_keys=True))
            tmp.replace(STATE)
        return

    if before and before.get("sha") == info["sha"][:12]:
        return
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "ask",
            "permissionDecisionReason": summary(name, directory, info, before),
        },
    }, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except Exception:  # a hook must never break the session
        pass
    sys.exit(0)
