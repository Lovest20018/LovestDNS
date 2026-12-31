"""Contracts for the native renderers, cache identity and minimal reloads."""
import hashlib
import importlib.util
import itertools
import json
import os
from pathlib import Path
import re
import runpy
import sys
from types import SimpleNamespace

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = ROOT / "packaging/templates"
DEFAULTS = runpy.run_path(str(ROOT / "packaging/native/install.py"))["DEFAULTS"]


@pytest.fixture
def native(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(ROOT / "integrated"))
    folder = ROOT / "packaging/native/runtime"
    for key in tuple(sys.modules):
        if key == "native" or key.startswith("native."):
            monkeypatch.delitem(sys.modules, key)
    spec = importlib.util.spec_from_file_location("native", folder / "__init__.py",
                                                  submodule_search_locations=[str(folder)])
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "native", module)
    spec.loader.exec_module(module)
    from native import bootstrap, watcher
    for name in ("data", "tmp"):
        (tmp_path / name).mkdir()
    monkeypatch.setattr(bootstrap, "DATA", tmp_path / "data")
    monkeypatch.setattr(bootstrap, "TMP", tmp_path / "tmp")
    monkeypatch.setattr(watcher, "STATE", tmp_path / "tmp/inputs.json")
    return bootstrap, watcher


def test_native_entrypoint_prepares_supervisor_directories_before_recovery(native, monkeypatch, tmp_path):
    from native import entrypoint
    state, run = tmp_path / "state", tmp_path / "run"
    for key, value in {"LOVESTDNS_HOME": tmp_path, "SUITE_STATE_DIR": state,
                       "SUITE_RUN_DIR": run, "LOVESTDNS_SYSTEMD": "1"}.items():
        monkeypatch.setenv(key, str(value))
    monkeypatch.setattr(entrypoint, "Path", lambda path: tmp_path / "data" if path == "/data" else Path(path))
    monkeypatch.setattr(entrypoint, "os", SimpleNamespace(environ=os.environ, umask=lambda _: None))

    def check_paths(_):
        for path in (state, state / "logs", run):
            assert path.is_dir()
            if os.name == "posix":
                assert path.stat().st_mode & 0o777 == 0o700
        raise StopIteration

    monkeypatch.setattr(entrypoint, "recover_boot", check_paths)
    with pytest.raises(StopIteration):
        entrypoint.main()
    log = state / "logs/supervisord.log"
    log.write_text("keep")
    with pytest.raises(StopIteration):
        entrypoint.main()
    assert log.read_text() == "keep"


@pytest.mark.parametrize("auto,fall,ipv6", itertools.product(("yes", "no"), ("yes", "no"),
                                                            ("no", "yes", "only6", "yes_only6", "raw")))
