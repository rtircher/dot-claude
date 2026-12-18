import { fileURLToPath } from 'node:url'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { pin } from '../skills/adversarial-review/scripts/pin.mjs'
import { execFileSync } from 'node:child_process'
import { join } from 'node:path'
import { tmpdir } from 'node:os'
import { readFileSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'

const src = readFileSync(new URL('./gated-review.js', import.meta.url), 'utf8').replace('export const meta', 'const meta')
const gate = new (async () => {}).constructor('args', 'workflow', 'agent', 'phase', 'log', src)
const digest = 'a'.repeat(64)
const args = { artifactType: 'diff', diffRange: 'main...HEAD', skillScriptsDir: '/tmp/review/scripts', expectedArtifactSha256: digest, requireExternal: true }
async function run(extra, courier) {
  const rounds = [], calls = []
  const result = await gate({ ...args, ...extra }, async (_, a) => {
    rounds.push(a)
    return { external: { configured: extra.configured }, findings: rounds.length === 1 ? [{ objection: 'bug', severity: 'major' }] : [], verdicts: [] }
  }, async (prompt, { label }) => {
    calls.push(label)
    if (!label.startsWith('fix:')) return courier(prompt)
  }, () => {}, () => {})
  return { rounds, calls, result }
}

test('bad pins degrade one round without losing review history', async () => {
  for (const value of [null, { json: 'noise {}' }, { json: '{}' }, { json: '{"error":"unsupported_range"}' }, Error('node missing')]) {
    const { rounds, result } = await run({}, () => {
      if (value instanceof Error) throw value
      return value
    })
    assert.equal(result.clean, true)
    assert.equal(rounds.length, 2)
    assert.equal(rounds[1].expectedArtifactSha256, digest)
    assert.equal(rounds[1].requireExternal, false)
    assert.equal(result.history[0].pinFailed, true)
    assert.ok(result.history[0].pinReason)
  }
})

test('without external review, only the fix runs', async () => {
  for (const extra of [{ externalReview: false }, { configured: false }]) {
    const { calls } = await run(extra, () => null)
    assert.deepEqual(calls, ['fix:round1'])
  }
})

test('fresh pin keeps the external requirement', async () => {
  const next = 'b'.repeat(64)
  const { rounds, calls } = await run({}, () => ({ json: JSON.stringify({ digest: next, head: 'c'.repeat(40) }) }))
  assert.deepEqual(calls, ['fix:round1', 'pin:1'])
  assert.deepEqual(rounds.map(a => [a.expectedArtifactSha256, a.requireExternal]), [[digest, true], [next, true]])
  await assert.rejects(run({ maxRounds: 0 }), /positive integer/)
})

test('a rejected range is reported without interrupting the loop', async () => {
  const { result } = await run({ diffRange: '--cached' }, () => ({ json: '{"error":"unsupported_range"}' }))
  assert.equal(result.clean, true)
  assert.equal(result.history[0].pinReason, 'unsupported_range')
})

test('pin courier sets a Bash timeout and bounds agent latency', async () => {
  let instruction
  await run({}, prompt => { instruction = prompt; return null })
  assert.match(instruction, /Bash timeout.*10000/)
  const bounded = new (async () => {}).constructor('args', 'workflow', 'agent', 'phase', 'log', 'setTimeout', src)
  let round = 0
  const result = await bounded(args, async () => ({ findings: round++ ? [] : [{ severity: 'major' }] }),
    (_, opts) => opts.label.startsWith('pin') ? new Promise(() => {}) : null,
    () => {}, () => {}, fn => setTimeout(fn, 5))
  assert.equal(result.history[0].pinReason, 'courier_timeout')
  assert.equal(result.clean, true)
})

test('pin covers the new commit in the same range', t => {
  const dir = mkdtempSync(join(tmpdir(), 'pin-review-'))
  t.after(() => rmSync(dir, { recursive: true, force: true }))
  const git = (...args) => execFileSync('git', ['-C', dir, ...args], { encoding: 'utf8' }).trim()
  git('init', '-q')
  git('-c', 'user.name=test', '-c', 'user.email=test@example.org', 'commit', '--allow-empty', '-qm', 'base')
  const art = { artifactType: 'diff', repoDir: dir, diffRange: git('rev-parse', 'HEAD') + '...HEAD' }
  const before = pin(art)
  writeFileSync(join(dir, 'change'), 'one')
  git('add', 'change')
  git('-c', 'user.name=test', '-c', 'user.email=test@example.org', 'commit', '-qm', 'fix')
  const after = pin(art)
  assert.notEqual(after.digest, before.digest)
  assert.equal(after.head, git('rev-parse', 'HEAD'))
  assert.throws(() => pin({ ...art, diffRange: '--cached' }), /unsupported_range/)
})

test('pin rejects a retyped command with one changed hex digit', async () => {
  let command
  await run({}, prompt => { command = prompt.split('\n').at(-1); return null })
  assert.match(command, / pin [0-9a-f]{8}$/)
  const file = fileURLToPath(new URL('../skills/adversarial-review/scripts/pin.mjs', import.meta.url))
  const tmp = mkdtempSync(join(tmpdir(), 'pin-check-'))
  try {
    const spec = join(tmp, 'spec')
    writeFileSync(spec, 'draft')
    const input = Buffer.from(JSON.stringify({ artifactPath: spec, artifactType: 'spec' })).toString('hex')
    const out = execFileSync(process.execPath, [file, 'pin', '00000000'], { input })
    assert.equal(JSON.parse(out).error, 'pin_failed')
  } finally {
    rmSync(tmp, { recursive: true, force: true })
  }
})
