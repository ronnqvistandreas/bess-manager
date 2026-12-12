"""Optimizer constraints used to build counterfactual plans for the day strategy."""

import pytest

from core.bess.dp_battery_algorithm import optimize_battery_schedule
from core.bess.settings import BatterySettings


def _settings() -> BatterySettings:
    return BatterySettings(
        total_capacity=20.0,
        min_soc=20,
        max_soc=100,
        standby_loss_kw=0.0,
        min_action_profit_threshold=0.0,
    )


def _optimize(settings: BatterySettings, **kwargs):
    horizon = 4
    params = {
        "buy_price": [3.0] * horizon,
        "sell_price": [2.0] * horizon,
        "home_consumption": [0.5] * horizon,
        "solar_production": [0.0] * horizon,
        "initial_soe": settings.max_soe_kwh,
        "battery_settings": settings,
        "period_duration_hours": 1.0,
    }
    params.update(kwargs)
    return optimize_battery_schedule(**params)


def test_battery_export_is_planned_by_default():
    result = _optimize(_settings())

    assert sum(p.energy.grid_exported for p in result.period_data) > 1.0


def test_banning_battery_export_keeps_discharge_within_home_load():
    result = _optimize(_settings(), allow_battery_export=False)

    assert sum(p.energy.grid_exported for p in result.period_data) == pytest.approx(0)
    assert sum(p.energy.battery_discharged for p in result.period_data) > 0


def test_forced_cycle_charges_and_discharges_in_the_given_periods_only():
    settings = _settings()

    result = _optimize(
        settings,
        buy_price=[1.0, 1.0, 1.0, 1.0],
        sell_price=[0.5, 0.5, 0.5, 0.5],
        initial_soe=settings.min_soe_kwh,
        forced_cycle=([0], [3]),
    )

    actions = [p.decision.battery_action for p in result.period_data]
    assert actions[0] > 0
    assert actions[1] == pytest.approx(0)
    assert actions[2] == pytest.approx(0)
    assert actions[3] < 0


def test_charge_cap_limits_what_is_held_at_the_given_period():
    settings = _settings()
    params = {
        "buy_price": [0.5, 0.5, 3.0, 3.0],
        "sell_price": [0.4, 0.4, 0.6, 0.6],
        "initial_soe": settings.min_soe_kwh,
    }
    unconstrained = _optimize(settings, **params)
    assert unconstrained.period_data[1].energy.battery_soe_end > 5.0

    capped = _optimize(settings, charge_cap=(1, settings.min_soe_kwh), **params)

    assert capped.period_data[1].energy.battery_soe_end == pytest.approx(
        settings.min_soe_kwh, abs=0.1
    )
