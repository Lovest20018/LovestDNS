"""Tests for verified, anti-rollback DNSCrypt resolver list management."""
import base64
from contextlib import nullcontext
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import time
from types import SimpleNamespace

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization
import pytest

ROOT = Path(__file__).resolve().parents[2]
SEED = ROOT / "packaging/rules-seed/dnscrypt-resolvers"


@pytest.fixture
def mod(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "integrated"))
    folder = ROOT / "packaging/native/runtime"
    for name in tuple(sys.modules):
        if name == "native" or name.startswith("native."):
            monkeypatch.delitem(sys.modules, name)
    spec = importlib.util.spec_from_file_location("native", folder / "__init__.py",
                                                  submodule_search_locations=[str(folder)])
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "native", module)
    spec.loader.exec_module(module)
    from native import dnscrypt_resolvers
    return dnscrypt_resolvers


def make_keypair(key_id=b"\x11\x22\x33\x44\x55\x66\x77\x88"):
    private = Ed25519PrivateKey.generate()
    pub_bytes = private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    pub_b64 = base64.b64encode(b"Ed" + key_id + pub_bytes).decode("ascii")
    return private, key_id, pub_b64


def sign_list(private, key_id, data, filename, timestamp, *, prehashed=False):
    alg = b"ED" if prehashed else b"Ed"
    msg = hashlib.blake2b(data, digest_size=64).digest() if prehashed else data
    data_sig = private.sign(msg)
    trusted = f"timestamp:{timestamp}\tfile:{filename}"
    global_sig = private.sign(data_sig + trusted.encode("utf-8"))
    lines = [
        "untrusted comment: signature from test minisign key",
        base64.b64encode(alg + key_id + data_sig).decode("ascii"),
        "trusted comment: " + trusted,
        base64.b64encode(global_sig).decode("ascii"),
    ]
    return ("\n".join(lines) + "\n").encode("utf-8")


def sample_list(tag):
    return f"## {tag}\nsdns://AgcAAAAAAAAA\n".encode("utf-8")


def test_bundled_official_seed_verifies_with_default_and_pure_python_ed25519(mod):
    for name in ("public-resolvers.md", "relays.md"):
        data = (SEED / name).read_bytes()
        sig = (SEED / (name + ".minisig")).read_bytes()
        verified = mod.verify_minisign(data, sig, name)
        assert verified.timestamp >= 1797444198
        assert verified.resolver_count >= 20
        # Exercise the zero-dependency pure-Python RFC 8032 Ed25519 fallback directly.
        lines = sig.decode("utf-8").splitlines()
        _, raw_pub = mod._decode_public_key(mod.MINISIGN_PUBLIC_KEY)
        blob = base64.b64decode(lines[1])
        data_sig = blob[10:]
        msg = hashlib.blake2b(data, digest_size=64).digest() if blob[:2] == b"ED" else data
        mod._verify_ed25519_pure(raw_pub, data_sig, msg)
        tc = lines[2][len("trusted comment: "):].encode("utf-8")
        mod._verify_ed25519_pure(raw_pub, base64.b64decode(lines[3]), data_sig + tc)


@pytest.mark.parametrize("prehashed", [False, True])
def test_minisign_verification_rejects_tampering_and_filename_swap(mod, prehashed):
    priv, key_id, pub = make_keypair()
    data = sample_list("v1")
    sig = sign_list(priv, key_id, data, "public-resolvers.md", 1800000100, prehashed=prehashed)

    verified = mod.verify_minisign(data, sig, "public-resolvers.md", public_key=pub)
    assert verified.timestamp == 1800000100 and verified.resolver_count == 1

    # Tampered data
    with pytest.raises(ValueError):
        mod.verify_minisign(data + b"# tampered\n", sig, "public-resolvers.md", public_key=pub)
    # Tampered trusted comment
    bad_comment = sig.replace(b"1800000100", b"1800000101")
    with pytest.raises(ValueError):
        mod.verify_minisign(data, bad_comment, "public-resolvers.md", public_key=pub)
    # Valid signature for relays.md cannot be substituted for public-resolvers.md
    relays_sig = sign_list(priv, key_id, data, "relays.md", 1800000100, prehashed=prehashed)
    with pytest.raises(ValueError, match="file binding"):
        mod.verify_minisign(data, relays_sig, "public-resolvers.md", public_key=pub)
    # Wrong key (same key ID fails signature; different key ID fails key ID check)
    _, _, same_id_other_pub = make_keypair()
    with pytest.raises(ValueError, match="verification failed"):
        mod.verify_minisign(data, sig, "public-resolvers.md", public_key=same_id_other_pub)
    _, _, other_pub = make_keypair(b"\x88\x77\x66\x55\x44\x33\x22\x11")
    with pytest.raises(ValueError, match="key ID"):
        mod.verify_minisign(data, sig, "public-resolvers.md", public_key=other_pub)


