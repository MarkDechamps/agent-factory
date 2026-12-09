export type Step = { num: string; label: string; mark: string; sub: Step[] }
export type Card = {
  key: string
  title: string
  status: string
  who: string
  group: string
  steps: Step[]
  ci: string
  alerts: string[]
  resume: string
  pause: string // running | requested (paused, a phase still runs) | paused
}
export type Board = { updated: number; cards: Card[]; error: string }

declare module 'claude-code' {
  interface PluginState {
    'ticket-board': { board: Shaped<Board>; folded: Shaped<string[]> }
  }
}
