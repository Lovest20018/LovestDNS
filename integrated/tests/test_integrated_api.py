from pathlib import Path
import json
import os
import struct
import sqlite3
import threading

import pytest
from werkzeug.exceptions import NotFound
import server
from history import History
from runtime.locking import CONFIG_FILES, CORE_RELOAD, DNS_FILTER, REDIS_SNAPSHOT, maintenance_locks

from browser_auth import COOKIE, database, session_digest

AUTH = {"X-CSRF-Token": "fixture-csrf"}


def sign_in(api, state):
    # Seed only this temporary database. Login and rotation have separate HTTP tests.
    with database(state) as db:
        db.execute("INSERT OR IGNORE INTO admin VALUES(1, 'fixture', 0)")
        db.execute("INSERT OR REPLACE INTO sessions VALUES(?, ?, ?, 0)",
                   (session_digest("fixture-session"), AUTH["X-CSRF-Token"], 4102444800))
    api.set_cookie(COOKIE, "fixture-session")


@pytest.fixture
def anonymous(monkeypatch, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    state = tmp_path / "state"
    monkeypatch.setattr(server.base, "DATA_DIR", str(data))
    monkeypatch.setattr(server, "history", History(state))
    monkeypatch.setattr(server, "STATE_DIR", state)
    monkeypatch.setattr(server, "RUN_DIR", tmp_path / "run")
    server.app.config["TESTING"] = True
    with server.app.test_client() as value:
        yield value, data, state


@pytest.fixture
def client(anonymous):
    sign_in(anonymous[0], anonymous[2])
    return anonymous


@pytest.mark.parametrize("route", ["/api/v1/capabilities", "/api/v1/runtime", "/api/v1/history/custom_env.ini", "/api/v1/core-logs/redis"])
def test_integrated_routes_require_auth(anonymous, route):
    assert anonymous[0].get(route).status_code == 401


def test_missing_runtime_disables_runtime_feature(client, monkeypatch):
    monkeypatch.setattr(server.runtime_client, "snapshot", lambda: {"available": False, "error": "missing"})
    result = client[0].get("/api/v1/capabilities", headers=AUTH).get_json()['data']
    assert result["edition"] == "integrated"
    assert result["features"]["runtime_snapshot"] is False
    assert result["features"]["config_apply"] is False
    assert client[0].get("/api/v1/runtime", headers=AUTH).status_code == 503


def test_worker_degradation_is_visible_without_marking_dns_failed(client, monkeypatch):
    monkeypatch.setattr(server.runtime_client, 'manager_request', lambda *args: {'apply_custom_mod': False, 'save_redis_snapshot': False, 'restart_dns_core': False, 'worker': {'available': False, 'phase': 'result_unconfirmed'}})
    value = client[0].get('/api/v1/capabilities', headers=AUTH).get_json()['data']
    assert value['maintenance'] == {'available': False, 'phase': 'result_unconfirmed'}
    assert value['features']['redis_snapshot'] is False


def test_status_keeps_saved_overrides_distinct_from_running_environment(client):
    api, data, _ = client
    server.RUN_DIR.mkdir()
    (server.RUN_DIR / 'core-env.json').write_text(json.dumps({'CNAUTO': 'yes', 'IPV6': 'raw', 'UPDATE': 'weekly', 'PRIVATE_TOKEN': 'never-expose'}))
    (data / 'custom_env.ini').write_text('CNAUTO="no"\nIPV6="no"\n')
    status = api.get('/api/v1/status', headers=AUTH).get_json()['data']
    assert status['env'] == {'CNAUTO': 'yes', 'IPV6': 'raw', 'UPDATE': 'weekly'}
    assert api.get('/api/v1/env', headers=AUTH).get_json()['data']['CNAUTO'] == 'no'
    result = api.put('/api/v1/file/custom_env.ini', headers=AUTH, json={'content': 'CNAUTO="no"\n'}).get_json()['data']
    assert result['requires_restart'] is True and result['verified'] is False
    assert result['watched_now'] is False


def test_bootstrap_logs_redact_sensitive_values_from_captured_runtime(client):
    api, _, state = client
    server.RUN_DIR.mkdir()
    (server.RUN_DIR / 'core-env.json').write_text('{"CUSTOM_TOKEN":"core-secret-value"}')
    (state / 'logs').mkdir(parents=True)
    (state / 'logs/bootstrap.log').write_text('initializing core-secret-value\n')
    result = api.get('/api/v1/core-logs/bootstrap', headers=AUTH).get_json()['data']
    assert result['lines'] == ['initializing ***']


def test_history_records_original_save_and_validated_restore(client):
    api, data, state = client
    original = 'CNAUTO="yes"\n'
    (data / "custom_env.ini").write_text(original)
    result = api.put("/api/v1/file/custom_env.ini", json={"content": 'CNAUTO="no"\n'}, headers=AUTH)
    assert result.status_code == 200
    revisions = api.get("/api/v1/history/custom_env.ini", headers=AUTH).get_json()['data']["revisions"]
    assert len(revisions) == 2
    first = revisions[-1]["id"]
    restored = api.post(f"/api/v1/history/custom_env.ini/{first}/restore", headers=AUTH)
    assert restored.status_code == 200
    assert (data / "custom_env.ini").read_text() == original
    assert (state / "config-history.sqlite").exists()
    assert not (data / "config-history.sqlite").exists()
    assert restored.get_json()["data"]["verified"] is False


def test_restore_revalidates_legacy_content(client):
    api, data, _ = client
    (data / "custom_env.ini").write_text("invalid old format")
    assert api.put("/api/v1/file/custom_env.ini", json={"content": 'CNAUTO="yes"\n'}, headers=AUTH).status_code == 200
    revision = api.get("/api/v1/history/custom_env.ini", headers=AUTH).get_json()['data']["revisions"][-1]["id"]
    assert api.post(f"/api/v1/history/custom_env.ini/{revision}/restore", headers=AUTH).status_code == 400
    assert (data / "custom_env.ini").read_text() == 'CNAUTO="yes"\n'


def test_history_is_bounded_and_filename_scoped(client):
    api, _, _ = client
    for i in range(25):
        assert api.put("/api/v1/file/custom_env.ini", json={"content": f'VALUE="{i}"\n'}, headers=AUTH).status_code == 200
    revisions = api.get("/api/v1/history/custom_env.ini", headers=AUTH).get_json()['data']["revisions"]
    assert len(revisions) == 20
    assert api.get(f'/api/v1/history/custom_mod.yaml/{revisions[0]["id"]}', headers=AUTH).status_code == 404
    assert api.get("/api/v1/history/redis_dns_v2.rdb", headers=AUTH).status_code == 403


@pytest.mark.parametrize("domains", [(REDIS_SNAPSHOT,), (CORE_RELOAD, DNS_FILTER)])
def test_unrelated_maintenance_does_not_block_config_reads_or_writes(client, domains):
    api, data, state = client
    filename = "custom_env.ini"
    (data / filename).write_bytes(b'VALUE="old"\r\n')
    path = f"/api/v1/file/{filename}"
    with maintenance_locks(state, *domains):
        read = api.get(path, headers=AUTH)
        assert read.status_code == 200
        value = read.get_json()["data"]
        assert value["content"] == 'VALUE="old"\n'
        assert read.get_etag() == (server.file_revision(b'VALUE="old"\r\n'), False)
        save = api.put(path, json={"content": 'VALUE="new"\n', "expected_revision": value["revision"]}, headers=AUTH)
        assert save.status_code == 200


def test_file_read_uses_published_bytes_while_config_write_has_a_pending_intent(client):
    api, data, state = client
    filename = "custom_env.ini"
    original = b'VALUE="old"\n'
    (data / filename).write_bytes(original)
    with maintenance_locks(state, CONFIG_FILES):
        server.history.prepare_write(filename, original, b'VALUE="new"\n')
        read = api.get(f"/api/v1/file/{filename}", headers=AUTH)
        assert read.status_code == 200
        assert read.get_json()["data"]["content"] == original.decode()
        assert read.get_etag() == (server.file_revision(original), False)
        assert server.history.has_pending(filename)


def test_file_route_has_bounded_reader(client, monkeypatch):
    api, data, _ = client
    filename = 'custom_env.ini'
    target = data / filename
    versioned = f'/api/v1/file/{filename}'
    assert api.get(f'/api/file/{filename}').status_code == 404

    target.write_bytes(b'VALUE="old"\r\n')
    new = api.get(versioned, headers=AUTH)
    assert new.status_code == 200
    assert new.get_etag() == (server.file_revision(target.read_bytes()), False)

    target.write_bytes(b'#' * (server.base.FILE_SIZE_LIMITS[filename] + 1))
    original_open = Path.open

    def reject_oversized_read(path, *args, **kwargs):
        assert path != target, 'Oversized configuration must be rejected before reading'
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'open', reject_oversized_read)
    new = api.get(versioned, headers=AUTH)
    assert new.status_code == 413
    assert new.get_json()['error']['message'] == 'File too large'


