"""Opt-in passive recorder. Its queue, database and API never enter DNS routing."""
from collections import Counter
import ipaddress
import json
import os
from pathlib import Path
import queue
import re
import socket
import socketserver
import sqlite3
import threading
import time
import uuid

from runtime.atomic_io import atomic_json
from runtime.filter_events import CoreEvents, ROUTE_FILTERS, TRIGGERS
from runtime.ipc_server import BoundedUnixStreamServer
from runtime.query_capture import PacketSocket, local_addresses
from runtime.query_store import CompactionError, MAX_AGE, Store, capacity_limits
from runtime.query_wire import Correlator, MAX_PENDING, MAX_STREAMS, WAIT_SECONDS
from runtime import source_neighbors, source_observations
from runtime.source_devices import (BINDING_REVISION, DEVICE_CHANGED, DEVICE_ID, SourceConflict, address_owners,
                                    catalog_revision as _catalog_revision, read_catalog, read_devices_and_interfaces,
                                    read_database, source_ip, trusted_interfaces)

MAX_QUEUE = 512
MAX_RESPONSE = 512 * 1024
SUMMARY_CACHE_SECONDS = 3
SUMMARY_WAIT_SECONDS = 1.5
SUMMARY_BUSY = '正在计算解析概览'
PENDING_BUSY = '正在读取待备注来源，请重试'
SUMMARY_STATE_CHANGED = '查询记录采集状态已改变，请重试'
IPC_BUSY_RESPONSE = '{"ok":false,"code":"query_retry","error":"查询记录服务繁忙，请重试"}\n'.encode()
NEIGHBOR_CACHE_SECONDS = 3
RECORD_FILTERS = {'limit', 'before', 'source', 'domain', 'qtype', 'exact', 'response', 'start', 'end', 'snapshot',
                  'decision', 'route', 'trigger', 'min_elapsed_ms', 'device_id', 'device_revision'}
RECORD_NUMBERS = {'min_elapsed_ms': (0, 30000), 'limit': (1, 100), 'before': (1, 2 ** 53 - 1), 'qtype': (0, 65535),
                  'start': (0, 253402300799), 'end': (1, 253402300800), 'snapshot': (0, 2 ** 53 - 1)}
OBSERVED_NUMBERS = {'hours': (1, 24), 'limit': (1, 100), 'offset': (0, 100000),
                    'end': RECORD_NUMBERS['end'], 'snapshot': RECORD_NUMBERS['snapshot']}
PACKET_LOSS = ('kernel_drops', 'pending_evictions', 'stream_evictions', 'tcp_gaps',
               'tcp_untracked_packets', 'discarded_pending', 'unparsed_packets', 'invalid_timing')
CORE_LOSS = ('core_event_drops',)
SHARED_LOSS = ('queue_drops', 'storage_drops', 'storage_errors', 'discarded_events', 'capture_errors')
COVERAGE_LOSS = PACKET_LOSS + CORE_LOSS + SHARED_LOSS


class QueryRetry(RuntimeError):
    """The collector is up and the read can be retried."""


