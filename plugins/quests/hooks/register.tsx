import type { Register } from 'claude-code'

import { renderGlance, textBar, barSvg, ruleSvg, ticketDetail, goalTickets, fileLink, bandText, moveArgs, MOVES, startArgs, startNote } from './render.mjs'

const PANE = 'quests-glance'
const POLL_MS = 30_000
// The band above the prompt polls slower and for the whole session.
const BAND_POLL_MS = 60_000
// Cells the band's [ Open ] button and the gap before it take.
const BAND_BUTTON_CELLS = 10

// Pane-local state. Lives for one load of the module; the quest log itself is
// always re-read through the CLI.
let summaryNow: any = null // last good summary
let noQuests = false
let note: string | null = null // stale / busy note shown over the last good view
let sessionId = ''
let detail: string[] | null = null
let detailId: string | null = null
let detailQuest: any = null
// The quest a session was started for from this detail view: its button stays
// hidden until the quest is opened again, since the claim shows up only later.
let startedId: string | null = null
// How the last start went, drawn in the button's place.
let startMsg: { text: string, failed: boolean } | null = null
let fullLog: string | null = null
// One refresh at a time; a request made during one runs again right after it.
let running: Promise<void> | null = null
let rerun = false
// The CLI's answer to the last move; polls do not clear it, the next user action does.
let moveNote: string | null = null
let timer: { cancel: () => void } | null = null
let bandTimer: { cancel: () => void } | null = null
const expanded = new Set<string>()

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
  try {
    await ensureSession($)
    // Goals are expanded from the full ready list; otherwise the default 5.
    const limit = expanded.size > 0 ? '100' : '5'
    const r = await quest($, ['log', '--json', '--next-limit', limit, '--session', sessionId])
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
    }
  } catch (err: any) {
    const why = String(err?.message || err).split('\n')[0]
    note = summaryNow ? `stale: ${why}` : `Quest log unavailable: ${why}`
  }
  redraw($)
  // Keep an open quest current, so Start session goes away once someone claims it.
  if (timer && detailId) await loadDetail($, detailId)
}

async function openPane($: any) {
  await $.ui.open({ id: PANE, title: 'Quest log' })
  // Poll only while the pane is open; ui.close stops it.
  if (!timer) timer = $.clock.every(POLL_MS, () => refresh($))
  void refresh($)
}

// Move a quest or main quest, then re-read the log and show the CLI's one-line answer.
async function moveItem($: any, kind: 'quest' | 'main', id: string, dir: string) {
  let msg: string
  try {
    const r = await quest($, [...moveArgs(kind, id, dir), '--session', await ensureSession($)])
    const line = (r.stdout || r.stderr || 'quest failed').trim().split('\n')[0]
    msg = r.exitCode === 0 ? line : `Move failed: ${line}`
  } catch (err: any) {
    msg = `Move failed: ${String(err?.message || err).split('\n')[0]}`
  }
  await refresh($)
  moveNote = msg
  redraw($)
}

// No `quest take` here: the new session claims the quest, so this one never holds it.
async function startSession($: any, t: any) {
  if (!t || startedId === t.id) return
  startedId = t.id
  startMsg = { text: 'Starting a session...', failed: false }
  redraw($)
  let msg: string
  let failed = false
  try {
    const r = await $.mcp.call('ccd_session', 'start_session', startArgs(t))
    failed = r.isError
    msg = startNote(t.id, r)
  } catch (err: any) {
    failed = true
    const why = String(err?.message || err).split('\n')[0]
    msg = `Could not start a session from here (${why}). Open one and say: work on quest ${t.id}`
  }
  if (failed && startedId === t.id) startedId = null
  // The user may have left this quest while the app was answering.
  if (detailId === t.id) startMsg = { text: msg, failed }
  else moveNote = msg
  redraw($)
}

// Read the open quest. An answer for a quest no longer on screen is dropped.
async function loadDetail($: any, id: string) {
  let q: any = null
  try {
    const r = await quest($, ['show', id, '--json', '--session', await ensureSession($)])
    if (r.exitCode === 0) q = JSON.parse(r.stdout)
  } catch {
    q = null
  }
  if (detailId !== id) return
  if (q) {
    detailQuest = q
    detail = ticketDetail(q)
  } else if (!detailQuest) {
    detail = [`Could not load ${id}`]
  }
  redraw($)
}

