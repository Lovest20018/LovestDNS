from contextlib import ExitStack
import io
import json
import os
from pathlib import Path
import socket
import socketserver
import threading

import pytest
from runtime import observer, resources, initial_inputs, component, dns_listeners
from runtime.ipc_server import BoundedThreadingMixIn


def test_rule_update_status_reports_interruption_without_exporting_private_data(tmp_path):
    path = tmp_path / 'rule-update.json'
    path.write_text(json.dumps({'schema_version': 1, 'phase': 'running', 'assets': ['ignored'],
                                'last_success_at': 10, 'next_attempt_at': float('nan')}))
    (tmp_path / 'rule-undo').mkdir()
    (tmp_path / 'rule-undo/pending.json').touch()
    assert observer.rule_update_status(tmp_path, True) == {
        'phase': 'running', 'last_success_at': 10, 'recovery_pending': False}
    assert observer.rule_update_status(tmp_path, False) == {
        'phase': 'interrupted', 'last_success_at': 10, 'recovery_pending': True}
    path.write_text(json.dumps({'schema_version': 1, 'phase': 'failed', 'failed_step': 'download', 'error': 'ignored'}))
    assert observer.rule_update_status(tmp_path, False) == {
        'phase': 'failed', 'failed_step': 'download', 'recovery_pending': True}
    path.write_text('{')
    assert observer.rule_update_status(tmp_path, False) is None


def test_dnscrypt_resolver_status_separates_node_warnings_from_service_health(tmp_path):
    logs = tmp_path / 'logs'
    logs.mkdir()
    (logs / 'dnscrypt.log').write_text(
        '[2026-12-28 10:29:49] [NOTICE] dnscrypt-proxy 2.1.22\n'
        '[2026-12-28 10:29:50] [NOTICE] Server with the lowest initial latency: old (rtt: 40ms), live servers: 170\n'
        '[2026-12-28 14:30:49] [WARNING] [old-ignored] Incorrect signature for provider name: [2.dnscrypt-cert.old.]\n'
        '[2026-12-28 14:31:00] [NOTICE] Server with the lowest initial latency: prev (rtt: 41ms), live servers: 168\n'
        '[2026-12-28 18:32:49] [WARNING] [dct-de2] Incorrect signature for provider name: [2.dnscrypt-cert.dct-de2.]\n'
        '[2026-12-28 18:33:01] [CRITICAL] [yandex] Certificate hash [a817a714] not found\n'
        '[2026-12-28 18:33:10] [WARNING] [quad9-pri] certificate is about to expire -- tell operator\n'
        '[2026-12-28 18:33:20] [NOTICE] Server with the lowest initial latency: hk (rtt: 41ms), live servers: 169\n',
        encoding='utf-8',
    )
    (tmp_path / 'dnscrypt-resolvers.json').write_text(json.dumps({
        'schema_version': 1,
        'managed': True,
        'last_check_at': 1798425000,
        'last_result': 'rollback_blocked',
        'rollback_blocked_count': 2,
        'lists': {
            'public-resolvers.md': {
                'signed_at': 1797444198, 'updated_at': 1798424999,
                'source_host': 'download.dnscrypt.info', 'resolver_count': 698,
            },
            'relays.md': {
                'signed_at': 1797444198, 'updated_at': 1798424999,
                'source_host': 'evil.example.invalid', 'resolver_count': 60,
            },
        },
    }), encoding='utf-8')
    status = observer.dnscrypt_resolver_status(
        tmp_path, {'dnscrypt': {'statename': 'RUNNING'}}, {'CNAUTO': 'yes'})
    assert status['managed'] is True
    assert status['service_healthy'] is True
    assert status['live_servers'] == 169
    assert status['rollback_blocked_count'] == 2
    assert status['public_resolvers']['source_host'] == 'download.dnscrypt.info'
    assert status['relays']['source_host'] is None
    assert status['resolver_alerts'] == {
        'total': 3, 'signature_failures': 1, 'cert_hash_failures': 1,
        'cert_expiring': 1, 'recent_resolvers': ['dct-de2', 'yandex', 'quad9-pri'],
    }
    stopped = observer.dnscrypt_resolver_status(
        tmp_path, {'dnscrypt': {'statename': 'FATAL'}}, {'CNAUTO': 'yes'})
    assert stopped['service_healthy'] is False
    assert observer.dnscrypt_resolver_status(
        tmp_path, {'dnscrypt': {'statename': 'RUNNING'}}, {'CNAUTO': 'no'}) is None


