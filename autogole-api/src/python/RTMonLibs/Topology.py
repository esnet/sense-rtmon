#!/usr/bin/env python3
"""Interactive topology panel: a device-level graph of the path, drawn by React Flow.

buildTopology() is a pure function of the path model the Mermaid walk leaves
behind (self.orderlist), so test/test_topology.py covers it without a
deployment. The Topology mixin writes that graph to <workdir>/topology/<uid>.json
and points the panel's iframe at the viewer RTMon-Http serves under /topology/.
"""
# E1101: a mixin. config, logger, generated, orderlist and the t_ helpers are
# provided by the classes this is composed with in RTMonWorker.
# pylint: disable=E1101,line-too-long
import json
import os
import re

from RTMonLibs.GeneralLibs import _processName

# Data file names are dashboard uids, which t_createDashboard derives with
# uuid5. The shape of the name is what keeps a request out of other paths.
UID_RE = re.compile(r"^[0-9a-fA-F-]{8,40}$")

# Manifest placeholders. SENSE-O fills these in where it has no value.
PLACEHOLDERS = ("?ipv4?", "?ipv6?", "?port_ipv4?", "?port_ipv6?", "?mac?", "?port_mac?", "?peer?", "?port_name?")


def _real(value):
    """True when the manifest gave an actual value rather than a placeholder."""
    return bool(value) and value not in PLACEHOLDERS


def _shortname(value):
    """The device half of a 'site:device' name, or the whole thing if unsplit."""
    parts = str(value or "").split(":")
    return parts[1] if len(parts) > 1 else parts[0]


def _sitename(value):
    """The site half of a 'site:device' name, or the whole thing if unsplit."""
    return str(value or "").split(":", maxsplit=1)[0]


def _deviceKey(item):
    """A switch appears once per port in the path, so its key is the node."""
    if item.get("Type") == "Host":
        return item.get("Name", "")
    return item.get("Node", "")


class DeviceModel:  # pylint: disable=too-few-public-methods
    """Devices, their ports and the links between them, from one orderlist."""

    def __init__(self, orderlist):
        self.devices = {}  # key -> device dict
        self.order = []  # device keys, first-seen order
        self.portindex = {}  # port URN -> device key
        self.links = {}  # (keyA, keyB) sorted tuple -> link dict
        self._build(orderlist or [])

    def _device(self, key, dtype):
        if key not in self.devices:
            self.devices[key] = {
                "key": key,
                "type": dtype,
                "site": _sitename(key),
                "name": _shortname(key),
                "ports": [],
                "vlans": [],
                "ips": [],
                "macs": [],
                "joint": None,
            }
            self.order.append(key)
        return self.devices[key]

    @staticmethod
    def _note(device, item):
        """Fold one orderlist entry's detail into its device."""
        vlan = item.get("Vlan")
        if vlan and vlan not in device["vlans"]:
            device["vlans"].append(vlan)
        mac = item.get("Mac")
        if _real(mac) and mac not in device["macs"]:
            device["macs"].append(mac)
        for ipkey in ("IPv4", "IPv6"):
            addr = item.get(ipkey)
            if _real(addr) and addr not in device["ips"]:
                device["ips"].append(addr)
        if item.get("JointNetwork"):
            device["joint"] = item["JointNetwork"]

    def _build(self, orderlist):
        for item in orderlist:
            key = _deviceKey(item)
            if not key:
                continue
            if item.get("Type") == "Host":
                device = self._device(key, "Host")
                port = item.get("Interface")
            else:
                device = self._device(key, "Switch")
                port = item.get("Name")
                if item.get("Port"):
                    self.portindex[item["Port"]] = key
            if port and port not in device["ports"]:
                device["ports"].append(port)
            self._note(device, item)
        # Links need the full port index, so they are a second pass.
        for item in orderlist:
            self._linksFor(item, orderlist)

    def _addLink(self, keya, keyb, port, vlan):
        """Record an undirected device link. Self-links are dropped."""
        if not keya or not keyb or keya == keyb:
            return
        if keya not in self.devices or keyb not in self.devices:
            return
        pair = tuple(sorted((keya, keyb)))
        link = self.links.setdefault(pair, {"ports": [], "vlans": []})
        if port and port not in link["ports"]:
            link["ports"].append(port)
        if vlan and vlan not in link["vlans"]:
            link["vlans"].append(vlan)

    def _linksFor(self, item, orderlist):
        """Every link one orderlist entry establishes."""
        if item.get("Type") == "Host":
            self._addLink(_deviceKey(item), self._switchForLink(item.get("Link"), orderlist), None, item.get("Vlan"))
            return
        node = item.get("Node", "")
        # PeerHost names the host on the far end of this port.
        if item.get("PeerHost"):
            self._addLink(node, item["PeerHost"], item.get("Name"), item.get("Vlan"))
        # Peer names a port URN; the device owning that port is the far end.
        peer = item.get("Peer")
        if _real(peer) and peer in self.portindex:
            self._addLink(node, self.portindex[peer], item.get("Name"), item.get("Vlan"))

    @staticmethod
    def _switchForLink(link, orderlist):
        """Resolve a host's Link (_processName of Node_Name) back to its switch."""
        if not link:
            return ""
        for other in orderlist:
            if other.get("Type") != "Switch":
                continue
            if _processName(f'{other.get("Node", "")}_{other.get("Name", "")}') == link:
                return other.get("Node", "")
        return ""

    def switchRuns(self):
        """Switches grouped into connected runs, in first-seen order."""
        switches = [k for k in self.order if self.devices[k]["type"] == "Switch"]
        runs, seen = [], set()
        for seed in switches:
            if seed in seen:
                continue
            run, stack = [], [seed]
            while stack:
                key = stack.pop()
                if key in seen:
                    continue
                seen.add(key)
                run.append(key)
                for pair in self.links:
                    if key in pair:
                        other = pair[1] if pair[0] == key else pair[0]
                        if other not in seen and self.devices[other]["type"] == "Switch":
                            stack.append(other)
            runs.append(run)
        return runs


