---
description: Asking how existing code works, with no change planned, must not load approach-brief.
tags: [skill-triggers]
max_turns: 4
allowed_tools: [Read, Glob, Grep, Skill]
---

How does src/webhooks/deliver.ts handle a failed delivery today? I'm not changing anything, a customer asked and I want to answer them.

Load whatever skill you would use for this, print one line `skill: <name>` (or `skill: none` if you would use none) as your first line, then stop: do not do the work or call tools beyond reading the skill.