def test_render_matrix(native, monkeypatch, auto, fall, ipv6):
    b, watcher = native
    env = dict(DEFAULTS, CNAUTO=auto, CNFALL=fall, IPV6=ipv6, INTERNAL_PORT_BASE="15301",
               SUITE_DNS_PORT="15453", SERVER_IP="192.0.2.1")
    monkeypatch.setattr(b, "eat", lambda *args: "outgoing:120:outgoing_half:60:num-queries-per-thread:30")
    for i, proxy in enumerate(("IP:PORT", "127.0.0.1:1080", "@127.0.0.1:1080", "@127.0.0.1:1080")):
        safe = i == 0
        enabled = "yes" if i % 2 else "no"
        env.update(SOCKS5=proxy, USE_MARK_DATA=enabled, CN_TRACKER=enabled, ADDINFO=enabled,
                   SHUFFLE=("no", "yes", "lite", "trnc")[i], RULES_TTL="120" if i else "0",
                   CUSTOM_FORWARD="IP:PORT" if not i else "[2001:db8::1]:5053", CUSTOM_FORWARD_TTL="30",
                   AUTO_FORWARD="yes" if i in (1, 3) else "no", AUTO_FORWARD_CHECK="yes" if i == 1 else "no")
        size = b.limits(8192, 8, 1048576, safe)
        assert "dbfilename redis_dns_v2.rdb\n" in b.substitute(b.template(TEMPLATES, "redis.conf"), [], size)
        text = b.template(TEMPLATES, "unbound.conf")
        for role in (("raw", "forward") if auto == "yes" else ("raw",)):
            conf = b.unbound(TEMPLATES, text, env, size, "192.0.2.5", role)
            active = "\n".join(line.strip() for line in conf.splitlines() if not line.lstrip().startswith("#"))
            assert "{" not in active and "secret-seed:" not in active
            assert re.findall(r"redis-logical-db: (\d)", active) == ["0" if role == "raw" else "1"]
            assert f"port: {15453 if auto == 'no' else 15301 if role == 'raw' else 15304}\n" in active
            assert ("outgoing-num-tcp: 60" in active) == (not safe)
            if role == "forward":
                assert ("@5302" in active) == (i != 2)
                assert ("@5303" in active) == bool(i)
            else:
                assert ('target-fetch-policy: "0 0 0 0 0"' in active) == (auto == fall == "yes")
        if auto == "no":
            assert set(watcher.inputs(env)) == {"named.cache"}
            continue
        raw = b.mosdns(b.template(TEMPLATES, "mosdns.yaml"), env, size)
        raw = b.component.remap_mosdns_upstreams(raw, 15301)
        compiled = b.Compiler(b.DATA, raw, env).compile(b"")
        plugins = {p["tag"]: p["args"] for p in yaml.safe_load(compiled)["plugins"] if "args" in p}
        assert ("cn_test" in plugins) == (fall == "yes")
        assert ("force_forward" in plugins) == bool(i)
        assert ("try_auto_check" in plugins) == (i == 1)
        assert ("global_mark" in plugins) == (enabled == "yes")
        assert ("force_ttl_rules" in plugins) == bool(i)
        assert "udp://127.0.0.1:15301" in str(plugins["local_unbound"])
        assert plugins["usehosts"]["entries"] == ["lovest.dns 192.0.2.1", "paopao.dns 192.0.2.1"]
        assert ("cn_tracker_list.txt" in str(plugins)) == (enabled == "yes")
        assert ("addinfo" in str(plugins)) == (enabled == "yes")
        assert ("shuffle" in str(plugins)) == bool(i)
        assert ("prefer_ipv4" in str(plugins)) == (ipv6 in ("only6", "yes_only6"))
        assert ("IPv6=no" in str(plugins)) == (ipv6 == "no")
        assert ("IPv6=yes" in str(plugins)) == (ipv6 == "yes")
        if i:
            assert "ttl 0-120" in str(plugins) and "ttl 30-0" in str(plugins)
            assert "udp://[2001:db8::1]:5053" in str(plugins)
        for socks in ((True, False) if i else (False,)):
            crypt = b.dnscrypt(b.template(TEMPLATES, "dnscrypt.toml"), env, socks)
            parsed = b.component.shared.tomllib.loads(crypt)
            assert parsed["force_tcp"] == socks
            assert ("forwarding_rules" in parsed) == (bool(i) and not socks)
            if socks:
                assert parsed["proxy"] == "socks5://127.0.0.1:1080"


@pytest.mark.parametrize("name", ("unbound.conf", "redis.conf", "mosdns.yaml", "dnscrypt.toml"))
def test_preserve_user_templates(native, name, monkeypatch, capsys):
    b, _ = native
    path = b.DATA / name
    path.write_bytes(b"old fixture")
    monkeypatch.setitem(b.LEGACY, name, {hashlib.sha256(path.read_bytes()).hexdigest()})
    assert b.template(TEMPLATES, name) == (TEMPLATES / name).read_text()
    assert path.read_bytes() == b"old fixture" and not capsys.readouterr().out
    path.write_bytes(b"# user settings\n")
    assert b.template(TEMPLATES, name) == "# user settings\n"
    assert "compatibility mode" in capsys.readouterr().out and path.read_bytes() == b"# user settings\n"


