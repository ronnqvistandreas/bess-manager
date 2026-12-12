"""Tests for HA Statistics-based consumption forecast."""

from collections.abc import Callable
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from core.bess.battery_system_manager import BatterySystemManager
from core.bess.exceptions import HAStatisticsUnavailableError
from core.bess.runtime_failure_tracker import RuntimeFailureTracker
from core.bess.settings import BatterySettings, HomeSettings
from core.bess.tests.conftest import MockHomeAssistantController
from core.bess.time_utils import TIMEZONE


def _make_hourly_stats(hourly_kwh: list[float], days: int = 7) -> list[dict]:
    """Build mock HA statistics response with given hourly pattern repeated over days.

    Args:
        hourly_kwh: 24-element list of kWh values per hour-of-day.
        days: Number of days of history to generate.

    Returns:
        List of statistics entries as returned by recorder/statistics_during_period.
    """
    base_date = datetime(2026, 5, 5, 0, 0, tzinfo=TIMEZONE)
    entries = []
    for day in range(days):
        day_start = base_date + timedelta(days=day)
        for hour in range(24):
            start = day_start.replace(hour=hour)
            # Use millisecond epoch timestamps like real HA responses
            start_ms = int(start.timestamp() * 1000)
            end_ms = int(start.replace(minute=59, second=59).timestamp() * 1000)
            entries.append(
                {
                    "start": start_ms,
                    "end": end_ms,
                    "change": hourly_kwh[hour],
                }
            )
    return entries


def _create_manager_with_stats(
    controller: MockHomeAssistantController, stats_response: dict
) -> BatterySystemManager:
    """Create a BatterySystemManager wired to a mock controller with statistics data."""
    controller._statistics_response = stats_response
    controller.sensors = {
        "lifetime_load_consumption": "sensor.load_energy_total",
    }

    battery_settings = BatterySettings()
    home_settings = HomeSettings()
    home_settings.consumption_strategy = "ha_statistics"

    manager = BatterySystemManager.__new__(BatterySystemManager)
    manager._controller = controller
    manager.home_settings = home_settings
    manager.battery_settings = battery_settings
    manager._runtime_failure_tracker = RuntimeFailureTracker()
    manager._tomorrow_consumption_cache = None
    manager._consumption_predictions_date = None

    return manager


class TestHAStatisticsForecastShape:
    """Verify the forecast captures intra-day consumption patterns."""

    def test_peak_hours_higher_than_overnight(self):
        """Evening peak should produce higher forecast values than overnight."""
        hourly_kwh = [0.5] * 24
        hourly_kwh[7] = 2.0  # morning peak
        hourly_kwh[8] = 2.5
        hourly_kwh[17] = 3.0  # evening peak
        hourly_kwh[18] = 4.0
        hourly_kwh[19] = 3.5

        stats = _make_hourly_stats(hourly_kwh)
        controller = MockHomeAssistantController()
        stat_id = "sensor.load_energy_total"
        manager = _create_manager_with_stats(controller, {stat_id: stats})

        with patch("core.bess.battery_system_manager.time_utils") as mock_tu:
            mock_tu.today.return_value = datetime(2026, 5, 12, tzinfo=TIMEZONE).date()
            mock_tu.TIMEZONE = TIMEZONE
            result = manager._get_ha_statistics_forecast()

        assert len(result) == 96

        # Period 72-75 = hour 18 (evening peak at 4.0 kWh/h)
        evening_quarter = result[72]
        # Period 8-11 = hour 2 (overnight at 0.5 kWh/h)
        overnight_quarter = result[8]
        assert evening_quarter > overnight_quarter * 3

    def test_total_daily_kwh_preserved(self):
        """Sum of 96 quarterly values should match expected daily total."""
        hourly_kwh = [1.0] * 24  # 24 kWh/day
        stats = _make_hourly_stats(hourly_kwh)
        controller = MockHomeAssistantController()
        stat_id = "sensor.load_energy_total"
        manager = _create_manager_with_stats(controller, {stat_id: stats})

        with patch("core.bess.battery_system_manager.time_utils") as mock_tu:
            mock_tu.today.return_value = datetime(2026, 5, 12, tzinfo=TIMEZONE).date()
            mock_tu.TIMEZONE = TIMEZONE
            result = manager._get_ha_statistics_forecast()

        assert abs(sum(result) - 24.0) < 0.01

    def test_quarter_hour_expansion_is_uniform_within_hour(self):
        """Each hour's kWh should be split evenly across its 4 quarter-hours."""
        hourly_kwh = [float(h) for h in range(24)]  # 0, 1, 2, ... 23
        stats = _make_hourly_stats(hourly_kwh)
        controller = MockHomeAssistantController()
        stat_id = "sensor.load_energy_total"
        manager = _create_manager_with_stats(controller, {stat_id: stats})

        with patch("core.bess.battery_system_manager.time_utils") as mock_tu:
            mock_tu.today.return_value = datetime(2026, 5, 12, tzinfo=TIMEZONE).date()
            mock_tu.TIMEZONE = TIMEZONE
            result = manager._get_ha_statistics_forecast()

        # Hour 10 (periods 40-43) should each be 10.0 / 4 = 2.5
        for period in range(40, 44):
            assert abs(result[period] - 2.5) < 0.001


