"""Bounded passive DNS decoding. No forwarding, DNS queries, or raw packet storage."""
from collections import Counter, OrderedDict
import ipaddress
import struct
import threading
import uuid

MAX_PENDING = 2048
MAX_STREAMS = 128  # Directional streams, each at most one 65535-byte DNS frame.
MAX_FRAME = 65537
WAIT_SECONDS = 10
EXPIRY_INTERVAL = .2
TYPES = {1: 'A', 2: 'NS', 5: 'CNAME', 6: 'SOA', 12: 'PTR', 15: 'MX',
         16: 'TXT', 28: 'AAAA', 33: 'SRV', 64: 'SVCB', 65: 'HTTPS', 255: 'ANY'}
RCODES = {0: 'NOERROR', 1: 'FORMERR', 2: 'SERVFAIL', 3: 'NXDOMAIN',
          4: 'NOTIMP', 5: 'REFUSED', 16: 'BADVERS'}


def name_at(data, offset):
    labels, seen, end, length = [], set(), None, 1
    for _ in range(128):
        if offset >= len(data) or offset in seen:
            raise ValueError('invalid_dns_name')
        seen.add(offset)
        size = data[offset]
        offset += 1
        if size & 0xc0 == 0xc0:
            if offset >= len(data):
                raise ValueError('invalid_dns_pointer')
            if end is None:
                end = offset + 1
            offset = ((size & 0x3f) << 8) | data[offset]
            continue
        if size & 0xc0 or size > 63 or offset + size > len(data):
            raise ValueError('invalid_dns_label')
        if not size:
            return '.'.join(labels) + '.', end or offset
        length += size + 1
        if length > 255:
            raise ValueError('long_dns_name')
        # Escaping preserves label boundaries and avoids decoding arbitrary bytes.
        labels.append(''.join(chr(b).lower() if 33 <= b <= 126 and b not in (46, 92)
                              else '\\%03d' % b for b in data[offset:offset + size]))
        offset += size
    raise ValueError('dns_pointer_limit')


def dns_message(data, *, probe=False):
    if len(data) < 12:
        raise ValueError('short_dns')
    ident, flags, qd, an, ns, ar = struct.unpack_from('!6H', data)
    if qd != 1 or flags & 0x7800:  # QUERY opcode only; no fabricated multi-question rows.
        raise ValueError('unsupported_dns_question')
    name, offset = name_at(data, 12)
    if offset + 4 > len(data):
        raise ValueError('short_dns_question')
    qtype, qclass = struct.unpack_from('!HH', data, offset)
    offset += 4
    response = bool(flags & 0x8000)
    result = {'dns_id': ident, 'domain': name, 'qtype': qtype, 'qclass': qclass,
              'response': response, 'rcode': flags & 15 if response else None,
              'truncated': bool(flags & 0x200), 'answer_count': an if response else None,
              'addresses': [], 'addresses_complete': True}
    if not response:
        return result
    # Parse complete sections to recognize extended RCODE. Large/TC responses
    # retain the observed header but never claim a complete address list.
    if an + ns + ar > 256 or result['truncated']:
        result['addresses_complete'] = False
        return result
    if probe:
        result['authority_count'] = ns
    try:
        for index in range(an + ns + ar):
            owner, offset = name_at(data, offset)
            if offset + 10 > len(data):
                raise ValueError('short_rr')
            kind, cls, ttl, size = struct.unpack_from('!HHIH', data, offset)
            offset += 10
            if offset + size > len(data):
                raise ValueError('short_rdata')
            if index < an and cls == 1 and (kind, size) in {(1, 4), (28, 16)}:
                if probe and owner == name and kind == qtype:
                    result['answer_ttl'] = ttl
                address = str(ipaddress.ip_address(data[offset:offset + size]))
                if address not in result['addresses']:
                    if len(result['addresses']) < 4:
                        result['addresses'].append(address)
                    else:
                        result['addresses_complete'] = False
            if probe and an <= index < an + ns and kind == 6 and cls == 1 and owner == name:
                _, pos = name_at(data, offset)  # MNAME
                _, pos = name_at(data, pos)     # RNAME
                if pos + 20 != offset + size:
                    raise ValueError('invalid_soa')
                result['soa_ttl'] = ttl
                result['soa_minimum'] = struct.unpack_from('!I', data, pos + 16)[0]
            if index >= an + ns and kind == 41:
                result['rcode'] |= (ttl >> 24) << 4
            elif probe and index >= an + ns:
                raise ValueError('unexpected_additional_record')
            offset += size
        if probe and offset != len(data):
            raise ValueError('trailing_dns_data')
    except ValueError:
        result['addresses'] = []
        result['addresses_complete'] = False
    return result


