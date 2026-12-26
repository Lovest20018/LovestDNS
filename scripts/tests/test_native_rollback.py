"""Failed upgrades and manual restores must leave the current instance usable."""
from contextlib import nullcontext
import hashlib
import importlib.util
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def installer():
    spec = importlib.util.spec_from_file_location('native_installer', Path(__file__).resolve().parents[2] / 'packaging/native/install.py')
    installer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(installer)
    return installer


@pytest.mark.parametrize('failure', ['copy', 'second_switch', 'health'])
def test_manual_restore_recovers_current_instance(installer, tmp_path, monkeypatch, failure):
    p = {key: tmp_path / key for key in ('storage', 'home', 'unit', 'config', 'ctl')}
    p['name'] = 'synthetic'
    current = p['home'] / 'current'
    releases = p['home'] / 'releases'
    prior, target = releases / 'new', releases / 'old'
    for release in (prior, target):
        release.mkdir(parents=True)
    try:
        current.symlink_to(prior, target_is_directory=True)
    except OSError:
        pytest.skip('release symlinks unavailable')
    backup = p['storage'] / 'backups' / 'good'
    backup.mkdir(parents=True)
    (backup / 'release.json').write_text(json.dumps({'release': str(target)}))
    for name in ('data', 'state'):
        for directory, value in ((p['storage'], 'current'), (backup, 'backup')):
            (directory / name).mkdir()
            (directory / name / 'sample').write_text(value)
    for key, name in (('unit', 'service.unit'), ('config', 'service.env')):
        p[key].write_text('current')
        (backup / name).write_text('backup')

    commands = []
    monkeypatch.setattr(installer, 'command', lambda cmd, **kw: commands.append(cmd))
    monkeypatch.setattr(installer, 'is_active', lambda _: True)
    monkeypatch.setattr(installer, 'configure_online_updater', lambda *args: None)
    def healthy(_):
        if current.resolve() == target:
            raise RuntimeError('injected health failure')
        assert (p['storage'] / 'data/sample').read_text() == 'current'
    monkeypatch.setattr(installer, 'healthy', healthy)
    if failure == 'copy':
        def copy(*args, **kwargs):
            raise OSError('injected copy failure')
        monkeypatch.setattr(installer.shutil, 'copytree', copy)
    elif failure == 'second_switch':
        rename = Path.rename
        def fail_second(path, destination):
            if path.name == 'state' and path.parent.name.startswith('.rollback-'):
                raise OSError('injected switch failure')
            return rename(path, destination)
        monkeypatch.setattr(Path, 'rename', fail_second)

    with pytest.raises((OSError, RuntimeError), match='injected'):
        installer.restore(p, backup, manual=True)
    assert current.resolve() == prior
    assert all(p[key].read_text() == 'current' for key in ('unit', 'config'))
    assert all((p['storage'] / name / 'sample').read_text() == 'current' for name in ('data', 'state'))
    if failure == 'copy':
        assert not any(cmd[:2] in (['systemctl', 'stop'], ['systemctl', 'start']) for cmd in commands)
    else:
        assert commands[-1] == ['systemctl', 'start', 'synthetic.service']


@pytest.fixture
def instance(installer, tmp_path, monkeypatch):
    p = {key: tmp_path / key for key in ('storage', 'home', 'unit', 'config', 'ctl', 'run')}
    p['name'] = 'lovestdns-fixture'
    prior = p['home'] / 'releases/prior'
    prior.mkdir(parents=True)
    (prior / 'manifest.json').write_text(json.dumps({'version': 'prior'}))
    current = p['home'] / 'current'
    if os.name == 'nt':
        # Preserve the rename/state recovery tests on hosts without symlink privileges.
        resolve = Path.resolve

        def resolve_current(path, *args, **kwargs):
            if path == current and current.is_file():
                path = Path(current.read_text())
            return resolve(path, *args, **kwargs)

        monkeypatch.setattr(Path, 'resolve', resolve_current)
        monkeypatch.setattr(installer, 'switch', lambda link, target: link.write_text(str(target)))
    installer.switch(current, prior)
    older = prior.with_name('older')
    older.mkdir()
    backup = p['storage'] / 'backups/20261127-120000'
    backup.mkdir(parents=True)
    (backup / 'release.json').write_text(json.dumps({'release': str(older)}))
    for name in ('data', 'state'):
        for directory, contents in ((p['storage'], 'current'), (backup, 'older')):
            (directory / name).mkdir()
            (directory / name / 'sample').write_text(contents)
    installer.write_env(p['config'], {**installer.DEFAULTS, 'SUITE_INSTANCE_NAME': 'current-instance'})
    installer.write_env(backup / 'service.env', {**installer.DEFAULTS, 'SUITE_INSTANCE_NAME': 'older-instance'})
    p['unit'].write_text('current unit')
    (backup / 'service.unit').write_text('older unit')
    (p['home'] / 'rollback.json').write_text(json.dumps({'backup': str(backup)}))
    commands = []
    for name, substitute in {
        'paths': lambda _: p, 'dependencies': lambda: None, 'install_lock': lambda _: nullcontext(),
        'is_active': lambda _: True, 'command': lambda argv, **_: commands.append(argv),
        'healthy': lambda _: {'dns_responded': True}, 'configure_online_updater': lambda *_: None,
    }.items():
        monkeypatch.setattr(installer, name, substitute)
    return p, current, prior, backup, commands


