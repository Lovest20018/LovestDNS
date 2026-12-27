"""Cross-process locks for DNS maintenance and configuration."""
from contextlib import ExitStack, contextmanager
import sqlite3
from runtime.atomic_io import private_database
from pathlib import Path


class MaintenanceBusy(RuntimeError):
    pass


REDIS_SNAPSHOT = "redis-snapshot"
CORE_RELOAD = "core-reload"
DNS_FILTER = "dns-filter"
CONFIG_FILES = "config-files"
# Acquire from left to right, leaving the config lock free while waiting for
# slow maintenance. Core swaps always precede filter activation.
LOCK_FILES = {
    REDIS_SNAPSHOT: "redis-snapshot-lock.sqlite",
    CORE_RELOAD: "core-reload-lock.sqlite",
    DNS_FILTER: "dns-filter-lock.sqlite",
    CONFIG_FILES: "maintenance-lock.sqlite",
}


@contextmanager
def _lock(path, timeout):
    db = sqlite3.connect(private_database(path), timeout=timeout)
    try:
        try:
            db.execute("CREATE TABLE IF NOT EXISTS guard (id INTEGER PRIMARY KEY)")
            db.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            raise MaintenanceBusy("核心维护任务进行中，请稍后重试") from exc
        yield
        db.commit()
    finally:
        db.close()


@contextmanager
def maintenance_locks(state_dir, *domains, timeout=2):
    root = Path(state_dir)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with ExitStack() as stack:
        for domain, filename in LOCK_FILES.items():
            if domain in domains:
                stack.enter_context(_lock(root / filename, timeout))
        yield


def maintenance_lock(state_dir, timeout=2):
    """Full exclusion for operations that replace the service or its state."""
    return maintenance_locks(state_dir, *LOCK_FILES, timeout=timeout)
