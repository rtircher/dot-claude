// Pure view model for the glance pane: quest log summary JSON in, groups out.
// No I/O and no platform API, so `node --test` can exercise it.

const READY_SHOWN = 5
const OTHER = 'other'

const BADGES = { waiting: 'waiting on you' }
// What each badge means, shown when the pointer is over the row.
const HINTS = {
  active: 'a session is working on this',
  waiting: 'the session needs your reply',
  idle: 'no recent activity',
  remote: 'a session on another machine has this',
}
// Badges that need the user's attention are drawn in the warning color.
const WARN_STATES = new Set(['idle', 'waiting'])

// The goal bar and row divider are SVG on graphical surfaces. Fixed colors
// with partial opacity read on both light and dark themes.
const ACCENT = '#3b82f6'
const TRACK = '#888888'

// Square ends: the image is stretched to the pane's width, which turns rounded ones pointed.
export function barSvg(fraction) {
  const f = Math.min(1, Math.max(0, fraction || 0))
  const fill = Math.round(f * 300)
  return (
    '<svg xmlns="http://www.w3.org/2000/svg" width="300" height="4" viewBox="0 0 300 4" preserveAspectRatio="none">' +
    `<rect width="300" height="4" fill="${TRACK}" fill-opacity="0.25"/>` +
    (fill > 0 ? `<rect width="${fill}" height="4" fill="${ACCENT}"/>` : '') +
    '</svg>'
  )
}

export function ruleSvg(width = 300) {
  return (
    `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="1" viewBox="0 0 ${width} 1" preserveAspectRatio="none">` +
    `<rect width="${width}" height="1" fill="${TRACK}" fill-opacity="0.35"/></svg>`
  )
}

export function textBar(fraction, width = 12) {
  const f = Math.min(1, Math.max(0, fraction || 0))
  const filled = Math.round(f * width)
  return '█'.repeat(filled) + '░'.repeat(width - filled)
}

// The quest a session is working on now.
const currentQuest = (s) => s.chain[s.chain.length - 1]

// One group per unfinished main quest, then "Other quests" for work outside them.
// opts.toggled (id -> open) holds the user's choices, opts.showAll the groups
// listing every ready quest.
function groupsOf(summary, { toggled = new Map(), showAll = new Set() }) {
  const goals = (summary.goals || []).filter((g) => !(g.finished ?? (g.total > 0 && g.done === g.total)))
  const shown = new Set(goals.map((g) => g.id))
  const groupOf = (goal) => (shown.has(goal) ? goal : OTHER)
  let readySeen = false

  return [...goals, { id: OTHER, title: 'Other quests' }].flatMap((g) => {
    const other = g.id === OTHER
    const running = (summary.sessions || [])
      .filter((s) => groupOf(s.goal) === g.id)
      .map((s) => {
        const quest = currentQuest(s)
        return {
          session: s.session,
          id: quest.id,
          title: quest.title,
          label: s.label,
          badge: BADGES[s.state] || s.state,
          hint: HINTS[s.state] || s.state,
          warn: WARN_STATES.has(s.state),
        }
      })
    const ready = (summary.next || []).filter((t) => groupOf(t.goal) === g.id)
    const check = (summary.to_check || [])
      .filter((t) => groupOf(t.goal) === g.id)
      .map(({ id, title, confirm }) => ({ id, title, confirm }))
    if (other && !check.length && !running.length && !ready.length) return []
    const byDefault = check.length > 0 || running.length > 0 || (ready.length > 0 && !readySeen)
    if (ready.length) readySeen = true
    const open = toggled.get(g.id) ?? byDefault
    const progress = other ? null : `${g.done} of ${g.total}`
    const listed = showAll.has(g.id) ? ready : ready.slice(0, READY_SHOWN)
    return {
      id: g.id,
      title: g.title,
      other,
      open,
      fraction: g.total > 0 ? g.done / g.total : 0,
      right: [!open && ready.length ? `${ready.length} ready` : null, progress].filter(Boolean).join(' · '),
      check,
      running,
      ready: listed,
      hidden: ready.length - listed.length,
    }
  })
}

export function renderGlance(summary, opts = {}) {
  const notice =
    summary.fetched === false ? 'The quest log is not fetched yet (remote unreachable). Try again when online.' : null
  const formatError = summary.format_error || null
  return {
    // A too-new log leaves the journal unapplied, which is not the same as being offline.
    unsynced: summary.synced === false && !formatError,
    formatError,
    notice,
    groups: notice ? [] : groupsOf(summary, opts),
    more: !notice && summary.next_more > 0 ? `+${summary.next_more} more ready quests in the full log` : null,
  }
}

const STATUS = {
  todo: 'To do', in_progress: 'In progress', blocked: 'Blocked', to_check: 'To check', done: 'Done', dropped: 'Dropped',
}

export function ticketDetail(t, summary) {
  const goal = (summary?.goals || []).find((g) => g.id === t.goal)
  return {
    id: t.id,
    title: t.title,
    ready: Boolean(t.ready),
    check: t.check || null,
    meta: [t.ready ? 'Ready' : STATUS[t.status] || t.status, goal?.title || t.goal, t.id].filter(Boolean).join(' · '),
    owner: t.owner ? `Owner: ${t.owner.label} (${t.owner.where})` : null,
    parent: t.parent || null,
    notes: (t.log || []).map((e) => ({ text: e.text, date: String(e.at).slice(0, 10) })),
    links: t.links || [],
  }
}

