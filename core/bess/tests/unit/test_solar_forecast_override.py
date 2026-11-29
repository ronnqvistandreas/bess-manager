"""Tests for solar forecast override (panels covered / snow)."""

from unittest.mock import patch

import core.bess.time_utils as time_utils
from core.bess.battery_system_manager import BatterySystemManager
from core.bess.price_manager import MockSource
from core.bess.tests.conftest import MockHomeAssistantController


class OverrideController(MockHomeAssistantController):
    """Mock with controllable override and PV power."""

    def __init__(
        self,
        override_active: bool = False,
        pv_watts: float = 0.0,
    ) -> None:
        super().__init__()
        self.override_active = override_active
        self.pv_watts = pv_watts
        self.clear_calls = 0
        self.sensors["solar_forecast_today"] = "sensor.solcast_forecast_today"
        self.sensors["solar_forecast_override"] = "input_boolean.panels_covered"

    def get_solar_forecast_override_active(self) -> bool:
        return self.override_active

    def clear_solar_forecast_override(self) -> None:
        self.clear_calls += 1
        self.override_active = False

    def get_pv_power(self) -> float:
        return self.pv_watts


def _make_system(controller: OverrideController | None = None) -> BatterySystemManager:
    if controller is None:
        controller = OverrideController()
    return BatterySystemManager(
        controller=controller,
        price_source=MockSource([0.5] * 96),
        addon_options={"inverter": {"platform": "growatt_server_min"}},
    )


class TestGatherOptimizationDataOverride:
    def test_future_solar_zeroed_when_override_active(self):
        controller = OverrideController(override_active=True)
        controller.solar_forecast = [2.0] * 96
        system = _make_system(controller)

        result = system._gather_optimization_data(
            period=10, current_soc=50.0, prepare_next_day=False, period_count=96
        )

        assert result is not None
        _, data = result
        assert data["full_solar"][:10] == [2.0] * 10
        assert all(v == 0.0 for v in data["full_solar"][10:])

    def test_solar_unchanged_when_override_inactive(self):
        controller = OverrideController(override_active=False)
        controller.solar_forecast = [2.0] * 96
        system = _make_system(controller)

        result = system._gather_optimization_data(
            period=10, current_soc=50.0, prepare_next_day=False, period_count=96
        )

        assert result is not None
        _, data = result
        assert data["full_solar"] == [2.0] * 96

    def test_override_ignored_without_solcast(self):
        controller = OverrideController(override_active=True)
        controller.solar_forecast = [2.0] * 96
        controller.sensors.pop("solar_forecast_today")
        system = _make_system(controller)

        result = system._gather_optimization_data(
            period=0, current_soc=50.0, prepare_next_day=False, period_count=96
        )

        assert result is not None
        _, data = result
        assert data["full_solar"] == [2.0] * 96

    def test_prepare_next_day_zeros_all_solar_when_override_active(self):
        controller = OverrideController(override_active=True)
        controller.solar_forecast = [1.5] * 96
        system = _make_system(controller)

        result = system._gather_optimization_data(
            period=0, current_soc=50.0, prepare_next_day=True, period_count=96
        )

        assert result is not None
        _, data = result
        assert all(v == 0.0 for v in data["full_solar"])


class TestMonitorSolarForecastOverride:
    def test_toggle_triggers_schedule_update(self):
        controller = OverrideController(override_active=False)
        system = _make_system(controller)
        system._last_solar_forecast_override_active = False

        with patch.object(system, "update_battery_schedule") as mock_update:
            controller.override_active = True
            system.monitor_solar_forecast_override()
            mock_update.assert_called_once()

    def test_auto_clear_after_sustained_production(self):
        # Period forecast 0.5 kWh/15min → 2000 W expected; 50% = 1000 W
        controller = OverrideController(override_active=True, pv_watts=1500.0)
        controller.solar_forecast[20] = 0.5
        system = _make_system(controller)
        system._last_solar_forecast_override_active = True
        system._solar_forecast_override_clear_streak = 29

        with patch.object(time_utils, "get_current_period_index", return_value=20):
            with patch.object(system, "update_battery_schedule"):
                system.monitor_solar_forecast_override()

        assert controller.clear_calls == 1
        assert system._solar_forecast_override_clear_streak == 0

    def test_auto_clear_resets_streak_when_pv_below_threshold(self):
        controller = OverrideController(override_active=True, pv_watts=100.0)
        controller.solar_forecast[20] = 0.5
        system = _make_system(controller)
        system._last_solar_forecast_override_active = True
        system._solar_forecast_override_clear_streak = 10

        with patch.object(time_utils, "get_current_period_index", return_value=20):
            system.monitor_solar_forecast_override()

        assert controller.clear_calls == 0
        assert system._solar_forecast_override_clear_streak == 0