def validate_request(value):
    if not isinstance(value, dict):
        raise ValueError('请求必须是对象')
    op = value.get('operation')
    allowed = {'status': {'operation'}, 'recent': {'operation', *RECORD_FILTERS},
               'analytics': {'operation', 'hours', 'group'}, 'configure': {'operation', 'enabled'}, 'clear': {'operation'},
               'observed_sources': {'operation', *OBSERVED_NUMBERS, 'search', 'catalog_revision'},
               'mac_interfaces': {'operation'}, 'mac_evidence': {'operation', 'ip'}}
    if not isinstance(op, str) or op not in allowed or set(value) - allowed[op]:
        raise ValueError('查询记录请求无效')
    if op == 'configure' and type(value.get('enabled')) is not bool:
        raise ValueError('enabled 必须是布尔值')
    if op in ('analytics', 'observed_sources') and (type(value.get('hours')) is not int or value['hours'] not in (1, 24)):
        raise ValueError('统计范围必须是最近 1 小时或 24 小时')
    if op == 'analytics' and 'group' in value and value['group'] != 'devices':
        raise ValueError('排行分组无效')
    numbers = RECORD_NUMBERS if op == 'recent' else OBSERVED_NUMBERS if op == 'observed_sources' else {}
    for key, (lower, upper) in numbers.items():
        if key in value and (type(value[key]) is not int or not lower <= value[key] <= upper):
            raise ValueError(f'{key} 超出范围')
    if op == 'recent':
        start, end = value.get('start'), value.get('end')
        if start is not None or end is not None:
            if start is None or end is None or not 0 < end - start <= MAX_AGE:
                raise ValueError('起止时间必须在同一个 24 小时窗口内')
        if 'source' in value:
            if not isinstance(value['source'], str) or '%' in value['source']:
                raise ValueError('来源必须是完整 IP 地址')
            value['source'] = str(ipaddress.ip_address(value['source']))
        if 'device_id' in value:
            if ('source' in value or not isinstance(value['device_id'], str)
                    or not DEVICE_ID.fullmatch(value['device_id'])):
                raise ValueError('请选择一个设备或一个来源 IP')
            if 'before' in value and not {'snapshot', 'device_revision'} <= value.keys():
                raise ValueError('继续按设备翻页需要原查询快照和地址绑定版本')
        if 'device_revision' in value and ('device_id' not in value or not isinstance(value['device_revision'], str)
                                           or not BINDING_REVISION.fullmatch(value['device_revision'])):
            raise ValueError('设备绑定版本无效')
        for key, size in (('domain', 253), ('exact', 1021)):
            if key in value and (not isinstance(value[key], str) or len(value[key]) > size or any(ord(c) < 32 for c in value[key])):
                raise ValueError(f'域名筛选最多 {size} 个字符')
        if 'exact' in value:
            value['exact'] = value['exact'].lower() if value['exact'] == '.' else value['exact'].lower().removesuffix('.')
        if 'response' in value and (not isinstance(value['response'], str)
                                     or not re.fullmatch(r'no_response_observed|[A-Z0-9_]{1,20}', value['response'])):
            raise ValueError('响应筛选无效')
        if 'route' in value and value['route'] not in ROUTE_FILTERS:
            raise ValueError('解析路径筛选无效')
        if 'trigger' in value and value['trigger'] not in TRIGGERS:
            raise ValueError('分流触发筛选无效')
        if 'decision' in value and value['decision'] not in ('block', 'allow', 'pass'):
            raise ValueError('过滤判定筛选无效')
    if op == 'observed_sources':
        fields = {'end', 'snapshot', 'catalog_revision'}
        search = value.get('search', '')
        if not isinstance(search, str) or len(search) > 45 or any(ord(char) < 32 for char in search):
            raise ValueError('来源地址搜索无效')
        if (fields & value.keys() or value.get('offset')) and not fields <= value.keys():
            raise ValueError('待备注来源分页需要原统计时间、记录快照和绑定版本')
        if 'catalog_revision' in value and (not isinstance(value['catalog_revision'], str)
                                              or not BINDING_REVISION.fullmatch(value['catalog_revision'])):
            raise ValueError('来源地址绑定版本无效')
    if op == 'mac_evidence':
        value['ip'] = source_ip(value.get('ip'))
    return value


