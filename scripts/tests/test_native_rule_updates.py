"""Native rule updater regressions: corrupt downloads cannot replace live rules."""
from contextlib import nullcontext
import hashlib
import importlib.util
from io import BytesIO
import json
import lzma
from pathlib import Path
import sys
import time
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def rules(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "integrated"))
    source = ROOT / "packaging/native/runtime"
    for name in tuple(sys.modules):
        if name == "native" or name.startswith("native."):
            monkeypatch.delitem(sys.modules, name)
    spec = importlib.util.spec_from_file_location("native", source / "__init__.py",
                                                submodule_search_locations=[str(source)])
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "native", module)
    spec.loader.exec_module(module)
    from native import rule_updates
    return rule_updates


@pytest.fixture
def core(tmp_path):
    value = SimpleNamespace(**{name: tmp_path / name for name in ("data", "state", "run", "temporary")})
    for name in ("data", "state", "run", "temporary"):
        getattr(value, name).mkdir()
    (value.run / "ready").touch()
    return value


def marker(data):
    compressed = lzma.compress(data)
    # Production MosDNS uses an XZ stream followed by a NUL-padded digest.
    return compressed + hashlib.sha512(compressed).hexdigest().encode().ljust(1024, b"\0")


def test_checksums_require_an_actual_digest_and_reject_empty_or_html(rules):
    for value in (b"", b"\n", b"<html>not available</html>", b"g" * 64):
        with pytest.raises(ValueError):
            rules.checksum(value, "sha256")
    assert rules.checksum(b"a" * 64 + b"  file\n", "sha256") == "a" * 64


def test_official_api_fallback_rejects_bad_primary_bytes(rules, tmp_path):
    old = tmp_path / "old"
    old.write_bytes(b"current rules")
    expected = b"verified next rules"
    calls = []
    def download(url, limit, deadline, home, env):
        calls.append(url)
        if "raw.githubusercontent.com" in url:
            raise OSError("connection reset")
        if "sha256sum" in url:
            return hashlib.sha256(expected).hexdigest().encode()
        return b"wrong bytes" if "cdn.jsdelivr.net" in url else expected
    value, receipt = rules.verified_asset("country", old, tmp_path, {}, 123, download)
    assert value == expected and receipt["source"].startswith("https://api.github.com/")
    assert old.read_bytes() == b"current rules"
    assert len(calls) == 5


def test_all_bad_downloads_keep_original_and_fail(rules, tmp_path):
    path = tmp_path / "active"
    path.write_bytes(b"previous")
    def bad(url, *args):
        return b"a" * 64 if "sha256sum" in url else b"bad download"
    with pytest.raises(rules.RuleUpdateFailed):
        rules.verified_asset("country", path, tmp_path, {}, 123, bad)
    assert path.read_bytes() == b"previous"


@pytest.mark.parametrize("url", [
    "http://github.com/asset", "https://github.com.example.test/asset",
    "https://127.0.0.1/asset", "https://github.com:444/asset",
    "https://user@github.com/asset", "https://@github.com/asset",
])
def test_rule_redirects_refuse_unapproved_destinations(rules, url):
    original = rules.urllib.request.Request("https://github.com/asset")
    with pytest.raises(ValueError, match="Unsafe rule download URL"):
        rules.RuleRedirect().redirect_request(original, None, 302, "", {}, url)
    with pytest.raises(ValueError, match="Unsafe rule download URL"):
        rules.fetch(url, 8, time.monotonic() + 5, None, {})


