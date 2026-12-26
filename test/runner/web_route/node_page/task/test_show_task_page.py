"""Tests for show_task_page.py."""

from zrb.runner.web_route.node_page.task.show_task_page import get_task_graph
from zrb.task.task import Task


def test_get_task_graph_walks_every_edge_once():
    """Every kind of edge is followed, and each task listed once, by name."""
    install = Task(name="install")
    lint = Task(name="lint", upstream=install)
    test = Task(name="test", upstream=install)
    notify = Task(name="notify")
    alert = Task(name="alert")
    probe = Task(name="probe")
    build = Task(
        name="build",
        upstream=[lint, test],
        successor=notify,
        fallback=alert,
        readiness_check=probe,
    )

    graph = get_task_graph(build)

    assert graph[0] == {
        "name": "build",
        "upstreams": ["lint", "test"],
        "successors": ["notify"],
        "fallbacks": ["alert"],
        "readiness_checks": ["probe"],
    }
    assert sorted(node["name"] for node in graph) == [
        "alert",
        "build",
        "install",
        "lint",
        "notify",
        "probe",
        "test",
    ]
    nodes = {node["name"]: node for node in graph}
    assert nodes["lint"]["upstreams"] == ["install"]
    assert nodes["install"]["upstreams"] == []


def test_get_task_graph_of_a_lone_task():
    """A task with no edges is a one-node graph."""
    graph = get_task_graph(Task(name="alone"))
    assert graph == [
        {
            "name": "alone",
            "upstreams": [],
            "successors": [],
            "fallbacks": [],
            "readiness_checks": [],
        }
    ]
