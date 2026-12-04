import json
import os
import time
import pytest
import server
from api_v1 import instance_identity, metric_values
from api_schema import openapi_document
from test_integrated_api import client, AUTH

READ = {"Authorization": "Bearer external-observer"}


@pytest.fixture(autouse=True)
def observer(monkeypatch):
    monkeypatch.setenv("SUITE_READ_TOKEN", "external-observer")


def test_instance_is_stable_across_requests_and_state_isolation(client, monkeypatch, tmp_path):
    api, _, state = client
    first = api.get("/api/v1/instance", headers=READ)
    assert first.status_code == 200
    identity = first.get_json()["data"]["id"]
    assert (state / "instance.sqlite").exists()
    assert api.get("/api/v1/instance", headers=AUTH).get_json()["data"]["id"] == identity
    monkeypatch.setattr(server, "STATE_DIR", tmp_path / "another-state")
    assert api.get('/api/v1/instance', headers=READ).status_code == 403
    from browser_auth import set_external_api
    set_external_api(server.STATE_DIR, True)
    assert api.get("/api/v1/instance", headers=READ).get_json()["data"]["id"] != identity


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


@pytest.mark.parametrize("path,method", [("/status", "get"), ("/env", "get"), ("/file/custom_env.ini", "get"),
    ("/file/custom_env.ini", "put"), ("/config/apply-plan", "get"), ("/maintenance/tasks", "get"),
    ("/maintenance/tasks", "post"), ("/history/custom_env.ini", "get"),
    ("/history/custom_env.ini/1", "get"), ("/history/custom_env.ini/1/restore", "post"), ("/core-logs/redis", "get")])
def test_observer_cannot_read_sensitive_resources_or_write(client, path, method):
    response = getattr(client[0], method)("/api/v1" + path, headers=READ, json={"content": 'VALUE="bad"\n'})
    assert response.status_code == 403
    assert response.get_json()["error"]["code"] == "FORBIDDEN"


def test_observer_cannot_authorize_legacy_endpoints(client):
    for path in ("/api/status", "/api/file/custom_env.ini", "/api/capabilities"):
        assert client[0].get(path, headers=READ).status_code == 401


def test_auth_unknown_route_and_request_tracing(client):
    api = client[0]
    response = api.get("/api/v1/instance")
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


def test_new_and_legacy_config_routes_share_history_and_validation(client):
    api, data, _ = client
    result = api.put("/api/v1/file/custom_env.ini", headers=AUTH, json={"content": 'VALUE="v1"\n'})
    assert result.status_code == 200
    assert result.get_json()["data"]["verified"] is False
    assert api.get("/api/file/custom_env.ini", headers=AUTH).get_json()["content"] == 'VALUE="v1"\n'
    revision = api.get("/api/v1/history/custom_env.ini", headers=AUTH).get_json()["data"]["revisions"][0]
    assert revision["reason"] == "saved"
    invalid = api.put("/api/v1/file/custom_env.ini", headers=AUTH, json={"content": "bad-format"})
    assert invalid.status_code == 400
    assert (data / "custom_env.ini").read_text() == 'VALUE="v1"\n'


def test_capabilities_are_permission_aware_and_missing_runtime_has_no_zeroes(client, monkeypatch):
    monkeypatch.setattr(server.runtime_client, "snapshot", lambda: {"available": False, "error": "observer offline"})
    monkeypatch.setattr(server.runtime_client, "manager_request", lambda *args: {"apply_custom_mod": True, "save_redis_snapshot": True})
    value = client[0].get("/api/v1/capabilities", headers=READ).get_json()["data"]
    assert value["access_role"] == "observer"
    assert not value["permissions"]["configure"]
    assert not value["features"]["config_apply"]
    response = client[0].get("/api/v1/metrics", headers=READ)
    assert response.status_code == 503
    assert "data" not in response.get_json()


def test_metrics_identify_source_and_do_not_invent_global_values(client, monkeypatch):
    now = time.time()
    sample = {"schema_version": 1, "sampled_at": now, "interval_seconds": 5,
              "layers": {"recursive": {"available": True, "comparable": True, "qps": 4.2, "cache_hit_ratio": .8},
                         "forward": {"available": False}}, "redis": {"available": True, "info": {"used_memory": 1048576}}}
    monkeypatch.setattr(server.runtime_client, "snapshot", lambda: sample)
    result = client[0].get("/api/v1/metrics", headers=READ).get_json()["data"]
    assert result["sampled_at"] == now
    assert result["metrics"][0] == {"name": "qps", "source": "unbound", "layer": "recursive", "unit": "queries/second", "value": 4.2, "available": True,
                                   "window_seconds": None, "unavailable_reason": None}
    assert result["metrics"][2]["value"] is None
    assert len(result["metrics"]) == 5
    sample["layers"]["recursive"]["qps"] = float("nan")
    assert metric_values(sample)["metrics"][0]["value"] is None


