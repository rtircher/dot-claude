import { createHash } from 'node:crypto'
import { execFileSync } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { pathToFileURL } from 'node:url'

const hash = data => createHash('sha256').update(data).digest('hex')

// Detect transcription errors when the shell agent copies the command.
function checksum(encoded) {
  let value = 2166136261
  for (const c of encoded.toLowerCase()) value = Math.imul(value ^ c.charCodeAt(0), 16777619)
  return (value >>> 0).toString(16).padStart(8, '0')
}

export function readInput() {
  const encoded = readFileSync(0, 'utf8').trim()
  if (!/^(?:[0-9a-f]{2})+$/i.test(encoded) || (process.argv[3] && checksum(encoded) !== process.argv[3])) {
    throw Error('invalid_payload')
  }
  return JSON.parse(Buffer.from(encoded, 'hex').toString('utf8'))
}

export function pin(art) {
  if (art.artifactType !== 'diff') return { digest: hash(readFileSync(art.artifactPath)), head: '' }
  const git = (...args) => execFileSync('git', args, { cwd: art.repoDir, timeout: 3000, maxBuffer: 64 * 1024 * 1024 })
  const head = git('rev-parse', 'HEAD').toString().trim()
  const range = art.diffRange || ''
  if (range && (!/^[\w./~^@+-]+$/.test(range) || range.startsWith('-'))) throw Error('unsupported_range')
  const bytes = range ? git('diff', range) : git('diff')
  if (git('rev-parse', 'HEAD').toString().trim() !== head) throw Error('head moved')
  return { digest: hash(bytes), head }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  try {
    if (process.argv[2] !== 'pin' || !process.argv[3]) throw Error('invalid_payload')
    console.log(JSON.stringify(pin(readInput())))
  } catch (error) {
    console.log(JSON.stringify({ error: error.message === 'unsupported_range' ? error.message : 'pin_failed' }))
  }
}
