"""Bounded reads of Linux route-netlink inventories."""
import ipaddress
import socket
import struct
import time


HEADER = struct.Struct('=IHHII')
ATTR = struct.Struct('=HH')
ADDR = struct.Struct('=BBBBI')
ADDR_SIZE = {socket.AF_INET: 4, socket.AF_INET6: 16}
MAX_DUMP = 512 * 1024


def dump(request, response, payload):
    # One private socket per dump. No subscriptions, route changes or probes.
    deadline = time.monotonic() + .6
    total = 0
    with socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, socket.NETLINK_ROUTE) as sock:
        sock.bind((0, 0))
        sock.settimeout(.6)
        sock.send(HEADER.pack(HEADER.size + len(payload), request, 0x301, 1, 0) + payload)
        while (left := deadline - time.monotonic()) > 0:
            sock.settimeout(left)
            data, _, flags, sender = sock.recvmsg(65536)
            total += len(data)
            if not data or sender[0] or flags & socket.MSG_TRUNC or total > MAX_DUMP:
                raise ValueError('invalid_route_inventory')
            offset = 0
            while offset + HEADER.size <= len(data):
                length, kind, msg_flags, seq, _ = HEADER.unpack_from(data, offset)
                if length < HEADER.size or offset + length > len(data) or seq != 1 or msg_flags & 0x10:
                    raise ValueError('invalid_route_inventory')
                message = data[offset + HEADER.size:offset + length]
                if kind == 3:  # NLMSG_DONE
                    if message and (len(message) < 4 or struct.unpack_from('=i', message)[0]):
                        raise OSError('route_inventory_failed')
                    return
                if kind in (2, 4):  # NLMSG_ERROR / NLMSG_OVERRUN
                    raise OSError('route_inventory_failed')
                if kind == response:
                    yield message
                offset += (length + 3) & ~3
    raise TimeoutError('route_inventory_timeout')


def attributes(data):
    values = {}
    offset = 0
    while offset + ATTR.size <= len(data):
        size, tag = ATTR.unpack_from(data, offset)
        if size < ATTR.size or offset + size > len(data):
            raise ValueError('invalid_route_attribute')
        values[tag & 0x3fff] = data[offset + ATTR.size:offset + size]
        offset += (size + 3) & ~3
    return values


def address(family, raw):
    if family in ADDR_SIZE and len(raw) == ADDR_SIZE[family]:
        return ipaddress.ip_address(raw)
    return None


def local_address_rows():
    for message in dump(22, 20, bytes(ADDR.size)):  # RTM_GETADDR, RTM_NEWADDR
        if len(message) < ADDR.size:
            raise ValueError('invalid_address_inventory')
        family, prefix, _, _, index = ADDR.unpack_from(message)
        values = attributes(message[ADDR.size:])
        ip = address(family, values.get(2, values.get(1, b'')))  # IFA_LOCAL, IFA_ADDRESS
        if ip is not None:
            yield index, ip, prefix
