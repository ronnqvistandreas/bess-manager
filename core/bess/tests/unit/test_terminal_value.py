"""Tests for terminal value parameter in DP optimization."""

import pytest

from core.bess.dp_battery_algorithm import optimize_battery_schedule
from core.bess.settings import BatterySettings

pytestmark = pytest.mark.slow


@pytest.fixture
def battery_settings():
    """Standard battery settings for terminal value tests."""
    return BatterySettings(
        total_capacity=10.0,
        min_soc=10,
        max_soc=100,
        max_charge_power_kw=5.0,
        max_discharge_power_kw=5.0,
        cycle_cost_per_kwh=0.30,
    )


@pytest.fixture
def low_evening_prices():
    """Price scenario: moderate day, low evening - optimizer would dump energy without terminal value.

    16 periods (4 hours) at quarterly resolution.
    """
    return {
        "buy": [1.0] * 8 + [0.3] * 8,
        "sell": [0.7] * 8 + [0.2] * 8,
        "consumption": [0.25] * 16,
        "solar": [0.0] * 16,
    }


class TestTerminalValueZero:
    """Terminal value of 0.0 should produce identical results to current behavior."""

    def test_zero_terminal_value_matches_default(
        self, battery_settings, low_evening_prices
    ):
        """With terminal_value=0.0, results should be identical to no terminal value."""
        result_default = optimize_battery_schedule(
            buy_price=low_evening_prices["buy"],
            sell_price=low_evening_prices["sell"],
            home_consumption=low_evening_prices["consumption"],
            battery_settings=battery_settings,
            solar_production=low_evening_prices["solar"],
            initial_soe=5.0,
        )

        result_zero = optimize_battery_schedule(
            buy_price=low_evening_prices["buy"],
            sell_price=low_evening_prices["sell"],
            home_consumption=low_evening_prices["consumption"],
            battery_settings=battery_settings,
            solar_production=low_evening_prices["solar"],
            initial_soe=5.0,
            terminal_value_per_kwh=0.0,
        )

        # Actions should be identical
        for i in range(len(result_default.period_data)):
            assert (
                result_default.period_data[i].decision.battery_action
                == result_zero.period_data[i].decision.battery_action
            ), f"Period {i}: actions differ with terminal_value=0.0"


class TestTerminalValueHoldsEnergy:
    """Positive terminal value should cause optimizer to hold energy when sell prices are low."""

    def test_positive_terminal_value_retains_energy(
        self, battery_settings, low_evening_prices
    ):
        """With high terminal value, optimizer should prefer holding energy over selling at low price."""
        # Without terminal value - optimizer may dump energy at end
        result_no_tv = optimize_battery_schedule(
            buy_price=low_evening_prices["buy"],
            sell_price=low_evening_prices["sell"],
            home_consumption=low_evening_prices["consumption"],
            battery_settings=battery_settings,
            solar_production=low_evening_prices["solar"],
            initial_soe=5.0,
            terminal_value_per_kwh=0.0,
        )

        # With terminal value higher than sell price (0.2) - should hold energy
        result_with_tv = optimize_battery_schedule(
            buy_price=low_evening_prices["buy"],
            sell_price=low_evening_prices["sell"],
            home_consumption=low_evening_prices["consumption"],
            battery_settings=battery_settings,
            solar_production=low_evening_prices["solar"],
            initial_soe=5.0,
            terminal_value_per_kwh=0.8,
        )

        # Calculate total discharge in second half (low price periods)
        def total_discharge_second_half(result):
            total = 0.0
            for pd in result.period_data[8:]:
                if pd.decision.battery_action < 0:
                    total += abs(pd.decision.battery_action)
            return total

        discharge_no_tv = total_discharge_second_half(result_no_tv)
        discharge_with_tv = total_discharge_second_half(result_with_tv)

        # Terminal value should reduce discharge during low-price periods
        assert discharge_with_tv <= discharge_no_tv, (
            f"Terminal value should reduce low-price discharge: "
            f"without={discharge_no_tv:.2f}, with={discharge_with_tv:.2f}"
        )


class TestTerminalValueDoesNotOverride:
    """Terminal value should not prevent profitable exports."""

    def test_high_sell_price_still_exports(self, battery_settings):
        """When sell price exceeds terminal value, optimizer should still export."""
        # Sell prices much higher than terminal value
        high_sell = [2.0] * 16
        buy = [2.5] * 16
        consumption = [0.25] * 16
        solar = [0.0] * 16

        result = optimize_battery_schedule(
            buy_price=buy,
            sell_price=high_sell,
            home_consumption=consumption,
            battery_settings=battery_settings,
            solar_production=solar,
            initial_soe=5.0,
            terminal_value_per_kwh=0.5,  # Much lower than sell price of 2.0
        )

        # Should still discharge when profitable (sell=2.0 > terminal=0.5 + cycle_cost=0.30)
        total_discharge = 0.0
        for pd in result.period_data:
            action = pd.decision.battery_action
            if action is not None and action < 0:
                total_discharge += abs(action)

        assert (
            total_discharge > 0
        ), "Optimizer should still export when sell price exceeds terminal value + cycle cost"