def _transitLinks(model):
    """Join runs that a domain's unreported transit split in two.

    A domain that does not expose its internals reports only the ports the path
    enters and leaves on, so its two routers arrive in separate runs. They are
    joined by a 'transit' edge, never across sites.
    """
    out = []
    runs = model.switchRuns()
    for idx, run in enumerate(runs):
        for later in runs[idx + 1 :]:
            pair = next(((a, b) for a in run for b in later if model.devices[a]["site"] == model.devices[b]["site"]), None)
            if pair:
                out.append(pair)
    return out


def _plural(count, noun):
    """Return "1 switch", "2 switches", "2 hosts"."""
    return f"{count} {noun}" if count == 1 else f"{count} {noun}{'es' if noun.endswith('h') else 's'}"


def _detail(dev):
    """The metadata line under a device name: its ports, then its VLANs."""
    parts = []
    if dev["ports"]:
        shown = " · ".join(dev["ports"][:3])
        parts.append(shown + (f" +{len(dev['ports']) - 3}" if len(dev["ports"]) > 3 else ""))
    if dev["vlans"]:
        parts.append("VLAN " + ",".join(str(vlan) for vlan in dev["vlans"][:3]))
    return " · ".join(parts)


def _subtitle(model, nodes):
    """Device counts, the sites crossed and the VLANs carried."""
    switches = sum(1 for node in nodes if node["kind"] == "switch")
    sites = {node["site"] for node in nodes if node["site"]}
    parts = [f"{_plural(switches, 'switch')}, {_plural(len(nodes) - switches, 'host')}"]
    if len(sites) > 1:
        parts[0] += f" across {_plural(len(sites), 'site')}"
    vlans = sorted({str(vlan) for dev in model.devices.values() for vlan in dev["vlans"]})
    if vlans:
        parts.append("VLAN " + ", ".join(vlans))
    return "; ".join(parts)


