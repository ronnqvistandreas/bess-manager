"""Behavior tests for unresponsive-battery detection.

A battery is unresponsive when it is commanded to charge or discharge, the
measured conditions force it to move, and yet it does not.
"""

from datetime import datetime

from core.bess.battery_responsiveness_monitor import BatteryResponsivenessMonitor
from core.bess.models import DecisionData, EnergyData, PeriodData
from core.bess.settings import BatterySettings

CAPACITY_KWH = 20.0


def make_monitor() -> BatteryResponsivenessMonitor:
    return BatteryResponsivenessMonitor(
        BatterySettings(total_capacity=CAPACITY_KWH, min_soc=10.0, max_soc=100.0)
    )


def make_period(
    period: int,
    intent: str,
    soc_percent: float = 50.0,
    solar: float = 0.0,
    load: float = 0.3,
    charged: float = 0.0,
    discharged: float = 0.0,
    day: int = 8,
) -> PeriodData:
    soe = CAPACITY_KWH * soc_percent / 100.0
    energy = EnergyData(
        solar_production=solar,
        home_consumption=load,
        battery_charged=charged,
        battery_discharged=discharged,
        grid_imported=max(0.0, load - solar + charged - discharged),
        grid_exported=max(0.0, solar - load - charged + discharged),
        battery_soe_start=soe,
        battery_soe_end=soe + charged - discharged,
    )
    return PeriodData(
        period=period,
        energy=energy,
        timestamp=datetime(2026, 12, day, period // 4, (period % 4) * 15),
        data_source="actual",
        decision=DecisionData(strategic_intent=intent),
    )


def grid_charging_with_dead_battery(period: int) -> PeriodData:
    return make_period(period, "GRID_CHARGING")


class TestAlerting:
    def test_alert_raised_after_four_grid_charging_periods_without_charging(self):
        monitor = make_monitor()

        events = [
            monitor.record_period(grid_charging_with_dead_battery(p))
            for p in range(72, 76)
        ]

        assert events[-1] == "alert"
        assert "alert" not in events[:-1]
        assert monitor.is_unresponsive

    def test_alert_when_solar_surplus_is_not_stored_in_load_first_mode(self):
        monitor = make_monitor()

        events = [
            monitor.record_period(make_period(p, "IDLE", solar=0.8, load=0.3))
            for p in range(40, 44)
        ]

        assert events[-1] == "alert"

    def test_alert_when_load_support_does_not_discharge(self):
        monitor = make_monitor()

        events = [
            monitor.record_period(make_period(p, "LOAD_SUPPORT", load=0.6))
            for p in range(80, 84)
        ]

        assert events[-1] == "alert"

    def test_alert_when_export_arbitrage_does_not_discharge(self):
        monitor = make_monitor()

        events = [
            monitor.record_period(make_period(p, "EXPORT_ARBITRAGE"))
            for p in range(76, 80)
        ]

        assert events[-1] == "alert"


class TestLegitimateStationaryBattery:
    def assert_no_alert(self, periods: list[PeriodData]) -> None:
        monitor = make_monitor()
        events = [monitor.record_period(p) for p in periods]
        assert "alert" not in events
        assert not monitor.is_unresponsive

    def test_charge_limit_reached(self):
        self.assert_no_alert(
            [make_period(p, "GRID_CHARGING", soc_percent=98.0) for p in range(72, 80)]
        )

    def test_night_idle(self):
        self.assert_no_alert([make_period(p, "IDLE") for p in range(0, 20)])

    def test_dormant_hold_at_reserve(self):
        self.assert_no_alert(
            [
                make_period(p, "LOAD_SUPPORT", soc_percent=10.0, load=0.6)
                for p in range(80, 90)
            ]
        )

    def test_solar_storage_without_sun_or_load_deficit(self):
        self.assert_no_alert(
            [
                make_period(p, "SOLAR_STORAGE", solar=0.0, load=0.04)
                for p in range(40, 50)
            ]
        )

    def test_frozen_cloud_data_is_neutral(self):
        self.assert_no_alert(
            [make_period(p, "GRID_CHARGING", load=0.0) for p in range(72, 82)]
        )

    def test_solar_surplus_below_threshold_is_neutral(self):
        self.assert_no_alert(
            [make_period(p, "IDLE", solar=0.4, load=0.3) for p in range(40, 50)]
        )


class TestEpisodeLifecycle:
    def test_settings_resent_once_at_third_qualifying_period(self):
        monitor = make_monitor()

        events = [
            monitor.record_period(grid_charging_with_dead_battery(p))
            for p in range(72, 76)
        ]

        assert events == ["none", "none", "resend", "alert"]

    def test_movement_restores_normal_operation_without_alert(self):
        monitor = make_monitor()
        for p in range(72, 75):
            monitor.record_period(grid_charging_with_dead_battery(p))

        monitor.record_period(make_period(75, "GRID_CHARGING", charged=1.2))
        events = [
            monitor.record_period(grid_charging_with_dead_battery(p))
            for p in range(76, 78)
        ]

        assert "alert" not in events
        assert not monitor.is_unresponsive

    def test_neutral_periods_do_not_reset_the_count(self):
        monitor = make_monitor()
        monitor.record_period(grid_charging_with_dead_battery(72))
        monitor.record_period(grid_charging_with_dead_battery(73))
        monitor.record_period(make_period(74, "IDLE"))
        monitor.record_period(grid_charging_with_dead_battery(75))
        event = monitor.record_period(grid_charging_with_dead_battery(76))

        assert event == "alert"

    def test_alert_is_raised_once_per_day_while_unresponsive(self):
        monitor = make_monitor()
        for p in range(72, 76):
            monitor.record_period(grid_charging_with_dead_battery(p))

        same_day = monitor.record_period(grid_charging_with_dead_battery(76))
        next_day = monitor.record_period(make_period(1, "GRID_CHARGING", day=9))
        next_day_again = monitor.record_period(make_period(2, "GRID_CHARGING", day=9))

        assert same_day == "none"
        assert next_day == "alert"
        assert next_day_again == "none"

    def test_recovery_clears_the_alert(self):
        monitor = make_monitor()
        for p in range(72, 76):
            monitor.record_period(grid_charging_with_dead_battery(p))

        event = monitor.record_period(make_period(76, "GRID_CHARGING", charged=1.3))

        assert event == "recovered"
        assert not monitor.is_unresponsive

    def test_neutral_movement_does_not_clear_the_alert(self):
        monitor = make_monitor()
        for p in range(72, 76):
            monitor.record_period(grid_charging_with_dead_battery(p))

        event = monitor.record_period(make_period(76, "IDLE", discharged=0.1))

        assert event == "none"
        assert monitor.is_unresponsive

    def test_rebuild_restores_the_count_from_recorded_periods(self):
        monitor = make_monitor()
        recorded = [grid_charging_with_dead_battery(p) for p in range(72, 76)]

        monitor.rebuild([None, *recorded, None])

        assert monitor.is_unresponsive
        assert monitor.record_period(grid_charging_with_dead_battery(76)) == "none"
