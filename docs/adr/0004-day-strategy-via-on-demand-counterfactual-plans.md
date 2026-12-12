# Day strategy is explained with on-demand counterfactual plans, not optimizer instrumentation

**Status:** accepted

Home owners need to see why the optimizer buys, sells, or stays idle, including how close a decision is to flipping. We explain the day strategy by re-running the optimizer with a forced alternative (a counterfactual plan) and comparing costs, rather than exposing the optimizer's internal value function. The comparison then reflects every interaction the real optimizer models, including standby, wear, efficiency, the profitability gate and end-of-horizon value. Exposing internal state-values would need translating DP internals into user language and would drift whenever the algorithm changes.

## Considered options

**Instrument the optimizer (expose value-to-go / marginal values per state).** Rejected: exact but opaque, tightly coupled to the DP implementation, and it still does not answer "what would the alternative have cost?" in user terms.

**Closed-form per-kWh cost breakdown only.** Rejected as the sole source: it is cheap but ignores interactions with the rest of the plan (for example standby while holding, or the profitability gate). It is kept for itemizing a counterfactual's cost difference.

**Exact break-even prices by re-optimizing at shifted prices.** Rejected: 6–8 extra optimizer runs (30–60 s on typical HA hardware). Break-evens are derived from the counterfactual's cost breakdown and shown as approximate.

## Consequences

- At most two extra optimizer runs per explanation (one decision-specific counterfactual, plus a no-carry plan when tomorrow's prices are known), alongside the all-IDLE plan which is built directly. Computed only when the home owner opens the day strategy and cached until the next optimization.
- The no-carry plan is the optimizer re-run with a hard cap on what is held at midnight (`charge_cap`), set to what doing nothing would hold. Energy the live plan holds beyond that is the **Midnight carry**; its cost (today) and value (tomorrow) come from comparing the two plans, so the daily savings record stays cash-based per calendar day.
- A forced cycle covers one cycle over the whole horizon, not one per day.
- Break-even prices are approximate (`≈`) and may be off when the price change would reshape the plan.
