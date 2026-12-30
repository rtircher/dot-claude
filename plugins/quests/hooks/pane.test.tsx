import { expect, mock, test } from 'claude-code/testing'

const PANE = {
  plugin: 'quests',
  component: 'Pane',
  requestId: 'quests-glance',
  props: {
    title: 'Quest log',
    isFocused: false,
    bodyColumns: 40,
    placement: 'dock',
    scroll: { offset: 0, bodyRows: 40 },
    view: {},
  },
} as const

const SURFACES = ['terminal', 'desktop', 'vscode', 'mobile'] as const

const running = (session: string, state: string, id: string) => (
  { session, label: `label-${session}`, state, goal: 'g-1', chain: [{ id, title: `Quest ${id}` }] }
)

const SUMMARY = {
  repo: 'example/project',
  synced: true,
  goals: [
    { id: 'g-1', title: 'Launch checkout', done: 7, total: 12 },
    { id: 'g-2', title: 'Set up backups', done: 0, total: 6 },
  ],
  sessions: [running('s1', 'active', 't-cc001'), running('s2', 'waiting', 't-cc002')],
  next: [
    { id: 't-aa001', title: 'Add a refund endpoint', goal: 'g-1' },
    { id: 't-aa002', title: 'Retry failed webhooks', goal: 'g-1' },
    ...[1, 2, 3, 4, 5, 6].map(n => ({ id: `t-bb00${n}`, title: `Back up volume ${n}`, goal: 'g-2' })),
    { id: 't-dd001', title: 'Loose end', goal: null },
  ],
  next_more: 0,
}

const without = (id: string) => ({ ...SUMMARY, next: SUMMARY.next.filter(t => t.id !== id) })

const RESULTS = {
  started: { isError: false, content: [{ type: 'text', text: '{"session_id":"session_01"}' }] },
  card: { isError: false, content: [{ type: 'text', text: '{"task_id":"task_01"}' }] },
  failed: { isError: true, content: [{ type: 'text', text: 'Not allowed here' }] },
}

const FEEDBACK = {
  started: /✓ Started/,
  card: /Start it from the card in the chat/,
  failed: /Could not start a session: Not allowed here/,
}

const QUEST = {
  id: 't-aa001', title: 'Add a refund endpoint', status: 'todo', ready: true, goal: 'g-1', parent: 't-bb002',
  owner: null, links: ['https://example.invalid/x'], log: [{ at: '2026-01-01T00:00:00Z', text: 'created' }],
}

const reopen = ($: any) => $.command.run({ command: 'quests', args: '' })

// Stands in for the engine and the quest CLI. `world` is what they answer with.
async function boot($: any, on: any, result: unknown) {
  const calls: any[] = []
  const clock = mock.clock(on)
  const world = {
    summary: SUMMARY as any,
    showExit: 0,
    limits: [] as string[],
    answer: async () => result,
    quest: QUEST as any,
    runs: [] as string[][],
    done: async () => ({ exitCode: 0, stdout: 'Done t-cc009', stderr: '' }),
  }
  on('command.register', () => ({ value: { command: 'quests' } }))
  on('ui.open', () => ({ value: { isPlaced: true } }))
  on('session.start', (_: any, e: any) => ({ cwd: e.cwd }))
  on('session.id', () => ({ value: 'me' }))
  on('session.cwd', () => ({ value: '/repo' }))
  on('process.run', async (_: any, e: any) => {
    if (e.argv[1] === 'done') {
      world.runs.push(e.argv.slice(1))
      return { value: await world.done() }
    }
    const show = e.argv[1] === 'show'
    if (e.argv[1] === 'log') world.limits.push(e.argv[e.argv.indexOf('--next-limit') + 1])
    return { value: { exitCode: show ? world.showExit : 0, stdout: JSON.stringify(show ? world.quest : world.summary), stderr: '' } }
  })
  on('mcp.call', async (_: any, e: any) => {
    calls.push(e)
    return { value: await world.answer() }
  })
  await $.session.start({ cwd: '/repo', surface: 'desktop', isInteractive: true })
  return { calls, clock, world }
}