@pytest.mark.parametrize('nonfinite', [False, True])
def test_collector_publishes_serialized_snapshot(monkeypatch, nonfinite):
    sample = {'schema_version': 1, 'records': [float('nan') if nonfinite else 7], '_internal': 'private'}
    monkeypatch.setattr(observer, 'collect', lambda _: sample)

    def stop(_):
        raise StopIteration

    monkeypatch.setattr(observer.time, 'sleep', stop)
    collector = observer.Collector()
    assert json.loads(collector.snapshot_bytes) == {'error': 'Collector starting'}
    with pytest.raises(StopIteration):
        collector.run()
    assert collector.snapshot_bytes == json.dumps(collector.snapshot, allow_nan=False).encode() + b'\n'
    assert collector.snapshot['schema_version'] == 1
    if nonfinite:
        assert 'error' in collector.snapshot
    else:
        assert collector.snapshot == {'schema_version': 1, 'records': [7]}


def test_ipc_worker_limit_releases_slot_if_start_fails(monkeypatch):
    class Server(BoundedThreadingMixIn, socketserver.TCPServer):
        pass

    def fail_start(*_):
        raise RuntimeError('thread could not start')

    monkeypatch.setattr(socketserver.ThreadingMixIn, 'process_request', fail_start)
    with Server(('127.0.0.1', 0), socketserver.BaseRequestHandler, bind_and_activate=False,
                max_workers=1, busy_response=b'{"error":"busy"}\n') as service:
        with pytest.raises(RuntimeError, match='thread could not start'):
            service.process_request(None, None)
        assert service.slots.acquire(blocking=False)
        service.slots.release()


@pytest.mark.skipif(not hasattr(socket, 'AF_UNIX'), reason='Unix sockets unavailable')
def test_observer_serves_fast_clients_during_slow_reads_and_bounds_workers(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(observer, 'RUN_DIR', Path('.'))
    sample = {'schema_version': 1, 'sampled_at': 100, 'ready': True}
    published = threading.Event()

    def collect_once(collector):
        collector._publish(sample)
        published.set()

    monkeypatch.setattr(observer.Collector, 'run', collect_once)
    servers = []
    serve = socketserver.BaseServer.serve_forever

    def capture_server(server):
        servers.append(server)

    monkeypatch.setattr(socketserver.BaseServer, 'serve_forever', capture_server)
    observer.main()
    assert published.wait(2)
    server, = servers
    handler = server.RequestHandlerClass
    handle = handler.handle
    slow_reads = threading.Semaphore(0)
    finished = threading.Event()
    request_thread = server.process_request_thread

    def observe_reads(request_handler):
        slow_reads.release()
        handle(request_handler)

    def observe_completion(*args):
        request_thread(*args)
        finished.set()

    monkeypatch.setattr(handler, 'handle', observe_reads)
    monkeypatch.setattr(server, 'process_request_thread', observe_completion)
    worker = threading.Thread(target=serve, args=(server, .01), daemon=True)
    worker.start()
    try:
        with ExitStack() as clients:
            def connect():
                connection = clients.enter_context(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM))
                connection.settimeout(1)
                connection.connect('observer.sock')
                return connection

            slow = connect()
            slow.sendall(b'snap')
            assert slow_reads.acquire(timeout=1)
            with connect() as fast:
                fast.sendall(b'snapshot\n')
                with fast.makefile('rb') as output:
                    assert json.loads(output.readline()) == sample
                    assert output.read() == b''
            assert slow_reads.acquire(timeout=1)
            assert finished.wait(1)

            for _ in range(7):
                connect().sendall(b'snap')
                assert slow_reads.acquire(timeout=1)
            with connect().makefile('rb') as output:
                assert output.readline() == b'{"error":"Collector busy"}\n'
                assert output.read() == b''
    finally:
        server.shutdown()
        server.server_close()
        worker.join(2)


