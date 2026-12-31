"""Render the instance's private DNS configuration before starting services."""
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess

from native import component, dnscrypt_resolvers, resources
from native.environment import internal_port_base, validate
from native.restart import control
from native.rule_updates import checksum, expand, read, EXPANDED_LIMIT
from runtime.atomic_io import atomic_file
from runtime.component import wait_redis, has_port
from runtime.configuration import Compiler, read_bounded
from runtime.custom_env import parse_overrides
from runtime.template_diagnostics import LEGACY, effective_redis_mem4, limits, managed

DATA = Path("/data")
TMP = Path("/tmp")
LISTS = {"force_recurse_list.txt": "force_cn_list.txt",
         "force_dnscrypt_list.txt": "force_nocn_list.txt", "force_forward_list.txt": None}


def template(core, name, compatibility=None):
    path = DATA / name
    if path.exists() or path.is_symlink():
        raw = read_bounded(path)
        if not managed(name, raw, (core / name).read_bytes()):
            if compatibility is not None:
                compatibility.append(name)
            print(f"WARNING: compatibility mode for modified {path}; using user template unchanged", flush=True)
            return raw.decode("utf-8-sig").replace("\r\n", "\n")
    return (core / name).read_text(encoding="utf-8")


def eat(core, action, *args):
    # Some converters print domains to stdout. Never relay them to the logs.
    result = subprocess.run([core / "mosdns", "eat", action, *map(str, args)], timeout=45,
                            check=True, capture_output=True)
    if re.search(rb"(?im)^(error |failed to )", result.stdout):
        raise ValueError("MosDNS converter failed: " + action)
    return result.stdout.decode().strip() if action == "calc" else None


def ttl(value):
    match = re.search(r"[0-9]+", value or "")
    return int(match[0]) if match else 0


def server_ip(env):
    try:
        return str(ipaddress.IPv4Address(env.get("SERVER_IP", "")))
    except ValueError:
        return ""


def substitute(text, flags, values):
    for flag in flags:
        if flag:
            text = text.replace("#" + flag, "")
    return re.sub(r"\{(\w+)\}", lambda m: str(values.get(m[1], m[0])), text)


def unbound(core, text, env, sizing, address, role):
    raw = role == "raw"
    auto = env.get("CNAUTO") != "no"
    port = internal_port_base(env) if auto else int(env["SUITE_DNS_PORT"])
    values = dict(sizing, DNSPORT=port if raw else port + 3, ETHIP=address,
                  DNS_SERVERNAME=env.get("DNS_SERVERNAME") or "LovestDNS", SERVER_IP=server_ip(env))
    flags = ["lowrmem" if sizing["safemem"] else "safemem", "RAWDNS" if raw else "CNAUTO"]
    if values["SERVER_IP"]:
        flags.append("serverip-enable")
    wait_fallback = env.get("STALE_WAIT_MS")
    wait_key = "RAW_STALE_WAIT_MS" if raw else "FORWARD_STALE_WAIT_MS"
    wait = env.get(wait_key) or wait_fallback
    values["STALE_WAIT_MS"] = wait if wait in ("500", "1000", "1800") else "1800"
    if raw:
        max_age = str(env.get("RAW_STALE_MAX_AGE", "")).strip()
        if max_age == "0" or (max_age.isdigit() and 60 <= int(max_age) <= 604800):
            values["STALE_MAX_AGE"] = max_age
        else:
            values["STALE_MAX_AGE"] = "86400"
    else:
        values["STALE_MAX_AGE"] = "0"
    if sizing["FDLIM"] > 1:
        kind = "r" if raw else "f"
        result = eat(core, "calc", sizing["nofile"], sizing["REALCORES"], kind)
        match = re.fullmatch(r"outgoing:(\d+):outgoing_half:(\d+):num-queries-per-thread:(\d+)", result)
        if not match:
            raise ValueError("Invalid MosDNS sizing result")
        for key, value in zip(("outgoing", "outgoing_half", "numQueriesPerThread"), match.groups()):
            values[kind + "_" + key] = value
        flags.append("safeoff")
    if raw:
        flags.append("neg_fetch" if auto and env.get("CNFALL") == "yes" else "pos_fetch")
    else:
        proxy = env.get("SOCKS5", "")
        flags.append("socksok" if has_port(proxy) else "nosocks")
        if has_port(proxy) and proxy.startswith("@") and env.get("AUTO_FORWARD") != "yes":
            text = re.sub(r"(?m)^(?:#CNAUTO)?[ \t]*forward-addr:\s*127\.0\.0\.1@5302[ \t]*$", "", text)
    return substitute(text, flags, values)


