#!/usr/bin/env python3
# Already at 980 of the 1000 line limit before #204, so any feature trips
# too-many-lines. The real fix is moving Mermaid into its own module.
# pylint: disable=E1101,line-too-long,too-many-lines
"""Grafana Template Generation"""

import copy
import html
import os.path
import re
from RTMonLibs.GeneralLibs import loadJson, dumpJson, dumpYaml, escape, escapeES
from RTMonLibs.GeneralLibs import _processName, encodebase64, generateUUID
from RTMonLibs.GeneralLibs import RESULTS_DATASOURCE_NAME


def clamp(n, minn, maxn):
    """Clamp the value between min and max"""
    return max(min(maxn, n), minn)


# The attribute count is the diagram state itself: node groups, port names,
# vlans, mac addresses and the ordered path are all built up across a single
# render. Splitting them into a holder object would move the same 13 values
# behind one more indirection without making any of them easier to follow.
class Mermaid:  # pylint: disable=too-many-instance-attributes
    """Mermaid Template Class"""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.config = kwargs.get("config")
        self.logger = kwargs.get("logger")
        self.mermaid = ["graph LR"]
        self.links = []
        self.portnames = {}
        self.vlans = {}
        self.m_groups = {"Hosts": {}, "Switches": {}}  # Group Hosts and Switches
        self.mac_addresses = {}
        self.orderlist = []
        self.orderlistports = []
        self.instance = None
        self.addedlinks = []
        self.unsubgraphs = []

    def _m_cleanCache(self):
        """Clean Cache"""
        self.links = []
        self.portnames = {}
        self.mermaid = ["graph LR"]
        self.m_groups = {"Hosts": {}, "Switches": {}}
        self.mac_addresses = {}
        self.vlans = {}
        self.orderlist = []
        self.orderlistports = []
        self.instance = None
        self.addedlinks = []
        self.unsubgraphs = []

    def _m_addLink(self, val1, val2):
        """Add Link to link list"""
        if [val1, val2] not in self.links and [val2, val1] not in self.links:
            self.links.append([val1, val2])

    def _m_addPorts(self, port, portname):
        """Add Ports to port list"""
        self.portnames[port] = portname

    def _m_addVlan(self, link, vlan):
        """Add Vlans to vlan list, if not present"""
        newname = _processName(link)
        self.vlans.setdefault(newname, [])
        if vlan not in self.vlans[newname]:
            self.vlans[newname].append(vlan)

    def _addSubgraph(self, name):
        """Add subgraph to the mermaid graph"""
        spaces = 0
        splt = name.split(":")
        if len(splt) == 1:
            self.mermaid.append(f'{" "*spaces}subgraph {splt[0]}')
        elif len(splt) == 2:
            self.mermaid.append(f'{" "*spaces}subgraph {splt[0]}')
            spaces += 2
            uniqname = splt[0] + "_" + splt[1]
            self.mermaid.append(f'{" "*spaces}subgraph {uniqname}[{splt[1]}]')
        else:
            # This should not happen.
            self.logger.debug("addSubgraph received 3 items. That is not supported as unsure how to use uniqname.")
            for val in splt:
                self.mermaid.append(f'{" "*spaces}subgraph {val}')
                spaces += 2

    def _endSubgraph(self, name):
        """Write subgraph ends"""
        spaces = len(name.split(":")) * 2
        for _val in name.split(":"):
            self.mermaid.append(f'{" "*spaces}end')
            spaces -= 2

    def _m_cleanDuplicates(self, start, end):
        """Clean duplicate mermaid entries"""
        # Generate input line from startsize to endsize
        if start == end:
            return
        mermaidsubgraph = "".join(self.mermaid[start:end])
        b64line = encodebase64(mermaidsubgraph)
        if b64line in self.unsubgraphs:
            del self.mermaid[start:end]
        else:
            self.unsubgraphs.append(b64line)

    def _m_addMermaidUnique(self, line):
        """Add to mermaid. Make sure it is unique"""
        start = len(self.mermaid)
        self.mermaid.append(line)
        self._m_cleanDuplicates(start, len(self.mermaid))

    @staticmethod
    def _m_realMac(hostdict):
        """True when the manifest gave a MAC and an address worth recording.

        The manifest fills in ?mac?, ?port_mac?, ?port_ipv4? and ?port_ipv6?
        where it has no value, so a host carrying only those has nothing to
        record.
        """
        if hostdict.get("Mac", "?mac?") in ("?mac?", "?port_mac?"):
            return False
        return hostdict["IPv6"] != "?port_ipv6?" or hostdict["IPv4"] != "?port_ipv4?"

    def _m_recordMac(self, hostdict):
        """Record mac into var"""
        try:
            hostname = hostdict["Name"].split(":")[1]
            sitehost = hostdict["Name"].split(":")[0]
        except IndexError as ex:
            hostname = hostdict["Name"]
            sitehost = hostdict["Node"]
            self.logger.debug(f"Got Exception: {ex}")
        self.mac_addresses.setdefault(sitehost, {})
        self.mac_addresses[sitehost].setdefault(hostname, {})
        if self._m_realMac(hostdict) and hostdict["Mac"] not in self.mac_addresses[sitehost][hostname]:
            self.mac_addresses[sitehost][hostname] = hostdict["Mac"]

    def _m_addBGP(self, item, ipkey, bgppeer):
        """Add BGP into Mermaid graph"""
        if not item.get("Site", None):
            return
        for intitem in self.instance.get("intents", []):
            for connections in intitem.get("json", {}).get("data", {}).get("connections", []):
                for terminal in connections.get("terminals", []):
                    if "uri" not in terminal:
                        continue
                    if item["Site"] == terminal["uri"] and terminal.get(f"{ipkey.lower()}_prefix_list", None):
                        val = terminal[f"{ipkey.lower()}_prefix_list"]
                        # Mermaid key for IPv4/6 IP
                        mermaidpeerkey = "BGP" + "_" + ipkey + "_" + _processName(val)

                        self._m_addMermaidUnique(f"        {mermaidpeerkey}(BGP_{ipkey})")
                        self._m_addLink(bgppeer, mermaidpeerkey)
                        self._m_addMermaidUnique(f"        {mermaidpeerkey}_peer({val})")
                        self._m_addLink(mermaidpeerkey, f"{mermaidpeerkey}_peer")

    def _m_addSwitch(self, item):
        """Add Switch to Mermaid"""
        startsize = len(self.mermaid)
        uniqname = _processName(f'{item["Node"]}_{item["Name"]}')
        self.m_groups["Switches"].setdefault(item["Node"], {}).setdefault(item["Name"], {})
        self.m_groups["Switches"][item["Node"]][item["Name"]] = item
        self._m_recordMac(item)  # Record mac of switch interfaces
        subgraphval = ""
        if item.get("JointSite", False):
            subgraphval = item["JointSite"]
            self._addSubgraph(subgraphval)
            self.mermaid.append(f'        {uniqname}("{item["JointNetwork"]}")')
        else:
            subgraphval = item["Node"]
            self._addSubgraph(subgraphval)
            self.mermaid.append(f'        {uniqname}("{item["Name"]}")')
        if "Peer" in item and item["Peer"] != "?peer?":
            self._m_addLink(uniqname, _processName(item["Peer"]))
            if "Vlan" in item and item["Vlan"]:
                self._m_addVlan(f'{uniqname}_{item["Peer"]}', item["Vlan"])
        self._m_addPorts(_processName(item["Port"]), uniqname)
        # Add IPv4/IPv6 on the switch
        for ipkey, ipdef in {"IPv4": "?port_ipv4?", "IPv6": "?port_ipv6?"}.items():
            if ipkey in item and item[ipkey] != ipdef:
                uniqname = _processName(f'{item["Node"]}')
                mermaidipkey = uniqname + "_" + ipkey + "_" + _processName(item[ipkey])
                self._m_addMermaidUnique(f"        {mermaidipkey}({item[ipkey]})")
                if item.get("Vlan"):
                    self._m_addMermaidUnique(f'        {uniqname}_vlan{item["Vlan"]}(vlan.{item["Vlan"]})')
                    self._m_addLink(_processName(item["Port"]), f'{uniqname}_vlan{item["Vlan"]}')
                    # Generate unique ipkey vkey
                    self._m_addLink(f'{uniqname}_vlan{item["Vlan"]}', f"{mermaidipkey}")
                    # Add BGP Peering information
                    self._m_addBGP(item, ipkey, f"{mermaidipkey}")
        self._endSubgraph(subgraphval)
        endsize = len(self.mermaid)
        self._m_cleanDuplicates(startsize, endsize)
        return uniqname

    def _m_addHost(self, host):
        """Add Host to Mermaid"""
        uniqname = _processName(f'{host["Name"]}_{host["Interface"]}')
        self.m_groups["Hosts"].setdefault(host["Name"], {}).setdefault(host["Interface"], {})
        self._addSubgraph(host["Name"])
        self.m_groups["Hosts"][host["Name"]][host["Interface"]] = host
        self._m_addMermaidUnique(f'        {uniqname}("{host["Interface"]}")')
        self._m_recordMac(host)  # Record mac of host interface
        if "Interface" in host:
            self.mermaid.append(f'        {uniqname}("{host["Interface"]}")')
            for ipkey, ipdef in {"IPv4": "?ipv4?", "IPv6": "?ipv6?"}.items():
                if ipkey in host and host[ipkey] != ipdef:
                    self._m_addMermaidUnique(f"        {uniqname}_{ipkey}({host[ipkey]})")
                    if host.get("Vlan"):
                        self._m_addMermaidUnique(f'        {uniqname}_vlan{host["Vlan"]}(vlan.{host["Vlan"]})')
                        self._m_addLink(uniqname, f'{uniqname}_vlan{host["Vlan"]}')
                        self._m_addLink(f'{uniqname}_vlan{host["Vlan"]}', f"{uniqname}_{ipkey}")
                        self.m_groups["Hosts"].setdefault(host["Name"], {}).setdefault(f'vlan.{host["Vlan"]}', {})
        self._endSubgraph(host["Name"])
        if "Link" in host:
            self._m_addLink(uniqname, host["Link"])
            if "Vlan" in host and host["Vlan"]:
                self._m_addVlan(f'{uniqname}_{host["Link"]}', host["Vlan"])
        return uniqname

    def _m_addMermaidLink(self, line, end1, end2, vlan):
        """Add mermaid link and track added"""
        if [end1, end2, vlan] in self.addedlinks:
            return
        if line not in self.mermaid:
            self.mermaid.append(line)
        self.addedlinks.append([end1, end2, vlan])
        self.addedlinks.append([end2, end1, vlan])

    def _m_getVlan(self, link):
        """Get Vlan for link pair"""
        for tmp in [f"{link[0]}_{link[1]}", f"{link[1]}_{link[0]}"]:
            if tmp in self.vlans:
                return self.vlans[tmp]
        return None

    def _m_createMermaidLinks(self):
        """Create Mermaid Links"""
        for link in self.links:
            end1 = link[0] if link[0] not in self.portnames else self.portnames[link[0]]
            end2 = link[1] if link[1] not in self.portnames else self.portnames[link[1]]
            vlan = self._m_getVlan(link)
            # Add all links if vlan present
            if vlan:
                for tmpvlan in vlan:
                    line = f"    {end1}<--{tmpvlan}-->{end2}"
                    self._m_addMermaidLink(line, end1, end2, tmpvlan)
            # Add links without vlan
            else:
                line = f"    {end1}<-->{end2}"
                self._m_addMermaidLink(line, end1, end2, vlan)

    def _m_addItem(self, item):
        """Add Item to the list"""
        if item["Type"] == "Host":
            self._m_addHost(item)
        elif item["Type"] == "Switch":
            self._m_addSwitch(item)

    def _findHost(self, manifest, _nexthop, lastitem):
        for idx, item in enumerate(manifest["Ports"]):
            for hostdata in item.get("Host", []):
                tmphost = self.so_override(hostdata)
                tmpitem = self.so_override(item)
                tmphost["Type"] = "Host"
                tmphost["Vlan"] = None if not tmpitem.get("Vlan") else tmpitem["Vlan"]
                tmphost["Link"] = _processName(f'{tmpitem["Node"]}_{tmpitem["Name"]}')
                samedomain = tmpitem["Node"].startswith(tmphost["Name"].split(":")[0])
                if item.get("Peer", "?peer?") == "?peer?" and samedomain:
                    item["PeerHost"] = tmphost["Name"]
                elif not samedomain:
                    item["Peer"] = "?peer?"
                self.orderlist.append(tmphost)
                del tmpitem["Host"]
                tmpitem["Type"] = "Switch"
                self.orderlist.append(tmpitem)
                nexthoptype = "Node"
                if not samedomain:
                    nexthoptype = "Peer"
                return idx, tmpitem["Node"], tmpitem, nexthoptype
        return None, None, lastitem, None

    def _findNodeName(self, manifest, searchuri):
        """Find NodeName based on URI"""
        for item in manifest["Ports"]:
            tmpitem = self.so_override(item)
            if tmpitem.get("Site") == searchuri:
                return tmpitem["Node"]
        return None

    def _findNode(self, manifest, node, lastitem):
        nextHop = ""
        delitems = []
        tmpitem = None
        for idx, item in enumerate(manifest["Ports"]):
            tmpitem = self.so_override(item)
            if tmpitem["Node"] == node:
                if "Host" in tmpitem and tmpitem["Host"]:
                    hostid, _, _, _ = self._findHost(manifest, None, tmpitem)
                    delitems.append(hostid)
                    continue
                tmpitem["Type"] = "Switch"
                self.orderlist.append(tmpitem)
                if tmpitem["Peer"] != "?peer?" and item["Peer"] not in self.orderlistports:
                    tmpitem["Type"] = "Switch"
                    self.orderlistports.append(tmpitem["Peer"])
                    nextHop = tmpitem["Peer"]
                delitems.append(idx)
        return delitems, nextHop, tmpitem if tmpitem else lastitem

    def _findPeer(self, manifest, peer, lastitem):
        for idx, item in enumerate(manifest["Ports"]):
            tmpitem = self.so_override(item)
            if tmpitem["Port"] == peer:
                tmpitem["Type"] = "Switch"
                self.orderlist.append(tmpitem)
                return idx, tmpitem["Node"], tmpitem
        return None, None, lastitem

    # Walks the manifest hop by hop and has a distinct case per hop shape. The
    # branches are the cases, so collapsing them would only move the same
    # decisions into helpers that are meaningless on their own.
    def findorder(self, manifest):  # pylint: disable=too-many-branches,too-many-statements
        """Find all orders of the manifest"""
        nexthop = None
        nexthoptype = "Host"
        counter = 50
        lastitem = None
        loopcount = 5
        while len(manifest["Ports"]) > 0:
            if nexthoptype == "Host":
                hostid, nexthop, lastitem, nexthoptype = self._findHost(manifest, nexthop, lastitem)
                if hostid is not None:
                    del manifest["Ports"][hostid]
                    continue
            if nexthoptype == "Node":
                hostid, nexthop, lastitem = self._findNode(manifest, nexthop, lastitem)
                if hostid:
                    hostid.sort(reverse=True)  # Deletion should happen from the last item
                    for idx in hostid:
                        del manifest["Ports"][idx]
                    nexthoptype = "Peer"
                else:
                    nexthoptype = "Host"
                continue
            if nexthoptype == "Peer":
                hostid, nexthop, lastitem = self._findPeer(manifest, nexthop, lastitem)
                nexthoptype = "Node"
                if hostid is not None:
                    del manifest["Ports"][hostid]
                    nexthoptype = "Node"
                continue
            if not nexthop and nexthoptype == "Host" and lastitem:
                nexthop = lastitem["Node"]
                nexthoptype = "Node"
            counter -= 1
            if counter < 0:
                self.logger.warning("Counter reached 0, restarting loop with findNode")
                self.logger.warning(f"Remaining items: {manifest['Ports']}")
                # Use findNode and take the first item from the list
                loopcount -= 1
                if loopcount < 0:
                    self.logger.error("Loopcount reached 0, breaking")
                    break
                # If first loop fails to find Host. Then next will look
                # For a Specific
                if loopcount == 4:
                    # Get terminal from instance;
                    # Find Node name;
                    try:
                        searchuri = self.instance["intents"][0]["json"]["data"]["connections"][0]["terminals"][0]["uri"]
                        nexthop = self._findNodeName(manifest, searchuri)
                        if nexthop:
                            nexthoptype = "Node"
                        else:
                            raise KeyError("Unfound Node Name")
                    except (IndexError, KeyError):
                        nexthoptype = "Node"
                        nexthop = manifest["Ports"][0]["Node"]
                else:
                    nexthoptype = "Node"
                    nexthop = manifest["Ports"][0]["Node"]
                counter = 50

    def m_getMermaidContent(self, instance, manifest):
        """Create Mermaid Template"""
        self._m_cleanCache()
        self.instance = instance
        self.findorder(manifest)
        for item in self.orderlist:
            self._m_addItem(item)
        # Now we can create all links
        self._m_createMermaidLinks()
        for line in self.mermaid:
            self.logger.debug(line)
        return self.mermaid


