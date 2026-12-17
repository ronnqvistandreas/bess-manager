"""Strategy log: frozen explanations of why the strategy changed.

See docs/adr/0006-strategy-log-of-frozen-explanations.md.
"""

import dataclasses
import json
import logging
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from core.bess import time_utils
from core.bess.day_strategy import DayStrategy

logger = logging.getLogger(__name__)

PERSIST_PATH = Path("/data/bess_strategy_log.json")
RETENTION = timedelta(days=30)


@dataclass(frozen=True)
class StrategyLogEntry:
    """The Battery strategy card as it was explained at one moment."""

    id: str
    recorded_at: str
    reasons: list[
        str
    ]  # first_plan_of_day, tomorrow_prices_arrived, settings_changed, strategy_change
    changed_settings: list[str]  # settings that differ from the previous entry
    kind: str
    grid_charging: bool
    tomorrow_prices_available: bool
    strategy: dict[str, Any]  # asdict(DayStrategy) as explained then; never recomputed
    settings: dict[str, Any]  # settings in force when the plan was made
    # Only for idle entries held back mostly by standby loss: would charge at or below this kW
    standby_break_even_pending: bool = False
    standby_break_even: float | None = None


class StrategyLogStore:
    def __init__(self, persist_path: Path = PERSIST_PATH):
        self._persist_path = persist_path
        self._entries: list[StrategyLogEntry] = []
        self._lock = threading.Lock()
        self._load_from_disk()

    def is_warranted(
        self,
        kind: str,
        grid_charging: bool,
        tomorrow_prices_available: bool,
        settings: dict[str, Any],
        now: datetime,
    ) -> bool:
        """Whether a plan with this stance is a strategy change or an anchor.

        Lets the caller skip the expensive explanation on the runs that change nothing.
        """
        with self._lock:
            reasons, _, _ = self._reasons(
                kind, grid_charging, tomorrow_prices_available, settings, now
            )
            return bool(reasons)

    def record_if_warranted(
        self, strategy: DayStrategy, settings: dict[str, Any], now: datetime
    ) -> StrategyLogEntry | None:
        """Record the plan's explanation if it is a strategy change or an anchor."""
        with self._lock:
            return self._record_if_warranted(strategy, settings, now)

    def _reasons(
        self,
        kind: str,
        grid_charging: bool,
        tomorrow_prices_available: bool,
        settings: dict[str, Any],
        now: datetime,
    ) -> tuple[list[str], list[str], dict[str, Any]]:
        """Why this plan would be recorded, which settings changed, and the settings as read back from disk."""
        reasons = []
        day = now.date().isoformat()
        today = [e for e in self._entries if e.recorded_at[:10] == day]
        if not today:
            reasons.append("first_plan_of_day")
        previous = self._entries[-1] if self._entries else None
        if tomorrow_prices_available and not any(
            e.tomorrow_prices_available for e in today
        ):
            reasons.append("tomorrow_prices_arrived")
        settings = json.loads(json.dumps(settings))
        changed = (
            sorted(k for k in settings if settings[k] != previous.settings.get(k))
            if previous is not None
            else []
        )
        if changed:
            reasons.append("settings_changed")
        if previous is not None and (
            previous.kind != kind or previous.grid_charging != grid_charging
        ):
            reasons.append("strategy_change")
        return reasons, changed, settings

    def _record_if_warranted(
        self, strategy: DayStrategy, settings: dict[str, Any], now: datetime
    ) -> StrategyLogEntry | None:
        reasons, changed, settings = self._reasons(
            strategy.kind,
            strategy.grid_charging,
            strategy.tomorrow_prices_available,
            settings,
            now,
        )
        if not reasons:
            return None
        entry = StrategyLogEntry(
            id=now.isoformat(),
            recorded_at=now.isoformat(),
            reasons=reasons,
            changed_settings=changed,
            kind=strategy.kind,
            grid_charging=strategy.grid_charging,
            tomorrow_prices_available=strategy.tomorrow_prices_available,
            strategy=dataclasses.asdict(strategy),
            settings=settings,
            standby_break_even_pending=(
                strategy.kind == "idle" and strategy.main_cost == "standby_loss"
            ),
        )
        self._entries.append(entry)
        cutoff = now - RETENTION
        self._entries = [
            e for e in self._entries if datetime.fromisoformat(e.recorded_at) >= cutoff
        ]
        self._save_to_disk()
        return entry

    def set_standby_break_even(self, entry_id: str, value: float | None) -> None:
        """Fill in the break-even once the background search has finished."""
        with self._lock:
            self._set_standby_break_even(entry_id, value)

    def _set_standby_break_even(self, entry_id: str, value: float | None) -> None:
        self._entries = [
            (
                dataclasses.replace(
                    e, standby_break_even=value, standby_break_even_pending=False
                )
                if e.id == entry_id
                else e
            )
            for e in self._entries
        ]
        self._save_to_disk()

    def entries_today_and_yesterday(self) -> list[StrategyLogEntry]:
        start = datetime.combine(
            time_utils.today() - timedelta(days=1),
            datetime.min.time(),
            tzinfo=time_utils.TIMEZONE,
        )
        return self.entries(start)

    def entries(self, since: datetime | None = None) -> list[StrategyLogEntry]:
        """Entries in chronological order, optionally only those recorded at or after `since`."""
        with self._lock:
            if since is None:
                return list(self._entries)
            return [
                e
                for e in self._entries
                if datetime.fromisoformat(e.recorded_at) >= since
            ]

    def _save_to_disk(self) -> None:
        payload = [dataclasses.asdict(e) for e in self._entries]
        try:
            self._persist_path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self._persist_path.with_suffix(".tmp")
            temporary.write_text(json.dumps(payload))
            temporary.replace(self._persist_path)
        except OSError as e:
            logger.warning("Failed to persist strategy log: %s", e)

    def _load_from_disk(self) -> None:
        if not self._persist_path.exists():
            return
        try:
            raw = json.loads(self._persist_path.read_text())
            loaded = [StrategyLogEntry(**item) for item in raw]
        except (OSError, ValueError, TypeError) as e:
            logger.warning(
                "Ignoring unreadable strategy log %s: %s", self._persist_path, e
            )
            return
        # A search interrupted by a restart will never finish
        self._entries = [
            dataclasses.replace(e, standby_break_even_pending=False) for e in loaded
        ]
