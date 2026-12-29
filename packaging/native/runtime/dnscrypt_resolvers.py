"""Verified, anti-rollback management for DNSCrypt resolver and relay lists."""
import base64
from dataclasses import dataclass
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import urllib.parse

from runtime.atomic_io import atomic_file, fsync_dir
from runtime.component import has_port
from runtime.locking import CONFIG_FILES, CORE_RELOAD, maintenance_locks

MINISIGN_PUBLIC_KEY = "RWQf6LRCGA9i53mlYecO4IzT51TGPpvWucNSCh1CBM0QTaLn73Y7GFO3"
ED25519_SPKI_PREFIX = bytes.fromhex("302a300506032b6570032100")
MAX_LIST_BYTES = 4 * 1024 * 1024
MAX_SIG_BYTES = 4096
MAX_LKG_BYTES = 12 * 1024 * 1024
MAX_STATUS_BYTES = 64 * 1024
STATUS_NAME = "dnscrypt-resolvers.json"
LKG_NAME = "dnscrypt-resolvers-lkg.json"
LIST_NAMES = ("public-resolvers.md", "relays.md")
MIRRORS = (
    ("download.dnscrypt.info", "https://download.dnscrypt.info/resolvers-list/v3/{name}"),
    ("raw.githubusercontent.com", "https://raw.githubusercontent.com/DNSCrypt/dnscrypt-resolvers/master/v3/{name}"),
    ("cdn.jsdelivr.net", "https://cdn.jsdelivr.net/gh/DNSCrypt/dnscrypt-resolvers/v3/{name}"),
)
ALLOWED_SOURCE_HOSTS = frozenset({"bundled-seed", "local-disk", "last-known-good", *(host for host, _ in MIRRORS)})