def test_anti_rollback_rules_reject_older_and_conflicting_equal_timestamps(mod):
    priv, key_id, pub = make_keypair()
    old_data = sample_list("old")
    new_data = sample_list("new")
    conflict_data = sample_list("conflict")
    old = mod.verify_minisign(old_data, sign_list(priv, key_id, old_data, "public-resolvers.md", 1788418738),
                              "public-resolvers.md", public_key=pub)
    new = mod.verify_minisign(new_data, sign_list(priv, key_id, new_data, "public-resolvers.md", 1797444198),
                              "public-resolvers.md", public_key=pub)
    conflict = mod.verify_minisign(conflict_data, sign_list(priv, key_id, conflict_data, "public-resolvers.md", 1797444198),
                                   "public-resolvers.md", public_key=pub)

    assert mod.compare_candidate(old, new) == "updated"
    assert mod.compare_candidate(new, new) == "up_to_date"
    with pytest.raises(mod.RollbackRejected):
        mod.compare_candidate(new, old, source_host="cdn.jsdelivr.net")
    with pytest.raises(ValueError, match="Conflicting content"):
        mod.compare_candidate(new, conflict)


def test_startup_reconciliation_recovers_rolled_back_and_corrupt_active_files(mod, tmp_path):
    priv, key_id, pub = make_keypair()
    core = tmp_path / "core"
    data = tmp_path / "data"
    state = tmp_path / "state"
    (core / "dnscrypt-resolvers").mkdir(parents=True)
    (data / "dnscrypt-resolvers").mkdir(parents=True)
    state.mkdir()

    # Active disk has rolled-back Sep 3 list; seed has Dec 17 list.
    old_pub = sample_list("sep3")
    new_pub = sample_list("dec17")
    relays = sample_list("relays-dec17")
    (data / "dnscrypt-resolvers/public-resolvers.md").write_bytes(old_pub)
    (data / "dnscrypt-resolvers/public-resolvers.md.minisig").write_bytes(
        sign_list(priv, key_id, old_pub, "public-resolvers.md", 1788418738))
    (core / "dnscrypt-resolvers/public-resolvers.md").write_bytes(new_pub)
    (core / "dnscrypt-resolvers/public-resolvers.md.minisig").write_bytes(
        sign_list(priv, key_id, new_pub, "public-resolvers.md", 1797444198))
    (core / "dnscrypt-resolvers/relays.md").write_bytes(relays)
    (core / "dnscrypt-resolvers/relays.md.minisig").write_bytes(
        sign_list(priv, key_id, relays, "relays.md", 1797444198))

    status = mod.reconcile_startup(core, data, state, managed=True, public_key=pub)
    assert status["managed"] is True
    assert status["last_result"] == "repaired"
    assert status["rollback_blocked_count"] == 1
    assert (data / "dnscrypt-resolvers/public-resolvers.md").read_bytes() == new_pub
    assert (data / "dnscrypt-resolvers/relays.md").read_bytes() == relays

    # Corrupt active pair after a newer LKG is stored; startup restores from LKG even if seed is older.
    newer_pub = sample_list("dec29")
    newer_sig = sign_list(priv, key_id, newer_pub, "public-resolvers.md", 1798500000)
    verified_newer = mod.verify_minisign(newer_pub, newer_sig, "public-resolvers.md", public_key=pub)
    lkg = mod.load_lkg(state, public_key=pub)
    lkg["public-resolvers.md"] = (verified_newer, "download.dnscrypt.info", time.time())
    mod.save_lkg(state, lkg)
    (data / "dnscrypt-resolvers/public-resolvers.md").write_bytes(b"truncated")

    status2 = mod.reconcile_startup(core, data, state, managed=True, public_key=pub)
    assert status2["last_result"] == "repaired"
    assert (data / "dnscrypt-resolvers/public-resolvers.md").read_bytes() == newer_pub
    assert status2["lists"]["public-resolvers.md"]["signed_at"] == 1798500000

    # Unmanaged custom template mode must never modify active files.
    (data / "dnscrypt-resolvers/public-resolvers.md").write_bytes(b"custom-user-list")
    status3 = mod.reconcile_startup(core, data, state, managed=False, public_key=pub)
    assert status3["managed"] is False and status3["last_result"] == "unmanaged"
    assert (data / "dnscrypt-resolvers/public-resolvers.md").read_bytes() == b"custom-user-list"


