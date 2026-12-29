"""One read-only collector per instance; no reset, flush, or shell commands."""
import http.client
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import socket
import socketserver
import stat
import shutil
import threading
import time
import xmlrpc.client
from runtime.dns_listeners import summary as dns_listener_summary
from runtime.template_diagnostics import TEMPLATE_NAMES
from runtime.ipc_server import BoundedUnixStreamServer

RUN_DIR = Path(os.environ.get("SUITE_RUN_DIR", "/run/lovestdns"))
MAX_RESPONSE = 512 * 1024
INTERVAL = 5
STAT_KEYS = {"total.num.queries", "total.num.cachehits", "total.num.cachemiss",
             "total.num.prefetch", "total.num.expired", "total.requestlist.exceeded",
             "total.requestlist.current.all", "total.requestlist.current.user", "time.up",
             "mem.cache.rrset", "mem.cache.message", "mem.mod.iterator"}
REDIS_KEYS = {"used_memory", "maxmemory", "evicted_keys", "keyspace_hits", "keyspace_misses",
              "loading", "rdb_last_save_time", "rdb_changes_since_last_save",
              "rdb_bgsave_in_progress", "rdb_last_bgsave_status", "redis_version"}


class UnixHTTPConnection(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(3)
        self.sock.connect(str(RUN_DIR / "supervisor.sock"))


class UnixTransport(xmlrpc.client.Transport):
    def make_connection(self, host):
        return UnixHTTPConnection(host)


def process_status():
    with xmlrpc.client.ServerProxy("http://localhost/RPC2", transport=UnixTransport()) as rpc:
        return {p["name"]: {k: p[k] for k in ("statename", "pid", "start", "exitstatus")}
                for p in rpc.supervisor.getAllProcessInfo()}


def exchange_unix(path, payload):
    deadline = time.monotonic() + 2
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(2)
        sock.connect(str(path))
        sock.sendall(payload)
        data = bytearray()
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Statistics read timed out")
            sock.settimeout(remaining)
            chunk = sock.recv(8192)
            if not chunk:
                return bytes(data)
            data.extend(chunk)
            if len(data) > MAX_RESPONSE:
                raise ValueError("Statistics response exceeds limit")


def parse_unbound(text):
    result = {}
    for line in text.splitlines():
        key, sep, raw = line.partition("=")
        if sep and key in STAT_KEYS:
            value = float(raw)
            if not math.isfinite(value) or value < 0:
                raise ValueError("Invalid Unbound counter")
            result[key] = value
    if "total.num.queries" not in result or "time.up" not in result:
        raise ValueError("Unbound statistics incomplete")
    return result


def unbound_stats(path):
    return parse_unbound(exchange_unix(path, b"UBCT1 stats_noreset\n").decode("ascii"))


def parse_redis(text):
    result = {}
    for line in text.splitlines():
        key, sep, value = line.partition(":")
        if not sep:
            continue
        if key in REDIS_KEYS:
            if value.isdigit():
                result[key] = int(value)
            elif key in {"redis_version", "rdb_last_bgsave_status"}:
                result[key] = value[:80]
        elif key in {"db0", "db1"}:
            result[key] = {k: int(v) for k, v in re.findall(r"(keys|expires|avg_ttl)=(\d+)", value)}
    if "loading" not in result or "used_memory" not in result:
        raise ValueError("Redis statistics incomplete")
    return result


def redis_stats(path="/tmp/redis.sock"):
    # Read one RESP bulk string; INFO is read-only and must not reset counters.
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(2)
        sock.connect(str(path))
        sock.sendall(b"*2\r\n$4\r\nINFO\r\n$7\r\ndefault\r\n")
        with sock.makefile("rb") as stream:
            header = stream.readline(80)
            if not re.fullmatch(rb"\$\d+\r\n", header):
                raise ValueError("Invalid Redis INFO response")
            size = int(header[1:-2])
            if size > MAX_RESPONSE:
                raise ValueError("Redis INFO exceeds limit")
            data = stream.read(size)
            if len(data) != size or stream.read(2) != b"\r\n":
                raise ValueError("Incomplete Redis INFO response")
    return parse_redis(data.decode("utf-8"))


def rate(previous, current, elapsed, same_process):
    def unavailable(reason):
        return {"comparable": False, "qps": None, "cache_hit_ratio": None,
                "comparison_reason": reason, "window_seconds": None}
    if not previous:
        return unavailable("first_sample")
    if not math.isfinite(elapsed) or elapsed <= 0:
        return unavailable("clock_changed")
    if not same_process:
        return unavailable("process_changed")
    keys = ("total.num.queries", "total.num.cachehits", "total.num.cachemiss", "time.up")
    if any(k not in previous or k not in current for k in keys):
        return unavailable("missing_counters")
    if any(current[k] < previous[k] for k in keys):
        return unavailable("counters_reset")
    queries, hits, misses = (current[k] - previous[k] for k in keys[:3])
    return {"comparable": True, "qps": round(queries / elapsed, 2),
            "comparison_reason": "comparable", "window_seconds": round(elapsed, 3),
            "cache_hit_ratio": round(hits / (hits + misses), 4) if hits + misses else None}


def read_boot_env():
    try:
        env = json.loads((RUN_DIR / "core-env.json").read_text())
        return env if isinstance(env, dict) else {}
    except (OSError, ValueError):
        return {}


def compatibility_templates():
    path = RUN_DIR / "bootstrap-meta.json"
    try:
        if path.is_symlink() or not path.is_file():
            return []
        with path.open("rb") as source:
            raw = source.read(1025)
        if len(raw) > 1024:
            return []
        meta = json.loads(raw)
        names = meta.get("compatibility_templates") if isinstance(meta, dict) else None
        return [name for name in TEMPLATE_NAMES if name in names] if isinstance(names, list) else []
    except (OSError, ValueError, RecursionError):
        return []


def forward_listener_warning(dns, states, env):
    listener = dns["listeners"].get("unbound-forward", {})
    if (dns.get("mode") != "automatic" or not listener.get("available")
            or states.get("unbound-forward", {}).get("statename") != "RUNNING"):
        return None
    base = env.get("INTERNAL_PORT_BASE", "5301")
    if not re.fullmatch(r"[0-9]{4,5}", base) or not 1024 <= int(base) <= 65500:
        return None
    port = int(base) + 3
    if any(e["transport"] == "udp" and e["port"] == port and e["address"] in {"127.0.0.1", "0.0.0.0"}
           for e in listener["endpoints"]):
        return None
    return {"code": "missing_loopback_udp", "port": port}


def cache_ratios(counters):
    def count(name):
        value = counters.get("total.num." + name)
        if type(value) in (int, float) and 0 <= value < 2**64 and int(value) == value:
            return int(value)
        return None

    hits, misses, expired = map(count, ("cachehits", "cachemiss", "expired"))
    fresh = reuse = effective = None
    if hits is not None and misses is not None and hits + misses:
        total = hits + misses
        fresh = round(hits / total, 4)
        # Expired answers can already be counted as misses. Keep the original
        # denominator and cap overlap instead of adding another query.
        if expired is not None:
            reuse = min(1.0, expired / total)
            effective = min(1.0, (hits + expired) / total)
        else:
            effective = fresh
    return {"cumulative_hit_ratio": fresh, "expired_reuse_ratio": reuse, "effective_hit_ratio": effective}


def cumulative_hit_ratio(counters):
    return cache_ratios(counters)["cumulative_hit_ratio"]


def advertised_ip(value):
    if not isinstance(value, str) or "%" in value:
        return None
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return None
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if ip.is_unspecified or ip.is_loopback or ip.is_multicast or ip.is_link_local:
        return None
    if ip.version == 4 and (ip.is_reserved or int(ip) >> 24 == 0):
        return None
    return str(ip)


ALLOWED_RESOLVER_HOSTS = frozenset({
    "download.dnscrypt.info", "raw.githubusercontent.com", "cdn.jsdelivr.net",
    "bundled-seed", "local-disk", "last-known-good",
})
RESOLVER_RESULTS = frozenset({"updated", "up_to_date", "repaired", "rollback_blocked", "failed", "unmanaged"})
RESOLVER_SIG_RE = re.compile(r"\[WARNING\]\s+\[([A-Za-z0-9._-]{1,80})\]\s+Incorrect signature\b")
RESOLVER_HASH_RE = re.compile(r"\[(?:CRITICAL|WARNING|ERROR)\]\s+\[([A-Za-z0-9._-]{1,80})\]\s+Certificate hash\b")
RESOLVER_EXPIRE_RE = re.compile(r"\[WARNING\]\s+\[([A-Za-z0-9._-]{1,80})\]\s+certificate is about to expire\b")
RESOLVER_LIVE_RE = re.compile(r"\blive servers:\s*(\d+)\b")


def _parse_dnscrypt_log(state):
    path = state / "logs/dnscrypt.log"
    result = {
        "live_servers": None,
        "resolver_alerts": {
            "total": 0, "signature_failures": 0, "cert_hash_failures": 0,
            "cert_expiring": 0, "recent_resolvers": [],
        },
    }
    try:
        if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
            return result
        with path.open("rb") as stream:
            stream.seek(0, 2)
            start = max(0, stream.tell() - 64 * 1024)
            stream.seek(start)
            text = stream.read(64 * 1024).decode("utf-8", errors="replace")
            if start:
                text = text.partition("\n")[2]
    except OSError:
        return result
    lines = text.splitlines()
    start_idx = 0
    for idx, line in enumerate(lines):
        if "dnscrypt-proxy 2." in line or "Source [public-resolvers] loaded" in line:
            start_idx = idx
    since_start = lines[start_idx:]
    live_indices = []
    live_servers = None
    for idx, line in enumerate(since_start):
        match = RESOLVER_LIVE_RE.search(line)
        if match:
            live_indices.append(idx)
            live_servers = int(match.group(1))
    result["live_servers"] = live_servers
    # Inspect the latest completed refresh cycle plus any in-progress refresh warnings.
    window = since_start[live_indices[-2] + 1:] if len(live_indices) >= 2 else since_start
    sig_fail = hash_fail = expiring = 0
    recent = []
    seen = set()
    for line in window:
        matched_name = None
        if m := RESOLVER_SIG_RE.search(line):
            sig_fail += 1
            matched_name = m.group(1)
        elif m := RESOLVER_HASH_RE.search(line):
            hash_fail += 1
            matched_name = m.group(1)
        elif m := RESOLVER_EXPIRE_RE.search(line):
            expiring += 1
            matched_name = m.group(1)
        if matched_name and matched_name not in seen and len(recent) < 12:
            seen.add(matched_name)
            recent.append(matched_name)
    result["resolver_alerts"] = {
        "total": sig_fail + hash_fail + expiring,
        "signature_failures": sig_fail,
        "cert_hash_failures": hash_fail,
        "cert_expiring": expiring,
        "recent_resolvers": recent,
    }
    return result


def dnscrypt_resolver_status(state, states, env):
    """Expose verified DNSCrypt resolver list status and bounded log alert counts."""
    if env.get("CNAUTO") == "no":
        return None
    status_path = state / "dnscrypt-resolvers.json"
    meta = None
    try:
        if not status_path.is_symlink() and status_path.is_file():
            with status_path.open("rb") as stream:
                raw = stream.read(65537)
            if len(raw) <= 65536:
                parsed = json.loads(raw)
                if isinstance(parsed, dict) and parsed.get("schema_version") == 1:
                    meta = parsed
    except (OSError, ValueError, RecursionError):
        meta = None

    log_info = _parse_dnscrypt_log(state)
    dnscrypt_running = states.get("dnscrypt", {}).get("statename") == "RUNNING"
    live_servers = log_info["live_servers"]
    if meta is None and live_servers is None and log_info["resolver_alerts"]["total"] == 0:
        return None

    def clean_list(key):
        entry = (meta.get("lists") or {}).get(key) if isinstance(meta, dict) else None
        if not isinstance(entry, dict):
            return None
        signed_at = entry.get("signed_at")
        updated_at = entry.get("updated_at")
        source_host = entry.get("source_host")
        count = entry.get("resolver_count")
        return {
            "signed_at": signed_at if type(signed_at) is int and 0 < signed_at < 253402300800 else None,
            "updated_at": updated_at if type(updated_at) in (int, float) and 0 < updated_at < 253402300800 else None,
            "source_host": source_host if source_host in ALLOWED_RESOLVER_HOSTS else None,
            "resolver_count": count if type(count) is int and 0 <= count <= 100000 else None,
        }

    last_check_at = meta.get("last_check_at") if isinstance(meta, dict) else None
    last_result = meta.get("last_result") if isinstance(meta, dict) else None
    blocked = meta.get("rollback_blocked_count") if isinstance(meta, dict) else 0
    return {
        "managed": bool(meta.get("managed")) if isinstance(meta, dict) else False,
        "service_healthy": dnscrypt_running and (live_servers is None or live_servers > 0),
        "live_servers": live_servers,
        "last_check_at": last_check_at if type(last_check_at) in (int, float) and 0 < last_check_at < 253402300800 else None,
        "last_result": last_result if last_result in RESOLVER_RESULTS else None,
        "rollback_blocked_count": blocked if type(blocked) is int and 0 <= blocked <= 1000000 else 0,
        "public_resolvers": clean_list("public-resolvers.md"),
        "relays": clean_list("relays.md"),
        "resolver_alerts": log_info["resolver_alerts"],
    }


def rule_update_status(state, running):
    """Expose only aggregate updater state, never asset URLs, errors or host paths."""
    path = state / 'rule-update.json'
    try:
        if path.is_symlink() or not path.is_file():
            return None
        with path.open('rb') as stream:
            payload = stream.read(65537)
        if len(payload) > 65536:
            return None
        value = json.loads(payload)
        if not isinstance(value, dict) or value.get('schema_version') != 1:
            return None
        phase = value.get('phase')
        if phase not in ('running', 'failed', 'succeeded'):
            return None
        if phase == 'running' and not running:
            phase = 'interrupted'
        result = {'phase': phase, 'recovery_pending': not running and (state / 'rule-undo/pending.json').exists()}
        for field in ('last_success_at', 'next_attempt_at'):
            number = value.get(field)
            if type(number) in (float, int) and 0 < number < 253402300800:
                result[field] = number
        if phase == 'failed' and value.get('failed_step') in ('recovery', 'download', 'ready', 'apply', 'record'):
            result['failed_step'] = value['failed_step']
        return result
    except (OSError, ValueError, RecursionError):
        return None


def collect(previous=None):
    now = time.time()
    sampled_monotonic = time.monotonic()
    env = read_boot_env()
    states = process_status()
    required = ["redis", "unbound-raw", "watcher"]
    # Match native bootstrap's automatic-mode and has_port checks.
    proxy = env.get("SOCKS5", "")
    has_proxy = isinstance(proxy, str) and bool(re.search(r":[0-9]+$", proxy))
    socks_enabled = None
    if env.get("CNAUTO") in ("yes", "no") and isinstance(proxy, str):
        socks_enabled = env["CNAUTO"] == "yes" and has_proxy
    if env.get("CNAUTO") != "no":
        required += ["mosdns", "dnscrypt", "unbound-forward"]
        if has_proxy:
            required.append("dnscrypt-socks")
    ready = (RUN_DIR / "ready").exists()
    dns = dns_listener_summary(env, states)
    dns["advertised_ip"] = advertised_ip(env.get("SERVER_IP"))
    port = env.get("SUITE_DNS_PORT")
    dns["configured_port"] = (int(port) if isinstance(port, str) and re.fullmatch(r"[0-9]{1,5}", port)
                              and 1 <= int(port) <= 65535 else None)
    dns["socks_enabled"] = socks_enabled
    # A restart can change the supervisor-to-PID mapping during /proc reads.
    # Discard only listener evidence if that mapping cannot be reconfirmed.
    try:
        confirmed_states = process_status()
    except (OSError, ValueError, xmlrpc.client.Error):
        confirmed_states = {}
    for name, observation in dns['listeners'].items():
        if observation['available'] and states.get(name) != confirmed_states.get(name):
            dns['listeners'][name] = {'available': False, 'reason': 'unconfirmed', 'endpoints': []}
    sample = {"schema_version": 1, "sampled_at": now, "interval_seconds": INTERVAL,
              "ready": ready, "core_healthy": ready and all(
                  states.get(name, {}).get("statename") == "RUNNING" for name in required),
              "components": states, "layers": {}, "dns": dns}
    sample["compatibility_templates"] = compatibility_templates()
    sample["forward_listener_warning"] = forward_listener_warning(dns, states, env)
    sample['_monotonic_at'] = sampled_monotonic
    if os.environ.get('SUITE_STATE_DIR'):
        state_dir = Path(os.environ['SUITE_STATE_DIR'])
        running = states.get('updater', {}).get('statename') in ('STARTING', 'RUNNING')
        update = rule_update_status(state_dir, running)
        if update:
            sample['rule_update'] = update
        resolvers = dnscrypt_resolver_status(state_dir, states, env)
        if resolvers:
            sample['dnscrypt_resolvers'] = resolvers
    for layer, component, path in [("recursive", "unbound-raw", "/tmp/uc_raw.sock"),
                                    ("forward", "unbound-forward", "/tmp/uc_forward.sock")]:
        if states.get(component, {}).get("statename") != "RUNNING":
            sample["layers"][layer] = {"available": False, **cache_ratios({}), "error": "组件未运行"}
            continue
        try:
            counters = unbound_stats(path)
            old = (previous or {}).get("layers", {}).get(layer, {})
            old_process = (previous or {}).get("components", {}).get(component)
            sample["layers"][layer] = {"available": True, "counters": counters,
                **cache_ratios(counters),
                **rate(old.get("counters"), counters, sampled_monotonic - (previous or {}).get("_monotonic_at", sampled_monotonic),
                       old_process == states[component])}
        except (OSError, ValueError) as exc:
            sample["layers"][layer] = {"available": False, **cache_ratios({}), "error": str(exc)[:200]}
    try:
        sample["redis"] = {"available": True, "info": redis_stats()}
    except (OSError, ValueError) as exc:
        sample["redis"] = {"available": False, "error": str(exc)[:200]}
    sample["persistence"] = persistence_status(sample["redis"], Path("/data"))
    sample["published_at"] = time.time()
    return sample


def persistence_status(redis, data_dir):
    info = redis.get("info", {}) if redis.get("available") else {}
    path = Path(data_dir) / "redis_dns_v2.rdb"
    result = {"scope": "Redis RDB，不包含其他组件的内存缓存或查询历史",
              "last_save_time": info.get("rdb_last_save_time"),
              "last_save_status": info.get("rdb_last_bgsave_status"),
              "saving": info.get("rdb_bgsave_in_progress"),
              "loading": info.get("loading"), "changes_since_save": info.get("rdb_changes_since_last_save")}
    try:
        if path.is_symlink():
            raise ValueError("默认 RDB 路径是链接，未读取")
        result["rdb_bytes"] = path.stat().st_size if path.is_file() else None
        result["disk_free_bytes"] = shutil.disk_usage(data_dir).free
    except (OSError, ValueError) as exc:
        result["storage_error"] = str(exc)[:160]
    warnings = []
    if info.get("rdb_last_bgsave_status") == "err":
        warnings.append("最近一次后台保存失败")
    if result.get("rdb_bytes") and result.get("disk_free_bytes", 0) < result["rdb_bytes"] * 2:
        warnings.append("磁盘余量不足两份当前 RDB，保存或备份可能失败")
    result["warnings"] = warnings
    return result


class Collector:
    def __init__(self):
        self.snapshot = None
        self.snapshot_bytes = b'{"error": "Collector starting"}\n'
        self.lock = threading.Lock()

    def _publish(self, sample):
        snapshot = {key: value for key, value in sample.items() if not key.startswith('_')}
        payload = json.dumps(snapshot, allow_nan=False).encode() + b"\n"
        with self.lock:
            self.snapshot = snapshot
            self.snapshot_bytes = payload

    def run(self):
        previous = None
        deadline = time.monotonic()
        while True:
            try:
                sample = collect(previous)
                self._publish(sample)
                previous = sample
            except Exception as exc:
                self._publish({"schema_version": 1, "sampled_at": time.time(), "error": str(exc)[:200]})
                previous = None
            deadline += INTERVAL
            now = time.monotonic()
            if deadline < now:
                deadline = now + 0.25  # Skip missed rounds without another full idle period.
            time.sleep(max(0, deadline - now))


def main():
    os.umask(0o077)
    if not hasattr(socket, 'AF_UNIX'):
        raise OSError('Collector requires Unix sockets')
    collector = Collector()
    threading.Thread(target=collector.run, daemon=True).start()

    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            try:
                self.request.settimeout(3)
                if self.rfile.readline(32) != b"snapshot\n":
                    self.wfile.write(b'{"error":"Unsupported operation"}\n')
                    return
                with collector.lock:
                    payload = collector.snapshot_bytes
                self.wfile.write(payload)
            except OSError:
                pass

    socket_path = RUN_DIR / "observer.sock"
    try:
        if not stat.S_ISSOCK(socket_path.lstat().st_mode):
            raise ValueError('Invalid observer socket')
        socket_path.unlink()
    except FileNotFoundError:
        pass
    server = BoundedUnixStreamServer(str(socket_path), Handler, max_workers=8,
                                     busy_response=b'{"error":"Collector busy"}\n')
    os.chmod(socket_path, 0o600)
    server.serve_forever()


if __name__ == "__main__":
    main()
