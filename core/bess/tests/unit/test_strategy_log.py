"""Strategy log: records why the strategy changed, only when it changes."""

from datetime import datetime, timedelta

from core.bess.day_strategy import (
    DayStrategy,
    StrategyBreakdown,
)
from core.bess.strategy_log import StrategyLogStore

MORNING = datetime(2026, 12, 17, 0, 0)


def _strategy(kind="idle", grid_charging=False, tomorrow_prices_available=False):
    return DayStrategy(
        kind=kind,
        verdict=f"verdict for {kind}",
        main_cost="standby_loss",
        grid_charging=grid_charging,
        currency="SEK",
        breakdown=StrategyBreakdown(1.0, 3.0, 1.0, 0.8, -3.8),
        break_even_charge_price=None,
        break_even_discharge_price=None,
        alternative=None,
        horizon_start="2026-12-17T00:00:00",
        horizon_end="2026-12-17T23:59:59",
        tomorrow_prices_available=tomorrow_prices_available,
        end_value_per_kwh=1.0,
        midnight_charge_kwh=0.0,
        sections=[],
        carry=None,
        carry_summary="",
        carried_in=None,
    )


SETTINGS = {"standby_loss_kw": 0.3, "cycle_cost_per_kwh": 0.35}


def _store(tmp_path):
    return StrategyLogStore(tmp_path / "strategy_log.json")


def test_first_plan_of_the_day_is_recorded_and_an_identical_later_plan_is_not(tmp_path):
    store = _store(tmp_path)

    first = store.record_if_warranted(_strategy(), SETTINGS, MORNING)
    later = store.record_if_warranted(
        _strategy(), SETTINGS, MORNING + timedelta(minutes=15)
    )

    assert first is not None
    assert first.reasons == ["first_plan_of_day"]
    assert later is None
    assert len(store.entries()) == 1


def test_the_stance_alone_tells_whether_a_plan_is_worth_explaining(tmp_path):
    store = _store(tmp_path)
    assert store.is_warranted("idle", False, False, SETTINGS, MORNING)
    store.record_if_warranted(_strategy("idle"), SETTINGS, MORNING)

    later = MORNING + timedelta(minutes=15)
    assert not store.is_warranted("idle", False, False, SETTINGS, later)
    assert store.is_warranted("charge_and_use", False, False, SETTINGS, later)
    assert store.is_warranted("idle", False, True, SETTINGS, later)
    assert store.is_warranted(
        "idle", False, False, {**SETTINGS, "standby_loss_kw": 0.1}, later
    )


def _later(minutes):
    return MORNING + timedelta(minutes=minutes)


def test_a_flip_of_stance_is_recorded_as_a_strategy_change(tmp_path):
    store = _store(tmp_path)
    store.record_if_warranted(_strategy("idle"), SETTINGS, MORNING)

    entry = store.record_if_warranted(_strategy("charge_and_use"), SETTINGS, _later(15))

    assert entry is not None
    assert entry.reasons == ["strategy_change"]
    assert entry.kind == "charge_and_use"


def test_grid_charging_appearing_or_disappearing_is_a_strategy_change(tmp_path):
    store = _store(tmp_path)
    store.record_if_warranted(_strategy("charge_and_use"), SETTINGS, MORNING)

    appeared = store.record_if_warranted(
        _strategy("charge_and_use", grid_charging=True), SETTINGS, _later(15)
    )
    gone = store.record_if_warranted(
        _strategy("charge_and_use", grid_charging=False), SETTINGS, _later(30)
    )

    assert appeared is not None and gone is not None


def test_a_plan_that_keeps_the_same_stance_is_not_recorded(tmp_path):
    store = _store(tmp_path)
    store.record_if_warranted(
        _strategy("charge_and_use", grid_charging=True), SETTINGS, MORNING
    )

    moved = store.record_if_warranted(
        _strategy("charge_and_use", grid_charging=True), SETTINGS, _later(15)
    )

    assert moved is None


def test_the_plan_made_when_tomorrows_prices_arrive_is_recorded_once(tmp_path):
    store = _store(tmp_path)
    store.record_if_warranted(_strategy(), SETTINGS, MORNING)

    arrived = store.record_if_warranted(
        _strategy(tomorrow_prices_available=True), SETTINGS, _later(13 * 60)
    )
    after = store.record_if_warranted(
        _strategy(tomorrow_prices_available=True), SETTINGS, _later(13 * 60 + 15)
    )

    assert arrived is not None
    assert arrived.reasons == ["tomorrow_prices_arrived"]
    assert after is None


def test_the_first_plan_after_a_settings_change_is_recorded_and_lists_what_changed(
    tmp_path,
):
    store = _store(tmp_path)
    store.record_if_warranted(_strategy(), SETTINGS, MORNING)
    edited = {**SETTINGS, "standby_loss_kw": 0.1}

    entry = store.record_if_warranted(_strategy(), edited, _later(15))

    assert entry is not None
    assert entry.reasons == ["settings_changed"]
    assert entry.changed_settings == ["standby_loss_kw"]
    assert entry.settings["standby_loss_kw"] == 0.1


def test_a_stance_flip_caused_by_a_settings_change_records_both_reasons(tmp_path):
    store = _store(tmp_path)
    store.record_if_warranted(_strategy("idle"), SETTINGS, MORNING)

    entry = store.record_if_warranted(
        _strategy("charge_and_use"), {**SETTINGS, "standby_loss_kw": 0.0}, _later(15)
    )

    assert entry.reasons == ["settings_changed", "strategy_change"]


def test_entries_survive_a_restart_and_a_restart_alone_records_nothing(tmp_path):
    _store(tmp_path).record_if_warranted(_strategy(), SETTINGS, MORNING)

    restarted = _store(tmp_path)
    again = restarted.record_if_warranted(_strategy(), SETTINGS, _later(30))

    assert again is None
    assert [e.kind for e in restarted.entries()] == ["idle"]
    assert restarted.entries()[0].strategy["verdict"] == "verdict for idle"


def test_entries_older_than_thirty_days_are_dropped(tmp_path):
    store = _store(tmp_path)
    store.record_if_warranted(_strategy(), SETTINGS, MORNING)

    store.record_if_warranted(_strategy(), SETTINGS, MORNING + timedelta(days=31))

    assert [e.recorded_at for e in store.entries()] == [
        (MORNING + timedelta(days=31)).isoformat()
    ]
    assert len(_store(tmp_path).entries()) == 1


def test_an_idle_entry_held_back_by_standby_awaits_its_break_even_until_it_is_filled_in(
    tmp_path,
):
    store = _store(tmp_path)
    entry = store.record_if_warranted(_strategy("idle"), SETTINGS, MORNING)
    assert entry.standby_break_even_pending

    store.set_standby_break_even(entry.id, 0.12)

    filled = _store(tmp_path).entries()[0]
    assert filled.standby_break_even == 0.12
    assert not filled.standby_break_even_pending


def test_only_idle_entries_held_back_by_standby_get_a_standby_break_even(tmp_path):
    store = _store(tmp_path)
    entry = store.record_if_warranted(_strategy("charge_and_use"), SETTINGS, MORNING)

    assert not entry.standby_break_even_pending


def test_a_restart_does_not_make_unchanged_settings_look_changed(tmp_path):
    with_curve = {**SETTINGS, "derating_curve": [(0.0, 20.0), (15.0, 100.0)]}
    _store(tmp_path).record_if_warranted(_strategy(), with_curve, MORNING)

    again = _store(tmp_path).record_if_warranted(_strategy(), with_curve, _later(15))

    assert again is None
