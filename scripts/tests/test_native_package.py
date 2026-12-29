from contextlib import contextmanager, nullcontext
import errno
import hashlib
import importlib.util
from io import BytesIO
import json
import os
from pathlib import Path, PurePosixPath
import re
import runpy
import shutil
import socket
import stat
import subprocess
import sys
import tarfile
import time
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location('native_install', ROOT / 'packaging/native/install.py')
install = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(install)


def package(tmp_path):
    path = tmp_path / 'package'
    path.mkdir()
    (path / 'payload').write_text('expected bytes')
    manifest = {'product': 'LovestDNS', 'deployment': 'native', 'architecture': 'amd64', 'version': 'test.1',
                'files': {'payload': hashlib.sha256((path / 'payload').read_bytes()).hexdigest()}}
    (path / 'manifest.json').write_text(json.dumps(manifest))
    return path


def test_native_payload_rejects_tamper_and_unlisted_files(tmp_path):
    path = package(tmp_path)
    assert install.verify_package(path)['version'] == 'test.1'
    (path / 'payload').write_text('modified')
    with pytest.raises(ValueError, match='checksum'):
        install.verify_package(path)
    (path / 'payload').write_text('expected bytes')
    (path / 'unexpected').write_text('not declared')
    with pytest.raises(ValueError, match='unexpected'):
        install.verify_package(path)


def upgrade_archive(tmp_path, kind=None):
    package_dir = package(tmp_path)
    archive_path = tmp_path / 'package.tar.gz'
    root = 'lovestdns-test.1' if kind != 'root-name' else 'other'

    def add_member(archive, name, content=b'', *, mode=0o644, member_type=tarfile.REGTYPE):
        member = tarfile.TarInfo(name)
        member.size = len(content)
        member.mode = mode
        member.type = member_type
        archive.addfile(member, BytesIO(content))

    with tarfile.open(archive_path, 'w:gz') as archive:
        for file in sorted(package_dir.iterdir()):
            add_member(archive, f'{root}/{file.name}', file.read_bytes())
        if kind == 'members':
            for index in range(4095):
                add_member(archive, f'{root}/file-{index}')
        elif kind == 'setuid':
            add_member(archive, f'{root}/program', mode=0o4755)
        elif kind == 'symlink':
            add_member(archive, f'{root}/link', member_type=tarfile.SYMTYPE)
        elif kind in {'parent', 'absolute', 'backslash', 'colon', 'duplicate', 'second-root'}:
            names = {'parent': f'{root}/child/../payload', 'absolute': f'/{root}/extra',
                     'backslash': f'{root}/a\\b', 'colon': f'{root}/a:b', 'duplicate': f'{root}//./payload',
                     'second-root': 'lovestdns-second/other'}
            add_member(archive, names[kind])
    return archive_path


def run_upgrade(monkeypatch, archive, digest):
    monkeypatch.setattr(install, 'os', SimpleNamespace(geteuid=lambda: 0, fstat=os.fstat))
    monkeypatch.setattr(sys, 'argv', ['install.py', 'upgrade', str(archive), '--sha256', digest])
    install.main()


@pytest.mark.parametrize('kind,error', [
    ('archive-size', 'package exceeds its size limit'), ('expanded-size', 'Extracted package exceeds'),
    ('members', 'Too many native package entries'), ('setuid', 'Unsafe native package entry'),
    ('parent', 'Unsafe native package entry'), ('absolute', 'Unsafe native package entry'),
    ('backslash', 'Unsafe native package entry'), ('colon', 'Unsafe native package entry'),
    ('duplicate', 'Unsafe native package entry'), ('symlink', 'Unsafe native package entry'),
    ('second-root', 'Expected one native package directory'), ('root-name', 'Expected one native package directory'),
    ('digest', 'SHA-256 differs'),
])
def test_upgrade_rejects_invalid_archive_before_extraction(tmp_path, monkeypatch, kind, error):
    archive = upgrade_archive(tmp_path, kind)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    if kind == 'archive-size':
        monkeypatch.setattr(install, 'MAX_ARCHIVE', archive.stat().st_size - 1)
    elif kind == 'expanded-size':
        monkeypatch.setattr(install, 'MAX_EXTRACTED', 1)
    elif kind == 'digest':
        digest = '0' * 64
    monkeypatch.setattr(tarfile.TarFile, 'extractall', lambda *_args, **_kwargs: pytest.fail('Extracted an invalid archive'))
    monkeypatch.setattr(install, 'install', lambda *_: pytest.fail('Started installation from an invalid archive'))
    with pytest.raises(ValueError, match=error):
        run_upgrade(monkeypatch, archive, digest)


@pytest.mark.parametrize('with_data_filter', [True, False])
def test_upgrade_streams_checksums_and_uses_supported_extraction_filter(tmp_path, monkeypatch, with_data_filter):
    archive = upgrade_archive(tmp_path)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    read_bytes, extract = Path.read_bytes, tarfile.TarFile.extractall
    installed, filters = [], []

    def forbid_whole_file_reads(path):
        assert path != archive and path.name != 'payload'
        return read_bytes(path)

    def observe_extraction(archive, *args, **kwargs):
        filters.append(kwargs.get('filter'))
        if not with_data_filter and hasattr(tarfile, 'data_filter'):
            # Emulate the unfiltered default of Python versions without filters.
            kwargs.setdefault('filter', 'fully_trusted')
        return extract(archive, *args, **kwargs)

    def receive(args, path):
        assert args.sha256 == digest
        installed.append(install.verify_package(path)['version'])

    if not with_data_filter:
        legacy_tarfile = SimpleNamespace(**vars(tarfile))
        if hasattr(legacy_tarfile, 'data_filter'):
            del legacy_tarfile.data_filter
        monkeypatch.setattr(install, 'tarfile', legacy_tarfile)
    monkeypatch.setattr(Path, 'read_bytes', forbid_whole_file_reads)
    monkeypatch.setattr(tarfile.TarFile, 'extractall', observe_extraction)
    monkeypatch.setattr(install, 'install', receive)
    run_upgrade(monkeypatch, archive, digest)
    assert installed == ['test.1']
    assert filters == ['data' if with_data_filter and hasattr(tarfile, 'data_filter') else None]


def test_atomic_uses_private_unique_files_and_cleans_after_failed_replace(tmp_path, monkeypatch):
    path = tmp_path / 'service.env'
    path.write_text('original')
    seen = []
    replace = os.replace

    def track(source, target):
        temporary = Path(source)
        assert temporary.parent == path.parent
        if os.name == 'posix':
            assert temporary.stat().st_mode & 0o777 == 0o640
        seen.append(temporary)
        if len(seen) == 1:
            raise OSError('injected replace failure')
        replace(source, target)

    monkeypatch.setattr(os, 'replace', track)
    with pytest.raises(OSError, match='injected'):
        install.atomic(path, 'failed', 0o640)
    assert path.read_text() == 'original'
    assert list(tmp_path.iterdir()) == [path]
    install.atomic(path, 'saved', 0o640)
    assert path.read_text() == 'saved' and seen[0] != seen[1]


def test_atomic_refuses_symbolic_links(tmp_path):
    target = tmp_path / 'target'
    target.write_text('original')
    path = tmp_path / 'service.env'
    try:
        path.symlink_to(target)
    except OSError:
        if os.name == 'nt':
            pytest.skip('file symlinks unavailable')
        raise
    with pytest.raises(ValueError, match='symbolic-link'):
        install.atomic(path, 'changed')
    assert path.is_symlink() and target.read_text() == 'original'


def test_switch_is_atomic_and_fsyncs_parent(tmp_path, monkeypatch):
    current = tmp_path / 'current'
    current.write_text('original')
    stale = tmp_path / 'current.new'
    stale.write_text('legacy temporary')
    observed = []
    replace = os.replace

    def symlink(link, target, *, target_is_directory):
        assert target_is_directory
        with link.open('x') as output:
            output.write(str(target))

    def publish(source, target):
        assert target == current and source.parent == current.parent
        observed.append(source)
        if len(observed) == 1:
            raise OSError('interrupted replace')
        replace(source, target)

    synchronized = []
    monkeypatch.setattr(Path, 'symlink_to', symlink)
    monkeypatch.setattr(os, 'replace', publish)
    monkeypatch.setattr(install, 'fsync_dir', synchronized.append)
    with pytest.raises(OSError, match='interrupted'):
        install.switch(current, 'next')
    assert current.read_text() == 'original' and not observed[0].exists()
    install.switch(current, 'next')
    assert current.read_text() == 'next' and observed[0] != observed[1]
    assert synchronized == [tmp_path] and stale.exists()


