#!/usr/bin/env python3
"""Export the hooks' patterns and limits to web/skill-guard-patterns.js for the browser scanner.

The Python scripts stay the source of truth. Run this after changing a pattern; a test fails while the
generated file is out of date:

  python3 tools/export_patterns.py
"""
from __future__ import annotations

import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "plugin"))

import check_skill_concealment as concealment  # noqa: E402
import review_skill_before_use as review  # noqa: E402

OUT = ROOT / "web" / "skill-guard-patterns.js"


_PY_SPACE = " \\t\\n\\r\\f\\v"  # what \\s is in Python with re.A


_ASTRAL = re.compile("\\[[\U00010000-\U0010ffff]-[\U00010000-\U0010ffff]\\]")


def _utf16(ch: str) -> tuple[int, int]:
    v = ord(ch) - 0x10000
    return 0xD800 + (v >> 10), 0xDC00 + (v & 0x3FF)


def to_js(source: str, multiline: bool, dotall: bool, ascii_: bool) -> str:
    """The pattern written so a JavaScript regex without "u" reads it as Python does. In JavaScript "." also
    stops at \\r, U+2028 and U+2029, "^" and "$" in multiline mode also take them as line breaks, and \\s is
    Unicode whitespace; in Python only \\n breaks a line, and \\s with re.A is ASCII."""
    # JavaScript reads \\U and \\N as the letters, so the Python source writes those characters themselves.
    assert "\\U" not in source and "\\N{" not in source, source[:40]
    out, i, in_class = [], 0, False
    while i < len(source):
        ch = source[i]
        if ch == "\\":
            pair = source[i:i + 2]
            if ascii_ and pair in ("\\s", "\\S"):
                if in_class:
                    assert pair == "\\s", source[:40]  # [\\S] would need a negated class inside a class
                    out.append(_PY_SPACE)
                else:
                    out.append(("[" if pair == "\\s" else "[^") + _PY_SPACE + "]")
            else:
                out.append(pair)
            i += 2
            continue
        if in_class:
            in_class = ch != "]"
            out.append(ch)
        elif ch == "[" and _ASTRAL.match(source, i):
            # A JavaScript regex without "u" sees an astral character as two UTF-16 units, so a class of
            # astral characters becomes the shared high surrogate followed by a class of low ones.
            lo, hi = (_utf16(c) for c in source[i + 1:i + 4:2])
            assert lo[0] == hi[0], source[i:i + 5]
            out.append("(?:\\u%04X[\\u%04X-\\u%04X])" % (lo[0], lo[1], hi[1]))
            i += 5
            continue
        elif ch == "[":
            j = i + 1 + (source[i + 1:i + 2] == "^")
            j += source[j:j + 1] == "]"  # a "]" first in a class is a literal
            out.append(source[i:j])
            in_class, i = True, j
            continue
        elif ord(ch) > 0xFFFF:
            out.append("(?:\\u%04X\\u%04X)" % _utf16(ch))  # one astral character, as its two units
        elif ch == "." and not dotall:
            out.append("[^\\n]")
        elif ch == "^" and multiline:
            out.append("(?<![^\\n])")
        elif ch == "$" and multiline:
            out.append("(?![^\\n])")
        else:
            out.append(ch)
        i += 1
    js = "".join(out)
    assert all(ord(c) < 0x10000 for c in js), "an astral character outside a [X-Y] class"
    return js


def rx(pattern: re.Pattern[str]) -> dict:
    # Every pattern must use ASCII semantics (re.A), which is what a JavaScript regex without "u" has.
    assert pattern.flags & re.ASCII or not pattern.flags & re.IGNORECASE, pattern.pattern[:40]
    multiline, dotall = bool(pattern.flags & re.MULTILINE), bool(pattern.flags & re.DOTALL)
    flags = ("i" if pattern.flags & re.IGNORECASE else "") + ("m" if multiline else "") + ("s" if dotall else "")
    source = to_js(pattern.pattern, multiline, dotall, bool(pattern.flags & re.ASCII))
    return {"source": source, "flags": flags}


def patterns() -> dict:
    return {
        "phrases": rx(concealment.PHRASES),
        "phrasesCode": rx(concealment.PHRASES_CODE),
        "negated": rx(concealment._NEGATED),
        "noise": rx(concealment._NOISE),
        "hiddenAstral": rx(concealment.HIDDEN_ASTRAL),
        "lookalikeFrom": concealment.LOOKALIKE_FROM,
        "lookalikeTo": concealment.LOOKALIKE_TO,
        "signals": [{"label": label, **rx(p)} for label, p in review.SIGNALS],
        "domain": rx(review._DOMAIN),
        "saves": [rx(p) for p in review._SAVES],
        "runsFile": [rx(p) for p in review._RUNS_FILE],
        "assigns": [rx(p) for p in review._ASSIGNS],
        "var": rx(review._VAR),
        "fieldKey": rx(concealment._FIELD_KEY),
        "jsWhitespace": "".join(sorted(concealment._JS_WS)),
        "nameOpen": rx(review._NAME_OPEN),
        "nameLine": rx(review._NAME_LINE),
        "codeSuffixes": sorted(concealment.CODE_SUFFIXES),
        "textSuffixes": sorted(concealment.TEXT_SUFFIXES),
        "scriptSuffixes": sorted(review.SCRIPT_SUFFIXES),
        "skipDirs": sorted(concealment.SKIP_DIRS),
        "maxFileBytes": concealment.MAX_FILE_BYTES,
        "maxFiles": concealment.MAX_FILES,
        "maxTotalBytes": concealment.MAX_TOTAL_BYTES,
        "maxEntries": concealment.MAX_ENTRIES,
        "maxHashBytes": concealment.MAX_HASH_BYTES,
    }


def render() -> str:
    body = json.dumps(patterns(), indent=2, ensure_ascii=True)
    return (
        "// Generated by tools/export_patterns.py from check_skill_concealment.py and review_skill_before_use.py.\n"
        "// Do not edit by hand: change the Python scripts and run the export again.\n"
        "(function (root) {\n"
        f"  var P = {body};\n"
        "  if (typeof module === \"object\" && module.exports) { module.exports = P; } else { root.SKILL_GUARD_PATTERNS = P; }\n"
        "})(this);\n"
    )


if __name__ == "__main__":
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(render(), encoding="utf-8")
    print(f"wrote {OUT.relative_to(ROOT)}")