async function openPane($: any, surface: typeof SURFACES[number] = 'desktop') {
  const ui = await $.ui.mount({ ...PANE, surface })
  await reopen($)
  await ui.redraw()
  return ui
}

test('every row kind draws, with bare glyph icon buttons, and reordering hides the quests until it is done', async ($, on) => {
  await boot($, on, RESULTS.card)

  for (const surface of SURFACES) {
    const ui = await openPane($, surface)

    const active = (await ui.find({ key: 's-s1' }))?.text
    expect(active).toContain('active')
    expect(active).toContain('a session is working on this')
    const waiting = (await ui.find({ key: 's-s2' }))?.text
    expect(waiting).toContain('waiting on you')
    expect(waiting).toContain('the session needs your reply')
    expect((await ui.find({ key: 'goal-g-2' }))?.props.label).toBe('Set up backups, closed')
    expect((await ui.find({ key: 'goal-other' }))?.props.label).toBe('Other quests, closed')

    // How an app picks a Button's label or its children is only checkable in the app.
    const start = await ui.find({ key: 'start-t-aa001' })
    if (surface === 'terminal') expect(start?.text.trim()).toBe('►')
    else {
      expect(start?.text).toBe('►')
      expect(start?.props.plain).not.toBe(true)
    }

    await ui.press({ key: 'reorder' })
    const top = await ui.find({ key: 'gm-g-1-top' })
    expect(top?.text).toBe('⤒')
    expect(top?.props.label).toBe('Move Launch checkout to top')
    if (surface !== 'terminal') expect(top?.props.plain).not.toBe(true)
    expect(await ui.find({ key: 'r-t-aa001' })).toBeUndefined()

    await ui.press({ key: 'reorder' })
    expect(await ui.find({ key: 'gm-g-1-top' })).toBeUndefined()
    expect((await ui.find({ key: 'r-t-aa001' }))?.text).toContain('►')

    await ui.press({ key: 'goal-g-2' })
    // "Show more" stays pressed for the rest of the pane's life.
    if (surface === SURFACES[0]) {
      expect(await ui.find({ key: 'r-t-bb006' })).toBeUndefined()
      await ui.press({ key: 'more-g-2' })
    }
    expect(await ui.find({ key: 'r-t-bb006' })).toBeDefined()
    // Toggle back, so the next surface starts closed.
    await ui.press({ key: 'goal-g-2' })
    await ui.unmount()
  }
})

test('reorder mode ends when no main quest is left to reorder', async ($, on) => {
  const { clock, world } = await boot($, on, RESULTS.card)
  const ui = await openPane($)

  await ui.press({ key: 'reorder' })
  world.summary = { ...SUMMARY, goals: [], sessions: [] }
  await clock.advance(30_000)
  await ui.redraw()
  expect(await ui.find({ key: 'r-t-aa001' })).toBeDefined()
  await ui.unmount()
})

test('a second press while a start is in flight does nothing, and the title stays out of the prompt', async ($, on) => {
  const { calls } = await boot($, on, RESULTS.started)
  const ui = await openPane($)

  await Promise.all([ui.press({ key: 'start-t-aa001' }), ui.press({ key: 'start-t-aa001' })].map(p => p.catch(() => {})))
  expect(calls).toHaveLength(1)
  expect(JSON.stringify(calls[0])).toContain('start_session')
  expect(calls[0].args.prompt).toContain('t-aa001')
  expect(calls[0].args.prompt).not.toContain('refund')
  await ui.unmount()
})

test('the detail view draws on every surface', async ($, on) => {
  await boot($, on, RESULTS.card)

  for (const surface of SURFACES) {
    const ui = await openPane($, surface)

    await ui.press({ key: 'n-t-aa001' })
    expect(await ui.find({ type: 'Text', text: 'Ready · Launch checkout · t-aa001' })).toBeDefined()
    expect((await ui.find({ key: 'parent' }))?.props.label).toBe('Side quest of t-bb002')
    expect((await ui.find({ key: 'mv-up' }))?.props.label).toBe('Move up')
    await ui.press({ key: 'start-session' })
    expect(await ui.find({ type: 'Text', text: /Start it from the card/ })).toBeDefined()
    await ui.press({ key: 'back' })
    await ui.unmount()
  }
})