def test_history_failure_prevents_configuration_write(client, monkeypatch):
    api, data, _ = client
    target = data / "custom_env.ini"
    target.write_text('VALUE="old"\n')
    def fail(*args):
        raise OSError("disk full")
    monkeypatch.setattr(server.history, "connection", fail)
    response = api.put("/api/v1/file/custom_env.ini", json={"content": 'VALUE="new"\n'}, headers=AUTH)
    assert response.status_code == 500
    assert target.read_text() == 'VALUE="old"\n'


@pytest.mark.parametrize("stage", ["record", "prune", "commit"])
def test_post_write_failure_keeps_durable_recovery(client, monkeypatch, stage):
    from contextlib import contextmanager
    api, data, state = client
    target = data / "custom_env.ini"
    target.write_bytes(b'VALUE="old"\n')
    original = getattr(server.history, "write_lock" if stage == "commit" else stage)
    if stage == "commit":
        calls = 0
        @contextmanager
        def failing_commit():
            nonlocal calls
            calls += 1
            with original() as db:
                yield db
                if calls == 3:  # recovery, intent commit, final commit
                    raise sqlite3.OperationalError("commit failed")
        monkeypatch.setattr(server.history, "write_lock", failing_commit)
    else:
        def fail(*args):
            raise sqlite3.OperationalError("history full")
        monkeypatch.setattr(server.history, stage, fail)
    response = api.put("/api/v1/file/custom_env.ini", json={"content": 'VALUE="new"\n'}, headers=AUTH)
    assert response.status_code == 503
    assert target.read_bytes() == b'VALUE="new"\n'
    with sqlite3.connect(state / "config-history.sqlite") as db:
        assert db.execute("SELECT COUNT(*) FROM write_intents").fetchone()[0] == 1
    monkeypatch.setattr(server.history, "write_lock" if stage == "commit" else stage, original)
    # Reopening history reconciles the persisted file without replaying a write.
    revisions = api.get("/api/v1/history/custom_env.ini", headers=AUTH).get_json()['data']["revisions"]
    assert len(revisions) == 2
    assert target.read_bytes() == b'VALUE="new"\n'


