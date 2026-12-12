"""Monitors home power usage and adapts battery charging power to prevent overloading of fuses.

It does this by:

1. Power Monitoring:
   - Continuously monitors current draw on electrical phases (single or three-phase)
   - Calculates total power consumption per phase
   - Considers house fuse limits (e.g., 25A per phase)
   - Maintains a safety margin to prevent tripping fuses

2. Battery Charge Management:
   - Adjusts battery charging power based on available power
   - When grid charging: ensures total power draw stays within fuse limits
   - When solar charging: allows full target charging power (no fuse risk)
   - Respects maximum charging rate configuration

This module is designed to work with the Home Assistant controller and to be run periodically

"""

import logging
from datetime import datetime

from .ha_api_controller import HomeAssistantAPIController
from .health_check import perform_health_check
from .settings import BatterySettings, HomeSettings

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

# The Tibber integration only reports a phase when its value changes, so
# freshness is judged on the most recently reported phase, not on each phase.
PHASE_CURRENT_MAX_AGE_S = 10 * 60


class HomePowerMonitor:
    """Monitors home power consumption and manages battery charging."""

    def __init__(
        self,
        ha_controller: HomeAssistantAPIController,
        home_settings: HomeSettings | None = None,
        battery_settings: BatterySettings | None = None,
    ) -> None:
        """Initialize power monitor.

        Args:
            ha_controller: Home Assistant controller instance
            home_settings: Home electrical settings (optional)
            battery_settings: Battery settings (optional)
            step_size: Size of power adjustments in percent (default: 5%)

        """
        self.controller = ha_controller
        self.home_settings = home_settings or HomeSettings()
        self.battery_settings = battery_settings or BatterySettings()

        # Calculate max power per phase with safety margin
        self.max_power_per_phase = (
            self.home_settings.voltage
            * self.home_settings.max_fuse_current
            * self.home_settings.safety_margin
        )

        # Max charging power in watts (convert from kW)
        self.max_charge_power_w = self.battery_settings.max_charge_power_kw * 1000

        # Target charging power percentage - initialized from battery settings
        # This can be modified by external components like inverter_controller
        # to reflect the actual charging power needed for strategic intents
        self.target_charging_power_pct = self.battery_settings.charging_power_rate

        log_message = (
            "Initialized HomePowerMonitor with:\n"
            "  Max power per phase: {}W\n"
            "  Max charging power: {}W\n"
            "  Target charging rate: {}%"
        )
        logger.info(
            log_message.format(
                self.max_power_per_phase,
                self.max_charge_power_w,
                self.target_charging_power_pct,
            )
        )

    def check_health(self) -> list:
        """Check the health of the Power Monitor component."""
        if not self.home_settings.power_monitoring_enabled:
            return [
                {
                    "name": "Power Monitoring",
                    "description": "Monitors home power consumption and adapts battery charging",
                    "required": False,
                    "status": "OK",
                    "checks": [
                        {
                            "name": "Power Monitor Status",
                            "entity_id": None,
                            "status": "OK",
                            "error": "Disabled — enable power monitoring in Settings → Home",
                        }
                    ],
                    "last_run": datetime.now().isoformat(),
                }
            ]

        if self.home_settings.phase_count == 1:
            all_methods = ["get_l1_current", "get_charging_power_rate"]
        else:
            all_methods = [
                "get_l1_current",
                "get_l2_current",
                "get_l3_current",
                "get_charging_power_rate",
            ]

        health_check = perform_health_check(
            component_name="Power Monitoring",
            description="Monitors home power consumption and adapts battery charging",
            is_required=False,
            controller=self.controller,
            all_methods=all_methods,
        )

        # Sensors that failed their own check are already reported individually
        problem = (
            self._phase_current_problem(self._read_phase_currents())
            if all(c["status"] in ("OK", "WARNING") for c in health_check["checks"])
            else None
        )
        if problem is not None:
            health_check["status"] = "ERROR"
            health_check["checks"].append(
                {
                    "name": "Phase Current Freshness",
                    "key": "phase_current_freshness",
                    "method_name": None,
                    "entity_id": None,
                    "status": "ERROR",
                    "rawValue": None,
                    "displayValue": "N/A",
                    "error": f"{problem} — fuse protection is inactive",
                }
            )

        return [health_check]

    def _read_phase_currents(self) -> tuple[float | None, ...]:
        if self.home_settings.phase_count == 1:
            return (self.controller.get_l1_current(),)
        return (
            self.controller.get_l1_current(),
            self.controller.get_l2_current(),
            self.controller.get_l3_current(),
        )

    def _phase_current_problem(self, currents: tuple[float | None, ...]) -> str | None:
        """Describe why phase currents cannot be trusted, or None if they can."""
        if any(c is None for c in currents):
            return "Phase current sensor unavailable"

        age_s = self.controller.get_phase_current_age_s(self.home_settings.phase_count)
        if age_s is None:
            return "Phase current sensors have no report time"
        if age_s > PHASE_CURRENT_MAX_AGE_S:
            return f"Phase currents not updated for {age_s / 60:.0f} minutes"
        return None

    def get_current_phase_loads_w(self) -> tuple[float, ...] | None:
        """Get current load on each phase in watts.

        Returns a tuple with one element per phase (1 for single-phase, 3 for
        three-phase), or None when the phase currents are unavailable or stale.
        """
        currents = self._read_phase_currents()
        problem = self._phase_current_problem(currents)
        if problem is not None:
            logger.warning("%s — power monitoring inactive", problem)
            return None

        voltage = self.home_settings.voltage
        return tuple(c * voltage for c in currents if c is not None)

    def calculate_available_charging_power(self) -> float:
        """Calculate safe battery charging power based on most loaded phase and target power."""
        phase_count = self.home_settings.phase_count

        # Get current loads in watts (variable-length tuple matching phase count)
        phase_loads = self.get_current_phase_loads_w()
        if phase_loads is None:
            return self.target_charging_power_pct

        # Find most loaded phase in watts
        max_load_w = max(phase_loads)
        max_load_pct = (max_load_w / self.max_power_per_phase) * 100

        # Calculate available power on most loaded phase
        available_power_w = self.max_power_per_phase - max_load_w

        # Max battery power per phase (distributed across phases)
        max_battery_power_per_phase_w = self.max_charge_power_w / phase_count

        # Calculate available charging power as percentage of battery's max power
        # This is the correct calculation: available power relative to what the battery needs
        if max_battery_power_per_phase_w > 0:
            available_pct = (available_power_w / max_battery_power_per_phase_w) * 100
        else:
            available_pct = 0

        # Limit by target charging power
        charging_power_pct = min(available_pct, self.target_charging_power_pct)

        # Log phase loads
        if phase_count == 1:
            pct = (phase_loads[0] / self.max_power_per_phase) * 100
            phase_log = f"Phase load: {phase_loads[0]:.0f}W ({pct:.1f}%)"
        else:
            phase_parts = []
            for i, load in enumerate(phase_loads):
                pct = (load / self.max_power_per_phase) * 100
                phase_parts.append(f"#{i + 1}: {load:.0f}W ({pct:.1f}%)")
            phase_log = "Phase loads: " + ", ".join(phase_parts)

        log_message = (
            "%s\n"
            "Most loaded phase: %.1f%%\n"
            "Available power: %.0fW (%.1f%% of battery max per phase)\n"
            "Target charging: %.1f%%\n"
            "Recommended charging: %.1f%%"
        )
        logger.info(
            log_message,
            phase_log,
            max_load_pct,
            available_power_w,
            available_pct,
            self.target_charging_power_pct,
            charging_power_pct,
        )

        return max(0, charging_power_pct)

    def adjust_battery_charging(self) -> None:
        if not self.controller.grid_charge_enabled():
            # Solar-only charging: no fuse risk, allow full target charging power
            target_power = self.target_charging_power_pct
        else:
            # Grid charging: limit by available fuse headroom
            target_power = self.calculate_available_charging_power()

        current_power = self.controller.get_charging_power_rate()

        # Skip if no change needed (within 1% tolerance)
        if abs(target_power - current_power) < 1:
            return

        logger.info(
            f"Adjusting charging power from {current_power:.0f}% to {target_power:.0f}%"
        )
        self.controller.set_charging_power_rate(int(target_power))

    def update_target_charging_power(self, percentage: float) -> None:
        """Update the target charging power percentage.

        This method allows external components (like InverterController)
        to update the target charging power percentage based on strategic intents
        and optimization results.

        Args:
            percentage: Target charging power percentage (0-100)
        """
        if not 0 <= percentage <= 100:
            logger.warning(
                f"Invalid charging power percentage: {percentage}. Must be between 0-100."
            )
            percentage = min(100, max(0, percentage))

        # Only log when there's an actual change
        if (
            abs(self.target_charging_power_pct - percentage) > 0.01
        ):  # Use small tolerance for float comparison
            logger.info(
                f"Updating target charging power from {self.target_charging_power_pct:.1f}% to {percentage:.1f}%"
            )

        self.target_charging_power_pct = percentage