class TestHAStatisticsPartialData:
    """Verify behavior with incomplete data."""

    def test_partial_days_still_produces_forecast(self):
        """4 days of data (the minimum for a day type) should still work."""
        hourly_kwh = [2.0] * 24
        stats = _make_hourly_stats(hourly_kwh, days=4)
        controller = MockHomeAssistantController()
        stat_id = "sensor.load_energy_total"
        manager = _create_manager_with_stats(controller, {stat_id: stats})

        with patch("core.bess.battery_system_manager.time_utils") as mock_tu:
            mock_tu.today.return_value = datetime(2026, 5, 12, tzinfo=TIMEZONE).date()
            mock_tu.TIMEZONE = TIMEZONE
            result = manager._get_ha_statistics_forecast()

        assert len(result) == 96
        assert abs(sum(result) - 48.0) < 0.01  # 2.0 * 24 = 48 kWh/day

    def test_too_few_days_of_either_type_raises_error(self):
        stats = _make_hourly_stats([2.0] * 24, days=3)
        with pytest.raises(HAStatisticsUnavailableError, match="weekday or weekend"):
            _forecast_for(stats, datetime(2026, 5, 12).date())

    def test_no_data_raises_error(self):
        """Empty statistics should raise HAStatisticsUnavailableError."""
        controller = MockHomeAssistantController()
        stat_id = "sensor.load_energy_total"
        manager = _create_manager_with_stats(controller, {stat_id: []})

        with patch("core.bess.battery_system_manager.time_utils") as mock_tu:
            mock_tu.today.return_value = datetime(2026, 5, 12, tzinfo=TIMEZONE).date()
            mock_tu.TIMEZONE = TIMEZONE
            with pytest.raises(HAStatisticsUnavailableError):
                manager._get_ha_statistics_forecast()

    def test_empty_response_raises_error(self):
        """No matching statistic_id in response should raise."""
        controller = MockHomeAssistantController()
        manager = _create_manager_with_stats(controller, {})

        with patch("core.bess.battery_system_manager.time_utils") as mock_tu:
            mock_tu.today.return_value = datetime(2026, 5, 12, tzinfo=TIMEZONE).date()
            mock_tu.TIMEZONE = TIMEZONE
            with pytest.raises(HAStatisticsUnavailableError):
                manager._get_ha_statistics_forecast()

    def test_too_few_hours_raises_error(self):
        """Fewer than 12 hours with data should raise."""
        # Only provide data for hours 0-10 (11 hours)
        stats = []
        base_date = datetime(2026, 5, 5, 0, 0, tzinfo=TIMEZONE)
        for day in range(7):
            for hour in range(11):
                start = (base_date + timedelta(days=day)).replace(hour=hour)
                start_ms = int(start.timestamp() * 1000)
                stats.append(
                    {
                        "start": start_ms,
                        "end": start_ms,
                        "change": 1.0,
                    }
                )

        controller = MockHomeAssistantController()
        stat_id = "sensor.load_energy_total"
        manager = _create_manager_with_stats(controller, {stat_id: stats})

        with patch("core.bess.battery_system_manager.time_utils") as mock_tu:
            mock_tu.today.return_value = datetime(2026, 5, 12, tzinfo=TIMEZONE).date()
            mock_tu.TIMEZONE = TIMEZONE
            with pytest.raises(HAStatisticsUnavailableError, match="11/24 hours"):
                manager._get_ha_statistics_forecast()


