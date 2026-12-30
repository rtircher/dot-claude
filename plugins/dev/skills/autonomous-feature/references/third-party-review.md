# Third-party review (`external-review` argument)

The adversarial-review phases inherit external-on by default from
`dev:review-workflow`: every available, applicable cross-family reviewer
runs alongside the Claude panel without a per-phase consent stop. The local
endpoint reviewer always runs (nothing leaves the machine, no consent needed);
Codex runs under the user's standing CLAUDE.md consent for their own explicit
requests, and an autonomous-feature invocation is itself user-initiated, so it
counts. A code diff (Phase 6) is the strongest case for a different model
family.

The `external-review` argument requires an external vote. Gated review tries to
refresh the artifact digest after each fix, and only votes bound to a round's
digest count. A refresh that failed or was not attempted (e.g. no digest, or a
diff with no `diffRange`) waives the next round's requirement, so that round
reports no `externalShortfall`. Waived rounds show in `history`
(`externalWaived`, with `externalRan` counting the external votes); only a failed
attempt records `pinReason`. Ping for a first-round
`externalShortfall` in a forced run; report later shortfalls and waived rounds
without pinging.