def entry_endpoints(run):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(.5)
        sock.connect(str(run / 'observer.sock'))
        sock.sendall(b'snapshot\n')
        with sock.makefile('rb') as source:
            raw = source.readline(MAX_RESPONSE + 1)
    if len(raw) > MAX_RESPONSE or not raw.endswith(b'\n'):
        raise ValueError('observer_unavailable')
    sample = json.loads(raw)
    if not 0 <= time.time() - sample.get('published_at', sample.get('sampled_at', 0)) <= 10:
        raise ValueError('observer_stale')
    dns = sample.get('dns', {})
    component = dns.get('entry_component')
    observation = dns.get('listeners', {}).get(component, {})
    if component not in {'mosdns', 'unbound-raw'} or not observation.get('available'):
        raise ValueError('entry_unconfirmed')
    # Refuse cached observations after PID reuse or a component restart.
    from runtime.dns_listeners import observe_process
    fresh = observe_process({'statename': 'RUNNING', 'pid': observation['pid']})
    if not fresh.get('available') or fresh.get('start_ticks') != observation.get('start_ticks'):
        raise ValueError('entry_changed')
    owned = {(e['address'], e['port'], e['transport']) for e in fresh['endpoints']}
    endpoints = [dict(e, component=component, pid=observation['pid'], start_ticks=observation['start_ticks'])
                 for e in observation['endpoints'] if (e['address'], e['port'], e['transport']) in owned]
    if not endpoints or len(endpoints) > 16:
        raise ValueError('entry_unconfirmed')
    return endpoints


class SummaryFlight:
    def __init__(self):
        self.done = threading.Event()
        self.result = None
        self.error = None