def test_rate_requires_same_process_and_monotonic_counters():
    first = {"total.num.queries": 10, "total.num.cachehits": 5, "total.num.cachemiss": 5, "time.up": 10}
    last = {"total.num.queries": 20, "total.num.cachehits": 13, "total.num.cachemiss": 7, "time.up": 15}
    assert observer.rate(first, last, 5, True) == {"comparable": True, "qps": 2.0, "cache_hit_ratio": 0.8,
                "comparison_reason": "comparable", "window_seconds": 5}
    assert observer.rate(first, last, 5, False)["comparison_reason"] == "process_changed"
    assert observer.rate(last, first, 5, True)["comparison_reason"] == "counters_reset"
    assert observer.rate(first, last, 5, False)["qps"] is None
    assert observer.rate(last, first, 5, True)["comparable"] is False
    assert observer.rate(None, last, 5, True)["comparable"] is False
    assert observer.rate(first, last, float('nan'), True)["comparison_reason"] == 'clock_changed'


def test_parse_counters_rejects_nonfinite_and_preserves_missing():
    assert observer.parse_unbound("total.num.queries=0\ntime.up=1") == {"total.num.queries": 0, "time.up": 1}
    for text in ("total.num.queries=NaN\ntime.up=1", "total.num.queries=-1\ntime.up=1", "total.num.queries=1"):
        with pytest.raises(ValueError):
            observer.parse_unbound(text)


def test_redis_reports_persistence_and_separate_databases():
    result = observer.parse_redis("loading:0\r\nused_memory:100\r\ndb0:keys=4,expires=0,avg_ttl=0\r\ndb1:keys=9,expires=0,avg_ttl=0\r\nrdb_last_bgsave_status:err\r\n")
    assert result["db0"]["keys"] == 4
    assert result["db1"]["keys"] == 9
    assert result["rdb_last_bgsave_status"] == "err"
    assert "keyspace_hits" not in result


def test_redis_requests_only_default_info_sections(monkeypatch):
    info = b'# Memory\r\nused_memory:1024\r\n# Persistence\r\nloading:0\r\n# Stats\r\nkeyspace_hits:8\r\n'
    request = []

    class RedisSocket:
        def __enter__(self): return self
        def __exit__(self, *_): pass
        def settimeout(self, timeout): assert timeout > 0
        def connect(self, path): assert path == "redis.sock"
        def sendall(self, data): request.append(data)
        def makefile(self, mode): return io.BytesIO(b"$%d\r\n" % len(info) + info + b"\r\n")

    monkeypatch.setattr(observer.socket, "AF_UNIX", object(), raising=False)
    monkeypatch.setattr(observer.socket, "socket", lambda *_: RedisSocket())
    assert observer.redis_stats("redis.sock") == {"used_memory": 1024, "loading": 0, "keyspace_hits": 8}
    assert request == [b"*2\r\n$4\r\nINFO\r\n$7\r\ndefault\r\n"]


