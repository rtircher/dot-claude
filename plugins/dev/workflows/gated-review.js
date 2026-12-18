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
 *   { clean: false, needsHuman: true, rounds, history, contested, simplicity, review }  // hit the cap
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
 *   maxRounds?: number   // default 3
 *   fixConventions?: string  // optional repo conventions handed to the fix agent
 *   tiers?.fix: { model?, effort? }  // default sonnet at high effort; 'fable' for a fix pass over reasoning-heavy findings, 'opus' as the escalation between them
 *   modelMap?: { [alias]: alias }    // forwarded to each review round and applied to the fix tier
 *
 * NOTE: the fix step MUTATES the artifact (edits the doc, or code in repoDir). For
 * a diff whose range is two committed branches, the fix agent must commit for the
 * change to re-appear in that range; in autonomous-feature the coordinator owns
 * the worktree and verification around this. Do not run this on a tree you are not
 * prepared to have edited.
 *
 * COST NOTE: external reviewers (local endpoint model, Codex) are re-dispatched
 * on EVERY round, up to maxRounds (3x) per artifact. Intended: a review of the
 * pre-fix artifact says nothing about the post-fix one.
 * A failed refresh leaves the old digest in place and suppresses the external
 * requirement for the next round. The local panel still runs.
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
  return `Round ${round} fix pass. Address ONLY these surviving blocker/major findings in ${target}, making the smallest change that resolves each. Do not refactor beyond them and do not touch anything out of scope.${conventions}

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


// Workflows have no filesystem. Send only opaque bytes through the shell agent.
const NODE_BIN = `"$(command -v node || bash -lc 'command -v node')"`
function hex(data) {
  return encodeURIComponent(JSON.stringify(data)).replace(/%([0-9A-F]{2})|./g,
    (c, byte) => byte || c.charCodeAt(0).toString(16).padStart(2, '0'))
}

// Detect transcription errors when the shell agent copies the command.
function checksum(encoded) {
  let value = 2166136261
  for (const c of encoded.toLowerCase()) value = Math.imul(value ^ c.charCodeAt(0), 16777619)
  return (value >>> 0).toString(16).padStart(8, '0')
}

async function courier(action, data) {
  const script = a.skillScriptsDir + '/pin.mjs'
  if (!/^\/[\w./ @+-]+$/.test(script)) throw Error('unsafe_path')
  const encoded = hex(data)
  if (encoded.length > 49152) throw Error('oversize')
  const command = `printf '%s' '${encoded}' | ${NODE_BIN} '${script}' ${action} ${checksum(encoded)}`
  if (typeof setTimeout !== 'function' || typeof clearTimeout !== 'function') throw Error('no_timer')
  const task = agent('Run only this Bash command. Set the Bash timeout to 10000 ms. Return stdout verbatim in json.\n' + command, {
    label: action + ':' + round, phase: 'Round ' + round, model: 'sonnet', effort: 'low',
    schema: { type: 'object', properties: { json: { type: 'string' } }, required: ['json'], additionalProperties: false },
  })
  let timer
  try {
    const limit = new Promise((_, reject) => {
      timer = setTimeout(() => reject(Error('courier_timeout')), 15000)
    })
    const result = await Promise.race([task, limit])
    if (!result?.json) throw Error('empty_output')
    return JSON.parse(result.json)
  } finally {
    clearTimeout(timer)
  }
}

const artifact = { repoDir: a.repoDir, artifactPath: a.artifactPath, artifactType: a.artifactType, diffRange: a.diffRange }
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
  const needPin = a.externalReview !== false && review.external?.configured !== false && a.expectedArtifactSha256 &&
    (a.artifactType !== 'diff' || a.diffRange)
  if (a.skillScriptsDir && needPin) {
    try {
      const pin = await courier('pin', artifact)
      if (pin?.error === 'unsupported_range' || pin?.error === 'pin_failed') throw Error(pin.error)
      if (typeof pin?.digest !== 'string' || !/^[a-f0-9]{64}$/.test(pin.digest) ||
          (a.artifactType === 'diff' && (typeof pin.head !== 'string' || !/^[a-f0-9]{40}$/.test(pin.head)))) {
        throw Error('invalid_pin')
      }
      current = { ...a, expectedArtifactSha256: pin.digest, pinnedSha: pin.head }
    } catch (error) {
      const reasons = ['unsupported_range', 'pin_failed', 'invalid_pin', 'empty_output', 'unsafe_path',
        'oversize', 'courier_timeout', 'no_timer']
      const pinReason = reasons.includes(error?.message) ? error.message : error instanceof SyntaxError ? 'invalid_json' : 'courier_failed'
      Object.assign(history[history.length - 1], { pinFailed: true, pinReason })
      current = { ...current, requireExternal: false }
    }
  } else {
    current = { ...current, requireExternal: false }
  }
}
