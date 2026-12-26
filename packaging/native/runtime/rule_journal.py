"""Undo the entire rule generation if publication or its health check is interrupted."""
import hashlib
import json
import re

from runtime.atomic_io import atomic_file, fsync_dir
from native.backup import RuntimeBackup


def targets(core):
    # The persisted manifest contains keys only. Reconstruct paths in this
    # instance, including after a backup has moved to another filesystem.
    assets = core.data / "rule-assets"
    return {
        "hints": core.temporary / "named.cache",
        "flag": core.temporary / "global_mark.flag",
        "root_asset": assets / "named.cache",
        "country_asset": assets / "Country-only-cn-private.mmdb.xz",
        "trackers_asset": assets / "trackerslist.txt.xz",
        "country": core.data / "Country-only-cn-private.mmdb",
        "trackers": core.data / "trackerslist.txt",
        "global_mark": core.data / "global_mark.dat",
    }


def digest(data):
    return None if data is None else hashlib.sha256(data).hexdigest()


def directory(core):
    root = core.state / "rule-undo"
    if root.is_symlink():
        raise ValueError("Invalid rule journal directory")
    return root


def pending(core):
    return (directory(core) / "pending.json").exists()


def begin(core, previous, changed, backup):
    root = directory(core)
    if pending(core):
        raise ValueError("An earlier rule update requires recovery")
    root.mkdir(exist_ok=True, mode=0o700)
    fsync_dir(core.state)
    keys = {path: key for key, path in targets(core).items()}
    entries = {}
    for path, value in changed.items():
        key, old = keys[path], previous[path]
        if old is not None:
            atomic_file(root / key, old)
        entries[key] = [digest(old), digest(value)]
    manifest = {"version": 1, "files": entries, "backup": getattr(backup, "manifest", {}).get("directory")}
    atomic_file(root / "pending.json", json.dumps(manifest).encode())


def finish(core):
    root = directory(core)
    (root / "pending.json").unlink()
    fsync_dir(root)
    # Only fixed slots are used. A crash after commit can leave at most one
    # previous generation, which will be reused on the next publication.
    for key in targets(core):
        try:
            (root / key).unlink(missing_ok=True)
        except OSError:
            pass


def load(core, *, boot=False):
    from native.rule_updates import read, EXPANDED_LIMIT
    root = directory(core)
    manifest = json.loads(read(root / "pending.json", 4096))
    paths = targets(core)
    entries = manifest["files"]
    if manifest["version"] != 1 or not entries or not entries.keys() <= paths.keys():
        raise ValueError("Invalid pending rule transaction")
    restore = {}
    for key, (old, new) in entries.items():
        path = paths[key]
        if boot and path.parent == core.temporary:
            continue  # PrivateTmp is recreated from persistent assets at boot.
        value = None if old is None else read(root / key, EXPANDED_LIMIT)
        if digest(value) != old or not re.fullmatch(r"[a-f0-9]{64}", new):
            raise ValueError("Invalid rule undo data")
        if path.is_symlink() or path.parent.is_symlink():
            raise ValueError("Invalid rule recovery destination")
        current = read(path, EXPANDED_LIMIT) if path.exists() else None
        if digest(current) not in (old, new):
            if key == "trackers":
                continue  # Preserve a later manual edit of this user-facing file.
            raise ValueError("Rule file changed since interrupted update")
        restore[path] = value
    backup = None
    generation = manifest["backup"]
    if not boot and generation is not None:
        if not re.fullmatch(r"[a-f0-9]{32}", generation):
            raise ValueError("Invalid runtime backup generation")
        folder = core.state / "runtime-backups" / generation
        if folder.is_symlink() or folder.parent.is_symlink():
            raise ValueError("Invalid runtime backup directory")
        runtime = json.loads(read(folder / "manifest.json"))
        if runtime["directory"] != generation:
            raise ValueError("Runtime backup generation mismatch")
        backup = RuntimeBackup(core, folder, runtime)
        backup.verify()
    return restore, backup


def restore_files(files):
    for path, value in files.items():
        if value is None:
            path.unlink(missing_ok=True)
        else:
            atomic_file(path, value)
        if path.parent.exists():
            fsync_dir(path.parent)


def recover_boot(core):
    if pending(core):
        restore, _ = load(core, boot=True)
        restore_files(restore)
        finish(core)
        return True
    return False
