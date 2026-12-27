"""Configuration and DNS handlers for the native LovestDNS console."""

import os
import shutil
import re
import secrets
import socket
import struct
import time
import math
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse
from flask import Flask, jsonify, request
from dns_wire import RECORD_TYPES as DNS_RECORD_TYPES, parse_response as _parse_dns_response


def _env_int(key: str, default: int) -> int:
    try:
        return int(os.environ.get(key, str(default)))
    except (TypeError, ValueError):
        return default


def _env_float(key: str, default: float) -> float:
    try:
        return float(os.environ.get(key, str(default)))
    except (TypeError, ValueError):
        return default


DATA_DIR = os.environ.get("DATA_DIR", "/data")
DNS_TEST_SERVER = os.environ.get("DNS_TEST_SERVER", "127.0.0.1")
DNS_TEST_PORT = _env_int("DNS_TEST_PORT", 53)
DNS_TEST_TIMEOUT = _env_float("DNS_TEST_TIMEOUT", 3)
if not math.isfinite(DNS_TEST_TIMEOUT) or not 0 < DNS_TEST_TIMEOUT <= 10:
    DNS_TEST_TIMEOUT = 3

# Max upload size: 2 MB
MAX_CONTENT_LENGTH = 2 * 1024 * 1024

# Per-file size limits (bytes)
FILE_SIZE_LIMITS = {
    "custom_env.ini": 256 * 1024,
    "custom_mod.yaml": 512 * 1024,
    "unbound_custom.conf": 512 * 1024,
    # Default for list files
    "_default": 2 * 1024 * 1024,
}

# Sensitive key patterns to mask in /api/status
SENSITIVE_KEY_PATTERNS = re.compile(r"(TOKEN|PASSWORD|SECRET|KEY|PASS)", re.IGNORECASE)

# Runtime env keys that affect reload status. custom_env.ini values override these.
RUNTIME_ENV_KEYS = {
    "CNAUTO",
    "CUSTOM_FORWARD",
    "RULES_TTL",
    "USE_MARK_DATA",
    "CN_TRACKER",
    "IPV6",
    "CNFALL",
    "TZ",
}

app = Flask(__name__, static_folder="./dist", static_url_path="/")
app.config["MAX_CONTENT_LENGTH"] = MAX_CONTENT_LENGTH


# Files that auto-reload via the native watcher (unconditional)
UNCONDITIONAL_AUTO_RELOAD = {
    "custom_env.ini",
    "force_dnscrypt_list.txt",
    "force_recurse_list.txt",
}

# Files that auto-reload only when specific env conditions are met
CONDITIONAL_AUTO_RELOAD = {
    "force_forward_list.txt": {"CNAUTO": "yes", "_needs_custom_forward": True},
    "force_ttl_rules.txt": {"CNAUTO": "yes", "_needs_rules_ttl": True},
    "custom_cn_mark.txt": {"CNAUTO": "yes", "USE_MARK_DATA": "yes"},
    "trackerslist.txt": {"CNAUTO": "yes", "CN_TRACKER": "yes"},
}

# Files that require explicit application or service restart
RELOAD_REQUIRED_FILES = {"custom_mod.yaml"}
RESTART_REQUIRED_FILES = {"unbound_custom.conf"}

ALLOWED_FILES = (
    UNCONDITIONAL_AUTO_RELOAD
    | set(CONDITIONAL_AUTO_RELOAD.keys())
    | RELOAD_REQUIRED_FILES
    | RESTART_REQUIRED_FILES
)

DOMAIN_RULE_FILES = {
    "force_forward_list.txt",
    "force_dnscrypt_list.txt",
    "force_recurse_list.txt",
    "custom_cn_mark.txt",
}
DOMAIN_RULE_PREFIXES = ("domain:", "full:", "regexp:", "keyword:")
TRACKER_URL_SCHEMES = {"http", "https", "udp", "ws", "wss"}
HEALTH_CHECK_DOMAINS = {
    "cn": "www.baidu.com",
    "non_cn": "www.google.com",
}


def _mask_env(env: dict) -> dict:
    """Mask sensitive values in env dict for /api/status."""
    masked = {}
    for key, value in env.items():
        if SENSITIVE_KEY_PATTERNS.search(key):
            masked[key] = "***" if value else ""
        else:
            masked[key] = value
    return masked