def test_mosdns_listener_cache_tracks_in_place_and_atomic_replacement(tmp_path, monkeypatch):
    path = tmp_path / "mosdns.yaml"
    template = 'plugins:\n- type: udp_server\n  args:\n    listen: "127.0.0.1:{}"\n'
    path.write_text(template.format(5353))
    loads = []
    load = dns_listeners.yaml.safe_load

    def count(text):
        loads.append(text)
        return load(text)

    monkeypatch.setattr(dns_listeners.yaml, "safe_load", count)
    assert dns_listeners.configured_sockets("mosdns", tmp_path) == [("udp", "127.0.0.1", 5353)]
    assert dns_listeners.configured_sockets("mosdns", tmp_path) == [("udp", "127.0.0.1", 5353)]
    assert len(loads) == 1
    first = path.stat()
    path.write_text(template.format(5354))
    os.utime(path, ns=(first.st_atime_ns, first.st_mtime_ns + 1_000_000_000))
    assert dns_listeners.configured_sockets("mosdns", tmp_path) == [("udp", "127.0.0.1", 5354)]
    second = path.stat()
    replacement = path.with_suffix(".new")
    replacement.write_text(template.format(5355))
    os.utime(replacement, ns=(second.st_atime_ns, second.st_mtime_ns))
    replacement.replace(path)
    assert dns_listeners.configured_sockets("mosdns", tmp_path) == [("udp", "127.0.0.1", 5355)]
    assert len(loads) == 3


def test_cgroup_limit_and_web_reserve(tmp_path):
    info = tmp_path / "meminfo"
    info.write_text("MemAvailable: 8388608 kB\n")
    limit = tmp_path / "memory.max"
    limit.write_text(str(512 * 1024 * 1024))
    assert resources.memory_budget(info, [str(limit)]) == 384
    limit.write_text("max")
    assert resources.memory_budget(info, [str(limit)]) == 6553


@pytest.mark.parametrize('limit_name,usage_name', [('memory.max', 'memory.current'), ('memory.limit_in_bytes', 'memory.usage_in_bytes')])
def test_cache_budget_subtracts_usage_and_rejects_exhausted_headroom(tmp_path, limit_name, usage_name):
    info = tmp_path / 'meminfo'
    info.write_text('MemAvailable: 8388608 kB\n')
    limit, usage = tmp_path / limit_name, tmp_path / usage_name
    limit.write_text(str(512 * 1024 * 1024))
    usage.write_text(str(100 * 1024 * 1024))
    assert resources.memory_budget(info, [limit]) == 284
    usage.write_text(str(500 * 1024 * 1024))
    with pytest.raises(ValueError, match='headroom'):
        resources.memory_budget(info, [limit])


def test_cgroup_discovery_includes_parent_slice(tmp_path):
    membership = tmp_path / 'membership'
    membership.write_text('0::/system.slice/test.service\n')
    root = tmp_path / 'cgroup'
    assert resources.cgroup_limits(root, membership) == [root/'memory.max', root/'memory/memory.limit_in_bytes',
        root/'system.slice/test.service/memory.max', root/'system.slice/memory.max']


def test_migration_preserves_inputs_and_does_not_touch_cache(tmp_path):
    data, state = tmp_path / "data", tmp_path / "state"
    data.mkdir(); state.mkdir()
    (data / "mosdns.yaml").write_text("custom template")
    (data / "redis_dns_v2.rdb").write_bytes(b"REDIS-cache-test")
    initial_inputs.preserve_inputs(data, state)
    (data / "mosdns.yaml").write_text("modified later")
    initial_inputs.preserve_inputs(data, state)
    assert (state / "initial-inputs/mosdns.yaml").read_text() == "custom template"
    assert (data / "redis_dns_v2.rdb").read_bytes() == b"REDIS-cache-test"
    manifest = json.loads((state / "initial-inputs.json").read_text())
    assert manifest["files"]["redis_dns_v2.rdb"]["copied"] is False


def test_existing_unbound_template_gets_private_distinct_control_socket(tmp_path):
    path = tmp_path / "unbound_forward.conf"
    path.write_text('server:\n    port: 5304\nremote-control:\n    control-enable: no\n    control-interface: 0.0.0.0\ncachedb:\n    redis-logical-db: 1\n')
    component.prepare_unbound("forward", tmp_path)
    text = path.read_text()
    assert "control-enable: no" not in text
    assert "control-interface: 0.0.0.0" not in text
    assert "control-interface: /tmp/uc_forward.sock" in text
    assert "redis-logical-db: 1" in text
    assert text.count("remote-control:") == 1
    component.prepare_unbound("forward", tmp_path)
    assert path.read_text().count("control-interface:") == 1