class Recorder:
    def __init__(self, state, run):
        self.state, self.run = state, run
        # When both are needed, acquire the storage lock before the state lock.
        self.storage_lock = threading.Lock()
        self.lock = threading.RLock()
        self.events = queue.Queue(MAX_QUEUE)
        self.counters = Counter()
        self.session = uuid.uuid4().hex
        self.generation = 0
        self.clearing = False
        self.enabled = False
        self.phase, self.reason, self.endpoints = 'disabled', None, []
        self.updated_at = time.time()
        self.stopped = threading.Event()
        self.settings = state / 'query-recording.json'
        if self.settings.exists():
            if self.settings.is_symlink() or self.settings.stat().st_size > 1024:
                raise ValueError('invalid_query_settings')
            settings = json.loads(self.settings.read_text())
            self.enabled = validate_request({'operation': 'configure', **settings})['enabled']
        max_rows, max_age, max_bytes, storage_bytes = capacity_limits(os.environ)
        self.store = Store(state / 'queries', max_rows=max_rows, max_age=max_age,
                           max_bytes=max_bytes, storage_bytes=storage_bytes)
        self.core_events = CoreEvents(self)
        self.core_active = False
        self.summary_slot = threading.BoundedSemaphore(1)
        self.pending_slot = threading.BoundedSemaphore(1)
        self.summary_cache = {}
        self.summary_flights = {}
        self.neighbor_lock = threading.Lock()
        self.neighbor_cache = None
        self.observations = source_observations.Sampler(self)

    def stop(self):
        self.stopped.set()
        self.core_events.stop()

    def count(self, key, amount=1):
        with self.lock:
            self.counters[key] += amount

    def configure(self, enabled):
        # Complete any admitted write before acknowledging the new capture state.
        with self.storage_lock, self.lock:
            if self.settings.is_symlink():
                raise ValueError('查询采集设置不可写')
            atomic_json(self.settings, {'enabled': enabled})
            if self.enabled != enabled:
                self.generation += 1
                self.observations.active.clear()
                self.summary_cache.clear()
                self.core_events.session = None
            self.enabled = enabled
            self.phase = 'starting' if enabled else 'disabled'
            self.reason = None
            self.updated_at = time.time()

    def status(self):
        with self.lock:
            stale = self.enabled and not 0 <= time.time() - self.updated_at <= 5
            phase = 'unavailable' if stale else self.phase
            counters = dict(self.counters)
            # Counter omits untouched keys. Expose the active collector's baseline
            # so its first loss is comparable without assuming missing API data is zero.
            if self.enabled and phase == 'recording':
                for key in SHARED_LOSS + (CORE_LOSS if self.core_active else PACKET_LOSS):
                    counters[key] = self.counters[key]
            return {'enabled': self.enabled, 'active': self.enabled and phase == 'recording', 'phase': phase,
                    'reason': 'recorder_stale' if stale else self.reason, 'sampled_at': self.updated_at, 'session_id': self.session,
                    'source': 'mosdns_entry_events' if self.core_active else 'linux_passive_entry_packets',
                    'scope': 'service_network_namespace',
                    'timing_scope': 'mosdns_entry_processing' if self.core_active else 'passive_entry_packet_interval',
                    'endpoints': list(self.endpoints),
                    'counters': counters, 'queue_depth': self.events.qsize(),
                    'memory_limits': {'event_queue': MAX_QUEUE, 'pending_queries': MAX_PENDING,
                                      'tcp_streams': MAX_STREAMS, 'response_wait_seconds': WAIT_SECONDS},
                    **self.store.summary()}

    def request(self, request):
        request = validate_request(dict(request))
        op = request.pop('operation')
        if op == 'configure':
            self.configure(request['enabled'])
        elif op == 'clear':
            with self.storage_lock:
                with self.lock:
                    self.generation += 1
                    self.summary_cache.clear()
                    self.core_events.session = None
                    self.observations.active.clear()
                    self.clearing = True
                try:
                    compact = None
                    compact_error = None
                    try:
                        compact = self.store.clear()
                    except CompactionError as exc:
                        compact_error = exc
                    source_observations.clear(self.state)
                    if compact_error is not None:
                        raise QueryRetry('查询记录已清空，但数据库物理收缩未完成（可能有活动读取或空间受限），暂不可降档，请稍后重试清空') from compact_error
                finally:
                    with self.lock:
                        self.clearing = False
                return {**self.status(), **(compact or {})}
        elif op == 'recent':
            device_id = request.pop('device_id', None)
            if device_id is not None:
                revision = request.pop('device_revision', None)
                device = next((item for item in read_catalog(self.state) if item['device_id'] == device_id), None)
                if not device or (revision is not None and revision != device['binding_revision']):
                    raise SourceConflict(DEVICE_CHANGED)
                return {'status': self.status(), 'device_revision': device['binding_revision'],
                        **self.store.recent(**request, addresses=device['addresses'])}
            return {'status': self.status(), **self.store.recent(**request)}
        elif op == 'analytics':
            return self.analytics(request['hours'], grouped=request.get('group') == 'devices')
        elif op == 'observed_sources':
            return self.observed_sources(**request)
        elif op == 'mac_interfaces':
            return self.mac_interfaces()
        elif op == 'mac_evidence':
            return self.mac_evidence(request['ip'])
        return self.status()

    def observed_sources(self, hours, limit=25, offset=0, search='', *, end=None, snapshot=None, catalog_revision=None):
        with self.lock:
            generation = self.generation
            if self.clearing:
                raise QueryRetry(SUMMARY_STATE_CHANGED)
        devices, interfaces = read_devices_and_interfaces(self.state)
        revision = _catalog_revision(devices)
        if catalog_revision is not None and catalog_revision != revision:
            raise SourceConflict('来源地址归属已变更，请从待备注列表第一页重新读取')
        if not self.pending_slot.acquire(timeout=.25):
            raise QueryRetry(PENDING_BUSY)
        try:
            page = self.store.observed_sources(hours, limit, offset, search.casefold(), address_owners(devices),
                                               end=end, snapshot=snapshot)
        finally:
            self.pending_slot.release()
        if interfaces and self.enabled and source_neighbors.supported():
            self.mac_hints(page['items'], devices, interfaces)
        with self.lock:
            if self.generation != generation:
                raise QueryRetry(SUMMARY_STATE_CHANGED)
            return {'status': self.status(), 'catalog_revision': revision, **page}

    @staticmethod
    def mac_interfaces():
        if source_neighbors.supported():
            try:
                networks = source_neighbors.interface_networks()
                return {'available': True, 'links': list(networks), 'link_networks': networks}
            except (OSError, ValueError):
                pass
        return {'available': False, 'links': [], 'link_networks': {}}

    def mac_inventory(self, interfaces, *, fresh=False):
        key = tuple(interfaces)
        if not self.neighbor_lock.acquire(timeout=.2):
            return None
        try:
            cached = self.neighbor_cache
            if not fresh and cached and cached[0] == key and time.monotonic() - cached[1].sampled < NEIGHBOR_CACHE_SECONDS:
                return cached[1]
            inventory = source_neighbors.sample(key)
            self.neighbor_cache = key, inventory
            return inventory
        except (OSError, ValueError):
            return None
        finally:
            self.neighbor_lock.release()

    def mac_evidence(self, ip):
        with self.lock:
            generation = self.generation
            enabled = self.enabled and not self.clearing
        if not enabled:
            return {'status': 'recording_off', 'evidence': None}
        if not source_neighbors.supported():
            return {'status': 'unavailable', 'evidence': None}
        with read_database(self.state) as db:
            interfaces = trusted_interfaces(db) if db is not None else []
        if not interfaces:
            return {'status': 'no_interfaces', 'evidence': None}
        if not source_neighbors.usable_ip(ipaddress.ip_address(ip)):
            return {'status': 'no_evidence', 'evidence': None}
        observed = self.store.last_source(ip, time.time(), source_neighbors.QUERY_MAX_AGE)
        if observed is None:
            return {'status': 'no_recent_query', 'evidence': None}
        inventory = self.mac_inventory(interfaces, fresh=True)
        if inventory is None:
            return {'status': 'unavailable', 'evidence': None}
        with self.lock:
            if self.generation != generation:
                raise QueryRetry(SUMMARY_STATE_CHANGED)
        status, evidence = inventory.lookup(ip, observed)
        return {'status': status, 'evidence': {**evidence, 'last_query': observed} if evidence is not None else None}

    def mac_hints(self, items, devices, interfaces):
        now = time.time()
        recent = [item for item in items if 0 <= now - item['last_seen'] <= source_neighbors.QUERY_MAX_AGE]
        confirmed = {(item['scope'], item['mac']): (device['device_id'], device['name'])
                     for device in devices for item in device['macs']}
        if not recent or not confirmed:
            return
        inventory = self.mac_inventory(interfaces)
        if inventory is None:
            return
        for item in recent:
            _, evidence = inventory.lookup(item['ip'], item['last_seen'])
            if evidence and (owner := confirmed.get((evidence['scope'], evidence['mac']))):
                item['mac_hint'] = {**evidence, 'last_query': item['last_seen'], 'device_id': owner[0], 'name': owner[1]}

    def analytics(self, hours, *, grouped=False):
        devices = read_catalog(self.state) if grouped else None
        revision = _catalog_revision(devices) if grouped else None
        cache_key = (hours, 'devices') if grouped else hours
        with self.lock:
            if self.clearing:
                raise QueryRetry(SUMMARY_STATE_CHANGED)
            generation = self.generation
            cached = self.summary_cache.get(cache_key)
            if cached and revision == cached[2] and time.monotonic() - cached[0] < SUMMARY_CACHE_SECONDS:
                return {'status': self.status(), **cached[1]}
            key = (generation, cache_key, revision) if grouped else (generation, hours)
            flight = self.summary_flights.get(key)
            leader = flight is None
            if leader:
                if not self.summary_slot.acquire(blocking=False):
                    raise QueryRetry(SUMMARY_BUSY)
                flight = self.summary_flights[key] = SummaryFlight()

        if leader:
            try:
                flight.result = self.store.analytics(hours, devices=devices) if grouped else self.store.analytics(hours)
                if grouped:
                    flight.result['catalog_revision'] = revision
            except BaseException as exc:
                flight.error = exc
            finally:
                with self.lock:
                    if flight.error is None and self.generation == generation:
                        self.summary_cache[cache_key] = (time.monotonic(), flight.result, revision)
                    del self.summary_flights[key]
                    self.summary_slot.release()
                    flight.done.set()
        elif not flight.done.wait(SUMMARY_WAIT_SECONDS):
            raise QueryRetry(SUMMARY_BUSY)

        with self.lock:
            if self.generation != generation:
                raise QueryRetry(SUMMARY_STATE_CHANGED)
            if flight.error is not None:
                raise flight.error
            return {'status': self.status(), **flight.result}

    def emit(self, generation, event):
        try:
            self.events.put_nowait((generation, event))
        except queue.Full:
            self.count('queue_drops')

    def write_loop(self):
        deadline = 0
        while not self.stopped.is_set():
            try:
                generation, event = self.events.get(timeout=.2)
                batch = [(generation, event)]
                batch_deadline = time.monotonic() + .02
                while len(batch) < 128:
                    try:
                        remaining = batch_deadline - time.monotonic()
                        if remaining <= 0:
                            break
                        batch.append(self.events.get(timeout=remaining))
                    except queue.Empty:
                        break
                with self.storage_lock:
                    with self.lock:
                        events = [event for generation, event in batch if generation == self.generation and self.enabled]
                        self.counters['discarded_events'] += len(batch) - len(events)
                    if events:
                        self.store.append(events)
                        with self.lock:
                            self.counters['stored_events'] += len(events)
                            self.observations.remember(events)
            except queue.Empty:
                pass
            except (OSError, ValueError, sqlite3.Error):
                self.count('storage_drops', len(events))
            if time.monotonic() >= deadline:
                try:
                    with self.storage_lock:
                        self.store.prune()
                except (OSError, sqlite3.Error):
                    self.count('storage_errors')
                deadline = time.monotonic() + 5

    def capture_loop(self):
        capture, correlator, signature = None, None, None
        deadline = 0
        clock_offset = time.time() - time.monotonic()
        streak_start, last_check, recorded_until, previous_loss = None, None, None, None
        invalidate_after = None
        try:
            while not self.stopped.is_set():
                mono = time.monotonic()
                if mono >= deadline:
                    deadline = mono + 1
                    try:
                        with self.lock:
                            enabled, generation = self.enabled, self.generation
                        endpoints = entry_endpoints(self.run) if enabled else []
                        try:
                            core_epoch = self.core_events.renew(endpoints, generation)
                        except (OSError, ValueError):
                            core_epoch = None
                        addresses = local_addresses() if enabled and core_epoch is None else set()
                        current = (generation, core_epoch, json.dumps(endpoints, sort_keys=True), tuple(sorted(addresses)))
                        if current != signature:
                            streak_start, recorded_until = None, None
                            if capture:
                                capture.close()
                                capture = None
                            if correlator:
                                correlator.reset()
                            if enabled and core_epoch is None:
                                capture = PacketSocket([e['port'] for e in endpoints])
                                correlator = Correlator(endpoints, lambda event, generation=generation: self.emit(generation, event),
                                                        self.counters, f'{self.session}:{generation}:{uuid.uuid4().hex}', addresses,
                                                        counter_lock=self.lock)
                            signature = current
                        # Entry validation can block. Pair fresh clocks here so
                        # its duration cannot look like a wall-clock step.
                        offset = time.time() - time.monotonic()
                        clock_step = abs(offset - clock_offset) > .1
                        if clock_step and correlator:
                            correlator.reset()
                            self.count('clock_resets')
                        if capture:
                            drops = capture.drops()
                            if drops:
                                self.count('kernel_drops', drops)
                                correlator.reset()
                        coverage = None
                        with self.lock:
                            now = time.time()
                            loss = tuple(self.counters[key] for key in COVERAGE_LOSS)
                            if clock_step and offset < clock_offset:
                                cutoff = int(now)
                                invalidate_after = cutoff if invalidate_after is None else min(invalidate_after, cutoff)
                            if (streak_start is None or last_check is None or mono - last_check > 2
                                    or clock_step or loss != previous_loss):
                                streak_start, recorded_until = int(now) + 1, None
                            last_check, previous_loss = mono, loss
                            if generation == self.generation:
                                self.core_active = core_epoch is not None
                                self.phase = 'recording' if enabled else 'disabled'
                                self.reason, self.endpoints, self.updated_at = None, endpoints, now
                                if enabled:
                                    covered_until = int(now) - WAIT_SECONDS - 2
                                    left = recorded_until if recorded_until is not None else streak_start
                                    if covered_until - left >= 5:
                                        coverage = left, covered_until
                        clock_offset = offset
                        # Coverage can be retried at the next sample. Packet capture
                        # should keep running while the writer holds the storage lock.
                        if (invalidate_after is not None or coverage) and self.storage_lock.acquire(blocking=False):
                            try:
                                if invalidate_after is not None:
                                    self.store.invalidate_coverage_after(invalidate_after)
                                    invalidate_after = None
                                with self.lock:
                                    still_recording = self.enabled and generation == self.generation
                                if coverage and still_recording:
                                    self.store.record_coverage(*coverage)
                                    recorded_until = coverage[1]
                            except sqlite3.Error:
                                self.count('storage_errors')
                            finally:
                                self.storage_lock.release()
                    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
                        if capture:
                            capture.close()
                        if correlator:
                            correlator.reset()
                        capture, correlator, signature = None, None, None
                        streak_start, recorded_until = None, None
                        with self.lock:
                            self.phase, self.reason, self.endpoints = 'unavailable', 'entry_or_capture_unavailable', []
                            self.core_active = False
                            self.core_events.session = None
                            self.updated_at = time.time()
                if capture is None:
                    self.stopped.wait(.2)
                    continue
                try:
                    received = capture.receive()
                    if received:
                        packet, wall = received
                        correlator.feed(packet, wall, time.monotonic())
                    correlator.expire(time.monotonic())
                except socket.timeout:
                    correlator.expire(time.monotonic())
                except ValueError:
                    self.count('capture_errors')
                except OSError:
                    capture.close()
                    correlator.reset()
                    capture, signature = None, None
                    with self.lock:
                        self.phase, self.reason = 'unavailable', 'capture_failed'
        finally:
            if capture:
                capture.close()


