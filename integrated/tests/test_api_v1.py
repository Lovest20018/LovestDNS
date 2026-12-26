import json
import os
import time
import pytest
import server
from api_v1 import instance_identity, metric_values
from test_integrated_api import anonymous, client, AUTH

def test_instance_is_stable_across_requests_and_state_isolation(client, monkeypatch, tmp_path):
    api, _, state = client
    first = api.get("/api/v1/instance", headers=AUTH)
    assert first.status_code == 200
    identity = first.get_json()["data"]["id"]
    assert (state / "instance.sqlite").exists()
    assert api.get("/api/v1/instance", headers=AUTH).get_json()["data"]["id"] == identity
    monkeypatch.setattr(server, "STATE_DIR", tmp_path / "another-state")
    assert api.get('/api/v1/instance').status_code == 401
    assert instance_identity(server.STATE_DIR) != identity
    assert first.get_json()["data"]["kind"] == "lovestdns"


@pytest.mark.parametrize("replacement", [False, True])
def test_instance_identity_cache_is_invalidated_by_a_missing_or_replaced_database(tmp_path, sqlite_trace, replacement):
    state = tmp_path / "state"
    path = state / "instance.sqlite"
    original = instance_identity(state)
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600
    sqlite_trace.clear()
    assert instance_identity(str(state)) == original
    assert sqlite_trace == []

    if replacement:
        other = tmp_path / "other"
        expected = instance_identity(other)
        (other / path.name).replace(path)
        assert instance_identity(state) == expected
    else:
        path.unlink()
        assert instance_identity(state) != original


def test_instance_identity_rejects_an_inode_cached_at_a_symlink_path(tmp_path, file_symlink):
    instance_identity(tmp_path)
    path = tmp_path / "instance.sqlite"
    target = tmp_path / "other.sqlite"
    path.rename(target)
    file_symlink(path, target)
    with pytest.raises(ValueError, match="symlink"):
        instance_identity(tmp_path)


@pytest.mark.parametrize("path", ["/api/v1/openapi.json", "/api/v1/gateway/config",
                                  "/api/v1/gateway/summary", "/auth/external-api", "/api/status"])
def test_retired_paths_return_404_even_with_old_state(anonymous, path):
    api, _, state = anonymous
    state.mkdir(exist_ok=True)
    (state / 'gateway-integration.json').write_text('invalid stale data')
    assert api.get(path).status_code == 404
    from test_integrated_api import sign_in
    sign_in(api, state)
    assert api.get(path).status_code == 404
    assert api.get('/api/v1/capabilities').status_code == 200


def test_auth_unknown_route_and_request_tracing(client):
    api = client[0]
    response = server.app.test_client().get("/api/v1/instance")
    assert response.status_code == 401
    assert response.get_json()["meta"]["request_id"] == response.headers["X-Request-ID"]
    response = api.get("/api/v1/instance", headers={**AUTH, "X-Request-ID": "external-check-123"})
    assert response.get_json()["meta"] == {"api_version": "1", "request_id": "external-check-123"}
    assert response.headers["Cache-Control"] == "no-store"
    assert api.get("/api/v1/not-a-route", headers=AUTH).get_json()["error"]["code"] == "NOT_FOUND"


def test_invalid_json_and_wrong_content_type_use_envelope(client):
    api = client[0]
    response = api.put("/api/v1/file/custom_env.ini", headers={**AUTH, "Content-Type": "application/json"}, data="{")
    assert response.status_code == 400
    assert response.get_json()["error"]["code"] == "INVALID_ARGUMENT"
    response = api.put("/api/v1/file/custom_env.ini", headers=AUTH, data="content=text")
    assert response.status_code == 415
    assert response.get_json()["error"]["code"] == "UNSUPPORTED_MEDIA_TYPE"


def test_config_route_preserves_history_and_validation(client):
    api, data, _ = client
    result = api.put("/api/v1/file/custom_env.ini", headers=AUTH, json={"content": 'VALUE="v1"\n'})
    assert result.status_code == 200
    assert result.get_json()["data"]["verified"] is False
    assert api.get("/api/v1/file/custom_env.ini", headers=AUTH).get_json()["data"]["content"] == 'VALUE="v1"\n'
    revision = api.get("/api/v1/history/custom_env.ini", headers=AUTH).get_json()["data"]["revisions"][0]
    assert revision["reason"] == "saved"
    invalid = api.put("/api/v1/file/custom_env.ini", headers=AUTH, json={"content": "bad-format"})
    assert invalid.status_code == 400
    for key in ("INTERNAL_PORT_BASE", "PYTHONPATH", "WEB_PORT"):
        invalid = api.put("/api/v1/file/custom_env.ini", headers=AUTH, json={"content": f'{key}="6301"'})
        assert invalid.status_code == 400
    assert (data / "custom_env.ini").read_text() == 'VALUE="v1"\n'


def test_capabilities_are_native_and_missing_runtime_has_no_zeroes(client, monkeypatch):
    monkeypatch.setattr(server.runtime_client, "snapshot", lambda: {"available": False, "error": "observer offline"})
    monkeypatch.setattr(server.runtime_client, "manager_request", lambda *args: {"apply_custom_mod": True, "save_redis_snapshot": True})
    value = client[0].get("/api/v1/capabilities", headers=AUTH).get_json()["data"]
    assert 'access_role' not in value and value['deployment'] == 'native'
    assert value["features"]["config_apply"]
    response = client[0].get("/api/v1/metrics", headers=AUTH)
    assert response.status_code == 503
    assert "data" not in response.get_json()


