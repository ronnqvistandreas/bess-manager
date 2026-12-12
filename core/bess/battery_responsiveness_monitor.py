"""Detection of an unresponsive battery.

A battery is unresponsive when it is commanded to charge or discharge, the
measured conditions of a completed period force it to move, and yet it does not.
"""

import logging
from collections.abc import Iterable
from datetime import date
from typing import Literal

from .models import EnergyData, PeriodData
from .settings import BatterySettings

logger = logging.getLogger(__name__)

# "resend": re-apply the current inverter settings once before alerting.
# "alert": raise (or, on a later day of the same episode, re-raise) the alert.
ResponsivenessEvent = Literal["none", "resend", "alert", "recovered"]

# Qualifying periods without movement before the settings are re-sent / alert raised.
RESEND_STREAK = 3
ALERT_STREAK = 4
# Less than this in a 15-minute period (about 200 W average) is "no movement".
MOVEMENT_KWH = 0.05
# Measured solar surplus or load deficit that forces a commanded battery to move.
FORCING_SURPLUS_KWH = 0.3
# Margin from the charge ceiling / discharge floor within which a stationary
# battery is legitimate (limit reached, dormant hold).
SOC_MARGIN_PERCENT = 5.0
# All-zero flows mean the cloud sensors stopped updating, not that the home is idle.
FROZEN_EPSILON_KWH = 1e-6

LOAD_FIRST_INTENTS = frozenset({"IDLE", "SOLAR_STORAGE", "LOAD_SUPPORT"})
LOAD_DISCHARGING_INTENTS = frozenset({"SOLAR_STORAGE", "LOAD_SUPPORT"})
EXPORTING_INTENTS = frozenset({"EXPORT_ARBITRAGE", "SOLAR_EXPORT"})


class BatteryResponsivenessMonitor:
    """Counts completed periods in which a commanded battery did not move."""

    def __init__(self, battery_settings: BatterySettings) -> None:
        self._settings = battery_settings
        self._streak = 0
        self._unresponsive = False
        self._last_alert_date: date | None = None

    @property
    def is_unresponsive(self) -> bool:
        return self._unresponsive

    @property
    def missed_periods(self) -> int:
        """Qualifying periods without movement since the last movement."""
        return self._streak

    def rebuild(self, periods: Iterable[PeriodData | None]) -> None:
        """Restore state from recorded periods; events are not acted on."""
        self._streak = 0
        self._unresponsive = False
        self._last_alert_date = None
        for period_data in periods:
            if period_data is not None:
                self.record_period(period_data)

    def record_period(self, period_data: PeriodData) -> ResponsivenessEvent:
        energy = period_data.energy
        if self._is_frozen(energy):
            return "none"

        intent = period_data.decision.strategic_intent
        soc_percent = energy.battery_soe_start / self._settings.total_capacity * 100.0
        must_charge = self._must_charge(intent, energy, soc_percent)
        must_discharge = self._must_discharge(intent, energy, soc_percent)
        charged = energy.battery_charged >= MOVEMENT_KWH
        discharged = energy.battery_discharged >= MOVEMENT_KWH

        if (must_charge and charged) or (must_discharge and discharged):
            self._streak = 0
            if self._unresponsive:
                self._unresponsive = False
                self._last_alert_date = None
                logger.info("Battery is responding again")
                return "recovered"
            return "none"

        if charged or discharged:
            if not self._unresponsive:
                self._streak = 0
            return "none"

        if not (must_charge or must_discharge):
            return "none"

        self._streak += 1
        if self._unresponsive:
            return self._realert_if_new_day(period_data)
        if self._streak == RESEND_STREAK:
            return "resend"
        if self._streak >= ALERT_STREAK:
            self._unresponsive = True
            self._last_alert_date = self._date_of(period_data)
            return "alert"
        return "none"

    def _realert_if_new_day(self, period_data: PeriodData) -> ResponsivenessEvent:
        period_date = self._date_of(period_data)
        if period_date == self._last_alert_date:
            return "none"
        self._last_alert_date = period_date
        return "alert"

    @staticmethod
    def _date_of(period_data: PeriodData) -> date:
        if period_data.timestamp is None:
            raise ValueError(f"Period {period_data.period} has no timestamp")
        return period_data.timestamp.date()

    @staticmethod
    def _is_frozen(energy: EnergyData) -> bool:
        return (
            abs(energy.battery_soe_end - energy.battery_soe_start) < FROZEN_EPSILON_KWH
            and energy.home_consumption < FROZEN_EPSILON_KWH
            and energy.grid_imported < FROZEN_EPSILON_KWH
            and energy.grid_exported < FROZEN_EPSILON_KWH
        )

    def _must_charge(self, intent: str, energy: EnergyData, soc_percent: float) -> bool:
        if soc_percent >= self._settings.max_soc - SOC_MARGIN_PERCENT:
            return False
        if intent == "GRID_CHARGING":
            return True
        solar_surplus = energy.solar_production - energy.home_consumption
        return intent in LOAD_FIRST_INTENTS and solar_surplus >= FORCING_SURPLUS_KWH

    def _must_discharge(
        self, intent: str, energy: EnergyData, soc_percent: float
    ) -> bool:
        if soc_percent < self._settings.min_soc + SOC_MARGIN_PERCENT:
            return False
        if intent in EXPORTING_INTENTS:
            return True
        load_deficit = energy.home_consumption - energy.solar_production
        return (
            intent in LOAD_DISCHARGING_INTENTS and load_deficit >= FORCING_SURPLUS_KWH
        )