class TestHAStatisticsTrimmedMean:
    """Verify outlier-robust trimmed mean averaging."""

    def test_ev_spike_filtered_out(self):
        """A single-day EV charging spike should be trimmed from the average."""
        # 7 days: 6 normal days at 1.0 kWh/h, 1 day with 10.0 kWh spike at hour 22
        base_date = datetime(2026, 5, 5, 0, 0, tzinfo=TIMEZONE)
        entries = []
        for day in range(7):
            day_start = base_date + timedelta(days=day)
            for hour in range(24):
                start = day_start.replace(hour=hour)
                start_ms = int(start.timestamp() * 1000)
                end_ms = int(start.replace(minute=59, second=59).timestamp() * 1000)
                # Spike on day 3, hour 22
                kwh = 10.0 if (day == 3 and hour == 22) else 1.0
                entries.append({"start": start_ms, "end": end_ms, "change": kwh})

        controller = MockHomeAssistantController()
        stat_id = "sensor.load_energy_total"
        manager = _create_manager_with_stats(controller, {stat_id: entries})

        with patch("core.bess.battery_system_manager.time_utils") as mock_tu:
            mock_tu.today.return_value = datetime(2026, 5, 12, tzinfo=TIMEZONE).date()
            mock_tu.TIMEZONE = TIMEZONE
            result = manager._get_ha_statistics_forecast()

        # Hour 22 = periods 88-91.  Without trimming: (6*1.0 + 10.0)/7 = 2.28
        # With trimming (drop min+max from 7 values): mean of [1,1,1,1,1] = 1.0
        hour_22_quarter = result[88]
        assert abs(hour_22_quarter - 0.25) < 0.01  # 1.0 kWh/h / 4 = 0.25 kWh/qh

    def test_uniform_data_unaffected_by_trimming(self):
        """Trimming identical values should produce the same result as plain mean."""
        hourly_kwh = [2.0] * 24
        stats = _make_hourly_stats(hourly_kwh)
        controller = MockHomeAssistantController()
        stat_id = "sensor.load_energy_total"
        manager = _create_manager_with_stats(controller, {stat_id: stats})

        with patch("core.bess.battery_system_manager.time_utils") as mock_tu:
            mock_tu.today.return_value = datetime(2026, 5, 12, tzinfo=TIMEZONE).date()
            mock_tu.TIMEZONE = TIMEZONE
            result = manager._get_ha_statistics_forecast()

        assert abs(sum(result) - 48.0) < 0.01  # 2.0 * 24 = 48 kWh/day


