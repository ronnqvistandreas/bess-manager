"""Day strategy: why the plan buys, sells or stays idle, and how far each choice is from flipping."""

import dataclasses

import pytest

from core.bess import day_strategy, time_utils
from core.bess.dp_battery_algorithm import SOE_STEP_KWH, optimize_battery_schedule
from core.bess.settings import BatterySettings

HORIZON = 24  # 6 hours of quarter-hour periods
TODAY = 16  # periods left today in the two-day scenarios
TOMORROW = 16


def build_day_strategy(result, settings, currency):
    """A plan whose horizon ends at midnight: tomorrow's prices are not known."""
    return day_strategy.build_day_strategy(result, settings, currency, 0, HORIZON)


def _two_day_plan(settings, today_buy, tomorrow_buy, initial_soe=None, consumption=0.3):
    buy = today_buy + tomorrow_buy
    return optimize_battery_schedule(
        buy_price=buy,
        sell_price=[p * 0.5 for p in buy],
        home_consumption=[consumption] * len(buy),
        solar_production=[0.0] * len(buy),
        initial_soe=settings.min_soe_kwh if initial_soe is None else initial_soe,
        battery_settings=settings,
        period_duration_hours=0.25,
    )


def _two_day_strategy(result, settings):
    # Place the horizon so that midnight falls TODAY periods in, on the real calendar
    periods_today = time_utils.get_period_count(time_utils.today())
    return day_strategy.build_day_strategy(
        result, settings, "SEK", periods_today - TODAY, periods_today
    )


# Cheap evening, expensive morning: the plan should buy before midnight
EVENING_BUY = [1.5] * (TODAY - 4) + [0.3] * 4
MORNING_BUY = [4.0] * 8 + [1.5] * (TOMORROW - 8)


def _settings() -> BatterySettings:
    return BatterySettings(
        total_capacity=20.0,
        min_soc=20,
        max_soc=100,
        standby_loss_kw=0.0,
        min_action_profit_threshold=0.0,
    )


def _plan(settings, buy, sell, initial_soe, consumption=0.2):
    return optimize_battery_schedule(
        buy_price=buy,
        sell_price=sell,
        home_consumption=[consumption] * HORIZON,
        solar_production=[0.0] * HORIZON,
        initial_soe=initial_soe,
        battery_settings=settings,
        period_duration_hours=0.25,
    )


def test_charge_and_use_day_reports_saving_and_break_evens():
    settings = _settings()
    buy = [0.5] * 8 + [3.0] * 16
    sell = [0.4] * 8 + [0.6] * 16
    result = _plan(settings, buy, sell, settings.min_soe_kwh)

    strategy = build_day_strategy(result, settings, "SEK")

    assert strategy.kind == "charge_and_use"
    assert strategy.grid_charging
    assert strategy.breakdown.net == pytest.approx(
        result.economic_summary.grid_to_battery_solar_savings, abs=0.01
    )
    assert strategy.breakdown.net > 0
    # Charging would still pay at a higher price than the 0.5 paid ...
    assert strategy.break_even_charge_price > 0.5
    # ... and using the energy would still pay at a lower price than the 3.0 avoided
    assert strategy.break_even_discharge_price < 3.0
    assert strategy.alternative is None


def test_idle_day_shows_what_one_forced_cycle_would_lose():
    settings = _settings()
    result = _plan(settings, [1.0] * HORIZON, [0.5] * HORIZON, settings.min_soe_kwh)
    assert {p.decision.strategic_intent for p in result.period_data} == {"IDLE"}

    strategy = build_day_strategy(result, settings, "SEK")

    assert strategy.kind == "idle"
    assert strategy.breakdown.net < 0
    assert strategy.break_even_charge_price < 1.0
    assert strategy.break_even_discharge_price > 1.0


def test_idle_day_with_falling_prices_still_shows_what_a_cycle_would_lose():
    settings = dataclasses.replace(_settings(), standby_loss_kw=0.3)
    buy = [2.0 - 0.02 * t for t in range(HORIZON)]
    result = _plan(settings, buy, [p * 0.5 for p in buy], settings.min_soe_kwh)
    assert {p.decision.strategic_intent for p in result.period_data} == {"IDLE"}

    strategy = build_day_strategy(result, settings, "SEK")

    assert strategy.kind == "idle"
    assert strategy.breakdown.net < 0
    assert strategy.alternative.cost_difference > 0


def test_export_day_compares_with_the_plan_that_never_sells():
    settings = _settings()
    result = _plan(
        settings, [3.0] * HORIZON, [2.0] * HORIZON, settings.max_soe_kwh, 0.5
    )

    strategy = build_day_strategy(result, settings, "SEK")

    assert strategy.kind == "export"
    assert strategy.alternative.label == "no_export"
    assert strategy.alternative.cost_difference > 0


def test_export_wins_when_the_plan_both_charges_and_sells():
    settings = _settings()
    buy = [0.3] * 8 + [6.0] * 16
    sell = [0.2] * 8 + [5.0] * 16
    result = _plan(settings, buy, sell, settings.min_soe_kwh)
    intents = {p.decision.strategic_intent for p in result.period_data}
    assert {"GRID_CHARGING", "EXPORT_ARBITRAGE"} <= intents

    strategy = build_day_strategy(result, settings, "SEK")

    assert strategy.kind == "export"


def test_sections_split_the_headline_between_today_and_tomorrow():
    settings = _settings()
    result = _two_day_plan(settings, EVENING_BUY, MORNING_BUY)

    strategy = _two_day_strategy(result, settings)

    assert strategy.tomorrow_prices_available
    assert [s.label for s in strategy.sections] == [
        "Rest of today",
        "Carried over midnight",
        "Tomorrow",
    ]
    # The carry overlaps the other two (its cost and value sit inside them)
    today, carry, tomorrow = strategy.sections
    assert today.net + tomorrow.net == pytest.approx(strategy.breakdown.net, abs=0.01)
    assert carry.net == pytest.approx(strategy.carry.net)
    # Buying at night costs today and pays back tomorrow
    assert today.net < 0 < tomorrow.net