# Same as Mermaid: these are the accumulators one dashboard render writes into,
# and _clean resets them together at the top of every render.
class Template:  # pylint: disable=too-many-instance-attributes
    """Autogole SENSE Grafana RTMon API"""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.config = kwargs.get("config")
        self.logger = kwargs.get("logger")
        self.templatePath = self.config["template_path"]
        self.generated = {}
        self.t_dsourceuid = 0
        self.nextid = 0
        self.gridPos = {"x": 0, "y": 0, "w": 24, "h": 8}
        self.annotationids = []
        self.datawarnings = []
        self.dataavailable = {}
        self.debugmode = False

    def _clean(self):
        """Clean previous generated data"""
        self.generated = {}
        self.annotationids = []
        self.nextid = 0
        self.datawarnings = []
        self.dataavailable = {}
        self.debugmode = False

    def __getTitlesUrls(self, site, link, **kwargs):
        """Get Titles and URLs"""
        title = link.get("title", "Link-Title-Not-Present-in-Config")
        url = link.get("url", "https://link-not-present-in-config")
        title = title.replace("$$REPLACEMESITENAME$$", site)
        url = url.replace("$$REPLACEMESITENAME$$", site)
        uuid = kwargs.get("referenceUUID", None)
        senseodomain = kwargs.get("orchestrator", None)
        if uuid and senseodomain:
            url = url.replace("$$REPLACEMESENSEODOMAIN$$", senseodomain)
            url = url.replace("$$REPLACEMEDELTAUUID$$", uuid)
        return title, url

    def _getNextID(self, recordAnnotations=False):
        """Get Next ID"""
        self.nextid += 1
        if recordAnnotations:
            self.annotationids.append(self.nextid)
        return self.nextid

    def _getNextRowID(self):
        """Increase Row ID"""
        self.nextid += 100
        return self.nextid

    def addRowPanel(self, row, panels, recordAnnotations=False):
        """Add Panel to the Row (Depending on collapsed or not)"""
        # https://github.com/grafana/grafana/issues/50855
        out = []
        if not row["collapsed"]:
            out.append(row)
        for pan in panels:
            # A text panel has no time axis to draw an annotation on, so
            # recording its id only buys an extra Grafana write for every
            # annotation of every submitted action.
            pan["id"] = self._getNextID(recordAnnotations and pan.get("type") != "text")
            if "gridPos" not in pan:
                pan["gridPos"] = self.gridPos
            if row["collapsed"]:
                row["panels"].append(pan)
            else:
                out.append(pan)
        if row["collapsed"]:
            out.append(row)
        return out

    def _t_getDataSource(self, name, key="uid", default=1):
        """Get Data Source"""
        return self.datasources.get(name, {}).get(key, default)

    def _t_setDataSourceUid(self, *_args):
        """Get Data Source UID"""
        # Always the historical source (1min resolution). The orchestrator has no
        # way to tell RTMon that an instance wants the real time one (5sec), so
        # there is nothing to choose between here until it does.
        name = self.config.get("data_sources", {}).get("general", "Prometheus")
        self.t_dsourceuid = self._t_getDataSource(name)

    def _t_loadTemplate(self, templateName):
        """Load Template"""
        template = None
        with open(os.path.join(self.templatePath, templateName), "r", encoding="utf-8") as fd:
            template = loadJson(fd.read(), self.logger)
        return template

    def t_addRow(self, *_args, **kwargs):
        """Add Row to the Dashboard"""
        out = self._t_loadTemplate("row.json")
        out["title"] = kwargs.get("title", "Row Title Not Present")
        out["id"] = self._getNextRowID()
        if "collapsed" in kwargs:
            out["collapsed"] = kwargs["collapsed"]
        return out

    # One local per link attribute the Grafana link object needs, built in a
    # loop over the configured links. There is no smaller unit to extract.
    def t_addLinks(self, *_args, **kwargs):  # pylint: disable=too-many-locals
        """Add Links to the Dashboard"""

        def _getSiteDashbUID(site):
            for key in ["NSI", "SiteRM"]:
                uid = self.dashboards.get(key, {}).get(site, {}).get("uid", None)
                if uid:
                    return uid
            return None

        ret = []
        out = self._t_loadTemplate("links.json")
        sites = []
        # First need to identify all sites (only uniques, as it can repeat)
        for sitehost, _interfaces in self.m_groups["Hosts"].items():
            sitename = sitehost.split(":")[0]
            if sitename in self.dashboards and sitename not in sites:
                sites.append(sitename)
        for sitehost, _interfaces in self.m_groups["Switches"].items():
            sitename = sitehost.split(":")[0]
            if (sitename in self.dashboards.get("SiteRM", {}) or sitename in self.dashboards.get("NSI", {})) and sitename not in sites:
                sites.append(sitename)

        # Add dynamic urls from configuration and replace sitename with site
        addedUrls = []
        for site in sites:
            tmpcopy = copy.deepcopy(out)
            tmpcopy["title"] = f"Site Monitoring: {site}"
            uid = _getSiteDashbUID(site)
            if not uid:
                self.logger.debug(f"Site {site} dashboard does not exist in Grafana. Will not add link back.")
                continue
            tmpcopy["url"] = f"{self.config['grafana_host']}/d/{uid}"
            ret.append(tmpcopy)
            for link in self.config["template_links"]:
                title, url = self.__getTitlesUrls(site, link, **kwargs)
                if url not in addedUrls:
                    tmpcopy = copy.deepcopy(out)
                    tmpcopy["title"] = title
                    tmpcopy["url"] = url
                    ret.append(tmpcopy)
                addedUrls.append(url)
        return ret

    def t_addText(self, *args):
        """Add Text Panel to the Dashboard"""
        out = self._t_loadTemplate("text.json")
        out["id"] = self._getNextID()
        out["title"] = args[0]
        out["options"]["content"] = args[1]
        return out

    def t_createDashboard(self, *args, **kwargs):
        """Load Dashboard Template and add all args as needed"""
        out = self._t_loadTemplate("dashboard.json")
        # Update title;
        title = f'{args[0]["alias"]}|Flow: {args[0]["intents"][0]["id"]}|{args[0]["timestamp"]}'
        if self.devname:
            title += f" ({self.devname})"
        out["title"] = title
        for key in ["referenceUUID", "orchestrator", "submission"]:
            if key in kwargs:
                out["tags"].append(kwargs[key])
        out["tags"].append(self.config["template_tag"])
        # Generate dynamic UUID from title
        out["uid"] = generateUUID(title)
        return out

    def t_createHostFlow(self, item, num, *args):
        """Create Host Flow Template"""
        out = []
        sitehost = item["Name"]
        interfaces = self.m_groups["Hosts"].get(sitehost, "")
        if not interfaces:
            self.logger.error(f"Host {sitehost} not found in the groups")
            return out
        try:
            sitename = sitehost.split(":")[0]
            hostname = sitehost.split(":")[1]
            self.t_dataAvailable("Host", sitehost, sitename, hostname)
        except IndexError as ex:
            hostname = item["Name"]
            sitehost = item["Node"]
            self.logger.debug(f"Got Exception: {ex}")
        if self.t_skipMonitoring("Host", sitehost):
            return out
        intfline = "|".join(interfaces.keys())
        row = self.t_addRow(*args, title=f"{num}. Host Flow Summary: {sitehost}")
        panels = dumpJson(self._t_loadTemplate("hostflow.json"), self.logger)
        panels = panels.replace("REPLACEME_DATASOURCE", str(self.t_dsourceuid))
        panels = panels.replace("REPLACEME_SITENAME", sitename)
        panels = panels.replace("REPLACEME_HOSTNAME", hostname)
        panels = panels.replace("REPLACEME_INTERFACE", intfline)
        panels = loadJson(panels, self.logger)
        out += self.addRowPanel(row, panels, True)
        return out

    @staticmethod
    def __t_vppNames(intfname, vlan):
        """VPP spellings of a manifest port name, or [] when it is not one.

        The manifest carries the short form the model uses, "e2". VPP exports
        the same port to Prometheus as "Ethernet2_0_0", and its sub-interface
        as "Ethernet2_0_0.<vlan>", so neither spelling matches the manifest.
        """
        match = re.match(r"^e(\d+)$", intfname.strip())
        if not match:
            return []
        base = f"Ethernet{match.group(1)}_0_0"
        return [base, f"{base}.{vlan}"] if vlan else [base]

    def __t_intfFilter(self, interfaces, templateType):
        """Interface regex for a switch flow template.

        The vpp template used to graph every interface the site exports,
        because VPP metrics carry no hostname label to narrow them with. The
        port names do narrow them, but only in their VPP spelling, so a switch
        whose ports yield none falls back to matching everything rather than
        silently graphing an empty panel.
        """
        intfline = self.__t_findIntf(interfaces)
        if templateType != "vpp":
            return intfline
        if not re.search(r"Ethernet\d+_0_0", intfline):
            self.t_recordWarning("No VPP interface name could be derived for this switch, so its flow panel shows every interface the site exports.")
            return ".*"
        return intfline

    @staticmethod
    def __t_findIntf(interfaces, maininc=True):
        """Find Interface"""
        intfs = []
        for intfname, intfdata in interfaces.items():

            if "?port_name?" == intfname:
                continue
            if "JointNetwork" in intfdata:
                # ifDescr=~"newy32aoa-cr6::1/1/c13/1|newy32aoa-cr6::.*1/1/c13/1-2015"
                # 'JointNetwork': 'newy32aoa-cr6|1_1_c13_1|fabric'
                splitdata = intfdata["JointNetwork"].split("|")
                if len(splitdata) >= 2:
                    if maininc:
                        intfs.append(f"{splitdata[0]}.*{splitdata[1].replace('_', '/')}")
                    intfs.append(f"{splitdata[0]}.*{splitdata[1].replace('_', '/')}-{intfdata['Vlan']}")
                if len(splitdata) == 3:
                    intfs.append(splitdata[2])
            else:
                intfs.append(intfname)
                # Add also lowercase and space removed intf names
                # https://github.com/esnet/sense-rtmon/issues/128
                intfs.append(intfname.lower())
                intfs.append(intfname.replace(" ", ""))
                intfs.append(intfname.lower().replace(" ", ""))
                intfs += Template.__t_vppNames(intfname, intfdata.get("Vlan"))
            # If we have a Vlan, add it to the interface
            if "Vlan" in intfdata and intfdata["Vlan"]:
                for key in ["Vlan", "Vlan."]:
                    intfs.append(f"{key}{intfdata['Vlan']}")
                    intfs.append(f"{key.lower()}{intfdata['Vlan']}")
                    intfs.append(f"{key.upper()}{intfdata['Vlan']}")
        # The case and space variants collapse onto each other for most port
        # names, so the alternation repeats itself. Identical branches match
        # nothing extra, they just make the query harder to read.
        intfline = "|".join(dict.fromkeys(intfs))
        return intfline

    @staticmethod
    def __t_findVlans(interfaces):
        """VLAN label values SNMPMon reports for these interfaces, as a regex.

        SNMPMon writes the label as "Vlan <id>", so they are matched in that form
        rather than as bare numbers.
        """
        vlans = []
        for intfdata in interfaces.values():
            if not isinstance(intfdata, dict):
                continue
            vlan = intfdata.get("Vlan", "")
            if vlan and f"Vlan {vlan}" not in vlans:
                vlans.append(f"Vlan {vlan}")
        return "|".join(vlans)

    def _t_createQoSPanel(self, sitehost, sitename, hostname, interfaces):
        """QoS reservation panel for one switch, when SNMPMon reports one.

        Selected on sitename, key1 and VLAN rather than on key2. key2 is the port
        name as the device spells it (Port-channel_102, et-0-0-32, sense-mghpcc),
        which does not match the interface names RTMon carries. The VLAN does,
        and it narrows the series to this instance instead of showing every
        reservation on the switch.
        """
        vlans = self.__t_findVlans(interfaces)
        if not vlans:
            self.t_recordWarning(f"No VLAN found in the manifest for switch {sitehost}, so its QoS reservation panel is not shown.")
            return []
        if self.t_qosAvailable(sitehost, sitename, hostname, vlans) is False and not self.debugmode:
            return []
        panels = dumpJson(self._t_loadTemplate("qos.json"), self.logger)
        panels = panels.replace("REPLACEME_DATASOURCE", str(self.t_dsourceuid))
        panels = panels.replace("REPLACEME_SITENAME", sitename)
        panels = panels.replace("REPLACEME_HOSTNAME", hostname)
        panels = panels.replace("REPLACEME_VLANS", escape(vlans))
        return loadJson(panels, self.logger)

    def _t_createBgpPanel(self, sitehost, sitename, hostname):
        """BGP peer status panel for one switch, when the FE exports BGP data.

        The SiteRM FE exports bgp_session_state (and bgp_prefixes_*) to
        Prometheus with a ``sense`` label that is set true for SENSE-managed
        sessions. This shows one state timeline per peer of the switch the
        path crosses, so the legend answers "was the SENSE path used" at a
        glance: `SENSE:true` peers are the SENSE fabric sessions.
        """
        if self.t_bgpAvailable(sitehost, sitename, hostname) is False and not self.debugmode:
            return []
        panels = dumpJson(self._t_loadTemplate("bgp.json"), self.logger)
        panels = panels.replace("REPLACEME_DATASOURCE", str(self.t_dsourceuid))
        panels = panels.replace("REPLACEME_SITENAME", sitename)
        panels = panels.replace("REPLACEME_HOSTNAME", hostname)
        return loadJson(panels, self.logger)

    # The advertised action, the fout key its results land under, and the panel
    # title. executeperf is absent on purpose: it is one action and three
    # applications, and which one ran is only known from the task settings.
    actionResultPanels = {
        "executepinghost": ("pinghost", "Ping from Hosts"),
        "executepingnet": ("pingnet", "Ping from Network"),
        "executetraceroute": ("traceroute", "Traceroute from Hosts"),
        "executetraceroutenet": ("traceroutenet", "Traceroute from Network"),
    }

    def _t_actionResultPanel(self, dsuid, uuid, key, label):
        """One table of what a single action returned."""
        panels = dumpJson(self._t_loadTemplate("actionresults.json"), self.logger)
        panels = panels.replace("REPLACEME_RESULTS_DATASOURCE", str(dsuid))
        panels = panels.replace("REPLACEME_INSTANCEUUID", uuid)
        panels = panels.replace("REPLACEME_ACTIONKEY", key)
        panels = panels.replace("REPLACEME_ACTIONLABEL", label)
        return loadJson(panels, self.logger)

    def _t_wantedActionResults(self, taskinfo):
        """(fout key, title) for every action this task asked RTMon to run."""
        wanted = []
        for action, (key, label) in self.actionResultPanels.items():
            if self.getTaskEnabled(taskinfo, action):
                wanted.append((key, label))
        if self.getTaskEnabled(taskinfo, "executeperf"):
            app = taskinfo.get("config", {}).get("settings", {}).get("executeperf.perfapp", "")
            if app in ("iperf", "fdt", "ethr"):
                wanted.append((app, f"Performance Test ({app})"))
        return wanted

    def t_addActionResults(self, *args, **kwargs):
        """Panels showing what the submitted SiteRM actions returned.

        Driven by what the task enabled rather than by what is already cached:
        the dashboard is built before the first action is submitted, so a panel
        keyed off existing results would never appear until the next rebuild.
        An empty table until the first run lands is the honest state.
        """
        if not self.config.get("http_api_enabled", False):
            return []
        uuid = kwargs.get("referenceUUID", "")
        wanted = self._t_wantedActionResults(kwargs.get("taskinfo") or {})
        if not uuid or not wanted:
            return []
        dsuid = self._t_getDataSource(RESULTS_DATASOURCE_NAME, default=None)
        if not dsuid:
            # g_ensureResultsDataSource already logged why it is missing.
            # Panels bound to a datasource that does not exist render a wall of
            # "datasource not found" where the dashboard should be.
            self.t_recordWarning("The results datasource is missing from Grafana, so the debug action result panels are not shown.")
            return []
        panels = []
        for key, label in wanted:
            panels += self._t_actionResultPanel(dsuid, uuid, key, label)
        row = self.t_addRow(*args, title="Debug Action Results")
        return self.addRowPanel(row, panels)

    def t_addSitermWarnings(self, *args, **kwargs):
        """Panel of what each SiteRM on this path says about its own services.

        Not gated on any action being enabled, unlike the result panels: a site
        whose LookUpService or ValidatorService is complaining is worth seeing on
        every path that crosses it, whether or not anybody asked for a ping.
        """
        if not self.config.get("http_api_enabled", False):
            return []
        uuid = kwargs.get("referenceUUID", "")
        if not uuid:
            return []
        dsuid = self._t_getDataSource(RESULTS_DATASOURCE_NAME, default=None)
        if not dsuid:
            self.t_recordWarning("The results datasource is missing from Grafana, so the SiteRM service warnings panel is not shown.")
            return []
        panels = dumpJson(self._t_loadTemplate("sitermwarnings.json"), self.logger)
        panels = panels.replace("REPLACEME_RESULTS_DATASOURCE", str(dsuid))
        panels = panels.replace("REPLACEME_INSTANCEUUID", uuid)
        row = self.t_addRow(*args, title="SiteRM Service Warnings")
        return self.addRowPanel(row, loadJson(panels, self.logger))

    def _t_createESnetSwitchFlow(self, sitehost, num, *args):
        """Create ESnet Switch Flow Template to query stardust directly"""
        out = []
        interfaces = self.m_groups["Switches"].get(sitehost, "")
        sitename = sitehost.split(":")[0]
        hostname = sitehost.split(":")[1]
        for _intfname, intfdata in interfaces.items():
            tmpdict = {
                "device": intfdata["JointNetwork"].split("|")[0],
                "port": intfdata["JointNetwork"].split("|")[1].replace("_", "/"),
                "vlan": intfdata["Vlan"],
            }
            row = self.t_addRow(*args, title=f"{num}. Switch Flow Summary: {sitehost}")
            panels = dumpJson(self._t_loadTemplate("switchflow-custom-esnet.json"), self.logger)
            panels = panels.replace("REPLACEME_DATASOURCE", str(self._t_getDataSource("ESnet")))
            panels = panels.replace("REPLACEME_SITENAME", sitename)
            panels = panels.replace("REPLACEME_HOSTNAME", hostname)
            panels = panels.replace("REPLACEME_INTERFACE", escapeES(f"{tmpdict['device']}::{tmpdict['port']}"))
            panels = panels.replace("REPLACEME_INTERVLAN", escapeES(self.__t_findIntf(interfaces, False)))
            panels = panels.replace("REPLACEME_VLANNAME", f"Vlan{tmpdict['vlan']}")
            panels = loadJson(panels, self.logger)
            out += self.addRowPanel(row, panels, True)
        return out

    # Builds one query per (vlan, peer site, peer host, mac) combination, so the
    # locals are the loop variables of a four deep walk plus the substitutions.
    def _t_createESnetL2Debug(self, sitehost, interfaces, refid):  # pylint: disable=too-many-locals
        """Create ESnet L2 Debug Template to query stardust directly"""
        queries = []
        try:
            sitename = sitehost.split(":")[0]
            hostname = sitehost.split(":")[1]
        except IndexError as ex:
            self.logger.error(f"Got Exception: {ex}")
            self.logger.error(f"Sitehost: {sitehost}")
            self.logger.error(f"Interfaces: {interfaces}")
            self.logger.error("This happens for Sites/Switches not exposing correct Sitename/Port. Are you missing an override?")
            hostname = sitehost
            sitename = sitehost

        origin_query = self._t_loadTemplate("l2state-query-custom-esnet.json")
        # For each host mac address - do mac_table_info
        vlans = []
        for _intf, intfdata in interfaces.items():
            if "Vlan" in intfdata and intfdata["Vlan"] not in vlans:
                vlans.append(intfdata["Vlan"])
        for vlan in vlans:
            for ssite, sdata in self.mac_addresses.items():
                for mhost, macaddr in sdata.items():
                    if not macaddr:
                        continue
                    if sitehost == ssite:
                        continue
                    query = dumpJson(copy.deepcopy(origin_query), self.logger)
                    query = query.replace("REPLACEME_SITENAME", sitename)
                    query = query.replace("REPLACEME_HOSTNAME", hostname)
                    query = query.replace("REPLACEME_MACADDR", str(macaddr).upper())
                    query = query.replace("REPLACEME_DATASOURCE", str(self._t_getDataSource("ESnet")))
                    query = query.replace("REPLACEME_DATATYPE", str(self._t_getDataSource("ESnet", key="type", default="prometheus")))
                    query = query.replace("REPLACEME_INTERFACE", escapeES(self.__t_findIntf(interfaces, False)))
                    query = query.replace("REPLACE_ME_LEGEND", f"MAC address of {ssite} {mhost} visible in mac table ({vlan})")
                    query = query.replace("REPLACE_ME_REFID", f"A{refid}")
                    refid += 1
                    queries.append(loadJson(query, self.logger))
        panel = self._t_loadTemplate("l2state.json")
        panel["id"] = self._getNextID()
        panel["title"] = f"L2 Debugging for Switch: {sitehost}"
        panel["interval"] = "60s"
        panel["timeshift"] = "60s"
        panel["targets"] = queries
        panel["datasource"]["uid"] = str(self._t_getDataSource("ESnet"))
        panel["datasource"]["type"] = str(self._t_getDataSource("ESnet", key="type", default="prometheus"))
        panel["gridPos"]["h"] = 4 + len(queries)
        return [panel]

    def _t_createESnetAllMacDebug(self, sitename, hostnames, *args):
        """Create ESnet All Mac Debug Template to query stardust directly"""
        out = []
        for hostname in hostnames:
            row = self.t_addRow(*args, title=f"All MAC Addresses ({sitename}, {hostname})")
            # Add AllMacs panel
            panel = dumpJson(self._t_loadTemplate("allmacs-custom-esnet.json"), self.logger)
            panel = panel.replace("REPLACEME_DATASOURCE", str(self._t_getDataSource("ESnet")))
            panel = panel.replace("REPLACEME_DATATYPE", str(self._t_getDataSource("ESnet", key="type", default="prometheus")))
            panel = panel.replace("REPLACEME_SITENAME", sitename)
            panel = panel.replace("REPLACEME_HOSTNAME", f"{hostname}.*")
            panel = loadJson(panel, self.logger)
            out += self.addRowPanel(row, [panel])
        return out

    def t_createSwitchFlow(self, item, num, *args):
        """Create Switch Flow Template"""
        out = []
        sitehost = item["Node"]
        interfaces = self.m_groups["Switches"].get(sitehost, "")
        if not interfaces:
            self.logger.error(f"Switch {sitehost} not found in the groups")
            return out
        try:
            sitename = sitehost.split(":")[0]
            hostname = sitehost.split(":")[1]
        except IndexError as ex:
            self.logger.error(f"Got Exception: {ex}")
            self.logger.error(f"Sitehost: {sitehost}")
            self.logger.error(f"Interfaces: {interfaces}")
            self.logger.error("This happens for Sites/Switches not exposing correct Sitename/Port. Are you missing an override?")
            hostname = item["Name"]
            sitehost = item["Node"]

        # Custom Site template based on sitename (for now only for ESnet, might need to expand to other sites in future)
        if sitename.lower() == "esnet":
            return self._t_createESnetSwitchFlow(sitehost, num, *args)
        # This is the default switch flow template for everything else
        templateType, available = self.p_get_switch_template_state(sitename=sitename, hostname=hostname)
        self.t_recordAvailability("Switch", sitehost, available)
        # BGP session state comes from the SiteRM FE exporter, not from SNMP, so
        # it survives a switch that exports no interface statistics.
        bgppanels = self._t_createBgpPanel(sitehost, sitename, hostname)
        if self.t_skipMonitoring("Switch", sitehost):
            if bgppanels:
                row = self.t_addRow(*args, title=f"{num}. Switch BGP Summary: {sitehost}")
                out += self.addRowPanel(row, bgppanels, True)
            return out
        if not templateType:
            if self.debugmode:
                # No vpp evidence either way here, so fall back to the default.
                templateType = "default"
            else:
                self.t_recordWarning(f"Could not select a switch flow template for {sitehost}. The flow row is omitted.")
        row = self.t_addRow(*args, title=f"{num}. Switch Flow Summary: {sitehost}")
        if templateType:
            panels = dumpJson(self._t_loadTemplate(f"switchflow-{templateType}.json"), self.logger)
            panels = panels.replace("REPLACEME_DATASOURCE", str(self.t_dsourceuid))
            panels = panels.replace("REPLACEME_SITENAME", sitename)
            panels = panels.replace("REPLACEME_HOSTNAME", hostname)
            panels = panels.replace("REPLACEME_INTERFACE", escape(self.__t_intfFilter(interfaces, templateType)))
            panels = loadJson(panels, self.logger)
            # ESnet never reaches here, it returns above through
            # _t_createESnetSwitchFlow. Stardust does not export qos_status.
            panels += self._t_createQoSPanel(sitehost, sitename, hostname, interfaces)
            panels += bgppanels
            out += self.addRowPanel(row, panels, True)
        return out

    def t_createMermaid(self, *args, **kwargs):
        """Create Mermaid Template"""
        # Identify all peers
        self.so_mappeers(args[1])
        row = self.t_addRow(
            *args,
            title="End-to-End Flow Monitoring",
            collapsed=kwargs.get("collapsed", False),
        )
        panel = self._t_loadTemplate("mermaid.json")
        mermaid = self.m_getMermaidContent(*args)
        # Colour any switch that has not learned the far end of the path (#208).
        # Appended after the walk, because the MAC addresses it compares against
        # are only all known once every port has been visited.
        mermaid += self.t_macLearningStyles()
        panel["options"]["content"] = "\n".join(mermaid)
        # Need to add correct size for the panel
        totalHeight = 12 + len(self.m_groups["Hosts"]) + len(self.m_groups["Switches"])
        panel["gridPos"]["h"] = clamp(totalHeight, 14, 24)
        return self.addRowPanel(row, [panel])

    def t_addDebug(self, *args):
        """Add Debug Info to the Dashboard"""
        out = []
        row = self.t_addRow(*args, title="Debug Info (SENSE-O Output)")
        # Force row to be collapsed
        row["collapsed"] = True
        # Add Instance information
        textout = ""
        for line in dumpYaml(args[0], self.logger).split("\n"):
            # Identify key, val
            tmpval = line.split(":", 1)
            key = tmpval[0]
            val = tmpval[1] if len(tmpval) > 1 else ""
            key = key.replace(" ", "&nbsp;")
            val = val.replace(" ", "&nbsp;")
            textout += f"<b>{key}:</b>  {val}<br/>"
        textGraph = self.t_addText("Instance from SENSE-O", textout)
        # Add Manifest information
        textout = ""
        for line in dumpYaml(args[1], self.logger).split("\n"):
            tmpval = line.split(":", 1)
            key = tmpval[0]
            val = tmpval[1] if len(tmpval) > 1 else ""
            key = key.replace(" ", "&nbsp;")
            val = val.replace(" ", "&nbsp;")
            textout += f"<b>{key}:</b>  {val}<br/>"
        textGraph1 = self.t_addText("Manifest from SENSE-O", textout)
        out += self.addRowPanel(row, [textGraph, textGraph1])
        return out

    # Same shape as _t_createESnetL2Debug: a nested walk over vlans, peers and
    # mac addresses, one local per substitution the query template needs.
    def _t_addHostL2Debugging(self, sitehost, interfaces, refid):  # pylint: disable=too-many-locals
        """Add L2 Debugging for Host"""
        queries = []
        sitename = sitehost.split(":")[0]
        hostname = sitehost.split(":")[1]
        origin_query = self._t_loadTemplate("l2state-query.json")
        query = copy.deepcopy(origin_query)
        # Add state and check if it receives information from snmp monitoring
        #    count(arp_state{sitename = "NRM_CENIC"}) OR on() vector(0)
        query["datasource"]["uid"] = str(self.t_dsourceuid)
        query["expr"] = f'count(arp_state{{sitename = "{sitename}"}}) OR on() vector(0)'
        query["legendFormat"] = f"SNMP Data available for {sitename} {hostname}"
        query["refId"] = f"A{refid}"
        refid += 1
        queries.append(query)
        # If IPv6 - do node_network_address_info and check if IP is set
        for _intf, intfdata in interfaces.items():
            for items in [["IPv6", "?ipv6?"], ["IPv4", "?ipv4?"]]:
                if items[0] in intfdata and intfdata[items[0]] != items[1]:
                    query = copy.deepcopy(origin_query)
                    query["datasource"]["uid"] = str(self.t_dsourceuid)
                    query["expr"] = f'node_network_address_info{{instance=~"{hostname}.*",sitename="{sitename}", address=~"{intfdata[items[0]].split("/")[0]}"}}'
                    query["legendFormat"] = f"{items[0]} Address present on {sitename} {hostname}"
                    query["refId"] = f"A{refid}"
                    refid += 1
                    queries.append(query)
            if "Vlan" in intfdata and intfdata["Vlan"]:
                vlan = intfdata["Vlan"]
                for ssite, sdata in self.mac_addresses.items():
                    for mhost, macaddr in sdata.items():
                        if mhost != hostname and macaddr:
                            query = copy.deepcopy(origin_query)
                            query["datasource"]["uid"] = str(self.t_dsourceuid)
                            query["expr"] = f'sum(arp_state{{HWaddress=~"{macaddr}.*",Hostname="{hostname}",sitename="{sitename}",Device="vlan.{vlan}"}}) OR on() vector(0)'
                            query["legendFormat"] = f"MAC address of {ssite} {mhost} end visible in arptable under vlan.{vlan}"
                            query["refId"] = f"A{refid}"
                            refid += 1
                            queries.append(query)
        panel = self._t_loadTemplate("l2state.json")
        panel["id"] = self._getNextID()
        panel["title"] = f"L2 Debugging for Host: {sitehost}"
        panel["targets"] = queries
        panel["datasource"]["uid"] = str(self.t_dsourceuid)
        panel["gridPos"]["h"] = 4 + len(queries)
        return [panel]

    # Same shape as _t_addHostL2Debugging, against the switch mac table rather
    # than the host one.
    def _t_addSwitchL2Debugging(self, sitehost, interfaces, refid):  # pylint: disable=too-many-locals
        """Add L2 Debugging for Switch"""
        queries = []
        try:
            sitename = sitehost.split(":")[0]
            hostname = sitehost.split(":")[1]
        except IndexError as ex:
            self.logger.error(f"Got Exception: {ex}")
            self.logger.error(f"Sitehost: {sitehost}")
            self.logger.error(f"Interfaces: {interfaces}")
            self.logger.error("This happens for Sites/Switches not exposing correct Sitename/Port. Are you missing an override?")
            hostname = sitehost
            sitename = sitehost

        # Custom Site template based on sitename (for now only for ESnet, might need to expand to other sites in future)
        if sitename.lower() == "esnet":
            return self._t_createESnetL2Debug(sitehost, interfaces, refid)

        origin_query = self._t_loadTemplate("l2state-query.json")
        query = copy.deepcopy(origin_query)
        # Add state and check if it receives information from snmp monitoring
        query["datasource"]["uid"] = str(self.t_dsourceuid)
        query["expr"] = f'count(interface_statistics{{sitename="{sitename}", hostname="{hostname}"}}) OR on() vector(0)'
        query["legendFormat"] = f"SNMP Data available for {sitename} {hostname}"
        query["refId"] = f"A{refid}"
        refid += 1
        queries.append(query)
        # For each host mac address - do mac_table_info
        vlans = []
        for _intf, intfdata in interfaces.items():
            if "Vlan" in intfdata and intfdata["Vlan"] not in vlans:
                vlans.append(intfdata["Vlan"])
        for vlan in vlans:
            for ssite, sdata in self.mac_addresses.items():
                for mhost, macaddr in sdata.items():
                    if not macaddr:
                        continue
                    if sitehost == ssite:
                        continue
                    query = copy.deepcopy(origin_query)
                    query["datasource"]["uid"] = str(self.t_dsourceuid)
                    query["expr"] = f'sum(mac_table_info{{sitename="{sitename}",hostname="{hostname}", macaddress="{macaddr}", vlan="{vlan}"}}) OR on() vector(0)'
                    query["legendFormat"] = f"MAC address of {ssite} {mhost} visible in mac table ({vlan})"
                    query["refId"] = f"A{refid}"
                    refid += 1
                    queries.append(query)
        panel = self._t_loadTemplate("l2state.json")
        panel["id"] = self._getNextID()
        panel["title"] = f"L2 Debugging for Switch: {sitehost}"
        panel["targets"] = queries
        panel["datasource"]["uid"] = str(self.t_dsourceuid)
        panel["gridPos"]["h"] = 4 + len(queries)
        return [panel]

    def _t_macVlans(self, sitehost, name):
        """Vlans the manifest gave for one mac_addresses entry.

        A switch is recorded under its node with the port as the name, a host
        under its site with the hostname as the name, so the two groups have to
        be looked up differently."""
        vlans = []
        intfdata = self.m_groups["Switches"].get(sitehost, {}).get(name, {})
        # A host's interfaces also carry vlan.X keys mapping to {}, which is why
        # every value is checked rather than indexed.
        interfaces = {name: intfdata} if intfdata else self.m_groups["Hosts"].get(f"{sitehost}:{name}", {})
        for item in interfaces.values():
            vlan = item.get("Vlan") if isinstance(item, dict) else None
            if vlan and str(vlan) not in vlans:
                vlans.append(str(vlan))
        return vlans

    def _t_macSearchRows(self):
        """Every (endpoint, port or host, vlans, mac) the L2 queries search for.

        mac_addresses holds {} for an endpoint the manifest gave no address for,
        which is why the mac is normalised here rather than filtered out: the
        endpoints with no address are the reason a query a reader expects to see
        is missing."""
        rows = []
        for sitehost, entries in self.mac_addresses.items():
            for name, macaddr in entries.items():
                vlans = self._t_macVlans(sitehost, name)
                rows.append((sitehost, name, ", ".join(vlans), macaddr if isinstance(macaddr, str) else ""))
        return sorted(rows)

    def _t_addMacSummary(self):
        """List the MAC addresses the L2 queries search for, above those queries.

        Each L2 panel answers "is this MAC visible here" with a yes or a no and
        keeps the address itself in the legend text, so reading a no means
        opening a query to find out which address it was about. The addresses
        are gathered once here instead, in the order the panels use them."""
        rows = self._t_macSearchRows()
        if not rows:
            return []
        widths = [max(len(row[col]) for row in rows) for col in range(3)]
        lines = []
        for sitehost, name, vlans, macaddr in rows:
            cols = [sitehost.ljust(widths[0]), name.ljust(widths[1]), (vlans or "-").ljust(widths[2]), macaddr or "no MAC in manifest"]
            lines.append(html.escape("  ".join(cols).rstrip()))
        content = "<pre>" + "\n".join(lines) + "</pre>"
        if any(not row[3] for row in rows):
            content += "<br/>An endpoint with no MAC in the manifest is not searched for below."
        panel = self.t_addText("MAC addresses searched for below", content)
        # Sized to the content: the shared default would leave a fixed 8 rows
        # whether there are two addresses or twenty.
        panel["gridPos"] = {"x": 0, "y": 0, "w": 24, "h": clamp(2 + len(lines), 4, 20)}
        return [panel]

    def t_addL2Debugging(self, *args):
        """Add L2 Debugging to the Dashboard"""
        out = self._t_addMacSummary()
        row = self.t_addRow(*args, title="L2 Debugging:")
        # For each host if available:
        refID = 0
        for sitehost, interfaces in self.m_groups["Hosts"].items():
            if self.t_skipMonitoring("Host", sitehost):
                self.logger.debug(f"Skipping L2 Debugging for Host without data: {sitehost}")
                continue
            self.logger.debug(f"Adding L2 Debugging for Host: {sitehost}, {interfaces}")
            out += self._t_addHostL2Debugging(sitehost, interfaces, refID)
        # For each switch:
        for sitehost, interfaces in self.m_groups["Switches"].items():
            if self.t_skipMonitoring("Switch", sitehost):
                self.logger.debug(f"Skipping L2 Debugging for Switch without data: {sitehost}")
                continue
            self.logger.debug(f"Adding L2 Debugging for Switch: {sitehost}, {interfaces}")
            out += self._t_addSwitchL2Debugging(sitehost, interfaces, refID)
        return self.addRowPanel(row, out, True)

    def __createDiagrams(self, *args, **_kwargs):
        """Create the top of dashboard diagrams, in the order they are shown.

        Mermaid runs first and is not optional: findorder() consumes
        manifest["Ports"] as it walks, so there is exactly one walk available
        and it is the one that fills orderlist and m_groups. The interactive
        topology then draws the same path from that model rather than taking a
        second walk, so the two panels can never disagree about the topology.

        Which of them appear is topdiagrams: Mermaid, Topology or Both.
        """
        self.logger.info("Creating diagrams")
        # Generate Mermaid (Send copy of args, as t_createMermaid will modify it by del items)
        orig_args = copy.deepcopy(args)
        out = [self.t_createMermaid(*orig_args, **{"collapsed": False})]
        if str(self.config.get("topdiagrams", "Both")).lower() == "topology":
            # Topology only: the Mermaid walk still had to happen, its panel is
            # just not shown.
            out[0] = []
        out.append(self.t_createTopology(*args, **{"collapsed": False}))
        return out

    def t_addAllMacs(self, *args, **_kwargs):
        """Add AllMacs to the Dashboard"""
        out = []
        mappings = {}
        for sitehost in self.mac_addresses.keys():
            if len(sitehost.split(":")) == 2:
                sitename = sitehost.split(":")[0]
                hostname = sitehost.split(":")[1]
                mappings.setdefault(sitename, [])
                if hostname not in mappings[sitename]:
                    mappings[sitename].append(hostname)
                continue
        for sitename, hostnames in mappings.items():
            # Custom Site template based on sitename (for now only for ESnet, might need to expand to other sites in future)
            if sitename.lower() == "esnet":
                out += self._t_createESnetAllMacDebug(sitename, hostnames, *args)
                continue
            for hostname in hostnames:
                row = self.t_addRow(*args, title=f"All MAC Addresses ({sitename}, {hostname})")
                # Add AllMacs panel
                panel = dumpJson(self._t_loadTemplate("allmacs.json"), self.logger)
                panel = panel.replace("REPLACEME_DATASOURCE", str(self.t_dsourceuid))
                panel = panel.replace("REPLACEME_SITENAME", sitename)
                panel = panel.replace("REPLACEME_HOSTNAME", hostname)
                panel = loadJson(panel, self.logger)
                out += self.addRowPanel(row, [panel])
        for sitename, sdata in self.mac_addresses.items():
            # if sitename split len is 0, then it is a host;
            if len(sitename.split(":")) == 1:
                for hostname in sdata.keys():
                    # We add host panels now
                    row = self.t_addRow(*args, title=f"All MAC Addresses ({sitename}, {hostname})")
                    # Add AllMacs panel
                    panel = dumpJson(self._t_loadTemplate("allmacshost.json"), self.logger)
                    panel = panel.replace("REPLACEME_DATASOURCE", str(self.t_dsourceuid))
                    panel = panel.replace("REPLACEME_SITENAME", sitename)
                    panel = panel.replace("REPLACEME_HOSTNAME", hostname)
                    panel = loadJson(panel, self.logger)
                    out += self.addRowPanel(row, [panel])
        return out

    def t_createTemplate(self, *args, **kwargs):
        """Create Grafana Template"""
        self._clean()
        self._t_setDataSourceUid(*args)
        # Must be resolved before any panel is built, as it decides whether the
        # availability checks are allowed to hide anything.
        self.debugmode = self.getTaskEnabled(kwargs.get("taskinfo"), "debugmode")
        self.generated = self.t_createDashboard(*args, **kwargs)
        # Every diagram group goes at the top, in the order __createDiagrams
        # returned them. This used to place the first group only and hold the
        # second back for debug mode, from when the second group was a debug
        # aid; the second group is now the interactive topology panel, which belongs beside
        # the Mermaid one on every dashboard.
        for group in self.__createDiagrams(*args, **kwargs):
            self.generated["panels"] += group

        # Add Links on top of the page
        self.generated["links"] = self.t_addLinks(*args, **kwargs)
        added = []
        counter = 1
        for item in self.orderlist:
            if item["Type"] == "Host":
                # Check if this host name hasn't been processed already
                if item["Name"] not in added:
                    self.generated["panels"] += self.t_createHostFlow(item, counter, *args)
                    added.append(item["Name"])
                    counter += 1
            elif item["Type"] == "Switch":
                # Check if this switch node hasn't been processed already
                if item["Node"] not in added:
                    self.generated["panels"] += self.t_createSwitchFlow(item, counter, *args)
                    added.append(item["Node"])
                    counter += 1
            else:
                self.logger.error(f"Unknown Type: {item['Type']}. Skipping... {item}")
        # Add L2 Debugging
        self.generated["panels"] += self.t_addL2Debugging(*args)
        # Add the output of whatever SiteRM actions this task asked for
        self.generated["panels"] += self.t_addActionResults(*args, **kwargs)
        # And what the sites say about their own health
        self.generated["panels"] += self.t_addSitermWarnings(*args, **kwargs)
        if self.debugmode:
            # Add Debug Info (manifest, instance)
            self.generated["panels"] += self.t_addDebug(*args)
        # Add AllMacs panels if allmacs true (In case debug is True, we still want to add AllMacs)
        if self.getTaskEnabled(kwargs.get("taskinfo"), "allmacs"):
            self.generated["panels"] += self.t_addAllMacs(*args, **kwargs)
        self.generated["panels"] += self.t_addDataWarnings(*args)
        return {"dashboard": self.generated}, {
            "uid": self.generated["uid"],
            "annotation_panels": self.annotationids,
        }
