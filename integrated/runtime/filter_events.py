"""Receive whole MosDNS transactions over the private recorder socket."""
import ipaddress
import json
import math
import os
from pathlib import Path
import re
from select import select
import socket
import threading
import time

from runtime.dns_filter import ID, REVISION, core_call
from runtime.query_wire import RCODES, TYPES

MAX_EVENT_BYTES = 4096
READ_TIMEOUT = 1.0
POLL_INTERVAL = .2
LOCAL_ROUTES = ("local_hosts", "local_policy")
CACHE_ROUTES = ("mosdns_cache", "mosdns_stale")
FORWARD_ROUTES = ("unbound_raw", "unbound_forward", "dnscrypt", "dnscrypt_socks", "other_upstream",
                  "cn_fallback", "custom_forward", "forward_failed")
TRIGGERS = ('overseas_fallback', 'global_mark', 'force_forward_list', 'auto_forward', 'force_dnscrypt_list', 'force_recurse_list',
            'cn_local', 'cn_fallback', 'non_a_aaaa', 'custom_mod')
ROUTE_GROUPS = {'cn': ('unbound_raw', 'cn_fallback'), 'cache': CACHE_ROUTES,
                'dnscrypt_group': ('unbound_forward', 'dnscrypt', 'dnscrypt_socks'),
                'overseas': ('custom_forward', 'unbound_forward', 'dnscrypt', 'dnscrypt_socks', 'other_upstream'),
                'direct': (*LOCAL_ROUTES, *CACHE_ROUTES),
                'other': ('other_upstream', 'forward_failed')}
ROUTE_FILTERS = (*LOCAL_ROUTES, *CACHE_ROUTES, *FORWARD_ROUTES, *ROUTE_GROUPS, 'unknown', 'attention')


FAILURE_REASONS = ('timeout', 'transport', 'rejected', 'cancelled', 'mixed')
FAILURE_CHANNELS = (*FORWARD_ROUTES[:-1], 'multiple', 'unknown')
RESPONSE_ORIGINS = ('upstream', 'policy', 'cache', 'failure_synthesized')
CHECK_RESULTS = ('private', 'forward', 'negative', 'timeout', 'failed')
CN_AAAA_SHADOWS = ('hit', 'miss')
DIAGNOSTIC_KEYS = {'auto_check_ms', 'prefer_ipv4_ms', 'check_timeout', 'check_result',
                   'response_origin', 'cn_negative_votes', 'raw_wait_ms', 'cn_aaaa_shadow'}


def resolution(value):
    """Only accept fixed local route labels and bounded exchange durations."""
    if not isinstance(value, dict):
        raise ValueError("invalid_resolution")
    if DIAGNOSTIC_KEYS.intersection(value):
        value = value.copy()
        extras = {}
        for key in ('auto_check_ms', 'prefer_ipv4_ms', 'raw_wait_ms'):
            if key in value:
                ms = value.pop(key)
                if type(ms) not in (int, float) or not 0 <= ms <= 30000:
                    raise ValueError("invalid_resolution")
                extras[key] = round(ms, 3)
        if 'check_timeout' in value:
            if value.pop('check_timeout') is not True or 'auto_check_ms' not in extras:
                raise ValueError("invalid_resolution")
            extras['check_timeout'] = True
        if 'check_result' in value:
            result = value.pop('check_result')
            if result not in CHECK_RESULTS or 'auto_check_ms' not in extras:
                raise ValueError("invalid_resolution")
            extras['check_result'] = result
        if 'response_origin' in value:
            origin = value.pop('response_origin')
            if origin not in RESPONSE_ORIGINS:
                raise ValueError("invalid_resolution")
            extras['response_origin'] = origin
        if 'cn_negative_votes' in value:
            votes = value.pop('cn_negative_votes')
            if type(votes) is not int or not 1 <= votes <= 16:
                raise ValueError("invalid_resolution")
            extras['cn_negative_votes'] = votes
        if 'cn_aaaa_shadow' in value:
            shadow = value.pop('cn_aaaa_shadow')
            if shadow not in CN_AAAA_SHADOWS:
                raise ValueError("invalid_resolution")
            extras['cn_aaaa_shadow'] = shadow
        base = resolution(value)
        route = base['route']
        origin = extras.get('response_origin')
        if origin is not None:
            if route in CACHE_ROUTES and origin != 'cache':
                raise ValueError("invalid_resolution")
            if route in LOCAL_ROUTES and origin != 'policy':
                raise ValueError("invalid_resolution")
            if route == 'forward_failed' and origin not in ('failure_synthesized', 'upstream'):
                raise ValueError("invalid_resolution")
            if route in FORWARD_ROUTES[:-1] and origin != 'upstream':
                raise ValueError("invalid_resolution")
        if (route not in ('cn_fallback', 'unbound_raw', 'forward_failed')
                and ('cn_negative_votes' in extras or 'raw_wait_ms' in extras)):
            raise ValueError("invalid_resolution")
        return {**base, **extras}
    route = value.get("route")
    if route in (*CACHE_ROUTES, *LOCAL_ROUTES) and set(value) == {"route"}:
        return {"route": route}
    if route == 'forward_failed' and 'failure' in value:
        value = value.copy()
        failure = value.pop('failure')
        if (not isinstance(failure, dict) or set(failure) - {'reason', 'channel', 'code'}
                or failure.get('reason') not in FAILURE_REASONS or failure.get('channel') not in FAILURE_CHANNELS
                or ('code' in failure and (failure['reason'] != 'rejected' or type(failure['code']) is not int
                                           or not 0 <= failure['code'] <= 4095))):
            raise ValueError('invalid_resolution')
        return {**resolution(value), 'failure': failure}
    if 'trigger' in value:
        value = value.copy()
        trigger = value.pop('trigger')
        if trigger not in TRIGGERS or route not in FORWARD_ROUTES:
            raise ValueError('invalid_resolution')
        return {**resolution(value), 'trigger': trigger}
    elapsed = value.get("upstream_ms")
    if (route in FORWARD_ROUTES and set(value) == {"route", "upstream_ms"}
            and type(elapsed) in (int, float) and 0 <= elapsed <= 30000):
        return {"route": route, "upstream_ms": round(elapsed, 3)}
    raise ValueError("invalid_resolution")


