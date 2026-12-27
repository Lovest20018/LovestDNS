"""Exercise two verified packages in a disposable, offline Debian systemd guest."""
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
INSTANCE = 'lifecycle'
HOME = Path('/opt/lovestdns-lifecycle')
DATA = Path('/var/lib/lovestdns-lifecycle/data')
CTL = '/usr/local/sbin/lovestdns-lifecyclectl'
ASSET = 'lovestdns-native-debian-amd64.tar.gz'
CANDIDATE = '1.1.0-rc.1'


def run(*args):
    subprocess.run(args, check=True, timeout=360)


def install(group, *extra):
    archive = ROOT / group / ASSET
    expected = archive.with_name(ASSET + '.sha256').read_text().split()[0]
    if hashlib.sha256(archive.read_bytes()).hexdigest() != expected:
        raise ValueError('Unexpected test artifact digest')
    run(sys.executable, ROOT / 'install.py', '--instance', INSTANCE, '--package', archive, '--sha256', expected, *extra)


def check(version, content):
    health = json.loads(subprocess.check_output([CTL, 'health'], timeout=30))
    if health.get('core_healthy') is not True or health.get('dns_responded') is not True:
        raise ValueError('Native core or DNS response check failed')
    settings = Path('/etc/lovestdns-lifecycle/lovestdns-lifecycle.env')
    expected = {'WEB_HOST_PORT': '18123', 'SUITE_DNS_PORT': '15353', 'UPDATE': 'no',
                'DNS_BIND_ADDRESS': '127.0.0.1', 'WEB_BIND_ADDRESS': '127.0.0.1'}
    values = dict(line.split('=', 1) for line in settings.read_text().splitlines() if '=' in line)
    if any(shlex.split(values.get(key, '')) != [value] for key, value in expected.items()):
        raise ValueError('Instance settings changed during lifecycle test')
    current = json.loads((HOME / 'current/manifest.json').read_text())['version']
    if current != version or (DATA / '.lovestdns-test-instance').read_text() != content:
        raise ValueError('Unexpected active version or data generation')
    if (HOME / 'transaction.json').exists():
        raise ValueError('Native transaction did not finish')
    print(f'Passed health and data checks for {current} (data: {content})', flush=True)


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in ('fresh', 'upgrade'):
        raise SystemExit('Expected fresh or upgrade')
    if (ROOT != Path('/test') or os.geteuid() != 0 or HOME.exists() or DATA.parent.exists()
            or Path(CTL).exists() or Path('/etc/lovestdns-lifecycle').exists()
            or Path('/run/systemd/container').read_text().strip() != 'systemd-nspawn'):
        raise SystemExit('Run only inside the empty native lifecycle test guest')
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as work:
        config = Path(work) / 'test.env'
        config.write_text('WEB_BIND_ADDRESS="127.0.0.1"\nWEB_HOST_PORT="18123"\n'
                          'DNS_BIND_ADDRESS="127.0.0.1"\nSUITE_DNS_PORT="15353"\n'
                          'UPDATE="no"\nCNAUTO="yes"\nIPV6="no"\n')
        seed = Path(work) / 'data'
        seed.mkdir()
        marker = '.lovestdns-test-instance'
        (seed / marker).write_text('previous')
        if sys.argv[1] == 'fresh':
            install('candidate', '--config', config)
            (DATA / marker).write_text('fresh')
            check(CANDIDATE, 'fresh')
            run(CTL, 'restart')
            check(CANDIDATE, 'fresh')
            return
        baseline = (ROOT / 'previous/version').read_text(encoding='ascii')
        install('previous', '--config', config, '--import-data', seed)
        check(baseline, 'previous')
        install('candidate')
        check(CANDIDATE, 'previous')
        (DATA / marker).write_text('candidate')
        run(CTL, 'restart')
        check(CANDIDATE, 'candidate')
        run(CTL, 'rollback')
        check(baseline, 'previous')


if __name__ == '__main__':
    main()