// Reorder buttons, in the order they are drawn.
export const MOVES = [
  { dir: 'top', glyph: '⤒' },
  { dir: 'up', glyph: '↑' },
  { dir: 'down', glyph: '↓' },
  { dir: 'bottom', glyph: '⤓' },
]

export function moveLabel(dir, name) {
  const where = dir === 'top' || dir === 'bottom' ? `to ${dir}` : dir
  return ['Move', name, where].filter(Boolean).join(' ')
}

// CLI args for moving a quest (kind 'quest') or a main quest (kind 'main').
export function moveArgs(kind, id, dir) {
  if (!MOVES.some((m) => m.dir === dir)) throw new Error(`unknown move: ${dir}`)
  return kind === 'main' ? ['main', 'move', id, `--${dir}`] : ['move', id, `--${dir}`]
}

// Arguments for the app's start_session tool. The first line names the quest id,
// which is what lets the prompt through the Encumbrance gate. The title is text
// anyone with the log can write, so it names the session and stays out of the
// prompt, which the new session reads as the user's own words.
export function startArgs(t) {
  if (!/^t-[a-z0-9]{5}$/.test(t.id)) throw new Error(`bad quest id: ${t.id}`)
  return {
    title: String(t.title).replace(/\s+/g, ' ').trim(),
    initiation: 'user_asked',
    context: 'fresh',
    background:
      `The user pressed Start session on quest ${t.id} in this repo's shared quest log. ` +
      'The goal is to finish that quest; its details are in the log.',
    prompt: [
      `Work on quest ${t.id}.`,
      '',
      `Use the quests:log skill. Claim it first with \`quest take ${t.id}\`; if that is refused, stop and tell me who holds it.`,
      `Then read its title, notes and links with \`quest show ${t.id}\` and start the work.`,
    ].join('\n'),
  }
}

const parseJson = (text) => {
  try {
    return JSON.parse(text)
  } catch {
    return null
  }
}

const SESSION_ID_IN_TEXT = /session_id"?\s*[:=]\s*(?:"[^"]+"|(?!null\b|none\b|undefined\b)\w+)/i

function namesSession(text) {
  const data = parseJson(text)
  if (data) return typeof data.session_id === 'string' && data.session_id !== ''
  return SESSION_ID_IN_TEXT.test(text)
}

// The app starts the session at once (session_id) or leaves a card for the user to start.
export function startNote(id, result) {
  const blocks = (result.content || []).map((c) => c.text || '')
  if (result.isError) {
    const why = blocks.join('\n').trim().split('\n')[0]
    return { state: 'failed', text: `Could not start a session: ${why || 'unknown error'}` }
  }
  if (blocks.some(namesSession) || namesSession(JSON.stringify(result.structuredContent ?? null))) {
    return { state: 'started', text: `Session started for ${id}. Look for it in your session list.` }
  }
  return { state: 'card', text: 'Start it from the card in the chat' }
}

export function startFailure(id, err) {
  const why = String(err?.message || err).split('\n')[0]
  return {
    state: 'failed',
    text: `Could not start a session from here (${why}). Open one and say: work on quest ${id}`,
  }
}

// A ready list cut off by the limit proves nothing by absence, so then only a
// claimed quest is known not to be ready.
export function mayBeReady(summary, id) {
  if ((summary.next || []).some((t) => t.id === id)) return true
  return Boolean(summary.next_more) && !(summary.sessions || []).some((s) => currentQuest(s).id === id)
}

// Drop the start feedback of quests that are no longer ready.
export function pruneStarts(starts, summary) {
  for (const [id, s] of starts) {
    if (s.state !== 'starting' && !mayBeReady(summary, id)) starts.delete(id)
  }
}

// A new session takes a moment to claim its quest, which reads as ready until then.
const STARTED_KEPT_MS = 120_000

export function forgetSettledStarts(starts, now) {
  for (const [id, s] of starts) {
    if (s.state === 'starting' || (s.state === 'started' && now - s.at < STARTED_KEPT_MS)) continue
    starts.delete(id)
  }
}

export function fileLink(path) {
  return 'file://' + encodeURI(path).replace(/[()]/g, (c) => '%' + c.charCodeAt(0).toString(16).toUpperCase())
}

// The one-line band above the prompt. Returns null when there is nothing to
// show. Only the next-up title is cut to fit `width`; when fewer than
// BAND_MIN_TITLE cells are left for it, the next-up part is dropped.
const BAND_MIN_TITLE = 8

export function bandText(summary, opts = {}) {
  if (!summary) return null
  if (summary.fetched === false) return 'Quests: not fetched yet (remote unreachable)'
  const n = (summary.sessions || []).length
  const k = (summary.to_check || []).length
  const head = `Quests: ${n ? `${n} in progress` : 'nothing in progress'}${k ? ` · ${k} to check` : ''}`
  const tail = summary.synced === false ? ' · unsynced' : ''
  const first = (summary.next || [])[0]
  if (!first) return `${head} · nothing ready${tail}`
  const lead = ' · next: '
  let title = first.title
  if (opts.width) {
    const room = opts.width - head.length - lead.length - tail.length
    if (room < BAND_MIN_TITLE) return head + tail
    if (title.length > room) title = title.slice(0, room - 1) + '…'
  }
  return head + lead + title + tail
}
