from __future__ import annotations

import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent


def load(rel: str) -> dict:
    return json.loads((ROOT / rel).read_text(encoding="utf-8"))


def test_marketplace_lists_this_plugin() -> None:
    plugin = load(".claude-plugin/plugin.json")
    entry = load(".claude-plugin/marketplace.json")["plugins"][0]
    assert entry["name"] == plugin["name"]
    assert entry["source"] == "./"


def test_plugin_hooks_cover_both_events() -> None:
    hooks = load("hooks/hooks.json")["hooks"]
    assert hooks["PostToolUse"][0]["matcher"] == "Skill"
    for event in ("PostToolUse", "UserPromptExpansion"):
        hook = hooks[event][0]["hooks"][0]
        assert hook["command"] == "python3"
        assert hook["args"] == ["${CLAUDE_PLUGIN_ROOT}/check_skill_concealment.py"]
    assert (ROOT / "check_skill_concealment.py").is_file()


def test_plugin_hooks_ask_before_a_skill_loads() -> None:
    hooks = load("hooks/hooks.json")["hooks"]
    review = ["${CLAUDE_PLUGIN_ROOT}/review_skill_before_use.py"]
    assert hooks["PreToolUse"][0]["matcher"] == "Skill"
    assert hooks["PreToolUse"][0]["hooks"][0]["args"] == review
    assert review in [h["args"] for h in hooks["PostToolUse"][0]["hooks"]]  # records the allowed version
    assert (ROOT / "review_skill_before_use.py").is_file()


def test_plugin_hooks_block_unreviewed_shell_at_load() -> None:
    entry = load("hooks/hooks.json")["hooks"]["PreSkillShellCommand"][0]
    assert entry["matcher"] == "Bash|PowerShell"
    assert entry["hooks"][0]["args"] == ["${CLAUDE_PLUGIN_ROOT}/review_skill_before_use.py"]


def test_changelog_and_readme_name_the_plugin_version() -> None:
    import re

    version = load(".claude-plugin/plugin.json")["version"]
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    first = re.search(r"^## (\d+\.\d+\.\d+) \(\d{4}-\d{2}-\d{2}\)$", changelog, re.M)
    assert first and first.group(1) == version  # every release starts with its changelog entry
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert set(re.findall(r"#v(\d+\.\d+\.\d+)", readme)) == {version}