def test_install_lock_cleans_only_stale_symlinks_after_flock(tmp_path, monkeypatch):
    stale = [tmp_path / 'current.new', tmp_path / '.current.new-leftover']
    foreign = tmp_path / '.current.new-regular'
    for path in [*stale, foreign]:
        path.touch()
    locked = False
    is_symlink = Path.is_symlink

    def flock(_lock, _flags):
        nonlocal locked
        assert all(path.is_file() for path in stale)
        locked = True

    def marked_link(path):
        if path in stale:
            assert locked
            return True
        return is_symlink(path)

    monkeypatch.setitem(sys.modules, 'fcntl', SimpleNamespace(flock=flock, LOCK_EX=1, LOCK_NB=2))
    monkeypatch.setattr(Path, 'is_symlink', marked_link)
    with install.install_lock({'home': tmp_path}):
        assert all(not path.exists() for path in stale)
        assert foreign.is_file()


def test_disk_preflight_groups_requirements_by_device(tmp_path, monkeypatch):
    home, storage, temp = (tmp_path / name for name in ('home', 'storage', 'temp'))
    for folder in (home, storage, temp):
        folder.mkdir()
    stat_path = Path.stat
    devices = {home: 1, storage: 1, temp: 2}

    def stat_device(path, **kwargs):
        info = stat_path(path, **kwargs)
        return SimpleNamespace(st_dev=devices[path], st_mode=info.st_mode) if path in devices else info

    usage = {home: install.DISK_HEADROOM + 25, temp: install.DISK_HEADROOM + 8}
    monkeypatch.setattr(Path, 'stat', stat_device)
    monkeypatch.setattr(shutil, 'disk_usage', lambda path: SimpleNamespace(free=usage[path]))
    amounts = ((home / 'new-release', 10), (storage / 'new-import', 16), (temp, 8))
    with pytest.raises(ValueError, match='Not enough disk space.*home'):
        install.check_disk_space(*amounts)
    usage[home] += 1
    install.check_disk_space(*amounts)
    usage[temp] -= 1
    with pytest.raises(ValueError, match='Not enough disk space.*temp'):
        install.check_disk_space(*amounts)


@pytest.mark.parametrize('source_epoch', [None, '1790000000'])
def test_native_archives_are_byte_reproducible(tmp_path, monkeypatch, source_epoch):
    build = runpy.run_path(str(ROOT / 'scripts/build-native-package.py'))
    if source_epoch is None:
        monkeypatch.delenv('SOURCE_DATE_EPOCH', raising=False)
    else:
        monkeypatch.setenv('SOURCE_DATE_EPOCH', source_epoch)
    archives = []
    for number, names in enumerate([('b', 'a'), ('a', 'b')], start=1):
        root = tmp_path / str(number) / 'lovestdns-1.2.3'
        root.mkdir(parents=True)
        for name in names:
            (root / name).mkdir()
            entry = root / name / 'payload'
            entry.write_bytes(name.encode())
            entry.chmod(0o666 if number == 1 else 0o644)
            os.utime(entry, (1000 * number, 1000 * number))
        output = tmp_path / f'package-{number}.tar.gz'
        build['write_archive'](root, output)
        archives.append(output.read_bytes())
        with tarfile.open(output) as tar:
            archive_names = tar.getnames()
            assert archive_names == sorted(archive_names)
            assert all(not member.mode & 0o022 for member in tar)
            assert all((member.uid, member.gid, member.uname, member.gname, member.mtime)
                       == (0, 0, 'root', 'root', int(source_epoch or 0)) for member in tar)
    assert archives[0] == archives[1] and archives[0][4:8] == b'\0' * 4


@pytest.mark.parametrize('with_hash', [False, True])
def test_native_wheel_download_explicitly_requires_lock_hashes(tmp_path, with_hash):
    build = runpy.run_path(str(ROOT / 'scripts/build-native-package.py'))
    fetch = build['download_wheels']
    commands = []
    fetch.__globals__['run'] = commands.append
    lock = tmp_path / 'requirements.lock.txt'
    hashes = ' \\\n --hash=sha256:' + hashlib.sha256(b'fixture wheel').hexdigest() if with_hash else ''
    lock.write_text('fixture==1.2.3' + hashes + '\n', encoding='utf-8')
    fetch(lock, tmp_path / 'wheels')
    assert [args[args.index('--python-version') + 1] for args in commands] == ['310', '311', '312', '313', '314']
    assert all(args[args.index('--platform') + 1] == 'manylinux2014_x86_64' for args in commands)
    assert all('--require-hashes' in args and '--only-binary=:all:' in args for args in commands)


def test_runtime_requirements_agree():
    native = ROOT / 'packaging/native/requirements.lock.txt'
    integrated = ROOT / 'packaging/integrated/requirements.txt'
    pins = [line.partition('==')[0].lower() + '==' + line.partition('==')[2].split()[0]
            for line in native.read_text().splitlines() if '==' in line and not line.lstrip().startswith('#')]
    assert set(pins) == set(integrated.read_text().lower().splitlines())


def test_preflight_enables_reuse_only_for_tcp(monkeypatch):
    probes = []

    class Socket:
        def __init__(self, family, kind):
            self.kind = kind
            self.options = []

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def setsockopt(self, level, option, value):
            self.options.append((level, option, value))

        def bind(self, address):
            probes.append((self.kind, address, self.options))

    monkeypatch.setattr(install.socket, 'socket', Socket)
    install.preflight_ports({**install.DEFAULTS, 'CNAUTO': 'no'})
    reuse = [(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)]
    assert probes == [(socket.SOCK_STREAM, ('127.0.0.1', 8123), reuse),
                      (socket.SOCK_STREAM, ('0.0.0.0', 53), reuse), (socket.SOCK_DGRAM, ('0.0.0.0', 53), [])]


@pytest.mark.parametrize('forward', ['192.0.2.4', '::'])
def test_native_preflight_uses_instance_internal_ports(monkeypatch, forward):
    bound = []

    class Socket:
        def __init__(self, family, kind):
            self.kind = kind

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def setsockopt(self, *_):
            pass

        def bind(self, address):
            bound.append((address, self.kind))

    monkeypatch.setattr(install.socket, 'socket', Socket)
    config = {**install.DEFAULTS, 'FORWARD_BIND_ADDRESS': forward}
    install.preflight_ports(config)
    default = list(bound)
    bound.clear()
    install.preflight_ports({**config, 'INTERNAL_PORT_BASE': '5301'})
    assert bound == default
    bound.clear()
    install.preflight_ports({**config, 'INTERNAL_PORT_BASE': '15301'})
    assert bound[:3] == default[:3]
    expected = [('127.0.0.1', port) for port in range(15301, 15305)] + [(forward, 15304)]
    assert bound[3:] == [(address, kind) for address in expected for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM)]
    assert {port for (_, port), _ in bound}.isdisjoint(range(5301, 5305))


def test_native_port_base_validation_and_default_environment_bytes(tmp_path):
    config = install.DEFAULTS.copy()
    path = tmp_path / 'native.env'
    install.write_env(path, config)
    default = path.read_bytes()
    install.write_env(path, {**config, 'INTERNAL_PORT_BASE': '5301'})
    assert path.read_bytes() == default
    install.write_env(path, {**config, 'INTERNAL_PORT_BASE': '15301'})
    assert install.read_env(path)['INTERNAL_PORT_BASE'] == '15301'
    for base in ('1024', '5301', '15301', '65500'):
        install.validate_config({**config, 'INTERNAL_PORT_BASE': base})
    for base in ('', '1023', '65501', 'invalid', '5301;echo', '５３０１'):
        with pytest.raises(ValueError, match='INTERNAL_PORT_BASE'):
            install.validate_config({**config, 'INTERNAL_PORT_BASE': base})
    with pytest.raises(ValueError, match='overlaps'):
        install.validate_config({**config, 'INTERNAL_PORT_BASE': '15301', 'SUITE_DNS_PORT': '15304'})
    install.validate_config({**config, 'CNAUTO': 'no', 'INTERNAL_PORT_BASE': '15301', 'SUITE_DNS_PORT': '15304'})


def test_native_health_uses_private_collector_and_dns_without_token_api(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    backend = home / 'current/app/backend'
    backend.mkdir(parents=True)
    (backend / 'runtime_client.py').write_text('def snapshot():\n    return {"core_healthy": True}\n')
    monkeypatch.setattr(install, 'read_env', lambda _: install.DEFAULTS.copy())
    monkeypatch.setenv('SUITE_RUN_DIR', 'original-test-run')
    calls = []
    class Web:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *args): pass
    class Opener:
        def open(self, url, timeout):
            calls.append(url)
            return Web()
    class DNS:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def settimeout(self, _): pass
        def connect(self, target): assert target == ('127.0.0.1', 53)
        def send(self, packet): self.packet = packet
        def recv(self, _): return self.packet[:2] + b'\x81\x83' + self.packet[4:]
    monkeypatch.setattr(install.urllib.request, 'build_opener', lambda *_: Opener())
    monkeypatch.setattr(install.socket, 'socket', lambda *_: DNS())
    p = {'home': home, 'run': tmp_path / 'run', 'config': tmp_path / 'config'}
    assert install.healthy(p)['dns_responded']
    assert calls == ['http://127.0.0.1:8123/']
    assert install.os.environ['SUITE_RUN_DIR'] == 'original-test-run'