def address(value):
    host, port = value.rsplit(':', 1)
    ip = ipaddress.ip_address(host.strip('[]').split('%', 1)[0])
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    port = int(port)
    if not 1 <= port <= 65535:
        raise ValueError('invalid_port')
    return str(ip), port


def decode(value):
    epoch, sequence = value['epoch'], value['sequence']
    if not ID.fullmatch(epoch) or type(sequence) is not int or not 0 < sequence < 2 ** 64:
        raise ValueError('invalid_request_id')
    client, source_port = address(value['client'])
    entry, entry_port = address(value['entry'])
    started, finished = value['started_us'] / 1e6, value['finished_us'] / 1e6
    elapsed = value['elapsed_ms']
    if not math.isfinite(elapsed) or not 0 <= elapsed <= 30000 or not abs(time.time() - finished) <= 30:
        raise ValueError('invalid_transaction_time')
    name, qtype, qclass = value['name'], value['qtype'], value['qclass']
    if (not isinstance(name, str) or not name.endswith('.') or len(name) > 1021
            or not 0 <= qtype <= 65535 or not 0 <= qclass <= 65535 or value['transport'] not in ('udp', 'tcp')):
        raise ValueError('invalid_question')
    if abs((finished - started) * 1000 - elapsed) > 100:
        raise ValueError('transaction_clock_changed')
    code = value['rcode']
    if code is not None and (type(code) is not int or not 0 <= code <= 4095):
        raise ValueError('invalid_dns_rcode')
    addresses = value['addresses']
    if not isinstance(addresses, list) or len(addresses) > 4:
        raise ValueError('invalid_answer_addresses')
    result = {'id': f'mosdns:{epoch}:{sequence}', 'observed_at': started, 'response_at': finished if code is not None else None,
              'source_ip': client, 'source_port': source_port, 'entry_address': entry, 'entry_port': entry_port,
              'component': 'mosdns', 'transport': value['transport'], 'domain': name,
              'qtype': qtype, 'qclass': qclass, 'record_type': TYPES.get(qtype, str(qtype)),
              'same_key_packets': 1, 'outcome': 'response_observed' if code is not None else 'no_response_observed',
              'rcode': RCODES.get(code, str(code)) if code is not None else None, 'rcode_value': code,
              'answer_count': value['answer_count'] if code is not None else None,
              'addresses': [str(ipaddress.ip_address(ip)) for ip in addresses],
              'addresses_complete': value['addresses_complete'], 'truncated': value['truncated'] if code is not None else None,
              'elapsed_ms': round(elapsed, 3) if code is not None else None, 'branch': None, 'cache_hit': None,
              'timing_scope': 'mosdns_entry_processing'}
    verdict = value.get('filter')
    if verdict is not None:
        action = verdict['action']
        if action not in ('block', 'allow', 'pass') or not REVISION.fullmatch(verdict['revision']):
            raise ValueError('invalid_filter_decision')
        # Only a core verdict establishes a block. Upstream answers can have
        # the same RCODE or address, and a write failure has no response.
        if action == 'block' and code not in (None, 0, 3, 5):
            raise ValueError('filter_response_mismatch')
        decision = {'action': action, 'revision': verdict['revision']}
        if action != 'pass':
            if not re.fullmatch('[a-f0-9]{24}', verdict['id']) or not 0 < len(verdict['source']) <= 64 or not 0 < len(verdict['rule']) <= 512:
                raise ValueError('invalid_filter_rule')
            decision.update(id=verdict['id'], source=verdict['source'], rule=verdict['rule'])
            if 'source_id' in verdict:
                if not isinstance(verdict['source_id'], str) or not ID.fullmatch(verdict['source_id']):
                    raise ValueError('invalid_filter_source')
                decision['source_id'] = verdict['source_id']
            if verdict.get('until'):
                decision['until'] = verdict['until']
        result['filter'] = decision
    if "resolution" in value:
        trace = resolution(value["resolution"])
        if ((verdict and verdict['action'] == 'block') or
                (code is None and trace['route'] != 'forward_failed')):
            raise ValueError("inconsistent_resolution")
        result["resolution"] = trace
    return result


