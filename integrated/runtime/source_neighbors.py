"""Current, scoped local-MAC evidence for recently observed DNS sources."""
from collections import defaultdict
from dataclasses import dataclass
import ipaddress
import os
import socket
import struct
import time

from runtime import rtnetlink
from runtime.source_devices import LINK_NAME


LINK = struct.Struct('=BBHiII')
ROUTE = struct.Struct('=BBBBBBBBI')
NEXTHOP = struct.Struct('=HBBi')
VIA_FAMILY = struct.Struct('=H')
NEIGHBOR = struct.Struct('=BBHiHBB')
NEIGHBOR_CACHE = struct.Struct('=IIII')
RTA_DST, RTA_OIF, RTA_GATEWAY, RTA_MULTIPATH, RTA_TABLE = 1, 4, 5, 9, 15
RTA_VIA, RTA_NEWDST, RTA_ENCAP_TYPE, RTA_ENCAP, RTA_NH_ID = 18, 19, 21, 22, 30
INDIRECT_ROUTE = {RTA_GATEWAY, RTA_MULTIPATH, RTA_VIA, RTA_NEWDST, RTA_ENCAP_TYPE, RTA_ENCAP, RTA_NH_ID}
REACHABLE, PERMANENT = 0x02, 0x80
NUD_NAMES = {REACHABLE: 'reachable', 0x04: 'stale', 0x08: 'delay', 0x10: 'probe', PERMANENT: 'permanent'}
CONFIRMED_MAX_AGE = 60
QUERY_MAX_AGE = 120


def supported():
    return os.environ.get('LOVESTDNS_SYSTEMD') == '1' and hasattr(socket, 'AF_NETLINK')


def usable_mac(value):
    return len(value) == 6 and any(value) and not value[0] & 1


@dataclass(frozen=True)
class LanLink:
    index: int
    name: str
    mac: bytes

    @property
    def scope(self):
        return f'{self.name}@{self.mac.hex()}'


def lan_links():
    for message in rtnetlink.dump(18, 16, bytes(LINK.size)):  # RTM_GETLINK, RTM_NEWLINK
        if len(message) < LINK.size:
            raise ValueError('invalid_link_inventory')
        _, _, hardware, index, flags, _ = LINK.unpack_from(message)
        values = rtnetlink.attributes(message[LINK.size:])
        name = values.get(3, b'').partition(b'\0')[0].decode('ascii', errors='replace')
        mac = values.get(1, b'')
        if hardware != 1 or not flags & 1 or flags & (8 | 16) or not LINK_NAME.fullmatch(name) or not usable_mac(mac):
            continue
        kind = rtnetlink.attributes(values.get(18, b'')).get(1, b'').partition(b'\0')[0]
        if kind in {b'veth', b'tun', b'wireguard', b'vxlan', b'geneve'} or name.startswith(('docker', 'br-', 'virbr', 'podman', 'cni')):
            continue
        yield LanLink(index, name, mac)


def interface_networks():
    links = {link.index: link.name for link in lan_links()}
    networks = {name: set() for name in links.values()}
    if links:
        for index, ip, prefix in rtnetlink.local_address_rows():
            if index in links and usable_ip(ip):
                networks[links[index]].add(str(ipaddress.ip_network((ip, prefix), strict=False)))
    return {name: sorted(networks[name]) for name in sorted(networks)}


@dataclass(frozen=True)
class Route:
    network: ipaddress.IPv4Network | ipaddress.IPv6Network
    index: int
    on_link: bool


def _gateway(family, values):
    if RTA_VIA in values:
        via = values[RTA_VIA]
        if len(via) < VIA_FAMILY.size or RTA_GATEWAY in values:
            raise ValueError('invalid_route_gateway')
        family = VIA_FAMILY.unpack_from(via)[0]
        raw = via[VIA_FAMILY.size:]
    elif RTA_GATEWAY in values:
        raw = values[RTA_GATEWAY]
    else:
        return None
    gateway = rtnetlink.address(family, raw)
    if gateway is None:
        raise ValueError('invalid_route_gateway')
    return gateway