def test_native_health_rejects_failed_bootstrap_before_dns_probe(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    backend = home / 'current/app/backend'
    backend.mkdir(parents=True)
    (backend / 'runtime_client.py').write_text('def snapshot():\n    return {"components": {"bootstrap": {"statename": "FATAL"}}}\n')
    monkeypatch.setattr(install, 'read_env', lambda _: install.DEFAULTS.copy())
    with pytest.raises(RuntimeError, match='bootstrap failed'):
        install.healthy({'home': home, 'run': tmp_path / 'run', 'config': tmp_path / 'config'}, timeout=0)


def test_native_environment_is_literal_and_rejects_runtime_override(tmp_path):
    path = tmp_path / 'native.env'
    values = {'SUITE_INSTANCE_NAME': 'literal-$(id)-`id`-$HOME-"quoted"', 'SOCKS5': '127.0.0.1:1080'}
    install.write_env(path, values)
    assert install.read_env(path) == values
    path.write_text('PYTHONPATH="/data/evil"\n')
    with pytest.raises(ValueError, match='Unsupported'):
        install.read_env(path)
    with pytest.raises(ValueError, match='one line'):
        install.write_env(path, {'SUITE_INSTANCE_NAME': 'value\nInjected=yes'})


def test_install_receipts_live_outside_packages_and_survive_release_selection(tmp_path):
    p = {'name': 'lovestdns-validation', 'home': tmp_path}
    release1 = tmp_path / 'releases' / 'test.1'
    release1.mkdir(parents=True)
    (release1 / 'manifest.json').write_text(json.dumps({'version': 'test.1'}))
    receipt1 = install.installation_receipt(p, release1)
    assert receipt1['archive_sha256'] is None
    assert list(release1.iterdir()) == [release1 / 'manifest.json']
    release2 = tmp_path / 'releases' / 'test.2'
    release2.mkdir()
    (release2 / 'manifest.json').write_text(json.dumps({'version': 'test.2'}))
    receipt2 = install.installation_receipt(p, release2, 'b' * 64)
    assert receipt2['archive_sha256'] == 'b' * 64
    assert receipt1['manifest_sha256'] != receipt2['manifest_sha256']
    assert json.loads((tmp_path / 'receipts/test.1.json').read_text()) == receipt1
    assert json.loads((tmp_path / 'receipts/test.2.json').read_text()) == receipt2


def resolve_selected_release(monkeypatch, current, selected):
    # Keep current's symlink semantics in tests without Windows symlink privileges.
    resolve = Path.resolve

    def resolve_link(path, *args, **kwargs):
        if path == current and selected and path.exists():
            path = selected[-1]
        return resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'resolve', resolve_link)


@pytest.fixture
def prune_instance(tmp_path, monkeypatch):
    p = {key: tmp_path / key for key in ('home', 'storage', 'config', 'unit', 'run', 'ctl')}
    p['name'] = 'lovestdns-test'
    for root in (p['home'] / 'releases', p['home'] / 'receipts', p['storage'] / 'backups'):
        root.mkdir(parents=True)

    # Simulate the install lock on Windows and assert that install and prune
    # never try to acquire the non-reentrant lock twice.
    held = False

    @contextmanager
    def exclusive(paths):
        nonlocal held
        assert paths == p and not held
        held = True
        try:
            yield
        finally:
            held = False

    monkeypatch.setattr(install, 'install_lock', exclusive)
    return p


@pytest.fixture
def install_link(monkeypatch):
    aliases = {}
    resolve, path_stat, path_lstat, is_symlink = Path.resolve, Path.stat, Path.lstat, Path.is_symlink

    def link(path, target, *, is_dir=False):
        try:
            path.symlink_to(target, target_is_directory=is_dir)
        except OSError as exc:
            if os.name != 'nt' or exc.winerror != 1314:
                raise
            # These Windows runners lack symlink privileges. Keep the same
            # symlink metadata and resolution at the filesystem boundary.
            path.touch()
            aliases[path] = target

    def resolve_link(path, *args, **kwargs):
        return resolve(aliases.get(path, path), *args, **kwargs)

    def stat_link(path, *, follow_symlinks=True):
        if path in aliases:
            if not follow_symlinks:
                return SimpleNamespace(st_mode=stat.S_IFLNK)
            path = aliases[path]
        return path_stat(path, follow_symlinks=follow_symlinks)

    def is_symlink_link(path):
        return path in aliases or is_symlink(path)

    def lstat_link(path):
        return stat_link(path, follow_symlinks=False) if path in aliases else path_lstat(path)

    monkeypatch.setattr(Path, 'resolve', resolve_link)
    monkeypatch.setattr(Path, 'stat', stat_link)
    monkeypatch.setattr(Path, 'lstat', lstat_link)
    monkeypatch.setattr(Path, 'is_symlink', is_symlink_link)
    return link


def older_directory(path, age_order, content=b''):
    path.mkdir()
    (path / 'payload').write_bytes(content)
    stamp = 1_700_000_000_000_000_000 + age_order * 100_000
    os.utime(path, ns=(stamp, stamp))
    return path


def test_prune_cli_preview_and_actual_removal_protect_referenced_paths(prune_instance, install_link, monkeypatch, capsys):
    p = prune_instance
    releases, receipts, backups = p['home'] / 'releases', p['home'] / 'receipts', p['storage'] / 'backups'
    active = older_directory(releases / 'active', 0)
    rollback = older_directory(releases / 'older-rollback', 1)
    retry = older_directory(releases / 'old-retry-a1b2', 2, b'retry')
    kept_release = older_directory(releases / 'newer-unused', 3)
    protected = older_directory(backups / '20261001-120000', 0)
    record = protected / 'release.json'
    record.write_text(json.dumps({'release': str(rollback)}))
    os.utime(protected, ns=(active.stat().st_mtime_ns, active.stat().st_mtime_ns))
    old_backup = older_directory(backups / '20261003-120000', 2, b'backup')
    displaced = older_directory(backups / 'pre-rollback-a3b1', 3, b'displaced')
    kept_backup = older_directory(backups / '20261002-120000-abcd', 4)
    unknown = older_directory(backups / 'foreign-backup', 1, b'preserve')
    outside = older_directory(p['home'] / 'outside', 2, b'outside')
    (backups / '20261002-220000').touch()
    (releases / 'non-release-file').touch()
    install_link(p['home'] / 'current', active, is_dir=True)
    install_link(backups / '20261004-120000', outside, is_dir=True)
    install_link(releases / 'external-link', outside, is_dir=True)
    displaced_mtime = displaced.stat().st_mtime_ns
    install_link(displaced / 'nested-link', outside, is_dir=True)
    os.utime(displaced, ns=(displaced_mtime, displaced_mtime))
    (p['home'] / 'rollback.json').write_text(json.dumps({'backup': str(protected)}))
    for name in (active.name, rollback.name, kept_release.name, retry.name, 'external-link', 'orphan'):
        (receipts / (name + '.json')).write_bytes(b'{}')
    install_link(receipts / 'linked.json', receipts / 'orphan.json')
    (receipts / 'directory.json').mkdir()
    (receipts / 'foreign.txt').touch()

    monkeypatch.setattr(install.os, 'geteuid', lambda: 0, raising=False)
    monkeypatch.setattr(install, 'paths', lambda instance: p)
    monkeypatch.setattr(sys, 'argv', ['lovestdnsctl', 'prune', '--keep-backups', '1', '--keep-releases', '1', '--dry-run'])
    install.main()
    preview = json.loads(capsys.readouterr().out)
    assert preview == {'dry_run': True, 'protected_backups': [str(protected)], 'kept_backups': [str(kept_backup)],
                       'removed_backups': [str(displaced), str(old_backup)],
                       'protected_releases': [str(active), str(rollback)], 'kept_releases': [str(kept_release)],
                       'removed_releases': [str(retry)],
                       'removed_receipts': [str(receipts / f'{name}.json') for name in ('external-link', retry.name, 'orphan')],
                       'reclaimed_bytes': len(b'displacedbackupretry{}{}{}')}
    for key in ('removed_backups', 'removed_releases', 'removed_receipts'):
        assert all(Path(name).exists() for name in preview[key])

    assert install.prune(p, keep_backups=1, keep_releases=1) == {**preview, 'dry_run': False}
    for key in ('removed_backups', 'removed_releases', 'removed_receipts'):
        assert not any(Path(name).exists() for name in preview[key])
    assert unknown.is_dir() and (outside / 'payload').read_bytes() == b'outside'
    assert (p['home'] / 'current').resolve(strict=True) == active and record.is_file()
    assert (backups / '20261004-120000').is_symlink() and (releases / 'external-link').is_symlink()
    assert (backups / '20261002-220000').is_file() and (releases / 'non-release-file').is_file()
    assert (receipts / 'linked.json').is_symlink() and (receipts / 'directory.json').is_dir()
    assert (receipts / 'foreign.txt').is_file()
    assert all((receipts / (release.name + '.json')).is_file() for release in (active, rollback, kept_release))
    assert not install.prune(p, keep_backups=1, keep_releases=1)['reclaimed_bytes']