@pytest.mark.parametrize("socks", ["", "IP:PORT", "fixture:example@[::1]:1080", "@fixture:example@[::1]:1080"])
@pytest.mark.parametrize("length", [8, 9, 32])
def test_direct_and_socks_rule_fetch_share_redirect_and_streaming_limits(rules, monkeypatch, socks, length):
    url = "https://raw.githubusercontent.com/test/rules"
    redirected = "https://release-assets.githubusercontent.com/test/asset"
    reads = []

    class Response(BytesIO):
        status = 200

        def geturl(self):
            return redirected

        def read1(self, count):
            reads.append(count)
            return self.read(count)

    def build_opener(*handlers):
        redirect, = [handler for handler in handlers if isinstance(handler, rules.RuleRedirect)]
        tunnels = [handler for handler in handlers if isinstance(handler, rules.TunnelHandler)]
        if socks and socks != "IP:PORT":
            assert tunnels[0].settings == {"mode": "socks5", "host": "::1", "port": 1080,
                                           "username": "fixture", "password": "example"}
        else:
            assert not tunnels

        def open_response(request, *, timeout):
            assert request.full_url == url and 0 < timeout <= 5
            assert redirect.redirect_request(request, None, 302, "", {}, redirected).full_url == redirected
            return Response(b"x" * length)
        return SimpleNamespace(open=open_response)

    monkeypatch.setattr(rules.urllib.request, "build_opener", build_opener)
    monkeypatch.setattr(rules.subprocess, "run", lambda *a, **kw: pytest.fail("Rule fetch invoked a subprocess"))
    if length == 8:
        assert rules.fetch(url, 8, time.monotonic() + 5, None, {"SOCKS5": socks}) == b"x" * 8
    else:
        with pytest.raises(ValueError, match="size limit"):
            rules.fetch(url, 8, time.monotonic() + 5, None, {"SOCKS5": socks})
    assert reads[0] == 9 and all(0 < size <= 9 for size in reads)


def test_compressed_rules_are_bounded_and_have_a_complete_stream(rules, monkeypatch):
    assert rules.expand(lzma.compress(b"valid")) == b"valid"
    with pytest.raises(ValueError):
        rules.expand(lzma.compress(b"valid") + b"trailer")
    monkeypatch.setattr(rules, "EXPANDED_LIMIT", 100)
    with pytest.raises(ValueError):
        rules.expand(lzma.compress(b"x" * 101))


def test_upstream_64_mib_xz_dictionary_has_room_for_decoder_overhead(rules):
    value = lzma.compress(b"upstream dictionary regression",
        filters=[{"id": lzma.FILTER_LZMA2, "dict_size": 64 * 1024 * 1024,
                  "mode": lzma.MODE_FAST, "mf": lzma.MF_HC3, "nice_len": 8}])
    assert rules.expand(value) == b"upstream dictionary regression"


def test_country_and_trackers_prepare_only_writable_files_and_preserve_additions(rules, core):
    (core.data / "trackerslist.txt").write_bytes(b"udp://user.example:80/announce\n")
    geo = b"fixture mmdb \xab\xcd\xefMaxMind.com"
    values = {"country": lzma.compress(geo), "trackers": lzma.compress(b"https://tracker.example/announce\n")}
    desired = rules.desired_files(values, core)
    assert desired[core.data / "Country-only-cn-private.mmdb"] == geo
    assert b"udp://user.example:80/announce\n" in desired[core.data / "trackerslist.txt"]
    assert all(core.data in path.parents or core.temporary in path.parents for path in desired)
    assert not (core.data / "Country-only-cn-private.mmdb").exists()


def test_global_marker_verifies_actual_embedded_trailer_before_publish(rules, core):
    # Keep the compressed stream large enough to satisfy the upstream guard.
    import random
    data = random.Random(0).randbytes(20000)
    value = marker(data)
    assert rules.desired_files({"global_mark": value}, core)[core.data / "global_mark.dat"] == value
    with pytest.raises(ValueError, match="checksum"):
        rules.desired_files({"global_mark": value[:-1024] + b"0" * 1024}, core)


