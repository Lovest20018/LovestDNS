"""Exercise two verified packages in a disposable, offline Debian systemd guest."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
INSTANCE = 'lifecycle'
HOME = Path('/opt/lovestdns-lifecycle')
DATA = Path('/var/lib/lovestdns-lifecycle/data')
CTL = '/usr/local/sbin/lovestdns-lifecyclectl'
ASSET = 'lovestdns-native-debian-amd64.tar.gz'


def run(*args):
    subprocess.run(args, check=True, timeout=360)


def install(group, *extra):
    archive = ROOT / group / ASSET
    expected = archive.with_name(ASSET + '.sha256').read_text().split()[0]
    if hashlib.sha256(archive.read_bytes()).hexdigest() != expected:
        raise ValueError('Unexpected test artifact digest')
    run(sys.executable, ROOT / 'install.py', '--instance', INSTANCE, '--package', archive, '--sha256', expected, *extra)


def check(version, content):
    run(CTL, 'health')
    current = json.loads((HOME / 'current/manifest.json').read_text())['version']
    if current != version or (DATA / '.lovestdns-test-instance').read_text() != content:
        raise ValueError('Unexpected active version or data generation')
    if (HOME / 'transaction.json').exists():
        raise ValueError('Native transaction did not finish')
    print(f'Passed health and data checks for {current}', flush=True)


def main():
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
        install('previous', '--config', config, '--import-data', seed)
        check('0.2.7', 'previous')
        install('candidate')
        candidate = json.loads((HOME / 'current/manifest.json').read_text())['version']
        if not candidate.startswith('0.2.8-test.'):
            raise ValueError('Expected a lifecycle test build')
        check(candidate, 'previous')
        (DATA / marker).write_text('candidate')
        run(CTL, 'restart')
        check(candidate, 'candidate')
        run(CTL, 'rollback')
        check('0.2.7', 'previous')


if __name__ == '__main__':
    main()
