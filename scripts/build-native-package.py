"""Build an offline Debian amd64 package; Docker is a build tool only."""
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
    arguments = ['--require-hashes'] if any('--hash=' in line.split('#', 1)[0]
                                           for line in lock.read_text(encoding='utf-8').splitlines()) else []
    # Debian 12 and 13 use CPython 3.11 and 3.13 respectively.
    for py in ('311', '313'):
        run([sys.executable, '-m', 'pip', 'download', '--only-binary=:all:', '--platform', architecture.manylinux_platform,
             '--python-version', py, '--implementation', 'cp', '--abi', 'cp' + py,
             *arguments, '-r', str(lock), '-d', str(wheels)])


def write_archive(package, output):
    epoch = int(os.environ.get('SOURCE_DATE_EPOCH', '0'))
    if epoch < 0:
        raise ValueError('SOURCE_DATE_EPOCH must be non-negative')

    def metadata(member):
        member.uid = member.gid = 0
        member.uname = member.gname = 'root'
        member.mtime = epoch
        return member

    with output.open('wb') as stream, gzip.GzipFile(filename='', fileobj=stream, mode='wb', mtime=0) as compressed:
        with tarfile.open(fileobj=compressed, mode='w') as archive:
            archive.add(package, arcname=package.name, filter=metadata, recursive=False)
            for path in sorted(package.rglob('*'), key=lambda p: p.relative_to(package).as_posix()):
                archive.add(path, arcname=path.relative_to(package.parent).as_posix(), filter=metadata, recursive=False)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--frontend-dist', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--version', default=None)
    parser.add_argument('--components-bundle', type=Path, help='Verified isolated component bundle; omitted only for upstream baseline builds')
    parser.add_argument('--components', default='redis,unbound,dnscrypt', help='Components to replace for controlled single-component trials')
    parser.add_argument('--dnscrypt-source-candidate', type=Path, help='Explicit reviewed normal combined candidate; never used by default')
    parser.add_argument('--mosdns-filter', type=Path, help='Verified Linux MosDNS filter build directory')
    args = parser.parse_args()
    version = args.version or re.search(r'^VERSION = "([^"]+)"', (ROOT / 'integrated/backend/server.py').read_text(), re.M)[1]
    if not re.fullmatch(r'[A-Za-z0-9_.-]+', version):
        raise SystemExit('Invalid version')
    source_provenance = runpy.run_path(str(ROOT / 'scripts/export-api-contract.py'))['source_summary']()
    frontend = verify_frontend(args.frontend_dist, source_provenance)
    candidate_installer = None
    if args.dnscrypt_source_candidate:
        if not args.components_bundle or 'dnscrypt' not in args.components.split(','):
            raise SystemExit('DNSCrypt source candidate requires an explicit bundle including dnscrypt')
        candidate_installer = load('dnscrypt_candidate', ROOT / 'packaging/components/dnscrypt_candidate.py')
        candidate_installer.verify(args.dnscrypt_source_candidate, architecture=ARCH.name)
    lock = json.loads((ROOT / 'packaging/upstream.lock.json').read_text())
    with tempfile.TemporaryDirectory(prefix='lovestdns-build-') as temporary:
        work = Path(temporary)
        package = work / f'lovestdns-{version}'
        core, libs, binaries = (package / p for p in ('core', 'lib', 'libexec'))
        for path in (core, libs, binaries):
            path.mkdir(parents=True)
        container = subprocess.check_output(['docker', 'create', '--platform', ARCH.linux_target,
                                             '--entrypoint', '/bin/true', lock['image']], text=True).strip()
        try:
            def copy(source, target):
                run(['docker', 'cp', '-L', container + ':' + source, str(target)])
            for name in ('init.sh', 'watch_list.sh', 'reload.sh', 'data_update.sh', 'unbound.conf', 'redis.conf',
                         'mosdns.yaml', 'dnscrypt.toml', 'custom_env.ini', 'custom_mod.yaml', 'unbound_custom.conf',
                         'force_dnscrypt_list.txt', 'force_recurse_list.txt', 'force_forward_list.txt',
                         'Country-only-cn-private.mmdb.xz', 'trackerslist.txt.xz', 'global_mark.dat', 'dnscrypt-resolvers'):
                copy('/usr/sbin/' + name, core / name)
            copy('/etc/unbound/named.cache', core / 'named.cache')
            for name in ('mosdns', 'unbound', 'unbound-checkconf', 'redis-server', 'redis-cli'):
                copy('/usr/sbin/' + name, binaries / name)
            copy('/usr/bin/dnscrypt-proxy', binaries / 'dnscrypt-proxy')
            for source, name in (('/lib/' + ARCH.musl_loader, ARCH.musl_loader),
                                 ('/lib/libssl.so.3', 'libssl.so.3'), ('/lib/libcrypto.so.3', 'libcrypto.so.3'),
                                 ('/usr/lib/libevent-2.1.so.7', 'libevent-2.1.so.7'),
                                 ('/usr/lib/libhiredis.so.1.1.0', 'libhiredis.so.1.1.0')):
                copy(source, libs / name)
        finally:
            run(['docker', 'rm', '-v', container], stdout=subprocess.DEVNULL)
        # Record the original inputs before selecting the shipped components.
        origin = {str(p.relative_to(package)): hashlib.sha256(p.read_bytes()).hexdigest()
                  for d in (core, libs, binaries) for p in d.rglob('*') if p.is_file()}
        component_lock = json.loads((ROOT / 'packaging/components.lock.json').read_text())
        if origin['libexec/mosdns'] != component_lock['frozen']['mosdns']['sha256']:
            raise SystemExit('Frozen MosDNS checksum differs from the reviewed baseline')
        patcher = load('patch_upstream', ROOT / 'packaging/integrated/patch_upstream.py')
        patcher.patch(core, lock)
        load('adapt_upstream', ROOT / 'packaging/native/adapt_upstream.py').adapt(core)
        for binary in binaries.iterdir():
            binary.chmod(0o755)
            wrapper = core / binary.name
            wrapper.write_text('#!/bin/sh\nbase=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)\n'
                               f'exec "$base/lib/{ARCH.musl_loader}" --library-path "$base/lib" "$base/libexec/{binary.name}" "$@"\n')
            wrapper.chmod(0o755)
        # The musl runtime is private to these binaries, never installed over
        # Debian's libc. The payload contains no Alpine root filesystem.
        shutil.copyfile(libs / ARCH.musl_loader, libs / ARCH.musl_libc)
        components = None
        if args.components_bundle:
            components = load('component_bundle', ROOT / 'packaging/components/bundle.py').install(
                args.components_bundle, package, component_lock, args.components.split(','), architecture=ARCH.name)
        if candidate_installer:
            components = candidate_installer.install(args.dnscrypt_source_candidate, package, components, architecture=ARCH.name)
        filter_build = None
        if args.mosdns_filter:
            installer = load('mosdns_filter', ROOT / 'packaging/components/mosdns_filter.py')
            target = package / 'components'
            target.mkdir(exist_ok=True)
            filter_build = installer.install(args.mosdns_filter, target / 'mosdns-filter', target / 'mosdns-filter.json',
                                             architecture=ARCH.name)
        app = package / 'app'
        shutil.copytree(ROOT / 'integrated/runtime', app / 'runtime', ignore=shutil.ignore_patterns('__pycache__'))
        shutil.copytree(ROOT / 'integrated/backend', app / 'backend', ignore=shutil.ignore_patterns('__pycache__'))
        server = app / 'backend/server.py'
        server.write_text(re.sub(r'^VERSION = "[^"]+"', f'VERSION = "{version}"', server.read_text(), count=1, flags=re.M))
        shutil.copytree(ROOT / 'packaging/native/runtime', app / 'native', ignore=shutil.ignore_patterns('__pycache__'))
        shutil.copyfile(ROOT / 'install.py', app / 'native/release_download.py')
        (app / 'base').mkdir()
        shutil.copyfile(ROOT / 'web/backend/app.py', app / 'base/app.py')
        shutil.copytree(args.frontend_dist, package / 'dist')
        shutil.copyfile(ROOT / 'packaging/native/install.py', package / 'install.py')
        shutil.copyfile(ROOT / 'packaging/native/requirements.lock.txt', package / 'requirements.lock.txt')
        (package / 'build-info.json').write_text(json.dumps({**lock, 'components': components,
            **({'mosdns_filter': filter_build} if filter_build else {}),
            'application': {'source_commit': frontend['source_commit'], 'source_sha256': source_provenance['sha256'],
                            'method': 'native-source-build'}}, sort_keys=True, indent=2) + '\n')
        shutil.copyfile(ROOT / 'packaging/components.lock.json', package / 'components.lock.json')
        shutil.copyfile(ROOT / 'docs/lovestdns-native-deployment.md', package / 'README.md')
        shutil.copyfile(ROOT / '.env.native.example', package / 'native.env.example')
        shutil.copyfile(ROOT / 'LICENSE', package / 'LICENSE')
        (package / 'source-provenance.json').write_text(json.dumps(source_provenance, sort_keys=True, indent=2) + '\n')
        wheels = package / 'wheels'
        wheels.mkdir()
        download_wheels(package / 'requirements.lock.txt', wheels)
        for script in core.glob('*.sh'):
            run(['bash', '-n', str(script)])
        files = {str(p.relative_to(package)): hashlib.sha256(p.read_bytes()).hexdigest()
                 for p in sorted(package.rglob('*')) if p.is_file()}
        manifest = {'format_version': 1, 'product': 'LovestDNS', 'deployment': 'native', 'version': version,
                    'installation_receipt_v1': True, 'extracted_install_v1': True,
                    'architecture': ARCH.name, 'debian': ['12', '13'], 'upstream': lock,
                    'original_upstream_files': origin, 'components': components, 'files': files,
                    'runtime': 'systemd + Debian Python and isolated DNS component runtimes',
                    **({'mosdns_filter': filter_build} if filter_build else {})}
        if candidate_installer:
            manifest.update(candidate_only=True, release_approved=False, performance_acceptance=False)
        (package / 'manifest.json').write_text(json.dumps(manifest, sort_keys=True, indent=2) + '\n')
        args.output.parent.mkdir(parents=True, exist_ok=True)
        write_archive(package, args.output)
        with args.output.open('rb') as source:
            digest = hashlib.file_digest(source, 'sha256').hexdigest()
        args.output.with_suffix(args.output.suffix + '.sha256').write_text(digest + '  ' + args.output.name + '\n', newline='\n')
        print(json.dumps({'package': str(args.output.resolve()), 'sha256': digest, 'version': version, 'files': len(files)}))


if __name__ == '__main__':
    main()