def main():
    state = Path(os.environ.get('SUITE_STATE_DIR', '/var/lib/lovestdns'))
    run = Path(os.environ.get('SUITE_RUN_DIR', '/run/lovestdns'))
    os.umask(0o077)
    recorder = Recorder(state, run)
    recorder.core_events.start()
    writer = threading.Thread(target=recorder.write_loop, daemon=True)
    capture = threading.Thread(target=recorder.capture_loop, daemon=True)
    observer = threading.Thread(target=recorder.observations.run, daemon=True)
    observer.start()
    writer.start()
    capture.start()

    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            self.request.settimeout(2)
            raw = self.rfile.readline(8193)
            try:
                if len(raw) > 8192 or not raw.endswith(b'\n'):
                    raise ValueError('请求过大')
                result = recorder.request(json.loads(raw))
                response = {'ok': True, 'result': result}
            except SourceConflict as exc:
                response = {'ok': False, 'code': 'source_device_conflict', 'error': str(exc)}
            except QueryRetry as exc:
                response = {'ok': False, 'code': 'query_retry', 'error': str(exc)}
            except (ValueError, TypeError, OSError, sqlite3.Error, RuntimeError):
                response = {'ok': False, 'error': '查询记录服务暂不可用或请求无效'}
            payload = json.dumps(response, allow_nan=False).encode() + b'\n'
            if len(payload) > MAX_RESPONSE:
                payload = b'{"ok":false,"error":"response_limit"}\n'
            self.wfile.write(payload)

    path = run / 'query-recorder.sock'
    path.unlink(missing_ok=True)

    try:
        with BoundedUnixStreamServer(str(path), Handler, max_workers=4, busy_response=IPC_BUSY_RESPONSE) as service:
            path.chmod(0o600)
            service.serve_forever(poll_interval=.2)
    finally:
        recorder.stop()
        observer.join()
        writer.join()
        capture.join()
        recorder.store.close()


if __name__ == '__main__':
    main()
