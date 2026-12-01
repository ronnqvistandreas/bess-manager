"""Day strategy: explain why the current plan buys, sells or stays idle.

The live plan is compared with counterfactual plans produced by the same
optimizer (see docs/adr/0004-day-strategy-via-on-demand-counterfactual-plans.md).
Break-even prices are derived from the cost breakdown, so they are approximate.
"""

import math
from dataclasses import dataclass

from core.bess.dp_battery_algorithm import (
    SOE_STEP_KWH,
    _create_idle_schedule,
    optimize_battery_schedule,
)
from core.bess.models import OptimizationResult, PeriodData
from core.bess.settings import BatterySettings

PERIOD_HOURS = 0.25
_EPSILON = 1e-6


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
class DayStrategy:
    kind: str  # "idle", "charge_and_use" or "export"
    verdict: str
    currency: str
    breakdown: StrategyBreakdown
    # Highest average price worth paying to charge / lowest average price worth discharging at
    break_even_charge_price: float | None
    break_even_discharge_price: float | None
    alternative: Alternative | None


def build_day_strategy(
    result: OptimizationResult, battery_settings: BatterySettings, currency: str
) -> DayStrategy:
    inputs = result.input_data
    live = result.period_data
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
    return DayStrategy(
        kind=kind,
        verdict=_verdict(
            kind, breakdown, charge_be, discharge_be, alternative, currency
        ),
        currency=currency,
        breakdown=breakdown,
        break_even_charge_price=charge_be,
        break_even_discharge_price=discharge_be,
        alternative=alternative,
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

    discharge = sorted(range(len(buy)), key=lambda t: (-buy[t], -t))[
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
