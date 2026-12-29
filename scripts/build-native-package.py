"""Build an offline Debian/Ubuntu amd64 package; assemble verified native inputs."""
import argparse
import gzip
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
ARCH = runpy.run_path(str(ROOT / 'packaging/components/arch.py'))['descriptor']()


def platform_matrix():
    return runpy.run_path(str(ROOT / 'packaging/native/install.py'))['NATIVE_PYTHON']


def run(args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    value = importlib.util.module_from_spec(spec)
    sys.modules[name] = value
    spec.loader.exec_module(value)
    return value


def verify_frontend(directory, source):
    """Reject development or stale assets before starting an expensive build."""
    directory = Path(directory)
    try:
        manifest = json.loads((directory / 'build-manifest.json').read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        raise ValueError('Frontend build manifest is missing or invalid') from error
    if (manifest.get('schema_version') != 1 or manifest.get('dependency_mode') != 'npm-ci'
            or manifest.get('working_tree_modified') is not False
            or not re.fullmatch(r'[0-9a-f]{40}', str(manifest.get('source_commit', '')))):
        raise ValueError('Frontend must be built with npm ci from a clean committed source')
    if manifest.get('source_snapshot') != source:
        raise ValueError('Frontend source differs from the package source')
    lock = ROOT / 'integrated/frontend/package-lock.json'
    if manifest.get('lock_sha256') != hashlib.sha256(lock.read_bytes()).hexdigest():
        raise ValueError('Frontend dependency lock differs from the package lock')
    artifacts = manifest.get('artifacts')
    files = {p.relative_to(directory).as_posix(): p for p in directory.rglob('*') if p.is_file()}
    if not isinstance(artifacts, dict) or not artifacts or set(files) != set(artifacts) | {'build-manifest.json'}:
        raise ValueError('Frontend artifact list differs from its manifest')
    if any(p.is_symlink() for p in directory.rglob('*')) or any(
            hashlib.sha256(files[name].read_bytes()).hexdigest() != digest for name, digest in artifacts.items()):
        raise ValueError('Frontend artifact checksum differs from its manifest')
    return manifest


def download_wheels(lock, wheels, *, architecture=ARCH):
    abis = {abi for versions in platform_matrix().values() for abi in versions.values()}
    for py in sorted(abis):
        run([sys.executable, '-m', 'pip', 'download', '--only-binary=:all:', '--platform', architecture.manylinux_platform,
             '--python-version', py, '--implementation', 'cp', '--abi', 'cp' + py,
             '--require-hashes', '-r', str(lock), '-d', str(wheels)])


def write_archive(package, output):
    epoch = int(os.environ.get('SOURCE_DATE_EPOCH', '0'))
    if epoch < 0:
        raise ValueError('SOURCE_DATE_EPOCH must be non-negative')

    def metadata(member):
        member.uid = member.gid = 0
        member.uname = member.gname = 'root'
        if os.name == 'nt':
            # NTFS does not preserve executable bits for Linux payloads.
            name = member.name.split('/', 1)[-1]
            executable = (name in {'core/' + item for item in ('redis-server', 'redis-cli', 'unbound',
                          'unbound-checkconf', 'dnscrypt-proxy', 'mosdns')} or
                          (name.startswith('components/') and ('/bin/' in name or '/ld-musl-' in name
                                                               or name.endswith('/dnscrypt-proxy'))))
            member.mode = 0o755 if member.isdir() or executable else 0o644
        # Staged inputs may have inherited permissive Windows archive modes.
        member.mode &= 0o755
        member.mtime = epoch
        return member

    with output.open('wb') as stream, gzip.GzipFile(filename='', fileobj=stream, mode='wb', mtime=0) as compressed:
        with tarfile.open(fileobj=compressed, mode='w') as archive:
            archive.add(package, arcname=package.name, filter=metadata, recursive=False)
            for path in sorted(package.rglob('*'), key=lambda p: p.relative_to(package).as_posix()):
                archive.add(path, arcname=path.relative_to(package.parent).as_posix(), filter=metadata, recursive=False)


def install_inputs(core):
    lock = ROOT / 'packaging/rules-seed.lock.json'
    folder = ROOT / 'packaging/rules-seed'
    records = json.loads(lock.read_bytes())['files']
    required = {'named.cache', 'Country-only-cn-private.mmdb.xz', 'trackerslist.txt.xz', 'global_mark.dat'}
    required.update('dnscrypt-resolvers/' + name + suffix for name in ('public-resolvers', 'relays')
                    for suffix in ('.md', '.md.minisig'))
    if set(records) != required:
        raise ValueError('Incomplete or unexpected rule seed inventory')
    core.mkdir(parents=True)
    for name in sorted(required):
        data = (folder / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != records[name]['sha256']:
            raise ValueError('Rule seed checksum mismatch: ' + name)
        (core / name).parent.mkdir(exist_ok=True)
        (core / name).write_bytes(data)
    for name in ('mosdns.yaml', 'unbound.conf', 'redis.conf', 'dnscrypt.toml', 'custom_env.ini', 'custom_mod.yaml',
                 'unbound_custom.conf', 'force_recurse_list.txt', 'force_forward_list.txt', 'force_dnscrypt_list.txt'):
        (core / name).write_bytes((ROOT / 'packaging/templates' / name).read_bytes().replace(b'\r\n', b'\n'))
    shutil.copyfile(lock, core.parent / lock.name)
    return hashlib.sha256(lock.read_bytes()).hexdigest()


def install_notices(package):
    # Include the same pinned notices in full builds and offline refreshes.
    for name in ('LICENSE', 'packaging/components/THIRD-PARTY.md',
                 'packaging/components/runtime-licenses.json', 'packaging/mosdns-filter.lock.json'):
        shutil.copyfile(ROOT / name, package / Path(name).name)
    records = json.loads((package / 'runtime-licenses.json').read_bytes())
    owners = {}
    target = package / 'runtime-licenses'
    target.mkdir(exist_ok=True)
    for name, entry in records.items():
        source = ROOT / 'packaging/components/notices' / (name + '.txt')
        if hashlib.sha256(source.read_bytes()).hexdigest() != entry['sha256']:
            raise ValueError('Invalid runtime license: ' + name)
        shutil.copyfile(source, target / source.name)
        for library in entry['libraries']:
            if library in owners:
                raise ValueError('Ambiguous runtime license: ' + library)
            owners[library] = name
    inventory = {}
    for folder in [package / 'lib', *(package / 'components').glob('*/lib')]:
        for path in sorted(folder.rglob('*')):
            if not path.is_file():
                continue
            relative = path.relative_to(package).as_posix()
            if path.name not in owners:
                raise ValueError('Unmapped runtime library: ' + relative)
            inventory[relative] = 'runtime-licenses/' + owners[path.name] + '.txt'
    (package / 'runtime-inventory.json').write_text(
        json.dumps(inventory, sort_keys=True, indent=2) + '\n', encoding='utf8', newline='\n')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--frontend-dist', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--version', default=None)
    parser.add_argument('--components-bundle', type=Path, required=True)
    parser.add_argument('--dnscrypt-source-candidate', type=Path, help='Explicit reviewed normal combined candidate; never used by default')
    parser.add_argument('--mosdns-filter', type=Path, required=True, help='Verified Linux MosDNS filter build directory')
    args = parser.parse_args()
    version = args.version or re.search(r'^VERSION = "([^"]+)"', (ROOT / 'integrated/backend/server.py').read_text(), re.M)[1]
    if not re.fullmatch(r'[A-Za-z0-9_.-]+', version):
        raise SystemExit('Invalid version')
    source_provenance = runpy.run_path(str(ROOT / 'scripts/source-provenance.py'))['source_summary']()
    frontend = verify_frontend(args.frontend_dist, source_provenance)
    if frontend['source_commit'] != subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip():
        raise ValueError('Frontend and package must use the same source commit')
    candidate_installer = None
    if args.dnscrypt_source_candidate:
        candidate_installer = load('dnscrypt_candidate', ROOT / 'packaging/components/dnscrypt_candidate.py')
        candidate_installer.verify(args.dnscrypt_source_candidate, architecture=ARCH.name)
    with tempfile.TemporaryDirectory(prefix='lovestdns-build-') as temporary:
        work = Path(temporary)
        package = work / f'lovestdns-{version}'
        core = package / 'core'
        seed_hash = install_inputs(core)
        component_lock = json.loads((ROOT / 'packaging/components.lock.json').read_text())
        components = load('component_bundle', ROOT / 'packaging/components/bundle.py').install(
            args.components_bundle, package, component_lock, architecture=ARCH.name)
        if candidate_installer:
            components = candidate_installer.install(args.dnscrypt_source_candidate, package, components, architecture=ARCH.name)
        installer = load('mosdns_filter', ROOT / 'packaging/components/mosdns_filter.py')
        filter_build = installer.install(args.mosdns_filter, core / 'mosdns', package / 'components/mosdns-filter.json',
                                         architecture=ARCH.name)
        app = package / 'app'
        shutil.copytree(ROOT / 'integrated/runtime', app / 'runtime', ignore=shutil.ignore_patterns('__pycache__'))
        shutil.copytree(ROOT / 'integrated/backend', app / 'backend', ignore=shutil.ignore_patterns('__pycache__'))
        server = app / 'backend/server.py'
        server.write_text(re.sub(r'^VERSION = "[^"]+"', f'VERSION = "{version}"', server.read_text(encoding='utf-8'), count=1, flags=re.M), encoding='utf-8', newline='\n')
        shutil.copytree(ROOT / 'packaging/native/runtime', app / 'native', ignore=shutil.ignore_patterns('__pycache__'))
        shutil.copyfile(ROOT / 'install.py', app / 'native/release_download.py')
        shutil.copytree(args.frontend_dist, package / 'dist')
        shutil.copyfile(ROOT / 'packaging/native/install.py', package / 'install.py')
        shutil.copyfile(ROOT / 'packaging/native/requirements.lock.txt', package / 'requirements.lock.txt')
        (package / 'build-info.json').write_text(json.dumps({'rules_seed_sha256': seed_hash, 'components': components,
            'mosdns_filter': filter_build,
            'application': {'source_commit': frontend['source_commit'], 'source_sha256': source_provenance['sha256'],
                            'method': 'native-source-build'}}, sort_keys=True, indent=2) + '\n', encoding='utf-8', newline='\n')
        shutil.copyfile(ROOT / 'packaging/components.lock.json', package / 'components.lock.json')
        shutil.copyfile(ROOT / 'docs/lovestdns-native-deployment.md', package / 'README.md')
        shutil.copyfile(ROOT / '.env.native.example', package / 'native.env.example')
        install_notices(package)
        shutil.copyfile(args.components_bundle / 'build-info.json', package / 'component-build-info.json')
        (package / 'source-provenance.json').write_text(json.dumps(source_provenance, sort_keys=True, indent=2) + '\n', encoding='utf-8', newline='\n')
        wheels = package / 'wheels'
        wheels.mkdir()
        download_wheels(package / 'requirements.lock.txt', wheels)
        files = {p.relative_to(package).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                 for p in sorted(package.rglob('*')) if p.is_file()}
        matrix = platform_matrix()
        manifest = {'format_version': 1, 'product': 'LovestDNS', 'deployment': 'native', 'version': version,
                    'installation_receipt_v1': True, 'extracted_install_v1': True,
                    'architecture': ARCH.name, 'debian': list(matrix['debian']), 'ubuntu': list(matrix['ubuntu']),
                    'python_abis': matrix, 'rules_seed_sha256': seed_hash,
                    'components': components, 'files': files,
                    'runtime': 'systemd + distribution Python and isolated DNS component runtimes',
                    'mosdns_filter': filter_build}
        if candidate_installer:
            manifest.update(candidate_only=True, release_approved=False, performance_acceptance=False)
        (package / 'manifest.json').write_text(json.dumps(manifest, sort_keys=True, indent=2) + '\n', encoding='utf-8', newline='\n')
        args.output.parent.mkdir(parents=True, exist_ok=True)
        write_archive(package, args.output)
        h = hashlib.sha256()
        with args.output.open('rb') as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b''):
                h.update(chunk)
        digest = h.hexdigest()
        args.output.with_suffix(args.output.suffix + '.sha256').write_text(digest + '  ' + args.output.name + '\n', encoding='utf-8', newline='\n')
        print(json.dumps({'package': str(args.output.resolve()), 'sha256': digest, 'version': version, 'files': len(files)}))


if __name__ == '__main__':
    main()
