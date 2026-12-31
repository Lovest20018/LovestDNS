"""Configuration files, history, reload metadata and conditional publication."""
import json
import os
from pathlib import Path
import sqlite3

from flask import g, jsonify, request
from werkzeug.exceptions import Conflict, ServiceUnavailable
import app as base
from config_versions import revision as file_revision, expected_revision, check_revision
import runtime_client
from runtime.atomic_io import atomic_file, read_regular
from runtime.locking import CONFIG_FILES, MaintenanceBusy, maintenance_locks

_original_path = base._safe_path


class SaveUnconfirmed(ServiceUnavailable):
    api_code = "SAVE_UNCONFIRMED"


def safe_path(filename):
    path = _original_path(filename)
    if path is None:
        return None
    candidate = Path(path)
    if candidate.is_symlink() or candidate.resolve().parent != Path(base.DATA_DIR).resolve():
        return None
    return path


def _configuration_stamp(path):
    try:
        info = Path(path).stat()
    except FileNotFoundError:
        return None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _configuration_bytes(filename, path):
    limit = base.FILE_SIZE_LIMITS.get(filename, base.FILE_SIZE_LIMITS["_default"])
    try:
        content = read_regular(path, limit)
    except FileNotFoundError:
        return None
    if len(content) > limit:
        raise ValueError("Existing configuration exceeds history size limit")
    return content


def _original_write(server, filename, payload, before, stamp):
    """Publish exact UTF-8 bytes for readers and the directory watcher."""
    path = base._safe_path(filename)
    if path is None:
        return False, "File not allowed"
    if len(payload) > base.FILE_SIZE_LIMITS.get(filename, base.FILE_SIZE_LIMITS["_default"]):
        return False, "Content exceeds size limit"
    # A host-side edit can occur while the recovery intent is committed.
    if _configuration_stamp(path) != stamp:
        before = server._configuration_bytes(filename, path)
    try:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        mode = None
        if before is not None:
            mode = target.stat().st_mode & 0o777
            try:
                backup = target.with_name(target.name + ".bak")
                if not backup.is_symlink() and (
                    not backup.exists() or (backup.is_file() and not backup.samefile(target))
                ):
                    atomic_file(backup, before)
            except (OSError, ValueError):
                pass  # The durable intent is the authoritative backup.
        atomic_file(target, payload, mode=mode)
        return True, ""
    except (OSError, ValueError) as exc:
        return False, str(exc)


def historized_write(server, filename, content):
    try:
        with maintenance_locks(server.STATE_DIR, CONFIG_FILES):
            return _write_with_history(server, filename, content)
    except MaintenanceBusy as exc:
        raise Conflict(str(exc)) from exc


def _write_with_history(server, filename, content):
    prepared = False
    try:
        path = base._safe_path(filename)
        if path is None:
            return False, "File not allowed"
        stamp = _configuration_stamp(path)
        before = server._configuration_bytes(filename, path)
        server.history.complete_write(filename, before)
        check_revision(expected_revision(), before)
        payload = content.encode("utf-8")
        server.history.prepare_write(filename, before, payload)
        prepared = True
        success, error = server._original_write(filename, payload, before, stamp)
        current = server._configuration_bytes(filename, path)
        server.history.complete_write(filename, current)
        if (success and current != payload) or (not success and current != before):
            raise SaveUnconfirmed("保存结果待核对：磁盘内容发生变化，候选文件和原版本已保留在历史中，请重新读取并合并")
        if success:
            g.saved_revision = file_revision(current)
        return success, error
    except (OSError, ValueError, sqlite3.Error) as exc:
        if prepared:
            raise SaveUnconfirmed("保存结果待核对：文件可能已写入，恢复记录已保留。请重新读取文件和历史后再决定是否重试") from exc
        return False, f"Configuration history unavailable: {exc}"