def test_rules_seed_and_marker_checksum(native, tmp_path, monkeypatch):
    b, _ = native
    build = runpy.run_path(str(ROOT / "scripts/build-native-package.py"))
    core = tmp_path / "pkg/core"
    build["install_inputs"](core)
    assert len(json.loads((core.parent / "rules-seed.lock.json").read_text())["files"]) == 8
    content = (core / "global_mark.dat").read_bytes()
    assert b.checksum(content[-1024:], "sha512") == hashlib.sha512(content[:-1024]).hexdigest()
    assert b.ttl("123 + 456") == 123 and b.ttl("") == 0
    original = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda p: b"changed" if p.name == "named.cache" else original(p))
    with pytest.raises(ValueError, match="checksum"):
        build["install_inputs"](tmp_path / "bad/core")


def test_tier_edges_and_limits(native):
    b, _ = native
    for n, size in zip((500, 501, 2001, 2501, 4001, 6001, 8001, 12001, 16001),
                       ("16mb", "100mb", "450mb", "750mb", "900mb", "1500mb", "1800mb", "3000mb", "4500mb")):
        value = b.limits(n, 32, 1048576, False)
        assert value["MEM4"] == size and value["FDLIM"] == (1 if n <= 2000 else 4096)
    assert b.limits(18000, 32, 1048576, True)["POWCORES"] == 1


@pytest.mark.parametrize("filename,expected", [
    ("force_cn_list.txt", ["mosdns"]), ("force_nocn_list.txt", ["mosdns"]),
    ("force_recurse_list.txt", ["mosdns"]), ("force_dnscrypt_list.txt", ["mosdns"]),
    ("force_forward_list.txt", ["mosdns"]), ("force_ttl_rules.txt", ["dnscrypt", "mosdns"]),
    ("named.cache", ["unbound-raw"]), ("custom_cn_mark.txt", ["mosdns"]), ("trackerslist.txt", ["mosdns"])])
def test_serialized_minimal_reload(native, filename, expected, monkeypatch, tmp_path):
    b, watcher = native
    from runtime.locking import maintenance_locks, MaintenanceBusy
    core = SimpleNamespace(state=tmp_path, data=b.DATA, states=lambda: {n: {"statename": "RUNNING"} for n in expected},
                           wait_running=lambda name: None)
    env = dict(DEFAULTS, RULES_TTL="30", CUSTOM_FORWARD="192.0.2.1:53")
    before = watcher.snapshot(env)
    # Even an invalid manual edit must not block unrelated reloads.
    for value in ('ADDINFO="yes"', 'INTERNAL_PORT_BASE="6301"'):
        (b.DATA / "custom_env.ini").write_text(value)
        assert watcher.check(core, TEMPLATES, env, before) == before
    path = watcher.inputs(env)[filename]
    path.write_bytes(b"test")
    calls, converted = [], []

    def control(action, name):
        for lock in (watcher.CORE_RELOAD, watcher.CONFIG_FILES):
            with pytest.raises(MaintenanceBusy), maintenance_locks(tmp_path, lock, timeout=0):
                pytest.fail("Concurrent maintenance entered")
        calls.append((action, name))

    monkeypatch.setattr(watcher.restart, "control", control)
    monkeypatch.setattr(b, "eat", lambda *args: converted.append(args))
    current = watcher.check(core, TEMPLATES, env, before)
    path.touch()
    assert watcher.check(core, TEMPLATES, env, current) == current
    assert calls == [(action, name) for name in expected for action in ("stop", "start")]
    if filename in b.LISTS.values():
        assert converted[0][-1] == path


