import { atom, read, update } from 'claude-code'
import type { EngineInterface, Register } from 'claude-code'

import type { Board, Card, Step } from '../types'

// The agent factory's ticket board beside the chat. Data: `bin/factory board --json` (no network, no LLM),
// refreshed every 10 s while the session runs in a factory folder.
const PANE = 'ticket-board'
const REFRESH_MS = 10_000
const board = atom({ plugin: 'ticket-board', key: 'board' } as const,
  { updated: 0, cards: [], error: '' } as Board, { shape: 'board-1' })
// Card keys and group names the person folded (groups other than "mine" start folded).
const folded = atom({ plugin: 'ticket-board', key: 'folded' } as const, [] as string[], { shape: 'folded-1' })

const WHO: Record<string, [string, string]> = {
  question: ['❓', 'red'], you: ['👉', 'yellow'], working: ['🔄', 'cyan'], others: ['⏳', 'gray'], approved: ['✔', 'green'], idle: ['·', 'gray'],
}
const MARK: Record<string, [string, string]> = {
  done: ['✓', 'green'], current: ['▶', 'cyan'], open: ['·', 'gray'], action: ['!', 'red'], skipped: ['-', 'gray'],
}

const IDLE: [string, string] = ['·', 'gray']
const OPEN: [string, string] = ['·', 'gray']

let factoryBin = ''

async function refresh($: EngineInterface): Promise<void> {
  if (!factoryBin) return
  let next: Board
  try {
    const r = await $.process.run([factoryBin, 'board', '--json'], { timeoutMs: 20_000 })
    next = r.exitCode === 0
      ? { ...JSON.parse(r.stdout), error: '' }
      : { updated: Date.now() / 1000, cards: [], error: r.stderr.trim().split('\n').pop() ?? 'board failed' }
  } catch (err) {
    next = { updated: Date.now() / 1000, cards: [], error: String(err) }
  }
  await update($, board, () => next)
}

export const register: Register = on => {
  on('session.start', async ($, e, next) => {
    const started = await next(e)
    await $.command.register({ name: 'board', description: 'Show the agent factory ticket board' })
    const bin = `${e.cwd}/bin/factory`
    const probe = await $.process.run(['test', '-x', bin]).catch(() => ({ exitCode: 1 }))
    if (probe.exitCode !== 0) return started          // not a factory folder: no pane
    factoryBin = bin
    await refresh($)
    $.clock.every(REFRESH_MS, () => refresh($))
    void $.ui.open({ id: PANE, title: 'Tickets' })
    return started
  })

  on('command.run', { command: 'board' }, async $ => {
    if (!factoryBin) return { text: 'No agent factory here: start Claude in the factory folder.' }
    await refresh($)
    await $.ui.open({ id: PANE, title: 'Tickets' })
    return { text: 'Ticket board opened.' }
  })

  on('ui.render', { component: 'Pane', requestId: PANE }, async ($, e) => {
    const { Box, Text, Button } = $.ui.resolve(e)
    const data = await read($, board)
    const closed = new Set(await read($, folded))
    const toggle = (id: string) => () => update($, folded, list =>
      list.includes(id) ? list.filter(x => x !== id) : [...list, id])
    const isFolded = (id: string, byDefault: boolean) => closed.has(id) !== byDefault

    const stepRow = (s: Step, indent: number) => {
      const [m, color] = MARK[s.mark] ?? OPEN
      return (
        <Text key={s.num} wrap="truncate-end" dimColor={s.mark === 'open' || s.mark === 'skipped'}
          bold={s.mark === 'current'}>
          {' '.repeat(indent)}<Text color={color}>{m}</Text> {s.num} {s.label}
        </Text>
      )
    }

    const cardView = (c: Card) => {
      const [icon, color] = WHO[c.who] ?? IDLE
      const open = !isFolded(c.key, false)
      return (
        <Box key={c.key} flexDirection="column" marginBottom={1}>
          <Button key={`card:${c.key}`} plain onPress={toggle(c.key)}>
            <Text wrap="truncate-end">
              {icon} {open ? '▾' : '▸'} <Text color={color} bold>{c.key}</Text> {c.status}
              <Text dimColor>…{c.title}</Text>
            </Text>
          </Button>
          {open && c.steps.flatMap(s => [stepRow(s, 4), ...s.sub.map(x => stepRow(x, 6))])}
          {open && c.ci !== '' && <Text color={/FAIL|ERROR/i.test(c.ci) ? 'red' : 'green'}>    ci {c.ci}</Text>}
          {c.alerts.map(a => <Text key={a} color="red" wrap="truncate-end">    {a}</Text>)}
          {open && (
            <Button key={`copy:${c.key}`} plain onPress={press => $.ui.copy({ text: c.resume, surface: press.surface })}>
              <Text dimColor>    copy: {c.resume}</Text>
            </Button>
          )}
        </Box>
      )
    }

    const mine = data.cards.filter(c => c.group === 'mine')
    const groups = ['others', 'unassigned'].map(g => [g, data.cards.filter(c => c.group === g)] as const)
    const time = data.updated ? new Date(data.updated * 1000).toTimeString().slice(0, 5) : '--:--'

    return (
      <Box flexDirection="column">
        {data.error !== '' && <Text color="red">board: {data.error}</Text>}
        {data.cards.length === 0 && data.error === '' && <Text dimColor>No tickets. Start one with /ticket KEY.</Text>}
        {mine.map(cardView)}
        {groups.filter(([, cs]) => cs.length > 0).map(([g, cs]) => {
          const open = !isFolded(`group:${g}`, true)
          return (
            <Box key={g} flexDirection="column">
              <Button key={`group:${g}`} plain onPress={toggle(`group:${g}`)}>
                <Text>{open ? '▾' : '▸'} {g === 'others' ? 'Assigned to others' : 'Unassigned'} ({cs.length})</Text>
              </Button>
              {open && cs.map(cardView)}
            </Box>
          )
        })}
        <Text dimColor wrap="truncate-end">
          updated {time} · 👉 you · 🔄 working · ⏳ others · ✔ approved
        </Text>
      </Box>
    )
  })
}