test('a failed re-read of the open quest does not offer Start once the quest is no longer ready', async ($, on) => {
  const { clock, world } = await boot($, on, RESULTS.card)
  const ui = await openPane($)
  await ui.press({ key: 'n-t-aa001' })
  expect(await ui.find({ key: 'start-session' })).toBeDefined()

  world.showExit = 5
  world.summary = without('t-aa001')
  await clock.advance(30_000)
  await ui.redraw()
  expect(await ui.find({ key: 'start-session' })).toBeUndefined()
  expect(await ui.find({ type: 'Text', text: 'Add a refund endpoint' })).toBeDefined()
  await ui.unmount()
})

for (const outcome of ['started', 'card', 'failed'] as const) {
  test(`starting from a ready row shows "${outcome}" on that row only`, async ($, on) => {
    const { calls, clock } = await boot($, on, RESULTS[outcome])

    for (const surface of SURFACES) {
      // Past the time a started quest is remembered, so reopening forgets the last surface's feedback.
      await clock.advance(120_000)
      const ui = await openPane($, surface)

      const button = await ui.find({ key: 'start-t-aa001' })
      expect(button?.props.label).toBe('Start a session on: Add a refund endpoint')

      calls.length = 0
      await ui.press({ key: 'start-t-aa001' })
      expect(calls).toHaveLength(1)

      const row = await ui.find({ key: 'r-t-aa001' })
      const other = await ui.find({ key: 'r-t-aa002' })
      expect(row?.text).toMatch(FEEDBACK[outcome])
      expect(other?.text).not.toMatch(FEEDBACK[outcome])
      const after = await ui.find({ key: 'start-t-aa001' })
      if (outcome === 'started') expect(after).toBeUndefined()
      if (outcome === 'card') expect(after?.props.label).toBe('Start a session on: Add a refund endpoint')
      if (outcome === 'failed') expect(after?.props.label).toBe('Try again: start a session on Add a refund endpoint')
      expect(await ui.find({ key: 'start-t-aa002' })).toBeDefined()
      await ui.unmount()
    }
  })
}

test('reopening the pane keeps a started quest for two minutes', async ($, on) => {
  const { clock } = await boot($, on, RESULTS.started)
  const ui = await openPane($)
  await ui.press({ key: 'start-t-aa001' })

  await clock.advance(90_000)
  await reopen($)
  await ui.redraw()
  expect(await ui.find({ key: 'start-t-aa001' })).toBeUndefined()
  await ui.press({ key: 'n-t-aa001' })
  expect(await ui.find({ type: 'Text', text: /✓ Session started for t-aa001/ })).toBeDefined()
  await ui.press({ key: 'back' })

  await clock.advance(30_000)
  await reopen($)
  await ui.redraw()
  expect(await ui.find({ key: 'start-t-aa001' })).toBeDefined()
  await ui.unmount()
})

test('a poll forgets the start of a quest that left the ready list', async ($, on) => {
  const { clock, world } = await boot($, on, RESULTS.started)
  const ui = await openPane($)
  await ui.press({ key: 'start-t-aa001' })

  world.summary = without('t-aa001')
  await clock.advance(30_000)
  world.summary = SUMMARY
  await clock.advance(30_000)
  await ui.redraw()
  expect(await ui.find({ key: 'start-t-aa001' })).toBeDefined()
  await ui.unmount()
})

test('a start the app does not answer becomes retryable, and a late answer replaces that', async ($, on) => {
  const { clock, world } = await boot($, on, RESULTS.card)
  world.answer = async () => {
    await clock.sleep(90_000)
    return RESULTS.started
  }
  const ui = await openPane($)

  const pressed = ui.press({ key: 'start-t-aa001' })
  await clock.advance(60_000)
  await ui.redraw()
  expect((await ui.find({ key: 'r-t-aa001' }))?.text)
    .toContain('No answer from the app yet. Check your session list and the chat before trying again.')
  expect((await ui.find({ key: 'start-t-aa001' }))?.props.label).toBe('Try again: start a session on Add a refund endpoint')

  await clock.advance(30_000)
  await pressed
  await ui.redraw()
  expect((await ui.find({ key: 'r-t-aa001' }))?.text).toMatch(FEEDBACK.started)
  await ui.unmount()
})