def recover_configuration_history(server):
    # Lazy recovery also works for prefork workers and after a process crash.
    # The mutation path does this under its own lock immediately before writing.
    filename = (request.view_args or {}).get("filename")
    operation = request.endpoint or ''
    if (request.method == "GET" and filename in base.ALLOWED_FILES
            and operation in {"v1.history_list", "v1.history_read"}):
        path = base._safe_path(filename)
        if path is not None:
            try:
                if server.history.has_pending(filename):
                    with maintenance_locks(server.STATE_DIR, CONFIG_FILES):
                        server.history.complete_write(filename, server._configuration_bytes(filename, path))
            except MaintenanceBusy as exc:
                raise Conflict(str(exc)) from exc
            except (OSError, ValueError, sqlite3.Error) as exc:
                raise ServiceUnavailable("配置恢复记录暂不可用，请稍后重试") from exc


def boot_env(server):
    try:
        values = json.loads((server.RUN_DIR / "core-env.json").read_text())
        visible = base.RUNTIME_ENV_KEYS | {"DNSPORT", "DNS_SERVERNAME", "UPDATE", "SERVER_IP", "SOCKS5",
            "EXPIRED_FLUSH", "CUSTOM_FORWARD_TTL", "AUTO_FORWARD", "AUTO_FORWARD_CHECK", "AUTO_CHECK_TIMEOUT_MS",
            "STALE_WAIT_MS", "RAW_STALE_WAIT_MS", "FORWARD_STALE_WAIT_MS", "RAW_STALE_MAX_AGE",
            "QUERY_RECORD_CAPACITY", "USE_HOSTS",
            "HTTP_FILE", "SHUFFLE", "ADDINFO", "SAFEMODE", "QUERY_TIME"}
        return {key: values[key] for key in visible if key in values and isinstance(values[key], str)}
    except (OSError, ValueError):
        return {}


def reload_info(server, filename, env=None):
    if env is None:
        env = server.boot_env()
    if filename == "unbound_custom.conf":
        return {"auto_reload": False, "requires_reload": False, "requires_restart": True,
                "watched_now": False, "condition": "需重启 DNS 服务重新生成 Unbound 配置", "verified": False}
    if filename == "custom_mod.yaml":
        return {"auto_reload": False, "requires_reload": True, "requires_restart": False,
                "watched_now": False, "condition": "保存后请到配置中心预览并应用，再查询目标域名验证规则", "verified": False}
    if filename == "custom_env.ini":
        return {"auto_reload": False, "requires_reload": False, "requires_restart": True,
                "watched_now": False, "condition": "保存后请到配置中心重启 DNS 核心，重新生成初始化配置", "verified": False}
    enabled = env.get("CNAUTO") != "no" and bool(env)
    conditions = base.CONDITIONAL_AUTO_RELOAD.get(filename, {})
    for key, expected in conditions.items():
        if key == "_needs_custom_forward":
            enabled &= bool(base.re.search(r":\d+$", env.get("CUSTOM_FORWARD", "")))
        elif key == "_needs_rules_ttl":
            enabled &= env.get("RULES_TTL", "0").isdigit() and int(env.get("RULES_TTL", "0")) > 0
        else:
            enabled &= env.get(key) == expected
    note = "根据核心启动配置判断监听条件；不代表配置已加载"
    if not enabled:
        note = "核心未准备好或启动配置不满足监听条件；请检查后重启"
    return {"auto_reload": True, "requires_reload": False, "requires_restart": False,
            "watched_now": bool(enabled), "condition": note, "verified": False}


def api_read_file(server, filename):
    path = base._safe_path(filename)
    if path is None:
        return jsonify({'error': 'File not allowed'}), 403
    limit = base.FILE_SIZE_LIMITS.get(filename, base.FILE_SIZE_LIMITS['_default'])
    target = Path(path)
    try:
        if target.stat().st_size > limit:
            return jsonify({'error': 'File too large'}), 413
        data = read_regular(target, limit)
    except FileNotFoundError:
        return jsonify({'error': 'File not found', 'revision': 'missing'}), 404
    except (OSError, ValueError):
        return jsonify({'error': 'Failed to read file'}), 503
    if len(data) > limit:
        return jsonify({'error': 'File too large'}), 413
    revision = file_revision(data)
    response = jsonify({'filename': filename, 'content': data.decode('utf-8', errors='replace').replace('\r\n', '\n'),
                        'revision': revision, **server.reload_info(filename)})
    response.set_etag(revision)
    return response


