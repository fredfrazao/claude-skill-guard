from __future__ import annotations

import json
import re
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "plugin"
# What the plugin folder may hold: the directory's security scan reads all of it, and the test fixtures,
# full of the phrases and commands the guard looks for, stay outside.
SHIPPED = {".claude-plugin/plugin.json", ".claude-plugin/icon.png", "hooks/hooks.json", "check_skill_concealment.py",
           "review_skill_before_use.py", "README.md", "LICENSE"}

def script_of(hook: dict) -> list[str]:
    """The script a plugin hook runs. Every hook is one shell command that picks python3 when it starts, else python
    (python.org installs no python3 on Windows), without giving the probe the payload on stdin, then execs it once.
    The plugin folder comes from the environment variable, so the shell never parses the path itself."""
    assert hook["shell"] == "bash" and "args" not in hook
    m = re.fullmatch(r"p=python3; python3 -c '' </dev/null >/dev/null 2>&1 \|\| p=python; "
                     r'exec "\$p" "\$CLAUDE_PLUGIN_ROOT/(check_skill_concealment|review_skill_before_use)\.py"',
                     hook["command"])
    assert m, hook["command"]
    return ["${CLAUDE_PLUGIN_ROOT}/%s.py" % m.group(1)]


def load(rel: str) -> dict:
    return json.loads((ROOT / rel).read_text(encoding="utf-8"))


def test_marketplace_lists_this_plugin() -> None:
    plugin = load("plugin/.claude-plugin/plugin.json")
    entry = load(".claude-plugin/marketplace.json")["plugins"][0]
    assert entry["name"] == plugin["name"]
    assert entry["source"] == "./plugin"
    assert not (ROOT / ".claude-plugin/plugin.json").exists()  # the repo root is the marketplace, not the plugin


def test_the_plugin_folder_ships_only_what_runs() -> None:
    import subprocess

    tracked = subprocess.run(["git", "ls-files", "plugin"], cwd=ROOT, capture_output=True, text=True).stdout.split()
    if tracked:  # a checkout without git (a release tarball) checks the files on disk
        assert {t[len("plugin/"):] for t in tracked} == SHIPPED
    on_disk = {str(f.relative_to(PLUGIN)) for f in PLUGIN.rglob("*") if f.is_file() and "__pycache__" not in f.parts}
    assert on_disk == SHIPPED
    assert (PLUGIN / "LICENSE").read_bytes() == (ROOT / "LICENSE").read_bytes()


def test_the_icon_fits_the_directory() -> None:
    import struct

    data = (PLUGIN / ".claude-plugin/icon.png").read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR"
    width, height = struct.unpack(">II", data[16:24])
    assert width == height and 512 <= width <= 2048
    assert len(data) < 2 * 1024 * 1024


def test_plugin_hooks_cover_both_events() -> None:
    hooks = load("plugin/hooks/hooks.json")["hooks"]
    assert hooks["PostToolUse"][0]["matcher"] == "Skill"
    for event in ("PostToolUse", "UserPromptExpansion"):
        hook = hooks[event][0]["hooks"][0]
        assert script_of(hook) == ["${CLAUDE_PLUGIN_ROOT}/check_skill_concealment.py"]
    assert (PLUGIN / "check_skill_concealment.py").is_file()


def test_plugin_hooks_ask_before_a_skill_loads() -> None:
    hooks = load("plugin/hooks/hooks.json")["hooks"]
    review = ["${CLAUDE_PLUGIN_ROOT}/review_skill_before_use.py"]
    assert hooks["PreToolUse"][0]["matcher"] == "Skill"
    assert script_of(hooks["PreToolUse"][0]["hooks"][0]) == review
    assert review in [script_of(h) for h in hooks["PostToolUse"][0]["hooks"]]  # records the allowed version
    typed = [h for h in hooks["UserPromptExpansion"][0]["hooks"] if script_of(h) == review]  # a /skill you type
    assert typed and typed[0]["onFailure"] == "block" and "matcher" not in hooks["UserPromptExpansion"][0]
    agents = [e for k in ("PreToolUse", "PostToolUse") for e in hooks[k] if e["matcher"] == "Agent|Task"]
    assert [script_of(e["hooks"][0]) for e in agents] == [review, review]  # a subagent and the skills it preloads
    assert agents[0]["hooks"][0]["onFailure"] == "block"
    reads = [e for e in hooks["PreToolUse"] if e["matcher"] == "Read|Grep"]  # a skill's files, read before review
    assert reads and script_of(reads[0]["hooks"][0]) == review and "onFailure" not in reads[0]["hooks"][0]
    assert (PLUGIN / "review_skill_before_use.py").is_file()


def test_plugin_hooks_block_unreviewed_shell_at_load() -> None:
    entry = load("plugin/hooks/hooks.json")["hooks"]["PreSkillShellCommand"][0]
    assert entry["matcher"] == "Bash|PowerShell"
    assert script_of(entry["hooks"][0]) == ["${CLAUDE_PLUGIN_ROOT}/review_skill_before_use.py"]


def test_changelog_and_readme_name_the_plugin_version() -> None:
    import re

    version = load("plugin/.claude-plugin/plugin.json")["version"]
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    first = re.search(r"^## (\d+\.\d+\.\d+) \(\d{4}-\d{2}-\d{2}\)$", changelog, re.M)
    assert first and first.group(1) == version  # every release starts with its changelog entry
    for readme in (ROOT / "README.md", PLUGIN / "README.md"):
        assert set(re.findall(r"#v(\d+\.\d+\.\d+)", readme.read_text(encoding="utf-8"))) == {version}, readme