def _multipath_gateways(family, data):
    offset = 0
    while offset + NEXTHOP.size <= len(data):
        length, _, _, index = NEXTHOP.unpack_from(data, offset)
        if length < NEXTHOP.size or offset + length > len(data):
            raise ValueError('invalid_route_nexthop')
        gateway = _gateway(family, rtnetlink.attributes(data[offset + NEXTHOP.size:offset + length]))
        if gateway is not None:
            yield index, gateway
        offset += (length + 3) & ~3
    if offset != len(data):
        raise ValueError('invalid_route_nexthop')


def route_inventory():
    routes, gateways = [], set()
    for message in rtnetlink.dump(26, 24, bytes(ROUTE.size)):  # RTM_GETROUTE, RTM_NEWROUTE
        if len(message) < ROUTE.size:
            raise ValueError('invalid_route_inventory')
        family, length, _, _, table, _, scope, kind, _ = ROUTE.unpack_from(message)
        if family not in rtnetlink.ADDR_SIZE:
            continue
        values = rtnetlink.attributes(message[ROUTE.size:])
        if RTA_TABLE in values:
            if len(values[RTA_TABLE]) != 4:
                raise ValueError('invalid_route_table')
            table = struct.unpack('=I', values[RTA_TABLE])[0]
        index_bytes = values.get(RTA_OIF, bytes(4))
        if len(index_bytes) != 4:
            raise ValueError('invalid_route_interface')
        index = struct.unpack('=I', index_bytes)[0]
        gateway = _gateway(family, values)
        if gateway is not None:
            gateways.add((index, gateway))
        if RTA_MULTIPATH in values:
            gateways.update(_multipath_gateways(family, values[RTA_MULTIPATH]))
        elif RTA_NH_ID in values and gateway is None:
            # This dump did not expand the nexthop object. Its gateways cannot be excluded.
            raise ValueError('unresolved_route_nexthop')
        if table != 254 or not length:  # main table, specific routes
            continue
        prefix = rtnetlink.address(family, values.get(RTA_DST, b''))
        if prefix is not None:
            # IPv6 RTM_NEWROUTE may report universe scope for an on-link route.
            direct = index > 0 and kind == 1 and INDIRECT_ROUTE.isdisjoint(values) and (
                family == socket.AF_INET6 or scope == 253)
            routes.append(Route(ipaddress.ip_network((prefix, length), strict=False), index, direct))
    return routes, gateways


@dataclass(frozen=True)
class Neighbor:
    index: int
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address
    mac: bytes
    state: int
    router_or_proxy: bool
    confirmed_age: float | None
    updated_at: float | None


def neighbors():
    hz = os.sysconf('SC_CLK_TCK')
    for message in rtnetlink.dump(30, 28, bytes(NEIGHBOR.size)):  # RTM_GETNEIGH, RTM_NEWNEIGH
        if len(message) < NEIGHBOR.size:
            raise ValueError('invalid_neighbor_inventory')
        family, _, _, index, state, flags, _ = NEIGHBOR.unpack_from(message)
        values = rtnetlink.attributes(message[NEIGHBOR.size:])
        ip = rtnetlink.address(family, values.get(1, b''))
        mac = values.get(2, b'')
        if ip is None or not usable_mac(mac):
            continue
        cache = values.get(3, b'')  # NDA_CACHEINFO reports elapsed ticks in USER_HZ units.
        age, updated_at = None, None
        if len(cache) >= NEIGHBOR_CACHE.size:
            confirmed, _, updated, _ = NEIGHBOR_CACHE.unpack_from(cache)
            age = confirmed / hz
            # Userspace reads this after the kernel snapshot. The resulting time is
            # a conservative upper bound for the last update of this neighbor.
            updated_at = time.time() - updated / hz
        yield Neighbor(index, ip, mac, state, bool(flags & (0x08 | 0x80)), age, updated_at)