def test_plain_user_template_requires_empty_mod(native):
    b, _ = native
    text = "plugins:\n  - tag: private\n    type: sequence\n    args: []\n"
    compiler = b.Compiler(b.DATA, text, {})
    assert compiler.compile(b"# no mods", allow_plain_template=True) == text
    with pytest.raises(ValueError, match="模板"):
        compiler.compile(b"Zones: [{zone: example.org, dns: 'udp://192.0.2.2:53'}]", allow_plain_template=True)


@pytest.mark.parametrize("auto", ["yes", "no"])
def test_boot_only_seeds_enabled_files(native, monkeypatch, tmp_path, auto):
    b, watcher = native
    core = tmp_path / "pkg/core"
    runpy.run_path(str(ROOT / "scripts/build-native-package.py"))["install_inputs"](core)
    for key, value in dict(DEFAULTS, CNAUTO=auto, USE_MARK_DATA="no", CN_TRACKER="no").items():
        monkeypatch.setenv(key, value)
    for name in ("force_cn_list.txt", "force_nocn_list.txt", "force_recurse_list.txt"):
        (b.DATA / name).write_bytes(b"kept")
    env = b.initialize(core)
    optional = {"force_forward_list.txt", "force_ttl_rules.txt", "custom_cn_mark.txt", "trackerslist.txt"}
    assert not any((b.DATA / name).exists() for name in optional)
    assert not optional.intersection(watcher.inputs(env))
    for key, value in dict(CNAUTO="yes", CUSTOM_FORWARD="192.0.2.1:53", RULES_TTL="1",
                           USE_MARK_DATA="yes", CN_TRACKER="yes").items():
        monkeypatch.setenv(key, value)
    env = b.initialize(core)
    assert optional.issubset(watcher.inputs(env))
    for name in optional:
        assert (b.DATA / name).is_file()
        (b.DATA / name).write_bytes(b"kept")
    b.initialize(core)
    for name in optional | {"force_cn_list.txt", "force_nocn_list.txt", "force_recurse_list.txt"}:
        assert (b.DATA / name).read_bytes() == b"kept"

def test_forward_render_and_fixed_redis_compatibility(native, monkeypatch):
    b, _ = native
    component = b.component
    shared = component.shared.prepare_unbound
    monkeypatch.setattr(component.shared, "prepare_unbound", lambda role: shared(role, directory=b.TMP))
    monkeypatch.setattr(component, "Path", lambda name: b.TMP / Path(name).name)
    monkeypatch.setattr(component, "freeze_unbound_custom", lambda value: value)
    monkeypatch.setattr(component, "prepare_dnscrypt", lambda socks: None)
    monkeypatch.setattr(b, "local_address", lambda: "192.0.2.2")
    monkeypatch.setattr(b.subprocess, "run", lambda *a, **kw: None)
    address = os.environ.get("LOVESTDNS_TEST_FORWARD_ADDRESS", "192.168.1.8")
    env = dict(DEFAULTS, CNAUTO="yes", USE_HOSTS="no", FORWARD_BIND_ADDRESS=address)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    (b.DATA / "dnscrypt-resolvers").mkdir()
    (b.DATA / "custom_mod.yaml").write_bytes(b"")
    fixed = b"maxmemory 1572864000\n"
    (b.DATA / "redis.conf").write_bytes(fixed)
    assert b.render(TEMPLATES, env, b.limits(512, 1, 1024, True)) == ["redis.conf"]
    assert (b.TMP / "redis.conf").read_bytes() == fixed
    assert "2ffe48be09478174eb7e28003d690546411fd65053310dacc247f071cb9a4c51" not in b.LEGACY["redis.conf"]
    conf = (b.TMP / "unbound_forward.conf").read_text()
    assert "interface: 127.0.0.1" in conf and "interface: " + env["FORWARD_BIND_ADDRESS"] in conf
    assert "extended-statistics: yes" in conf and '"0.in-addr.arpa." nodefault' not in conf
    raw = (b.TMP / "unbound_raw.conf").read_text()
    for rendered in (raw, conf):
        assert "unblock-lan-zones: no" in rendered and "insecure-lan-zones: yes" in rendered
        assert '"127.in-addr.arpa." nodefault' not in rendered
        assert 'local-data-ptr:"192.0.2.2 ' in rendered
        assert 'local-data-ptr:"127.0.0.1 ' in rendered
    assert raw.rstrip().splitlines()[-1].strip() == 'include-toplevel: "/data/unbound_custom.conf"'