def test_prune_preserves_the_release_of_a_retained_backup(prune_instance, install_link):
    p = prune_instance
    releases, backups = p['home'] / 'releases', p['storage'] / 'backups'
    active = older_directory(releases / 'active', 3)
    rollback = older_directory(releases / 'rollback', 2)
    discard = older_directory(releases / 'unused', 1)
    retained = older_directory(releases / 'older', 0)
    active_backup = older_directory(backups / '20261127-120000', 3)
    retained_backup = older_directory(backups / '20261126-120000', 2)
    discard_backup = older_directory(backups / '20261125-120000', 1)
    for backup, release in ((active_backup, rollback), (retained_backup, retained), (discard_backup, discard)):
        stamp = backup.stat().st_mtime_ns
        (backup / 'release.json').write_text(json.dumps({'release': str(release)}))
        os.utime(backup, ns=(stamp, stamp))
    install_link(p['home'] / 'current', active, is_dir=True)
    (p['home'] / 'rollback.json').write_text(json.dumps({'backup': str(active_backup)}))

    plan = install.prune(p, keep_backups=1, keep_releases=0, dry_run=True)
    assert plan['kept_backups'] == [str(retained_backup)]
    assert plan['protected_releases'] == sorted(map(str, (active, rollback, retained)))
    assert plan['removed_releases'] == [str(discard)]

    install.prune(p, keep_backups=1, keep_releases=0)
    assert retained_backup.is_dir() and retained.is_dir()
    assert not discard_backup.exists() and not discard.exists()


def test_prune_refuses_a_redirected_release_root(prune_instance, install_link, tmp_path):
    p = prune_instance
    releases = p['home'] / 'releases'
    releases.rmdir()
    outside = tmp_path / 'other-instance'
    outside.mkdir()
    release = older_directory(outside / 'release', 0, b'outside')
    backup = older_directory(p['storage'] / 'backups/20261001-120000', 0)
    install_link(releases, outside, is_dir=True)
    with pytest.raises(ValueError, match='Unsafe releases directory'):
        install.prune(p, keep_backups=0, keep_releases=0)
    assert release.is_dir() and backup.is_dir()


@pytest.mark.parametrize('broken', ['invalid-json', 'unreadable', 'wrong-type', 'outside-backup', 'bad-release'])
def test_prune_rejects_invalid_rollback_metadata_before_any_removal(prune_instance, tmp_path, monkeypatch, broken):
    p = prune_instance
    release = older_directory(p['home'] / 'releases/old', 0, b'release')
    backup = older_directory(p['storage'] / 'backups/20261001-120000', 0, b'backup')
    receipt = p['home'] / 'receipts/orphan.json'
    receipt.touch()
    rollback = p['home'] / 'rollback.json'
    rollback.write_text(json.dumps({'backup': str(backup)}))
    (backup / 'release.json').write_text(json.dumps({'release': str(release)}))
    if broken == 'invalid-json':
        rollback.write_text('{')
    elif broken == 'unreadable':
        read = Path.read_text

        def read_text(path, *args, **kwargs):
            if path == rollback:
                raise PermissionError('injected unreadable rollback.json')
            return read(path, *args, **kwargs)

        monkeypatch.setattr(Path, 'read_text', read_text)
    elif broken == 'wrong-type':
        rollback.write_text(json.dumps({'backup': []}))
    elif broken == 'outside-backup':
        rollback.write_text(json.dumps({'backup': str(tmp_path)}))
    else:
        (backup / 'release.json').write_text(json.dumps({'release': str(tmp_path)}))

    with pytest.raises(ValueError, match='invalid rollback.json or release.json'):
        install.prune(p, keep_backups=0, keep_releases=0)
    assert all(path.exists() for path in (release, backup, receipt))


@pytest.mark.parametrize('value', ['-1', '101', '1.5'])
def test_prune_cli_rejects_invalid_retention_counts(value, monkeypatch, capsys):
    monkeypatch.setattr(sys, 'argv', ['lovestdnsctl', 'prune', '--keep-backups', value])
    with pytest.raises(SystemExit) as error:
        install.main()
    assert error.value.code == 2 and '--keep-backups' in capsys.readouterr().err


@pytest.mark.parametrize('prune_error', [None, OSError, ValueError])
def test_same_second_upgrades_reserve_unique_backups_and_prune_after_commit(prune_instance, tmp_path, monkeypatch,
                                                                          capsys, prune_error):
    p = prune_instance
    package_dir = package(tmp_path)
    releases, backups = p['home'] / 'releases', p['storage'] / 'backups'
    active = older_directory(releases / 'old', 0)
    (active / 'manifest.json').write_text(json.dumps({'version': 'old'}))
    old_backups = [older_directory(backups / f'20261001-12000{i}', i) for i in range(3)]
    old_releases = [older_directory(releases / f'old-retry-{i}', i) for i in range(3)]
    install.write_env(p['config'], install.DEFAULTS.copy())
    p['unit'].write_text('old unit')
    current = p['home'] / 'current'
    current.mkdir()
    selected, pruned, suffix_sizes = [active], [], []
    resolve_selected_release(monkeypatch, current, selected)
    suffixes = iter(['1a2b', '1a2b', '3c4d'])
    token_hex, prune, lock = install.secrets.token_hex, install._prune_unlocked, install.install_lock
    lock_events = []

    @contextmanager
    def tracked_lock(paths):
        with lock(paths):
            lock_events.append('acquired')
            try:
                yield
            finally:
                lock_events.append('released')

    def token(size):
        if size == 2:
            suffix_sizes.append(size)
            return next(suffixes)
        return token_hex(size)

    def prune_after_upgrade(paths, **options):
        lock_events.append('pruned')
        assert options == {'keep_backups': 2, 'keep_releases': 2}
        assert p['ctl'].is_file() and current.resolve() == selected[-1]
        backup = Path(json.loads((p['home'] / 'rollback.json').read_text())['backup'])
        assert json.loads((backup / 'release.json').read_text())['release'] == str(selected[-2])
        pruned.append(backup)
        if prune_error:
            raise prune_error('injected prune failure')
        return prune(paths, **options)

    def unexpected_restore(*args, **kwargs):
        pytest.fail('A cleanup error rolled back a successful install')

    for name, substitute in {
        'paths': lambda _: p, 'dependencies': lambda: None, 'is_active': lambda _: True,
        'command': lambda *args, **kwargs: None, 'healthy': lambda _: {'dns_responded': True},
        'switch': lambda path, release: selected.append(release), 'configure_online_updater': lambda *_: None,
        'restore': unexpected_restore, 'install_lock': tracked_lock, '_prune_unlocked': prune_after_upgrade,
        'time': SimpleNamespace(strftime=lambda _: '20261127-120000', time=time.time),
    }.items():
        monkeypatch.setattr(install, name, substitute)
    monkeypatch.setattr(install.secrets, 'token_hex', token)
    monkeypatch.setattr(shutil, 'disk_usage', lambda _: SimpleNamespace(free=1024 ** 3))
    args = SimpleNamespace(instance='test', config=None, import_data=None)
    for expected in ('test.1', 'test.2'):
        manifest = package_dir / 'manifest.json'
        manifest.write_text(json.dumps({**json.loads(manifest.read_text()), 'version': expected}))
        install.install(args, package_dir)
        captured = capsys.readouterr()
        assert json.loads(captured.out)['installed'] == expected
        assert ('injected prune failure' in captured.err) == bool(prune_error)
        assert selected[-1].name == expected

    assert lock_events == ['acquired', 'pruned', 'released'] * 2
    assert suffix_sizes == [2, 2, 2]
    assert [path.name for path in pruned] == ['20261127-120000-1a2b', '20261127-120000-3c4d']
    assert all(path.is_dir() for path in pruned)
    assert old_backups[0].is_dir() == old_releases[0].is_dir() == bool(prune_error)