async function showTicket($: any, id: string) {
  detailId = id
  detailQuest = null
  startedId = null
  startMsg = null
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
    const heading = (key: string, text: string) => (
      <Text key={key} {...small} {...strong} dimColor>{text}</Text>
    )
    const rule = (key: string) => gfx && <Svg key={key} source={ruleSvg()} alt="" height={1} />

    if (noQuests) return <Text dimColor>No quest log for this repo. Ask Claude to set up quests.</Text>
    if (!summaryNow) return <Text dimColor>{note || 'Loading the quest log...'}</Text>

    const summary = summaryNow
    const vm = renderGlance(summary, { currentSession: sessionId })

    if (detail) {
      const [head, ...rest] = detail
      return (
        <Box flexDirection="column" gap={1}>
          <Button key="back" onPress={() => { detail = null; detailId = null; moveNote = null; redraw($) }}>Back</Button>
          <Text {...strong}>{head}</Text>
          {startMsg && <Text {...strong} color={startMsg.failed ? 'warning' : 'suggestion'}>{startMsg.text}</Text>}
          {detailQuest?.ready && startedId !== detailId && (
            <Box flexDirection="row">
              <Button key="start-session" variant="primary" onPress={() => startSession($, detailQuest)}>Start session</Button>
            </Box>
          )}
          {detailId && (
            <Box flexDirection="row" gap={1}>
              {MOVES.map(m => (
                <Button key={`mv-${m.dir}`} onPress={() => moveItem($, 'quest', detailId!, m.dir)}>{m.label}</Button>
              ))}
            </Box>
          )}
          {moveNote && <Text {...note2} dimColor>{moveNote}</Text>}
          <Box flexDirection="column">
            {rest.map((l, i) => <Text key={`d${i}`} {...note2} dimColor={l.startsWith('  ')}>{l}</Text>)}
          </Box>
        </Box>
      )
    }

    const toggleGoal = (id: string) => {
      moveNote = null
      expanded.has(id) ? expanded.delete(id) : expanded.add(id)
      redraw($)
      void refresh($)
    }

    return (
      <Box flexDirection="column" gap={2}>
        {(note || moveNote || vm.formatError || vm.notice || vm.unsynced) && (
          <Box flexDirection="column">
            {note && <Text {...note2} dimColor>{note}</Text>}
            {moveNote && <Text {...note2} dimColor>{moveNote}</Text>}
            {vm.formatError && <Text {...note2} color="warning">{vm.formatError}</Text>}
            {vm.notice && <Text {...note2} dimColor>{vm.notice}</Text>}
            {vm.unsynced && !vm.notice && <Text {...note2} color="warning">unsynced: showing the last known quest log</Text>}
          </Box>
        )}
        {vm.sections.map(sec => {
          if (sec.kind === 'project') {
            return (
              <Box key="project" flexDirection="column" gap={1}>
                {heading('project-h', sec.heading)}
                {sec.bars.map(b => (
                  <Box key={`g-${b.id}`} flexDirection="column">
                    <Box flexDirection="row" justifyContent="space-between" gap={1}>
                      <Box flexGrow={1} flexShrink={1} minWidth={0}>
                        <Button key={`goal-${b.id}`} plain label={b.title} onPress={() => toggleGoal(b.id)} />
                      </Box>
                      <Box flexShrink={0}>
                        <Text {...count} dimColor>{b.label}</Text>
                      </Box>
                    </Box>
                    {gfx
                      ? <Svg source={barSvg(b.fraction)} alt={`${b.title}: ${b.label} done`} height={6} />
                      : <Text color="suggestion">{textBar(b.fraction)}</Text>}
                    {expanded.has(b.id) && (
                      <Box flexDirection="column" paddingLeft={2} marginTop={1}>
                        <Box flexDirection="row" gap={1}>
                          <Text {...note2} dimColor>Move main quest:</Text>
                          {MOVES.map(m => (
                            <Button key={`gm-${b.id}-${m.dir}`} plain dimColor label={m.label} onPress={() => moveItem($, 'main', b.id, m.dir)} />
                          ))}
                        </Box>
                        {goalTickets(summary, b.id).length === 0
                          ? <Text {...note2} dimColor>no ready quests in this main quest</Text>
                          : goalTickets(summary, b.id).map((t: any) => (
                              <Button key={`gt-${t.id}`} plain dimColor label={t.title} onPress={() => showTicket($, t.id)} />
                            ))}
                      </Box>
                    )}
                  </Box>
                ))}
              </Box>
            )
          }
          if (sec.kind === 'sessions') {
            return (
              <Box key="sessions" flexDirection="column" gap={1}>
                {heading('sessions-h', sec.heading)}
                {sec.sessions.map((s, si) => (
                  <Box key={`s-${s.session}`} flexDirection="column" gap={1}>
                    {si > 0 && rule(`sr-${s.session}`)}
                    <Box flexDirection="row" justifyContent="space-between" gap={1}>
                      <Text {...small} {...strong} color="suggestion">{s.label}</Text>
                      {s.warn
                        ? <Text {...small} color="warning">{s.badge}</Text>
                        : <Text {...small} dimColor>{s.badge}</Text>}
                    </Box>
                    <Box flexDirection="row" gap={1}>
                      <Box width={1} backgroundColor="suggestion" />
                      <Box flexDirection="column">
                        {s.chain.map(c =>
                          gfx && c.current
                            ? (
                                <Button key={`c-${s.session}-${c.id}`} plain label={c.text} onPress={() => showTicket($, c.id)}>
                                  <Text weight="semibold">{c.text}</Text>
                                </Button>
                              )
                            : <Button key={`c-${s.session}-${c.id}`} plain dimColor={c.muted} label={c.text} onPress={() => showTicket($, c.id)} />,
                        )}
                      </Box>
                    </Box>
                  </Box>
                ))}
              </Box>
            )
          }
          return (
            <Box key="next" flexDirection="column" gap={1}>
              {heading('next-h', sec.heading)}
              {sec.items.map((t, i) => (
                <Box key={`n-${t.id}`} flexDirection="column" gap={1}>
                  {i > 0 && rule(`nr-${t.id}`)}
                  <Button key={`nb-${t.id}`} plain label={t.title} onPress={() => showTicket($, t.id)} />
                </Box>
              ))}
              {sec.more && rule('nr-more')}
              {sec.more && <Text {...note2} dimColor>{sec.more}</Text>}
            </Box>
          )
        })}
        <Box flexDirection="column" gap={1}>
          <Box flexDirection="row">
            <Button key="full" onPress={() => openFull($)}>Full quest log</Button>
          </Box>
          {fullLog && <Markdown text={fullLog} />}
        </Box>
      </Box>
    )
  })
}
