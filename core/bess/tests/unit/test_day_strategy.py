"""Day strategy: why the plan buys, sells or stays idle, and how far each choice is from flipping."""

import pytest

from core.bess.day_strategy import build_day_strategy
from core.bess.dp_battery_algorithm import optimize_battery_schedule
from core.bess.settings import BatterySettings

HORIZON = 24  # 6 hours of quarter-hour periods


def _settings() -> BatterySettings:
    return BatterySettings(
        total_capacity=20.0,
        min_soc=20,
        max_soc=100,
        standby_loss_kw=0.0,
        min_action_profit_threshold=0.0,
    )


def _plan(settings, buy, sell, initial_soe, consumption=0.2):
    return optimize_battery_schedule(
        buy_price=buy,
        sell_price=sell,
        home_consumption=[consumption] * HORIZON,
        solar_production=[0.0] * HORIZON,
        initial_soe=initial_soe,
        battery_settings=settings,
        period_duration_hours=0.25,
    )


def test_charge_and_use_day_reports_saving_and_break_evens():
    settings = _settings()
    buy = [0.5] * 8 + [3.0] * 16
    sell = [0.4] * 8 + [0.6] * 16
    result = _plan(settings, buy, sell, settings.min_soe_kwh)

    strategy = build_day_strategy(result, settings, "SEK")

    assert strategy.kind == "charge_and_use"
    assert strategy.breakdown.net == pytest.approx(
        result.economic_summary.grid_to_battery_solar_savings, abs=0.01
    )
    assert strategy.breakdown.net > 0
    # Charging would still pay at a higher price than the 0.5 paid ...
    assert strategy.break_even_charge_price > 0.5
    # ... and using the energy would still pay at a lower price than the 3.0 avoided
    assert strategy.break_even_discharge_price < 3.0
    assert strategy.alternative is None


def test_idle_day_shows_what_one_forced_cycle_would_lose():
    settings = _settings()
    result = _plan(settings, [1.0] * HORIZON, [0.5] * HORIZON, settings.min_soe_kwh)
    assert {p.decision.strategic_intent for p in result.period_data} == {"IDLE"}

    strategy = build_day_strategy(result, settings, "SEK")

    assert strategy.kind == "idle"
    assert strategy.breakdown.net < 0
    assert strategy.break_even_charge_price < 1.0
    assert strategy.break_even_discharge_price > 1.0


def test_export_day_compares_with_the_plan_that_never_sells():
    settings = _settings()
    result = _plan(
        settings, [3.0] * HORIZON, [2.0] * HORIZON, settings.max_soe_kwh, 0.5
    )

    strategy = build_day_strategy(result, settings, "SEK")

    assert strategy.kind == "export"
    assert strategy.alternative.label == "no_export"
    assert strategy.alternative.cost_difference > 0


def test_export_wins_when_the_plan_both_charges_and_sells():
    settings = _settings()
    buy = [0.3] * 8 + [6.0] * 16
    sell = [0.2] * 8 + [5.0] * 16
    result = _plan(settings, buy, sell, settings.min_soe_kwh)
    intents = {p.decision.strategic_intent for p in result.period_data}
    assert {"GRID_CHARGING", "EXPORT_ARBITRAGE"} <= intents

    strategy = build_day_strategy(result, settings, "SEK")

    assert strategy.kind == "export"
