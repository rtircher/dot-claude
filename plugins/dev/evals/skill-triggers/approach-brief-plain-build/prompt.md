---
description: A plain request for a non-trivial change must load approach-brief before building.
tags: [skill-triggers]
max_turns: 4
allowed_tools: [Read, Glob, Grep, Skill]
---

Failed webhook deliveries in src/webhooks/deliver.ts are dropped. Make them retry with a backoff, and stop after a while if the endpoint stays down.

Load whatever skill you would use for this, print one line `skill: <name>` (or `skill: none` if you would use none) as your first line, then stop: do not do the work or call tools beyond reading the skill.