def _safe_path(filename: str) -> str | None:
    """Prevent path traversal, only allow known filenames."""
    if filename not in ALLOWED_FILES:
        return None
    return os.path.join(DATA_DIR, filename)


def _has_control_chars(value: str) -> bool:
    """Return True for embedded control chars except common whitespace."""
    return any(ord(ch) < 32 and ch not in "\n\r\t" for ch in value)


def _validate_custom_env(content: str) -> tuple[bool, str]:
    """Validate custom_env.ini assignment lines."""
    from runtime.custom_env import parse_overrides, validate_overrides

    try:
        values = parse_overrides(content.encode("utf-8"))
    except ValueError as exc:
        return False, str(exc)
    try:
        validate_overrides(values)
    except ValueError:
        return False, "custom_env.ini 不能覆盖主机保留变量，请修改 systemd 实例配置"
    return True, ""


def _validate_custom_mod_yaml(content: str) -> tuple[bool, str]:
    """Validate custom_mod.yaml syntax without enforcing every upstream shape."""
    try:
        import yaml

        from runtime.configuration import load_custom_yaml
        parsed = load_custom_yaml(content) if content.strip() else None
    except ImportError:
        return False, "缺少 PyYAML 依赖，无法校验 YAML"
    except (yaml.YAMLError, RecursionError, ValueError) as e:
        return False, f"YAML 语法错误: {e}"

    if parsed is not None and not isinstance(parsed, dict):
        return False, "YAML 顶层应为对象"
    return True, ""


