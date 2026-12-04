"""Instance capabilities, maintenance tasks, runtime status and static delivery."""
import json
import os

from flask import abort, jsonify, request, send_from_directory
from werkzeug.security import safe_join
import app as base
from installation import read_object, recorded, provenance_summary
import runtime_client
from runtime.tasks import validate_submission


def build_info():
    info = read_object(os.environ.get("SUITE_BUILD_INFO", "/opt/suite/build-info.json"))
    return {**info, **{key: recorded(info.get(key)) or 'unknown' for key in ('source_commit', 'image')}}


def capabilities(server):
    current = runtime_client.snapshot()
    available = current.get("schema_version") == 1
    try:
        management = runtime_client.manager_request("capabilities")
    except (RuntimeError, ValueError):
        management = {}
    info = server.build_info()
    return jsonify({"edition": "integrated", "version": server.VERSION, "core": info,
        "installation": server.installation_summary(), "provenance": provenance_summary(info, server.app.static_folder),
        "deployment": "native" if os.environ.get("LOVESTDNS_SYSTEMD") == "1" else "container",
        "dns_defaults": {"server": base.DNS_TEST_SERVER, "port": server.diagnostic_default_port()},
        "maintenance": management.get('worker', {'available': bool(management), 'phase': 'ready' if management else 'unavailable'}),
        "features": {"dns_debug": True, "config_history": True,
                     "runtime_snapshot": available, "config_apply": management.get("apply_custom_mod") is True,
                     "redis_snapshot": management.get("save_redis_snapshot") is True,
                     "restart_dns_core": management.get("restart_dns_core") is True,
                     "conditional_config_write": True, "config_state": True,
                     **({"dns_filter": True} if management.get('dns_filter') is True else {}),
                     "query_recording": True, "cache_flush": False, "client_policies": False},
        "runtime_error": current.get("error")})


def maintenance_tasks():
    try:
        return jsonify(runtime_client.manager_request("tasks"))
    except (RuntimeError, ValueError) as exc:
        return jsonify({"error": str(exc)}), 503


def maintenance_task(task_id):
    if not base.re.fullmatch(r"[a-f0-9]{32}", task_id):
        return jsonify({"error": "任务编号无效"}), 400
    try:
        result = runtime_client.manager_request("task", task_id)
        if not result.get("task"):
            return jsonify({"error": "任务不存在或已超过保留数量"}), 404
        return jsonify(result)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 409
    except RuntimeError as exc:
        return jsonify({"error": str(exc)}), 503


def submit_task():
    body = request.get_json(silent=True)
    try:
        validate_submission(body)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    try:
        return jsonify(runtime_client.manager_request("submit", body)), 202
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 409
    except RuntimeError as exc:
        return jsonify({"error": str(exc)}), 503


def runtime():
    current = runtime_client.snapshot()
    return jsonify(current), 200 if current.get("schema_version") == 1 else 503


def core_logs(server, component):
    if component not in {"mosdns", "unbound-raw", "unbound-forward", "redis", "dnscrypt", "dnscrypt-socks", "watcher", "bootstrap", "manager", "observer", "query-recorder", "cron", "updater"}:
        return jsonify({"error": "Unknown component"}), 404
    path = server.STATE_DIR / "logs" / f"{component}.log"
    try:
        if path.parent.is_symlink() or path.is_symlink():
            raise OSError('Invalid component log path')
        with path.open("rb") as source:
            source.seek(0, 2)
            start = max(0, source.tell() - 64 * 1024)
            source.seek(start)
            data = source.read(64 * 1024).decode("utf-8", errors="replace")
            if start:
                data = data.partition("\n")[2]
        # Upstream logs may include environment diagnostics in custom deployments.
        sensitive = dict(os.environ)
        for filename in ("core-env.json", "mosdns-env.json"):
            try:
                sensitive.update(json.loads((server.RUN_DIR / filename).read_text()))
            except (OSError, ValueError):
                pass
        for key, value in sensitive.items():
            if isinstance(value, str) and len(value) >= 4 and base.SENSITIVE_KEY_PATTERNS.search(key):
                data = data.replace(value, "***")
        return jsonify({"component": component, "lines": data.splitlines()[-200:]})
    except OSError:
        return jsonify({"component": component, "lines": [], "error": "日志尚不可用"})


def serve_spa(server, path):
    candidate = safe_join(server.app.static_folder, path)
    if candidate is None:
        abort(404)
    if path and os.path.exists(candidate):
        return send_from_directory(server.app.static_folder, path)
    return send_from_directory(server.app.static_folder, 'index.html')


def security_headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    return response