# RFC 8032 Ed25519 curve constants for the zero-dependency verification fallback.
_P = (1 << 255) - 19
_L = (1 << 252) + 27742317777372353535851937790883648493
_D = (-121665 * pow(121666, _P - 2, _P)) % _P
_I = pow(2, (_P - 1) // 4, _P)
_BY = (4 * pow(5, _P - 2, _P)) % _P


def _recover_x(y, sign):
    if y >= _P:
        raise ValueError("Invalid Ed25519 point encoding")
    x2 = ((y * y - 1) * pow(_D * y * y + 1, _P - 2, _P)) % _P
    if x2 == 0:
        if sign:
            raise ValueError("Invalid Ed25519 point sign")
        return 0
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P != 0:
        x = (x * _I) % _P
    if (x * x - x2) % _P != 0:
        raise ValueError("Invalid Ed25519 point")
    if (x & 1) != sign:
        x = _P - x
    return x


_BX = _recover_x(_BY, 0)
_B = (_BX, _BY, 1, (_BX * _BY) % _P)
_NEUTRAL = (0, 1, 1, 0)


def _decode_point(raw):
    if len(raw) != 32:
        raise ValueError("Invalid Ed25519 point length")
    value = int.from_bytes(raw, "little")
    y = value & ((1 << 255) - 1)
    sign = value >> 255
    x = _recover_x(y, sign)
    return (x, y, 1, (x * y) % _P)


def _point_add(p1, p2):
    x1, y1, z1, t1 = p1
    x2, y2, z2, t2 = p2
    a = ((y1 - x1) * (y2 - x2)) % _P
    b = ((y1 + x1) * (y2 + x2)) % _P
    c = (2 * _D * t1 * t2) % _P
    d = (2 * z1 * z2) % _P
    e = (b - a) % _P
    f = (d - c) % _P
    g = (d + c) % _P
    h = (b + a) % _P
    return ((e * f) % _P, (g * h) % _P, (f * g) % _P, (e * h) % _P)


def _scalarmult(point, scalar):
    acc = _NEUTRAL
    addend = point
    while scalar > 0:
        if scalar & 1:
            acc = _point_add(acc, addend)
        addend = _point_add(addend, addend)
        scalar >>= 1
    return acc


def _point_eq(p1, p2):
    x1, y1, z1, _ = p1
    x2, y2, z2, _ = p2
    return (x1 * z2 - x2 * z1) % _P == 0 and (y1 * z2 - y2 * z1) % _P == 0


def _verify_ed25519_pure(raw_pub, signature, message):
    if len(raw_pub) != 32 or len(signature) != 64:
        raise ValueError("Invalid Ed25519 key or signature length")
    s = int.from_bytes(signature[32:], "little")
    if s >= _L:
        raise ValueError("Non-canonical Ed25519 signature scalar")
    r_point = _decode_point(signature[:32])
    a_point = _decode_point(raw_pub)
    h = int.from_bytes(hashlib.sha512(signature[:32] + raw_pub + message).digest(), "little") % _L
    if not _point_eq(_scalarmult(_B, s), _point_add(r_point, _scalarmult(a_point, h))):
        raise ValueError("Ed25519 signature verification failed")


def _verify_ed25519_openssl(raw_pub, signature, message, openssl_bin):
    with tempfile.TemporaryDirectory(prefix="lovestdns-verify-") as folder:
        root = Path(folder)
        os.chmod(root, 0o700)
        key_path = root / "pub.der"
        msg_path = root / "msg.bin"
        sig_path = root / "sig.bin"
        key_path.write_bytes(ED25519_SPKI_PREFIX + raw_pub)
        msg_path.write_bytes(message)
        sig_path.write_bytes(signature)
        result = subprocess.run(
            [openssl_bin, "pkeyutl", "-verify", "-pubin", "-keyform", "DER",
             "-inkey", str(key_path), "-rawin", "-in", str(msg_path), "-sigfile", str(sig_path)],
            capture_output=True, timeout=15, check=False,
        )
        if result.returncode != 0:
            raise ValueError("Ed25519 signature verification failed")


def verify_ed25519(raw_pub, signature, message):
    if len(raw_pub) != 32 or len(signature) != 64:
        raise ValueError("Invalid Ed25519 key or signature length")
    openssl_bin = shutil.which("openssl")
    if openssl_bin:
        _verify_ed25519_openssl(raw_pub, signature, message, openssl_bin)
        return
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError:
        _verify_ed25519_pure(raw_pub, signature, message)
        return
    try:
        Ed25519PublicKey.from_public_bytes(raw_pub).verify(signature, message)
    except Exception as exc:
        raise ValueError("Ed25519 signature verification failed") from exc


class RollbackRejected(ValueError):
    """Raised when a validly-signed resolver list is older than the active list."""

    def __init__(self, filename, current_ts, candidate_ts, source_host=None):
        super().__init__(f"Rejected older {filename} ({candidate_ts} < {current_ts})")
        self.filename = filename
        self.current_ts = current_ts
        self.candidate_ts = candidate_ts
        self.source_host = source_host


@dataclass(frozen=True)
class VerifiedList:
    filename: str
    timestamp: int
    sha256: str
    resolver_count: int
    data: bytes
    minisig: bytes


def _decode_public_key(public_key):
    try:
        raw = base64.b64decode(public_key.encode("ascii"), validate=True)
    except (ValueError, UnicodeEncodeError) as exc:
        raise ValueError("Invalid minisign public key encoding") from exc
    if len(raw) != 42 or raw[:2] != b"Ed":
        raise ValueError("Unsupported minisign public key")
    return raw[2:10], raw[10:]


def count_resolvers(data):
    return len(re.findall(rb"(?m)^sdns://[A-Za-z0-9_-]+[ \t]*\r?$", data))


def verify_minisign(data, sig_bytes, expected_filename, public_key=MINISIGN_PUBLIC_KEY):
    if expected_filename not in LIST_NAMES:
        raise ValueError("Unsupported DNSCrypt list name")
    if not isinstance(data, (bytes, bytearray)) or not 0 < len(data) <= MAX_LIST_BYTES:
        raise ValueError("Resolver list size is invalid")
    if not isinstance(sig_bytes, (bytes, bytearray)) or not 0 < len(sig_bytes) <= MAX_SIG_BYTES:
        raise ValueError("Minisign signature size is invalid")
    data = bytes(data)
    sig_bytes = bytes(sig_bytes)
    key_id, raw_pub = _decode_public_key(public_key)
    try:
        lines = sig_bytes.decode("utf-8").splitlines()
    except UnicodeDecodeError as exc:
        raise ValueError("Minisign file is not valid UTF-8") from exc
    if len(lines) != 4 or not lines[0].startswith("untrusted comment:") or not lines[2].startswith("trusted comment: "):
        raise ValueError("Malformed minisign file")
    try:
        sig_blob = base64.b64decode(lines[1].encode("ascii"), validate=True)
        global_sig = base64.b64decode(lines[3].encode("ascii"), validate=True)
    except (ValueError, UnicodeEncodeError) as exc:
        raise ValueError("Invalid minisign base64 payload") from exc
    if len(sig_blob) != 74 or len(global_sig) != 64:
        raise ValueError("Invalid minisign signature length")
    alg, sig_key_id, data_sig = sig_blob[:2], sig_blob[2:10], sig_blob[10:]
    if alg not in (b"Ed", b"ED"):
        raise ValueError("Unsupported minisign signature algorithm")
    if sig_key_id != key_id:
        raise ValueError("Minisign key ID mismatch")
    message = hashlib.blake2b(data, digest_size=64).digest() if alg == b"ED" else data
    verify_ed25519(raw_pub, data_sig, message)
    trusted_comment = lines[2][len("trusted comment: "):]
    verify_ed25519(raw_pub, global_sig, data_sig + trusted_comment.encode("utf-8"))
    ts_match = re.search(r"(?:^|\t)timestamp:([0-9]{1,12})(?:\t|$)", trusted_comment)
    file_match = re.search(r"(?:^|\t)file:([^\t\r\n]+)(?:\t|$)", trusted_comment)
    if not ts_match or not file_match:
        raise ValueError("Minisign trusted comment missing timestamp or file")
    if file_match.group(1) != expected_filename:
        raise ValueError("Minisign file binding mismatch")
    timestamp = int(ts_match.group(1))
    if timestamp <= 0:
        raise ValueError("Invalid minisign timestamp")
    resolvers = count_resolvers(data)
    if resolvers < 1:
        raise ValueError("Resolver list contains no sdns entries")
    return VerifiedList(
        filename=expected_filename,
        timestamp=timestamp,
        sha256=hashlib.sha256(data).hexdigest(),
        resolver_count=resolvers,
        data=data,
        minisig=sig_bytes,
    )


def compare_candidate(current, candidate, *, source_host=None):
    if current is None:
        return "updated"
    if candidate.timestamp < current.timestamp:
        raise RollbackRejected(candidate.filename, current.timestamp, candidate.timestamp, source_host)
    if candidate.timestamp == current.timestamp:
        if candidate.sha256 == current.sha256 and candidate.minisig == current.minisig:
            return "up_to_date"
        raise ValueError(f"Conflicting content for {candidate.filename} at timestamp {candidate.timestamp}")
    return "updated"


def _read_regular(path, limit):
    path = Path(path)
    if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
        raise ValueError("Resolver input must be a regular file")
    with path.open("rb") as stream:
        value = stream.read(limit + 1)
    if len(value) > limit:
        raise ValueError("Resolver input exceeds size limit")
    return value


def _write_pair(folder, item):
    folder = Path(folder)
    if folder.is_symlink():
        raise ValueError("Unsafe resolver directory")
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    data_path = folder / item.filename
    sig_path = folder / (item.filename + ".minisig")
    if data_path.is_symlink() or sig_path.is_symlink():
        raise ValueError("Unsafe resolver destination")
    atomic_file(data_path, item.data)
    atomic_file(sig_path, item.minisig)
    fsync_dir(folder)


def load_verified_pair(folder, filename, public_key=MINISIGN_PUBLIC_KEY):
    folder = Path(folder)
    data_path = folder / filename
    sig_path = folder / (filename + ".minisig")
    if not data_path.exists() or not sig_path.exists():
        return None
    data = _read_regular(data_path, MAX_LIST_BYTES)
    sig = _read_regular(sig_path, MAX_SIG_BYTES)
    return verify_minisign(data, sig, filename, public_key=public_key)


def load_lkg(state_dir, public_key=MINISIGN_PUBLIC_KEY):
    path = Path(state_dir) / LKG_NAME
    if not path.exists():
        return {}
    try:
        raw = json.loads(_read_regular(path, MAX_LKG_BYTES))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict) or raw.get("schema_version") != 1:
        return {}
    items = raw.get("lists")
    if not isinstance(items, dict):
        return {}
    verified = {}
    for name in LIST_NAMES:
        entry = items.get(name)
        if not isinstance(entry, dict):
            continue
        try:
            data = base64.b64decode(entry["data"].encode("ascii"), validate=True)
            sig = base64.b64decode(entry["minisig"].encode("ascii"), validate=True)
            item = verify_minisign(data, sig, name, public_key=public_key)
            source_host = entry.get("source_host")
            if source_host not in ALLOWED_SOURCE_HOSTS:
                source_host = "last-known-good"
            updated_at = entry.get("updated_at")
            if not isinstance(updated_at, (int, float)) or updated_at <= 0:
                updated_at = None
            verified[name] = (item, source_host, updated_at)
        except (KeyError, AttributeError, ValueError, TypeError):
            continue
    return verified