def configuration_state():
    try:
        return jsonify(runtime_client.manager_request('config_state'))
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 409
    except RuntimeError as exc:
        return jsonify({'error': str(exc)}), 503


def apply_plan():
    try:
        return jsonify(runtime_client.manager_request("plan"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 409
    except RuntimeError as exc:
        return jsonify({"error": str(exc)}), 503


def list_history(server, filename):
    if filename not in base.ALLOWED_FILES:
        return jsonify({"error": "File not allowed"}), 403
    try:
        return jsonify({"filename": filename, "revisions": server.history.list(filename)})
    except (OSError, ValueError, sqlite3.Error):
        return jsonify({"error": "Configuration history unavailable"}), 503


def read_history(server, filename, revision):
    if filename not in base.ALLOWED_FILES:
        return jsonify({"error": "File not allowed"}), 403
    try:
        content = server.history.read(filename, revision)
    except (OSError, ValueError, UnicodeError, sqlite3.Error):
        return jsonify({"error": "Configuration history unavailable"}), 503
    if content is None:
        return jsonify({"error": "Revision not found"}), 404
    return jsonify({"filename": filename, "revision": revision, "content": content})


def restore_history(server, filename, revision):
    if filename not in base.ALLOWED_FILES:
        return jsonify({"error": "File not allowed"}), 403
    try:
        content = server.history.read(filename, revision)
    except (OSError, ValueError, UnicodeError, sqlite3.Error):
        return jsonify({"error": "Configuration history unavailable"}), 503
    if content is None:
        return jsonify({"error": "Revision not found"}), 404
    size_error = base._content_size_error(filename, content)
    if size_error:
        return jsonify({"error": size_error}), 413
    valid, error = base._validate_file_content(filename, content)
    if not valid:
        return jsonify({"error": error}), 400
    success, error = server.historized_write(filename, content)
    if not success:
        return jsonify({"error": error}), 500
    return jsonify({"message": "已恢复文件；请根据生效条件应用并验证", "filename": filename,
                    **server.reload_info(filename)})


def saved_file_revision(server, response):
    if response.status_code < 300 and hasattr(g, 'saved_revision'):
        response.set_etag(g.saved_revision)
        body = response.get_json(silent=True)
        if isinstance(body, dict):
            target = body.get('data', body)
            target['revision'] = g.saved_revision
            response.set_data(server.app.json.dumps(body))
    return response

def compatibility_templates(server, sample):
    from runtime import resources, template_diagnostics as templates
    from runtime.custom_env import parse_overrides

    names = sample.get("compatibility_templates", [])
    if not names:
        return []
    control = server.installation_summary()["control_command"]
    if not control or not os.environ.get("LOVESTDNS_HOME"):
        raise ServiceUnavailable("无法确认当前实例的控制命令")
    core = Path(os.environ["LOVESTDNS_HOME"]) / "core"
    data = Path(base.DATA_DIR)
    items = []
    try:
        for name in names:
            mode, raw, builtin = templates.inspect(data, core, name)
            if mode != "compatibility":
                continue
            item = {"name": name, "semantic_diff": templates.semantic_diff(builtin, raw),
                    "command": f"sudo {Path(control).name} templates reset {name}"}
            if name == "redis.conf":
                env = templates.effective_env(data, os.environ, parse_overrides)
                item["redis_memory"] = templates.redis_memory(raw, sample, env, resources.memory_budget())
            items.append(item)
    except (OSError, ValueError) as exc:
        raise ServiceUnavailable("无法安全读取模板或估算内存，请在主机上检查模板状态") from exc
    return items
