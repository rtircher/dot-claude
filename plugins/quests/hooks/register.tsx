import type { Register } from 'claude-code'

import { renderGlance, textBar, barSvg, ruleSvg, ticketDetail, fileLink, bandText, moveArgs, moveLabel, MOVES, startArgs, startNote, startFailure, mayBeReady, pruneStarts, forgetSettledStarts } from './render.mjs'

const PANE = 'quests-glance'
const POLL_MS = 30_000
// The band above the prompt polls slower and for the whole session.
const BAND_POLL_MS = 60_000
// Cells the band's [ Open ] button and the gap before it take.
const BAND_BUTTON_CELLS = 10
const START_ANSWER_MS = 60_000
const NO_ANSWER = 'No answer from the app yet. Check your session list and the chat before trying again.'

// Pane-local state. Lives for one load of the module; the quest log itself is
// always re-read through the CLI.
let summaryNow: any = null // last good summary
let noQuests = false
let note: string | null = null // stale / busy note shown over the last good view
let sessionId = ''
let detail: any = null // the open quest: ticketDetail's object, or { id, error }
let detailId: string | null = null
// How each start went, by quest id: { state, text }, plus when it was answered.
type Start = { state: string, text: string, at?: number }
const starts = new Map<string, Start>()
const isInFlight = (s?: Start) => s?.state === 'starting' || s?.state === 'started'
let fullLog: string | null = null
// One refresh at a time; a request made during one runs again right after it.
let running: Promise<void> | null = null
let rerun = false
// The CLI's answer to the last move; polls do not clear it, the next user action does.
let moveNote: string | null = null
// Quests whose Confirmed press is still running.
const confirming = new Set<string>()
let timer: { cancel: () => void } | null = null
let bandTimer: { cancel: () => void } | null = null
const toggled = new Map<string, boolean>() // group id -> open, as the user left it
const showAll = new Set<string>() // groups listing every ready quest
let reorder = false

function redraw($: any) {
  $.ui.invalidate('ui.render')
}

async function quest($: any, args: string[]) {
  const cwd = await $.session.cwd()
  return $.process.run([`${$.plugin.root}/bin/quest`, ...args], { cwd, timeoutMs: 20_000 })
}

function refresh($: any): Promise<void> {
  if (running) {
    rerun = true
    return running
  }
  running = (async () => {
    do {
      rerun = false
      await refreshOnce($)
    } while (rerun)
  })().finally(() => { running = null })
  return running
}

async function ensureSession($: any) {
  sessionId = sessionId || (await $.session.id())
  return sessionId
}

async function refreshOnce($: any) {
  let fresh = false
  try {
    await ensureSession($)
    // The band's polls read the full list too, so the pane opens on a complete view.
    const r = await quest($, ['log', '--json', '--next-limit', '100', '--session', sessionId])
    if (r.exitCode === 2) {
      noQuests = true
      summaryNow = null
      note = null
    } else if (r.exitCode === 5) {
      noQuests = false
      note = summaryNow ? 'busy: showing the last view' : 'busy, try again shortly'
    } else if (r.exitCode !== 0) {
      noQuests = false
      const why = (r.stderr || r.stdout || 'quest failed').trim().split('\n')[0]
      note = summaryNow ? `stale: ${why}` : `Quest log unavailable: ${why}`
    } else {
      noQuests = false
      summaryNow = JSON.parse(r.stdout)
      note = null
      fresh = true
    }
  } catch (err: any) {
    const why = String(err?.message || err).split('\n')[0]
    note = summaryNow ? `stale: ${why}` : `Quest log unavailable: ${why}`
  }
  redraw($)
  // Keep an open quest current, so Start session goes away once someone claims it.
  if (timer && detailId) await loadDetail($, detailId)
  // Prune after the detail read: pruning first would let a stale detail offer Start on a claimed quest.
  if (fresh) {
    pruneStarts(starts, summaryNow)
    redraw($)
  }
}

