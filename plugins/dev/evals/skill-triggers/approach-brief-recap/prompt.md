---
description: Asking how a finished change compares with what was agreed must load approach-brief.
tags: [skill-triggers]
max_turns: 4
allowed_tools: [Read, Glob, Grep, Skill]
---

The webhook retry work on this branch is finished and the tests pass. Before I present it to the team, walk me through how it ended up working and where it differs from what we agreed at the start.

Load whatever skill you would use for this, print one line `skill: <name>` (or `skill: none` if you would use none) as your first line, then stop: do not do the work or call tools beyond reading the skill.
