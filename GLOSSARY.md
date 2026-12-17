# BESS Manager

Home Assistant add-on that optimizes battery schedules from spot prices, solar forecasts, and home consumption.

## Language

**Standby loss**:
Fixed kilowatt draw of the inverter/BMS while the pack is online above the reserve floor. An AC-side load (included in measured home consumption except while charging from solar, when it is taken from the incoming charge), not an unconditional pack bleed. Satisfied in order: solar first; then battery or grid depending on inverter work mode (`load_first` / `grid_first` / `idle` → battery before grid; `battery_first` → grid before battery). The pack is only debited when solar cannot cover the full AC need including standby. Configured via `standbyLossKw` (default zero).
_Avoid_: Unconditional pack-side parasitic drain, internal consumption

**Charge power ceiling (`maxChargePowerKw`)**:
The most power the battery accepts, measured at the battery: the BMS limit, not the inverter's rated power. The optimizer never plans charging (or discharging, via `maxDischargePowerKw`) above it, and the inverter's 100% register setting delivers it. Measured by setting the charge register to a known percentage with BESS off and reading battery power.
_Avoid_: Inverter rated power, charging power rate (the register percentage is a runtime command, not a setting)

**Grid charge cap (`maxGridChargePowerKw`)**:
Limit on the AC power drawn from the grid for charging, matching the inverter-side "max charge power from grid" setting (ShinePhone). Applies only to the grid share of a charge action; solar charging can still reach the charge power ceiling. Typically lower than the ceiling, because the cap is measured on the AC side before conversion losses.

**Minimum reserve (`minSoe`)**:
The lowest state of energy the optimizer may plan to use. Below this floor the pack does not discharge for load or standby; standby continues as an AC-side load served from solar or grid only.
_Avoid_: Min SOC (percentage setting — distinct from the kWh floor derived from it), discharge stop SOC (the inverter setting, which BESS may move away from the reserve)

