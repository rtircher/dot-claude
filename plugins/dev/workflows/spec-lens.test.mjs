import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

const src = readFileSync(fileURLToPath(new URL('./adversarial-review.js', import.meta.url)), 'utf8').replace('export const meta', 'const meta')
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor
const run = new AsyncFunction('args', 'agent', 'parallel', 'phase', 'log', src)

const OK_VOTE = { findings: [], verdict: { ship: true, reason: 'ok' } }
const PR_BODY = 'PR-BODY-MARKER: this change is intended'
const diffArgs = { artifactType: 'diff', diffRange: 'main...HEAD', repoDir: '/tmp/x', externalReview: false, prDescription: PR_BODY }
const SPEC = '/tmp/spec.md'
const BASE = ['correctness', 'simplicity-yagni', 'testing', 'duplication']

async function review(args, answers = {}) {
  const dispatched = []
  const agent = async (prompt, opts) => {
    dispatched.push({ prompt, opts })
    if (opts.label in answers) return answers[opts.label]
    if (opts.label.startsWith('lens:')) return opts.label === 'lens:prose' ? { findings: [] } : OK_VOTE
    throw new Error(`unexpected dispatch ${opts.label}`)
  }
  const parallel = (thunks) => Promise.all(thunks.map((t) => t().catch(() => null)))
  const result = await run(args, agent, parallel, () => {}, () => {})
  return { result, dispatched, byLabel: Object.fromEntries(dispatched.map((d) => [d.opts.label, d])) }
}

test('without specPath the diff panel is unchanged', async () => {
  const { result, byLabel } = await review(diffArgs)
  assert.equal(byLabel['lens:spec-conformance'], undefined)
  assert.deepEqual(result.panel, { dispatched: 4, returned: 4, dropped: 0, notRun: [] })
})

test('specPath adds the spec-conformance lens to the panel', async () => {
  const { result, byLabel } = await review({ ...diffArgs, specPath: SPEC })
  assert.ok(byLabel['lens:spec-conformance'])
  assert.deepEqual(result.verdicts.map((v) => v.reviewer), [...BASE, 'spec-conformance'])
  assert.deepEqual(result.panel, { dispatched: 5, returned: 5, dropped: 0, notRun: [] })
})

test('the spec lens reads the spec and the diff, never the PR description; other lenses keep it', async () => {
  const { byLabel } = await review({ ...diffArgs, specPath: SPEC })
  const p = byLabel['lens:spec-conformance'].prompt
  assert.ok(p.includes(SPEC))
  assert.match(p, /diff 'main\.\.\.HEAD'/)
  assert.doesNotMatch(p, /PR-BODY-MARKER|PR DESCRIPTION/)
  for (const k of BASE) assert.ok(byLabel[`lens:${k}`].prompt.includes('PR-BODY-MARKER'), k)
})

test('the spec lens runs on fable at high effort', async () => {
  const { byLabel } = await review({ ...diffArgs, specPath: SPEC })
  assert.equal(byLabel['lens:spec-conformance'].opts.model, 'fable')
  assert.equal(byLabel['lens:spec-conformance'].opts.effort, 'high')
})

test('the spec lens prompt: blocker on an unreadable spec, safety floor, no PR or commit bodies', async () => {
  const { byLabel } = await review({ ...diffArgs, specPath: SPEC })
  const p = byLabel['lens:spec-conformance'].prompt
  assert.match(p, /unreadable.*blocker|blocker.*unreadable/s)
  assert.match(p, /never ask to remove validation, error handling, security checks, or tests/)
  assert.match(p, /Do not read PR or commit bodies/)
})

test('the simplicity lens is told where the spec is, so a spec-named interface is protected', async () => {
  const { byLabel } = await review({ ...diffArgs, specPath: SPEC })
  assert.match(byLabel['lens:simplicity-yagni'].prompt, /The spec or plan is at \/tmp\/spec\.md/)
  const none = await review(diffArgs)
  assert.doesNotMatch(none.byLabel['lens:simplicity-yagni'].prompt, /The spec or plan is at/)
})

test('a spec lens that fails twice is named in panel.notRun', async () => {
  const { result } = await review({ ...diffArgs, specPath: SPEC }, { 'lens:spec-conformance': null })
  assert.deepEqual(result.panel, { dispatched: 5, returned: 4, dropped: 1, notRun: ['spec-conformance'] })
})

test('a spec lens finding gates like any panel finding', async () => {
  const f = { objection: 'spec asks for retries, diff has none', severity: 'major', confidence: 'verified', location: 'a.py:1', suggested_fix: 'add retries' }
  const { result } = await review({ ...diffArgs, specPath: SPEC }, { 'lens:spec-conformance': { findings: [f], verdict: { ship: false, reason: 'missing' } } })
  assert.equal(result.hasBlockerOrMajor, true)
  assert.deepEqual(result.findings[0].corroboration.sources, ['spec-conformance'])
})

test('specPath is refused for a spec or plan, and when not absolute', async () => {
  await assert.rejects(review({ artifactType: 'plan', artifactPath: '/tmp/p.md', specPath: SPEC, externalReview: false }), /specPath.*diff/)
  await assert.rejects(review({ ...diffArgs, specPath: 'docs/spec.md' }), /specPath.*absolute/)
})