async function openPane($: any) {
  forgetSettledStarts(starts, await $.clock.now())
  await $.ui.open({ id: PANE, title: 'Quest log' })
  // Poll only while the pane is open; ui.close stops it.
  if (!timer) timer = $.clock.every(POLL_MS, () => refresh($))
  void refresh($)
}

// Run a quest command, then re-read the log and show the CLI's one-line answer.
async function runAndNote($: any, args: string[], failLabel: string) {
  let msg: string
  try {
    const r = await quest($, [...args, '--session', await ensureSession($)])
    const line = (r.stdout || r.stderr || 'quest failed').trim().split('\n')[0]
    msg = r.exitCode === 0 ? line : `${failLabel}: ${line}`
  } catch (err: any) {
    msg = `${failLabel}: ${String(err?.message || err).split('\n')[0]}`
  }
  await refresh($)
  moveNote = msg
  redraw($)
}

// The user's confirmation is what finishes a to-check quest. The row on screen can be out of date, so
// --confirm refuses a quest that is no longer to check.
async function confirmDone($: any, id: string) {
  if (confirming.has(id)) return
  confirming.add(id)
  try {
    await runAndNote($, ['done', id, '--confirm'], 'Not confirmed')
  } finally {
    confirming.delete(id)
  }
}

// No `quest take` here: the new session claims the quest, so this one never holds it.
// Nothing may be awaited before the call: the app starts at once only right after a press.
async function startSession($: any, t: { id: string, title: string }) {
  if (isInFlight(starts.get(t.id))) return
  const mine: Start = { state: 'starting', text: 'Starting...' }
  starts.set(t.id, mine)
  redraw($)
  // An async function runs up to its first await at once, so the call is made within the press.
  const answer = (async () => startNote(t.id, await $.mcp.call('ccd_session', 'start_session', startArgs(t))))()
    .catch((err: any) => startFailure(t.id, err))
  const giveUp = $.clock.after(START_ANSWER_MS, () => {
    starts.set(t.id, { state: 'failed', text: NO_ANSWER })
    redraw($)
  })
  const note: Start = await answer
  giveUp.cancel()
  const at = await $.clock.now()
  // A late answer replaces the timeout note, but only a started session outranks a newer press.
  const current = starts.get(t.id)
  if (note.state !== 'started' && current !== mine && isInFlight(current)) return
  starts.set(t.id, { ...note, at })
  redraw($)
}

// The user may navigate away mid-read, so a late answer is dropped. A failed re-read keeps what is on screen.
async function loadDetail($: any, id: string) {
  let q: any = null
  try {
    const r = await quest($, ['show', id, '--json', '--session', await ensureSession($)])
    if (r.exitCode === 0) q = JSON.parse(r.stdout)
  } catch {
    q = null
  }
  if (detailId !== id) return
  if (q) detail = ticketDetail(q, summaryNow)
  else if (detail?.id !== id) detail = { id, error: `Could not load ${id}` }
  else {
    detail.ready = detail.ready && Boolean(summaryNow) && mayBeReady(summaryNow, id)
    if (!(summaryNow?.to_check || []).some((t: any) => t.id === id)) detail.check = null
  }
  redraw($)
}

async function showTicket($: any, id: string) {
  detailId = id
  moveNote = null
  await loadDetail($, id)
}

async function openFull($: any) {
  try {
    const r = await quest($, ['html', '--json'])
    const path = r.exitCode === 0 ? JSON.parse(r.stdout).path : null
    fullLog = path ? `[Open the full quest log](${fileLink(path)})` : 'Could not build the full quest log page.'
  } catch {
    fullLog = 'Could not build the full quest log page.'
  }
  redraw($)
}