def usable_ip(ip):
    # Both record collectors currently persist a bare IP. A link-local
    # source has no usable identity here without an observed ingress scope.
    return not (ip.is_loopback or ip.is_unspecified or ip.is_multicast or ip.is_link_local)


def _on_link(row, routes):
    matches = [route for route in routes
               if route.network.version == row.ip.version and row.ip in route.network]
    longest = max((route.network.prefixlen for route in matches), default=-1)
    return longest > 0 and all(route.on_link and route.index == row.index for route in matches
                                if route.network.prefixlen == longest)


class Inventory:
    def __init__(self, links, address_rows, routes, gateways, rows):
        self.links = links
        self.routes = routes
        self.locals = {ip for _, ip, _ in address_rows}
        self.networks = defaultdict(set)
        for index, ip, prefix in address_rows:
            self.networks[index].add(ipaddress.ip_network((ip, prefix), strict=False))
        self.entries = defaultdict(list)
        self.shared = set()
        active_v4 = defaultdict(set)
        for row in rows:
            self.entries[str(row.ip)].append(row)
            if row.index not in links:
                continue
            key = (row.index, row.mac)
            if (row.router_or_proxy or row.mac == links[row.index].mac or (row.index, row.ip) in gateways
                    or (0, row.ip) in gateways):
                self.shared.add(key)
            if row.ip.version == 4 and row.state in {REACHABLE, PERMANENT}:
                active_v4[key].add(row.ip)
        self.shared.update(key for key, addresses in active_v4.items() if len(addresses) > 1)
        self.sampled = time.monotonic()

    def late_hint(self, ip, last_query):
        # Only for display after lookup rejected an otherwise eligible neighbor.
        # Never let this weaker ordering authorize confirm_mac or accept_mac.
        status, evidence = self.lookup(ip, last_query, hint_only=True)
        if status == 'late' and evidence:
            return {'scope': evidence['scope'], 'mac': evidence['mac'], 'at': last_query}

    def lookup(self, ip, last_query, *, hint_only=False):
        rows = self.entries.get(ip, ())
        if not any(row.index in self.links for row in rows):
            return 'no_evidence', None
        if len(rows) != 1:
            return 'ambiguous_interface', None
        row = rows[0]
        if not usable_ip(row.ip) or row.ip in self.locals:
            return 'no_evidence', None
        # The recorder has no ingress interface. Overlapping local prefixes are
        # ambiguous even if the route to that IP prefers the selected link.
        attached = {index for index, networks in self.networks.items() if any(row.ip in net for net in networks)}
        if len(attached) > 1:
            return 'ambiguous_interface', None
        if (row.index, row.mac) in self.shared:
            return 'shared_or_gateway', None
        if attached != {row.index} or row.state not in NUD_NAMES or not _on_link(row, self.routes):
            return 'no_evidence', None
        if row.updated_at is None:
            return 'no_evidence', None
        late = last_query <= row.updated_at
        if late and (not hint_only or row.updated_at - last_query > 10):
            return 'query_before_neighbor', None
        link = self.links[row.index]
        age = row.confirmed_age
        if age is not None:
            age = round(age + max(0, time.monotonic() - self.sampled), 1)
        fresh = row.state == REACHABLE and age is not None and age <= CONFIRMED_MAX_AGE
        if late and not fresh:
            return 'no_evidence', None
        return ('late' if late else 'observed'), {'scope': link.scope, 'interface': link.name, 'mac': row.mac.hex(':'),
                            'state': NUD_NAMES[row.state], 'confirmed_age': age, 'local_admin': bool(row.mac[0] & 2),
                            'confirmable': fresh and not late}


def sample(interfaces):
    links = {link.index: link for link in lan_links() if link.name in interfaces}
    if not links:
        return Inventory({}, (), (), (), ())
    routes, gateways = route_inventory()
    return Inventory(links, list(rtnetlink.local_address_rows()), routes, gateways, neighbors())