def test_metrics_identify_source_and_do_not_invent_global_values(client, monkeypatch):
    now = time.time()
    sample = {"schema_version": 1, "sampled_at": now, "interval_seconds": 5,
              "layers": {"recursive": {"available": True, "comparable": True, "qps": 4.2, "cache_hit_ratio": .8},
                         "forward": {"available": False}}, "redis": {"available": True, "info": {"used_memory": 1048576}}}
    monkeypatch.setattr(server.runtime_client, "snapshot", lambda: sample)
    result = client[0].get("/api/v1/metrics", headers=AUTH).get_json()["data"]
    assert result["sampled_at"] == now
    assert result["metrics"][0] == {"name": "qps", "source": "unbound", "layer": "recursive", "unit": "queries/second", "value": 4.2, "available": True,
                                   "window_seconds": None, "unavailable_reason": None}
    assert result["metrics"][2]["value"] is None
    assert len(result["metrics"]) == 5
    sample["layers"]["recursive"]["qps"] = float("nan")
    assert metric_values(sample)["metrics"][0]["value"] is None

def test_runtime_optional_diagnostics_are_bounded(client, monkeypatch):
    sample = {"schema_version": 1, "sampled_at": time.time(), "layers": {
        "recursive": {"cumulative_hit_ratio": .75, "effective_hit_ratio": 1, "expired_reuse_ratio": .25}, "forward": {"cumulative_hit_ratio": None}},
        "compatibility_templates": ["redis.conf"],
        "forward_listener_warning": {"code": "missing_loopback_udp", "port": 5304}}
    monkeypatch.setattr(server.runtime_client, "snapshot", lambda: sample)
    api = client[0]
    assert api.get("/api/v1/runtime", headers=AUTH).get_json()["data"]["compatibility_templates"] == ["redis.conf"]
    for patch in ({"compatibility_templates": ["/private"]}, {"forward_listener_warning": {"port": 0}},
                  {"dns": {"advertised_ip": "::1"}}, {"dns": {"socks_enabled": 0}}, {"dns": {"configured_port": 65536}},
                  {"layers": {"recursive": {"effective_hit_ratio": 1.01}}},
                  {"layers": {"recursive": {"expired_reuse_ratio": -1}}},
                  {"layers": {"forward": {"cumulative_hit_ratio": True}}}):
        monkeypatch.setattr(server.runtime_client, "snapshot", lambda: {**sample, **patch})
        assert api.get("/api/v1/runtime", headers=AUTH).status_code == 503


def test_compatibility_templates_read_only(client, monkeypatch, tmp_path):
    from runtime import resources
    api, data, _ = client
    url = '/api/v1/runtime/compatibility-templates'
    assert server.app.test_client().get(url).status_code == 401
    assert api.post(url, headers=AUTH).status_code == 405
    assert api.get(url + '?name=redis.conf').status_code == 400
    core = tmp_path / 'core'
    core.mkdir()
    monkeypatch.setenv('LOVESTDNS_HOME', str(tmp_path))
    monkeypatch.setenv('CACHE_BUDGET_MB', '4096')
    monkeypatch.setattr(server, 'installation_summary', lambda: {'control_command': '/usr/local/sbin/lovestdns-labctl'})
    monkeypatch.setattr(resources, 'memory_budget', lambda: 8192)
    snapshot = dict(schema_version=1, sampled_at=time.time(), compatibility_templates=['redis.conf', 'mosdns.yaml'],
                    redis={'available': True, 'info': {'used_memory': 1024}})
    monkeypatch.setattr(server.runtime_client, 'snapshot', lambda: snapshot)
    (core / 'redis.conf').write_text('maxmemory {MEM4}\n')
    (data / 'redis.conf').write_text('# secret\nmaxmemory 1572864000\nrequirepass secret\n')
    for root in (core, data):
        (root / 'mosdns.yaml').write_text('qtime: 3\n')
    response = api.get(url)
    assert response.status_code == 200 and b'secret' not in response.data
    item, = response.get_json()['data']['templates']
    assert item['command'] == 'sudo lovestdns-labctl templates reset redis.conf'
    assert item['semantic_diff'][:2] == [{'kind': 'remove', 'text': 'maxmemory {MEM4}'},
                                         {'kind': 'add', 'text': 'maxmemory 1572864000'}]
    assert item['redis_memory']['memory_risk'] and item['redis_memory']['recommended_budget_mb'] == 6144
    with monkeypatch.context() as patch:
        patch.setenv('REDIS_MAXMEMORY_MB', '1500')
        memory = api.get(url).get_json()['data']['templates'][0]['redis_memory']
        assert not memory['memory_risk'] and memory['recommended_budget_mb'] is None
    snapshot['redis']['info']['used_memory'] = True
    assert api.get(url).get_json()['data']['templates'][0]['redis_memory']['used_memory_bytes'] is None
    with monkeypatch.context() as patch:
        patch.setattr(type(data), 'is_symlink', lambda path: path == data / 'redis.conf')
        assert api.get(url).status_code == 503
    (data / 'redis.conf').write_bytes(b'x' * (2 * 1024**2 + 1))
    assert api.get(url).status_code == 503
    snapshot['compatibility_templates'] = ['../secret']
    assert api.get(url).status_code == 503
    snapshot['compatibility_templates'] = []
    assert api.get(url).get_json()['data']['templates'] == []


def test_template_preview_limits_and_comment_handling():
    from runtime import template_diagnostics as diagnostics
    builtin = b'# Heading\n#cnfall  - tag: foo\nqtime: 3\n'
    assert not diagnostics.semantic_diff(builtin, builtin + b'\n# extra\n')
    preview = diagnostics.semantic_diff(builtin, b'qtime: 4\n' + b'password=private\n' * 200)
    assert len(preview) == 49 and 'private' not in str(preview)
    assert {'kind': 'remove', 'text': '#cnfall  - tag: foo'} in preview
    assert {'kind': 'add', 'text': 'qtime: 4'} in preview
