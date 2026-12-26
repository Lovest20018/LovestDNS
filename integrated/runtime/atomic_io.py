"""Durable publication of private runtime files."""
from contextlib import contextmanager
import errno
import json
import os
from pathlib import Path
import secrets
import stat


@contextmanager
def _open_directory(path):
    path = Path(os.path.abspath(path))
    if os.name != 'posix':
        if path.resolve(strict=True) != path:
            raise ValueError('Refusing symbolic-link directories')
        yield None
        return

    # Keep the destination directory open, walking each component without
    # following symlinks. All subsequent file operations use this descriptor.
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    directory = os.open(path.anchor, flags)
    try:
        for part in path.parts[1:]:
            try:
                child = os.open(part, flags, dir_fd=directory)
            except OSError as exc:
                if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise ValueError('Refusing symbolic-link or non-directory path') from exc
                raise
            os.close(directory)
            directory = child
        yield directory
    finally:
        os.close(directory)


def fsync_dir(path):
    """Synchronize directory entries where directory fsync is supported."""
    if os.name == 'posix':
        with _open_directory(path) as directory:
            os.fsync(directory)


def _check_target(path, directory):
    try:
        mode = os.stat(path, dir_fd=directory, follow_symlinks=False).st_mode
    except FileNotFoundError:
        return
    if not stat.S_ISREG(mode):
        raise ValueError('Refusing symbolic-link or non-regular files')


def atomic_file(path, data, *, mode=None):
    """Flush bytes, atomically replace a regular file, then flush its directory."""
    path = Path(os.path.abspath(path))
    with _open_directory(path.parent) as directory:
        target = path.name if directory is not None else path
        _check_target(target, directory)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0)
        while True:
            name = f'.{path.name}-{secrets.token_hex(8)}'
            temporary = name if directory is not None else path.with_name(name)
            try:
                descriptor = os.open(temporary, flags, 0o600, dir_fd=directory)
                break
            except FileExistsError:
                continue
        try:
            with os.fdopen(descriptor, 'wb') as stream:
                if mode is not None:
                    if directory is not None:
                        os.fchmod(stream.fileno(), mode)
                    else:
                        os.chmod(temporary, mode)
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            _check_target(target, directory)
            if directory is None:
                if path.parent.resolve(strict=True) != path.parent:
                    raise ValueError('Refusing symbolic-link directories')
                os.replace(temporary, target)
            else:
                os.replace(temporary, target, src_dir_fd=directory, dst_dir_fd=directory)
                os.fsync(directory)
        finally:
            try:
                os.unlink(temporary, dir_fd=directory)
            except FileNotFoundError:
                pass


def atomic_json(path, value, *, mode=None):
    atomic_file(path, (json.dumps(value, ensure_ascii=False) + '\n').encode('utf-8'), mode=mode)
