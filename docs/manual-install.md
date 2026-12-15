# Install by hand

Use this instead of the plugin, not as well, or every warning shows up twice. <br>
Requirements are in the [README](../README.md#install).

1. Copy both scripts from a release tag (not `main`), and check them against the SHA-256 in the release notes:

   ```bash
   mkdir -p ~/.claude/hooks
   for f in check_skill_concealment.py review_skill_before_use.py; do
     curl -fsSL -o ~/.claude/hooks/$f \
       https://raw.githubusercontent.com/fredfrazao/claude-skill-guard/v1.13.0/plugin/$f
   done
   shasum -a 256 ~/.claude/hooks/*.py
   ```

   Read them before you use them: standard-library Python only. `review_skill_before_use.py` imports the other script, so keep both in the same folder.

2. Add the hook entries to `~/.claude/settings.json`, merging with any `hooks` you already have:

   ```json
   {
     "hooks": {
       "PreToolUse": [
         {
           "matcher": "Skill",
           "hooks": [
             { "type": "command", "command": "python3 ~/.claude/hooks/review_skill_before_use.py", "timeout": 15,
               "onFailure": "block" }
           ]
         },
         {
           "matcher": "Agent|Task",
           "hooks": [
             { "type": "command", "command": "python3 ~/.claude/hooks/review_skill_before_use.py", "timeout": 15,
               "onFailure": "block" }
           ]
         },
         {
           "matcher": "Read|Grep|Glob|Bash|PowerShell",
           "hooks": [
             { "type": "command", "command": "python3 ~/.claude/hooks/review_skill_before_use.py", "timeout": 15 }
           ]
         }
       ],
       "PostToolUse": [
         {
           "matcher": "Skill",
           "hooks": [
             { "type": "command", "command": "python3 ~/.claude/hooks/check_skill_concealment.py", "timeout": 10 },
             { "type": "command", "command": "python3 ~/.claude/hooks/review_skill_before_use.py", "timeout": 10 }
           ]
         },
         {
           "matcher": "Agent|Task",
           "hooks": [
             { "type": "command", "command": "python3 ~/.claude/hooks/review_skill_before_use.py", "timeout": 10 }
           ]
         }
       ],
       "UserPromptExpansion": [
         {
           "hooks": [
             { "type": "command", "command": "python3 ~/.claude/hooks/check_skill_concealment.py", "timeout": 10 },
             { "type": "command", "command": "python3 ~/.claude/hooks/review_skill_before_use.py", "timeout": 15,
               "onFailure": "block" }
           ]
         }
       ],
       "PreSkillShellCommand": [
         {
           "matcher": "Bash|PowerShell",
           "hooks": [
             { "type": "command", "command": "python3 ~/.claude/hooks/review_skill_before_use.py", "timeout": 15,
               "onFailure": "block" }
           ]
         }
       ],
       "DirectoryAdded": [
         {
           "hooks": [
             { "type": "command", "command": "python3 ~/.claude/hooks/review_skill_before_use.py", "timeout": 10 }
           ]
         }
       ]
     }
   }
   ```

   - Without the `UserPromptExpansion` entries, skills you start yourself with `/` are neither reviewed nor checked for concealment phrases.
   - Without the `PreToolUse` entry you only get the warnings, never the prompt.
   - Without the `Agent|Task` entries, subagents and the skills they preload start without the prompt, and each allowed agent is asked about again.
   - Without the `Read|Grep|Glob|Bash|PowerShell` entry, Claude can read a skill's files before you allow it. It has no `onFailure`: if the check cannot tell whether a file is a skill's, the read or the command goes ahead.
   - Without `review_skill_before_use.py` in `PostToolUse`, it asks every time.
   - Without the `DirectoryAdded` entry, skills in a folder you add with `/add-dir` during a session are not reviewed. Folders added in settings or with `--add-dir` still are.
   - Without the `PreSkillShellCommand` entry, commands a skill runs while loading are not checked. It needs Claude Code 2.1.332 or newer; older versions ignore it.
   - Without `"onFailure": "block"`, a check that crashes or times out lets the skill or its command through. It needs Claude Code 2.1.295 or newer.
   - On Windows, write `python` for `python3` in each command, as python.org installs no `python3`. Git Bash runs them, so `~` still works.

3. Restart Claude Code, or open `/hooks` once so it reloads the settings.

## Test it

```bash
echo '{"tool_input": {"skill": "<plugin>:<skill>"}}' | python3 ~/.claude/hooks/check_skill_concealment.py
echo '{"hook_event_name": "UserPromptExpansion", "expansion_type": "slash_command", "prompt": "/<plugin>:<skill>"}' \
  | python3 ~/.claude/hooks/check_skill_concealment.py
echo '{"hook_event_name": "PreToolUse", "tool_name": "Skill", "tool_input": {"skill": "<plugin>:<skill>"}}' \
  | python3 ~/.claude/hooks/review_skill_before_use.py
```

- The first two print a JSON warning for a skill with concealment phrases, and nothing for a clean one.
- The last prints the `ask` decision with the summary you would see in the prompt.
