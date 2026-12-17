import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'

const strategyAt = (verdict: string, mainCost: string) => ({
  kind: 'idle',
  verdict,
  currency: 'SEK',
  breakdown: { spreadGain: 1, standbyLoss: 3.76, efficiencyLoss: 1.07, wearCost: 0.8, net: -4.64 },
  breakEvenChargePrice: null,
  breakEvenDischargePrice: null,
  alternative: null,
  horizonStart: '2026-12-17T07:00:00',
  horizonEnd: '2026-12-18T00:00:00',
  tomorrowPricesAvailable: false,
  endValuePerKwh: 1,
  midnightChargeKwh: 0,
  sections: [],
  carry: null,
  carrySummary: 'Nothing carried over midnight.',
  carriedIn: null,
  mainCost,
  gridCharging: false,
})

const entry = (id: string, recordedAt: string, extra: object) => ({
  id,
  recordedAt,
  reasons: ['strategy_change'],
  changedSettings: [],
  kind: 'idle',
  gridCharging: false,
  tomorrowPricesAvailable: false,
  standbyBreakEvenPending: false,
  standbyBreakEven: null,
  ...extra,
})

const entries = [
  entry('a', '2026-12-17T06:00:00', { strategy: strategyAt('Verdict from six', 'wear_cost') }),
  entry('b', '2026-12-17T07:45:00', {
    reasons: ['settings_changed', 'strategy_change'],
    changedSettings: ['standby_loss_kw'],
    strategy: strategyAt('Verdict from seven forty-five', 'standby_loss'),
    standbyBreakEven: 0.12,
  }),
]

vi.mock('../../lib/api', () => ({
  default: {
    get: (url: string) =>
      url === '/api/strategy-log'
        ? Promise.resolve({ data: { entries } })
        : Promise.resolve({ data: strategyAt('Live verdict', 'standby_loss') }),
  },
}))

import DayStrategyCard from '../DayStrategyCard'

describe('Strategy log timeline', () => {
  it('lists entries newest first with their reasons and changed settings', async () => {
    render(<DayStrategyCard />)

    const items = await screen.findAllByRole('listitem')
    expect(items[0].textContent).toContain('Settings changed, Strategy changed')
    expect(items[0].textContent).toContain('Changed: standby_loss_kw')
    expect(items[1].textContent).toContain('Strategy changed')
  })

  it('shows the card as it was explained at the selected moment, with the standby break-even', async () => {
    render(<DayStrategyCard />)

    const newest = (await screen.findAllByRole('listitem'))[0].querySelector('button')
    if (!newest) throw new Error('no entry button')
    fireEvent.click(newest)

    await waitFor(() => expect(screen.getByText('Verdict from seven forty-five')).toBeTruthy())
    expect(screen.getByText('Live verdict')).toBeTruthy()
    expect(screen.getAllByText(/→/).some(el => /07:45 →/.test(el.textContent ?? ''))).toBe(true)
    expect(screen.getByText(/Would charge if standby loss were ≤ 0.12 kW/)).toBeTruthy()
  })
})
