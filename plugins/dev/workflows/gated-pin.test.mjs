import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { execFileSync, spawnSync } from 'node:child_process'
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

const src = readFileSync(new URL('./gated-review.js', import.meta.url), 'utf8').replace('export const meta', 'const meta')
const gate = new (async () => {}).constructor('args', 'workflow', 'agent', 'phase', 'log', src)

const OLD = 'a'.repeat(64)
const NEW = 'b'.repeat(64)
const args = { artifactType: 'diff', diffRange: 'main...HEAD', skillScriptsDir: '/tmp/scripts', expectedArtifactSha256: OLD, requireExternal: true, pinnedSha: 'abc1234' }

// One major finding per round until `fixes` fix passes have run; pins[i] answers the i-th pin agent.
async function run(extra = {}, { pins = [], fixes = 1, configured } = {}) {
  const rounds = [], prompts = { fix: [], pin: [] }
  const result = await gate({ ...args, ...extra }, async (_, a) => {
    rounds.push(a)
    return { external: { configured }, findings: rounds.length <= fixes ? [{ objection: 'bug', severity: 'major' }] : [] }
  }, async (prompt, { label }) => {
    const kind = label.split(':')[0]
    prompts[kind].push(prompt)
    if (kind !== 'pin') return null
    const reply = pins[prompts.pin.length - 1]
    if (reply instanceof Error) throw reply
    return reply
  }, () => {}, () => {})
  return { rounds, prompts, result }
}

test('a failed pin refresh keeps the old digest and waives the next round', async t => {
  for (const [name, reply, reason] of [
    ['no reply', null, /no valid digest/],
    ['agent error', Error('agent died'), /agent died/],
    ['error without a message', Error(''), /./],
    ['command error', { error: 'fatal: bad revision' }, /bad revision/],
    ['short digest', { digest: 'abc' }, /no valid digest/],
    ['digest in an array', { digest: [NEW] }, /no valid digest/],
  ]) {
    await t.test(name, async () => {
      const { rounds, result } = await run({}, { pins: [reply] })
      assert.equal(rounds[1].expectedArtifactSha256, OLD)
      assert.equal(rounds[1].requireExternal, false)
      assert.match(result.history[0].pinReason, reason)
      assert.deepEqual(result.history.map(h => h.externalWaived), [false, true])
      assert.equal(result.clean, true)
    })
  }
})

test('with no refresh to attempt, the next round is waived without a pin reason', async t => {
  for (const [name, extra, opts] of [
    ['external review off', { externalReview: false }],
    ['no external reviewer configured', {}, { configured: false }],
    ['no digest', { expectedArtifactSha256: undefined }],
    ['diff without a range', { diffRange: undefined }],
    ['no scripts dir', { skillScriptsDir: undefined }],
  ]) {
    await t.test(name, async () => {
      const { rounds, prompts, result } = await run(extra, opts)
      assert.equal(prompts.pin.length, 0)
      assert.equal(rounds[1].requireExternal, false)
      assert.ok(!('pinReason' in result.history[0]))
    })
  }
})

test('each round carries the pin and requirement the last refresh left', async t => {
  const spec = { artifactType: 'spec', artifactPath: '/tmp/spec.md', diffRange: undefined, pinnedSha: undefined }
  const old = [OLD, true, 'abc1234']
  for (const [name, extra, pins, expected] of [
    ['fails then succeeds', {}, [null, { digest: NEW }], [old, [OLD, false, 'abc1234'], [NEW, true, undefined]]],
    ['succeeds then fails', {}, [{ digest: NEW }, null], [old, [NEW, true, undefined], [NEW, false, undefined]]],
    ['unchanged digest stays valid', {}, [null, { digest: OLD }], [old, [OLD, false, 'abc1234'], [OLD, true, undefined]]],
    ['spec', spec, [{ digest: NEW }], [[OLD, true, undefined], [NEW, true, undefined]]],
  ]) {
    await t.test(name, async () => {
      const { rounds, result } = await run(extra, { fixes: pins.length, pins })
      assert.deepEqual(rounds.map(a => [a.expectedArtifactSha256, a.requireExternal, a.pinnedSha]), expected)
      assert.deepEqual(result.history.map(h => 'pinReason' in h), [...pins.map(p => !p), false])
    })
  }
})

