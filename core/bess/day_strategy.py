"""Day strategy: explain why the current plan buys, sells or stays idle.

The live plan is compared with counterfactual plans produced by the same
optimizer (see docs/adr/0004-day-strategy-via-on-demand-counterfactual-plans.md).
Break-even prices are derived from the cost breakdown, so they are approximate.
"""

import dataclasses
import math
from dataclasses import dataclass
from datetime import datetime, time, timedelta

from core.bess import time_utils
from core.bess.dp_battery_algorithm import (
    SOE_STEP_KWH,
    _create_idle_schedule,
    optimize_battery_schedule,
)
from core.bess.models import OptimizationResult, PeriodData
from core.bess.settings import BatterySettings

PERIOD_HOURS = 0.25
_EPSILON = 1e-6
_BISECTIONS = 5
_INTENT_LABELS = {
    "GRID_CHARGING": "Charge from the grid",
    "SOLAR_STORAGE": "Store solar",
    "LOAD_SUPPORT": "Power the home from the battery",
    "EXPORT_ARBITRAGE": "Sell from the battery",
    "SOLAR_EXPORT": "Export solar",
}


@dataclass(frozen=True)
class StrategyBreakdown:
    """Why a plan beats (or loses to) doing nothing, in currency."""

    spread_gain: float  # price spread earned on the energy moved
    standby_loss: float  # value of energy the inverter burns while holding charge
    efficiency_loss: float  # value of energy lost in charging and discharging
    wear_cost: float  # battery wear
    net: float  # spread_gain - standby_loss - efficiency_loss - wear_cost


@dataclass(frozen=True)
class Alternative:
    """A counterfactual plan the live plan is weighed against."""

    label: str  # "no_export" or "forced_cycle"
    cost_difference: (
        float  # counterfactual cost minus live cost; > 0 favours the live plan
    )


@dataclass(frozen=True)
class StrategySection:
    """One slice of the horizon, explained in words."""

    label: str
    summary: str
    net: float | None  # saved versus doing nothing; None when not a plan slice


@dataclass(frozen=True)
class ServedWindow:
    """A stretch of periods that uses energy tracked from an earlier purchase."""

    start: str  # display time, with weekday when not today, e.g. "Sun 06:30"
    end: str
    kwh: float
    avg_price: float  # price avoided or earned per kWh


@dataclass(frozen=True)
class MidnightCarry:
    """Energy deliberately stored before midnight to be used after it."""

    kwh: float
    cost: float  # extra spent before midnight versus the no-carry plan
    value: float  # extra saved after midnight versus the no-carry plan
    net: float  # value - cost
    served_windows: list[ServedWindow]


@dataclass(frozen=True)
class DayStrategy:
    kind: str  # "idle", "charge_and_use" or "export"
    verdict: str
    # Largest of "standby_loss", "efficiency_loss", "wear_cost": what most holds the battery back
    main_cost: str
    grid_charging: bool  # the plan buys energy from the grid to store it
    currency: str
    breakdown: StrategyBreakdown
    # Highest average price worth paying to charge / lowest average price worth discharging at
    break_even_charge_price: float | None
    break_even_discharge_price: float | None
    alternative: Alternative | None
    horizon_start: str
    horizon_end: str
    tomorrow_prices_available: bool
    end_value_per_kwh: (
        float  # what the plan assumes leftover energy is worth at the horizon end
    )
    midnight_charge_kwh: float  # usable energy the plan holds at midnight
    sections: list[StrategySection]
    carry: MidnightCarry | None
    carry_summary: str
    carried_in: StrategySection | None


def plan_stance(
    result: OptimizationResult, first_period_index: int, periods_today: int
) -> tuple[str, bool, bool]:
    """Kind, whether it charges from the grid, and whether tomorrow's prices are in the plan.

    The cheap facts the strategy log watches; explaining the plan costs optimizer runs.
    """
    live = result.period_data
    midnight = periods_today - first_period_index
    if midnight <= 0:
        raise ValueError("The plan's horizon does not start today")
    return (
        _classify(live),
        any(p.decision.strategic_intent == "GRID_CHARGING" for p in live),
        len(live) > midnight,
    )