class TestHAStatisticsDispatch:
    """Verify the consumption strategy dispatch works."""

    def test_ha_statistics_strategy_dispatches_correctly(self):
        """consumption_strategy='ha_statistics' should use the HA statistics path."""
        hourly_kwh = [1.5] * 24
        stats = _make_hourly_stats(hourly_kwh)
        controller = MockHomeAssistantController()
        stat_id = "sensor.load_energy_total"
        manager = _create_manager_with_stats(controller, {stat_id: stats})

        with patch("core.bess.battery_system_manager.time_utils") as mock_tu:
            mock_tu.today.return_value = datetime(2026, 5, 12, tzinfo=TIMEZONE).date()
            mock_tu.TIMEZONE = TIMEZONE
            result = manager._get_consumption_forecast()

        assert len(result) == 96
        assert abs(sum(result) - 36.0) < 0.01  # 1.5 * 24 = 36 kWh/day

    def test_missing_sensor_config_raises(self):
        """Missing lifetime_load_consumption sensor should raise."""
        controller = MockHomeAssistantController()
        manager = _create_manager_with_stats(controller, {})
        controller.sensors = {}  # Clear sensor mappings

        with patch("core.bess.battery_system_manager.time_utils") as mock_tu:
            mock_tu.today.return_value = datetime(2026, 5, 12, tzinfo=TIMEZONE).date()
            mock_tu.TIMEZONE = TIMEZONE
            with pytest.raises(HAStatisticsUnavailableError):
                manager._get_ha_statistics_forecast()

    def test_missing_sensor_falls_back_from_dispatch(self):
        """Dispatch should fall back to fixed when sensor is not configured."""
        controller = MockHomeAssistantController()
        manager = _create_manager_with_stats(controller, {})
        controller.sensors = {}
        manager.home_settings.default_hourly = 3.0

        # Override mock to raise like the real controller does for missing sensors
        def strict_resolve(sensor_key):
            raise ValueError(f"No entity ID configured for sensor '{sensor_key}'")

        controller._resolve_entity_id = strict_resolve

        result = manager._get_consumption_forecast()
        assert len(result) == 96
        assert all(v == 3.0 / 4.0 for v in result)

    def test_fallback_to_fixed_on_insufficient_data(self):
        """Dispatch should fall back to fixed profile when data is insufficient."""
        # Only 11 hours of data — below the 12-hour minimum
        stats = []
        base_date = datetime(2026, 5, 5, 0, 0, tzinfo=TIMEZONE)
        for day in range(7):
            for hour in range(11):
                start = (base_date + timedelta(days=day)).replace(hour=hour)
                start_ms = int(start.timestamp() * 1000)
                stats.append({"start": start_ms, "end": start_ms, "change": 1.0})

        controller = MockHomeAssistantController()
        stat_id = "sensor.load_energy_total"
        manager = _create_manager_with_stats(controller, {stat_id: stats})
        manager.home_settings.default_hourly = 4.0

        with patch("core.bess.battery_system_manager.time_utils") as mock_tu:
            mock_tu.today.return_value = datetime(2026, 5, 12, tzinfo=TIMEZONE).date()
            mock_tu.TIMEZONE = TIMEZONE
            result = manager._get_consumption_forecast()

        assert len(result) == 96
        assert all(v == 4.0 / 4.0 for v in result)