test('an empty artifact after a fix goes to a human without another review', async () => {
  const { rounds, result } = await run({}, { pins: [{ digest: createHash('sha256').update('').digest('hex') }] })
  assert.equal(rounds.length, 1)
  const { clean, needsHuman, contested, history, simplicity, review } = result
  assert.deepEqual([clean, needsHuman, result.rounds, contested.length, history.length], [false, true, 1, 1, 1])
  assert.ok(simplicity && review)
})

test('the fix agent is told to commit only when the range names commits', async t => {
  for (const [diffRange, commits] of [['main...HEAD', true], ['@{u}..HEAD', true], ['main HEAD', true], ['HEAD', false], ['HEAD -- ../x', false]]) {
    await t.test(diffRange, async () => {
      const { prompts } = await run({ diffRange })
      assert.equal(/commit your fix/i.test(prompts.fix[0]), commits)
    })
  }
})

test('maxRounds defaults to 3 and rejects anything but a positive integer', async () => {
  assert.equal((await run({}, { fixes: 9 })).result.rounds, 3)
  for (const maxRounds of [0, 1.5, '3']) await assert.rejects(run({ maxRounds }), /positive integer/)
})

// Inherited GIT_DIR and friends would point these git calls at another repository.
const { GIT_DIR, GIT_WORK_TREE, GIT_INDEX_FILE, ...inherited } = process.env
const gitEnv = { ...inherited, GIT_CONFIG_GLOBAL: '/dev/null', GIT_CONFIG_NOSYSTEM: '1' }

async function pinCommand(extra) {
  const { prompts } = await run(extra)
  return prompts.pin[0].split('\n').at(-1)
}
const shell = command => spawnSync('bash', ['-c', command], { env: gitEnv, encoding: 'utf8' })

function tempDir(t) {
  const dir = mkdtempSync(join(tmpdir(), 'gated pin '))
  t.after(() => rmSync(dir, { recursive: true, force: true }))
  return dir
}

test('the diff pin command hashes the bytes of git diff <range>', async t => {
  const dir = tempDir(t)
  const git = (...a) => execFileSync('git', ['-C', dir, '-c', 'user.name=t', '-c', 'user.email=t@example.org', ...a], { env: gitEnv })
  const commit = text => {
    writeFileSync(join(dir, 'f'), text)
    git('add', 'f')
    git('commit', '-qm', 'c')
  }
  git('init', '-q')
  commit('one\n')
  commit('two\n')
  // Unquoted, the '#' would comment out the rest of the command.
  for (const diffRange of ['HEAD^...HEAD', 'HEAD@{1} HEAD -- #none f']) {
    const expected = createHash('sha256').update(git('diff', ...diffRange.split(' '))).digest('hex')
    const out = shell(await pinCommand({ repoDir: dir, diffRange }))
    assert.equal(out.stdout, `digest=${expected}\n`, out.stderr)
  }
  const failed = shell(await pinCommand({ repoDir: dir, diffRange: 'nope...HEAD' }))
  assert.notEqual(failed.status, 0)
  assert.equal(failed.stdout, '')
})

test('the file pin command hashes the file bytes', async t => {
  const artifactPath = join(tempDir(t), "it's a spec.md")
  writeFileSync(artifactPath, 'draft\n')
  const command = await pinCommand({ artifactType: 'spec', artifactPath, diffRange: undefined })
  const out = shell(command)
  assert.equal(out.stdout, `digest=${createHash('sha256').update('draft\n').digest('hex')}\n`, out.stderr)
  rmSync(artifactPath)
  assert.equal(shell(command).stdout, '')
})