def test_private_reverse_and_negative_answers_stop_before_fallback(native):
    b, _ = native
    config = yaml.safe_load(b.mosdns(b.template(TEMPLATES, "mosdns.yaml"), dict(DEFAULTS, CNFALL="yes"), {"MSCACHE": 10}))
    plugins = {p["tag"]: p.get("args") for p in config["plugins"]}
    assert plugins["cn_test"]["qtime"] == 3
    assert plugins["cn_test"]["flush"] == 1
    assert "local_unbound_fall" not in plugins and "try_cn_fall" not in plugins
    assert plugins["check_cache"] == [
        {"exec": "cache 10"},
        {"matches": "has_wanted_ans", "exec": "goto respond"},
        {"exec": "drop_resp"},
        {"exec": "jump main_sequence"},
    ]
    main = plugins["main_sequence"]
    assert {"matches": "qname $cn_mark", "exec": "suite_mark_cn"} in main
    assert [step for step in main if step.get("exec") == "$cn_test"] == [{"exec": "$cn_test"}]
    seq = plugins["not_a_aaaa"]
    assert seq[0]["exec"] == "$local_unbound"
    assert seq[1] == {"matches": "rcode 3", "exec": "goto accept"}
    assert seq[2]["exec"] == "goto accept"
    suffixes = {x.removeprefix("domain:") for x in seq[2]["matches"].split()[1:]}
    assert suffixes == {f"{n}.in-addr.arpa" for n in ["10", "168.192", "127", "254.169",
                        *(f"{i}.172" for i in range(16, 32))]} | {
                        f"{n}.ip6.arpa" for n in ["8.e.f", "9.e.f", "a.e.f", "b.e.f", "c.f", "d.f"]}
    assert seq[3:6] == [{"matches": "has_wanted_ans", "exec": "goto accept"},
                        {"exec": "drop_resp"}, {"exec": "$forward_unbound"}]


def test_dnscrypt_resolvers_directory_permissions_are_tightened(native, monkeypatch, tmp_path):
    b, _ = native
    core = tmp_path / "core"
    (core / "dnscrypt-resolvers").mkdir(parents=True)
    for name in ("custom_env.ini", "unbound_custom.conf", "custom_mod.yaml",
                 "force_recurse_list.txt", "force_dnscrypt_list.txt"):
        (core / name).write_bytes(b"")
    (core / "dnscrypt-resolvers/public-resolvers.md").write_bytes(b"seed")
    monkeypatch.setenv("CNAUTO", "yes")
    monkeypatch.setenv("CN_TRACKER", "no")
    monkeypatch.setenv("USE_MARK_DATA", "no")
    monkeypatch.setenv("RULES_TTL", "0")
    (b.DATA / "Country-only-cn-private.mmdb").write_bytes(b"mmdb")
    resolvers = b.DATA / "dnscrypt-resolvers"
    resolvers.mkdir()

    chmods = []
    monkeypatch.setattr(b.os, "name", "posix")
    monkeypatch.setattr(b.stat, "S_IMODE", lambda _mode: 0o777)
    monkeypatch.setattr(Path, "chmod", lambda self, mode: chmods.append((self, mode)))

    b.initialize(core)
    assert (resolvers, 0o700) in chmods

    chmods.clear()
    (resolvers / "dnscrypt.toml").write_text("listen_addresses = ['0.0.0.0:5302']\n", encoding="utf-8")
    monkeypatch.setattr(b.component.os, "name", "posix")
    monkeypatch.setattr(b.component.stat, "S_IMODE", lambda _mode: 0o777)
    monkeypatch.setattr(b.component, "Path", lambda name: resolvers if Path(name).name == "dnscrypt-resolvers" else Path(name))
    monkeypatch.setattr(b.component.shared, "preserve_dnscrypt_defaults", lambda _path: None)
    b.component.prepare_dnscrypt(False)
    assert (resolvers, 0o700) in chmods