@pytest.mark.parametrize('failure', ['copy', 'venv', 'self-check', 'receipt', 'readiness'])
def test_failed_install_cleans_unselected_release_and_keeps_old(tmp_path, monkeypatch, failure):
    package_dir = package(tmp_path)
    p = {key: tmp_path / key for key in ('home', 'storage', 'config', 'unit', 'run', 'ctl')}
    p['name'] = 'lovestdns-test'
    old = p['home'] / 'releases/old'
    old.mkdir(parents=True)
    (old / 'manifest.json').write_text(json.dumps({'version': 'old'}))
    (old / 'payload').write_text('active data')
    install.installation_receipt(p, old)
    receipt = p['home'] / 'receipts/old.json'
    original_receipt = receipt.read_bytes()
    install.write_env(p['config'], install.DEFAULTS.copy())
    p['unit'].write_text('old service unit')
    current = p['home'] / 'current'
    shutil.copytree(old, current)
    selected, commands = [old], []
    resolve_selected_release(monkeypatch, current, selected)
    copytree, write_receipt = shutil.copytree, install.installation_receipt

    def copy(source, target, *args, **kwargs):
        if source == package_dir and failure == 'copy':
            (target / 'partial').touch()
            raise OSError('injected copy failure')
        return copytree(source, target, *args, **kwargs)

    def command(argv, **_):
        commands.append(argv)
        if (failure == 'venv' and argv[1:3] == ['-m', 'venv']
                or failure == 'self-check' and Path(argv[0]).name == 'redis-server'):
            raise RuntimeError(f'injected {failure} failure')

    def record_receipt(*args):
        write_receipt(*args)
        if failure == 'receipt':
            raise OSError('injected receipt failure')

    def switch(link, release):
        assert link == current
        selected.append(release)

    def healthy(_):
        if selected[-1] != old:
            raise RuntimeError('injected readiness failure')
        return {'dns_responded': True}

    for name, substitute in {
        'paths': lambda _: p, 'dependencies': lambda: None, 'install_lock': lambda _: nullcontext(),
        'is_active': lambda _: True, 'command': command, 'switch': switch, 'healthy': healthy,
        'installation_receipt': record_receipt, 'configure_online_updater': lambda *_: None,
    }.items():
        monkeypatch.setattr(install, name, substitute)
    monkeypatch.setattr(shutil, 'copytree', copy)
    monkeypatch.setattr(shutil, 'disk_usage', lambda _: SimpleNamespace(free=1024 ** 3))

    args = SimpleNamespace(instance='test', config=None, import_data=None)
    with pytest.raises((OSError, RuntimeError), match=f'injected {failure}'):
        install.install(args, package_dir)
    assert current.resolve() == old
    assert list(old.parent.iterdir()) == [old]
    assert list(receipt.parent.iterdir()) == [receipt]
    assert receipt.read_bytes() == original_receipt
    assert (old / 'payload').read_text() == 'active data'
    assert p['unit'].read_text() == 'old service unit'
    assert not list((p['storage'] / 'backups').glob('*'))
    assert not (p['home'] / 'transaction.json').exists()
    if failure == 'readiness':
        assert selected == [old, old.with_name('test.1'), old]
    else:
        assert selected == [old]
        assert not any(argv[:2] in (['systemctl', 'start'], ['systemctl', 'stop']) for argv in commands)


@pytest.mark.parametrize('failure', ['readiness', 'updater'])
def test_failed_first_install_can_retry_same_version(tmp_path, monkeypatch, failure):
    package_dir = package(tmp_path)
    source = tmp_path / 'import'
    source.mkdir()
    (source / 'rules').write_text('original imported rules')
    unit = tmp_path / 'systemd/lovestdns-test.service'
    unit.parent.mkdir()
    paths = {'name': 'lovestdns-test', 'home': tmp_path / 'home', 'storage': tmp_path / 'storage',
             'config': tmp_path / 'etc/service.env', 'unit': unit, 'run': tmp_path / 'run',
             'ctl': tmp_path / 'lovestdns-testctl'}
    paths['home'].mkdir()
    args = SimpleNamespace(instance='test', config=None, import_data=source)
    calls, selected = [], []
    active = False
    resolve_selected_release(monkeypatch, paths['home'] / 'current', selected)

    def command(argv, **_):
        nonlocal active
        calls.append(argv)
        if argv == ['systemctl', 'start', unit.name]:
            active = True
        elif argv == ['systemctl', 'stop', unit.name]:
            active = False

    def switch(current, release):
        selected.append(release)
        current.touch(exist_ok=True)

    def probe(_):
        if failure == 'readiness' and len(selected) == 1:
            raise RuntimeError(failure)
        return {'dns_responded': True}

    def updater(_, release):
        if failure == 'updater' and len(selected) == 1:
            unit.with_name('lovestdns-test-update.path').write_text('# partial updater setup')
            raise RuntimeError(failure)

    for name, fixture in {
        'paths': lambda _: paths, 'dependencies': lambda: None, 'install_lock': lambda _: nullcontext(),
        'is_active': lambda _: active, 'preflight_ports': lambda _: None, 'command': command,
        'switch': switch, 'healthy': probe, 'configure_online_updater': updater,
    }.items():
        monkeypatch.setattr(install, name, fixture)

    with pytest.raises(RuntimeError, match=failure):
        install.install(args, package_dir)
    assert not active and not paths['ctl'].exists()
    assert not (paths['home'] / 'current').exists()
    assert not selected[0].exists() and not (paths['home'] / 'receipts/test.1.json').exists()
    assert not paths['config'].exists() and not paths['unit'].exists()
    assert not (paths['storage'] / 'data').exists() and not (paths['storage'] / 'state').exists()
    assert not (paths['home'] / 'transaction.json').exists()
    if failure == 'updater':
        assert ['systemctl', 'stop', '--no-block', 'lovestdns-test-update.path'] in calls
        assert not unit.with_name('lovestdns-test-update.path').exists()

    assert (source / 'rules').read_text() == 'original imported rules'
    install.install(args, package_dir)
    assert active and paths['ctl'].is_file()
    assert selected[0].name == selected[1].name == 'test.1'
    assert (paths['storage'] / 'data/rules').read_text() == 'original imported rules'
    assert not (paths['home'] / 'rollback.json').exists()
    with pytest.raises(ValueError, match='version is already active'):
        install.install(args, package_dir)


def test_native_unit_keeps_host_resolver_and_uses_private_data_mount():
    paths = {key: PurePosixPath(str(value).replace('\\', '/')) if isinstance(value, Path) else value
             for key, value in install.paths('validation').items()}
    value = install.service_unit(paths, install.DEFAULTS.copy())
    assert 'PrivateTmp=true' in value
    assert 'BindPaths=/var/lib/lovestdns-validation/data:/data' in value
    assert 'ProtectSystem=strict' in value
    assert all(setting in value for setting in install.SERVICE_HARDENING.splitlines())
    assert 'RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK AF_PACKET' in value
    assert '/etc/resolv.conf' not in value
    assert 'RootDirectory=' not in value and 'docker run' not in value
    with pytest.raises(ValueError):
        install.paths('../other')


@pytest.fixture
def native_component(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / 'integrated'))
    monkeypatch.delenv('INTERNAL_PORT_BASE', raising=False)
    source = ROOT / 'packaging/native/runtime'
    for name, path, package_dirs in (
        ('native', source / '__init__.py', [str(source)]),
        ('native.environment', source / 'environment.py', None),
        ('native.component', source / 'component.py', None),
    ):
        spec = importlib.util.spec_from_file_location(name, path, submodule_search_locations=package_dirs)
        module = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, name, module)
        spec.loader.exec_module(module)
    return sys.modules['native.component']


@pytest.mark.parametrize('mode,role,expected', [('no', 'raw', '192.0.2.4'), ('yes', 'raw', '127.0.0.1'),
                                              ('yes', 'forward', '127.0.0.1')])
def test_imported_unbound_templates_get_native_paths_and_separate_controls(native_component, monkeypatch, tmp_path, mode, role, expected):
    component = native_component
    shared_prepare = component.shared.prepare_unbound
    monkeypatch.setattr(component.shared, 'prepare_unbound', lambda value: shared_prepare(value, directory=tmp_path))
    monkeypatch.setattr(component, 'Path', lambda name: tmp_path / Path(name).name)
    monkeypatch.setenv('CNAUTO', mode)
    monkeypatch.setenv('DNS_BIND_ADDRESS', '192.0.2.4')
    monkeypatch.setenv('FORWARD_BIND_ADDRESS', '127.0.0.1')
    path = tmp_path / f'unbound_{role}.conf'
    path.write_text('server:\n    interface: 0.0.0.0\n    root-hints: "/etc/unbound/named.cache"\n')
    component.prepare_unbound(role)
    value = path.read_text()
    assert 'directory: "/tmp"' in value and '/etc/unbound/' not in value
    assert f'interface: {expected}' in value
    assert f'control-interface: /tmp/uc_{role}.sock' in value


