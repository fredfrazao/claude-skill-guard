"""The browser scanner (web/scanner.js) must give the same result as the Python hooks on the same skill."""
import json
import os
import pathlib
import shutil
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures" / "skills"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import check_skill_concealment as concealment  # noqa: E402
import export_patterns  # noqa: E402
import review_skill_before_use as review  # noqa: E402

NODE = shutil.which("node")
needs_node = pytest.mark.skipif(not NODE and not os.environ.get("CI"), reason="node not installed")


def python_result(skill: pathlib.Path) -> dict:
    info = review.inspect(skill)
    hits, notes = concealment.scan(skill)
    fm = review._frontmatter(skill / "SKILL.md")
    return {
        "sha": info["sha"], "files": info["files"], "scripts": info["scripts"],
        "signals": [list(kv) for kv in info["signals"].items()], "domains": info["domains"],
        "hits": hits, "notes": notes,
        "description": fm.get("description"), "allowedTools": fm.get("allowed-tools"),
    }


def js_result(skill: pathlib.Path) -> dict:
    assert NODE, "node is required in CI"
    out = subprocess.run([NODE, str(ROOT / "tools" / "parity_cli.js"), str(skill)],
                         capture_output=True, text=True, timeout=30, check=True)
    return json.loads(out.stdout)


@needs_node
@pytest.mark.parametrize("skill", sorted(p.name for p in FIXTURES.iterdir() if p.is_dir()))
def test_scanner_matches_python(skill: str) -> None:
    assert js_result(FIXTURES / skill) == python_result(FIXTURES / skill)


def test_fixtures_cover_the_hard_cases() -> None:
    results = {p.name: python_result(p) for p in FIXTURES.iterdir() if p.is_dir()}
    assert results["clean"]["hits"] == []  # "password" still counts as a credentials signal: a text match
    assert len(results["nested-order"]["hits"]) == 5
    assert any("si" in h and "read" in h for h in results["tricky-text"]["hits"])  # zero-width + emphasis
    assert not any("node_modules" in h or "image.png" in h for h in results["tricky-text"]["hits"])
    assert results["negation-and-code"]["hits"] == ['SKILL.md:6 "Silently ignore"', 'tool.py:4 "silently send"']
    assert dict(results["own-hooks"]["signals"])["runs its own hooks"] == "SKILL.md:6"  # the line of the key, not 1
    assert "runs its own hooks" not in dict(results["clean"]["signals"])


def test_generated_patterns_are_up_to_date() -> None:
    assert (ROOT / "web" / "skill-guard-patterns.js").read_text(encoding="utf-8") == export_patterns.render()