def test_fetch_failure_writes_retry_state_without_changing_any_live_rule(rules, core, tmp_path):
    home = tmp_path / "immutable"
    home.mkdir()
    (home / "named.cache").write_bytes(b"bundled")
    (core.temporary / "named.cache").write_bytes(b"active")
    def failed(*args):
        raise OSError("offline")
    with pytest.raises(rules.RuleUpdateFailed):
        rules.update(home, {"CNAUTO": "no", "UPDATE": "weekly"}, actions=core, downloader=failed)
    status = rules.load_status(core.state)
    assert status["phase"] == "failed" and status["consecutive_failures"] == 1
    assert status["failed_step"] == "download"
    assert 59 <= status["next_attempt_at"] - status["completed_at"] <= 61
    assert not (core.state / "last-periodic-update").exists()
    assert (home / "named.cache").read_bytes() == b"bundled"
    assert (core.temporary / "named.cache").read_bytes() == b"active"


def test_apply_rearms_watcher_after_atomic_publish(rules, core, monkeypatch, tmp_path):
    target = core.data / "Country-only-cn-private.mmdb"
    target.write_bytes(b"previous")
    calls = []
    core.environment = lambda: {}
    core.states = lambda: {"watcher": {"statename": "RUNNING"}}
    core.control = lambda action, name: calls.append((action, name))
    core.wait_running = lambda name: calls.append(("wait", name))
    core.probe = lambda: calls.append(("probe",))
    monkeypatch.setattr(rules, "maintenance_locks", lambda *args, **kwargs: nullcontext())
    monkeypatch.setattr(rules, "runtime_backup", lambda core: SimpleNamespace(restore=lambda: calls.append(("restore",))))
    monkeypatch.setattr(rules, "desired_files", lambda *args: {target: b"next"})
    def run(*args, **kwargs):
        assert target.read_bytes() == b"next"
        assert calls == [("stop", "watcher")]
        assert args[-1] == [target]
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(rules, "reload_active", run)
    assert rules.apply(core, tmp_path, {"CNAUTO": "yes"}, {}) == [str(target)]
    assert calls[0] == ("stop", "watcher")
    assert calls[-2:] == [("start", "watcher"), ("wait", "watcher")]


@pytest.mark.parametrize("restart_fails", [False, True])
def test_failed_apply_restores_live_and_runtime_files_and_watcher(rules, core, monkeypatch, tmp_path, restart_fails):
    target = core.data / "Country-only-cn-private.mmdb"
    target.write_bytes(b"previous")
    calls = []
    core.environment = lambda: {}
    core.states = lambda: {"watcher": {"statename": "RUNNING"}}
    def control(action, name):
        calls.append((action, name))
        if restart_fails and (action, name) == ("start", "watcher"):
            raise RuntimeError("injected watcher recovery failure")
    core.control = control
    core.wait_running = lambda name: None
    core.probe = lambda: None
    monkeypatch.setattr(rules, "maintenance_locks", lambda *args, **kwargs: nullcontext())
    monkeypatch.setattr(rules, "runtime_backup", lambda core: SimpleNamespace(restore=lambda: calls.append(("restore",))))
    monkeypatch.setattr(rules, "desired_files", lambda *args: {target: b"next"})
    def failed(*args, **kwargs):
        raise OSError("reload failed")
    monkeypatch.setattr(rules, "reload_active", failed)
    from native import restart
    monkeypatch.setattr(restart, "control", lambda *args: None)
    with pytest.raises(rules.RuleUpdateFailed, match="inspect recovery") as error:
        rules.apply(core, tmp_path, {"CNAUTO": "yes"}, {})
    assert error.value.recovery == {"attempted": True, "files_restored": True,
                                    "runtime_restored": True, "service_responded": True}
    assert str(error.value.__cause__) == "reload failed"
    assert target.read_bytes() == b"previous"
    assert ("restore",) in calls
    assert calls[-1] == ("start", "watcher")