def ip_packet(data):
    if not data:
        raise ValueError('short_ip')
    version = data[0] >> 4
    if version == 4:
        if len(data) < 20:
            raise ValueError('short_ipv4')
        offset = (data[0] & 15) * 4
        size = struct.unpack_from('!H', data, 2)[0]
        if offset < 20 or size < offset or size > len(data):
            raise ValueError('short_ipv4')
        if struct.unpack_from('!H', data, 6)[0] & 0x3fff:
            raise ValueError('fragmented_ip')
        protocol, source, target = data[9], data[12:16], data[16:20]
    elif version == 6:
        if len(data) < 40:
            raise ValueError('short_ipv6')
        offset, size = 40, 40 + struct.unpack_from('!H', data, 4)[0]
        if size > len(data):
            raise ValueError('short_ipv6')
        protocol, source, target = data[6], data[8:24], data[24:40]
        if protocol not in (6, 17):
            raise ValueError('ipv6_extension_or_protocol')
    else:
        raise ValueError('unsupported_ip')
    payload = data[offset:size]
    if protocol not in (6, 17) or len(payload) < (20 if protocol == 6 else 8):
        raise ValueError('short_transport')
    sport, dport = struct.unpack_from('!HH', payload)
    result = {'source': ipaddress.ip_address(source), 'target': ipaddress.ip_address(target),
              'sport': sport, 'dport': dport, 'transport': 'tcp' if protocol == 6 else 'udp'}
    if protocol == 17:
        length = struct.unpack_from('!H', payload, 4)[0]
        if length < 8 or length > len(payload):
            raise ValueError('short_udp')
        result['payload'] = payload[8:length]
    else:
        start = (payload[12] >> 4) * 4
        if start < 20 or start > len(payload):
            raise ValueError('short_tcp')
        result.update(seq=struct.unpack_from('!I', payload, 4)[0], flags=payload[13], payload=payload[start:])
    return result