def test_interrupted_write_preserves_external_edit_and_candidate(client):
    api, data, _ = client
    target = data / "custom_env.ini"
    server.history.prepare_write("custom_env.ini", b"", b'VALUE="candidate"\n')
    target.write_bytes(b'VALUE="external"\n')
    revisions = api.get("/api/v1/history/custom_env.ini", headers=AUTH).get_json()['data']["revisions"]
    assert {r["reason"] for r in revisions} == {"before_save", "unconfirmed_candidate", "recovered_external"}
    assert target.read_bytes() == b'VALUE="external"\n'


def test_external_reversion_after_save_keeps_unconfirmed_candidate(client, monkeypatch):
    api, data, _ = client
    target = data / "custom_env.ini"
    original, candidate = b'VALUE="old"\n', 'VALUE="candidate"\n'
    target.write_bytes(original)
    write = server._original_write

    def write_then_revert(*args):
        result = write(*args)
        assert result[0]
        target.write_bytes(original)
        return result

    monkeypatch.setattr(server, '_original_write', write_then_revert)
    revision = api.get('/api/v1/file/custom_env.ini', headers=AUTH).get_json()['data']['revision']
    response = api.put('/api/v1/file/custom_env.ini', headers=AUTH,
                       json={'content': candidate, 'expected_revision': revision})
    assert response.status_code == 503
    assert response.get_json()['error']['code'] == 'SAVE_UNCONFIRMED'
    assert target.read_bytes() == original
    revisions = api.get('/api/v1/history/custom_env.ini', headers=AUTH).get_json()['data']['revisions']
    pending = next(row for row in revisions if row['reason'] == 'unconfirmed_candidate')
    recovered = api.get(f'/api/v1/history/custom_env.ini/{pending["id"]}', headers=AUTH).get_json()['data']
    assert recovered['content'] == candidate
    assert not server.history.has_pending('custom_env.ini')