def buildTopology(orderlist):
    """The graph the topology viewer draws, for one reservation.

    Every device carries its role and a metadata line; the subtitle is the
    one-line summary the viewer puts in its header. RTMon has no per-device
    health in the path model, so no device is given a state.
    """
    model = DeviceModel(orderlist)
    degree = {key: 0 for key in model.order}
    for keya, keyb in model.links:
        degree[keya] += 1
        degree[keyb] += 1
    nodes = []
    for key in model.order:
        dev = model.devices[key]
        host = dev["type"] == "Host"
        nodes.append(
            {
                "id": key,
                "label": dev["name"].split(".")[0] if host else dev["name"],
                "site": dev["site"],
                "kind": "host" if host else "switch",
                "role": "server" if host else "switch",
                "state": None,
                "detail": _detail(dev),
                "issues": [],
                "ports": [{"name": port, "vlan": None, "ipv4": None, "ipv6": None, "mac": None, "peer": None} for port in dev["ports"]],
                "vlans": dev["vlans"],
                "ips": dev["ips"],
                "macs": dev["macs"],
                "joint": dev["joint"],
                "degree": degree[key],
                "endpoint": host,
            }
        )
    edges = []
    for (keya, keyb), link in model.links.items():
        scope = "internal" if model.devices[keya]["site"] == model.devices[keyb]["site"] else "interdomain"
        edges.append({"id": f"{keya}--{keyb}", "source": keya, "target": keyb, "vlans": link["vlans"], "ports": link["ports"], "speed": "", "down": False, "sessions": [], "scope": scope})
    for keya, keyb in _transitLinks(model):
        edges.append({"id": f"{keya}--{keyb}--transit", "source": keya, "target": keyb, "vlans": [], "ports": [], "speed": "", "down": False, "sessions": [], "scope": "transit"})
    return {"name": "End-to-End Flow Topology", "subtitle": _subtitle(model, nodes), "status": None, "nodes": nodes, "edges": edges}


class Topology:
    """Topology graph files for the dashboards this worker owns."""

    def _topo_dir(self):
        """Where graph files are written; RTMon-Http serves them from here."""
        return os.path.join(self.config.get("workdir", "/srv/"), "topology")

    def _topo_url(self):
        """The URL a browser reaches RTMon-Http on, or empty if not configured."""
        url = str(self.config.get("topology_url", "") or "")
        return "" if "REPLACEME" in url else url.rstrip("/")

    def topo_removeGraph(self, uid):
        """Remove one dashboard's graph file, if it has one."""
        if not uid or not UID_RE.match(str(uid)):
            return
        try:
            os.remove(os.path.join(self._topo_dir(), f"{uid}.json"))
        except FileNotFoundError:
            pass
        except OSError as ex:
            self.logger.warning("Could not remove topology graph %s: %s", uid, ex)

    def topo_sweepGraphs(self, knownuids):
        """Remove graph files whose dashboard no longer exists."""
        if not os.path.isdir(self._topo_dir()):
            return
        for filename in os.listdir(self._topo_dir()):
            uid, ext = os.path.splitext(filename)
            if ext == ".json" and uid not in knownuids:
                self.topo_removeGraph(uid)

    def t_createTopology(self, *args, **kwargs):
        """The interactive topology panel, or nothing if it is not configured."""
        if str(self.config.get("topdiagrams", "Both")).lower() == "mermaid":
            return []
        url = self._topo_url()
        if not url:
            return []
        uid = str(self.generated.get("uid", ""))
        if not UID_RE.match(uid):
            self.logger.error("No usable dashboard uid for the topology panel: %r", uid)
            return []
        graph = buildTopology(self.orderlist)
        if not graph["nodes"]:
            return []
        os.makedirs(self._topo_dir(), exist_ok=True)
        tmpfile = os.path.join(self._topo_dir(), f"{uid}.json.tmp")
        with open(tmpfile, "w", encoding="utf-8") as fd:
            json.dump(graph, fd)
        os.replace(tmpfile, os.path.join(self._topo_dir(), f"{uid}.json"))
        theme = "light" if str(self.config.get("topology_theme", "dark")).lower() == "light" else "dark"
        row = self.t_addRow(*args, title="End-to-End Flow Topology (Interactive)", collapsed=kwargs.get("collapsed", False))
        panel = self._t_loadTemplate("topology.json")
        panel["options"]["content"] = panel["options"]["content"].replace("REPLACEME_TOPOLOGY_URL", f"{url}/topology/embed.html?data=data/{uid}.json&theme={theme}")
        return self.addRowPanel(row, [panel])