def test_observer_can_query_but_cannot_submit_tasks(client, monkeypatch):
    calls = []
    def lookup(*args):
        calls.append(args)
        return {"available": False, "rcode": "NXDOMAIN", "status": "dns_error", "answers": [], "results": []}
    monkeypatch.setattr(server.base, "_dns_lookup", lookup)
    response = client[0].post("/api/v1/dns-test", headers=READ, json={"domain": "missing.example", "record_type": "TXT"})
    assert response.status_code == 200
    assert response.get_json()["data"]["rcode"] == "NXDOMAIN"
    assert calls[0][1] == "TXT"


def _diagnostic_request(api, route, headers, target):
    path = '/api/v1/' + route
    if route == 'health-check':
        return api.get(path, headers=headers, query_string=target)
    body = {'domain': 'example.com'}
    if route == 'dns-compare':
        body['targets'] = [{'label': 'default'}, {'label': 'selected', **target}]
    else:
        body.update(target)
    return api.post(path, headers=headers, json=body)


@pytest.mark.parametrize('route', ['dns-test', 'dns-compare', 'health-check'])
@pytest.mark.parametrize('target', [{'server': '192.0.2.53'}, {'server': '10.9.8.7'}, {'port': 5353}])
def test_observer_cannot_choose_other_diagnostic_targets(client, monkeypatch, route, target):
    monkeypatch.setattr(server.base, 'DNS_TEST_SERVER', '127.0.0.1')
    monkeypatch.setattr(server.base, 'DNS_TEST_PORT', 53)
    monkeypatch.setattr(server.base, '_dns_lookup', lambda *_: pytest.fail('Diagnostic was dispatched'))
    result = _diagnostic_request(client[0], route, READ, target)
    assert result.status_code == 403
    assert result.get_json()['error']['code'] == 'FORBIDDEN'


@pytest.mark.parametrize('route', ['dns-test', 'dns-compare', 'health-check'])
@pytest.mark.parametrize('target', [{}, {'server': '0:0:0:0:0:0:0:1', 'port': '5353'}])
def test_observer_can_use_the_advertised_diagnostic_target(client, monkeypatch, route, target):
    monkeypatch.setattr(server.base, 'DNS_TEST_SERVER', '::1')
    monkeypatch.delenv('DNS_TEST_PORT', raising=False)
    monkeypatch.delenv('SUITE_DNS_PORT', raising=False)
    monkeypatch.setattr(server, 'boot_env', lambda: {'CNAUTO': 'no', 'DNSPORT': '5353'})
    calls = []

    def lookup(_domain, _record, host, port, *_):
        calls.append((host, port))
        return {'available': True}

    monkeypatch.setattr(server.base, '_dns_lookup', lookup)
    api = client[0]
    caps = api.get('/api/v1/capabilities', headers=READ).get_json()['data']
    assert caps['dns_defaults'] == {'server': '::1', 'port': 5353}
    result = _diagnostic_request(api, route, READ, target)
    assert result.status_code == 200
    assert calls and all(port == 5353 and host in ('::1', '0:0:0:0:0:0:0:1') for host, port in calls)


def test_spec_routes_match_and_are_tool_consumable(client):
    response = client[0].get("/api/v1/openapi.json", headers=READ)
    doc = response.get_json()
    assert doc["openapi"] == "3.1.0"
    assert "data" not in doc
    actual = {(str(rule).replace("/api/v1", ""), method) for rule in server.app.url_map.iter_rules()
              if rule.endpoint.startswith("v1.") for method in rule.methods - {"HEAD", "OPTIONS"}}
    import re
    normalized = {(re.sub(r"<(?:int:)?(\w+)>", r"{\1}", route), method.lower()) for route, method in actual}
    assert normalized == {(route, method) for route, methods in doc["paths"].items() for method in methods}
    json.dumps(openapi_document("test"), allow_nan=False)