**Discharge stop SOC**:
The inverter's own setting for the charge level below which it will not discharge the pack. When set above the current charge level, a Growatt MIN slowly recharges the pack from the grid (~1 kW) regardless of grid-charge and charge-rate settings — so it must never be set above the current charge. Owned by BESS Manager: equal to the minimum reserve unless dormant hold is proven and in use. Not a user-facing planning concept.
_Avoid_: Minimum reserve, min SOC (those are the user's planning floor)

**Dormant hold**:
A battery state in which the pack keeps its stored energy while its power stage is shut down, so no standby loss is drawn. Reported when the pack reaches the minimum reserve; not reproduced by pinning the discharge stop SOC at a higher charge level, so whether it can be entered on demand is unproven. Distinct from IDLE, where the pack stays online and pays standby loss.
_Avoid_: Idle mode, sleep, standby, Stop SOC trick

**Round-trip efficiency**:
Conversion loss on energy moved through the inverter during deliberate charge or discharge. Distinct from standby loss — the two must not be conflated to approximate hold cost.
_Avoid_: Using discharge efficiency as a standby workaround

**IDLE**:
A strategic schedule intent meaning no deliberate charge or discharge command; the inverter may still passively store excess solar.
_Avoid_: Standby (UI label only — not the same concept as standby loss)

**Cycle cost**:
Wear cost applied per kWh of energy stored (grid charge and passive solar storage). Penalises cycling, not holding energy online.
_Avoid_: Standby cost, degradation rate

**Minimum action profit threshold**:
Expected savings over the all-IDLE schedule (in local currency) required before the optimizer executes a schedule instead of falling back to all-IDLE. Scales proportionally with the remaining horizon.
_Avoid_: Per-kWh profit bar, daily profit target

**Solar load-support override**:
A real-time (minute-level) mechanism that forces discharge rate to 100% when two conditions are simultaneously true: PV production is at or above the solar minimum threshold (default 100 W) and total home load exceeds `solarDischargeLoadMultiplier × defaultHourly` watts. It runs alongside `apply_discharge_inhibit`; the discharge inhibit takes strict priority — the override cannot fire when inhibit is active. When either condition drops below its threshold, the discharge rate reverts to the schedule's desired rate. Purely a runtime override; the optimizer's schedule is not changed.
_Avoid_: Solar inhibit (it enables discharge, not blocks it), EV solar assist (load spike is the trigger, not EV-specific)

**Solar discharge load multiplier (`solarDischargeLoadMultiplier`)**:
Scaling factor applied to the predicted consumption for the current 15-minute slot (converted to watts) to derive the load-spike threshold for the solar load-support override. A value of 2.0 means "load is at least twice what was predicted for this time slot". Falls back to `defaultHourly` as the baseline until the first prediction fetch completes. Stored in `HomeSettings`, default 2.0.
_Avoid_: Spike multiplier, EV threshold

**Solar PV minimum watts (`solarPvMinWatts`)**:
Minimum live PV production in watts required for the solar load-support override to consider solar "present". Below this the override is suppressed even if load is spiking. Default 100 W.
_Avoid_: Solar threshold kW (it is in watts), Solcast threshold (this reads live power, not forecast)

**`SOLAR_EXPORT`**:
A strategic schedule intent where the inverter is set to `grid_first` mode; excess solar is exported to the grid rather than stored in the battery, and the battery discharges toward the minimum reserve floor. Primary driver: eliminating pack-side standby drain at night or low-solar periods by holding at the floor (where measured consumption drops by ~`standbyLossKw`). Not primarily about avoiding sunny-hour standby bleed — solar covers that while above the floor.
_Avoid_: Battery offline (describes a battery state, not the inverter mode), Grid First (that is the inverter mode label, not the strategic intent)

**Solar forecast override**:
A home-owner switch declaring that the solar forecast cannot be trusted because the panels are covered (typically snow). While on, the optimizer plans as if there will be no solar production for every remaining period of the horizon. All-or-nothing — no partial coverage. Affects planning only: live and recorded solar production, savings, and forecast accuracy are unchanged. Turned on by the home owner; turned off by the home owner or automatically once live production shows the panels are clear. UI label: "Panels covered (snow)".
_Avoid_: Winter mode (implies other seasonal behaviour), snow mode, solar disabled (solar still produces and is still measured)

**Measured home consumption**:
Total AC-side load as reported by the home consumption sensor. **State-dependent**: equals base load plus standby when the pack is online and idle above the reserve floor, discharging, or grid charging; equals base load when the pack is at the floor without charging, or is charging from solar (standby is then taken from the incoming solar charge, not shown as load).
_Avoid_: True home load (deprecated), assuming standby is always present in the sensor, assuming standby is never present in the sensor

**Grid import**:
Energy bought from the grid at the home's connection point, as recorded by the utility meter. The quantity the electricity bill is based on.
_Avoid_: Used electricity, consumption (that is home consumption — load served by grid, solar and battery together)

**Grid export**:
Energy sold to the grid at the home's connection point, as recorded by the utility meter.
_Avoid_: Sold solar (export can include battery discharge)

**Utility meter**:
The grid operator's billing meter at the connection point. Source of truth for grid import and grid export. In Sweden it nets the three phases instantaneously (phase netting), so import on one phase and export on another cancel out.
_Avoid_: Smart meter (ambiguous with the inverter's own grid meter), Tibber/Fortum (those are retailers reading this meter)

**Power monitoring**:
Live protection of the home's main fuses during grid charging: charging power is reduced so the most loaded phase stays within the fuse rating, judged from live per-phase currents at the connection point. When phase currents are missing or stale, power monitoring is inactive — charging proceeds at the target rate as if it were switched off — and is reported unhealthy.
_Avoid_: Fuse protection (informal), load balancing (that is the EV charger's job)

**Base load**:
Home consumption excluding inverter standby — what the home consumption sensor reads when the pack draws no standby. The common baseline every consumption forecast is expressed in; standby is added back only for planned periods in which it shows up in measured consumption.
_Avoid_: True home load, floor consumption, net load

**`defaultHourly` (fixed consumption strategy)**:
The configured constant consumption rate while the battery is active (above the reserve floor). Includes inverter standby draw, so base load is `defaultHourly` minus standby.
_Avoid_: Entering floor-only consumption (excludes standby — use only if documenting at-floor behaviour)

**Consumption profile**:
Expected home consumption by time of day, kept separately for weekdays and weekends. Built from the typical day, so a one-off large load (car charging, sauna) does not raise the forecast for following days.
_Avoid_: Average consumption (implies a mean that one-off loads distort), `defaultHourly` (the flat fixed-strategy constant)

**Counterfactual plan**:
An alternative schedule the optimizer would produce if forced to take a specific action it did not choose (for example "charge tonight" or "hold for self-use instead of exporting"). Used to explain a decision by comparing its expected cost against the chosen plan's.
_Avoid_: Alternative scenario, what-if (too vague), solar-only / grid-only cost (those are fixed baselines for savings, not forced alternatives)

**Break-even**:
The value of a single input (a price, or a setting) at which the optimizer's decision would flip — for example "would charge tonight if the afternoon peak were at least X". Expresses how close a decision is to changing.
_Avoid_: Break point, threshold (collides with minimum action profit threshold)

**Day strategy**:
A plain-language explanation of the battery's overall decision (cycle, export, or stay idle) over the whole planning horizon: from now to midnight, and on to the end of tomorrow once tomorrow's prices are published. Justified by comparing the chosen plan against counterfactual plans and stating the break-even prices, and split into sections (rest of today, tomorrow). Answers "why are we (not) buying or selling?" at horizon level, not per period. UI label: "Battery strategy"; the code and API keep the name day strategy.
_Avoid_: Decision framework, decision intelligence (the unused per-period explanation code), economic chain

**Strategy log**:
A record of the day strategy over time, so the home owner can look back and see why the battery charged, sold, or stayed idle at a past moment. Each entry is the day strategy exactly as it was explained at that moment, together with the settings in force then; entries are never re-explained with later code or settings. Recorded at strategy changes and anchors, not at every optimization. Kept for 30 days.
_Avoid_: Decision log (collides with per-period decisions), decision intelligence, strategy history

**Strategy change**:
A moment at which the day strategy's overall stance flips: between staying idle, charging and using, and exporting, or when grid charging appears in or disappears from the plan. Moving an already planned grid charge to other hours is not a strategy change. An entry in the strategy log.
_Avoid_: Schedule change (the schedule can change without the stance changing), decision change

**Anchor**:
A strategy log entry recorded at a fixed moment whether or not the stance changed: the first plan of the day, the plan made when tomorrow's prices arrive, and the plan made after the home owner changes a setting.
_Avoid_: Checkpoint, snapshot (prediction snapshots are a different record)

**Main cost**:
The largest of the costs weighed against a day strategy's price spread: standby loss, round-trip efficiency loss, or wear. When the strategy is idle it is the reason the battery is not used; otherwise it is what came closest to stopping it.
_Avoid_: Dominant reason, blocker

**Midnight carry**:
Energy the plan deliberately holds at midnight beyond what doing nothing would hold, bought before midnight to be used after it. Its cost (extra spent before midnight) and value (extra saved after) come from comparing the plan with a no-carry plan that holds no more than doing nothing at midnight. Only exists once tomorrow's prices are published.
_Avoid_: Overnight arbitrage, carry-over (ambiguous with cost basis carried over)

**AI Analyst**:
The in-app chat assistant that answers questions about battery performance, optimization decisions, savings, and configuration. Uses live system data and read-only access to the BESS Manager source code. The home owner chooses a backing LLM provider (Claude, Google Gemini, or GitHub Copilot) in settings; the analyst behaviour is the same regardless of provider.
_Avoid_: Claude API (that names one provider, not the feature), AI chatbot (too generic)

**Total savings**:
The reduction in electricity cost achieved by solar and battery together, compared to buying all consumption from the grid at spot price. Computed as grid-only cost minus optimized (solar+battery) cost. The headline figure for "how much did I save today?"
_Avoid_: Hourly savings (that is the battery slice only — see battery contribution)

**Solar savings**:
The portion of total savings attributable to solar panels alone — shifting consumption from grid import to self-consumption and export. Computed as grid-only cost minus solar-only cost.
_Avoid_: Solar contribution (prefer solar savings — matches the Detailed view label)

**Battery contribution**:
The additional savings the battery provides beyond what solar alone would achieve. Computed as solar-only cost minus optimized cost (equivalently: total savings minus solar savings).
_Avoid_: Battery savings (ambiguous with per-period hourly_savings), hourly savings

**Daily savings record**:
A finalized rollup for one calendar day (in the user's configured timezone) capturing total savings, solar savings, battery contribution, and the three scenario costs. Built only from actual sensor-recorded periods, not predictions. Also stores the morning's predicted total savings (from the first optimization of that day) for long-term forecast accuracy tracking. May be marked partial when fewer than all periods were recorded.
_Avoid_: Savings snapshot (reserved for intraday prediction-vs-actual tracking)


**Unresponsive battery**:
A battery that is commanded to charge or discharge, whose measured conditions in a completed period force it to move (grid charging below the charge ceiling, solar surplus or load deficit of at least 0.3 kWh, export intents), yet whose measured charge and discharge stay below 0.05 kWh. Raised after 4 such periods without movement (the settings are re-sent once at the 3rd) and cleared by the first period that moves in the expected direction. Periods that are not forced to move — charge limit reached, night IDLE, dormant hold at the reserve, frozen cloud data — are neutral: they neither count nor reset. Cold blocking of charging cannot be told apart and also raises it.
_Avoid_: Stuck in standby, battery offline (describes a battery state), dormant hold (a legitimate stationary state), standby loss (a different quantity)
