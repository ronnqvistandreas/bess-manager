"""Tests for the day strategy: cached on demand per optimization, served at GET /api/day-strategy."""

from unittest.mock import MagicMock

import pytest
from api import router
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.bess import battery_system_manager
from core.bess.battery_system_manager import BatterySystemManager
from core.bess.dp_battery_algorithm import optimize_battery_schedule
from core.bess.schedule_store import ScheduleStore
from core.bess.settings import BatterySettings, HomeSettings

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
    controller = MagicMock()
    controller.system.is_configured = True
    controller.system.home_settings = manager.home_settings
    controller.system.get_day_strategy = manager.get_day_strategy
    monkeypatch.setattr("app.bess_controller", controller, raising=False)

    response = _client.get("/api/day-strategy")

    assert response.status_code == 200
    body = response.json()
    assert body["kind"] == "charge_and_use"
    assert body["currency"] == manager.home_settings.currency
    assert body["breakdown"]["net"] > 0
    assert "breakEvenChargePrice" in body