def mosdns(text, env, sizing):
    proxy, target = env.get("SOCKS5"), env.get("CUSTOM_FORWARD")
    fall = env.get("CNFALL") == "yes"
    flags = ["socksok" if has_port(proxy) else "nosocks", "cnfall" if fall else "nofall",
             "global_mark_yes" if env.get("USE_MARK_DATA") == "yes" else "global_mark_no",
             {"no": "ipv6no", "yes": "ipv6yes", "only6": "ipv6only6",
              "yes_only6": "ipv6cn_only6"}.get(env.get("IPV6")),
             {"yes": "shuffle", "lite": "liteshuffle", "trnc": "trncshuffle"}.get(env.get("SHUFFLE"))]
    values = {"MSCACHE": sizing["MSCACHE"], "SERVER_IP": server_ip(env)}
    if fall and env.get("EXPIRED_FLUSH") == "yes":
        flags.append("flushd_un_yes")
    if has_port(target):
        host, port = target.rsplit(":", 1)
        values.update(CUSTOM_FORWARD=target, CUSTOM_FORWARD_SERVER=host.strip("[]"), CUSTOM_FORWARD_PORT=port)
        flags.append("customforward-seted")
    if has_port(target) and env.get("AUTO_FORWARD") == "yes":
        flags += ["autoforward-yes", "autoforward-check" if env.get("AUTO_FORWARD_CHECK") == "yes"
                  else "autoforward-nocheck"]
        budget = env.get("AUTO_CHECK_TIMEOUT_MS")
        if env.get("AUTO_FORWARD_CHECK") == "yes" and budget in ("300", "500"):
            flags.append("check-budget")
            values["AUTO_CHECK_TIMEOUT_MS"] = budget
    else:
        flags.append("autoforward-no")
    for key, flag in (("CN_TRACKER", "cntracker-yes"), ("ADDINFO", "addinfo"),
                      ("USE_HOSTS", "usehosts-enable"), ("HTTP_FILE", "http_file_yes")):
        if env.get(key) == "yes":
            flags.append(flag)
    if values["SERVER_IP"] or env.get("USE_HOSTS") == "yes":
        flags.append("usehosts-yes")
    if values["SERVER_IP"]:
        flags.append("serverip-enable")
    for key, flag in (("RULES_TTL", "ttl_rule_ok"), ("CUSTOM_FORWARD_TTL", "CUSTOM_FORWARD_TTL")):
        values[key] = ttl(env.get(key))
        if values[key]:
            flags.append(flag)
    return substitute(text, flags, values)


def dnscrypt(text, env, socks):
    if socks:
        text = re.sub(r"(?m)^force_tcp\s*=.*$", "force_tcp = true", text)
        return substitute(text, ["socksok"], {"SOCKS5": env["SOCKS5"].lstrip("@")})
    return substitute(text, ["ttl_rule_ok"] if ttl(env.get("RULES_TTL")) else [], {})


def seed(path, content):
    if path.is_symlink():
        raise ValueError("Unsafe seed destination")
    if not path.exists():
        with path.open("xb") as stream:
            stream.write(content)


def marker(core):
    folder = TMP / "global_mark"
    folder.mkdir(exist_ok=True)
    packed = folder / "global_mark.dat.xz"
    header = folder / "global_mark.dat.sha"
    unpacked = folder / "global_mark.dat"
    for path in (packed, header, unpacked):
        path.unlink(missing_ok=True)
    try:
        eat(core, "cut")
        value = read(packed)
        if hashlib.sha512(value).hexdigest() != checksum(read(header, 1024), "sha512"):
            raise ValueError("Global marker checksum mismatch")
        atomic_file(unpacked, expand(value))
        eat(core, "spilt")
    finally:
        for path in (packed, header, unpacked):
            path.unlink(missing_ok=True)


def rules(core, env, changed):
    for name, alias in LISTS.items():
        if name in changed or alias in changed:
            eat(core, "list", TMP / name, DATA / name, *([DATA / alias] if alias else []))
    country = "Country-only-cn-private.mmdb"
    if country in changed:
        atomic_file(TMP / "Country.mmdb", read(DATA / country, EXPANDED_LIMIT))
    if "global_mark.dat" in changed:
        marker(core)
    if "custom_cn_mark.txt" in changed:
        eat(core, "list", TMP / "custom_cn_mark.txt", DATA / "custom_cn_mark.txt")
    for name, action in (("force_ttl_rules.txt", "ttl_rules"), ("trackerslist.txt", "trackerslist")):
        if name in changed:
            seed(DATA / name, b"")
            eat(core, action)