def build_day_strategy(
    result: OptimizationResult,
    battery_settings: BatterySettings,
    currency: str,
    first_period_index: int,
    periods_today: int,
) -> DayStrategy:
    """Explain the plan; first_period_index is the horizon's start counted from
    today 00:00 and periods_today the length of today (92/96/100 on DST days)."""
    inputs = result.input_data
    live = result.period_data
    midnight = periods_today - first_period_index
    if midnight <= 0:
        raise ValueError("The plan's horizon does not start today")
    midnight = min(midnight, len(live))
    tomorrow_available = len(live) > midnight
    idle = _idle_plan(inputs, battery_settings)
    kind = _classify(live)

    if kind == "idle":
        cycle = _forced_cycle_plan(inputs, battery_settings)
        explained, alternative = cycle, Alternative(
            "forced_cycle",
            float(_adjusted_cost(cycle, inputs) - _adjusted_cost(live, inputs)),
        )
    else:
        explained, alternative = live, None
        if kind == "export":
            no_export = _optimize(inputs, battery_settings, allow_battery_export=False)
            alternative = Alternative(
                "no_export",
                float(_adjusted_cost(no_export, inputs) - _adjusted_cost(live, inputs)),
            )

    breakdown, charge_be, discharge_be = _explain_against_idle(
        explained, idle, inputs, battery_settings
    )
    end_value = inputs["terminal_value_per_kwh"]
    midnight_kwh = _usable(live[midnight - 1].energy.battery_soe_end, battery_settings)
    carry = (
        _midnight_carry(
            live, idle, inputs, battery_settings, midnight, first_period_index
        )
        if tomorrow_available
        else None
    )
    summary = _carry_summary(
        carry, tomorrow_available, midnight_kwh, end_value, currency
    )
    return DayStrategy(
        kind=kind,
        verdict=_verdict(
            kind, breakdown, charge_be, discharge_be, alternative, currency
        ),
        main_cost=_main_cost(breakdown),
        grid_charging=any(p.decision.strategic_intent == "GRID_CHARGING" for p in live),
        currency=currency,
        breakdown=breakdown,
        break_even_charge_price=charge_be,
        break_even_discharge_price=discharge_be,
        alternative=alternative,
        horizon_start=_start_of(first_period_index).isoformat(),
        horizon_end=_end_of(first_period_index + len(live)).isoformat(),
        tomorrow_prices_available=tomorrow_available,
        end_value_per_kwh=float(end_value),
        midnight_charge_kwh=float(midnight_kwh),
        sections=_with_carry_section(
            _sections(
                live, idle, inputs, battery_settings, midnight, first_period_index
            ),
            carry,
            summary,
            currency,
        ),
        carry=carry,
        carry_summary=summary,
        carried_in=_carried_in(
            live, inputs, battery_settings, midnight, first_period_index, currency
        ),
    )


def standby_break_even(
    result: OptimizationResult, battery_settings: BatterySettings
) -> float | None:
    """Highest standby loss (kW) at which the optimizer would still use the battery.

    Bisects over standby_loss_kw, about six optimizer runs; None when even zero
    standby would leave the battery idle.
    """
    inputs = result.input_data

    def uses_battery(standby_kw: float) -> bool:
        trial = dataclasses.replace(battery_settings, standby_loss_kw=standby_kw)
        return _classify(_optimize(inputs, trial)) != "idle"

    low, high = 0.0, battery_settings.standby_loss_kw
    if not uses_battery(low):
        return None
    for _ in range(_BISECTIONS):
        middle = (low + high) / 2
        if uses_battery(middle):
            low = middle
        else:
            high = middle
    return low


def _main_cost(breakdown: StrategyBreakdown) -> str:
    costs = {
        "standby_loss": breakdown.standby_loss,
        "efficiency_loss": breakdown.efficiency_loss,
        "wear_cost": breakdown.wear_cost,
    }
    return max(costs, key=lambda name: costs[name])


def _usable(soe: float, battery_settings: BatterySettings) -> float:
    return max(0.0, soe - battery_settings.min_soe_kwh)