@pytest.mark.parametrize('original', [None, b'', b'VALUE="old"\n'])
def test_lazy_recovery_retains_candidate_when_disk_matches_original(client, original):
    api, data, _ = client
    target = data / 'custom_env.ini'
    if original is not None:
        target.write_bytes(original)
    candidate = b'VALUE="candidate"\n'
    server.history.prepare_write('custom_env.ini', original, candidate)
    revisions = api.get('/api/v1/history/custom_env.ini', headers=AUTH).get_json()['data']['revisions']
    pending = next(row for row in revisions if row['reason'] == 'unconfirmed_candidate')
    assert server.history.read('custom_env.ini', pending['id']) == candidate.decode()
    assert (target.read_bytes() if target.exists() else None) == original
    assert not server.history.has_pending('custom_env.ini')


def test_failed_write_restores_empty_original(client):
    target = client[1] / "custom_env.ini"
    target.write_bytes(b"partial")
    server.base._restore_failed_write(str(target), True, b"", True)
    assert target.read_bytes() == b""


def test_v1_unconfirmed_save_has_distinct_error_code(client, monkeypatch):
    def fail(*args):
        raise sqlite3.OperationalError('full')
    monkeypatch.setattr(server.history, 'prune', fail)
    response = client[0].put('/api/v1/file/custom_env.ini', json={'content': 'VALUE="new"\n'}, headers=AUTH)
    assert response.status_code == 503
    assert response.get_json()['error']['code'] == 'SAVE_UNCONFIRMED'
    assert response.headers['X-Request-ID']


def test_legacy_file_over_limit_is_not_silently_truncated(client):
    api, data, _ = client
    original = b"#" * (256 * 1024 + 1)
    (data / "custom_env.ini").write_bytes(original)
    assert api.put("/api/v1/file/custom_env.ini", json={"content": 'VALUE="new"\n'}, headers=AUTH).status_code == 500
    assert (data / "custom_env.ini").read_bytes() == original


def test_startup_conditions_use_captured_environment(client, monkeypatch):
    monkeypatch.setattr(server, "boot_env", lambda: {"CNAUTO": "no"})
    response = client[0].put("/api/v1/file/custom_env.ini", json={"content": 'CNAUTO="yes"\n'}, headers=AUTH)
    assert response.get_json()["data"]["watched_now"] is False


def test_nonstandard_recursive_port_is_discovered(client, monkeypatch):
    monkeypatch.setattr(server, "boot_env", lambda: {"CNAUTO": "no", "DNSPORT": "5353"})
    result = client[0].get("/api/v1/capabilities", headers=AUTH).get_json()['data']
    assert result["dns_defaults"]["port"] == 5353


