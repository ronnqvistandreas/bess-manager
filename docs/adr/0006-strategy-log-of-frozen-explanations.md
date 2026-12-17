# Strategy log stores frozen explanations at strategy changes and anchors

**Status:** accepted · **Extends:** [ADR-0004](0004-day-strategy-via-on-demand-counterfactual-plans.md)

The day strategy only explains the plan from now on, so by morning nobody can see why the battery did not charge overnight. We decided to keep a strategy log: the day strategy explanation is computed and stored, together with the settings in force, only at strategy changes (the stance flips, or grid charging appears in or disappears from the plan) and at anchors (first plan of the day, the plan made when tomorrow's prices arrive, the first plan after a settings change). Entries are frozen: they show what the system thought then and are never re-explained with later code or settings.

## Considered options

**Explain every optimization (96 per day).** Rejected: each explanation costs one to two extra optimizer runs on Home Assistant hardware, always, mostly to repeat the previous entry.

**Store inputs only and re-explain on demand.** Rejected for the log: a re-explanation uses today's code and settings, so it can disagree with what actually drove the inverter. It remains a possible separate replay feature.

## Consequences

- Each entry costs one to two counterfactual runs. When an entry is idle and standby loss is its main cost, a standby break-even search (about five to six more runs) fills in the entry in the background after the schedule is applied; inverter control is never delayed.
- Settings changes do not trigger optimization, so the settings anchor is recorded at the next scheduled run, which batches quick successive edits.
- Kept for 30 days on disk. The Battery strategy card shows today and yesterday; the full debug export carries all 30 days, the compact export (and so the AI Analyst) today and yesterday.
- A history entry cannot be reconstructed after the fact: a moment that was neither a change nor an anchor has no explanation.