def _start_of(index: int) -> datetime:
    return time_utils.period_index_to_timestamp(index)


def _end_of(index: int) -> datetime:
    """End of the period before `index`; `index` itself may lie past the last period."""
    return time_utils.period_index_to_timestamp(index - 1) + timedelta(
        minutes=time_utils.INTERVAL_MINUTES
    )


def _start_label(stamp: datetime) -> str:
    today = time_utils.period_index_to_timestamp(0).date()
    return f"{stamp:%H:%M}" if stamp.date() == today else f"{stamp:%a %H:%M}"


def _end_label(stamp: datetime) -> str:
    """Like _start_label, but a midnight end reads as 24:00 of the day that ends."""
    if stamp.time() != time(0, 0):
        return _start_label(stamp)
    day_that_ends = stamp - timedelta(days=1)
    today = time_utils.period_index_to_timestamp(0).date()
    prefix = "" if day_that_ends.date() == today else f"{day_that_ends:%a} "
    return f"{prefix}24:00"


def _period_cost(p: PeriodData, buy: float, sell: float) -> float:
    return (
        p.energy.grid_imported * buy
        - p.energy.grid_exported * sell
        + p.economic.battery_cycle_cost
    )


def _runs(flags: list[bool]) -> list[tuple[int, int]]:
    """Inclusive (first, last) positions of each consecutive stretch of True."""
    runs: list[tuple[int, int]] = []
    start: int | None = None
    for i, flag in enumerate(flags):
        if flag and start is None:
            start = i
        elif not flag and start is not None:
            runs.append((start, i - 1))
            start = None
    if start is not None:
        runs.append((start, len(flags) - 1))
    return runs


def _windows(
    kwh: list[float], price: list[float], offset: int, first_period_index: int
) -> list[ServedWindow]:
    """Merge consecutive periods with energy into windows; offset is the position of kwh[0]."""
    windows = []
    for first, last in _runs([k > _EPSILON for k in kwh]):
        total = sum(kwh[first : last + 1])
        value = sum(kwh[i] * price[i] for i in range(first, last + 1))
        windows.append(
            ServedWindow(
                start=_start_label(_start_of(first_period_index + offset + first)),
                end=_end_label(_end_of(first_period_index + offset + last + 1)),
                kwh=float(total),
                avg_price=float(value / total),
            )
        )
    return windows


def _describe(windows: list[ServedWindow]) -> str:
    return ", ".join(f"{w.start}-{w.end} ({w.kwh:.1f} kWh)" for w in windows)


def _summarize(periods: list[PeriodData], offset: int, first_period_index: int) -> str:
    """Say in words what the plan does in a slice: one clause per kind of action."""
    clauses = []
    for intent, label in _INTENT_LABELS.items():
        moved = [
            _moved_kwh(p) if p.decision.strategic_intent == intent else 0.0
            for p in periods
        ]
        windows = _windows(moved, [0.0] * len(moved), offset, first_period_index)
        if windows:
            clauses.append(f"{label} {_describe(windows)}")
    return "; ".join(clauses) if clauses else "Stay idle."


def _moved_kwh(p: PeriodData) -> float:
    energy = p.energy
    moved = {
        "GRID_CHARGING": energy.grid_to_battery,
        "SOLAR_STORAGE": energy.solar_to_battery,
        "LOAD_SUPPORT": energy.battery_to_home,
        "EXPORT_ARBITRAGE": energy.battery_to_grid,
        "SOLAR_EXPORT": energy.solar_to_grid,
    }
    return moved[p.decision.strategic_intent]