def test_logs_bounded_and_token_redacted(client, monkeypatch):
    api, _, state = client
    (state / "logs").mkdir(parents=True)
    (state / "logs/redis.log").write_text("line\n" * 500 + "token=secret-test\n")
    monkeypatch.setenv("WEB_UI_TOKEN", "secret-test")
    result = api.get("/api/v1/core-logs/redis", headers=AUTH).get_json()['data']
    assert len(result["lines"]) == 200
    assert result["lines"][-1] == "token=***"
    assert api.get("/api/core-logs/other", headers=AUTH).status_code == 404


def test_dns_api_includes_debug_without_changing_rcode(client, monkeypatch):
    def exchange(query, *args):
        text = b"From: recursive"
        extra = server.base._encode_dns_name("1.addinfo.paopaodns") + struct.pack("!HHIH", 16, 1, 0, len(text) + 1) + bytes([len(text)]) + text
        return struct.pack("!HHHHHH", int.from_bytes(query[:2], "big"), 0x8183, 1, 0, 0, 1) + query[12:] + extra
    monkeypatch.setattr(server.base, "_exchange_dns", exchange)
    result = client[0].post("/api/v1/dns-test", json={"domain": "example.com", "record_type": "TXT"}, headers=AUTH).get_json()['data']
    assert result["rcode"] == "NXDOMAIN"
    assert result["available"] is False
    assert result["debug"][0]["value"] == "From: recursive"


@pytest.mark.parametrize('host', ['169.254.169.254', 'fe80::a%2', '::ffff:169.254.1.1', '0.0.0.0', '::'])
def test_diagnostics_reject_unsafe_literal_targets(client, monkeypatch, host):
    def unexpected(*_):
        pytest.fail('Invalid DNS target reached the socket layer')

    monkeypatch.setattr(server.socket, 'getaddrinfo', unexpected)
    monkeypatch.setattr(server.socket, 'socket', unexpected)
    response = client[0].post('/api/v1/dns-test', json={'domain': 'example.com', 'server': host}, headers=AUTH)
    assert response.status_code == 400


def test_diagnostics_reject_hostnames_with_any_unsafe_resolved_address(client, monkeypatch):
    family, kind = server.socket.AF_INET, server.socket.SOCK_DGRAM
    monkeypatch.setattr(server.socket, 'getaddrinfo', lambda *_: [
        (family, kind, 0, '', ('192.168.1.2', 53)), (family, kind, 0, '', ('169.254.169.254', 53))])
    monkeypatch.setattr(server.socket, 'socket', lambda *_: pytest.fail('Unsafe resolution was dialed'))
    response = client[0].post('/api/v1/dns-compare', headers=AUTH, json={
        'domain': 'example.com', 'targets': [{'server': 'mixed.example.test'}]})
    assert response.status_code == 400 and response.get_json()['error']['code'] == 'INVALID_ARGUMENT'


def test_diagnostics_resolver_timeout_keeps_stalled_lookups_bounded(client, monkeypatch):
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    calls = []

    def resolve(host, *_):
        calls.append(host)
        entered.set()
        try:
            assert release.wait(3)
            return []
        finally:
            finished.set()

    monkeypatch.setattr(server, 'DNS_RESOLUTION_TIMEOUT', .05)
    monkeypatch.setattr(server, 'DNS_RESOLUTION_SLOTS', threading.BoundedSemaphore(1))
    monkeypatch.setattr(server.socket, 'getaddrinfo', resolve)
    try:
        for host in ('slow.example.test', 'other.example.test'):
            response = client[0].post('/api/v1/dns-test', headers=AUTH, json={'domain': 'example.com', 'server': host})
            assert response.status_code == 200 and response.get_json()['data']['status'] == 'timeout'
        assert entered.is_set() and not finished.is_set()
        assert calls == ['slow.example.test']
    finally:
        release.set()
        assert finished.wait(2)