class TestForecastIsBaseLoad:
    """History is converted to base load (consumption excluding standby loss)
    according to the battery state in each historical hour (ADR-0005)."""

    @staticmethod
    def _soc_stats(soc_min: float, soc_max: float) -> list[dict]:
        entries = _make_hourly_stats([0.0] * 24)
        return [
            {"start": e["start"], "end": e["end"], "min": soc_min, "max": soc_max}
            for e in entries
        ]

    def _forecast(
        self, soc: list[dict] | None, extra: dict | None = None
    ) -> tuple[BatterySystemManager, list[float]]:
        stats = {"sensor.load_energy_total": _make_hourly_stats([2.0] * 24)}
        if soc is not None:
            stats["sensor.soc"] = soc
        stats.update(extra or {})
        controller = MockHomeAssistantController()
        manager = _create_manager_with_stats(controller, stats)
        controller.sensors["battery_soc"] = "sensor.soc"
        controller.sensors["lifetime_battery_charged"] = "sensor.charged"
        controller.sensors["lifetime_solar_energy"] = "sensor.solar"
        manager.battery_settings.standby_loss_kw = 0.3
        with patch("core.bess.battery_system_manager.time_utils") as mock_tu:
            mock_tu.today.return_value = datetime(2026, 5, 12, tzinfo=TIMEZONE).date()
            mock_tu.TIMEZONE = TIMEZONE
            return manager, manager._get_ha_statistics_forecast()

    def test_history_at_floor_is_already_base_load(self):
        _, result = self._forecast(self._soc_stats(10.0, 10.0))
        assert abs(sum(result) - 48.0) < 0.01

    def test_history_online_has_standby_removed(self):
        _, result = self._forecast(self._soc_stats(50.0, 50.0))
        assert abs(sum(result) - 24 * 1.7) < 0.01

    def test_hour_crossing_floor_has_half_standby_removed(self):
        _, result = self._forecast(self._soc_stats(10.0, 50.0))
        assert abs(sum(result) - 24 * 1.85) < 0.01

    def test_solar_charging_at_floor_is_base_load(self):
        charged = [
            {"start": e["start"], "change": 1.0} for e in _make_hourly_stats([0.0] * 24)
        ]
        solar = [{**c, "change": 2.0} for c in charged]
        _, result = self._forecast(
            self._soc_stats(10.0, 30.0),
            {"sensor.charged": charged, "sensor.solar": solar},
        )
        assert abs(sum(result) - 48.0) < 0.01

    def test_grid_charging_hour_counts_as_online(self):
        charged = [
            {"start": e["start"], "change": 1.0} for e in _make_hourly_stats([0.0] * 24)
        ]
        solar = [{**c, "change": 0.0} for c in charged]
        _, result = self._forecast(
            self._soc_stats(10.0, 30.0),
            {"sensor.charged": charged, "sensor.solar": solar},
        )
        assert abs(sum(result) - 24 * 1.7) < 0.01

    def test_missing_soc_assumes_online_and_raises_notice(self):
        manager, result = self._forecast(None)
        assert abs(sum(result) - 24 * 1.7) < 0.01
        assert manager._runtime_failure_tracker.has_active_failure(
            "HA_STATISTICS_NO_SOC"
        )

    def test_hour_without_soc_is_dropped(self):
        soc = [e for e in self._soc_stats(50.0, 50.0) if True]
        # Drop hour 3 on every day: that hour has no samples, others stay.
        soc = [
            e
            for e in soc
            if datetime.fromtimestamp(e["start"] / 1000, tz=TIMEZONE).hour != 3
        ]
        _, result = self._forecast(soc)
        assert result[12] == 0.0 and abs(result[0] - 1.7 / 4) < 0.001


def _make_dated_stats(
    first_day: datetime, days: int, kwh_for: Callable[[datetime], float]
) -> list[dict]:
    """Hourly stats for consecutive days; kwh_for(date, hour) gives the value."""
    entries = []
    for day in range(days):
        day_start = first_day + timedelta(days=day)
        for hour in range(24):
            start = day_start.replace(hour=hour)
            entries.append(
                {
                    "start": int(start.timestamp() * 1000),
                    "change": kwh_for(start.date(), hour),
                }
            )
    return entries


def _forecast_for(stats: list[dict], target_date, today=None) -> list[float]:
    controller = MockHomeAssistantController()
    manager = _create_manager_with_stats(
        controller, {"sensor.load_energy_total": stats}
    )
    today = today or datetime(2026, 5, 12, tzinfo=TIMEZONE).date()
    with patch("core.bess.battery_system_manager.time_utils") as mock_tu:
        mock_tu.today.return_value = today
        mock_tu.TIMEZONE = TIMEZONE
        return manager._get_ha_statistics_forecast(target_date)