class Correlator:
    def __init__(self, endpoints, emit, counters=None, session=None, local_addresses=None, *, counter_lock=None):
        self.endpoints = {}
        for item in endpoints:
            key = item['transport'], item['port']
            self.endpoints.setdefault(key, []).append((ipaddress.ip_address(item['address']), item))
        self.emit = emit
        self.counters = counters if counters is not None else Counter()
        self.counter_lock = counter_lock if counter_lock is not None else threading.Lock()
        self.session = session or uuid.uuid4().hex
        self.pending, self.streams = OrderedDict(), OrderedDict()
        self.serial = 0
        self.local_addresses = (None if local_addresses is None
                                else {ipaddress.ip_address(address) for address in local_addresses})
        self.next_expiry = -float('inf')

    def _count(self, key, amount=1):
        with self.counter_lock:
            self.counters[key] += amount

    def reset(self):
        self._count('discarded_pending', len(self.pending))
        self.pending.clear()
        self.streams.clear()
        self.next_expiry = -float('inf')

    def endpoint(self, packet, reply):
        address, port = (packet['source'], packet['sport']) if reply else (packet['target'], packet['dport'])
        candidates = self.endpoints.get((packet['transport'], port), ())
        if not candidates or (self.local_addresses is not None
                              and address not in self.local_addresses and not address.is_loopback):
            return None
        for configured, item in candidates:
            # IPv6 wildcard sockets can also own IPv4 service traffic.
            if configured == address or configured.is_unspecified and (configured.version == address.version or configured.version == 6):
                return item
        return None

    def feed(self, data, wall, mono):
        try:
            packet = ip_packet(data)
            endpoints = self.endpoint(packet, False), self.endpoint(packet, True)
            if endpoints == (None, None):
                return
            if packet['transport'] == 'udp':
                self.message(packet, endpoints, packet['payload'], wall, mono)
            else:
                self.tcp(packet, endpoints, wall, mono)
        except (ValueError, struct.error):
            self._count('unparsed_packets')

    def tcp(self, packet, endpoints, wall, mono):
        key = tuple(packet[k] for k in ('source', 'target', 'sport', 'dport'))
        reverse = (key[1], key[0], key[3], key[2])
        flags, seq, payload = packet['flags'], packet['seq'], packet['payload']
        if flags & 2:
            if not flags & 16:
                self.streams.pop(reverse, None)
            self.streams[key] = {'next': (seq + 1) & 0xffffffff, 'data': bytearray(),
                                 'wall': wall, 'mono': mono, 'seen': mono}
            self.streams.move_to_end(key)
            while len(self.streams) > MAX_STREAMS:
                self.streams.popitem(last=False)
                self._count('stream_evictions')
            seq = (seq + 1) & 0xffffffff
        stream = self.streams.get(key)
        if stream is not None:
            stream['seen'] = mono
            self.streams.move_to_end(key)
        if payload and stream is None:
            self._count('tcp_untracked_packets')
        if payload and stream is not None:
            delta = (seq - stream['next'] + (1 << 31)) % (1 << 32) - (1 << 31)
            if delta > 0:
                self.streams.pop(key, None)
                self._count('tcp_gaps')
                return  # Wait for a new handshake; never guess DNS frame alignment.
            if delta < 0:
                payload = payload[min(-delta, len(payload)):]
                self._count('tcp_retransmitted_packets')
            if payload:
                if not stream['data']:
                    stream['wall'], stream['mono'] = wall, mono
                stream['next'] = (stream['next'] + len(payload)) & 0xffffffff
                stream['data'].extend(payload)
                if len(stream['data']) > MAX_FRAME:
                    self.streams.pop(key, None)
                    self._count('stream_evictions')
                    return
                while len(stream['data']) >= 2:
                    length = struct.unpack_from('!H', stream['data'])[0]
                    if length < 12:
                        self.streams.pop(key, None)
                        self._count('unparsed_packets')
                        return
                    if len(stream['data']) < length + 2:
                        break
                    message = bytes(stream['data'][2:length + 2])
                    del stream['data'][:length + 2]
                    self.message(packet, endpoints, message, stream['wall'], stream['mono'])
                    stream['wall'], stream['mono'] = wall, mono
        if flags & 5:
            self.streams.pop(key, None)
            if flags & 4:
                self.streams.pop(reverse, None)

    def message(self, packet, endpoints, data, wall, mono):
        message = dns_message(data)
        reply = message['response']
        endpoint = endpoints[reply]
        if endpoint is None:
            return
        client = (packet['target'], packet['dport']) if reply else (packet['source'], packet['sport'])
        server = (packet['source'], packet['sport']) if reply else (packet['target'], packet['dport'])
        key = (packet['transport'], client, server, message['dns_id'], message['domain'], message['qtype'], message['qclass'])
        if not reply:
            if key in self.pending:
                self.pending[key]['same_key_packets'] += 1
                self._count('same_key_queries')
                return
            self.serial += 1
            self.pending[key] = {'id': f'{self.session}:{self.serial}', 'observed_at': wall,
                '_mono': mono, 'source_ip': str(client[0]), 'source_port': client[1],
                'entry_address': str(server[0]), 'entry_port': server[1], 'component': endpoint['component'],
                'transport': packet['transport'], 'domain': message['domain'], 'qtype': message['qtype'],
                'record_type': TYPES.get(message['qtype'], str(message['qtype'])), 'qclass': message['qclass'],
                'same_key_packets': 1, 'rcode': None, 'rcode_value': None, 'answer_count': None,
                'addresses': [], 'addresses_complete': False, 'truncated': None,
                'elapsed_ms': None, 'response_at': None, 'outcome': 'no_response_observed',
                'timing_scope': 'passive_entry_packet_interval', 'branch': None, 'cache_hit': None}
            self._count('queries_observed')
            while len(self.pending) > MAX_PENDING:
                self.pending.popitem(last=False)
                self._count('pending_evictions')
        else:
            event = self.pending.pop(key, None)
            if event is None:
                self._count('unmatched_responses')
                return
            elapsed = (wall - event['observed_at']) * 1000
            if not 0 <= elapsed <= WAIT_SECONDS * 1000:
                self._count('invalid_timing')
                return
            event.update(response_at=wall, elapsed_ms=round(elapsed, 3), outcome='response_observed',
                         rcode=RCODES.get(message['rcode'], str(message['rcode'])), rcode_value=message['rcode'],
                         answer_count=message['answer_count'], addresses=message['addresses'],
                         addresses_complete=message['addresses_complete'], truncated=message['truncated'])
            self.publish(event)

    def publish(self, event):
        event.pop('_mono', None)
        self.emit(event)

    def expire(self, mono):
        if mono < self.next_expiry:
            return
        self.next_expiry = mono + EXPIRY_INTERVAL
        while self.pending:
            key, event = next(iter(self.pending.items()))
            if mono - event['_mono'] < WAIT_SECONDS:
                break
            del self.pending[key]
            self.publish(event)
            self._count('no_response_observed')
        while self.streams:
            key, stream = next(iter(self.streams.items()))
            if mono - stream['seen'] <= WAIT_SECONDS:
                break
            del self.streams[key]
            self._count('tcp_idle_expirations')
