/**
 * Gated review: drive an artifact to "clean" through review-workflow.
 *
 * The concrete form of autonomous-feature's Phase 2/4/6 loop. Each round runs the
 * `review-workflow` workflow (nested one level), and if surviving blocker/major
 * findings remain, dispatches a fix agent to address them, then re-reviews the
 * revised artifact. Caps at 3 rounds.
 *
 * Returns one of:
 *   { clean: true,  rounds, history, simplicity, review }                  // converged
 *   { clean: false, needsHuman: true, rounds, history, contested, simplicity, review }  // hit the cap, or
 *     // the spec lens never ran, or a fix left the artifact empty
 *
 * `simplicity` holds the findings only the simplicity-yagni lens raised. They
 * never enter the fix set and never keep the gate open (the skill's "Simplify
 * never moves the verdict"); the caller surfaces them as advice.
 *
 * It never pings the human itself (workflows are headless). The PING CONTRACT
 * (premise-breaking / security / scope findings) stays with the caller: it reads
 * the returned `review.findings` and decides what stops the pipeline. This wrapper
 * owns only the convergence loop and the cap.
 *
 * args: same shape as review-workflow (tiers included, forwarded to each
 * review round), plus:
 *   specPath?: string    // forwarded: adds the spec-conformance lens to a diff review
 *   maxRounds?: number   // positive integer, default 3; anything else throws
 *   fixConventions?: string  // optional repo conventions handed to the fix agent
 *   tiers?.fix: { model?, effort? }  // default sonnet at high effort; 'fable' for a fix pass over reasoning-heavy findings, 'opus' as the escalation between them
 *   modelMap?: { [alias]: alias }    // forwarded to each review round and applied to the fix tier
 *
 * NOTE: the fix step MUTATES the artifact (edits the doc, or code in repoDir). For
 * a diff over a `..` range or two revisions, the fix agent is told to commit so the
 * change appears in that range; in autonomous-feature the coordinator owns the
 * worktree and verification around this. Do not run this on a tree you are not
 * prepared to have edited.
 *
 * COST NOTE: external reviewers (local endpoint model, Codex) are re-dispatched
 * on EVERY round, up to maxRounds (3x) per artifact. Intended: a review of the
 * pre-fix artifact says nothing about the post-fix one.
 * DIGEST REFRESH: after each fix a shell agent hashes the revised artifact, so
 * externals can still vote. A refresh that fails, or is not attempted (e.g. no
 * digest, or a diff with no diffRange), waives the next round's external
 * requirement. history[] shows each waived round (externalWaived) and its counted
 * external votes (externalRan); only a failed attempt records pinReason.
 */
export const meta = {
  name: 'gated-review',
  description:
    'Internal workflow behind gated review, dispatched by the autonomous-feature skill: review, fix, re-review through review-workflow, capped at 3 rounds. Returns clean, or the contested findings for a human. Not a user entry point.',
  phases: [
    { title: 'Gate', detail: 'review -> fix -> re-review until clean or capped' },
  ],
}

let a
if (typeof args === 'string') {
  try {
    a = JSON.parse(args)
  } catch {
    throw new Error(
      `gated-review args must be a JSON object (got an unparseable string starting "${args.slice(0, 60)}"): pass args as a real JSON value, not prose`
    )
  }
} else {
  a = args || {}
}
const MAX_ROUNDS = a.maxRounds ?? 3
if (!Number.isSafeInteger(MAX_ROUNDS) || MAX_ROUNDS < 1) throw Error('maxRounds must be a positive integer')

function fixPrompt(art, blockers, round) {
  const target =
    art.artifactType === 'diff'
      ? `the code under ${art.repoDir || 'the repo'} (the diff ${art.diffRange || ''})`
      : `the ${art.artifactType} at ${art.artifactPath}`
  const items = blockers
    .map((f, i) => `${i + 1}. [${f.severity}] ${f.objection}\n   Location: ${f.location}\n   Suggested fix: ${f.suggested_fix}`)
    .join('\n\n')
  const conventions = art.fixConventions ? `\n\nFollow these conventions: ${art.fixConventions}` : ''
  // Only a '..' range or two revisions get the commit instruction: a bare revision
  // diffs the working tree, where committing would change what it shows.
  const tokens = (art.diffRange || '').split(/\s+/).filter(Boolean)
  const end = tokens.indexOf('--')
  const revs = tokens.slice(0, end < 0 ? undefined : end)
  const commit = art.artifactType === 'diff' && (revs.length === 2 || revs.some((t) => t.includes('..')))
    ? ` Commit your fix (do not push) so it appears in \`git diff ${quoteRange(art.diffRange)}\`.`
    : ''
  return `Round ${round} fix pass. Address ONLY these surviving blocker/major findings in ${target}, making the smallest change that resolves each. Do not refactor beyond them and do not touch anything out of scope.${commit}${conventions}

${items}

When done, briefly state per finding what you changed (or why it was already handled). Do not claim a fix you did not make.`
}

