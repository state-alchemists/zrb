"""Tests for `zrb.llm.contracts.shared.in_flight_work`."""

from zrb.llm.contracts.shared.in_flight_work import (
    has_in_flight_work,
    list_open_todos,
    list_unread_background_handles,
    register_in_flight_checker,
    register_open_todo_probe,
    register_unread_handle_probe,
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


def test_unread_handle_probes_are_pooled_across_sources():
    live = [True]
    register_unread_handle_probe("pool_a", lambda: ["h1"] if live[0] else [])
    register_unread_handle_probe("pool_b", lambda: ["h2", "h3"] if live[0] else [])
    try:
        pooled = list_unread_background_handles()
        assert {"h1", "h2", "h3"} <= set(pooled)
    finally:
        live[0] = False
    assert not {"h1", "h2", "h3"} & set(list_unread_background_handles())


def test_open_todo_probes_are_pooled_across_sources():
    live = [True]
    register_open_todo_probe("pool_todo", lambda: ["write docs"] if live[0] else [])
    try:
        assert "write docs" in list_open_todos()
    finally:
        live[0] = False
    assert "write docs" not in list_open_todos()
