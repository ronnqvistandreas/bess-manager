"""Behavior tests for how the system reacts to an unresponsive battery."""

from unittest.mock import MagicMock

from core.bess.battery_responsiveness_monitor import BatteryResponsivenessMonitor
from core.bess.battery_system_manager import BatterySystemManager
from core.bess.health_check import check_battery_responsiveness
from core.bess.settings import BatterySettings
from core.bess.tests.unit.test_battery_responsiveness_monitor import (
    CAPACITY_KWH,
    grid_charging_with_dead_battery,
    make_period,
)


def make_manager() -> BatterySystemManager:
    bsm = BatterySystemManager.__new__(BatterySystemManager)
    bsm._controller = MagicMock()
    bsm._runtime_failure_tracker = MagicMock()
    bsm._apply_period_schedule = MagicMock()
    bsm._battery_responsiveness_monitor = BatteryResponsivenessMonitor(
        BatterySettings(total_capacity=CAPACITY_KWH, min_soc=10.0, max_soc=100.0)
    )
    return bsm


def feed_dead_grid_charging(bsm: BatterySystemManager, periods: range) -> None:
    for p in periods:
        bsm._check_battery_responsiveness(grid_charging_with_dead_battery(p), p + 1)


class TestUnresponsiveBatteryHandling:
    def test_settings_are_resent_before_alerting(self):
        bsm = make_manager()

        feed_dead_grid_charging(bsm, range(72, 75))

        bsm._apply_period_schedule.assert_called_once_with(75)
        bsm._runtime_failure_tracker.record_failure_once.assert_not_called()

    def test_alert_reaches_dashboard_and_home_assistant(self):
        bsm = make_manager()

        feed_dead_grid_charging(bsm, range(72, 76))

        bsm._runtime_failure_tracker.record_failure_once.assert_called_once()
        assert (
            bsm._runtime_failure_tracker.record_failure_once.call_args.kwargs[
                "category"
            ]
            == "battery_unresponsive"
        )
        bsm._controller.create_persistent_notification.assert_called_once()

    def test_recovery_dismisses_dashboard_and_home_assistant_alerts(self):
        bsm = make_manager()
        feed_dead_grid_charging(bsm, range(72, 76))

        bsm._check_battery_responsiveness(
            make_period(76, "GRID_CHARGING", charged=1.3), 77
        )

        bsm._runtime_failure_tracker.dismiss_by_category.assert_called_with(
            "battery_unresponsive"
        )
        bsm._controller.dismiss_persistent_notification.assert_called_once()

    def test_alert_is_restored_after_restart(self):
        bsm = make_manager()
        recorded = [grid_charging_with_dead_battery(p) for p in range(72, 76)]

        bsm._rebuild_battery_responsiveness(recorded)

        bsm._runtime_failure_tracker.record_failure_once.assert_called_once()
        bsm._controller.create_persistent_notification.assert_called_once()


class TestSystemHealthReporting:
    def test_responsive_battery_reports_ok(self):
        component = check_battery_responsiveness(
            make_manager()._battery_responsiveness_monitor
        )

        assert component["name"] == "Battery Responsiveness"
        assert component["status"] == "OK"
        assert not component["required"]

    def test_unresponsive_battery_reports_warning(self):
        bsm = make_manager()
        feed_dead_grid_charging(bsm, range(72, 76))

        component = check_battery_responsiveness(bsm._battery_responsiveness_monitor)

        assert component["status"] == "WARNING"
        assert "not responding" in component["checks"][0]["error"]