class PowerLoss(BaseException):
    pass


@pytest.mark.parametrize('boundary', ['data_parked', 'state_published', 'before_health', 'committed'])
def test_reboot_recovers_manual_restore_at_each_durable_boundary(installer, instance, monkeypatch, boundary):
    p, current, prior, backup, commands = instance
    journal = p['home'] / 'transaction.json'
    real_rename = installer.durable_rename

    def rename(source, target):
        real_rename(source, target)
        if boundary == 'data_parked' and source == p['storage'] / 'data':
            assert json.loads(journal.read_text())['swaps']['data'] == 'displacing'
            raise PowerLoss()
        if boundary == 'state_published' and target == p['storage'] / 'state':
            assert json.loads(journal.read_text())['swaps']['state'] == 'replacing'
            raise PowerLoss()

    with monkeypatch.context() as fault:
        fault.setattr(installer, 'recover_after_failure', lambda _: None)  # Power loss bypasses exception handling.
        fault.setattr(installer, 'durable_rename', rename)
        if boundary == 'before_health':
            def interrupted(_):
                raise PowerLoss()
            fault.setattr(installer, 'healthy', interrupted)
        elif boundary == 'committed':
            def interrupted(*_):
                raise PowerLoss()
            fault.setattr(installer, 'complete_transaction', interrupted)
        with pytest.raises(PowerLoss):
            installer.restore(p, backup, manual=True)
    pending = json.loads(journal.read_text())
    assert pending['action'] == 'restore' and Path(pending['backup']) == backup
    assert Path(pending['previous_release']) == prior
    assert json.loads((p['home'] / 'rollback.json').read_text())['backup'] == str(backup)

    commands.clear()
    assert installer.recover_transaction(p, boot=True)
    assert not journal.exists() and not Path(pending['stage']).exists()
    assert not installer.recover_transaction(p, boot=True)
    assert not any(command[:2] in (['systemctl', 'start'], ['systemctl', 'stop']) for command in commands)
    committed = boundary == 'committed'
    expected = 'older' if committed else 'current'
    assert current.resolve() == (prior.with_name('older') if committed else prior)
    assert installer.read_env(p['config'])['SUITE_INSTANCE_NAME'] == f'{expected}-instance'
    assert p['unit'].read_text() == f'{expected} unit'
    assert all((p['storage'] / name / 'sample').read_text() == expected for name in ('data', 'state'))
    displaced = Path(pending['displaced'])
    assert displaced.exists() == committed
    if committed:
        assert json.loads((displaced / 'release.json').read_text())['release'] == str(prior)
        assert (displaced / 'state/sample').read_text() == 'current'
    assert json.loads((p['home'] / 'rollback.json').read_text())['backup'] == str(displaced if committed else backup)


@pytest.fixture
def upgrade_package(tmp_path):
    package = tmp_path / 'package'
    package.mkdir()
    (package / 'payload').write_bytes(b'new package')
    (package / 'manifest.json').write_text(json.dumps({
        'product': 'LovestDNS', 'deployment': 'native', 'architecture': 'amd64', 'version': 'next',
        'files': {'payload': hashlib.sha256(b'new package').hexdigest()},
    }))
    return package