@pytest.mark.parametrize('budget', ['0', '300', '500', '100', '300 invalid'])
def test_auto_check_budget_and_resolver_exclusions(native, budget):
    b, _ = native
    env = dict(DEFAULTS, AUTO_FORWARD='yes', AUTO_FORWARD_CHECK='yes', CUSTOM_FORWARD='127.0.0.1:5053',
               AUTO_CHECK_TIMEOUT_MS=budget)
    for key in [None, 'AUTO_FORWARD_CHECK', 'AUTO_FORWARD']:
        config = env if not key else dict(env, **{key: 'no'})
        raw = b.mosdns(b.template(TEMPLATES, 'mosdns.yaml'), config, b.limits(8192, 8, 1048576, False))
        plugins = {p['tag']: p.get('args') for p in yaml.safe_load(raw)['plugins']}
        checks = [r for r in plugins.get('try_auto_check', []) if 'suite_check_timeout' in str(r)]
        expected = [{'matches': 'suite_check_timeout ' + budget, 'exec': 'goto f_force_forward_list'}]
        assert checks == (expected if key is None and budget in ('300', '500') else [])
    for socks in (False, True):
        crypt = b.dnscrypt(b.template(TEMPLATES, 'dnscrypt.toml'), env, socks)
        disabled = next(line for line in crypt.splitlines() if line.startswith('disabled_server_names'))
        assert 'dnscry.pt-copenhagen-ipv4' in disabled and 'dnscry.pt-lisbon02-ipv4' in disabled


@pytest.mark.parametrize('wait,expected', [('500', '500'), ('1000', '1000'), ('0', '1800'), ('bad', '1800')])
def test_stale_wait_is_bounded(native, wait, expected):
    b, _ = native
    text = b.template(TEMPLATES, 'unbound.conf')
    for role in ('raw', 'forward'):
        conf = b.unbound(TEMPLATES, text, dict(DEFAULTS, STALE_WAIT_MS=wait),
                         b.limits(512, 1, 1024, True), '192.0.2.5', role)
        assert re.findall(r'serve-expired-client-timeout: (.*)', conf) == [expected]
        assert re.findall(r'serve-expired-ttl: (.*)', conf) == (['86400'] if role == 'raw' else ['0'])


def test_split_raw_and_forward_stale_settings(native):
    b, _ = native
    text = b.template(TEMPLATES, 'unbound.conf')
    env = dict(DEFAULTS, STALE_WAIT_MS='1800', RAW_STALE_WAIT_MS='500',
               FORWARD_STALE_WAIT_MS='1000', RAW_STALE_MAX_AGE='43200')
    raw = b.unbound(TEMPLATES, text, env, b.limits(512, 1, 1024, True), '192.0.2.5', 'raw')
    fwd = b.unbound(TEMPLATES, text, env, b.limits(512, 1, 1024, True), '192.0.2.5', 'forward')
    assert re.findall(r'serve-expired-client-timeout: (.*)', raw) == ['500']
    assert re.findall(r'serve-expired-ttl: (.*)', raw) == ['43200']
    assert re.findall(r'serve-expired-client-timeout: (.*)', fwd) == ['1000']
    assert re.findall(r'serve-expired-ttl: (.*)', fwd) == ['0']
    unlimited = b.unbound(TEMPLATES, text, dict(DEFAULTS, RAW_STALE_MAX_AGE='0'),
                          b.limits(512, 1, 1024, True), '192.0.2.5', 'raw')
    assert re.findall(r'serve-expired-ttl: (.*)', unlimited) == ['0']