class TestDayTypeProfiles:
    """Weekday and weekend/holiday profiles are kept separately."""

    # 28 days ending Mon 2026-05-11: weekdays 1.0 kWh/h, weekends 3.0 kWh/h
    STATS_START = datetime(2026, 4, 14, tzinfo=TIMEZONE)

    def _weekend_heavy_stats(self) -> list[dict]:
        return _make_dated_stats(
            self.STATS_START, 28, lambda d, h: 3.0 if d.weekday() >= 5 else 1.0
        )

    def test_weekend_target_uses_weekend_profile(self):
        result = _forecast_for(
            self._weekend_heavy_stats(), datetime(2026, 5, 16).date()  # Saturday
        )
        assert abs(sum(result) - 72.0) < 0.01

    def test_weekday_target_uses_weekday_profile(self):
        result = _forecast_for(
            self._weekend_heavy_stats(), datetime(2026, 5, 12).date()  # Tuesday
        )
        assert abs(sum(result) - 24.0) < 0.01

    def test_two_unusual_evenings_do_not_raise_the_forecast(self):
        """Median ignores several one-off loads, unlike a single-min/max trim."""
        stats = _make_dated_stats(
            self.STATS_START,
            28,
            lambda d, h: 8.0 if h == 22 and d.day in (15, 20) and d.month == 4 else 1.0,
        )
        result = _forecast_for(stats, datetime(2026, 5, 12).date())
        assert abs(result[88] - 0.25) < 0.001

    def test_public_holiday_uses_weekend_profile(self):
        # Fri 2026-05-15 is a normal weekday, Thu 2026-05-14 is Ascension Day
        result = _forecast_for(
            self._weekend_heavy_stats(), datetime(2026, 5, 14).date()
        )
        assert abs(sum(result) - 72.0) < 0.01

    def test_history_older_than_four_weeks_is_ignored_by_query_window(self):
        """Only the last 28 days are requested from Home Assistant."""
        controller = MockHomeAssistantController()
        manager = _create_manager_with_stats(
            controller, {"sensor.load_energy_total": self._weekend_heavy_stats()}
        )
        requested = {}
        original = controller.get_statistics_during_period

        def spy(statistic_ids, start_time, end_time=None, period="hour", types=None):
            requested["start"] = start_time
            return original(statistic_ids, start_time, end_time, period, types)

        controller.get_statistics_during_period = spy
        with patch("core.bess.battery_system_manager.time_utils") as mock_tu:
            mock_tu.today.return_value = datetime(2026, 5, 12, tzinfo=TIMEZONE).date()
            mock_tu.TIMEZONE = TIMEZONE
            manager._get_ha_statistics_forecast()
        assert requested["start"].startswith("2026-04-14")

    def test_falls_back_to_other_day_type_when_target_type_has_too_few_days(self):
        # 14 days (Tue 05-05 .. Mon 05-18 is not needed): use Mon-Fri only plus
        # a single weekend day, so weekends are short
        stats = _make_dated_stats(
            datetime(2026, 5, 4, tzinfo=TIMEZONE),  # Monday
            6,  # Mon..Sat: 5 weekdays, 1 weekend day
            lambda d, h: 3.0 if d.weekday() >= 5 else 1.0,
        )
        result = _forecast_for(stats, datetime(2026, 5, 16).date())  # Saturday
        assert abs(sum(result) - 24.0) < 0.01  # weekday profile, not the lone 3.0 day