export const register: Register = on => {
  on('session.start', async ($, e, next) => {
    // Feed the band first, so a refused command cannot leave it empty; the
    // refresh is never awaited, so the prompt is not held up.
    if (!bandTimer) bandTimer = $.clock.every(BAND_POLL_MS, () => refresh($))
    void refresh($)
    await $.command.register({ name: 'quests', description: 'Show the quest log at a glance in a pane' })
    return next(e)
  })

  on('ui.close', async ($, e, next) => {
    if (e.id === PANE && timer) {
      timer.cancel()
      timer = null
    }
    return next(e)
  })

  on('command.run', { command: 'quests' }, async $ => {
    await openPane($)
    return { text: 'Quest log pane opened.' }
  })

  on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
    // Hidden in a repo without a quest log, before the first summary, and while a
    // survey holds the band.
    if (e.props.hasSurvey || noQuests) return next(e)
    const width = Math.max(0, e.props.bodyColumns - BAND_BUTTON_CELLS)
    const text = bandText(summaryNow, { width })
    if (!text) return next(e)
    const { Box, Text, Button } = $.ui.resolve(e) as any
    return (
      <Box flexDirection="row" gap={1}>
        <Text dimColor wrap="truncate-end">{text}</Text>
        <Button key="quests-open" label="Open" onPress={() => openPane($)} />
      </Box>
    )
  })

  on('ui.render', { component: 'Pane', requestId: PANE }, async ($, e) => {
    const { Box, Text, Button, Markdown, Svg } = $.ui.resolve(e) as any
    // Graphical surfaces (desktop, mobile) take type sizes, weights and SVG;
    // the terminal gets text bars and bold, which every engine accepts.
    const gfx = e.surface !== 'terminal' && Boolean(Svg)
    const small = gfx ? { size: 'caption' } : {}
    const note2 = gfx ? { size: 'footnote' } : {}
    const count = gfx ? { size: 'footnote', tabular: true } : {}
    const strong = gfx ? { weight: 'semibold' } : { bold: true }
    const titleStyle = gfx ? { size: 'heading', weight: 'semibold' } : { bold: true }
    const rule = (key: string) => gfx && <Svg key={key} source={ruleSvg()} alt="" height={1} />

    // Feedback must not be missed.
    const feedback = (key: string, s: Start) => (
      <Text key={key} {...strong} color={s.state === 'failed' ? 'warning' : 'suggestion'}>
        {s.state === 'started' ? `✓ ${s.text}` : s.text}
      </Text>
    )

    const hoverHint = (text: string) => (
      <Box display="none" hover={{ display: 'flex' }}><Text {...small} dimColor>{text}</Text></Box>
    )

    const moveButtons = (kind: 'quest' | 'main', id: string, key: string, name?: string) =>
      MOVES.map(m => (
        <Button key={`${key}-${m.dir}`} label={moveLabel(m.dir, name)} onPress={() => runAndNote($, moveArgs(kind, id, m.dir), 'Move failed')}>
          <Text>{m.glyph}</Text>
        </Button>
      ))

    const confirmButton = (id: string, title: string) => (
      <Button key={`confirm-${id}`} label={`Confirmed: ${title}`} onPress={() => confirmDone($, id)}>
        <Text>Confirmed</Text>
      </Button>
    )

    if (noQuests) return <Text dimColor>No quest log for this repo. Ask Claude to set up quests.</Text>
    if (!summaryNow) return <Text dimColor>{note || 'Loading the quest log...'}</Text>

    if (detail) {
      const d = detail
      const start = starts.get(d.id)
      return (
        <Box flexDirection="column" gap={1}>
          <Box flexDirection="row">
            <Button key="back" plain dimColor label="‹ All quests" onPress={() => { detail = null; detailId = null; moveNote = null; redraw($) }} />
          </Box>
          <Box flexDirection="column">
            <Text {...titleStyle}>{d.error || d.title}</Text>
            {d.meta && <Text {...note2} dimColor>{d.meta}</Text>}
            {d.owner && <Text {...note2} dimColor>{d.owner}</Text>}
          </Box>
          {d.parent && (
            <Box flexDirection="row">
              <Button key="parent" plain label={`Side quest of ${d.parent}`} onPress={() => showTicket($, d.parent)} />
            </Box>
          )}
          {d.check && (
            <Box flexDirection="column">
              <Text {...note2} color="warning">{d.check}</Text>
              <Box flexDirection="row">{confirmButton(d.id, d.title)}</Box>
            </Box>
          )}
          {start && feedback('start-note', start)}
          {d.ready && !isInFlight(start) && (
            <Box flexDirection="row">
              <Button key="start-session" variant="primary" onPress={() => startSession($, d)}>Start session</Button>
            </Box>
          )}
          {d.notes?.length > 0 && (
            <Box flexDirection="column" gap={1}>
              <Text {...strong}>Notes</Text>
              {d.notes.map((n: any, i: number) => (
                <Box key={`note-${i}`} flexDirection="column">
                  <Text {...note2}>{n.text}</Text>
                  <Text {...small} dimColor>{n.date}</Text>
                </Box>
              ))}
            </Box>
          )}
          {d.links?.length > 0 && (
            <Box flexDirection="column">
              <Text {...strong}>Links</Text>
              {d.links.map((l: string, i: number) => <Text key={`link-${i}`} {...note2}>{l}</Text>)}
            </Box>
          )}
          <Box flexDirection="row" gap={1}>
            <Text {...note2} dimColor>Order in main quest</Text>
            {moveButtons('quest', d.id, 'mv')}
          </Box>
          {moveNote && <Text {...note2} dimColor>{moveNote}</Text>}
        </Box>
      )
    }

    const vm = renderGlance(summaryNow, { toggled, showAll })
    const canReorder = vm.groups.some(g => !g.other)
    // With no main quest shown there is no button to leave reorder mode.
    const reordering = reorder && canReorder

    const toggleGroup = (id: string, open: boolean) => {
      moveNote = null
      toggled.set(id, !open)
      redraw($)
    }

    const runningRow = (r: any) => (
      <Box key={`s-${r.session}`} flexDirection="row" gap={1}>
        <Text color={r.warn ? 'warning' : 'suggestion'}>●</Text>
        <Box flexDirection="column" flexGrow={1} flexShrink={1} minWidth={0}>
          <Button key={`c-${r.session}-${r.id}`} plain label={r.title} onPress={() => showTicket($, r.id)} />
          {/* App surfaces inset a Button's text by about a cell; the caption lines up with it. */}
          <Box paddingLeft={gfx ? 1 : 0}><Text {...small} dimColor>{r.label}</Text></Box>
        </Box>
        <Box flexShrink={0}>
          <Box flexDirection="row" gap={1}>
            {hoverHint(r.hint)}
            {r.warn
              ? <Text {...small} color="warning">{r.badge}</Text>
              : <Text {...small} dimColor>{r.badge}</Text>}
          </Box>
        </Box>
      </Box>
    )

    const startButton = (t: any) => {
      const label = starts.get(t.id)?.state === 'failed'
        ? `Try again: start a session on ${t.title}`
        : `Start a session on: ${t.title}`
      // U+25BA, unlike U+25B6, has no emoji form, so it needs no variation selector.
      return (
        <Button key={`start-${t.id}`} {...(gfx ? {} : { plain: true })} label={label} onPress={() => startSession($, t)}>
          {gfx ? <Text>►</Text> : <Text color="suggestion"> ► </Text>}
        </Button>
      )
    }

    const readyRow = (t: any) => {
      const start = starts.get(t.id)
      return (
        <Box key={`r-${t.id}`} flexDirection="row" gap={1}>
          <Box flexDirection="column" flexGrow={1} flexShrink={1} minWidth={0}>
            <Button key={`n-${t.id}`} plain label={t.title} onPress={() => showTicket($, t.id)} />
            {(start?.state === 'card' || start?.state === 'failed') && (
              <Box paddingLeft={gfx ? 1 : 0}>{feedback(`f-${t.id}`, start)}</Box>
            )}
          </Box>
          <Box flexDirection="row" flexShrink={0} gap={1}>
            {!isInFlight(start) && hoverHint('Start a session')}
            {start?.state === 'starting' ? <Text {...strong}>{start.text}</Text>
              : start?.state === 'started' ? <Text {...strong} color="suggestion">✓ Started</Text>
                : startButton(t)}
          </Box>
        </Box>
      )
    }

    const checkRow = (c: any) => (
      <Box key={`k-${c.id}`} flexDirection="row" gap={1}>
        <Text color="warning">●</Text>
        <Box flexDirection="column" flexGrow={1} flexShrink={1} minWidth={0}>
          <Button key={`kn-${c.id}`} plain label={c.title} onPress={() => showTicket($, c.id)} />
          <Box paddingLeft={gfx ? 1 : 0}><Text {...small} color="warning">{c.confirm}</Text></Box>
        </Box>
        <Box flexShrink={0}>{confirmButton(c.id, c.title)}</Box>
      </Box>
    )

    const group = (g: any) => {
      const rows = [...g.check.map(checkRow), ...g.running.map(runningRow), ...g.ready.map(readyRow)]
      return (
        <Box key={`g-${g.id}`} flexDirection="column" gap={gfx ? 'sm' : 0}>
          <Box flexDirection="row" justifyContent="space-between" gap={1}>
            <Box flexGrow={1} flexShrink={1} minWidth={0}>
              <Button key={`goal-${g.id}`} plain label={`${g.title}, ${g.open ? 'open' : 'closed'}`} onPress={() => toggleGroup(g.id, g.open)}>
                <Text {...strong}>{g.open ? '▾' : '▸'} {g.title}</Text>
              </Button>
            </Box>
            <Box flexShrink={0}>
              <Text {...count} dimColor>{g.right}</Text>
            </Box>
          </Box>
          {!g.other && (gfx
            ? <Svg source={barSvg(g.fraction)} alt={`${g.title}: ${Math.round(g.fraction * 100)}% done`} height={4} />
            : <Text color="suggestion">{textBar(g.fraction)}</Text>)}
          {!g.other && reordering && (
            <Box flexDirection="row" gap={1}>
              {moveButtons('main', g.id, `gm-${g.id}`, g.title)}
            </Box>
          )}
          {g.open && !reordering && (
            <Box key={`rows-${g.id}`} flexDirection="column" gap={gfx ? 1 : 0} paddingLeft={gfx ? 0 : 2}>
              {rows.flatMap((row, i) => (i > 0 ? [rule(`rule-${g.id}-${i}`), row] : [row]))}
              {rows.length === 0 && <Text {...note2} dimColor>No ready quests</Text>}
              {g.hidden > 0 && (
                <Box flexDirection="row">
                  <Button key={`more-${g.id}`} plain dimColor label={`Show ${g.hidden} more`} onPress={() => { showAll.add(g.id); redraw($) }} />
                </Box>
              )}
            </Box>
          )}
        </Box>
      )
    }

    return (
      <Box flexDirection="column" gap={gfx ? 2 : 1}>
        {(note || moveNote || vm.formatError || vm.notice || vm.unsynced) && (
          <Box flexDirection="column">
            {note && <Text {...note2} dimColor>{note}</Text>}
            {moveNote && <Text {...note2} dimColor>{moveNote}</Text>}
            {vm.formatError && <Text {...note2} color="warning">{vm.formatError}</Text>}
            {vm.notice && <Text {...note2} dimColor>{vm.notice}</Text>}
            {vm.unsynced && !vm.notice && <Text {...note2} color="warning">unsynced: showing the last known quest log</Text>}
          </Box>
        )}
        {vm.groups.map(group)}
        {vm.more && <Text {...note2} dimColor>{vm.more}</Text>}
        <Box flexDirection="column" gap={1}>
          <Box flexDirection="row" gap={3}>
            <Button key="full" plain dimColor label="Open the full log" onPress={() => openFull($)} />
            {canReorder && (
              <Button key="reorder" plain dimColor label={reorder ? 'Done reordering' : 'Reorder main quests'} onPress={() => { reorder = !reorder; moveNote = null; redraw($) }} />
            )}
          </Box>
          {fullLog && <Markdown text={fullLog} />}
        </Box>
      </Box>
    )
  })
}