test('a late failure does not take over a newer start still in flight', async ($, on) => {
  const { calls, clock, world } = await boot($, on, RESULTS.card)
  world.answer = async () => {
    const first = calls.length === 1
    await clock.sleep(first ? 90_000 : 50_000)
    return first ? RESULTS.failed : RESULTS.started
  }
  const ui = await openPane($)

  const one = ui.press({ key: 'start-t-aa001' })
  await clock.advance(60_000)
  await ui.redraw()
  const two = ui.press({ key: 'start-t-aa001' })
  await clock.advance(30_000)
  await ui.redraw()
  expect((await ui.find({ key: 'r-t-aa001' }))?.text).toContain('Starting...')

  await clock.advance(20_000)
  await Promise.all([one, two])
  await ui.redraw()
  expect((await ui.find({ key: 'r-t-aa001' }))?.text).toMatch(FEEDBACK.started)
  await ui.unmount()
})

const TO_CHECK = {
  ...SUMMARY,
  to_check: [{ id: 't-cc009', title: 'Show the total', goal: 'g-2', confirm: 'Open the cart and see it', at: '2026-01-01T00:00:00Z' }],
}

test('a to-check row draws on every surface, and Confirmed marks the quest done once', async ($, on) => {
  const { clock, world } = await boot($, on, RESULTS.card)
  world.summary = TO_CHECK
  let release = () => {}
  world.done = () => new Promise(resolve => {
    release = () => resolve({ exitCode: 0, stdout: 'Done t-cc009', stderr: '' })
  })
  await clock.advance(60_000)

  for (const surface of SURFACES) {
    const ui = await openPane($, surface)
    // Open by default, although an earlier group already holds ready quests.
    const row = await ui.find({ key: 'k-t-cc009' })
    expect(row?.text).toContain('Open the cart and see it')
    expect((await ui.find({ key: 'confirm-t-cc009' }))?.text).toBe('Confirmed')
    await ui.unmount()
  }

  const ui = await openPane($)
  const presses = Promise.all([ui.press({ key: 'confirm-t-cc009' }), ui.press({ key: 'confirm-t-cc009' })])
  await clock.advance(1)
  expect(world.runs).toHaveLength(1)
  expect(world.runs[0].slice(0, 3)).toEqual(['done', 't-cc009', '--confirm'])
  world.summary = SUMMARY
  release()
  await presses
  await ui.redraw()
  expect(await ui.find({ key: 'k-t-cc009' })).toBeUndefined()
  expect(await ui.find({ type: 'Text', text: 'Done t-cc009' })).toBeDefined()
  await ui.unmount()
})

test('a refused confirmation says why, in the detail view too', async ($, on) => {
  const { clock, world } = await boot($, on, RESULTS.card)
  world.summary = TO_CHECK
  world.quest = { ...QUEST, id: 't-cc009', status: 'to_check', ready: false, check: 'Open the cart and see it' }
  world.done = async () => ({ exitCode: 3, stdout: 'quest: t-cc009 is no longer to check (it is in_progress); nothing changed', stderr: '' })
  await clock.advance(60_000)
  const ui = await openPane($)

  await ui.press({ key: 'kn-t-cc009' })
  expect(await ui.find({ type: 'Text', text: 'Open the cart and see it' })).toBeDefined()
  await ui.press({ key: 'confirm-t-cc009' })
  expect(world.runs).toHaveLength(1)
  expect(await ui.find({ type: 'Text', text: /Not confirmed: quest: t-cc009 is no longer to check/ })).toBeDefined()
  expect(await ui.find({ key: 'confirm-t-cc009' })).toBeDefined()
  await ui.unmount()
})

test('the full ready list is read before the pane opens, so it opens complete', async ($, on) => {
  const { clock, world } = await boot($, on, RESULTS.card)
  await clock.advance(60_000)
  expect(world.limits.at(-1)).toBe('100')
})