@pytest.mark.parametrize(('host', 'address'), [('resolver.example.test', '192.168.1.2'),
                                              ('192.0.2.54', '192.0.2.54'), ('127.0.0.1', '127.0.0.1')])
def test_diagnostics_connect_to_validated_addresses(client, monkeypatch, host, address):
    resolved, connected = [], []

    def resolve(name, port, _family, kind):
        resolved.append(name)
        return [(server.socket.AF_INET, kind, 0, '', (address, port))]

    class DnsSocket:
        def __init__(self, *_):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def settimeout(self, timeout):
            assert 0 < timeout <= server.base.DNS_TEST_TIMEOUT

        def connect(self, target):
            connected.append(target)

        def send(self, query):
            self.query = query

        def recv(self, _size):
            return self.query[:2] + b'\x81\x83' + self.query[4:]

    monkeypatch.setattr(server.socket, 'getaddrinfo', resolve)
    monkeypatch.setattr(server.socket, 'socket', DnsSocket)
    response = client[0].post('/api/v1/dns-test', headers=AUTH, json={
        'domain': 'example.com', 'server': host, 'port': 5300})
    assert response.status_code == 200
    assert response.get_json()['data']['rcode'] == 'NXDOMAIN'
    assert resolved == ([host] if host != address else [])
    assert connected == [(address, 5300)]


def test_spa_rejects_traversal_before_probing_and_sets_security_headers(client, tmp_path, monkeypatch):
    static = tmp_path / 'dist'
    static.mkdir()
    (static / 'index.html').write_text('console')
    (static / 'app.js').write_text('asset')
    (tmp_path / 'outside.txt').write_text('outside')
    monkeypatch.setattr(server.app, 'static_folder', str(static))
    exists = os.path.exists

    def guarded_exists(path):
        if isinstance(path, (str, bytes, os.PathLike)):
            assert '..' not in Path(os.fsdecode(path)).parts
        return exists(path)

    monkeypatch.setattr(os.path, 'exists', guarded_exists)
    with server.app.test_request_context():
        serve = server.app.view_functions['serve_spa']
        for path in ('../outside.txt', '../absent.txt'):
            with pytest.raises(NotFound):
                serve(path)

    api = client[0]
    for path, status, body in (('/app.js', 200, b'asset'), ('/', 200, b'console'),
                               ('/%2e%2e/outside.txt', 404, None), ('/%2e%2e/absent.txt', 404, None),
                               ('/api/v1/instance', 200, None), ('/auth/session', 200, None)):
        response = api.get(path)
        assert response.status_code == status, path
        if body is not None:
            assert response.data == body
        assert response.headers['X-Content-Type-Options'] == 'nosniff'
        assert response.headers['X-Frame-Options'] == 'DENY'


def test_core_logs_reject_symlink_before_reading(client, tmp_path, monkeypatch):
    api, _, state = client
    secret = tmp_path / 'private.txt'
    secret.write_text('private fixture data')
    path = state / 'logs/redis.log'
    path.parent.mkdir()
    try:
        path.symlink_to(secret)
    except OSError as exc:
        if os.name != 'nt' or exc.winerror != 1314:
            raise
        # Emulate symlink metadata on Windows runners without link privileges.
        path.write_bytes(secret.read_bytes())
        is_symlink = Path.is_symlink
        monkeypatch.setattr(Path, 'is_symlink', lambda entry: entry == path or is_symlink(entry))

    opened = Path.open

    def guarded_open(entry, *args, **kwargs):
        assert entry != path
        return opened(entry, *args, **kwargs)

    monkeypatch.setattr(Path, 'open', guarded_open)
    response = api.get('/api/v1/core-logs/redis', headers=AUTH)
    assert response.status_code == 200
    assert response.get_json()['data']['lines'] == []
    assert response.get_json()['data']['error'] == '日志尚不可用'