class TestTomorrowConsumptionForecast:
    """The extended horizon uses tomorrow's own day-type profile."""

    def _manager(self) -> BatterySystemManager:
        stats = _make_dated_stats(
            datetime(2026, 4, 14, tzinfo=TIMEZONE),
            28,
            lambda d, h: 3.0 if d.weekday() >= 5 else 1.0,
        )
        controller = MockHomeAssistantController()
        return _create_manager_with_stats(
            controller, {"sensor.load_energy_total": stats}
        )

    def _tomorrow(self, manager, today, today_forecast):
        with patch("core.bess.battery_system_manager.time_utils") as mock_tu:
            mock_tu.today.return_value = today
            mock_tu.TIMEZONE = TIMEZONE
            return manager._get_tomorrow_consumption_forecast(today_forecast)

    def test_friday_to_saturday_uses_weekend_profile(self):
        friday_forecast = [0.25] * 96  # 24 kWh/day, the weekday profile
        result = self._tomorrow(
            self._manager(), datetime(2026, 5, 15).date(), friday_forecast
        )
        assert abs(sum(result) - 72.0) < 0.01

    def test_non_statistics_strategy_repeats_today(self):
        manager = self._manager()
        manager.home_settings.consumption_strategy = "fixed"
        today_forecast = [0.2] * 96
        result = self._tomorrow(manager, datetime(2026, 5, 15).date(), today_forecast)
        assert result == today_forecast

    def test_unavailable_statistics_repeats_today(self):
        manager = self._manager()
        manager._controller._statistics_response = {}
        today_forecast = [0.2] * 96
        result = self._tomorrow(manager, datetime(2026, 5, 15).date(), today_forecast)
        assert result == today_forecast


def test_saturday_plan_uses_weekend_profile_after_friday_night_refresh():
    """The 23:55 refresh prepares the next day, so Saturday's plan is not Friday's."""
    stats = _make_dated_stats(
        datetime(2026, 4, 14, tzinfo=TIMEZONE),
        28,
        lambda d, h: 3.0 if d.weekday() >= 5 else 1.0,
    )
    controller = MockHomeAssistantController()
    controller.get_solar_forecast = lambda: [0.0] * 96
    manager = _create_manager_with_stats(
        controller, {"sensor.load_energy_total": stats}
    )
    manager._consumption_predictions = None
    manager._solar_predictions = None
    manager.historical_store = MagicMock()
    manager.historical_store.get_today_periods.return_value = []

    with patch("core.bess.battery_system_manager.time_utils") as mock_tu:
        mock_tu.TIMEZONE = TIMEZONE
        mock_tu.today.return_value = datetime(2026, 5, 15).date()  # Friday 23:55
        manager._handle_special_cases(95, prepare_next_day=True)

        mock_tu.today.return_value = datetime(2026, 5, 16).date()  # Saturday 00:00
        _, data = manager._gather_optimization_data(
            0, current_soc=50.0, prepare_next_day=False, period_count=96
        )

    assert abs(sum(data["full_consumption"]) - 72.0) < 0.01


def test_saturday_plan_refreshes_forecast_cached_on_friday():
    """A forecast cached on Friday (restart or missed 23:55 job) is not reused on Saturday."""
    stats = _make_dated_stats(
        datetime(2026, 4, 14, tzinfo=TIMEZONE),
        28,
        lambda d, h: 3.0 if d.weekday() >= 5 else 1.0,
    )
    controller = MockHomeAssistantController()
    controller.get_solar_forecast = lambda: [0.0] * 96
    manager = _create_manager_with_stats(
        controller, {"sensor.load_energy_total": stats}
    )
    manager._consumption_predictions = None
    manager._solar_predictions = None
    manager.historical_store = MagicMock()
    manager.historical_store.get_today_periods.return_value = []

    with patch("core.bess.battery_system_manager.time_utils") as mock_tu:
        mock_tu.TIMEZONE = TIMEZONE
        mock_tu.today.return_value = datetime(2026, 5, 15).date()  # Friday startup
        manager._fetch_predictions()

        mock_tu.today.return_value = datetime(2026, 5, 16).date()  # Saturday
        _, data = manager._gather_optimization_data(
            0, current_soc=50.0, prepare_next_day=False, period_count=96
        )

    assert abs(sum(data["full_consumption"]) - 72.0) < 0.01


def test_charging_hours_without_solar_statistics_count_as_solar_charged():
    charged = [
        {"start": e["start"], "change": 1.0} for e in _make_hourly_stats([0.0] * 24)
    ]
    _, result = TestForecastIsBaseLoad()._forecast(
        TestForecastIsBaseLoad._soc_stats(10.0, 30.0), {"sensor.charged": charged}
    )
    assert abs(sum(result) - 48.0) < 0.01
