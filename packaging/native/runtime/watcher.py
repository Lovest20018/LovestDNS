"""Content-based watcher for the private systemd mount namespace."""
import hashlib
import json
import os
from pathlib import Path
import time

from native import bootstrap, restart, rule_journal
from runtime.atomic_io import atomic_file
from runtime.configuration import read_bounded
from runtime.locking import CORE_RELOAD, CONFIG_FILES, maintenance_locks, MaintenanceBusy
from runtime.maintenance import CoreActions

STATE = Path("/tmp/watched-inputs.json")


def inputs(env):
    paths = {"named.cache": bootstrap.TMP / "named.cache"}
    if env.get("CNAUTO") == "no":
        return paths
    names = {"Country-only-cn-private.mmdb", "force_recurse_list.txt",
             "force_dnscrypt_list.txt", "force_nocn_list.txt", "force_cn_list.txt"}
    if bootstrap.has_port(env.get("CUSTOM_FORWARD")):
        names.add("force_forward_list.txt")
    if bootstrap.ttl(env.get("RULES_TTL")):
        names.add("force_ttl_rules.txt")
    if env.get("USE_MARK_DATA") == "yes":
        names.update(("global_mark.dat", "custom_cn_mark.txt"))
    if env.get("CN_TRACKER") == "yes":
        names.add("trackerslist.txt")
    paths.update({name: bootstrap.DATA / name for name in names})
    return paths


def snapshot(env):
    return {name: hashlib.sha256(read_bounded(path, bootstrap.EXPANDED_LIMIT)).hexdigest()
            if path.exists() or path.is_symlink() else None for name, path in inputs(env).items()}


def remember(values):
    atomic_file(STATE, json.dumps(values, sort_keys=True).encode())


def services(changed):
    result = []
    if "named.cache" in changed:
        result.append("unbound-raw")
    if "force_ttl_rules.txt" in changed:
        result.append("dnscrypt")
    if changed - {"named.cache"}:
        result.append("mosdns")
    return result


def reload_locked(core, home, env, changed):
    """Caller owns CORE_RELOAD and CONFIG_FILES, including online updates."""
    bootstrap.rules(home, env, changed)
    for name in services(changed):
        if core.states().get(name, {}).get("statename") in restart.ACTIVE:
            restart.control("stop", name)
        restart.control("start", name)
        core.wait_running(name)
        print("Reloaded " + name, flush=True)


def check(core, home, env, previous):
    if snapshot(env) == previous:
        return previous
    with maintenance_locks(core.state, CORE_RELOAD, CONFIG_FILES, timeout=2):
        if rule_journal.pending(core):
            return previous
        current = snapshot(env)
        changed = {key for key in current if current[key] != previous.get(key)}
        if changed:
            reload_locked(core, home, env, changed)
        remember(current)
        return current


def main():
    core = CoreActions(os.environ["SUITE_STATE_DIR"], os.environ["SUITE_RUN_DIR"])
    home = Path(os.environ["LOVESTDNS_HOME"]) / "core"
    env = json.loads((core.run / "core-env.json").read_text())
    previous = json.loads(STATE.read_text())
    while True:
        time.sleep(2)
        try:
            previous = check(core, home, env, previous)
        except MaintenanceBusy:
            continue
        except Exception as exc:
            print(f"Reload failed ({type(exc).__name__}); will retry", flush=True)
            time.sleep(5)


if __name__ == "__main__":
    main()
