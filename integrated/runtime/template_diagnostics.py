"""Shared by bootstrap, the standalone host installer and read-only diagnostics."""
import difflib
import hashlib
import os
import re
import stat

TEMPLATE_NAMES = ("redis.conf", "unbound.conf", "mosdns.yaml", "dnscrypt.toml")
MIB = 1024 ** 2
MAX_BYTES = 2 * MIB
# Both the original defaults and the adapted native copies are known defaults.
LEGACY = {
    "mosdns.yaml": {"96b75b07b0493bd9b6276b00bccc49ee962efcbb63c5e3a83ec9d8563a4aa315",
                    "177068d6704a820100b248f8e7662caa0a45fb506b5e375fe897adbf51a2acc9",
                    "3454c47126682d077279771e16b51dee17e93889fce136e714d40d1540839fe5",
                    "e2c3a057b7ba312c9b2d58054118ddd1bc712fce146270685868d68bd1ba9585"},
    # Rendered copies with a fixed maxmemory are user settings, even if only that line differs.
    "redis.conf": {"23fc798d2495ca929b9d6b57b004ffc4b4be57880d2d5c5439dc6b359c1959c2"},
    "dnscrypt.toml": {"4070d906fcbaef126c43a89e2b2e6331400b833ed41412e3dafc65660acd9ee3",
                      "de0d9301e352f2d0b64b95e23a46663170264e6a5fa837fc2bb2cbf1b5696345",
                      "7d65abec76c34462231d62399e495cffd7d7594edf1a4ddda185aa044c077d42"},
    "unbound.conf": {"8ab357359e82c2cb23621595747512e7f74ee9a45d3cfc7f949ff15a76869242",
                     "55718fa7e43229f1692f08dcfd208b3228a3282d411aec975657c454aa5cc6fb",
                     "7629d762ca9541e11e115cc00dea17aa02cd0c840d6992c4ac9414bda09d48f6",
                     "29d410221cfb98e6f3bed217d194731a6957f60d0ab4ad7f7a06f71888fd6bd6",
                     "7b24c4a24f59353cad764f0f132881b46904dc3c508df0fbd11685c17db22b41"},
}


def limits(memory, cpus, nofile, safe):
    # Strict lower bounds in MiB. Keep the historical Redis and slab sizes.
    tiers = (
        (16000, 12, "1500m", "3000m", 10000000, "4500mb", 1024000),
        (12000, 8, "1000m", "2000m", 1000000, "3000mb", 1024000),
        (8000, 6, "800m", "1600m", 1000000, "1800mb", 1024000),
        (6000, 4, "500m", "1000m", 500000, "1500mb", 102400),
        (4000, 2, "400m", "800m", 500000, "900mb", 10240),
        (2500, 2, "220m", "450m", 500000, "750mb", 10240),
        (2000, 2, "200m", "400m", 200, "450mb", 10240),
        (500, 1, "50m", "100m", 200, "100mb", 1024),
        (-1, 1, "100k", "200k", 200, "16mb", 1024),
    )
    size = 0 if safe else memory
    _, maximum, m1, m2, m3, m4, cache = next(row for row in tiers if size > row[0])
    real = max(1, min(cpus, 12))
    cores = min(real, maximum)
    low = size <= 2000
    fd = max(1, min(4096, nofile // (2 * real) - real * 3))
    return dict(MEM1=m1, MEM2=m2, MEM3=m3, MEM4=m4, MSCACHE=cache, CORES=cores,
                POWCORES=1 if low else 8 if cores > 6 else 4 if cores > 3 else 2,
                FDLIM=1 if low else fd, safemem=low, REALCORES=real, nofile=nofile)


def managed(name, raw, builtin):
    return raw == builtin or hashlib.sha256(raw).hexdigest() in LEGACY[name]


def read_file(path, limit=MAX_BYTES):
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError("Refusing symbolic link")
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
        raise ValueError("Unsafe or oversized template")
    flags = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with open(path, "rb", opener=lambda p, mode: os.open(p, mode | flags)) as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())):
            raise ValueError("Template changed while opening")
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("Oversized template")
    return raw


def inspect(data, core, name):
    if name not in TEMPLATE_NAMES:
        raise ValueError("Unknown template")
    try:
        raw = read_file(data / name)
    except FileNotFoundError:
        return "missing", None, None
    builtin = read_file(core / name)
    return ("managed" if managed(name, raw, builtin) else "compatibility"), raw, builtin