def save_lkg(state_dir, entries):
    state_dir = Path(state_dir)
    if state_dir.is_symlink():
        raise ValueError("Unsafe state directory")
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    payload = {"schema_version": 1, "lists": {}}
    for name, (item, source_host, updated_at) in entries.items():
        if name not in LIST_NAMES:
            continue
        payload["lists"][name] = {
            "signed_at": item.timestamp,
            "sha256": item.sha256,
            "resolver_count": item.resolver_count,
            "source_host": source_host if source_host in ALLOWED_SOURCE_HOSTS else "last-known-good",
            "updated_at": updated_at,
            "data": base64.b64encode(item.data).decode("ascii"),
            "minisig": base64.b64encode(item.minisig).decode("ascii"),
        }
    atomic_file(state_dir / LKG_NAME, json.dumps(payload, sort_keys=True).encode("utf-8"))


def load_status(state_dir):
    path = Path(state_dir) / STATUS_NAME
    if not path.exists():
        return {}
    try:
        value = json.loads(_read_regular(path, MAX_STATUS_BYTES))
        return value if isinstance(value, dict) and value.get("schema_version") == 1 else {}
    except (OSError, ValueError):
        return {}


def save_status(state_dir, payload):
    state_dir = Path(state_dir)
    if state_dir.is_symlink():
        raise ValueError("Unsafe state directory")
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    atomic_file(state_dir / STATUS_NAME, json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8"))


def _list_meta(item, source_host, updated_at):
    if item is None:
        return None
    return {
        "signed_at": item.timestamp,
        "updated_at": updated_at,
        "source_host": source_host if source_host in ALLOWED_SOURCE_HOSTS else None,
        "resolver_count": item.resolver_count,
        "sha256": item.sha256,
    }


def _file_mtime(path):
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def reconcile_startup(core, data_dir, state_dir, *, managed=True, public_key=MINISIGN_PUBLIC_KEY):
    """Ensure managed resolver files never start with missing, invalid, or rolled-back lists."""
    core = Path(core)
    data_dir = Path(data_dir)
    state_dir = Path(state_dir)
    active_dir = data_dir / "dnscrypt-resolvers"
    seed_dir = core / "dnscrypt-resolvers"
    previous_status = load_status(state_dir)
    now = time.time()

    if not managed:
        lists_meta = {}
        for name in LIST_NAMES:
            try:
                item = load_verified_pair(active_dir, name, public_key=public_key)
            except ValueError:
                item = None
            lists_meta[name] = _list_meta(item, "local-disk", _file_mtime(active_dir / name))
        status = {
            "schema_version": 1,
            "managed": False,
            "last_check_at": now,
            "last_result": "unmanaged",
            "rollback_blocked_count": int(previous_status.get("rollback_blocked_count", 0)),
            "lists": lists_meta,
        }
        save_status(state_dir, status)
        return status

    lkg = load_lkg(state_dir, public_key=public_key)
    selected = {}
    repaired = False
    rollback_recovered = False

    for name in LIST_NAMES:
        candidates = []
        active_item = None
        try:
            active_item = load_verified_pair(active_dir, name, public_key=public_key)
        except ValueError:
            active_item = None
        prev_meta = (previous_status.get("lists") or {}).get(name) or {}
        if active_item is not None:
            active_source = prev_meta.get("source_host") if prev_meta.get("sha256") == active_item.sha256 else "local-disk"
            active_updated = prev_meta.get("updated_at") if prev_meta.get("sha256") == active_item.sha256 else _file_mtime(active_dir / name)
            candidates.append((active_item.timestamp, 3, active_item, active_source or "local-disk", active_updated))
        if name in lkg:
            lkg_item, lkg_source, lkg_updated = lkg[name]
            candidates.append((lkg_item.timestamp, 2, lkg_item, lkg_source, lkg_updated))
        try:
            seed_item = load_verified_pair(seed_dir, name, public_key=public_key)
        except ValueError:
            seed_item = None
        if seed_item is not None:
            candidates.append((seed_item.timestamp, 1, seed_item, "bundled-seed", now))

        if not candidates:
            continue
        candidates.sort(key=lambda row: (row[0], row[1]), reverse=True)
        _, _, best_item, best_source, best_updated = candidates[0]
        needs_write = (
            active_item is None
            or best_item.timestamp > active_item.timestamp
            or best_item.sha256 != active_item.sha256
            or best_item.minisig != active_item.minisig
        )
        if needs_write:
            if active_item is not None and best_item.timestamp > active_item.timestamp:
                rollback_recovered = True
            _write_pair(active_dir, best_item)
            repaired = True
            best_updated = now
        selected[name] = (best_item, best_source, best_updated)

    if selected:
        save_lkg(state_dir, selected)

    status = {
        "schema_version": 1,
        "managed": True,
        "last_check_at": now,
        "last_result": "repaired" if repaired else "up_to_date",
        "rollback_blocked_count": int(previous_status.get("rollback_blocked_count", 0)) + (1 if rollback_recovered else 0),
        "lists": {name: _list_meta(*selected[name]) if name in selected else None for name in LIST_NAMES},
    }
    save_status(state_dir, status)
    if repaired:
        print("DNSCrypt resolver lists reconciled to latest verified snapshot", flush=True)
    return status


def is_managed_instance(run_dir, data_dir):
    meta_path = Path(run_dir) / "bootstrap-meta.json"
    if meta_path.is_file() and not meta_path.is_symlink():
        try:
            meta = json.loads(_read_regular(meta_path, 4096))
            compat = meta.get("compatibility_templates")
            if isinstance(compat, list):
                return "dnscrypt.toml" not in compat
        except (OSError, ValueError):
            pass
    config_path = Path(data_dir) / "dnscrypt-resolvers/dnscrypt.toml"
    if config_path.is_file() and not config_path.is_symlink():
        try:
            text = _read_regular(config_path, 256 * 1024).decode("utf-8", errors="ignore")
            return bool(re.search(r"(?m)^\s*urls\s*=\s*\[\s*\]\s*$", text))
        except OSError:
            return False
    return False


def _fetch_pair_from_mirror(filename, template, deadline, home, env, downloader):
    data_url = template.format(name=filename)
    sig_url = data_url + ".minisig"
    transports = [env, {**env, "SOCKS5": ""}] if has_port(env.get("SOCKS5")) else [env]
    last_error = None
    for transport in transports:
        try:
            sig = downloader(sig_url, MAX_SIG_BYTES, deadline, home, transport)
            data = downloader(data_url, MAX_LIST_BYTES, deadline, home, transport)
            return data, sig
        except (OSError, ValueError, http.client.HTTPException, subprocess.SubprocessError) as exc:
            last_error = exc
    raise last_error or OSError("Mirror fetch failed")


def verify_with_binary(home, data_dir, staged_updates):
    """Independently verify staged resolver lists with dnscrypt-proxy -check when available."""
    binary = Path(home) / "dnscrypt-proxy"
    active_dir = Path(data_dir) / "dnscrypt-resolvers"
    config = active_dir / "dnscrypt.toml"
    if os.name != "posix" or not binary.is_file() or not os.access(binary, os.X_OK) or not config.is_file():
        return False
    with tempfile.TemporaryDirectory(prefix="lovestdns-dnscrypt-check-") as folder:
        root = Path(folder)
        os.chmod(root, 0o700)
        atomic_file(root / "dnscrypt.toml", _read_regular(config, 256 * 1024))
        for name in LIST_NAMES:
            if name in staged_updates:
                item = staged_updates[name][0]
                (root / name).write_bytes(item.data)
                (root / (name + ".minisig")).write_bytes(item.minisig)
            else:
                src_data = active_dir / name
                src_sig = active_dir / (name + ".minisig")
                if src_data.is_file() and src_sig.is_file():
                    (root / name).write_bytes(_read_regular(src_data, MAX_LIST_BYTES))
                    (root / (name + ".minisig")).write_bytes(_read_regular(src_sig, MAX_SIG_BYTES))
        result = subprocess.run(
            [str(binary), "-config", str(root / "dnscrypt.toml"), "-check"],
            cwd=str(root), capture_output=True, timeout=20, check=False,
        )
        if result.returncode != 0:
            raise ValueError("dnscrypt-proxy -check rejected staged resolver lists")
    return True


def _restart_dnscrypt(core, env, active_before):
    from native import restart
    targets = ["dnscrypt"]
    if has_port(env.get("SOCKS5")) or active_before.get("dnscrypt-socks"):
        targets.append("dnscrypt-socks")
    for name in targets:
        if core.states().get(name, {}).get("statename") in restart.ACTIVE:
            restart.control("stop", name)
        restart.control("start", name)
        core.wait_running(name)


def apply_updates(core, home, env, updates):
    """Atomically install newer verified resolver lists and roll back if dnscrypt fails."""
    if not updates:
        return []
    verify_with_binary(home, core.data, updates)
    active_dir = core.data / "dnscrypt-resolvers"
    with maintenance_locks(core.state, CORE_RELOAD, CONFIG_FILES, timeout=90):
        states = core.states()
        active_before = {name: states.get(name, {}).get("statename") in {"RUNNING", "STARTING", "BACKOFF"}
                         for name in ("dnscrypt", "dnscrypt-socks")}
        previous = {}
        for name in updates:
            for suffix in ("", ".minisig"):
                path = active_dir / (name + suffix)
                previous[path] = _read_regular(path, MAX_LIST_BYTES) if path.is_file() else None
        try:
            for item, _host in updates.values():
                _write_pair(active_dir, item)
            _restart_dnscrypt(core, env, active_before)
            core.probe()
        except Exception:
            for path, old in previous.items():
                if old is None:
                    path.unlink(missing_ok=True)
                else:
                    atomic_file(path, old)
            fsync_dir(active_dir)
            try:
                _restart_dnscrypt(core, env, active_before)
            except Exception:
                pass
            raise
    return [str(active_dir / name) for name in sorted(updates)]


def refresh(core, home, env, deadline, downloader, *, public_key=MINISIGN_PUBLIC_KEY):
    """Fetch, verify, anti-rollback check, and apply DNSCrypt resolver list updates."""
    if env.get("CNAUTO") == "no":
        return None
    active_dir = core.data / "dnscrypt-resolvers"
    if not active_dir.is_dir() and not (Path(home) / "dnscrypt-resolvers").is_dir():
        return None
    now = time.time()
    previous_status = load_status(core.state)
    blocked = int(previous_status.get("rollback_blocked_count", 0))

    if not is_managed_instance(core.run, core.data):
        status = {
            "schema_version": 1,
            "managed": False,
            "last_check_at": now,
            "last_result": "unmanaged",
            "rollback_blocked_count": blocked,
            "lists": previous_status.get("lists") or {},
        }
        save_status(core.state, status)
        return status

    lkg = load_lkg(core.state, public_key=public_key)
    current = {}
    for name in LIST_NAMES:
        try:
            current[name] = load_verified_pair(active_dir, name, public_key=public_key)
        except ValueError:
            current[name] = lkg[name][0] if name in lkg else None

    updates = {}
    new_lkg = dict(lkg)
    had_rollback = False
    had_failure = False

    for name in LIST_NAMES:
        cur = current.get(name)
        prev_meta = (previous_status.get("lists") or {}).get(name) or {}
        if cur is not None and name not in new_lkg:
            new_lkg[name] = (cur, prev_meta.get("source_host") or "local-disk", prev_meta.get("updated_at") or _file_mtime(active_dir / name))

        succeeded = False
        best_candidate = None
        best_host = None
        for host, template in MIRRORS:
            try:
                data, sig = _fetch_pair_from_mirror(name, template, deadline, home, env, downloader)
                candidate = verify_minisign(data, sig, name, public_key=public_key)
                relation = compare_candidate(cur, candidate, source_host=host)
                if relation == "updated":
                    if best_candidate is None or candidate.timestamp > best_candidate.timestamp:
                        best_candidate = candidate
                        best_host = host
                    succeeded = True
                    break
                # Already up to date on an authoritative mirror.
                succeeded = True
                if name in new_lkg and new_lkg[name][1] in ("local-disk", "bundled-seed"):
                    new_lkg[name] = (cur, host, new_lkg[name][2] or now)
                break
            except RollbackRejected:
                blocked += 1
                had_rollback = True
                print(f"DNSCrypt {name}: rejected older snapshot from {host}; trying next mirror", flush=True)
            except (OSError, ValueError, http.client.HTTPException, subprocess.SubprocessError) as exc:
                print(f"DNSCrypt {name}: {type(exc).__name__} from {host}; trying next mirror", flush=True)

        if best_candidate is not None:
            updates[name] = (best_candidate, best_host)
        elif not succeeded:
            had_failure = True

    changed_files = []
    apply_error = False
    if updates:
        try:
            changed_files = apply_updates(core, home, env, updates)
            applied_at = time.time()
            for name, (item, host) in updates.items():
                new_lkg[name] = (item, host, applied_at)
        except Exception as exc:
            apply_error = True
            print(f"DNSCrypt resolver apply failed ({type(exc).__name__}); kept last verified list", flush=True)

    if new_lkg:
        save_lkg(core.state, new_lkg)

    if apply_error:
        last_result = "failed"
    elif changed_files:
        last_result = "updated"
    elif had_rollback and had_failure:
        last_result = "rollback_blocked"
    elif had_failure:
        last_result = "failed"
    elif had_rollback:
        last_result = "rollback_blocked"
    else:
        last_result = "up_to_date"

    status = {
        "schema_version": 1,
        "managed": True,
        "last_check_at": time.time(),
        "last_result": last_result,
        "rollback_blocked_count": blocked,
        "lists": {name: _list_meta(*new_lkg[name]) if name in new_lkg else None for name in LIST_NAMES},
    }
    save_status(core.state, status)
    return status
