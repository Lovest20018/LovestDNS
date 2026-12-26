"""Stage a digest-pinned release for compatibility or upgrade tests."""
import argparse
import json
from pathlib import Path
import runpy
import subprocess
import sys
import tarfile

ROOT = Path(__file__).resolve().parents[1]
LOCK = json.loads((ROOT / 'scripts/baselines.json').read_text())
ASSET = 'lovestdns-native-debian-amd64.tar.gz'


def validate_pair(baseline, candidate, *, components_only=False):
    if components_only and baseline == candidate == LOCK["online"]:
        return
    # Exercise the exact ordering used by the online updater.
    sys.path.insert(0, str(ROOT / 'integrated'))
    try:
        from runtime.software_update import release_relation
    finally:
        sys.path.pop(0)
    if release_relation(baseline, candidate) != 'newer':
        raise ValueError(f'Expected a strict upgrade: {baseline} -> {candidate}')


def prepare(output, version, archive=None, *, components_only=False):
    checker = runpy.run_path(str(ROOT / 'scripts/check-version-consistency.py'))
    candidate = checker['constant']((ROOT / 'integrated/backend/server.py').read_text(encoding='utf8'), 'VERSION')
    validate_pair(version, candidate, components_only=components_only)
    digest = LOCK['sha256'][version]
    args = [sys.executable, str(ROOT / 'install.py'), '--download-only', str(output)]
    if archive:
        args.extend(['--package', str(archive), '--sha256', digest])
    elif version == LOCK['online']:
        args.extend(['--version', version])
    else:
        raise ValueError('Historical releases require --archive')
    subprocess.run(args, check=True)
    package = output / ASSET
    with package.open('rb') as stream:
        if runpy.run_path(str(ROOT / 'install.py'))['stream_sha256'](stream) != digest:
            raise ValueError('Release does not match pinned digest')
    with tarfile.open(package) as tar:
        metadata = json.load(tar.extractfile(f'lovestdns-{version}/manifest.json'))
        if metadata['version'] != version:
            raise ValueError('Wrong baseline package version')
    (output / 'version').write_text(version, encoding='ascii')
    print(f'Checked component baseline {version}' if components_only else f'Checked upgrade {version} -> {candidate}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--version', choices=LOCK['sha256'], default=LOCK['online'])
    parser.add_argument('--archive', type=Path, help='Local verified copy for offline or historical testing')
    parser.add_argument('--components-only', action='store_true', help='Allow the current release for component comparison')
    options = parser.parse_args()
    prepare(options.output, options.version, options.archive, components_only=options.components_only)
