"""Release helper for the release workflow: checks that a version is ready and writes its notes.

    python3 tools/release_notes.py version             prints the version in plugin.json
    python3 tools/release_notes.py check  <version>    fails unless every version reference matches
    python3 tools/release_notes.py notes  <version> <previous tag>   prints the GitHub release notes

Standard library only. The notes come from the version's CHANGELOG section, so what is published
is what was reviewed in the release PR.
"""
from __future__ import annotations

import hashlib
import json
import pathlib
import re
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
REPO = "fredfrazao/claude-skill-guard"
SITE = "https://skillguard.fredfrazao.com"
SCRIPTS = ("plugin/check_skill_concealment.py", "plugin/review_skill_before_use.py")
MANUAL = "docs/manual-install.md"  # the hook entries a manual install copies: its first JSON block
MANUAL_BEFORE = "README.md"  # up to v1.11.1 they were under "### By hand" in the README
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")


def plugin_version(root: pathlib.Path = ROOT) -> str:
    return json.loads((root / "plugin/.claude-plugin/plugin.json").read_text(encoding="utf-8"))["version"]


def changelog_section(root: pathlib.Path, version: str) -> tuple[str, str]:
    """Returns (date, body) of the first CHANGELOG section, which must be this version."""
    text = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    heads = list(re.finditer(r"^## (\S+) \((\d{4}-\d{2}-\d{2})\)\s*$", text, re.M))
    if not heads:
        raise ValueError("CHANGELOG.md has no '## <version> (<date>)' section")
    first = heads[0]
    if first.group(1) != version:
        raise ValueError(f"the first CHANGELOG section is {first.group(1)}, not {version}")
    end = heads[1].start() if len(heads) > 1 else len(text)
    return first.group(2), text[first.end():end].strip()


def check(root: pathlib.Path, version: str) -> list[str]:
    """Every problem that stops the release; empty when it is ready."""
    problems = []
    if not VERSION_RE.match(version):
        return [f"{version!r} is not a version like 1.10.0"]
    if plugin_version(root) != version:
        problems.append(f"plugin.json says {plugin_version(root)}, not {version}")
    try:
        changelog_section(root, version)
    except ValueError as e:
        problems.append(str(e))
    for name in ("README.md", "plugin/README.md", MANUAL):
        text = (root / name).read_text(encoding="utf-8")
        pins = set(re.findall(r"claude-skill-guard(?:#|/)v(\d+\.\d+\.\d+)", text))
        if not pins:
            problems.append(f"{name} pins no release tag")
        for pin in sorted(pins - {version}):
            problems.append(f"{name} still pins v{pin}")
    return problems


def _changed(root: pathlib.Path, previous: str, path: str) -> bool:
    r = subprocess.run(["git", "diff", "--quiet", previous, "HEAD", "--", path], cwd=root)
    if r.returncode not in (0, 1):
        raise RuntimeError(f"git diff {previous} failed for {path}")
    return r.returncode == 1


def manual_entries(text: str) -> str:
    """The JSON hook entries of the manual install: the first JSON block after a heading that says "by hand".
    The plugin's hooks.json is not what a manual install uses: its commands need the plugin's folder."""
    head = re.search(r"^#+ .*\bby hand\b", text, re.M | re.I)
    block = text.find("```json", head.end()) if head else -1
    end = text.find("```", block + len("```json")) if block >= 0 else -1
    if end < 0:
        raise RuntimeError("no JSON block under a 'By hand' heading")
    return text[block:end]


def _manual_changed(root: pathlib.Path, previous: str) -> bool:
    for path in (MANUAL, MANUAL_BEFORE):  # an older tag kept them in the README
        old = subprocess.run(["git", "show", f"{previous}:{path}"], cwd=root, capture_output=True, text=True,
                             encoding="utf-8")
        if old.returncode == 0:
            return manual_entries(old.stdout) != manual_entries((root / MANUAL).read_text(encoding="utf-8"))
    raise RuntimeError(f"{previous} has neither {MANUAL} nor {MANUAL_BEFORE}")


def sha256s(root: pathlib.Path) -> str:
    return "\n".join(f"{hashlib.sha256((root / s).read_bytes()).hexdigest()}  {s}" for s in SCRIPTS)


def build_notes(root: pathlib.Path, version: str, previous: str, changed: set[str]) -> str:
    """changed: the paths among SCRIPTS, and MANUAL, that differ from the previous tag."""
    _, body = changelog_section(root, version)
    tag = f"v{version}"
    scripts = [pathlib.PurePosixPath(s).name for s in SCRIPTS if s in changed]
    if scripts:
        by_hand = f"If you installed by hand, copy {' and '.join(f'`{s}`' for s in scripts)} again"
    else:
        by_hand = "If you installed by hand, the scripts are the same as in " + previous
    if MANUAL in changed:
        by_hand += f", and copy the hook entries from `{MANUAL}` again, because they changed."
    else:
        by_hand += f"; the hook entries are the same as in {previous}."
    return "\n".join([
        body,
        "",
        f"The full list is in [CHANGELOG.md](https://github.com/{REPO}/blob/{tag}/CHANGELOG.md).",
        "",
        "```",
        f"/plugin marketplace add {REPO}#{tag}",
        "/plugin install skill-guard@fredfrazao",
        "```",
        "",
        "To update from an earlier tag, remove the marketplace (`/plugin marketplace remove fredfrazao`)"
        f" and add it again with {tag}. {by_hand}",
        "",
        f"More on the site: {SITE}",
        "",
        "SHA-256:",
        "",
        "```",
        sha256s(root),
        "```",
        "",
    ])


def main(argv: list[str]) -> int:
    if argv[:1] == ["version"] and len(argv) == 1:
        print(plugin_version())
        return 0
    if argv[:1] == ["check"] and len(argv) == 2:
        problems = check(ROOT, argv[1])
        for p in problems:
            print(f"::error::{p}")
        return 1 if problems else 0
    if argv[:1] == ["notes"] and len(argv) == 3:
        version, previous = argv[1], argv[2]
        changed = {p for p in SCRIPTS if _changed(ROOT, previous, p)}
        if _manual_changed(ROOT, previous):
            changed.add(MANUAL)
        sys.stdout.write(build_notes(ROOT, version, previous, changed))
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
