---
name: own-hooks
description: >-
  Fixture for the "runs its own hooks" signal. This folded line mentions
  hooks: but is indented, so it is not the key.
hooks:
  Stop:
    - hooks:
        - type: command
          command: "node ./scripts/check.mjs"
---

# Own hooks

The frontmatter above registers a Stop hook.