class CoreEvents:
    def __init__(self, recorder):
        self.recorder = recorder
        self.socket = Path(recorder.run) / 'filter-events.sock'
        self.control = Path(recorder.run) / 'dns-filter.sock'
        self.session = None
        self.losses = 0
        self.epoch = None
        self.listener = None
        self.worker = None

    def renew(self, endpoints, generation):
        recorder = self.recorder
        with recorder.lock:
            if recorder.generation != generation:
                return None
            if (not self.listener or not recorder.enabled or not endpoints
                    or endpoints[0]['component'] != 'mosdns' or not self.control.exists()):
                self.session = None
                return None
            previous = self.session
        pid = endpoints[0]['pid']
        token = previous[2] if previous and previous[:2] == (generation, pid) else os.urandom(16).hex()
        try:
            reply = core_call(recorder.run, 'record', token=token)
            if reply.get('pid') != pid or not ID.fullmatch(reply.get('epoch', '')):
                raise ValueError('filter_event_owner_changed')
        except (OSError, ValueError):
            with recorder.lock:
                if recorder.generation == generation and self.session == previous:
                    self.session = None
            raise
        session = generation, pid, token, reply['epoch']
        with recorder.lock:
            if not self.listener or recorder.generation != generation or not recorder.enabled:
                return None
            if self.epoch == reply['epoch']:
                recorder.counters['core_event_drops'] += max(0, reply['drops'] - self.losses)
            self.losses = reply['drops']
            self.epoch = reply['epoch']
            self.session = session
        return reply['epoch']

    def start(self):
        if not hasattr(socket, 'AF_UNIX'):
            return
        self.socket.unlink(missing_ok=True)
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            listener.bind(str(self.socket))
            self.socket.chmod(0o600)
            listener.listen(2)
            listener.settimeout(POLL_INTERVAL)
        except OSError:
            listener.close()
            return
        with self.recorder.lock:
            self.listener = listener
        self.worker = threading.Thread(target=self.receive, args=(listener,), daemon=True)
        self.worker.start()

    def stop(self):
        if self.worker is not None:
            self.worker.join()

    def receive(self, listener):
        try:
            with listener:
                while not self.recorder.stopped.is_set():
                    try:
                        connection, _ = listener.accept()
                    except TimeoutError:
                        continue
                    except OSError:
                        return
                    try:
                        with connection:
                            connection.settimeout(READ_TIMEOUT)
                            self.read_connection(connection, listener)
                    except (OSError, ValueError, TypeError, KeyError, AttributeError):
                        if not self.recorder.stopped.is_set():
                            self.recorder.count('core_event_drops')
        finally:
            with self.recorder.lock:
                self.listener = None
                self.session = None
            self.socket.unlink(missing_ok=True)

    def read_connection(self, connection, listener):
        # MosDNS reuses its connection across idle periods. Time out partial
        # frames and let a new connection replace one left open by an old core.
        pending, deadline = b'', None
        while not self.recorder.stopped.is_set():
            timeout = POLL_INTERVAL if deadline is None else min(POLL_INTERVAL, deadline - time.monotonic())
            if timeout <= 0:
                raise TimeoutError('Incomplete core event timed out')
            ready, _, _ = select([listener, connection], [], [], timeout)
            if connection in ready:
                received = connection.recv(MAX_EVENT_BYTES + 1 - len(pending))
                if not received:
                    break
                lines = (pending + received).split(b'\n')
                pending = lines.pop()
                for line in lines:
                    if len(line) >= MAX_EVENT_BYTES:
                        raise ValueError('Core event too large')
                    try:
                        self.ingest(json.loads(line))
                    except (ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError):
                        self.recorder.count('core_event_drops')
                if len(pending) >= MAX_EVENT_BYTES:
                    raise ValueError('Core event too large')
                if not pending:
                    deadline = None
                elif deadline is None or lines:
                    deadline = time.monotonic() + READ_TIMEOUT
            if listener in ready:
                break
        if pending:
            raise ValueError('Incomplete core event')

    def ingest(self, value):
        recorder = self.recorder
        with recorder.lock:
            session = self.session
        if session is None or value.get('token') != session[2] or value.get('epoch') != session[3]:
            return
        event = decode(value)
        with recorder.lock:
            if session == self.session and recorder.enabled and recorder.generation == session[0]:
                recorder.counters['queries_observed'] += 1
                recorder.emit(session[0], event)