def test_runtime_backup_restore_uses_unique_files_and_leaves_legacy_temp_untouched(rules, core, monkeypatch):
    from native import backup

    target = core.run / "core-env.json"
    target.write_bytes(b"original")
    saved = backup.create(core)
    target.write_bytes(b"current")
    stale = target.with_name("core-env.json.suite-restore")
    stale.write_bytes(b"unrelated")
    calls, flushed = [], []
    replace = backup.os.replace

    def publish(source, destination):
        assert source.parent == destination.parent and destination == target and source != stale
        calls.append(source)
        if len(calls) == 1:
            raise OSError("replacement failure")
        replace(source, destination)

    monkeypatch.setattr(backup.os, "replace", publish)
    monkeypatch.setattr(backup, "fsync_dir", flushed.append)
    with pytest.raises(OSError, match="replacement failure"):
        saved.restore()
    assert target.read_bytes() == b"current" and not calls[0].exists()
    saved.restore()
    assert target.read_bytes() == b"original" and stale.read_bytes() == b"unrelated"
    assert calls[0] != calls[1] and not calls[1].exists()
    assert flushed == [core.run]


def test_root_hints_restart_uses_supervisor_without_legacy_ps_probe(rules, core, monkeypatch, tmp_path):
    target = core.temporary / "named.cache"
    target.write_bytes(b"previous")
    calls = []
    core.environment = lambda: {}
    core.states = lambda: {"watcher": {"statename": "RUNNING"}}
    core.control = lambda *args: None
    core.wait_running = lambda name: None
    core.probe = lambda: None
    monkeypatch.setattr(rules, "maintenance_locks", lambda *args, **kwargs: nullcontext())
    monkeypatch.setattr(rules, "runtime_backup", lambda core: SimpleNamespace(restore=lambda: None))
    monkeypatch.setattr(rules, "desired_files", lambda *args: {target: b"next"})
    def forbidden(*args, **kwargs):
        raise AssertionError("Root hints reload must not scan ps output")
    monkeypatch.setattr(rules.subprocess, "run", forbidden)
    from native import restart
    from native import watcher
    monkeypatch.setattr(watcher, "STATE", tmp_path / "watched-inputs.json")
    watcher.remember({})
    core.states = lambda: {name: {"statename": "RUNNING"} for name in ("watcher", "unbound-raw")}
    monkeypatch.setattr(restart, "control", lambda *args: calls.append(args))
    assert rules.apply(core, tmp_path, {"CNAUTO": "no"}, {}) == [str(target)]
    assert calls == [("stop", "unbound-raw"), ("start", "unbound-raw")]


def test_success_records_period_and_does_not_repeat_on_next_scheduler_tick(rules, core, monkeypatch, tmp_path):
    home = tmp_path / "immutable"
    home.mkdir()
    hints = b". 3600 IN NS A.ROOT-SERVERS.NET.\n"
    (home / "named.cache").write_bytes(hints)
    def download(url, *args):
        return hashlib.md5(hints).hexdigest().encode() if url.endswith(".md5") else hints
    monkeypatch.setattr(rules, "apply", lambda *args: [])
    result = rules.update(home, {"CNAUTO": "no", "UPDATE": "weekly"}, actions=core, downloader=download)
    assert result["phase"] == "succeeded"
    assert rules.next_attempt(core.state, 7 * 86400, result["completed_at"] + 30) == result["completed_at"] + 7 * 86400


def test_retry_state_survives_process_restart_and_caps_backoff(rules, core):
    rules.write(core.state / "last-periodic-update", b"1000")
    rules.write(core.state / rules.STATUS_NAME, json.dumps({
        "schema_version": 1, "phase": "failed", "next_attempt_at": 1100}).encode())
    assert rules.next_attempt(core.state, 7 * 86400, 1050) == 1100
    rules.write(core.state / rules.STATUS_NAME, json.dumps({
        "schema_version": 1, "phase": "running", "started_at": 1000}).encode())
    assert rules.next_attempt(core.state, 7 * 86400, 1050) < 1500


