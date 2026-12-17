"""Tests for the day strategy: cached on demand per optimization, served at GET /api/day-strategy."""

from datetime import timedelta
from unittest.mock import MagicMock

import pytest
from api import router
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.bess import battery_system_manager, day_strategy, time_utils
from core.bess.battery_system_manager import BatterySystemManager
from core.bess.dp_battery_algorithm import optimize_battery_schedule
from core.bess.schedule_store import ScheduleStore
from core.bess.settings import BatterySettings, HomeSettings
from core.bess.strategy_log import StrategyLogStore

_test_app = FastAPI()
_test_app.include_router(router)
_client = TestClient(_test_app, raise_server_exceptions=False)

HORIZON = 12


def _optimization_result(battery_settings: BatterySettings):
    return optimize_battery_schedule(
        buy_price=[0.5] * 4 + [3.0] * 8,
        sell_price=[0.4] * 4 + [0.6] * 8,
        home_consumption=[0.2] * HORIZON,
        solar_production=[0.0] * HORIZON,
        initial_soe=battery_settings.min_soe_kwh,
        battery_settings=battery_settings,
        period_duration_hours=0.25,
    )


@pytest.fixture()
def manager(tmp_path) -> BatterySystemManager:
    manager = BatterySystemManager.__new__(BatterySystemManager)
    manager.battery_settings = BatterySettings(min_action_profit_threshold=0.0)
    manager.home_settings = HomeSettings()
    manager.schedule_store = ScheduleStore(persist_path=tmp_path / "intents.json")
    manager._day_strategy_cache = None
    return manager


def _store(manager: BatterySystemManager) -> None:
    manager.schedule_store.store_schedule(
        _optimization_result(manager.battery_settings), optimization_period=0
    )


def test_day_strategy_is_cached_until_the_next_optimization(manager, monkeypatch):
    _store(manager)
    calls = []
    real = battery_system_manager.build_day_strategy
    monkeypatch.setattr(
        "core.bess.battery_system_manager.build_day_strategy",
        lambda *args: calls.append(1) or real(*args),
    )

    first = manager.get_day_strategy()
    assert manager.get_day_strategy() is first
    assert len(calls) == 1

    _store(manager)
    assert manager.get_day_strategy() is not first
    assert len(calls) == 2


def test_day_strategy_requires_an_optimization_result(manager):
    with pytest.raises(ValueError, match="No optimization"):
        manager.get_day_strategy()


def test_endpoint_returns_camel_case_strategy(manager, monkeypatch):
    _store(manager)
    body = _get_strategy(manager, monkeypatch)

    assert body["kind"] == "charge_and_use"
    assert body["currency"] == manager.home_settings.currency
    assert body["breakdown"]["net"] > 0
    assert "breakEvenChargePrice" in body
    assert body["tomorrowPricesAvailable"] is False
    assert [s["label"] for s in body["sections"]] == ["Rest of today"]


def _get_strategy(manager, monkeypatch):
    controller = MagicMock()
    controller.system.is_configured = True
    controller.system.home_settings = manager.home_settings
    controller.system.get_day_strategy = manager.get_day_strategy
    monkeypatch.setattr("app.bess_controller", controller, raising=False)

    response = _client.get("/api/day-strategy")

    assert response.status_code == 200
    return response.json()


def _store_two_days(manager, periods_today: int) -> None:
    """A plan that buys before midnight for tomorrow; midnight is 16 periods in."""
    today, tomorrow = 16, 16
    buy = [1.5] * 12 + [0.3] * 4 + [4.0] * 8 + [1.5] * 8
    assert len(buy) == today + tomorrow
    result = optimize_battery_schedule(
        buy_price=buy,
        sell_price=[p * 0.5 for p in buy],
        home_consumption=[0.3] * len(buy),
        solar_production=[0.0] * len(buy),
        initial_soe=manager.battery_settings.min_soe_kwh,
        battery_settings=manager.battery_settings,
        period_duration_hours=0.25,
    )
    manager.schedule_store.store_schedule(
        result, optimization_period=periods_today - today
    )


@pytest.mark.parametrize("periods_today", [92, 96, 100])
def test_endpoint_explains_the_midnight_carry_on_any_length_day(
    manager, monkeypatch, periods_today
):
    manager.battery_settings = BatterySettings(
        total_capacity=20.0, min_action_profit_threshold=0.0, standby_loss_kw=0.0
    )
    _store_two_days(manager, periods_today)
    monkeypatch.setattr(
        "core.bess.battery_system_manager.get_period_count", lambda _: periods_today
    )
    calls = []
    real = day_strategy.optimize_battery_schedule
    monkeypatch.setattr(
        day_strategy,
        "optimize_battery_schedule",
        lambda *a, **kw: calls.append(1) or real(*a, **kw),
    )

    body = _get_strategy(manager, monkeypatch)

    assert body["tomorrowPricesAvailable"] is True
    assert [s["label"] for s in body["sections"]] == [
        "Rest of today",
        "Carried over midnight",
        "Tomorrow",
    ]
    assert body["carry"]["kwh"] > 0
    assert body["carry"]["servedWindows"]
    assert "tonight for tomorrow" in body["carrySummary"]
    assert len(calls) <= 3


def _log_entry_at(store, when, kind="idle"):
    strategy = day_strategy.build_day_strategy(
        _optimization_result(BatterySettings(min_action_profit_threshold=0.0)),
        BatterySettings(min_action_profit_threshold=0.0),
        "SEK",
        0,
        HORIZON,
    )
    return store.record_if_warranted(strategy, {"standby_loss_kw": 0.3}, when)


def test_strategy_log_endpoint_returns_today_and_yesterday_as_camel_case(
    tmp_path, monkeypatch
):
    store = StrategyLogStore(tmp_path / "log.json")
    today = time_utils.now().replace(hour=0, minute=0, second=0, microsecond=0)
    _log_entry_at(store, today - timedelta(days=3))
    _log_entry_at(store, today - timedelta(days=1))
    _log_entry_at(store, today)
    controller = MagicMock()
    controller.system.is_configured = True
    controller.system.strategy_log_store = store
    monkeypatch.setattr("app.bess_controller", controller, raising=False)

    response = _client.get("/api/strategy-log")

    assert response.status_code == 200
    entries = response.json()["entries"]
    assert [e["recordedAt"][:10] for e in entries] == [
        (today - timedelta(days=1)).date().isoformat(),
        today.date().isoformat(),
    ]
    assert entries[1]["reasons"] == ["first_plan_of_day"]
    assert entries[1]["settings"]["standbyLossKw"] == 0.3
    assert entries[1]["strategy"]["breakEvenChargePrice"] is not None
