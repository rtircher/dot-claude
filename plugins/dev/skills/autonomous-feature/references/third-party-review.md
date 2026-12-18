# Third-party review (`external-review` argument)

The adversarial-review phases inherit external-on by default from
`dev:review-workflow`: every available, applicable cross-family reviewer
runs alongside the Claude panel without a per-phase consent stop. The local
endpoint reviewer always runs (nothing leaves the machine, no consent needed);
Codex runs under the user's standing CLAUDE.md consent for their own explicit
requests, and an autonomous-feature invocation is itself user-initiated, so it
counts. A code diff (Phase 6) is the strongest case for a different model
family.

The `external-review` argument requires an external vote. Gated review
tries to refresh the artifact digest after each fix. A failed refresh records
`pinFailed` and `pinReason` and waives the requirement for the next round. Check every round in `history`. Ping for a first-round
`externalShortfall` in a forced run and report later shortfalls with the
affected rounds. Only votes bound to that round's digest count.
