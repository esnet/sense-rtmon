#!/usr/bin/env python3
"""Offline checks for the interactive topology panel.

The fixtures beside this file are real ordered path models - the shape
findorder() leaves in self.orderlist - so the graph is checked against genuine
multi-domain, multipoint and BGP reservations. The HTTP half is checked by
calling the RTMon-Http handler's file resolver directly.

Run from the repository root:

    python3 test/test_topology.py

Exits non-zero if anything failed.
"""

# pylint: disable=line-too-long

import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "autogole-api", "src", "python"))

from RTMonLibs.ResultsApi import topologyFile  # noqa: E402  pylint: disable=wrong-import-position
from RTMonLibs.Topology import Topology, buildTopology  # noqa: E402  pylint: disable=wrong-import-position

FIXTURES = ("NRP", "BGP", "Debug", "multipoint")
FAILURES = []


def check(condition, message):
    """Record a failure without stopping, so one run reports everything."""
    print(f"  {'ok  ' if condition else 'FAIL'} {message}")
    if not condition:
        FAILURES.append(message)


def load(name):
    """One fixture orderlist."""
    with open(os.path.join(ROOT, "test", f"{name}.json"), "r", encoding="utf-8") as fd:
        return json.load(fd)


def test_graphs():
    """Every fixture produces a consistent graph the viewer can draw."""
    for name in FIXTURES:
        print(name)
        orderlist = load(name)
        graph = buildTopology(orderlist)
        ids = {node["id"] for node in graph["nodes"]}
        check(len(graph["nodes"]) > 1, f"{name}: has devices")
        check(len(ids) == len(graph["nodes"]), f"{name}: node ids are unique")
        check(all(edge["source"] in ids and edge["target"] in ids for edge in graph["edges"]), f"{name}: every edge joins two drawn devices")
        check(all(edge["source"] != edge["target"] for edge in graph["edges"]), f"{name}: no self-links")
        check(all(node["kind"] in ("host", "switch") for node in graph["nodes"]), f"{name}: kinds are host or switch")
        hosts = {item["Name"] for item in orderlist if item.get("Type") == "Host"}
        check({node["id"] for node in graph["nodes"] if node["kind"] == "host"} == hosts, f"{name}: every host is drawn")
        check(all(edge["scope"] in ("internal", "interdomain", "transit") for edge in graph["edges"]), f"{name}: edge scopes are known")
        check(all(node["role"] in ("switch", "server") for node in graph["nodes"]), f"{name}: roles are set for the viewer")
        check(bool(graph["subtitle"]) and graph["name"] == "End-to-End Flow Topology", f"{name}: header reads {graph['subtitle']}")


def test_empty():
    """No path, no devices."""
    print("empty")
    empty = buildTopology([])
    check(empty["nodes"] == [] and empty["edges"] == [], "empty orderlist gives an empty graph")


def test_files():
    """Graph files are written, swept and served only by uid."""
    print("files")
    with tempfile.TemporaryDirectory() as workdir:
        topo = Topology()
        topo.config = {"workdir": workdir}
        topo.logger = None
        os.makedirs(os.path.join(workdir, "topology"))
        for uid in ("aaaaaaaa-1111", "bbbbbbbb-2222"):
            with open(os.path.join(workdir, "topology", f"{uid}.json"), "w", encoding="utf-8") as fd:
                fd.write("{}")
        topo.topo_sweepGraphs({"aaaaaaaa-1111"})
        check(sorted(os.listdir(os.path.join(workdir, "topology"))) == ["aaaaaaaa-1111.json"], "sweep keeps known graphs only")
        topo.topo_removeGraph("../../etc/passwd")
        topo.topo_removeGraph("aaaaaaaa-1111")
        check(not os.listdir(os.path.join(workdir, "topology")), "remove deletes by uid")
        config = {"workdir": workdir, "topology_bundle": "/bundle"}
        check(topologyFile(config, "/topology/data/aaaaaaaa-1111.json") == os.path.join(workdir, "topology", "aaaaaaaa-1111.json"), "graph served from workdir")
        check(topologyFile(config, "/topology/embed.html") == "/bundle/embed.html", "viewer served from bundle")
        check(topologyFile(config, "/topology/data/../../etc/passwd") is None, "traversal refused")
        check(topologyFile(config, "/topology/other.html") is None, "unlisted file refused")


if __name__ == "__main__":
    test_graphs()
    test_empty()
    test_files()
    if FAILURES:
        print(f"\n{len(FAILURES)} failure(s)")
        sys.exit(1)
    print("\nall passed")