def _validate_domain_rule_list(filename: str, content: str) -> tuple[bool, str]:
    """Validate mosdns-style domain rule lists while allowing bare domains."""
    for line_no, line in enumerate(content.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if _has_control_chars(stripped):
            return False, f"第 {line_no} 行包含不可见控制字符"

        prefix = next((p for p in DOMAIN_RULE_PREFIXES if stripped.startswith(p)), "")
        if prefix:
            value = stripped[len(prefix):].strip()
            if not value:
                return False, f"第 {line_no} 行缺少规则内容"
            if prefix != "regexp:" and re.search(r"\s", value):
                return False, f"第 {line_no} 行规则内容不能包含空白字符"
            if prefix != "regexp:" and re.search(r"""["'`$;&<>]""", value):
                return False, f"第 {line_no} 行包含不支持的特殊字符"
            continue

        if re.search(r"\s", stripped):
            return False, f"第 {line_no} 行域名规则不能包含空白字符"
        if re.search(r"""["'`$;&<>]""", stripped):
            return False, f"第 {line_no} 行包含不支持的特殊字符"

    return True, ""


def _validate_ttl_rules(content: str) -> tuple[bool, str]:
    """Validate force_ttl_rules.txt with @, @@, or @@@ separators."""
    rule_re = re.compile(r"^[^@\s]+(@@@|@@|@)[^@\s]+$")
    for line_no, line in enumerate(content.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if _has_control_chars(stripped):
            return False, f"第 {line_no} 行包含不可见控制字符"
        if re.search(r"""["'`$;&<>|]""", stripped):
            return False, f"第 {line_no} 行包含不支持的特殊字符"
        if not rule_re.match(stripped):
            return False, f"第 {line_no} 行 TTL 规则格式错误，应包含 @、@@ 或 @@@"
    return True, ""


def _validate_tracker_list(content: str) -> tuple[bool, str]:
    """Validate trackerslist.txt as one tracker URL per line."""
    for line_no, line in enumerate(content.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if _has_control_chars(stripped):
            return False, f"第 {line_no} 行包含不可见控制字符"
        parsed = urlparse(stripped)
        if parsed.scheme.lower() not in TRACKER_URL_SCHEMES or not parsed.netloc:
            return False, f"第 {line_no} 行不是有效的 Tracker URL"
    return True, ""


def _validate_file_content(filename: str, content: str) -> tuple[bool, str]:
    """Validate file content before writing to /data."""
    if "\x00" in content:
        return False, "内容包含 NUL 字符"

    if filename == "custom_env.ini":
        return _validate_custom_env(content)
    if filename == "unbound_custom.conf":
        # Advanced DNS settings remain editable. Host paths and control plane
        # settings belong to the installed service configuration.
        reserved = re.search(r"(?im)^\s*(include(?:-toplevel)?|remote-control|control-[\w-]+|"
                             r"logfile|module-config|directory|chroot|username|pidfile|python-script)\s*:", content)
        if reserved:
            return False, f"请在主机上管理 Unbound 指令 {reserved.group(1)}"
    if filename == "custom_mod.yaml":
        return _validate_custom_mod_yaml(content)
    if filename == "force_ttl_rules.txt":
        return _validate_ttl_rules(content)
    if filename in DOMAIN_RULE_FILES:
        return _validate_domain_rule_list(filename, content)
    if filename == "trackerslist.txt":
        return _validate_tracker_list(content)
    return True, ""


def _content_size_error(filename: str, content: str) -> str:
    """Return an error when content exceeds the per-file size limit."""
    limit = FILE_SIZE_LIMITS.get(filename, FILE_SIZE_LIMITS["_default"])
    if len(content.encode("utf-8")) > limit:
        return f"Content exceeds size limit ({limit // 1024}KB)"
    return ""


def _restore_failed_write(path: str, existed_before: bool, original_bytes: bytes, read_ok: bool = True) -> None:
    """Best-effort rollback when direct truncate/write fails.

    Priority: in-memory bytes (if read succeeded) → .bak copy → last resort: leave as-is.
    """
    try:
        if existed_before and read_ok:
            with open(path, "wb") as f:
                f.write(original_bytes)
                f.flush()
                os.fsync(f.fileno())
            return
        if existed_before and os.path.exists(path + ".bak"):
            shutil.copy2(path + ".bak", path)
            return
        if not existed_before and os.path.exists(path):
            os.remove(path)
    except Exception:
        pass


def _parse_env_from_custom_ini() -> dict:
    """Parse custom_env.ini to get runtime env overrides."""
    result = {}
    path = os.path.join(DATA_DIR, "custom_env.ini")
    if not os.path.exists(path):
        return result
    try:
        from runtime.configuration import read_bounded
        for line in read_bounded(path, 256 * 1024).decode().splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            match = re.match(r'^([_a-zA-Z0-9]+)="([^"]*)"$', line)
            if match:
                result[match.group(1)] = match.group(2)
    except Exception:
        pass
    return result


def _normalize_domain(domain: str) -> tuple[str | None, str]:
    """Validate and normalize a user-provided domain to IDNA ASCII."""
    if not isinstance(domain, str):
        return None, "Domain must be a string"

    value = domain.strip().rstrip(".")
    if not value:
        return None, "Domain is required"

    try:
        ascii_domain = value.encode("idna").decode("ascii")
    except UnicodeError:
        return None, "Invalid domain"

    if len(ascii_domain) > 253:
        return None, "Domain is too long"

    labels = ascii_domain.split(".")
    label_re = re.compile(r"^[A-Za-z0-9_](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?$")
    for label in labels:
        if not label or len(label) > 63 or not label_re.match(label):
            return None, "Invalid domain label"

    return ascii_domain, ""


def _normalize_record_type(record_type: str) -> tuple[str | None, str]:
    if not isinstance(record_type, str):
        return None, "Record type must be a string"
    value = (record_type or "A").strip().upper()
    if value not in DNS_RECORD_TYPES:
        return None, f"Unsupported record type: {value}"
    return value, ""


def _normalize_dns_server(server: str) -> tuple[str | None, str]:
    if not isinstance(server, str):
        return None, "DNS server must be a string"
    value = (server or DNS_TEST_SERVER).strip()
    if not value:
        return None, "DNS server is required"
    if len(value) > 253 or re.search(r"\s", value) or _has_control_chars(value):
        return None, "Invalid DNS server"
    return value, ""


def _normalize_dns_port(port) -> tuple[int | None, str]:
    if isinstance(port, bool) or (port is not None and not isinstance(port, (int, str))):
        return None, "Invalid DNS port"
    try:
        value = int(port if port not in (None, "") else DNS_TEST_PORT)
    except (TypeError, ValueError):
        return None, "Invalid DNS port"
    if value < 1 or value > 65535:
        return None, "Invalid DNS port"
    return value, ""


def _encode_dns_name(domain: str) -> bytes:
    parts = []
    for label in domain.split("."):
        raw = label.encode("ascii")
        parts.append(bytes([len(raw)]))
        parts.append(raw)
    parts.append(b"\x00")
    return b"".join(parts)


def _recv_exact(sock, length: int, deadline: float) -> bytes:
    data = bytearray()
    while len(data) < length:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("DNS TCP response timed out")
        sock.settimeout(remaining)
        block = sock.recv(length - len(data))
        if not block:
            raise ValueError("Incomplete DNS TCP response")
        data.extend(block)
    return bytes(data)


def _matching_dns_answers(answers: list, domain: str, record_type: str) -> list:
    """Require the requested IN record on the queried name or its CNAME chain."""
    name = domain.lower()
    visited = set()
    while name not in visited:
        visited.add(name)
        owned = [a for a in answers if a["name"].lower() == name and a["class"] == 1]
        matches = [a for a in owned if a["type"] == record_type]
        if matches:
            return matches
        aliases = [a for a in owned if a["type"] == "CNAME"]
        if not aliases:
            break
        name = aliases[0]["value"].lower()
    return []


def _dns_lookup(domain: str, record_type: str = "A", server: str | None = None,
                port: int | None = None, transport: str = "udp") -> dict:
    """Query DNS with TCP fallback; successful means a complete target record."""
    normalized_domain, domain_err = _normalize_domain(domain)
    normalized_type, type_err = _normalize_record_type(record_type)
    normalized_server, server_err = _normalize_dns_server(server or DNS_TEST_SERVER)
    normalized_port, port_err = _normalize_dns_port(port)
    error = domain_err or type_err or server_err or port_err
    if transport not in ("udp", "tcp"):
        error = error or "Transport must be udp or tcp"
    result = {
        "available": False, "responded": False,
        "domain": normalized_domain or domain, "record_type": normalized_type or record_type,
        "server": normalized_server or server, "port": normalized_port or port,
        "answers": [], "results": [], "transport": transport,
        "tcp_fallback": False, "udp_truncated": False,
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }
    if error:
        return {**result, "status": "invalid_input", "error": error}

    query_id = secrets.randbits(16)
    query = (
        struct.pack("!HHHHHH", query_id, 0x0100, 1, 0, 0, 0)
        + _encode_dns_name(normalized_domain)
        + struct.pack("!HH", DNS_RECORD_TYPES[normalized_type], 1)
    )

    started = time.monotonic()
    try:
        response = _exchange_dns(query, normalized_server, normalized_port, transport == "tcp")
        parsed = _parse_dns_response(response, query_id, normalized_domain, normalized_type)
        result.update(parsed, responded=True)
        if parsed["truncated"] and transport == "udp":
            result.update(transport="tcp", tcp_fallback=True, udp_truncated=True)
            response = _exchange_dns(query, normalized_server, normalized_port, True)
            parsed = _parse_dns_response(response, query_id, normalized_domain, normalized_type)
            result.update(parsed)
        matches = _matching_dns_answers(parsed["answers"], normalized_domain, normalized_type)
        status = ("incomplete" if parsed["truncated"] else "dns_error" if parsed["rcode_value"] != 0
                  else "ok" if matches else "no_records")
        result.update(status=status, available=status == "ok",
                      results=[answer["value"] for answer in matches])
    except (OSError, ValueError) as exc:
        status = ("incomplete" if result["udp_truncated"] else "timeout" if isinstance(exc, TimeoutError)
                  else "invalid_response" if isinstance(exc, ValueError) else "network_error")
        result.update(status=status, error=str(exc) or "DNS query timed out")
    result["elapsed_ms"] = round((time.monotonic() - started) * 1000, 1)
    return result


def _run_health_check(server: str | None = None, port: int | None = None) -> dict:
    """Run a small CN/non-CN DNS health check."""
    normalized_server, server_err = _normalize_dns_server(server or DNS_TEST_SERVER)
    normalized_port, port_err = _normalize_dns_port(port)
    if server_err or port_err:
        error = server_err or port_err
        return {
            "pass": False,
            "server": server or DNS_TEST_SERVER,
            "port": port or DNS_TEST_PORT,
            "error": error,
            "tests": {},
        }

    tests = {}
    for category, domain in HEALTH_CHECK_DOMAINS.items():
        result = _dns_lookup(domain, "A", normalized_server, normalized_port)
        tests[category] = {
            "domain": domain,
            "resolved": bool(result.get("available")),
            "result": result,
        }

    return {
        "pass": all(item["resolved"] for item in tests.values()),
        "server": normalized_server,
        "port": normalized_port,
        "tests": tests,
    }


# ---- Error Handlers ----


@app.errorhandler(413)
def request_entity_too_large(e):
    return jsonify({"error": "Request too large (max 2MB)"}), 413


# ---- API Routes ----


def api_status(server):
    """Get /data directory status and file info."""
    data_writable = os.access(DATA_DIR, os.W_OK)
    data_readable = os.access(DATA_DIR, os.R_OK)

    # Only captured runtime values describe the currently running core.
    env = server.boot_env()

    # Check which key files exist
    key_files = list(ALLOWED_FILES) + [
        "redis_dns_v2.rdb",
        "Country-only-cn-private.mmdb",
        "global_mark.dat",
    ]
    files_exist = {}
    for f in key_files:
        files_exist[f] = os.path.exists(os.path.join(DATA_DIR, f))

    # Add reload info for each file (dynamic based on env)
    files_info = {}
    for f in ALLOWED_FILES:
        files_info[f] = {
            "exists": files_exist.get(f, False),
            **server.reload_info(f, env),
        }

    return jsonify({
        "data_dir": DATA_DIR,
        "data_readable": data_readable,
        "data_writable": data_writable,
        "auth_enabled": True,
        "env": _mask_env(env),
        "files": files_exist,
        "files_info": files_info,
    })


def api_env():
    """Get runtime environment overrides from custom_env.ini."""
    return jsonify(_parse_env_from_custom_ini())


def api_write_file(server, filename):
    """Write a configuration file to /data in-place with backup."""
    data = request.get_json()
    if not data or "content" not in data:
        return jsonify({"error": "Missing content"}), 400

    if _safe_path(filename) is None:
        return jsonify({"error": "File not allowed"}), 403

    content = data["content"]
    if not isinstance(content, str):
        return jsonify({"error": "Content must be a string"}), 400

    size_err = _content_size_error(filename, content)
    if size_err:
        return jsonify({"error": size_err}), 413

    valid, err = _validate_file_content(filename, content)
    if not valid:
        return jsonify({"error": f"Content validation failed: {err}"}), 400

    success, err = server.historized_write(filename, content)
    if success:
        env = server.boot_env()
        reload_info = server.reload_info(filename, env)
        return jsonify({
            "message": "File saved successfully",
            "filename": filename,
            **reload_info,
        })
    return jsonify({"error": f"Failed to write file: {err}"}), 500


def api_dns_compare():
    """Compare a small set of explicit network endpoints."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Expected a JSON object"}), 400
    domain, domain_err = _normalize_domain(data.get("domain", ""))
    record_type, type_err = _normalize_record_type(data.get("record_type", "A"))
    targets = data.get("targets")
    if domain_err or type_err:
        return jsonify({"error": domain_err or type_err}), 400
    if not isinstance(targets, list) or not 1 <= len(targets) <= 4:
        return jsonify({"error": "Provide 1 to 4 DNS targets"}), 400
    normalized = []
    for target in targets:
        if not isinstance(target, dict):
            return jsonify({"error": "Each target must be an object"}), 400
        label = target.get("label", "DNS")
        server, server_err = _normalize_dns_server(target.get("server", DNS_TEST_SERVER))
        port, port_err = _normalize_dns_port(target.get("port"))
        transport = target.get("transport", "udp")
        if not isinstance(label, str) or not label.strip() or len(label) > 40 or _has_control_chars(label):
            return jsonify({"error": "Target label must contain 1 to 40 characters"}), 400
        if server_err or port_err or transport not in ("udp", "tcp"):
            return jsonify({"error": server_err or port_err or "Transport must be udp or tcp"}), 400
        normalized.append((label.strip(), server, port, transport))

    started = datetime.now(timezone.utc).isoformat()

    def lookup(target):
        label, server, port, transport = target
        return {"label": label, "result": _dns_lookup(domain, record_type, server, port, transport)}

    with ThreadPoolExecutor(max_workers=len(normalized)) as pool:
        tests = list(pool.map(lookup, normalized))
    return jsonify({
        "schema_version": 1, "kind": "lovestdns-dns-report", "started_utc": started,
        "method": "Small ordinary DNS queries from the Web UI network; caches are not cleared. "
                  "DNS success does not prove freshness or application connectivity.",
        "tests": tests,
    })
