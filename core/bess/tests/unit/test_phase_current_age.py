"""Tests for how old the phase current readings are, as seen from Home Assistant."""

from datetime import UTC, datetime, timedelta

from core.bess.ha_api_controller import HomeAssistantAPIController


def _controller_with_states(
    states: dict[str, dict],
) -> HomeAssistantAPIController:
    controller = HomeAssistantAPIController.__new__(HomeAssistantAPIController)
    controller.sensors = {
        "current_l1": "sensor.l1",
        "current_l2": "sensor.l2",
        "current_l3": "sensor.l3",
    }
    controller.failure_tracker = None
    controller._api_request = lambda method, path, **kwargs: states[
        path.removeprefix("/api/states/")
    ]
    return controller


def _reported(minutes_ago: float) -> dict:
    when = datetime.now(UTC) - timedelta(minutes=minutes_ago)
    return {"state": "1.0", "last_reported": when.isoformat()}


def test_age_is_that_of_the_most_recently_reported_phase():
    controller = _controller_with_states(
        {
            "sensor.l1": _reported(30),
            "sensor.l2": _reported(2),
            "sensor.l3": _reported(45),
        }
    )

    age_s = controller.get_phase_current_age_s(3)

    assert age_s is not None
    assert 110 < age_s < 130


def test_single_phase_only_considers_l1():
    controller = _controller_with_states(
        {
            "sensor.l1": _reported(20),
            "sensor.l2": _reported(1),
            "sensor.l3": _reported(1),
        }
    )

    age_s = controller.get_phase_current_age_s(1)

    assert age_s is not None
    assert 1190 < age_s < 1210


def test_age_is_unknown_when_home_assistant_gives_no_report_time():
    controller = _controller_with_states(
        {
            "sensor.l1": {"state": "1.0"},
            "sensor.l2": {"state": "1.0"},
            "sensor.l3": {"state": "1.0"},
        }
    )

    assert controller.get_phase_current_age_s(3) is None