def initialize(core):
    for name in ("custom_env.ini", "unbound_custom.conf", "custom_mod.yaml"):
        seed(DATA / name, (core / name).read_bytes())
    overrides = parse_overrides(read_bounded(DATA / "custom_env.ini", 256 * 1024))
    validate(overrides)
    os.environ.update(overrides)
    env = dict(os.environ)
    internal_port_base(env)
    if env.get("CNAUTO") != "no":
        for name in LISTS:
            if name != "force_forward_list.txt" or has_port(env.get("CUSTOM_FORWARD")):
                seed(DATA / name, (core / name).read_bytes())
        folder = DATA / "dnscrypt-resolvers"
        if folder.is_symlink():
            raise ValueError("Unsafe resolver directory")
        folder.mkdir(exist_ok=True, mode=0o700)
        if folder.is_symlink() or not folder.is_dir():
            raise ValueError("Unsafe resolver directory")
        if os.name == "posix" and (stat.S_IMODE(folder.lstat().st_mode) & 0o7077):
            folder.chmod(0o700)
        for asset in (core / folder.name).iterdir():
            seed(folder / asset.name, asset.read_bytes())
        country = "Country-only-cn-private.mmdb"
        if not (DATA / country).exists():
            seed(DATA / country, expand(read(core / (country + ".xz"))))
        if env.get("CN_TRACKER") == "yes" and not (DATA / "trackerslist.txt").exists():
            seed(DATA / "trackerslist.txt", expand(read(core / "trackerslist.txt.xz")))
        if env.get("USE_MARK_DATA") == "yes":
            seed(DATA / "global_mark.dat", read(core / "global_mark.dat"))
            seed(DATA / "custom_cn_mark.txt", b"")
        if ttl(env.get("RULES_TTL")):
            seed(DATA / "force_ttl_rules.txt", b"")
    return env


def local_address():
    # UDP connect only selects a local route, without sending packets.
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("1.0.0.1", 53))
            return sock.getsockname()[0]
    except OSError:
        return "127.0.0.2"


def render(core, env, sizing):
    compatibility = []
    address = local_address()
    auto = env.get("CNAUTO") != "no"
    proxy = has_port(env.get("SOCKS5"))
    redis = substitute(template(core, "redis.conf", compatibility), [], sizing)
    atomic_file(TMP / "redis.conf", redis.encode())
    base = template(core, "unbound.conf", compatibility)
    for role in (("raw", "forward") if auto else ("raw",)):
        path = TMP / f"unbound_{role}.conf"
        atomic_file(path, unbound(core, base, env, sizing, address, role).encode())
        component.prepare_unbound(role)
        subprocess.run([core / "unbound-checkconf", path], check=True, timeout=20)
    if not auto:
        return compatibility
    crypt = template(core, "dnscrypt.toml", compatibility)
    for socks in ((False, True) if proxy else (False,)):
        name = "dnscrypt_socks.toml" if socks else "dnscrypt.toml"
        atomic_file(DATA / "dnscrypt-resolvers" / name, dnscrypt(crypt, env, socks).encode())
        component.prepare_dnscrypt(socks)
    if env.get("USE_HOSTS") == "yes":
        eat(core, "hosts")
    path = TMP / "mosdns.yaml"
    atomic_file(path, mosdns(template(core, path.name, compatibility), env, sizing).encode())
    component.render_mosdns()
    base = path.read_text()
    atomic_file(TMP / "mosdns_base.yaml", base.encode())
    compiled = Compiler(DATA, base, env).compile(read_bounded(DATA / "custom_mod.yaml", 512 * 1024),
                                                 allow_plain_template=True)
    atomic_file(path, compiled.encode())
    return compatibility


def main():
    import resource
    from native.watcher import snapshot, remember
    os.umask(0o077)
    core = Path(os.environ["LOVESTDNS_HOME"]) / "core"
    run = Path(os.environ["SUITE_RUN_DIR"])
    (run / "ready").unlink(missing_ok=True)
    env = initialize(core)
    atomic_file(run / "core-env.json", json.dumps(env).encode())
    budget = resources.service_budget()
    safe = env.get("SAFEMODE") == "yes"
    sizing = limits(budget, os.cpu_count() or 1, resource.getrlimit(resource.RLIMIT_NOFILE)[0], safe)
    sizing["MEM4"] = effective_redis_mem4(budget, env, safe)
    initial = snapshot(env)
    rules(core, env, set(initial))
    compatibility = render(core, env, sizing)
    atomic_file(run / "bootstrap-meta.json", json.dumps({"compatibility_templates": compatibility}).encode())
    if env.get("CNAUTO") != "no":
        dnscrypt_resolvers.reconcile_startup(
            core, DATA, Path(os.environ["SUITE_STATE_DIR"]),
            managed="dnscrypt.toml" not in compatibility)
    remember(initial)
    control("start", "redis")
    wait_redis()
    control("start", "unbound-raw")
    if env.get("CNAUTO") != "no":
        control("start", "dnscrypt")
        if has_port(env.get("SOCKS5")):
            control("start", "dnscrypt-socks")
        control("start", "unbound-forward")
        control("start", "mosdns")
    control("start", "watcher")
    if env.get("UPDATE") != "no":
        control("start", "cron")
        control("start", "updater")
    (run / "ready").touch()


if __name__ == "__main__":
    main()