def test_before_tomorrows_prices_there_is_only_a_rest_of_today_section():
    settings = _settings()
    result = _plan(settings, [0.5] * 8 + [3.0] * 16, [0.4] * 24, settings.min_soe_kwh)

    strategy = build_day_strategy(result, settings, "SEK")

    assert not strategy.tomorrow_prices_available
    assert [s.label for s in strategy.sections] == ["Rest of today"]
    assert strategy.sections[0].net == pytest.approx(strategy.breakdown.net, abs=0.01)


def test_buying_tonight_for_tomorrow_is_reported_as_a_midnight_carry():
    settings = _settings()
    result = _two_day_plan(settings, EVENING_BUY, MORNING_BUY)

    strategy = _two_day_strategy(result, settings)

    carry = strategy.carry
    assert carry is not None
    assert carry.kwh >= SOE_STEP_KWH
    assert carry.cost > 0 and carry.value > carry.cost
    assert carry.net == pytest.approx(carry.value - carry.cost)
    # The carry is the whole story here: buying tonight is why tomorrow saves
    assert carry.net == pytest.approx(strategy.breakdown.net, abs=0.05)
    assert "tonight for tomorrow" in strategy.carry_summary
    assert "Nothing" not in strategy.carry_summary


def test_served_windows_lie_after_midnight_and_add_up_to_the_energy_carried():
    settings = _settings()
    result = _two_day_plan(settings, EVENING_BUY, MORNING_BUY)

    carry = _two_day_strategy(result, settings).carry

    assert carry is not None and carry.served_windows
    # After midnight, times carry a weekday prefix
    assert all(not w.start[0].isdigit() for w in carry.served_windows)
    # Charged energy not used by the end of the horizon stays in the pack
    assert sum(w.kwh for w in carry.served_windows) <= carry.kwh + SOE_STEP_KWH
    assert sum(w.kwh for w in carry.served_windows) > 0
    # The expensive morning (4.0) is where the energy pays most; it must outrank the later 1.5
    assert 1.5 < carry.served_windows[0].avg_price <= 4.0


def test_flat_prices_mean_nothing_is_bought_for_tomorrow():
    settings = _settings()
    result = _two_day_plan(settings, [1.5] * TODAY, [1.5] * TOMORROW)

    strategy = _two_day_strategy(result, settings)

    assert strategy.carry is None
    assert strategy.carry_summary == "Nothing bought tonight for tomorrow."


def test_before_publication_the_carry_summary_gives_charge_and_end_value():
    settings = _settings()
    result = _plan(settings, [0.5] * 8 + [3.0] * 16, [0.4] * 24, settings.min_soe_kwh)

    strategy = build_day_strategy(result, settings, "SEK")

    assert strategy.carry is None
    assert "aren't published" in strategy.carry_summary
    assert strategy.midnight_charge_kwh == pytest.approx(
        result.period_data[-1].energy.battery_soe_end - settings.min_soe_kwh
    )
    assert strategy.end_value_per_kwh == result.input_data["terminal_value_per_kwh"]


def test_energy_already_in_the_battery_is_shown_with_where_it_is_used():
    settings = _settings()
    result = _two_day_plan(
        settings, [3.0] * TODAY, [3.0] * TOMORROW, initial_soe=settings.max_soe_kwh
    )

    carried_in = _two_day_strategy(result, settings).carried_in

    assert carried_in is not None
    assert carried_in.label == "Already in the battery"
    assert "used" in carried_in.summary


def test_an_empty_battery_has_nothing_already_in_it():
    settings = _settings()
    result = _two_day_plan(settings, EVENING_BUY, MORNING_BUY)

    assert _two_day_strategy(result, settings).carried_in is None


def _standby_bound_inputs(standby_loss_kw):
    settings = BatterySettings(
        total_capacity=20.0,
        min_soc=10,
        max_soc=100,
        standby_loss_kw=standby_loss_kw,
        min_action_profit_threshold=0.0,
    )
    buy = [2.0] * 8 + [3.2] * 16
    result = _plan(settings, buy, [p * 0.5 for p in buy], settings.min_soe_kwh)
    return settings, result


def test_idle_day_names_standby_as_main_cost_when_holding_charge_is_what_stops_a_cycle():
    settings, result = _standby_bound_inputs(0.3)

    strategy = build_day_strategy(result, settings, "SEK")

    assert strategy.kind == "idle"
    assert not strategy.grid_charging
    assert strategy.main_cost == "standby_loss"


def test_standby_break_even_separates_charging_from_idling():
    settings, result = _standby_bound_inputs(0.3)

    break_even = day_strategy.standby_break_even(result, settings)

    assert break_even is not None and 0 < break_even < 0.3
    below, _ = _standby_bound_inputs(break_even - 0.02)
    above, _ = _standby_bound_inputs(break_even + 0.02)
    assert _plan_kind(below) != "idle"
    assert _plan_kind(above) == "idle"


def test_standby_break_even_is_none_when_even_zero_standby_would_not_charge():
    settings = _settings()
    result = _plan(settings, [1.0] * HORIZON, [0.5] * HORIZON, settings.min_soe_kwh)

    assert day_strategy.standby_break_even(result, settings) is None


def _plan_kind(settings):
    buy = [2.0] * 8 + [3.2] * 16
    result = _plan(settings, buy, [p * 0.5 for p in buy], settings.min_soe_kwh)
    return build_day_strategy(result, settings, "SEK").kind