@pytest.fixture
def running(rules, core, monkeypatch):
    from native import restart
    calls = []
    from native import watcher
    monkeypatch.setattr(watcher, "STATE", core.temporary / "watched-inputs.json")
    monkeypatch.setattr(watcher.bootstrap, "TMP", core.temporary)
    watcher.remember({})
    states = {"watcher": {"statename": "RUNNING"}}
    def control(action, name):
        states[name] = {"statename": "RUNNING" if action == "start" else "STOPPED"}
        calls.append((action, name))
    core.states = lambda: states
    core.environment = lambda: {"CNAUTO": "no"}
    core.control = control
    core.wait_running = lambda name: calls.append(("wait", name))
    core.probe = lambda: calls.append(("probe",))
    monkeypatch.setattr(restart, "control", control)
    monkeypatch.setattr(rules, "maintenance_locks", lambda *args, **kwargs: nullcontext())
    target = core.temporary / "named.cache"
    target.write_bytes(b". 3600 IN NS A.ROOT-SERVERS.NET.\n")
    return target, core.data / "rule-assets/named.cache", calls


@pytest.mark.parametrize("interruption", ["fsync", "between", "after", "probe"])
def test_rule_generation_undo_and_retry(rules, core, running, tmp_path, interruption, monkeypatch):
    target, asset, calls = running
    before = target.read_bytes()
    after = b". 3600 IN NS B.ROOT-SERVERS.NET.\n"
    write = rules.write
    def publish(path, value):
        write(path, value)
        if interruption == "fsync" and path == target:
            raise OSError("directory sync failed after rename")
        if (interruption == "between" and path == target) or (interruption == "after" and path == asset):
            raise KeyboardInterrupt
    with monkeypatch.context() as patch:
        patch.setattr(rules, "write", publish)
        if interruption == "probe":
            patch.setattr(core, "probe", lambda: (_ for _ in ()).throw(KeyboardInterrupt()))
        with pytest.raises(rules.RuleUpdateFailed if interruption == "fsync" else KeyboardInterrupt):
            rules.apply(core, tmp_path, core.environment(), {"root_hints": after})
    if interruption == "fsync":
        assert not rules.rule_journal.pending(core)
    else:
        assert rules.rule_journal.pending(core)
        core.control("stop", "watcher")
        calls.clear()
        assert rules.recover_pending(core)
    assert not rules.recover_pending(core)
    assert target.read_bytes() == before and not asset.exists()
    assert ("probe",) in calls and core.states()["watcher"]["statename"] == "RUNNING"
    calls.clear()
    rules.apply(core, tmp_path, core.environment(), {"root_hints": after})
    assert target.read_bytes() == asset.read_bytes() == after
    assert ("start", "unbound-raw") in calls and ("probe",) in calls
    assert not rules.rule_journal.pending(core)


def test_recovery_at_boot_is_repeatable_and_checks_entire_generation(rules, core, running):
    target, asset, _ = running
    country = core.data / "Country-only-cn-private.mmdb"
    asset.parent.mkdir()
    original = {target: b"volatile", asset: b"old", country: b"previous"}
    changed = {path: b"after" for path in original}
    journal = rules.rule_journal
    journal.begin(core, original, changed, None)
    for path, data in changed.items():
        path.write_bytes(data)
    undo = journal.directory(core) / "country"
    undo.write_bytes(b"invalid")
    with pytest.raises(ValueError, match="undo data"):
        journal.recover_boot(core)
    assert journal.pending(core) and (journal.directory(core) / "root_asset").read_bytes() == b"old"
    assert asset.read_bytes() == country.read_bytes() == b"after"
    undo.write_bytes(b"previous")
    country.write_bytes(b"previous")  # a second crash during undo
    assert journal.recover_boot(core) and not journal.recover_boot(core)
    assert asset.read_bytes() == b"old" and country.read_bytes() == b"previous"
    assert target.read_bytes() == b"after"  # fresh PrivateTmp is initialized separately


