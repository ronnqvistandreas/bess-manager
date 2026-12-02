"""Tests for InfluxDB 7-day average consumption forecast."""

from datetime import date, datetime, timedelta
from unittest.mock import patch

from core.bess.battery_system_manager import BatterySystemManager
from core.bess.runtime_failure_tracker import RuntimeFailureTracker
from core.bess.settings import BatterySettings, HomeSettings
from core.bess.tests.conftest import MockHomeAssistantController
from core.bess.time_utils import TIMEZONE


def _make_influxdb_profile(kw_value: float) -> dict:
    """Build a mock influxdb period_data dict with a constant kW value for all 96 periods."""
    sensor_key = "sensor.local_load_power"
    return {period: {sensor_key: kw_value} for period in range(96)}


def _create_manager_with_influxdb(
    kw_value: float,
    standby_loss_kw: float = 0.0,
    default_hourly: float = 1.0,
) -> BatterySystemManager:
    controller = MockHomeAssistantController()
    controller.sensors = {"local_load_power": "local_load_power"}

    battery_settings = BatterySettings()
    battery_settings.standby_loss_kw = standby_loss_kw

    home_settings = HomeSettings()
    home_settings.consumption_strategy = "influxdb_7d_avg"
    home_settings.default_hourly = default_hourly

    manager = BatterySystemManager.__new__(BatterySystemManager)
    manager._controller = controller
    manager.home_settings = home_settings
    manager.battery_settings = battery_settings
    manager._runtime_failure_tracker = RuntimeFailureTracker()

    return manager, kw_value


def _run_forecast_with(manager, kw_value, mock_tu) -> list[float]:
    period_data = _make_influxdb_profile(kw_value)
    mock_tu.today.return_value = date(2026, 5, 12)
    with patch(
        "core.bess.battery_system_manager.get_power_sensor_data_batch",
        lambda sensors, target_date: {"status": "success", "data": period_data},
    ):
        return manager._get_influxdb_7d_avg_forecast()


def _run_forecast(manager: BatterySystemManager, kw_value: float) -> list[float]:
    period_data = _make_influxdb_profile(kw_value)

    def mock_batch(sensors, target_date):
        return {"status": "success", "data": period_data}

    with (
        patch(
            "core.bess.battery_system_manager.get_power_sensor_data_batch", mock_batch
        ),
        patch("core.bess.battery_system_manager.time_utils") as mock_tu,
    ):
        mock_tu.today.return_value = date(2026, 5, 12)
        return manager._get_influxdb_7d_avg_forecast()


class TestInfluxdbForecastIsBaseLoad:
    """Each 15-minute sample is converted to base load using the HA battery
    state of its hour (ADR-0005)."""

    def _forecast(self, soc_pct: float | None) -> list[float]:
        manager, kwh_value = _create_manager_with_influxdb(
            kw_value=0.5, standby_loss_kw=0.3
        )
        controller = manager._controller
        controller.sensors["battery_soc"] = "sensor.soc"
        controller._statistics_response = {}
        if soc_pct is not None:
            base = datetime(2026, 5, 5, tzinfo=TIMEZONE)
            controller._statistics_response = {
                "sensor.soc": [
                    {
                        "start": int((base + timedelta(hours=h)).timestamp() * 1000),
                        "min": soc_pct,
                        "max": soc_pct,
                    }
                    for h in range(24 * 7)
                ]
            }
        with patch("core.bess.battery_system_manager.time_utils") as mock_tu:
            mock_tu.TIMEZONE = TIMEZONE
            return _run_forecast_with(manager, kwh_value, mock_tu)

    def test_online_history_has_standby_removed(self):
        result = self._forecast(soc_pct=50.0)
        assert all(abs(v - 0.425) < 0.001 for v in result)

    def test_history_at_floor_is_already_base_load(self):
        result = self._forecast(soc_pct=10.0)
        assert all(abs(v - 0.5) < 0.001 for v in result)

    def test_missing_soc_assumes_online(self):
        result = self._forecast(soc_pct=None)
        assert all(abs(v - 0.425) < 0.001 for v in result)
