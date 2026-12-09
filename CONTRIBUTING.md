# Contributing

Thanks for helping. claude-skill-guard is a security tool, so every change is reviewed for what it could let through, not only for what it adds.

## Before you start

- Look for an issue labelled `good first issue` or `help wanted`, or open one first for anything bigger than a typo.
- Comment on the issue before you start, so two people don't do the same work. A short note on the approach saves you rework.
- A way to get past the guard is a vulnerability: report it privately, as [SECURITY.md](SECURITY.md) says, not in an issue or a pull request.

## Ground rules

- Python standard library only, Python 3.9 or newer. No dependencies, no build step.
- The hooks only read local files. They never run anything from a skill and never go to the network.
- The default is to ask. A change must never let a skill, a project or a repository turn a check off.
- The site reuses the hooks' patterns. After changing a pattern, run `python3 tools/export_patterns.py` and commit `web/skill-guard-patterns.js` too.

## Tests

Run the whole suite before you push:

```
python3 -m pytest -q
```

- Every fix comes with a test that fails without it. Put test skills under `tests/fixtures/skills/`.
- `tests/test_web_parity.py` checks that the site and the hooks report the same things. It needs Node.js.
- Two timing tests (`test_long_lines_stay_fast`, `test_a_huge_folder_still_shows_the_skill`) can fail on a busy machine. Run them alone before you report them.

## Pull requests

- One topic per pull request, with a title that says what changes for the user.
- Say what you tested, and on which operating system and Python version.
- The maintainer is asked to review every pull request. The tests on a pull request from a fork run once the maintainer approves them.
- Update `docs/limits.md` if a limit changes. The changelog is written at release time.
- Keep paragraphs in the docs to two sentences at most.

Pull requests are squash-merged once the three test jobs pass. By contributing, you agree that your work is released under the [MIT licence](LICENSE).