def test_online_refresh_skips_stale_mirror_applies_newer_and_rolls_back_on_probe_error(mod, monkeypatch, tmp_path):
    priv, key_id, pub = make_keypair()
    home = tmp_path / "core"
    core = SimpleNamespace(data=tmp_path / "data", state=tmp_path / "state", run=tmp_path / "run")
    for folder in (home / "dnscrypt-resolvers", core.data / "dnscrypt-resolvers", core.state, core.run):
        folder.mkdir(parents=True)
    (core.run / "bootstrap-meta.json").write_text(json.dumps({"compatibility_templates": []}))

    cur_pub = sample_list("dec17")
    cur_pub_sig = sign_list(priv, key_id, cur_pub, "public-resolvers.md", 1797444198)
    stale_pub = sample_list("sep3")
    stale_pub_sig = sign_list(priv, key_id, stale_pub, "public-resolvers.md", 1788418738)
    next_pub = sample_list("dec29")
    next_pub_sig = sign_list(priv, key_id, next_pub, "public-resolvers.md", 1798500000)
    cur_relays = sample_list("relays-dec17")
    cur_relays_sig = sign_list(priv, key_id, cur_relays, "relays.md", 1797444198)

    (core.data / "dnscrypt-resolvers/public-resolvers.md").write_bytes(cur_pub)
    (core.data / "dnscrypt-resolvers/public-resolvers.md.minisig").write_bytes(cur_pub_sig)
    (core.data / "dnscrypt-resolvers/relays.md").write_bytes(cur_relays)
    (core.data / "dnscrypt-resolvers/relays.md.minisig").write_bytes(cur_relays_sig)

    calls = []
    core.states = lambda: {"dnscrypt": {"statename": "RUNNING"}}
    core.wait_running = lambda name: calls.append(("wait", name))
    core.probe = lambda: calls.append(("probe",))
    from native import restart
    monkeypatch.setattr(restart, "control", lambda action, name: calls.append((action, name)))
    monkeypatch.setattr(mod, "maintenance_locks", lambda *a, **kw: nullcontext())
    monkeypatch.setattr(mod, "verify_with_binary", lambda *a, **kw: False)

    seen_urls = []

    def download(url, limit, deadline, _home, env):
        seen_urls.append(url)
        if "public-resolvers.md" in url:
            if "download.dnscrypt.info" in url:
                return stale_pub_sig if url.endswith(".minisig") else stale_pub
            if "raw.githubusercontent.com" in url:
                return next_pub_sig if url.endswith(".minisig") else next_pub
        if "relays.md" in url:
            return cur_relays_sig if url.endswith(".minisig") else cur_relays
        raise OSError("unexpected mirror")

    status = mod.refresh(core, home, {"CNAUTO": "yes"}, time.monotonic() + 30, download, public_key=pub)
    assert seen_urls[0].startswith("https://download.dnscrypt.info/")
    assert status["last_result"] == "updated"
    assert status["rollback_blocked_count"] == 1
    assert status["lists"]["public-resolvers.md"]["signed_at"] == 1798500000
    assert status["lists"]["public-resolvers.md"]["source_host"] == "raw.githubusercontent.com"
    assert (core.data / "dnscrypt-resolvers/public-resolvers.md").read_bytes() == next_pub
    assert ("stop", "dnscrypt") in calls and ("start", "dnscrypt") in calls and ("probe",) in calls

    # Now test rollback on failed probe when applying an even newer list.
    broken_pub = sample_list("jan01")
    broken_sig = sign_list(priv, key_id, broken_pub, "public-resolvers.md", 1799000000)

    def download_broken(url, limit, deadline, _home, env):
        if "public-resolvers.md" in url:
            return broken_sig if url.endswith(".minisig") else broken_pub
        return cur_relays_sig if url.endswith(".minisig") else cur_relays

    core.probe = lambda: (_ for _ in ()).throw(OSError("dns probe failed"))
    status_failed = mod.refresh(core, home, {"CNAUTO": "yes"}, time.monotonic() + 30, download_broken, public_key=pub)
    assert status_failed["last_result"] == "failed"
    assert (core.data / "dnscrypt-resolvers/public-resolvers.md").read_bytes() == next_pub
    assert status_failed["lists"]["public-resolvers.md"]["signed_at"] == 1798500000


def test_managed_dnscrypt_template_disables_self_overwrite_and_preserves_legacy_hashes():
    from runtime.template_diagnostics import LEGACY
    try:
        import tomllib
    except ModuleNotFoundError:
        import tomli as tomllib

    template = (ROOT / "packaging/templates/dnscrypt.toml").read_text(encoding="utf-8")
    parsed = tomllib.loads(template)
    assert parsed["sources"]["public-resolvers"]["urls"] == []
    assert parsed["sources"]["relays"]["urls"] == []
    assert parsed["sources"]["public-resolvers"]["minisign_key"] == "RWQf6LRCGA9i53mlYecO4IzT51TGPpvWucNSCh1CBM0QTaLn73Y7GFO3"
    assert "7d65abec76c34462231d62399e495cffd7d7594edf1a4ddda185aa044c077d42" in LEGACY["dnscrypt.toml"]