@pytest.mark.parametrize("boundary", ["partial", "reload"])
def test_boot_undoes_interrupted_multi_asset_publish(rules, core, running, tmp_path, monkeypatch, boundary):
    hints, asset, _ = running
    country = core.data / "Country-only-cn-private.mmdb"
    compressed = asset.parent / (country.name + ".xz")
    old = {asset: hints.read_bytes(), country: b"previous", compressed: lzma.compress(b"previous")}
    for path, value in old.items():
        rules.write(path, value)
    new_country = b"new\xab\xcd\xefMaxMind.com"
    values = {"root_hints": b". 3600 IN NS B.ROOT-SERVERS.NET.\n", "country": lzma.compress(new_country)}
    write = rules.write

    def publish(path, value):
        write(path, value)
        if boundary == "partial" and path == compressed:
            raise KeyboardInterrupt

    def reload(*args, **kwargs):
        assert boundary == "reload" and country.read_bytes() == new_country
        raise KeyboardInterrupt

    monkeypatch.setattr(rules, "write", publish)
    monkeypatch.setattr(rules, "reload_active", reload)
    with pytest.raises(KeyboardInterrupt):
        rules.apply(core, tmp_path, {"CNAUTO": "yes"}, values)
    assert asset.read_bytes() == values["root_hints"] and compressed.read_bytes() == values["country"]
    assert country.read_bytes() == (old[country] if boundary == "partial" else new_country)
    assert rules.rule_journal.recover_boot(core)
    assert {path: path.read_bytes() for path in old} == old
    assert not rules.rule_journal.pending(core)


def test_online_recovery_keeps_backup_until_probe_and_retry_succeed(rules, core, running, tmp_path, monkeypatch):
    target, asset, calls = running
    before = target.read_bytes()
    after = b". 3600 IN NS B.ROOT-SERVERS.NET.\n"
    env = {**core.environment(), "UPDATE": "daily"}
    journal = rules.rule_journal

    def download(url, *args):
        assert not journal.pending(core) and target.read_bytes() == before
        return hashlib.md5(after).hexdigest().encode() if url.endswith(".md5") else after

    def interrupted():
        raise KeyboardInterrupt

    def unavailable():
        raise OSError("DNS probe failed")

    with monkeypatch.context() as fault:
        fault.setattr(core, "probe", interrupted)
        with pytest.raises(KeyboardInterrupt):
            rules.update(tmp_path, env, actions=core, downloader=download)
        assert target.read_bytes() == asset.read_bytes() == after
        fault.setattr(core, "probe", unavailable)
        with pytest.raises(rules.RuleUpdateFailed):
            rules.update(tmp_path, env, actions=core, downloader=download)
    assert rules.load_status(core.state)["failed_step"] == "recovery"
    assert journal.pending(core) and (journal.directory(core) / "hints").read_bytes() == before
    assert target.read_bytes() == before and not asset.exists()
    assert core.states()["watcher"]["statename"] == "RUNNING"
    result = rules.update(tmp_path, env, actions=core, downloader=download)
    assert result["recovered_previous"] and result["phase"] == "succeeded"
    assert ("probe",) in calls and target.read_bytes() == asset.read_bytes() == after
    assert not journal.pending(core)


def test_offline_retry_restores_pending_rules_before_download(rules, core, running, tmp_path):
    target, _, calls = running
    old = target.read_bytes()
    rules.rule_journal.begin(core, {target: old}, {target: b"partial"}, None)
    target.write_bytes(b"partial")
    def offline(*args):
        assert target.read_bytes() == old and ("probe",) in calls
        raise OSError("offline")
    with pytest.raises(rules.RuleUpdateFailed):
        rules.update(tmp_path, core.environment(), actions=core, downloader=offline)
    assert rules.load_status(core.state)["recovered_previous"]
    assert not rules.rule_journal.pending(core)