def semantic_diff(builtin, raw, *, preview=True):
    # Preserve indentation and conditional switches consumed by bootstrap.
    switches = (
        "#CNAUTO", "#RAWDNS", "#safemem", "#lowrmem", "#safeoff", "#pos_fetch", "#neg_fetch",
        "#usehosts-", "#serverip-", "#cntracker-", "#ttl_rule_ok", "#socksok", "#nosocks",
        "#autoforward-", "#customforward-", "#cnfall", "#nofall", "#global_mark_", "#ipv6",
        "#shuffle", "#liteshuffle", "#trncshuffle", "#addinfo", "#flushd_un_yes", "#CUSTOM_FORWARD_TTL",
        "#http_file_yes", "##zones_",
    )

    def lines(content):
        result = []
        for line in content.decode("utf-8-sig").splitlines():
            text = line.strip()
            if not text or (text.startswith("#") and not text.startswith(switches)):
                continue
            result.append(line.rstrip())
            if len(result) > 20000:
                raise ValueError("Too many template lines")
        return result

    old, new = lines(builtin), lines(raw)
    result = []
    for group in difflib.SequenceMatcher(None, old, new).get_grouped_opcodes(1):
        for op, a, b, c, d in group:
            changes = (("same", old[a:b]),) if op == "equal" else (("remove", old[a:b]), ("add", new[c:d]))
            for kind, rows in changes:
                for text in rows:
                    # Browser previews never echo arbitrary user values, even in
                    # multi-line keys, resolver URLs, comments or custom YAML.
                    if preview and kind == "add" and not re.fullmatch(
                            r"\s*(?:maxmemory\s+(?:[0-9]{1,16}[kmg]?b?|\{MEM4\})|"
                            r"maxmemory-policy\s+(?:(?:allkeys|volatile)-(?:lfu|lru|random)|volatile-ttl|noeviction)|"
                            r"(?:timeout|port|databases|qtime|cache-min-ttl|cache-max-ttl|max_clients)"
                            r"\s*[:= ]\s*[0-9]{1,10})", text, re.I):
                        text = "（自定义内容已隐藏，请在主机上查看）"
                    if preview and len(result) == 48:
                        return result + [{"kind": "same", "text": "… 其余差异请在主机上查看"}]
                    result.append({"kind": kind, "text": text[:240] if preview else text})
    return result


def redis_limit(raw):
    fixed = None
    units = {"": 1, "b": 1, "k": 1000, "kb": 1024, "m": 10**6, "mb": MIB, "g": 10**9, "gb": 1024**3}
    for line in raw.decode("utf-8-sig").splitlines():
        if not re.match(r"^\s*maxmemory\s", line, re.I):
            continue
        value = line.strip()[len("maxmemory"):].split("#", 1)[0].strip().strip("'\"").lower()
        if value == "{mem4}":
            fixed = None
            continue
        match = re.fullmatch(r"([0-9]{1,16})([kmg]?b?)", value)
        if not match or int(match[1]) * units[match[2]] >= 2**53:
            raise ValueError("Invalid Redis memory limit")
        fixed = int(match[1]) * units[match[2]]
    return fixed


def redis_maxmemory_override(env):
    raw = str(env.get("REDIS_MAXMEMORY_MB", "")).strip()
    if not raw:
        return None
    if not raw.isdigit() or not 16 <= int(raw) <= 32768:
        raise ValueError("Invalid REDIS_MAXMEMORY_MB")
    return int(raw)


def effective_redis_mem4(memory, env, safe):
    override = redis_maxmemory_override(env)
    if override is not None and not safe:
        return f"{min(override, memory)}mb"
    return limits(memory, 1, 1024, safe)["MEM4"]


def redis_memory(raw, sample, env, available):
    budget = int(env.get("CACHE_BUDGET_MB", "4096"))
    if not 32 <= budget <= 65536:
        raise ValueError("Invalid cache budget")
    redis = sample.get("redis")
    info = redis.get("info") if isinstance(redis, dict) and redis.get("available") is True else None
    used = info.get("used_memory") if isinstance(info, dict) else None
    if type(used) is not int or not 0 <= used < 2**53:
        used = None
    fixed = redis_limit(raw)
    safe = env.get("SAFEMODE") == "yes"
    override = redis_maxmemory_override(env)

    def target(size):
        return int(effective_redis_mem4(min(size, available), env, safe)[:-2]) * MIB

    effective = min(budget, available)
    maximum = target(budget)
    required = max(fixed or 0, ((used or 0) * 115 + 99) // 100)
    risk = maximum < required
    # A budget change must work with the existing override and available memory.
    recommended = None
    if risk and not safe:
        candidates = (override,) if override is not None else (512, 2048, 2560, 4096, 6144, 8192, 12288, 16384)
        for size in candidates:
            if size > budget and target(size) >= required:
                recommended = size
                break
    recommended_redis = None
    if risk and not safe:
        needed_mb = max(16, (required + MIB - 1) // MIB)
        ceiling = env.get("MEMORY_MAX_MB")
        half_ceiling = int(ceiling) // 2 if str(ceiling or "").isdigit() else effective
        if needed_mb <= min(effective, half_ceiling, 32768):
            recommended_redis = needed_mb
    return dict(current_maxmemory_bytes=fixed, target_maxmemory_bytes=maximum, used_memory_bytes=used,
                cache_budget_mb=budget, redis_maxmemory_mb=override, memory_risk=risk,
                recommended_budget_mb=recommended, recommended_redis_maxmemory_mb=recommended_redis)


def effective_env(data, env, parse_overrides):
    try:
        overrides = parse_overrides(read_file(data / "custom_env.ini", 256 * 1024))
    except FileNotFoundError:
        overrides = {}
    return {**env, **overrides}