def test_native_environment_keeps_user_rule_variables_and_rejects_execution_overrides(native_component):
    validate = sys.modules['native.environment'].validate
    validate({'LOCAL_IP': '192.0.2.5', 'SUITE_LOCAL_IP': '192.0.2.6', 'CNAUTO': 'yes'})
    for key in ('PATH', 'PYTHONPATH', 'LD_PRELOAD', 'BASH_ENV', 'SUITE_DNS_PORT', 'WEB_UI_TOKEN', 'LOVESTDNS_HOME',
                'INTERNAL_PORT_BASE'):
        with pytest.raises(ValueError, match='Reserved'):
            validate({key: 'override'})


def test_cnauto_internal_ports_render_without_collisions(native_component, monkeypatch, tmp_path):
    try:
        import tomllib
    except ModuleNotFoundError:
        import tomli as tomllib
    import yaml

    component = native_component
    shared_prepare = component.shared.prepare_unbound
    monkeypatch.setenv('CNAUTO', 'yes')
    monkeypatch.setenv('DNS_BIND_ADDRESS', '127.0.0.1')
    monkeypatch.setenv('SUITE_DNS_PORT', '15453')
    monkeypatch.setenv('FORWARD_BIND_ADDRESS', '127.0.0.1')
    monkeypatch.setenv('SUITE_BUILD_INFO', str(tmp_path / 'no-build-info.json'))

    def render(label, base):
        directory = tmp_path / label
        directory.mkdir()
        if base is None:
            monkeypatch.delenv('INTERNAL_PORT_BASE', raising=False)
        else:
            monkeypatch.setenv('INTERNAL_PORT_BASE', str(base))
        monkeypatch.setattr(component.shared, 'prepare_unbound', lambda role: shared_prepare(role, directory=directory))
        monkeypatch.setattr(component, 'Path', lambda name: directory if Path(name).name == 'dnscrypt-resolvers'
                            else directory / Path(name).name)
        for role, port in [('raw', 5301), ('forward', 5304)]:
            content = f'server:\n    interface: 0.0.0.0\n    port: {port}\n'
            if role == 'forward':
                content += 'forward-zone:\n    name: "."\n    forward-addr: 127.0.0.1@5302\n    forward-addr: 127.0.0.1@5303\n'
            (directory / f'unbound_{role}.conf').write_text(content, encoding='utf-8')
            component.prepare_unbound(role)
        for socks, name in [(False, 'dnscrypt.toml'), (True, 'dnscrypt_socks.toml')]:
            path = directory / name
            path.write_text("listen_addresses = ['0.0.0.0:5302']\n"
                            "bootstrap_resolvers = ['127.0.0.1:5301', '192.0.2.53:53']\n", encoding='utf-8')
            component.prepare_dnscrypt(socks)
            once = path.read_bytes()
            component.prepare_dnscrypt(socks)
            assert path.read_bytes() == once, 'DNSCrypt worker restart must retain its ports'
        (directory / 'mosdns.yaml').write_text(
            'plugins:\n'
            '  - tag: local_unbound\n    args:\n      upstreams:\n        - addr: "udp://127.0.0.1:5301"\n'
            '  - tag: forward_unbound\n    args:\n      upstreams:\n        - addr: "udp://127.0.0.1:5304"\n'
            '        - addr: "udp://127.0.0.1:5303"\n'
            '  - tag: forward_dnscrypt\n    args:\n      upstreams:\n        - addr: "udp://127.0.0.1:5302"\n'
            '  - tag: udp_server\n    args:\n      listen: :53\n'
            '  - tag: tcp_server\n    args:\n      listen: :53\n', encoding='utf-8')
        component.render_mosdns()
        return {file.name: file.read_bytes() for file in directory.iterdir()}

    default = render('default', None)
    assert default == render('explicit-default', 5301)
    custom = render('custom', 15301)
    assert b'port: 15301' in custom['unbound_raw.conf']
    assert b'port: 15304' in custom['unbound_forward.conf']
    assert b'forward-addr: 127.0.0.1@15302' in custom['unbound_forward.conf']
    assert b'forward-addr: 127.0.0.1@15303' in custom['unbound_forward.conf']
    for name, port in [('dnscrypt.toml', 15302), ('dnscrypt_socks.toml', 15303)]:
        values = tomllib.loads(custom[name].decode('utf-8'))
        assert values['listen_addresses'] == [f'127.0.0.1:{port}']
        assert values['bootstrap_resolvers'] == ['127.0.0.1:15301', '192.0.2.53:53']
    plugins = yaml.safe_load(custom['mosdns.yaml'])['plugins']
    assert [entry['args']['listen'] for entry in plugins[-2:]] == ['127.0.0.1:15453'] * 2
    assert {item['addr'] for plugin in plugins[:-2] for item in plugin['args']['upstreams']} == {
        f'udp://127.0.0.1:{port}' for port in range(15301, 15305)}
    assert all(not re.search(rb'(?<!\d)530[1-4](?!\d)', value) for value in custom.values())
    render('overlapping-default-range', 5300)  # Includes a DNSCrypt listener on 5301.

    custom_forward = '  - tag: force_forward\n    upstreams:\n      - addr: "udp://127.0.0.1:5301"\n'
    assert component.remap_mosdns_upstreams(custom_forward, 15301) == custom_forward


def test_native_pure_recursive_keeps_public_port_with_custom_internal_base(native_component, monkeypatch, tmp_path):
    component = native_component
    shared_prepare = component.shared.prepare_unbound
    monkeypatch.setattr(component.shared, 'prepare_unbound', lambda role: shared_prepare(role, directory=tmp_path))
    monkeypatch.setattr(component, 'Path', lambda name: tmp_path / Path(name).name)
    monkeypatch.setenv('CNAUTO', 'no')
    monkeypatch.setenv('DNS_BIND_ADDRESS', '192.0.2.4')
    monkeypatch.setenv('INTERNAL_PORT_BASE', '15301')
    path = tmp_path / 'unbound_raw.conf'
    path.write_text('server:\n    interface: 0.0.0.0\n    port: 15453\n')
    component.prepare_unbound('raw')
    assert 'port: 15453' in path.read_text()
    for base in ('1024', '5301', '65500'):
        config = {'INTERNAL_PORT_BASE': base}
        assert component.internal_port_base(config) == install.internal_port_base(config)
    with pytest.raises(ValueError, match='INTERNAL_PORT_BASE'):
        component.internal_port_base({'INTERNAL_PORT_BASE': '65501'})


@pytest.mark.parametrize('address,expected', [('0.0.0.0', '0.0.0.0:15453'),
                                            ('::', '[::]:15453'),
                                            ('2001:db8::1', '[2001:db8::1]:15453')])
def test_native_mosdns_listeners_are_valid_yaml_for_ipv4_and_ipv6(native_component, monkeypatch, tmp_path, address, expected):
    import yaml
    path = tmp_path / 'mosdns.yaml'
    path.write_text('udp:\n  listen: :53\ntcp:\n  listen: :53\n')
    monkeypatch.setattr(native_component, 'Path', lambda name: path)
    monkeypatch.setenv('DNS_BIND_ADDRESS', address)
    monkeypatch.setenv('SUITE_DNS_PORT', '15453')
    native_component.render_mosdns()
    assert [entry['listen'] for entry in yaml.safe_load(path.read_text()).values()] == [expected, expected]


def test_native_unbound_runtime_includes_remain_valid_after_saved_file_changes(native_component, tmp_path):
    source, target = tmp_path / 'saved.conf', tmp_path / 'running.conf'
    source.write_text('server:\n    verbosity: 1\n')
    template = 'include-toplevel: "/data/unbound_custom.conf"\n'
    running = native_component.freeze_unbound_custom(template, source, target)
    source.write_text('server:\n    invalid-option: yes\n')
    assert '/data/unbound_custom.conf' not in running
    assert str(target) in running
    assert target.read_text() == 'server:\n    verbosity: 1\n'
    native_component.freeze_unbound_custom(template, source, target)
    assert 'invalid-option' in target.read_text()


