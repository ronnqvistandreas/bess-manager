"""The strategy log in the debug report: readable by a person or the AI Analyst."""

from core.bess.debug_report_formatter import format_strategy_log_table


def _entry(**overrides):
    entry = {
        "recorded_at": "2026-12-17T07:45:00+01:00",
        "reasons": ["strategy_change", "settings_changed"],
        "changed_settings": ["standby_loss_kw"],
        "kind": "idle",
        "standby_break_even": 0.12,
        "standby_break_even_pending": False,
        "strategy": {
            "verdict": "One cycle would lose 4.64 SEK",
            "main_cost": "standby_loss",
        },
    }
    return {**entry, **overrides}


def test_table_states_when_why_and_what_held_the_battery_back():
    table = format_strategy_log_table([_entry()])

    assert "2026-12-17 07:45" in table
    assert "strategy_change" in table
    assert "standby_loss_kw" in table
    assert "idle" in table
    assert "One cycle would lose 4.64 SEK" in table
    assert "standby_loss" in table
    assert "0.12" in table


def test_table_says_when_there_is_nothing_to_show():
    assert "No strategy changes" in format_strategy_log_table([])
