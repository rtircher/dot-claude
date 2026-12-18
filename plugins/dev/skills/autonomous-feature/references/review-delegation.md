# Delegating adversarial review to the Workflow

**Delegate adversarial review to this plugin's Workflow when the Workflow tool
is available.** Where the phases in SKILL.md say "the `adversarial-review` skill",
dispatch `dev:gated-review` instead (`dev:review-workflow` for a single advisory
pass): it runs the review/fix/re-review loop to the confidence cap in SKILL.md (*Confidence gates*) and
returns one consolidated result, which suits the thin coordinator. Invoking it
is the sanctioned opt-in. It runs headless and attempts to refresh the pin after each fix. For
`dev:review-workflow`, build the arguments up front exactly as the adversarial-review
skill's `full.md` steps 1 and 2 do (artifact pin, digest, focus files,
`skillScriptsDir`), loading focus per its router's *Load focus* section, since
no router runs here. Only four things are specific to this skill: append any
phase focus to that loaded focus; for the Phase 6 diff review, pass the spec path
as `specPath`; pass `requireExternal: true` when the
`external-review` argument was given; and, for a PR, ask the user to check out
its branch first, since gated review commits fixes. The ping contract stays with
this coordinator: read the returned findings and stop per SKILL.md's *The ping contract* section.
If the Workflow tool is unavailable, use the `adversarial-review` skill as
written.

The gate loop's fix set excludes findings only the simplicity lens raised (a
finding another lens also raised is still fixed): a fix agent edits in place with
no human, and inlining an abstraction is a design call. They come back in the
result's `simplicity` list, never keep the gate open, and the coordinator surfaces
them as advice, like the skill's `## Simplify` section.
