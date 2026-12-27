"""Preserve configuration inputs on the first native boot."""
import hashlib
from runtime.atomic_io import atomic_file, atomic_json
import time

CONFIG_FILES = ("custom_env.ini", "custom_mod.yaml", "unbound_custom.conf", "redis.conf",
                "unbound.conf", "mosdns.yaml", "dnscrypt.toml", "force_dnscrypt_list.txt",
                "force_recurse_list.txt", "force_forward_list.txt", "force_ttl_rules.txt",
                "custom_cn_mark.txt", "trackerslist.txt")


def preserve_inputs(data, state):
    marker = state / "initial-inputs.json"
    if marker.is_symlink():
        raise ValueError("Invalid initial input marker")
    if marker.exists():
        return
    destination = state / "initial-inputs"
    if destination.is_symlink():
        raise ValueError("Invalid initial input directory")
    destination.mkdir(exist_ok=True, mode=0o700)
    inventory = {}
    for name in CONFIG_FILES:
        path = data / name
        if not path.exists():
            continue
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 4 * 1024 * 1024:
            raise ValueError(f"Cannot safely preserve configuration input: {name}")
        content = path.read_bytes()
        target = destination / name
        # A failed first boot can be retried without overwriting the first copy.
        if target.is_symlink() or (target.exists() and not target.is_file()):
            raise ValueError("Invalid initial input target")
        if not target.exists():
            atomic_file(target, content)
        inventory[name] = {"sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
                           "bytes": target.stat().st_size}
    inventory["redis_dns_v2.rdb"] = {"present": (data / "redis_dns_v2.rdb").exists(),
                                      "copied": False}
    atomic_json(marker, {"created_at": time.time(), "files": inventory,
        "scope": "Known configuration inputs only; not a full data/cache backup"})
