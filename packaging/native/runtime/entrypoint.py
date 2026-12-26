"""Prepare the systemd service's private mounts and start the process supervisor."""
import json
import os
from pathlib import Path
import sys

from runtime.initial_inputs import preserve_inputs
from native.supervisor import configuration
from native.rule_updates import read, root_hints
from native.rule_journal import recover_boot
from runtime.maintenance import CoreActions


def main():
    os.umask(0o077)
    home = Path(os.environ["LOVESTDNS_HOME"]).resolve()
    state = Path(os.environ["SUITE_STATE_DIR"])
    run = Path(os.environ["SUITE_RUN_DIR"])
    # /data is a systemd BindPaths alias. /tmp belongs to PrivateTmp, never to
    # the host or to another DNS instance. No chroot or container is involved.
    data = Path("/data")
    if not data.is_dir() or os.environ.get("LOVESTDNS_SYSTEMD") != "1":
        raise SystemExit("Start this runtime through the installed systemd unit")
    # Supervisor validates childlogdir before starting the bootstrap process.
    for path in (state, state / "logs", run):
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
    recover_boot(CoreActions(state, run))
    preserve_inputs(data, state)
    for name in ("ready", "bootstrap-meta.json", "core-env.json", "mosdns-env.json", "supervisor.sock", "observer.sock", "manager.sock",
                 "query-recorder.sock", "dns-filter.sock", "filter-events.sock"):
        (run / name).unlink(missing_ok=True)
    hints = data / "rule-assets/named.cache"
    try:
        value = root_hints(read(hints, 256 * 1024))
    except (OSError, ValueError):
        value = read(home / "core/named.cache", 256 * 1024)
    Path("/tmp/named.cache").write_bytes(value)
    os.environ["DNSPORT"] = os.environ["SUITE_DNS_PORT"]
    config = run / "supervisord.conf"
    config.write_text(configuration(home, state, run, os.environ["WEB_BIND_ADDRESS"], int(os.environ["WEB_HOST_PORT"])))
    os.execv(sys.executable, [sys.executable, "-m", "supervisor.supervisord", "-c", str(config)])


if __name__ == "__main__":
    main()
