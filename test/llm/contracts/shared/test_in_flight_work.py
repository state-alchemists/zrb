"""Tests for `zrb.llm.contracts.shared.in_flight_work`."""

from zrb.llm.contracts.shared.in_flight_work import (
    has_in_flight_work,
    register_in_flight_checker,
    unregister_in_flight_checker,
)


def test_registered_checker_reports_in_flight_work():
    name = "test_probe_active"
    register_in_flight_checker(name, lambda: True)
    try:
        assert has_in_flight_work() is True
    finally:
        unregister_in_flight_checker(name)


def test_unregistered_checker_is_no_longer_consulted():
    name = "test_probe_removed"
    called = False

    def probe() -> bool:
        nonlocal called
        called = True
        return True

    register_in_flight_checker(name, probe)
    unregister_in_flight_checker(name)
    has_in_flight_work()
    assert called is False