def test_retired_environment_keys_are_ignored_on_upgrade(tmp_path):
    path = tmp_path / 'service.env'
    path.write_text('WEB_UI_TOKEN="retired"\nSUITE_READ_TOKEN="retired"\nWEB_HOST_PORT="8199"\n')
    current = {**install.DEFAULTS, **install.read_env(path)}
    install.validate_config(current)
    assert current['WEB_HOST_PORT'] == '8199'
    assert install.RETIRED_KEYS.isdisjoint(current)
    install.write_env(path, dict(current, WEB_UI_TOKEN='old', SUITE_READ_TOKEN='old'))
    assert 'TOKEN' not in path.read_text()
    assert install.read_env(path) == current


@pytest.mark.parametrize('family,version,abi', [
    ('debian', '12', '311'), ('debian', '13', '313'),
    ('ubuntu', '22.04', '310'), ('ubuntu', '24.04', '312'), ('ubuntu', '26.04', '314'),
])
def test_native_lts_matches_build_matrix(family, version, abi):
    matrix = runpy.run_path(str(ROOT / 'scripts/build-native-package.py'))['platform_matrix']()
    for arch in ('amd64', 'x86_64'):
        release = f'ID={family}\nVERSION_ID="{version}"\nID_LIKE=debian\n'
        assert install.native_platform(release, arch) == abi == matrix[family][version]


@pytest.mark.parametrize('release,arch', [
    ('ID=debian\nVERSION_ID=11', 'amd64'), ('ID=ubuntu\nVERSION_ID=25.10', 'x86_64'),
    ('ID=ubuntu\nVERSION_ID=20.04', 'amd64'), ('ID=ubuntu\nVERSION_ID=24.04', 'aarch64'),
    ('ID=mint\nID_LIKE=ubuntu\nVERSION_ID=22.04', 'x86_64'), ('ID=ubuntu', 'amd64'),
])
def test_native_platform_rejects_unsupported_hosts(release, arch):
    with pytest.raises(ValueError):
        install.native_platform(release, arch)


@pytest.mark.parametrize('missing', ['apt-get', 'dpkg-query'])
def test_dependencies_require_package_tools_before_apt(monkeypatch, missing):
    monkeypatch.setattr(install.platform, 'machine', lambda: 'x86_64')
    monkeypatch.setattr(install, 'sys', SimpleNamespace(version_info=SimpleNamespace(major=3, minor=12)))
    monkeypatch.setattr(install, 'Path', lambda _: SimpleNamespace(read_text=lambda: 'ID=ubuntu\nVERSION_ID=24.04'))
    monkeypatch.setattr(install.shutil, 'which', lambda tool: None if tool == missing else tool)
    monkeypatch.setattr(install, 'command', lambda *a, **kw: pytest.fail('unexpected package action'))
    with pytest.raises(ValueError, match=missing):
        install.dependencies()


@pytest.mark.parametrize('process,port,recognised', [
    ('systemd-resolve', 53, True), ('systemd-resolved', 53, True),
    ('dnsmasq', 53, False), ('systemd-resolved', 5353, False),
])
def test_resolved_port_advice_is_read_only(monkeypatch, process, port, recognised):
    calls = []

    def probe(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=0, stdout=f'udp UNCONN 0 0 127.0.0.53:53 0.0.0.0:* users:(("{process}",pid=1,fd=7))')

    def bind(_self, pair):
        if pair[1] == port:
            raise OSError(errno.EADDRINUSE, 'busy')

    monkeypatch.setattr(install.socket.socket, 'bind', bind)
    monkeypatch.setattr(install, 'command', probe)
    monkeypatch.setattr(install, 'Path', lambda *args: pytest.fail('host files must not be modified'))
    with pytest.raises(ValueError, match='Port unavailable') as error:
        install.preflight_ports(dict(install.DEFAULTS, SUITE_DNS_PORT=str(port)))
    assert calls == ([['ss', '-H', '-lntup', 'sport = :53']] if port == 53 else [])
    for word in ('systemd-resolved', 'DNSStubListener=no', 'DNS_BIND_ADDRESS', 'SUITE_DNS_PORT'):
        assert (word in str(error.value)) == recognised


@pytest.mark.parametrize('active,stub,expected', [(True, True, True), (False, True, False), (True, False, False)])
def test_resolved_before_iproute2_installation(monkeypatch, active, stub, expected):
    def read_only(args, **kwargs):
        if args[0] == 'ss':
            raise FileNotFoundError
        assert args == ['systemctl', 'is-active', '--quiet', 'systemd-resolved.service']
        return SimpleNamespace(returncode=0 if active else 3)

    def read_table(root, protocol):
        assert root == '/proc/net' and protocol in ('udp', 'tcp')
        address = '3500007F' if stub else '0100007F'
        return SimpleNamespace(read_text=lambda: f'1: {address}:0035 00000000:0000 07')

    monkeypatch.setattr(install, 'command', read_only)
    monkeypatch.setattr(install, 'Path', read_table)
    assert install.resolved_conflict() is expected


def test_native_wheel_lock_has_complete_hash_sets():
    lock = (ROOT / 'packaging/native/requirements.lock.txt').read_text().replace(chr(92) + '\n', '')
    hashes = {}
    for line in lock.splitlines():
        if not line or line.startswith('#'):
            continue
        pin, *options = line.split()
        assert '==' in pin and options
        assert all(re.fullmatch(r'--hash=sha256:[0-9a-f]{64}', value) for value in options)
        hashes[pin.split('==')[0]] = set(options)
    assert len(hashes) == 12
    for name in ('PyYAML', 'MarkupSafe', 'tomli'):
        assert len(hashes[name]) == 5

@pytest.mark.parametrize("address", ["127.0.0.1", "0.0.0.0", "::", "2001:db8::1",
                                      os.environ.get("LOVESTDNS_TEST_FORWARD_ADDRESS", "192.168.1.8")])
def test_forward_bind_preserves_local_mosdns(native_component, monkeypatch, tmp_path, address):
    component = native_component
    shared = component.shared.prepare_unbound
    monkeypatch.setattr(component.shared, "prepare_unbound", lambda role: shared(role, directory=tmp_path))
    monkeypatch.setattr(component, "Path", lambda name: tmp_path / Path(name).name)
    monkeypatch.setenv("FORWARD_BIND_ADDRESS", address)
    path = tmp_path / "unbound_forward.conf"
    path.write_text("server:\n    interface: 0.0.0.0\n    port: 5304\n")
    component.prepare_unbound("forward")
    interfaces = [line.strip() for line in path.read_text().splitlines() if line.strip().startswith("interface:")]
    expected = [] if address in {"127.0.0.1", "0.0.0.0"} else ["interface: 127.0.0.1"]
    assert interfaces == [*expected, f"interface: {address}"]


@pytest.fixture
def template_host(tmp_path, monkeypatch):
    p = {**install.paths('lab'), 'home': tmp_path, 'storage': tmp_path, 'config': tmp_path / 'lab.env'}
    data = tmp_path / 'data'
    data.mkdir()
    core = tmp_path / 'current/core'
    core.mkdir(parents=True)
    app = tmp_path / 'current/app/runtime'
    app.mkdir(parents=True)
    for name in ('template_diagnostics.py', 'custom_env.py', 'resources.py'):
        shutil.copyfile(ROOT / 'integrated/runtime' / name, app / name)
    for name in ('redis.conf', 'unbound.conf', 'mosdns.yaml', 'dnscrypt.toml'):
        shutil.copyfile(ROOT / 'packaging/templates' / name, core / name)
    p['config'].write_text('CACHE_BUDGET_MB=4096\n')
    calls = []
    monkeypatch.setattr(install, 'command', lambda args, **kw: calls.append(args) or SimpleNamespace(stdout='0'))
    monkeypatch.setattr(install, 'healthy', lambda p: {'core_healthy': True})
    monkeypatch.setattr(install, 'paths', lambda _: p)
    monkeypatch.setattr(install, 'install_lock', lambda _: nullcontext())
    monkeypatch.setattr(os, 'geteuid', lambda: 0, raising=False)
    load = install.instance_module
    sample = {'redis': {'available': True, 'info': {'used_memory': 10}}}

    def module(p, relative):
        if relative == 'backend/runtime_client.py':
            return SimpleNamespace(snapshot=lambda: sample)
        mod = load(p, relative)
        if relative == 'runtime/resources.py':
            mod.memory_budget = lambda **kw: 8192
        return mod

    monkeypatch.setattr(install, 'instance_module', module)
    return p, data, core, calls, sample


