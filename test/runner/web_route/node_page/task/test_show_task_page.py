"""Tests for show_task_page.py."""

from zrb.runner.web_route.node_page.task.show_task_page import get_task_graph
from zrb.task.task import Task


def test_get_task_graph_walks_every_edge_once():
    """Every kind of edge is followed, and each task gets one node."""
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

    assert [node["id"] for node in graph] == list(range(len(graph)))
    names = {node["id"]: node["name"] for node in graph}
    assert sorted(names.values()) == [
        "alert",
        "build",
        "install",
        "lint",
        "notify",
        "probe",
        "test",
    ]
    nodes = {node["name"]: node for node in graph}
    root = graph[0]
    assert root["name"] == "build"
    assert [names[i] for i in root["upstreams"]] == ["lint", "test"]
    assert [names[i] for i in root["successors"]] == ["notify"]
    assert [names[i] for i in root["fallbacks"]] == ["alert"]
    assert [names[i] for i in root["readiness_checks"]] == ["probe"]
    assert [names[i] for i in nodes["lint"]["upstreams"]] == ["install"]
    assert nodes["test"]["upstreams"] == nodes["lint"]["upstreams"]
    assert nodes["install"]["upstreams"] == []


def test_get_task_graph_keeps_tasks_that_share_a_name_apart():
    """Two tasks named alike are two nodes, each with its own edges."""
    first = Task(name="check")
    second = Task(name="check", upstream=Task(name="fetch"))
    build = Task(name="build", upstream=[first, second])

    graph = get_task_graph(build)

    first_id, second_id = graph[0]["upstreams"]
    assert first_id != second_id
    assert graph[first_id]["name"] == graph[second_id]["name"] == "check"
    assert graph[first_id]["upstreams"] == []
    assert [graph[i]["name"] for i in graph[second_id]["upstreams"]] == ["fetch"]


def test_get_task_graph_of_a_lone_task():
    """A task with no edges is a one-node graph."""
    graph = get_task_graph(Task(name="alone"))
    assert graph == [
        {
            "id": 0,
            "name": "alone",
            "upstreams": [],
            "successors": [],
            "fallbacks": [],
            "readiness_checks": [],
        }
    ]