def _sections(
    live: list[PeriodData],
    idle: list[PeriodData],
    inputs: dict,
    battery_settings: BatterySettings,
    midnight: int,
    first_period_index: int,
) -> list[StrategySection]:
    saved = [
        _period_cost(i, buy, sell) - _period_cost(p, buy, sell)
        for p, i, buy, sell in zip(
            live, idle, inputs["buy_price"], inputs["sell_price"], strict=True
        )
    ]
    stored = _usable_end(live, battery_settings) - _usable_end(idle, battery_settings)
    end_value = stored * inputs["terminal_value_per_kwh"]
    slices = [("Rest of today", 0, midnight)]
    if len(live) > midnight:
        slices.append(("Tomorrow", midnight, len(live)))
    return [
        StrategySection(
            label=label,
            summary=_summarize(live[start:end], start, first_period_index),
            net=float(sum(saved[start:end]) + (end_value if end == len(live) else 0.0)),
        )
        for label, start, end in slices
    ]


def _with_carry_section(
    sections: list[StrategySection],
    carry: MidnightCarry | None,
    summary: str,
    currency: str,
) -> list[StrategySection]:
    """Insert the carry between today and tomorrow; its net overlaps theirs, it is not additive."""
    if carry is None:
        return sections
    carry_section = StrategySection(
        label="Carried over midnight",
        summary=(
            f"{summary} Today's savings will look ≈{carry.cost:.2f} {currency} "
            f"lower because of this."
        ),
        net=carry.net,
    )
    return [sections[0], carry_section, *sections[1:]]


def _midnight_carry(
    live: list[PeriodData],
    idle: list[PeriodData],
    inputs: dict,
    battery_settings: BatterySettings,
    midnight: int,
    first_period_index: int,
) -> MidnightCarry | None:
    """What buying before midnight for use after it costs and earns.

    The comparison plan is the best one that holds no more at midnight than
    doing nothing would, so everything it lacks is energy carried on purpose.
    """
    idle_mid = idle[midnight - 1].energy.battery_soe_end
    live_mid = live[midnight - 1].energy.battery_soe_end
    if live_mid - idle_mid < SOE_STEP_KWH:
        return None
    no_carry = _optimize(inputs, battery_settings, charge_cap=(midnight - 1, idle_mid))
    kwh = live_mid - no_carry[midnight - 1].energy.battery_soe_end
    if kwh < SOE_STEP_KWH:
        return None

    buy, sell = inputs["buy_price"], inputs["sell_price"]
    cost = sum(
        _period_cost(p, buy[t], sell[t]) - _period_cost(n, buy[t], sell[t])
        for t, (p, n) in enumerate(zip(live, no_carry, strict=True))
        if t < midnight
    )
    net = _adjusted_cost(no_carry, inputs) - _adjusted_cost(live, inputs)

    extra = []
    price = []
    for t in range(midnight, len(live)):
        p, n = live[t], no_carry[t]
        used_live = p.energy.battery_soe_start - p.energy.battery_soe_end
        used_alt = n.energy.battery_soe_start - n.energy.battery_soe_end
        extra.append(max(0.0, used_live - used_alt))
        delivered = p.energy.battery_to_home + p.energy.battery_to_grid
        price.append(
            (p.energy.battery_to_home * buy[t] + p.energy.battery_to_grid * sell[t])
            / delivered
            if delivered > _EPSILON
            else buy[t]
        )
    return MidnightCarry(
        kwh=float(kwh),
        cost=float(cost),
        value=float(net + cost),
        net=float(net),
        served_windows=_windows(extra, price, midnight, first_period_index),
    )


def _carry_summary(
    carry: MidnightCarry | None,
    tomorrow_available: bool,
    midnight_kwh: float,
    end_value: float,
    currency: str,
) -> str:
    if not tomorrow_available:
        return (
            f"Tomorrow's prices aren't published yet: ≈{midnight_kwh:.1f} kWh "
            f"is left at midnight, valued at ≈{end_value:.2f} {currency}/kWh."
        )
    if carry is None:
        return "Nothing bought tonight for tomorrow."
    return (
        f"Buys ≈{carry.kwh:.1f} kWh tonight for tomorrow: costs ≈{carry.cost:.2f} "
        f"{currency} before midnight, saves ≈{carry.value:.2f} {currency} after, "
        f"net ≈{carry.net:.2f} {currency}."
    )