def test_component_overrides_are_data_not_shell(tmp_path):
    path = tmp_path / "custom_env.ini"
    path.write_text('VALUE="$(echo literal)"\nBAD="bad" trailing\n#COMMENT="ignored"\n')
    assert component.read_overrides(path) == {"VALUE": "$(echo literal)"}


def test_dnscrypt_upgrade_preserves_protocol_and_explicit_user_choice(tmp_path, monkeypatch):
    info, config = tmp_path / 'build-info.json', tmp_path / 'dnscrypt.toml'
    monkeypatch.setenv('SUITE_BUILD_INFO', str(info))
    info.write_text(json.dumps({'components': {'selected': ['dnscrypt']}}))
    original = 'http3 = false\n[static.fixture]\nstamp = "fixture"\n'
    config.write_text(original)
    component.preserve_dnscrypt_defaults(config)
    assert component.tomllib.loads(config.read_text())['pqdnscrypt'] is False
    assert component.tomllib.loads(config.read_text())['lb_strategy'] == 'p2'
    value = config.read_text()
    component.preserve_dnscrypt_defaults(config)
    assert config.read_text() == value
    config.write_text('pqdnscrypt = true\nlb_strategy = "first"\n' + original)
    component.preserve_dnscrypt_defaults(config)
    assert component.tomllib.loads(config.read_text())['pqdnscrypt'] is True
    assert component.tomllib.loads(config.read_text())['lb_strategy'] == 'first'
    info.write_text(json.dumps({'components': {'selected': ['redis']}}))
    config.write_text(original)
    component.preserve_dnscrypt_defaults(config)
    assert config.read_text() == original


def test_collector_rate_uses_monotonic_clock_when_wall_clock_moves_back(tmp_path, monkeypatch):
    ticks, walls = iter([100, 105]), iter([1000, 1001, 900, 901])
    monkeypatch.setattr(observer.time, 'monotonic', lambda: next(ticks))
    monkeypatch.setattr(observer.time, 'time', lambda: next(walls))
    monkeypatch.setattr(observer, 'RUN_DIR', tmp_path)
    (tmp_path / 'ready').touch()
    monkeypatch.setattr(observer, 'read_boot_env', lambda: {'CNAUTO': 'yes'})
    monkeypatch.setattr(observer, 'process_status', lambda: {name: {'statename': 'RUNNING', 'pid': 1, 'start': 1} for name in ['redis', 'unbound-raw', 'unbound-forward', 'mosdns', 'dnscrypt', 'watcher']})
    monkeypatch.setattr(observer, 'redis_stats', lambda: {})
    counter = {'queries': 10}
    monkeypatch.setattr(observer, 'unbound_stats', lambda path: {'total.num.queries': counter['queries'], 'total.num.cachehits': 0, 'total.num.cachemiss': counter['queries'], 'time.up': counter['queries']})
    first = observer.collect()
    counter['queries'] = 20
    second = observer.collect(first)
    assert second['sampled_at'] < first['sampled_at']
    assert second['published_at'] == 901 and first['published_at'] == 1001
    assert second['layers']['recursive']['qps'] == 2
    assert second['layers']['recursive']['window_seconds'] == 5

def test_cache_ratios_use_process_counts_and_bound_expired_reuse():
    counters = {"total.num.cachehits": 73, "total.num.cachemiss": 9933, "total.num.expired": 5669}
    ratios = observer.cache_ratios(counters)
    assert ratios == {"cumulative_hit_ratio": .0073, "expired_reuse_ratio": 5669 / 10006,
                      "effective_hit_ratio": 5742 / 10006}
    for bad in (None, True, "1", -1, float("nan"), float("inf"), .5, 2**64):
        assert all(v is None for v in observer.cache_ratios({**counters, "total.num.cachemiss": bad}).values())
        ratios = observer.cache_ratios({**counters, "total.num.expired": bad})
        assert ratios["expired_reuse_ratio"] is None and ratios["effective_hit_ratio"] == .0073
    zero = observer.cache_ratios({**counters, "total.num.expired": 0})
    assert zero["expired_reuse_ratio"] == 0 and zero["effective_hit_ratio"] == 73 / 10006
    counters["total.num.expired"] = 10007
    assert observer.cache_ratios(counters)["effective_hit_ratio"] == 1
    assert observer.cache_ratios(counters)["expired_reuse_ratio"] == 1
    counters.pop("total.num.expired")
    assert observer.cache_ratios(counters)["effective_hit_ratio"] == .0073
    assert all(v is None for v in observer.cache_ratios(dict.fromkeys(counters, 0)).values())


