"""Charge power ceiling and grid charge cap as seen through the optimizer."""

import pytest

from core.bess.dp_battery_algorithm import optimize_battery_schedule
from core.bess.growatt_min_controller import GrowattMinController
from core.bess.settings import BatterySettings

DT = 0.25
CHEAP_THEN_EXPENSIVE_BUY = [0.2] * 8 + [3.0] * 8
CHEAP_THEN_EXPENSIVE_SELL = [0.1] * 8 + [2.0] * 8


def _settings(**kwargs) -> BatterySettings:
    defaults = {
        "total_capacity": 20.0,
        "min_soc": 10,
        "max_soc": 100,
        "max_charge_power_kw": 9.5,
        "max_discharge_power_kw": 9.5,
        "max_grid_charge_power_kw": 9.5,
        "cycle_cost_per_kwh": 0.0,
        "min_action_profit_threshold": 0.0,
    }
    defaults.update(kwargs)
    return BatterySettings(**defaults)


def _optimize(settings: BatterySettings, solar: list[float]):
    horizon = len(CHEAP_THEN_EXPENSIVE_BUY)
    return optimize_battery_schedule(
        buy_price=CHEAP_THEN_EXPENSIVE_BUY,
        sell_price=CHEAP_THEN_EXPENSIVE_SELL,
        home_consumption=[0.3] * horizon,
        solar_production=solar,
        initial_soe=settings.min_soe_kwh,
        battery_settings=settings,
        period_duration_hours=DT,
    )


def test_charging_never_exceeds_the_charge_ceiling():
    settings = _settings()

    result = _optimize(settings, solar=[0.0] * 16)

    charged = [p.energy.battery_charged for p in result.period_data]
    assert max(charged) > 0
    assert all(c <= 9.5 * DT + 1e-6 for c in charged)


def test_grid_charging_is_limited_by_the_grid_charge_cap():
    settings = _settings(max_grid_charge_power_kw=5.8)

    result = _optimize(settings, solar=[0.0] * 16)

    grid_to_battery = [p.energy.grid_to_battery for p in result.period_data]
    assert max(grid_to_battery) == pytest.approx(5.8 * DT, abs=0.1)
    assert all(g <= 5.8 * DT + 1e-6 for g in grid_to_battery)


def test_solar_charging_is_not_limited_by_the_grid_charge_cap():
    settings = _settings(max_grid_charge_power_kw=5.8)
    solar = [3.0] * 16

    result = _optimize(settings, solar=solar)

    charged = [p.energy.battery_charged for p in result.period_data]
    assert max(charged) > 5.8 * DT + 0.3
    assert all(c <= 9.5 * DT + 1e-6 for c in charged)


def test_export_discharge_rate_is_a_share_of_the_ceiling():
    controller = GrowattMinController(_settings())

    _, discharge_rate = controller._map_intent_to_rates("EXPORT_ARBITRAGE", -4.75)

    assert discharge_rate == 50