// Resolves a tier alias through args.modelMap, the escape hatch for an account
// that lacks an alias (e.g. {"fable": "opus"} without fable access). A remap
// never targets sonnet, so a reasoning slot cannot drop to the worker tier.
// Self-contained: this is a copy of adversarial-review.js's, and the tests eval both.
function resolveModel(model, map, where) {
  const aliases = ['fable', 'opus', 'sonnet']
  if (!aliases.includes(model)) throw new Error(`${where} must be 'fable', 'opus', or 'sonnet' (got '${model}')`)
  const to = (map || {})[model]
  if (to === undefined) return model
  if (to !== 'fable' && to !== 'opus') throw new Error(`modelMap.${model} must be 'fable' or 'opus' (got '${to}'): a remap never targets sonnet`)
  return to
}

const SIMPLICITY = 'simplicity-yagni'
const isSimplicityOnly = (f) => {
  const sources = f.corroboration?.sources
  return Array.isArray(sources) && sources.length > 0 && sources.every((s) => s === SIMPLICITY)
}

// Grouping picks the lead for clarity, not lens. When the lead's own sources are
// all simplicity and another lens raised a merged member, fix on that member's
// wording so the fix agent is never handed the simplicity advice.
function fixable(f) {
  if (!f.merged?.length) return f
  const covered = new Set(f.merged.flatMap((m) => m.sources || []))
  const leadOwn = (f.corroboration?.sources || []).filter((s) => !covered.has(s))
  if (leadOwn.length && !leadOwn.every((s) => s === SIMPLICITY)) return f
  const other = f.merged.find((m) => (m.sources || []).some((s) => s !== SIMPLICITY))
  return other ? { ...f, objection: other.objection, location: other.location, suggested_fix: other.suggested_fix ?? f.suggested_fix } : f
}

