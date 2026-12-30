import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

const source = file => readFileSync(new URL(file, import.meta.url), 'utf8')
const workflow = file => new (async () => {}).constructor('args', 'workflow', 'agent', 'parallel', 'phase', 'log',
  source(file).replace('export const meta', 'const meta'))
// Workflows cannot import, so each carries a copy of checkShellArg.
const copy = file => {
  const src = source(file)
  const start = src.indexOf('function checkShellArg(')
  assert.ok(start >= 0, `checkShellArg not found in ${file}`)
  return src.slice(start, src.indexOf('\n}\n', start) + 2)
}

test('the two checkShellArg copies are identical', () => {
  assert.equal(copy('./gated-review.js'), copy('./adversarial-review.js'))
})

test('checkShellArg accepts ordinary ranges and paths and rejects breakouts', () => {
  const check = new Function(`${copy('./adversarial-review.js')}; return checkShellArg`)()
  for (const v of ['main...HEAD', '@{u}...HEAD', 'HEAD@{1}', 'rev^!', 'main HEAD', 'feat/a,b...HEAD',
    'main...HEAD -- *.js :(exclude)vendor', 'main...HEAD -- -dash', 'main {-..-}-output x']) check('diffRange', v)
  for (const v of ['/Users/x/My Project (old)', "/tmp/it's here"]) check('repoDir', v)
  for (const [key, v] of [['diffRange', '--cached'], ['diffRange', 'main --output x'], ['diffRange', "a'b"],
    ['diffRange', '$(id)'], ['diffRange', ['main']], ['repoDir', '/tmp/a"b'], ['repoDir', '/tmp/`id`'],
    ['repoDir', '/tmp/a\\'], ['repoDir', '/tmp/a\nb']]) {
    assert.throws(() => check(key, v), new RegExp(`args\\.${key} is unsafe`), String(v))
  }
})

const base = { artifactType: 'diff', diffRange: 'main...HEAD', focus: 'f', outOfScope: 'o', prDescription: 'p' }
const shared = [
  ['artifactPath', '/tmp/$x', { artifactType: 'spec' }],
  ['skillScriptsDir', '/tmp/$x'],
  ['repoDir', '/tmp/`x`'],
  ['diffRange', 'main "x"'],
]
const childOnly = [['focusFile', '/tmp/$x'], ['outOfScopeFile', '/tmp/$x'], ['prDescriptionFile', '/tmp/$x']]

for (const [file, rows] of [['./adversarial-review.js', [...shared, ...childOnly]], ['./gated-review.js', shared]]) {
  test(`${file}: rejects unsafe args before any dispatch`, async t => {
    const dispatch = () => assert.fail('dispatched')
    for (const [key, value, extra] of rows) {
      await t.test(key, () => assert.rejects(
        workflow(file)({ ...base, ...extra, [key]: value }, dispatch, dispatch, dispatch, () => {}, () => {}),
        new RegExp(`args\\.${key} is unsafe in a shell command`)))
    }
  })
}

// Prompts by agent label; correctness raises one finding so a skeptic runs.
async function prompts(extra) {
  const seen = {}
  await workflow('./adversarial-review.js')({ ...base, ...extra }, undefined, async (prompt, { label }) => {
    seen[label] = prompt
    const findings = [{ objection: 'o', severity: 'major', confidence: 'verified', location: 'l', suggested_fix: 's' }]
    return label === 'lens:correctness' ? { findings, verdict: { ship: false, reason: 'r' } } : null
  }, thunks => Promise.all(thunks.map(f => f().catch(() => null))), () => {}, () => {})
  return seen
}

const external = { skillScriptsDir: '/s', expectedArtifactSha256: 'a'.repeat(64) }

test('every git command quotes each range token', async () => {
  const seen = await prompts({ ...external, specPath: '/spec.md', diffRange: 'main {-..-}-output x' })
  const commands = Object.entries(seen).flatMap(([label, p]) => [...p.matchAll(/git (?:diff|log --format=%B) [^`|]*/g)].map(m => [label, m[0].trim()]))
  for (const label of ['external', 'lens:correctness', 'lens:spec-conformance', 'lens:prose', 'verify:0.0']) {
    assert.ok(commands.some(([l]) => l === label), `no git command for ${label}`)
  }
  for (const [label, command] of commands) assert.match(command, / 'main' '\{-\.\.-\}-output' 'x'$/, label)
})

test('pinnedSha must be hex, and without one the courier targets HEAD', async () => {
  for (const pinnedSha of ['abc', '$(id)0000', 'a'.repeat(65), ['abc1234']]) {
    await assert.rejects(prompts({ pinnedSha }), /args\.pinnedSha must be 7 to 64 hex/, String(pinnedSha))
  }
  for (const [pinnedSha, label] of [['abc1234', 'abc1234'], ['F'.repeat(64), 'F'.repeat(64)], [undefined, 'HEAD']]) {
    assert.ok((await prompts({ ...external, pinnedSha })).external.includes(`--target "main...HEAD @ ${label}"`))
  }
})