def _carried_in(
    live: list[PeriodData],
    inputs: dict,
    battery_settings: BatterySettings,
    midnight: int,
    first_period_index: int,
    currency: str,
) -> StrategySection | None:
    """Energy already in the pack at the horizon start, and where the plan uses it."""
    held = _usable(inputs["initial_soe"], battery_settings)
    if held < SOE_STEP_KWH:
        return None
    remaining = held
    used = []
    for p in live:
        out = min(
            remaining, max(0.0, p.energy.battery_soe_start - p.energy.battery_soe_end)
        )
        used.append(out)
        remaining -= out
    windows = _windows(used, [0.0] * len(used), 0, first_period_index)
    where = f"used {_describe(windows)}" if windows else "not used within the horizon"
    return StrategySection(
        label="Already in the battery",
        summary=(
            f"≈{held:.1f} kWh at ≈{inputs['initial_cost_basis']:.2f} "
            f"{currency}/kWh, {where}."
        ),
        net=None,
    )


def _classify(periods: list[PeriodData]) -> str:
    intents = {p.decision.strategic_intent for p in periods}
    if "EXPORT_ARBITRAGE" in intents:
        return "export"
    if intents & {"GRID_CHARGING", "SOLAR_STORAGE", "LOAD_SUPPORT"}:
        return "charge_and_use"
    return "idle"


def _optimize(
    inputs: dict, battery_settings: BatterySettings, **constraints
) -> list[PeriodData]:
    return optimize_battery_schedule(
        buy_price=inputs["buy_price"],
        sell_price=inputs["sell_price"],
        home_consumption=inputs["home_consumption"],
        solar_production=inputs["solar_production"],
        initial_soe=inputs["initial_soe"],
        initial_cost_basis=inputs["initial_cost_basis"],
        battery_settings=battery_settings,
        period_duration_hours=PERIOD_HOURS,
        terminal_value_per_kwh=inputs["terminal_value_per_kwh"],
        max_charge_power_per_period=inputs["max_charge_power_per_period"],
        **constraints,
    ).period_data


def _idle_plan(inputs: dict, battery_settings: BatterySettings) -> list[PeriodData]:
    return _create_idle_schedule(
        horizon=len(inputs["buy_price"]),
        buy_price=inputs["buy_price"],
        sell_price=inputs["sell_price"],
        home_consumption=inputs["home_consumption"],
        solar_production=inputs["solar_production"],
        initial_soe=inputs["initial_soe"],
        battery_settings=battery_settings,
        dt=PERIOD_HOURS,
    ).period_data


def _forced_cycle_plan(
    inputs: dict, battery_settings: BatterySettings
) -> list[PeriodData]:
    """Charge in the cheapest periods, then cover the home's load in the priciest ones.

    The cycle is self-use only (no export) and charges only what those periods
    can absorb, so the verdict reflects what one real cycle would earn.
    """
    buy = inputs["buy_price"]
    net_load = [
        max(0.0, home - solar)
        for home, solar in zip(
            inputs["home_consumption"], inputs["solar_production"], strict=True
        )
    ]
    usable = battery_settings.max_soe_kwh - battery_settings.min_soe_kwh
    discharge_periods_needed = math.ceil(
        usable / (battery_settings.max_discharge_power_kw * PERIOD_HOURS)
    )

    discharge = sorted(range(1, len(buy)), key=lambda t: (-buy[t], -t))[
        :discharge_periods_needed
    ]
    energy_out = min(usable, sum(net_load[t] for t in discharge))
    charge_periods_needed = math.ceil(
        energy_out
        / (
            battery_settings.max_charge_power_kw
            * PERIOD_HOURS
            * battery_settings.efficiency_charge
        )
    )
    charge = sorted(range(min(discharge)), key=lambda t: (buy[t], t))[
        :charge_periods_needed
    ]
    return _optimize(
        inputs,
        battery_settings,
        allow_battery_export=False,
        forced_cycle=(charge, discharge),
    )


def _usable_end(periods: list[PeriodData], battery_settings: BatterySettings) -> float:
    return max(0.0, periods[-1].energy.battery_soe_end - battery_settings.min_soe_kwh)