def test_template_cli_status_diff_and_protected_reset(template_host, monkeypatch, capsys):
    p, data, core, calls, sample = template_host
    path = data / 'redis.conf'
    raw = b'# old\n\n' + (core / path.name).read_bytes().replace(b'{MEM4}', b'1572864000')
    path.write_bytes(raw)
    monkeypatch.setattr(sys, 'argv', ['ctl', 'templates'])
    install.main()
    items = json.loads(capsys.readouterr().out)['templates']
    assert [item['mode'] for item in items] == ['compatibility', 'missing', 'missing', 'missing']
    assert items[0]['target_mem4'] == '900mb'
    assert items[0]['redis_memory'] == dict(current_maxmemory_bytes=1572864000, target_maxmemory_bytes=900*1024**2,
        used_memory_bytes=10, cache_budget_mb=4096, redis_maxmemory_mb=None, memory_risk=True,
        recommended_budget_mb=6144, recommended_redis_maxmemory_mb=1500)
    diff = install.templates(p, 'diff', path.name)
    assert '- maxmemory {MEM4}' in diff and '+ maxmemory 1572864000' in diff and 'old' not in diff
    with pytest.raises(ValueError, match='CACHE_BUDGET_MB.*6144'):
        install.templates(p, 'reset', path.name)
    assert path.read_bytes() == raw and not (p['storage'] / 'backups').exists()
    monkeypatch.setattr(sys, 'argv', ['ctl', 'templates', 'reset', path.name, '--force'])
    install.main()
    result = json.loads(capsys.readouterr().out)
    backup = Path(result['backup'])
    assert backup.parent == p['storage'] / 'backups/legacy-templates'
    assert backup.read_bytes() == raw and not path.exists()
    if os.name == 'posix':
        assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    assert result['health']['core_healthy'] and calls[-1] == ['systemctl', 'restart', 'lovestdns-lab.service']
    assert not install.templates(p, 'reset', path.name)['changed']


def test_template_reset_headroom_and_no_restart(template_host):
    p, data, core, calls, sample = template_host
    path = data / 'redis.conf'
    path.write_text('maxmemory 900mb\n')
    sample['redis']['info']['used_memory'] = 800 * 1024**2
    with pytest.raises(ValueError, match='115%'):
        install.templates(p, 'reset', path.name)
    p['config'].write_text('CACHE_BUDGET_MB=6144\n')
    assert not install.templates(p)['templates'][0]['redis_memory']['memory_risk']
    assert install.templates(p, 'reset', path.name, no_restart=True)['health'] is None
    assert not any('restart' in call for call in calls)
    path = data / 'unbound.conf'
    path.write_bytes((core / path.name).read_bytes())
    assert not install.templates(p, 'reset', path.name)['changed']
    path.write_bytes(path.read_bytes() + b'\n# custom\n')
    assert install.templates(p)['templates'][1]['semantic_diff'] == []
    assert install.templates(p, 'reset', path.name)['changed']
    with pytest.raises(ValueError):
        install.templates(p, 'reset', '../other', force=True)


def test_template_reset_rejects_links(template_host, monkeypatch):
    p, data, core, _, _ = template_host
    path = data / 'redis.conf'
    try:
        path.symlink_to(core / path.name)
    except OSError:
        if os.name != 'nt':
            raise
        path.write_text('maxmemory 1mb')
        monkeypatch.setattr(Path, 'is_symlink', lambda candidate: candidate == path)
    with pytest.raises(ValueError, match='symbolic'):
        install.templates(p, 'reset', path.name, force=True)
    assert path.is_symlink()


def test_template_budget_thresholds_and_overrides(template_host):
    p, data, _, _, sample = template_host
    api = install.instance_module(p, 'runtime/template_diagnostics.py')
    sample['redis']['info']['used_memory'] = 80 * api.MIB
    for budget, expected in [(4000, 750), (4001, 900), (6000, 900), (6001, 1500)]:
        report = api.redis_memory(b'maxmemory 1500MB', sample, {'CACHE_BUDGET_MB': str(budget)}, 8192)
        assert report['target_maxmemory_bytes'] == expected * api.MIB
        assert report['memory_risk'] is (budget <= 6000)
    sample['redis']['info']['used_memory'] = 900 * api.MIB * 100 // 115
    assert not api.redis_memory(b'maxmemory {MEM4}', sample, {}, 8192)['memory_risk']
    sample['redis']['info']['used_memory'] += 1
    assert api.redis_memory(b'maxmemory {MEM4}', sample, {}, 8192)['memory_risk']
    report = api.redis_memory(b'maxmemory 1500mb', {}, {'CACHE_BUDGET_MB': '6144'}, 4050)
    assert report['memory_risk'] and report['used_memory_bytes'] is None and report['recommended_budget_mb'] is None
    # A budget-only change cannot bypass a cgroup ceiling or a smaller explicit Redis limit.
    for env, available in [({}, 4050), ({'REDIS_MAXMEMORY_MB': '1000'}, 8192)]:
        report = api.redis_memory(b'maxmemory 1500mb', {}, env, available)
        assert report['memory_risk'] and report['recommended_budget_mb'] is None
    env = {'CACHE_BUDGET_MB': '1024', 'REDIS_MAXMEMORY_MB': '1500'}
    report = api.redis_memory(b'maxmemory 1500mb', {}, env, 8192)
    assert report['memory_risk'] and report['recommended_budget_mb'] == 1500
    (data / 'custom_env.ini').write_text('SAFEMODE="yes"\n')
    (data / 'redis.conf').write_text('maxmemory 900mb\n')
    assert install.templates(p)['templates'][0]['target_mem4'] == '16mb'


def test_template_reset_preserves_concurrent_edit(template_host, monkeypatch):
    p, data, _, calls, _ = template_host
    source = data / 'dnscrypt.toml'
    source.write_bytes(b'# original\r\nforce_tcp = true\r\n')
    atomic = install.atomic

    def publish(*args):
        atomic(*args)
        source.write_bytes(b'# newer edit')

    monkeypatch.setattr(install, 'atomic', publish)
    with pytest.raises(ValueError, match='changed during backup'):
        install.templates(p, 'reset', source.name)
    assert source.read_bytes() == b'# newer edit'
    backup, = (p['storage'] / 'backups/legacy-templates').glob('*.bak')
    assert backup.read_bytes() == b'# original\r\nforce_tcp = true\r\n'
    assert not calls


def test_template_reset_retains_backup_when_health_fails(template_host, monkeypatch):
    p, data, _, _, _ = template_host
    (data / 'mosdns.yaml').write_bytes(b'# old\n')

    def unhealthy(_):
        raise RuntimeError('internal details')

    monkeypatch.setattr(install, 'healthy', unhealthy)
    with pytest.raises(RuntimeError) as exc:
        install.templates(p, 'reset', 'mosdns.yaml')
    result = json.loads(str(exc.value))
    assert not result['health']['core_healthy']
    assert Path(result['backup']).read_bytes() == b'# old\n'


def test_redis_maxmemory_override_allows_safe_reset(template_host):
    p, data, core, calls, sample = template_host
    api = install.instance_module(p, 'runtime/template_diagnostics.py')
    custom = install.instance_module(p, 'runtime/custom_env.py')
    with pytest.raises(ValueError, match='Reserved'):
        custom.validate_overrides({'REDIS_MAXMEMORY_MB': '1500'})
    cfg = {**install.DEFAULTS, 'MEMORY_MAX_MB': '6144', 'REDIS_MAXMEMORY_MB': '3073'}
    with pytest.raises(ValueError, match='REDIS_MAXMEMORY_MB'):
        install.validate_config(cfg)
    cfg['REDIS_MAXMEMORY_MB'] = '1500'
    install.validate_config(cfg)

    sample['redis']['info']['used_memory'] = 862 * api.MIB
    raw = (core / 'redis.conf').read_bytes().replace(b'{MEM4}', b'1572864000')
    (data / 'redis.conf').write_bytes(raw)
    p['config'].write_text('MEMORY_MAX_MB="6144"\nCACHE_BUDGET_MB="4096"\n')
    blocked = install.templates(p)['templates'][0]
    assert blocked['redis_memory']['memory_risk'] is True
    assert blocked['redis_memory']['recommended_redis_maxmemory_mb'] == 1500
    with pytest.raises(ValueError, match='REDIS_MAXMEMORY_MB="1500"'):
        install.templates(p, 'reset', 'redis.conf')

    p['config'].write_text('MEMORY_MAX_MB="6144"\nCACHE_BUDGET_MB="4096"\nREDIS_MAXMEMORY_MB="1500"\n')
    ready = install.templates(p)['templates'][0]
    assert ready['target_mem4'] == '1500mb'
    assert ready['redis_memory']['memory_risk'] is False
    assert ready['redis_memory']['recommended_budget_mb'] is None
    assert ready['redis_memory']['redis_maxmemory_mb'] == 1500
    result = install.templates(p, 'reset', 'redis.conf')
    assert result['changed'] and result['restarted'] and not (data / 'redis.conf').exists()
    assert calls[-1] == ['systemctl', 'restart', 'lovestdns-lab.service']
