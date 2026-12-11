"""The release helper: a version is released only when every reference matches, and the notes come from the CHANGELOG."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import pathlib

import pytest

_spec = importlib.util.spec_from_file_location(
    "release_notes", pathlib.Path(__file__).resolve().parent.parent / "tools" / "release_notes.py")
rn = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rn)

CHANGELOG = """# Changelog

Intro.

## 2.0.0 (2026-12-11)

A short summary of the release.

- **New: one thing.**
- Another thing.

## 1.9.0 (2026-12-01)

- Old thing.
"""


def make_repo(root: pathlib.Path, version: str = "2.0.0", pin: str = "2.0.0", changelog: str = CHANGELOG) -> pathlib.Path:
    (root / "plugin/.claude-plugin").mkdir(parents=True)
    (root / "plugin/hooks").mkdir()
    (root / "plugin/.claude-plugin/plugin.json").write_text(json.dumps({"name": "skill-guard", "version": version}))
    (root / "plugin/hooks/hooks.json").write_text("{}")
    for s in rn.SCRIPTS:
        (root / s).write_text(f"# {s}\n")
    (root / "CHANGELOG.md").write_text(changelog)
    (root / "README.md").write_text(
        f"/plugin marketplace add fredfrazao/claude-skill-guard#v{pin}\n"
        f"https://raw.githubusercontent.com/fredfrazao/claude-skill-guard/v{pin}/plugin/$f\n")
    (root / "plugin/README.md").write_text(f"/plugin marketplace add fredfrazao/claude-skill-guard#v{pin}\n")
    (root / "docs").mkdir()
    (root / "docs/manual-install.md").write_text(
        f"# Install by hand\nhttps://raw.githubusercontent.com/fredfrazao/claude-skill-guard/v{pin}/plugin/$f\n")
    return root


def test_a_ready_version_has_no_problems(tmp_path: pathlib.Path) -> None:
    assert rn.check(make_repo(tmp_path), "2.0.0") == []


@pytest.mark.parametrize("kwargs, expected", [
    ({"version": "1.9.0"}, "plugin.json says 1.9.0"),
    ({"pin": "1.9.0"}, "README.md still pins v1.9.0"),
    ({"changelog": CHANGELOG.replace("## 2.0.0 (2026-12-11)", "## 2.0.0")}, "first CHANGELOG section is 1.9.0"),
])
def test_a_version_out_of_step_is_refused(tmp_path: pathlib.Path, kwargs: dict, expected: str) -> None:
    problems = rn.check(make_repo(tmp_path, **kwargs), "2.0.0")
    assert any(expected in p for p in problems), problems


def test_a_malformed_version_is_refused(tmp_path: pathlib.Path) -> None:
    assert rn.check(make_repo(tmp_path), "v2.0.0") != []


def test_the_notes_are_the_changelog_section_with_install_and_hashes(tmp_path: pathlib.Path) -> None:
    root = make_repo(tmp_path)
    notes = rn.build_notes(root, "2.0.0", "v1.9.0", {"plugin/check_skill_concealment.py"})
    assert notes.startswith("A short summary of the release.\n\n- **New: one thing.**\n- Another thing.\n")
    assert "Old thing" not in notes
    assert "/plugin marketplace add fredfrazao/claude-skill-guard#v2.0.0" in notes
    assert "blob/v2.0.0/CHANGELOG.md" in notes
    assert "copy `check_skill_concealment.py` again; the hook entries are the same as in v1.9.0." in notes
    for s in rn.SCRIPTS:
        assert f"{hashlib.sha256((root / s).read_bytes()).hexdigest()}  {s}" in notes


def test_the_notes_say_when_the_hook_entries_changed(tmp_path: pathlib.Path) -> None:
    notes = rn.build_notes(make_repo(tmp_path), "2.0.0", "v1.9.0", set(rn.SCRIPTS) | {rn.MANUAL})
    assert "copy `check_skill_concealment.py` and `review_skill_before_use.py` again" in notes
    assert "copy the hook entries from `docs/manual-install.md` again, because they changed." in notes


def test_the_notes_say_when_no_script_changed(tmp_path: pathlib.Path) -> None:
    notes = rn.build_notes(make_repo(tmp_path), "2.0.0", "v1.9.0", set())
    assert "the scripts are the same as in v1.9.0; the hook entries are the same as in v1.9.0." in notes


def test_the_manual_entries_are_the_json_block_under_by_hand() -> None:
    readme = "## Install\n```json\n{\"a\": 1}\n```\n# Install by hand\ntext\n```json\n{\"b\": 2}\n```\nafter\n"
    assert rn.manual_entries(readme) == "```json\n{\"b\": 2}\n"
    assert rn.manual_entries(readme.replace("after", "a new note")) == rn.manual_entries(readme)
    with pytest.raises(RuntimeError):
        rn.manual_entries("### By hand\nno block\n")
    assert rn.manual_entries("### By hand\n```json\nx\n```\n") == "```json\nx\n"  # the README up to v1.11.1


def test_the_manual_install_has_entries_that_run_the_copied_scripts() -> None:
    entries = rn.manual_entries((rn.ROOT / rn.MANUAL).read_text(encoding="utf-8"))
    assert "~/.claude/hooks/review_skill_before_use.py" in entries and "CLAUDE_PLUGIN_ROOT" not in entries


def test_a_version_out_of_step_in_the_manual_install_is_refused(tmp_path: pathlib.Path) -> None:
    root = make_repo(tmp_path)
    (root / "docs/manual-install.md").write_text("# Install by hand\n.../claude-skill-guard/v1.9.0/plugin/$f\n")
    assert any("docs/manual-install.md still pins v1.9.0" in p for p in rn.check(root, "2.0.0"))
