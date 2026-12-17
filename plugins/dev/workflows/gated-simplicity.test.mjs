import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

// Runs the whole gated-review script with a stubbed review-workflow: what the
// fix agent is handed and what the gate returns, not what the source says.
const src = readFileSync(fileURLToPath(new URL('./gated-review.js', import.meta.url)), 'utf8').replace('export const meta', 'const meta')
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor
const run = new AsyncFunction('args', 'agent', 'workflow', 'phase', 'log', src)

const finding = (objection, severity, sources) => ({
  objection,
  severity,
  confidence: 'verified',
  location: 'a.py:1',
  suggested_fix: 'fix it',
  corroboration: { reviewers: sources.length, crossFamily: false, sources },
})
const simple = finding('inline the Protocol', 'major', ['simplicity-yagni'])
const shared = finding('dead abstraction that also hides a bug', 'major', ['simplicity-yagni', 'correctness'])
const bug = finding('off by one', 'blocker', ['correctness'])

// `rounds` lists each review round's findings; the last repeats once exhausted.
async function gate(rounds, panel = { notRun: [] }) {
  const fixPrompts = []
  let n = 0
  const workflow = async () => {
    const findings = rounds[Math.min(n++, rounds.length - 1)]
    return { findings, panel, refuted: [], hasBlockerOrMajor: findings.some((f) => f.severity !== 'minor') }
  }
  const agent = async (prompt) => {
    fixPrompts.push(prompt)
  }
  const result = await run({ artifactType: 'diff', diffRange: 'main...HEAD' }, agent, workflow, () => {}, () => {})
  return { result, fixPrompts }
}

test('a simplicity-only major never reaches the fix agent: the gate is clean and the finding stays visible', async () => {
  const { result, fixPrompts } = await gate([[simple]])
  assert.equal(fixPrompts.length, 0)
  assert.equal(result.clean, true)
  assert.deepEqual(result.simplicity, [simple])
})

test('a finding raised by simplicity and another lens is still fixed', async () => {
  const { result, fixPrompts } = await gate([[shared], []])
  assert.equal(fixPrompts.length, 1)
  assert.match(fixPrompts[0], /dead abstraction/)
  assert.equal(result.clean, true)
})

test('the fix agent gets the real findings only, and the cap escalates only those', async () => {
  const { result, fixPrompts } = await gate([[simple, bug]])
  assert.equal(fixPrompts.length, 2)
  for (const p of fixPrompts) {
    assert.match(p, /off by one/)
    assert.doesNotMatch(p, /inline the Protocol/)
  }
  assert.equal(result.needsHuman, true)
  assert.deepEqual(result.contested, [bug])
  assert.deepEqual(result.simplicity, [simple])
})

// The diff review's simplicity brief, as dispatched.
test('the simplicity lens is told never to inline a seam, and that net lines are information only', async () => {
  const review = readFileSync(fileURLToPath(new URL('./adversarial-review.js', import.meta.url)), 'utf8').replace('export const meta', 'const meta')
  const runReview = new AsyncFunction('args', 'agent', 'parallel', 'phase', 'log', review)
  const prompts = {}
  const agent = async (prompt, opts) => {
    prompts[opts.label] = prompt
    return { findings: [], verdict: { ship: true, reason: 'ok' } }
  }
  await runReview({ artifactType: 'diff', diffRange: 'main...HEAD', externalReview: false }, agent, (t) => Promise.all(t.map((f) => f())), () => {}, () => {})
  const p = prompts['lens:simplicity-yagni']
  assert.match(p, /test seam at a system edge/)
  assert.match(p, /count test fakes as users/)
  assert.match(p, /process or package boundary/)
  assert.match(p, /names/)
  assert.match(p, /information only, never a goal/)
})

test('a spec lens that did not run keeps the gate from passing clean', async () => {
  const { result } = await gate([[]], { notRun: ['spec-conformance'] })
  assert.equal(result.clean, false)
  assert.equal(result.needsHuman, true)
  assert.deepEqual(result.review.panel.notRun, ['spec-conformance'])
})

test('a merged finding fixable on another lens is fixed in that lens wording, not the simplicity lead', async () => {
  const merged = {
    ...finding('inline the Protocol', 'major', ['simplicity-yagni', 'correctness']),
    suggested_fix: 'inline it',
    merged: [
      { objection: 'null deref when the fake is absent', severity: 'major', location: 'a.py:1', suggested_fix: 'guard the null', sources: ['correctness'] },
      { objection: 'also unneeded', severity: 'minor', location: 'a.py:2', sources: ['simplicity-yagni'] },
    ],
  }
  const { fixPrompts } = await gate([[merged], []])
  assert.match(fixPrompts[0], /null deref/)
  assert.match(fixPrompts[0], /guard the null/)
  assert.doesNotMatch(fixPrompts[0], /inline the Protocol|inline it/)
})

test('a finding with no sources is not simplicity-only', async () => {
  const { fixPrompts } = await gate([[finding('orphan', 'major', []), finding('missing', 'major', ['x'])].map((f, i) => (i ? { ...f, corroboration: {} } : f)), []])
  assert.match(fixPrompts[0], /orphan/)
  assert.match(fixPrompts[0], /missing/)
})