// The review couriers put paths inside double quotes and single-quote range tokens.
// Workflows cannot import, so this copies adversarial-review.js.
function checkShellArg(key, value) {
  let safe = typeof value === 'string' && !/["$`\\\n]/.test(value)
  if (safe && key === 'diffRange') {
    const tokens = value.split(/\s+/)
    const end = tokens.indexOf('--')
    safe = !value.includes("'") && !tokens.slice(0, end < 0 ? undefined : end).some((t) => t.startsWith('-'))
  }
  if (!safe) throw new Error(`args.${key} is unsafe in a shell command (", $, backtick, backslash, newline; in a range also ' or an option before --)`)
}
for (const key of ['artifactPath', 'skillScriptsDir', 'repoDir', 'diffRange']) {
  if (a[key]) checkShellArg(key, a[key])
}

const PIN_SCHEMA = {
  type: 'object', additionalProperties: false,
  properties: { digest: { type: 'string' }, error: { type: 'string' } },
}
const EMPTY_SHA256 = 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855'
const quote = (s) => `'${s.replace(/'/g, "'\\''")}'`
const quoteRange = (range) => range.split(/\s+/).filter(Boolean).map(quote).join(' ')

// Prints nothing unless every step succeeds, so a failed git never yields a digest.
function pinCommand(art) {
  const sha = 'h() { if command -v sha256sum >/dev/null; then sha256sum; else shasum -a 256; fi; }'
  if (art.artifactType !== 'diff') return `(${sha}; d=$(h < ${quote(art.artifactPath)}) && echo "digest=\${d%% *}")`
  const git = art.repoDir ? `git -C ${quote(art.repoDir)}` : 'git'
  return `(set -o pipefail; ${sha}; d=$(${git} diff ${quoteRange(art.diffRange)} | h) && echo "digest=\${d%% *}")`
}

// The digest of the fixed artifact, or a throw saying why there is none.
async function refreshPin() {
  const reply = await agent(
    `Run exactly this one Bash command, with the Bash tool timeout set to 60000 ms, and copy digest from its output. If it fails or prints nothing, return only error with its stderr; never compute or guess a value.\n${pinCommand(a)}`,
    { label: `pin:${round}`, phase: `Round ${round}`, model: 'sonnet', effort: 'low', schema: PIN_SCHEMA },
  )
  const { digest, error } = reply || {}
  if (typeof digest !== 'string' || !/^[a-f0-9]{64}$/.test(digest)) throw Error(error || 'no valid digest in the pin reply')
  return digest
}

let current = a
const history = []
let round = 0
let review = null
// Validated before round 1 so a bad tier fails fast, not after a paid review round.
const fixTier = (a.tiers || {}).fix || {}
const fixModel = resolveModel(fixTier.model || 'sonnet', a.modelMap, 'tiers.fix.model')

while (true) {
  round += 1
  phase(`Round ${round}`)
  // Nested one level: gated-review is top-level, review-workflow is the child.
  review = await workflow('dev:review-workflow', current)
  history.push({
    round,
    externalWaived: current.requireExternal === false,
    externalRan: (review.external?.ran || []).length,
    externalShortfall: Boolean(review.external?.shortfall),
    findings: review.findings.length,
    refuted: (review.refuted || []).length,
    hasBlockerOrMajor: review.hasBlockerOrMajor,
  })

  // Simplicity advice never gates and is never auto-applied: a fix agent edits in
  // place with no human, and inlining a seam is a design call. A finding another
  // lens also raised keeps that lens in its sources and is fixed on its account.
  const simplicity = review.findings.filter(isSimplicityOnly)
  const blockers = review.findings.filter((f) => f.severity !== 'minor' && !isSimplicityOnly(f)).map(fixable)
  const specLensMissing = (review.panel?.notRun || []).includes('spec-conformance')
  // A spec lens that never returned is a gap, not a pass: only a human can say whether the diff conforms.
  if (!blockers.length && specLensMissing) {
    log(`Round ${round}: spec-conformance lens did not run; escalating to human.`)
    return { clean: false, needsHuman: true, rounds: round, history, contested: [], simplicity, review }
  }
  if (!blockers.length) {
    log(`Round ${round}: clean, no surviving blocker/major outside the simplicity lens.`)
    return { clean: true, rounds: round, history, simplicity, review }
  }

  if (round >= MAX_ROUNDS) {
    log(`Round ${round}: cap reached with ${blockers.length} unresolved blocker/major; escalating to human.`)
    return { clean: false, needsHuman: true, rounds: round, history, contested: blockers, simplicity, review }
  }

  log(`Round ${round}: ${blockers.length} blocker/major remain; dispatching fix pass.`)
  // Edits IN PLACE (no worktree isolation) so the next round re-reviews the real
  // result; rounds are sequential, so there are no cross-agent file races. The fix
  // agent needs write tools. In autonomous-feature the coordinator runs this whole
  // loop inside one worktree, so isolation is handled there, not per fix agent.
  await agent(fixPrompt(a, blockers, round), {
    label: `fix:round${round}`,
    phase: `Round ${round}`,
    // Pinned, never inherited: an omitted model or effort would silently put
    // every fix pass on the coordinator's settings.
    model: fixModel,
    effort: fixTier.effort || 'high',
  })
  // Externals run only with a scripts dir and a digest, and on a diff only with a range.
  const canRefresh = a.externalReview !== false && review.external?.configured !== false &&
    a.skillScriptsDir && a.expectedArtifactSha256 && (a.artifactType !== 'diff' || a.diffRange)
  if (!canRefresh) {
    current = { ...current, requireExternal: false }
    continue
  }
  let digest
  try {
    digest = await refreshPin()
  } catch (error) {
    history[history.length - 1].pinReason = String(error?.message || error || 'pin refresh failed').slice(0, 200)
    current = { ...current, requireExternal: false }
    continue
  }
  if (digest === EMPTY_SHA256) {
    log(`Round ${round}: the artifact is empty after the fix; escalating to human.`)
    return { clean: false, needsHuman: true, rounds: round, history, contested: blockers, simplicity, review }
  }
  // No pinnedSha: the caller's names the pre-fix commit, and the target falls back to HEAD.
  current = { ...a, expectedArtifactSha256: digest, pinnedSha: undefined }
}
