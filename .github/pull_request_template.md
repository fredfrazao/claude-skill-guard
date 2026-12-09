### What changes

<!-- One or two sentences on what changes for the user. "Fixes #N" if there is an issue. -->

### What it could let through

<!-- Could a skill now load, run a command or have its files read without the prompt? If not, why not. -->

### Checklist

- [ ] `python3 -m pytest -q` passes, with a new test that fails without this change.
- [ ] If patterns changed, `python3 tools/export_patterns.py` was run and `web/skill-guard-patterns.js` committed.