def _adjusted_cost(periods: list[PeriodData], inputs: dict) -> float:
    """Cost minus the value of energy left in the battery at the end of the horizon."""
    cost = sum(
        p.energy.grid_imported * buy
        - p.energy.grid_exported * sell
        + p.economic.battery_cycle_cost
        for p, buy, sell in zip(
            periods, inputs["buy_price"], inputs["sell_price"], strict=True
        )
    )
    # The floor's share of this term is identical in every plan, so it cancels
    return cost - periods[-1].energy.battery_soe_end * inputs["terminal_value_per_kwh"]


def _standby_kwh(periods: list[PeriodData], battery_settings: BatterySettings) -> float:
    holding = sum(
        1
        for p in periods
        if p.energy.battery_soe_start > battery_settings.min_soe_kwh + SOE_STEP_KWH / 2
    )
    return holding * battery_settings.standby_loss_kw * PERIOD_HOURS


def _explain_against_idle(
    plan: list[PeriodData],
    idle: list[PeriodData],
    inputs: dict,
    battery_settings: BatterySettings,
) -> tuple[StrategyBreakdown, float | None, float | None]:
    terminal_value = inputs["terminal_value_per_kwh"]
    cost_in = avoided = kwh_in = delivered = 0.0
    for p, i, buy, sell in zip(
        plan, idle, inputs["buy_price"], inputs["sell_price"], strict=True
    ):
        extra_import = p.energy.grid_imported - i.energy.grid_imported
        extra_export = p.energy.grid_exported - i.energy.grid_exported
        if extra_import > 0:
            cost_in += extra_import * buy
            kwh_in += extra_import
        else:
            avoided += -extra_import * buy
            delivered += -extra_import
        if extra_export < 0:
            cost_in += -extra_export * sell
            kwh_in += -extra_export
        else:
            avoided += extra_export * sell
            delivered += extra_export

    stored = _usable_end(plan, battery_settings) - _usable_end(idle, battery_settings)
    avoided += stored * terminal_value
    delivered += stored

    wear = sum(p.economic.battery_cycle_cost for p in plan) - sum(
        i.economic.battery_cycle_cost for i in idle
    )
    net = avoided - cost_in - wear
    price_out = avoided / delivered if delivered > _EPSILON else 0.0
    standby_kwh = max(
        0.0,
        _standby_kwh(plan, battery_settings) - _standby_kwh(idle, battery_settings),
    )
    standby_loss = standby_kwh * price_out
    efficiency_loss = max(0.0, kwh_in - delivered - standby_kwh) * price_out

    breakdown = StrategyBreakdown(
        spread_gain=float(net + standby_loss + efficiency_loss + wear),
        standby_loss=float(standby_loss),
        efficiency_loss=float(efficiency_loss),
        wear_cost=float(wear),
        net=float(net),
    )
    charge_break_even = float((avoided - wear) / kwh_in) if kwh_in > _EPSILON else None
    discharge_break_even = (
        (cost_in + wear) / delivered if delivered > _EPSILON else None
    )
    return breakdown, charge_break_even, discharge_break_even


def _verdict(
    kind: str,
    breakdown: StrategyBreakdown,
    charge_break_even: float | None,
    discharge_break_even: float | None,
    alternative: Alternative | None,
    currency: str,
) -> str:
    be = ""
    if charge_break_even is not None:
        be += f" Break-even: charging up to ≈{charge_break_even:.2f} {currency}/kWh."
    if discharge_break_even is not None:
        be += (
            f" Break-even: discharging above ≈{discharge_break_even:.2f} "
            f"{currency}/kWh."
        )
    if kind == "idle":
        return (
            f"Staying idle is best: one charge/discharge cycle would lose "
            f"≈{-breakdown.net:.2f} {currency}." + be
        )
    if kind == "export":
        assert alternative is not None
        return (
            f"Selling from the battery earns ≈{alternative.cost_difference:.2f} "
            f"{currency} more than keeping the energy for the home; the plan saves "
            f"≈{breakdown.net:.2f} {currency} versus doing nothing." + be
        )
    return (
        f"Using the battery saves ≈{breakdown.net:.2f} {currency} versus doing "
        f"nothing." + be
    )