@pytest.mark.parametrize('boundary', ['write_env', 'switch', 'healthy', 'rollback_pointer'])
def test_reboot_recovers_upgrade_without_leaking_backup_or_receipt(installer, instance, monkeypatch, tmp_path,
                                                                  boundary, upgrade_package):
    p, current, prior, previous_backup, _ = instance
    config = tmp_path / 'next.env'
    installer.write_env(config, {'SUITE_INSTANCE_NAME': 'next-instance'})
    journal = p['home'] / 'transaction.json'
    point = p['home'] / 'rollback.json'
    release = prior.with_name('next')
    target = {'rollback_pointer': 'atomic'}.get(boundary, boundary)
    original = getattr(installer, target)

    def interrupt(*args, **kwargs):
        nonlocal interrupted
        value = original(*args, **kwargs)
        if boundary in {'switch', 'write_env', 'healthy'} or args[0] == point:
            interrupted = json.loads(journal.read_text())
            if boundary != 'write_env':
                (p['storage'] / 'data/sample').write_text('new runtime data')
            raise PowerLoss()
        return value

    interrupted = None
    with monkeypatch.context() as fault:
        fault.setattr(installer, 'recover_after_failure', lambda _: None)
        fault.setattr(installer, target, interrupt)
        with pytest.raises(PowerLoss):
            installer.install(SimpleNamespace(instance='fixture', config=config, import_data=None), upgrade_package)
    assert interrupted['action'] == 'upgrade' and Path(interrupted['target_release']) == release
    assert Path(interrupted['previous_release']) == prior and interrupted['backup'] == interrupted['displaced']
    assert installer.recover_transaction(p, boot=True)
    committed = boundary == 'rollback_pointer'
    assert current.resolve() == (release if committed else prior)
    assert installer.read_env(p['config'])['SUITE_INSTANCE_NAME'] == ('next-instance' if committed else 'current-instance')
    assert (p['storage'] / 'data/sample').read_text() == ('new runtime data' if committed else 'current')
    assert (p['storage'] / 'state/sample').read_text() == 'current'
    assert release.exists() == committed
    assert (p['home'] / 'receipts/next.json').exists() == committed
    assert not journal.exists()
    assert not Path(interrupted['stage']).exists()
    assert Path(interrupted['displaced']).exists() == committed
    assert Path(json.loads(point.read_text())['backup']) == (Path(interrupted['backup']) if committed else previous_backup)


@pytest.mark.parametrize('after_stop', [False, True], ids=['preflight', 'after-stop'])
def test_upgrade_low_space_preserves_active_instance(installer, instance, upgrade_package, monkeypatch, after_stop):
    p, current, prior, backup, commands = instance
    service = p['name'] + '.service'
    stop = ['systemctl', 'stop', service]
    start = ['systemctl', 'start', service]

    def disk_usage(_):
        return SimpleNamespace(free=0 if not after_stop or stop in commands else 2 ** 40)

    def healthy(_):
        assert current.resolve() == prior
        commands.append(['healthy'])
        return {'core_healthy': True, 'dns_responded': True}

    monkeypatch.setattr(installer.shutil, 'disk_usage', disk_usage)
    monkeypatch.setattr(installer, 'healthy', healthy)
    with pytest.raises(ValueError, match='Not enough disk space'):
        installer.install(SimpleNamespace(instance='fixture', config=None, import_data=None), upgrade_package)

    events = [cmd for cmd in commands if cmd in (stop, start, ['healthy'])]
    assert events == ([stop, start, ['healthy']] if after_stop else [])
    assert current.resolve() == prior and not prior.with_name('next').exists()
    assert all((p['storage'] / name / 'sample').read_text() == 'current' for name in ('data', 'state'))
    assert installer.read_env(p['config'])['SUITE_INSTANCE_NAME'] == 'current-instance'
    assert json.loads((p['home'] / 'rollback.json').read_text())['backup'] == str(backup)
    assert not (p['home'] / 'receipts/next.json').exists()
    assert not (p['home'] / 'transaction.json').exists()


def test_restore_preflight_refuses_low_space_before_service_changes(installer, instance, monkeypatch):
    p, _, _, backup, commands = instance
    monkeypatch.setattr(installer.shutil, 'disk_usage', lambda _: SimpleNamespace(free=installer.DISK_HEADROOM))
    with pytest.raises(ValueError, match='Not enough disk space'):
        installer.restore(p, backup, manual=True)
    assert not commands and not (p['home'] / 'transaction.json').exists()


def test_active_service_and_prune_preview_leave_pending_recovery_for_the_live_installer(installer, instance):
    p, _, prior, _, commands = instance
    release = prior.with_name('next')
    transaction = installer.begin_transaction(p, 'upgrade', release, prior, True)
    journal = p['home'] / 'transaction.json'
    installer.recover(p, boot=True)
    assert json.loads(journal.read_text()) == transaction and not commands
    with pytest.raises(ValueError, match='transaction recovery is pending'):
        installer.prune(p, dry_run=True)
    assert journal.is_file() and not commands
    installer.recover(p, boot=False)
    assert not journal.exists()