# Nordpool base prices (SE2) for 2026-11-26, 96 quarter-hours — from production debug export
_NORDPOOL_BASE_2026_11_26 = [
    1.03027,
    1.64971,
    2.02124,
    2.02157,
    1.62029,
    1.67362,
    1.75323,
    1.97644,
    1.61951,
    1.67329,
    1.78826,
    1.8801,
    1.6734,
    1.6734,
    1.6734,
    1.8078,
    1.32893,
    1.61333,
    1.87943,
    2.21234,
    1.81756,
    2.20459,
    2.34774,
    2.38468,
    2.20919,
    2.27106,
    2.5705,
    2.74038,
    3.11068,
    3.36836,
    3.5471,
    3.91762,
    3.59302,
    3.85351,
    3.88832,
    3.79333,
    3.82218,
    3.82982,
    3.86171,
    3.69228,
    3.8406,
    3.7025,
    3.69419,
    3.60616,
    3.75976,
    3.62491,
    3.6239,
    3.62951,
    3.63053,
    3.59302,
    3.58494,
    3.93424,
    3.66028,
    3.72473,
    3.89146,
    3.88237,
    3.67184,
    3.80613,
    3.86609,
    3.92907,
    3.51623,
    3.67802,
    3.88248,
    3.94547,
    3.45021,
    3.8315,
    3.85418,
    3.90415,
    3.83779,
    3.76459,
    3.53385,
    3.40541,
    3.84666,
    3.56709,
    3.60279,
    3.5379,
    3.59808,
    3.27685,
    3.27202,
    3.12179,
    3.04915,
    2.85086,
    2.57028,
    2.29946,
    3.09507,
    2.96056,
    2.77833,
    2.48214,
    2.79248,
    2.59184,
    2.42196,
    2.08894,
    2.34112,
    2.10309,
    1.9761,
    1.87404,
]


class TestTerminalValueProfitabilityGate:
    """End-of-horizon terminal value must count toward the profitability gate."""

    def test_gate_accepts_plan_when_horizon_inventory_has_value(self):
        """Regression: 2026-11-26 prices rejected all-day IDLE despite positive net value."""
        markup_rate = 0.096
        vat_multiplier = 1.25
        additional_costs = 0.7138
        tax_reduction = 0.012
        buy_prices = [
            (p + markup_rate) * vat_multiplier + additional_costs
            for p in _NORDPOOL_BASE_2026_11_26
        ]
        sell_prices = [p + tax_reduction for p in _NORDPOOL_BASE_2026_11_26]
        terminal_value_per_kwh = 4.388

        settings = BatterySettings(
            total_capacity=20.0,
            min_soc=10,
            max_soc=100,
            max_charge_power_kw=15.0,
            max_discharge_power_kw=15.0,
            charging_power_rate=40.0,
            cycle_cost_per_kwh=0.35,
            min_action_profit_threshold=0.0,
            efficiency_charge=0.97,
            efficiency_discharge=0.95,
            standby_loss_kw=0.3,
        )

        result = optimize_battery_schedule(
            buy_price=buy_prices,
            sell_price=sell_prices,
            home_consumption=[0.175] * 96,
            solar_production=[0.0] * 96,
            initial_soe=2.0,
            initial_cost_basis=0.35,
            battery_settings=settings,
            period_duration_hours=0.25,
            terminal_value_per_kwh=terminal_value_per_kwh,
        )

        assert (
            result.economic_summary.total_charged > 10.0
        ), "Profitable overnight arbitrage must not be rejected by the gate"

    def test_gate_ignores_baseline_inventory_at_min_soe(self):
        """Inventory already at minimum must not inflate the profitability gate."""
        flat_prices = [2.0] * 96
        settings = BatterySettings(
            total_capacity=20.0,
            min_soc=10,
            max_soc=100,
            max_charge_power_kw=15.0,
            max_discharge_power_kw=15.0,
            cycle_cost_per_kwh=0.35,
            min_action_profit_threshold=5.0,
            efficiency_charge=0.97,
            efficiency_discharge=0.95,
        )
        # Start with usable energy well above minimum (15 kWh above floor)
        result = optimize_battery_schedule(
            buy_price=flat_prices,
            sell_price=[1.5] * 96,
            home_consumption=[0.175] * 96,
            solar_production=[0.0] * 96,
            initial_soe=17.0,
            battery_settings=settings,
            period_duration_hours=0.25,
            terminal_value_per_kwh=4.0,
        )
        significant_actions = sum(
            1
            for pd in result.period_data
            if pd.decision.battery_action is not None
            and abs(pd.decision.battery_action) > 0.1
        )
        assert significant_actions == 0
