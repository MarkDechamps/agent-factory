import { expect, test } from 'claude-code/testing'

const BOARD = JSON.stringify({ updated: 1765190000, cards: [{
  key: 'GH-2', title: 'keep-lesson-author', status: 'open', who: 'you', group: 'mine', ci: '', alerts: [],
  resume: '/ticket GH-2',
  steps: [{ num: '1', label: 'Setup', mark: 'done', sub: [] }, { num: '2', label: 'Read ticket', mark: 'current', sub: [] }],
}] })

const PANE = {
  plugin: 'ticket-board', component: 'Pane', requestId: 'ticket-board',
  props: { title: 'Tickets', isFocused: false, bodyColumns: 60, placement: 'dock', scroll: { offset: 0, bodyRows: 30 }, view: {} },
} as const

test('the pane shows the tickets bin/factory board lists', async ($, on) => {
  on('command.register', () => ({ value: { command: 'board' } }))
  on('clock.every', () => ({ value: undefined }))
  on('ui.open', () => ({ value: { isPlaced: true } }))
  on('process.run', (_, e) => ({ value: {
    exitCode: 0, stdout: e.argv[1] === 'board' ? BOARD : '', stderr: '', isStdoutTruncated: false, isStderrTruncated: false,
  } }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))

  await $.session.start({ cwd: '/factory', surface: 'terminal', isInteractive: true })

  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount({ ...PANE, surface })
    expect((await ui.find({ type: 'Text', text: /GH-2/ }))?.text).toContain('GH-2')
    expect((await ui.find({ type: 'Text', text: /updated/ }))?.text).toContain('updated')
    await ui.unmount()
  }
})