def test_collect_public_dns_fields(tmp_path, monkeypatch):
    monkeypatch.setattr(observer, "RUN_DIR", tmp_path)
    monkeypatch.setattr(observer, "process_status", lambda: {})
    monkeypatch.setattr(observer, "redis_stats", lambda: {})
    assert observer.collect()["dns"]["socks_enabled"] is None
    for mode, proxy, enabled in [("yes", "IP:PORT", False), ("yes", "@192.0.2.4:1080", True),
                                 ("no", "192.0.2.4:1080", False)]:
        (tmp_path / "core-env.json").write_text(json.dumps({
            "CNAUTO": mode, "SOCKS5": proxy, "SERVER_IP": "2001:db8::1", "SUITE_DNS_PORT": "15453"}))
        sample = observer.collect()
        assert sample["dns"]["advertised_ip"] == "2001:db8::1"
        assert sample["dns"]["configured_port"] == 15453
        assert sample["dns"]["socks_enabled"] is enabled and proxy not in json.dumps(sample)
        assert sample["layers"]["recursive"]["effective_hit_ratio"] is None
    assert observer.advertised_ip("192.0.2.1") == "192.0.2.1"
    for bad in ("", None, 123, "none", "0.0.0.0", "::", "::1", "127.0.0.2", "::ffff:127.0.0.1",
                "ff02::1", "224.0.0.1", "255.255.255.255", "fe80::1%eth0", "192.0.2.3:53"):
        assert observer.advertised_ip(bad) is None


def test_runtime_cache_and_listener_diagnostics(tmp_path, monkeypatch):
    monkeypatch.setattr(observer, "RUN_DIR", tmp_path)
    assert observer.compatibility_templates() == []
    (tmp_path / "bootstrap-meta.json").write_text('{"compatibility_templates":["redis.conf","/private","redis.conf"]}')
    assert observer.compatibility_templates() == ["redis.conf"]
    assert observer.cumulative_hit_ratio({}) is None
    counters = {"total.num.cachehits": 0, "total.num.cachemiss": 0}
    assert observer.cumulative_hit_ratio(counters) is None
    counters.update({"total.num.cachehits": 7, "total.num.cachemiss": 3})
    assert observer.cumulative_hit_ratio(counters) == .7
    states = {"unbound-forward": {"statename": "RUNNING"}}
    endpoint = {"transport": "udp", "address": "192.0.2.1", "port": 5304}
    listener = {"available": True, "endpoints": [endpoint]}
    dns = {"mode": "automatic", "listeners": {"unbound-forward": listener}}
    warning = observer.forward_listener_warning
    assert warning(dns, states, {}) == {"code": "missing_loopback_udp", "port": 5304}
    assert warning(dns, {}, {}) is None and warning(dict(dns, mode="manual"), states, {}) is None
    endpoint["address"] = "::"
    assert warning(dns, states, {}) == {"code": "missing_loopback_udp", "port": 5304}
    listener["endpoints"].append(dict(endpoint, address="127.0.0.1"))
    assert warning(dns, states, {}) is None
    listener["endpoints"] = [endpoint]
    for address in ("127.0.0.1", "0.0.0.0"):
        endpoint["address"] = address
        assert warning(dns, states, {}) is None
        assert warning(dns, states, {"INTERNAL_PORT_BASE": "15301"})["port"] == 15304
    listener.update(available=False, endpoints=[])
    assert warning(dns, states, {}) is None
