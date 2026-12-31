#!/usr/bin/env python3
"""Install, upgrade, roll back and prune one LovestDNS systemd instance on Debian or Ubuntu."""
import argparse
import errno
from contextlib import contextmanager
import hashlib
import importlib.util
import ipaddress
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import secrets
import shlex
import shutil
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import zipfile

NATIVE_PYTHON = {
    'debian': {'12': '311', '13': '313'},
    'ubuntu': {'22.04': '310', '24.04': '312', '26.04': '314'},
}
MAX_ARCHIVE = 256 * 1024 * 1024
MAX_EXTRACTED = 768 * 1024 * 1024
DISK_HEADROOM = 256 * 1024 * 1024
BACKUP_NAME = re.compile(r'\d{8}-\d{6}(?:-[a-f0-9]{4})?')
DATA_NAMES = ('data', 'state')
# Redis cache snapshots are regenerable; keep them live across upgrades via
# hard-linking during staging, but do not retain copies in rollback backups.
EPHEMERAL_CACHE_FILES = frozenset({'redis_dns_v2.rdb'})
DEFAULT_INTERNAL_PORT_BASE = 5301
SERVICE_HARDENING = '''ProtectHome=true
ProtectKernelTunables=true
ProtectKernelModules=true
ProtectKernelLogs=true
ProtectControlGroups=true
ProtectClock=true
ProtectHostname=true
LockPersonality=true
RestrictRealtime=true
SystemCallArchitectures=native'''

DNS_KEYS = {'TZ', 'CNAUTO', 'CNFALL', 'CN_TRACKER', 'USE_HOSTS', 'IPV6', 'SOCKS5', 'SERVER_IP',
            'CUSTOM_FORWARD', 'CUSTOM_FORWARD_TTL', 'AUTO_FORWARD', 'AUTO_FORWARD_CHECK', 'AUTO_CHECK_TIMEOUT_MS',
            'STALE_WAIT_MS', 'RAW_STALE_WAIT_MS', 'FORWARD_STALE_WAIT_MS', 'RAW_STALE_MAX_AGE',
            'QUERY_RECORD_CAPACITY', 'USE_MARK_DATA',
            'RULES_TTL', 'HTTP_FILE', 'QUERY_TIME', 'ADDINFO', 'SHUFFLE', 'EXPIRED_FLUSH', 'SAFEMODE', 'UPDATE',
            'DNS_SERVERNAME', 'INTERNAL_PORT_BASE', 'REDIS_MAXMEMORY_MB'}
# Legacy keys are discarded on upgrade. Rollback retains the original service.env.
RETIRED_KEYS = {'WEB_UI_TOKEN', 'SUITE_READ_TOKEN'}
DEFAULTS = {'SUITE_INSTANCE_NAME': 'LovestDNS',
            'WEB_BIND_ADDRESS': '127.0.0.1', 'WEB_HOST_PORT': '8123', 'DNS_BIND_ADDRESS': '0.0.0.0',
            'SUITE_DNS_PORT': '53', 'FORWARD_BIND_ADDRESS': '127.0.0.1',
            'MEMORY_MAX_MB': '6144', 'CACHE_BUDGET_MB': '4096', 'TZ': 'Asia/Shanghai', 'UPDATE': 'weekly',
            'CNAUTO': 'yes', 'CNFALL': 'yes', 'CN_TRACKER': 'yes', 'USE_HOSTS': 'no', 'IPV6': 'no',
            'SOCKS5': 'IP:PORT', 'SERVER_IP': 'none', 'CUSTOM_FORWARD': 'IP:PORT', 'CUSTOM_FORWARD_TTL': '0',
            'AUTO_FORWARD': 'no', 'AUTO_FORWARD_CHECK': 'yes', 'AUTO_CHECK_TIMEOUT_MS': '0', 'STALE_WAIT_MS': '1800', 'USE_MARK_DATA': 'yes', 'RULES_TTL': '0',
            'HTTP_FILE': 'no', 'QUERY_TIME': '2000ms', 'ADDINFO': 'no', 'SHUFFLE': 'no', 'EXPIRED_FLUSH': 'yes',
            'DNS_SERVERNAME': 'LovestDNS'}


def stream_sha256(source):
    # These standalone installers also run on Ubuntu 22.04 (Python 3.10).
    digest = hashlib.sha256()
    for chunk in iter(lambda: source.read(1024 * 1024), b''):
        digest.update(chunk)
    return digest.hexdigest()


def command(args, *, check=True, capture=False, **kwargs):
    return subprocess.run(args, check=check, text=True, capture_output=capture, **kwargs)


def paths(instance):
    if instance and not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,30}', instance):
        raise ValueError('Invalid instance name')
    name = 'lovestdns' + ('-' + instance if instance else '')
    return {'name': name, 'home': Path('/opt') / name, 'storage': Path('/var/lib') / name,
            'config': Path('/etc') / name / (name + '.env'), 'run': Path('/run') / name,
            'unit': Path('/etc/systemd/system') / (name + '.service'),
            'ctl': Path('/usr/local/sbin') / (name + 'ctl')}


def read_env(path):
    result = {}
    for number, line in enumerate(Path(path).read_text().splitlines(), 1):
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        key, separator, value = line.partition('=')
        if separator and key in RETIRED_KEYS:
            continue
        if not separator or key not in set(DEFAULTS) | DNS_KEYS:
            raise ValueError(f'Unsupported environment key at line {number}')
        tokens = shlex.split(value, posix=True)
        if len(tokens) > 1:
            raise ValueError(f'Quote the environment value at line {number}')
        result[key] = tokens[0] if tokens else ''
    return result


def write_env(path, values):
    lines = []
    for key, value in sorted(values.items()):
        if key in RETIRED_KEYS:
            continue
        if key == 'INTERNAL_PORT_BASE':
            port = internal_port_base(values)
            if port == DEFAULT_INTERNAL_PORT_BASE:
                continue  # Keep the original instance environment at the default.
            value = str(port)
        if any(c in value for c in '\r\n\x00'):
            raise ValueError('Environment values must occupy one line')
        value = value.replace('\\', '\\\\').replace('"', '\\"')
        lines.append(f'{key}="{value}"')
    atomic(path, '\n'.join(lines) + '\n', 0o600)


def fsync_dir(path):
    if os.name == 'posix':
        descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def atomic(path, text, mode=0o600):
    path = Path(path)
    if path.is_symlink():
        raise ValueError('Refusing symbolic-link configuration files')
    descriptor, name = tempfile.mkstemp(prefix=f'.{path.name}-', dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8', newline='') as output:
            output.write(text)
            output.flush()
            temporary.chmod(mode)
            os.fsync(output.fileno())
        os.replace(temporary, path)
        fsync_dir(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def durable_mkdir(path, mode=0o700):
    if not path.is_dir():
        durable_mkdir(path.parent)
        path.mkdir(mode=mode, exist_ok=True)
        fsync_dir(path.parent)


def durable_unlink(path):
    try:
        path.unlink()
    except FileNotFoundError:
        return
    fsync_dir(path.parent)


def durable_rename(source, target):
    source.rename(target)
    fsync_dir(target.parent)
    if source.parent != target.parent:
        fsync_dir(source.parent)


def fsync_tree(root):
    if os.name != 'posix':
        return
    for directory, _, names in os.walk(root, topdown=False):
        directory = Path(directory)
        for name in names:
            path = directory / name
            if stat.S_ISREG(path.lstat().st_mode):
                with path.open('rb') as source:
                    os.fsync(source.fileno())
        fsync_dir(directory)


def tree_size(path, *, exclude_top_files=()):
    size = 0
    excluded = set(exclude_top_files)
    for child in path.rglob('*'):
        if excluded and child.parent == path and child.name in excluded:
            continue
        try:
            info = child.lstat()
        except FileNotFoundError:
            continue  # The running service can rotate files during preflight.
        if stat.S_ISREG(info.st_mode):
            size += info.st_size
    return size


def check_disk_space(*requirements):
    """Sum simultaneous allocations and reserve headroom once per filesystem."""
    filesystems = {}
    for path, size in requirements:
        path = Path(path).resolve()
        while not path.exists():
            path = path.parent
        device = path.stat().st_dev
        existing_path, total = filesystems.get(device, (path, DISK_HEADROOM))
        filesystems[device] = (existing_path, total + size)
    for path, required in filesystems.values():
        free = shutil.disk_usage(path).free
        if free < required:
            raise ValueError(f'Not enough disk space on {path}: need {required} bytes, {free} available')


def internal_port_base(config):
    # This installer is also copied as the standalone boot recovery program.
    raw = config.get('INTERNAL_PORT_BASE', str(DEFAULT_INTERNAL_PORT_BASE))
    if not isinstance(raw, str) or not re.fullmatch(r'[0-9]{4,5}', raw) or not 1024 <= int(raw) <= 65500:
        raise ValueError('Invalid INTERNAL_PORT_BASE (expected 1024..65500)')
    return int(raw)


def validate_config(config):
    for key in ('DNS_BIND_ADDRESS', 'WEB_BIND_ADDRESS', 'FORWARD_BIND_ADDRESS'):
        ipaddress.ip_address(config[key])
    for key in ('SUITE_DNS_PORT', 'WEB_HOST_PORT'):
        if not config[key].isdigit() or not 1 <= int(config[key]) <= 65535:
            raise ValueError(f'Invalid {key}')
    base = internal_port_base(config)
    if (config['CNAUTO'] != 'no'
            and {int(config['SUITE_DNS_PORT']), int(config['WEB_HOST_PORT'])}.intersection(range(base, base + 4))):
        raise ValueError('INTERNAL_PORT_BASE overlaps SUITE_DNS_PORT or WEB_HOST_PORT')
    if config['UPDATE'] not in {'no', 'daily', 'weekly', 'monthly'}:
        raise ValueError('Invalid UPDATE interval')
    for key, minimum in (('MEMORY_MAX_MB', 512), ('CACHE_BUDGET_MB', 32)):
        if not config[key].isdigit() or not minimum <= int(config[key]) <= 65536:
            raise ValueError(f'Invalid {key}')
    redis_mb = config.get('REDIS_MAXMEMORY_MB', '').strip()
    if redis_mb and (not redis_mb.isdigit()
                     or not 16 <= int(redis_mb) <= min(32768, int(config['MEMORY_MAX_MB']) // 2)):
        raise ValueError('Invalid REDIS_MAXMEMORY_MB')
    qcap = config.get('QUERY_RECORD_CAPACITY', '').strip()
    if qcap and qcap not in {'standard', 'large', 'xlarge'}:
        raise ValueError('Invalid QUERY_RECORD_CAPACITY')
    stale_age = config.get('RAW_STALE_MAX_AGE', '').strip()
    if stale_age and stale_age != '0' and (not stale_age.isdigit() or not 60 <= int(stale_age) <= 604800):
        raise ValueError('Invalid RAW_STALE_MAX_AGE')


def verify_package(package):
    package = Path(package).resolve()
    manifest = json.loads((package / 'manifest.json').read_text())
    if manifest.get('product') != 'LovestDNS' or manifest.get('deployment') != 'native' or manifest.get('architecture') != 'amd64':
        raise ValueError('Unsupported package identity')
    version = manifest['version']
    if version in {'.', '..'} or not re.fullmatch(r'[A-Za-z0-9_.-]+', version):
        raise ValueError('Invalid package version')
    for name, digest in manifest['files'].items():
        path = package / name
        if path.is_symlink() or not path.is_file() or package not in path.resolve().parents:
            raise ValueError('Unsafe or missing package file')
        with path.open('rb') as source:
            if stream_sha256(source) != digest:
                raise ValueError(f'Package checksum differs: {name}')
    if any(p.is_symlink() for p in package.rglob('*')):
        raise ValueError('Package contains symbolic links')
    actual = {p.relative_to(package).as_posix() for p in package.rglob('*') if p.is_file() and p != package / 'manifest.json'}
    if actual != set(manifest['files']):
        raise ValueError('Package contains unexpected files')
    return manifest


def unpack_upgrade(package, digest, directory):
    with package.open('rb') as source:
        if os.fstat(source.fileno()).st_size > MAX_ARCHIVE:
            raise ValueError('Native package exceeds its size limit')
        if not re.fullmatch(r'[a-f0-9]{64}', digest) or stream_sha256(source) != digest:
            raise ValueError('Upgrade archive SHA-256 differs')
        source.seek(0)
        with tarfile.open(fileobj=source) as archive:
            members, seen, roots, size = [], set(), set(), 0
            for member in archive:
                if len(members) >= 4096:
                    raise ValueError('Too many native package entries')
                path = PurePosixPath(member.name)
                canonical = path.as_posix()
                if (not path.parts or path.is_absolute() or '..' in path.parts or '\\' in member.name or ':' in member.name
                        or canonical in seen or not (member.isfile() or member.isdir()) or member.mode & 0o7000
                        or member.size < 0):
                    raise ValueError('Unsafe native package entry: ' + member.name)
                members.append(member)
                seen.add(canonical)
                roots.add(path.parts[0])
                size += member.size
                if size > MAX_EXTRACTED:
                    raise ValueError('Extracted package exceeds its size limit')
            if len(roots) != 1 or not re.fullmatch(r'lovestdns-[A-Za-z0-9_.-]+', next(iter(roots))):
                raise ValueError('Expected one native package directory')
            check_disk_space((directory, size))
            if callable(getattr(tarfile, 'data_filter', None)):
                archive.extractall(directory, members=members, filter='data')
            else:
                archive.extractall(directory, members=members)
    root = directory / roots.pop()
    if not (root / 'manifest.json').is_file():
        raise ValueError('Expected one native package')
    return root


def service_unit(p, config):
    current = p['home'] / 'current'
    state = p['storage'] / 'state'
    dns_probe = {'0.0.0.0': '127.0.0.1', '::': '::1'}.get(config['DNS_BIND_ADDRESS'], config['DNS_BIND_ADDRESS'])
    # PrivateTmp and a single /data alias preserve upstream binary interfaces.
    # Debian's OS, tools and Python remain the actual service environment.
    return f"""[Unit]
Description=LovestDNS native DNS and Web management
Wants=network-online.target
After=network-online.target
StartLimitIntervalSec=180
StartLimitBurst=3

[Service]
Type=simple
EnvironmentFile={p['config']}
Environment=LOVESTDNS_SYSTEMD=1
Environment=LOVESTDNS_HOME={current}
Environment=DATA_DIR=/data
Environment=SUITE_STATE_DIR={state}
Environment=SUITE_RUN_DIR={p['run']}
Environment=SUITE_DIST_DIR={current}/dist
Environment=SUITE_BUILD_INFO={current}/build-info.json
Environment=LOVESTDNS_UPDATE_DIR={p['storage']}/updates
Environment=DNS_TEST_PORT={config['SUITE_DNS_PORT']}
Environment=DNS_TEST_SERVER={dns_probe}
Environment=PYTHONPATH={current}/app/backend:{current}/app
Environment=PYTHONUNBUFFERED=1
Environment=PATH={current}/core:{current}/venv/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
WorkingDirectory={current}/app
ExecStart={current}/venv/bin/python -m native.entrypoint
Restart=on-failure
RestartSec=5
TimeoutStopSec=150
KillMode=mixed
RuntimeDirectory={p['name']}
RuntimeDirectoryMode=0700
BindPaths={p['storage']}/data:/data
PrivateTmp=true
PrivateDevices=true
ProtectSystem=strict
{SERVICE_HARDENING}
ReadWritePaths=/data {p['storage']} {p['run']}
InaccessiblePaths=-/run/docker.sock -/var/run/docker.sock
NoNewPrivileges=true
RestrictSUIDSGID=true
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK AF_PACKET
LimitNOFILE=1048576
MemoryMax={config['MEMORY_MAX_MB']}M
UMask=0077

[Install]
WantedBy=multi-user.target
"""


def is_active(p):
    return command(['systemctl', 'is-active', '--quiet', p['name'] + '.service'], check=False).returncode == 0


def stop(p):
    command(['systemctl', 'stop', p['name'] + '.service'])


def healthy(p, timeout=240):
    config = {**DEFAULTS, **read_env(p['config'])}
    host = config['WEB_BIND_ADDRESS']
    if host == '0.0.0.0':
        host = '127.0.0.1'
    elif host == '::':
        host = '::1'
    if ':' in host:
        host = '[' + host + ']'
    base = f"http://{host}:{config['WEB_HOST_PORT']}"
    # The host uses the private collector socket and DNS wire directly, so
    # readiness never requires enabling external token access.
    spec = importlib.util.spec_from_file_location('native_runtime_probe', p['home'] / 'current/app/backend/runtime_client.py')
    probe = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(probe)
    prior_run = os.environ.get('SUITE_RUN_DIR')
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + timeout
    while True:
        try:
            os.environ['SUITE_RUN_DIR'] = str(p['run'])
            try:
                value = probe.snapshot()
            finally:
                if prior_run is None:
                    os.environ.pop('SUITE_RUN_DIR', None)
                else:
                    os.environ['SUITE_RUN_DIR'] = prior_run
            bootstrap = value.get('components', {}).get('bootstrap', {})
            if bootstrap.get('statename') == 'FATAL' or (bootstrap.get('statename') == 'EXITED' and bootstrap.get('exitstatus', 0)):
                raise RuntimeError('Native bootstrap failed; inspect the bootstrap component log')
            if value.get('core_healthy'):
                with opener.open(base + '/', timeout=5) as response:
                    if response.status != 200:
                        raise ValueError('Web page unavailable')
                target = {'0.0.0.0': '127.0.0.1', '::': '::1'}.get(config['DNS_BIND_ADDRESS'], config['DNS_BIND_ADDRESS'])
                query_id = secrets.token_bytes(2)
                name = b'lovestdns-ready'
                packet = query_id + bytes.fromhex('01000001000000000000') + bytes([len(name)]) + name + b'\x07invalid\x00\x00\x01\x00\x01'
                with socket.socket(socket.AF_INET6 if ':' in target else socket.AF_INET, socket.SOCK_DGRAM) as dns:
                    dns.settimeout(5)
                    dns.connect((target, int(config['SUITE_DNS_PORT'])))
                    dns.send(packet)
                    reply = dns.recv(65535)
                if len(reply) >= 12 and reply[:2] == query_id and reply[2] & 0x80:
                    return {'core_healthy': True, 'dns_responded': True, 'scope': 'component readiness and protocol response; not every rule or public domain'}
        except (OSError, ValueError, KeyError, urllib.error.HTTPError):
            pass
        if time.monotonic() >= deadline:
            raise RuntimeError('Native service did not pass readiness and DNS response checks; inspect its component logs')
        time.sleep(3)


def switch(link, target):
    while True:
        temporary = link.with_name(f'.{link.name}.new-{secrets.token_hex(8)}')
        try:
            temporary.symlink_to(target, target_is_directory=True)
        except FileExistsError:
            continue
        break
    try:
        os.replace(temporary, link)
        fsync_dir(link.parent)
    finally:
        temporary.unlink(missing_ok=True)


def resolved_conflict():
    """Read socket ownership only. ss may not yet be installed on a minimal host."""
    try:
        probe = command(['ss', '-H', '-lntup', 'sport = :53'], check=False, capture=True, timeout=3)
        if probe.returncode == 0:
            # Linux may truncate the process name to 15 characters.
            return any(re.search(r'"systemd-resolved?"', line) and re.search(r':53\s', line)
                       for line in probe.stdout.splitlines())
    except (OSError, subprocess.TimeoutExpired):
        pass
    # Preflight runs before iproute2 provisioning. Require both an active
    # resolver and its well-known loopback stub in the kernel socket list.
    try:
        active = command(['systemctl', 'is-active', '--quiet', 'systemd-resolved.service'],
                         check=False, capture=True, timeout=3)
        if active.returncode == 0:
            for protocol in ('udp', 'tcp'):
                for line in Path('/proc/net', protocol).read_text().splitlines():
                    fields = line.split()
                    if len(fields) >= 4 and fields[1] == '3500007F:0035' and fields[3] in {'07', '0A'}:
                        return True
    except (OSError, subprocess.TimeoutExpired):
        pass
    return False


def preflight_ports(config):
    ports = [(config['WEB_BIND_ADDRESS'], int(config['WEB_HOST_PORT']), socket.SOCK_STREAM),
             (config['DNS_BIND_ADDRESS'], int(config['SUITE_DNS_PORT']), socket.SOCK_STREAM),
             (config['DNS_BIND_ADDRESS'], int(config['SUITE_DNS_PORT']), socket.SOCK_DGRAM)]
    if config['CNAUTO'] != 'no':
        base = internal_port_base(config)
        ports += [('127.0.0.1', port, kind) for port in range(base, base + 3) for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM)]
        forward = str(ipaddress.ip_address(config['FORWARD_BIND_ADDRESS']))
        addresses = [forward] if forward in {'127.0.0.1', '0.0.0.0'} else ['127.0.0.1', forward]
        ports += [(ip, base + 3, kind) for ip in addresses for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM)]
    for address, port, kind in ports:
        with socket.socket(socket.AF_INET6 if ':' in address else socket.AF_INET, kind) as probe:
            try:
                if kind == socket.SOCK_STREAM:
                    probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                probe.bind((address, port))
            except OSError as exc:
                if port == 53 and exc.errno == errno.EADDRINUSE and resolved_conflict():
                    raise ValueError(
                        f'Port unavailable: {address}:53. systemd-resolved 正在监听 53 端口。'
                        '可将 DNS_BIND_ADDRESS 设为具体局域网 IP，或改用其他 SUITE_DNS_PORT。'
                        '如需关闭系统存根，先确认宿主机有可用的替代解析路径，再由管理员配置 '
                        'DNSStubListener=no。安装器未更改 /etc/resolv.conf 或停止服务。'
                    ) from exc
                raise ValueError(f'Port unavailable: {address}:{port}; no existing service was stopped') from exc


def native_platform(os_release, machine):
    if machine not in {'x86_64', 'amd64'}:
        raise ValueError('This package is Linux amd64 only')
    release = {}
    for line in os_release.splitlines():
        key, _, value = line.partition('=')
        if key in {'ID', 'VERSION_ID'}:
            fields = shlex.split(value, comments=True)
            if len(fields) == 1:
                release[key] = fields[0]
    abi = NATIVE_PYTHON.get(release.get('ID'), {}).get(release.get('VERSION_ID'))
    if not abi:
        raise ValueError('Debian 12/13 or Ubuntu 22.04/24.04/26.04 LTS is required')
    return abi


def dependencies():
    abi = native_platform(Path('/etc/os-release').read_text(), platform.machine())
    if f'{sys.version_info.major}{sys.version_info.minor}' != abi:
        raise ValueError(f'Use the distribution Python /usr/bin/python3 (cp{abi})')
    for tool in ('apt-get', 'dpkg-query'):
        if not shutil.which(tool):
            raise ValueError(f'Required package manager tool unavailable: {tool}')
    required = ['python3-venv', 'iproute2', 'procps', 'xz-utils', 'ca-certificates', 'bash']
    missing = []
    for package in required:
        status = command(['dpkg-query', '-W', '-f=${Status}', package], check=False, capture=True)
        if status.returncode or status.stdout.strip() != 'install ok installed':
            missing.append(package)
    if missing:
        command(['apt-get', 'update'])
        command(['apt-get', 'install', '-y', '--no-install-recommends', *missing],
                env={**os.environ, 'DEBIAN_FRONTEND': 'noninteractive'})


class InstallBusy(RuntimeError):
    pass


@contextmanager
def install_lock(p):
    import fcntl
    durable_mkdir(p['home'], 0o755)
    with (p['home'] / '.install.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise InstallBusy('Another native installer is active') from exc
        for candidate in [p['home'] / 'current.new', *p['home'].glob('.current.new-*')]:
            if candidate.is_symlink():
                durable_unlink(candidate)
        yield


def _prune_root(parent, name):
    try:
        root = parent.resolve() / name
        if root.is_symlink() or root.resolve() != root:
            raise ValueError(f'Unsafe {name} directory: {root}')
    except RuntimeError as exc:
        raise ValueError(f'Unsafe {name} directory: {exc}') from exc
    return root


def _rollback_reference(record, field, root, *, missing_ok=False):
    try:
        mode = record.lstat().st_mode
    except FileNotFoundError:
        if missing_ok:
            return None
        raise
    if not stat.S_ISREG(mode):
        raise ValueError(f'{record.name} must be a regular file')
    path = Path(json.loads(record.read_text(encoding='utf-8'))[field])
    if not path.is_absolute():
        raise ValueError(f'{record.name} requires an absolute {field} path')
    path = path.resolve(strict=True)
    if path.parent != root or not path.is_dir():
        raise ValueError(f'{record.name} references a {field} outside {root}')
    return path


def _prune_candidates(root, protected, *, backups=False):
    candidates = []
    if root.exists():
        for path in root.iterdir():
            if path in protected:
                continue
            if backups and not (BACKUP_NAME.fullmatch(path.name) or path.name.startswith('pre-rollback-')):
                continue
            info = path.lstat()
            if stat.S_ISDIR(info.st_mode) and path.resolve() == path:
                candidates.append((info.st_mtime_ns, path))
    return [path for _, path in sorted(candidates, reverse=True)]


def prune(p, *, keep_backups=2, keep_releases=2, dry_run=False):
    for keep in (keep_backups, keep_releases):
        if type(keep) is not int or keep < 0:
            raise ValueError('Retention counts must be non-negative integers')
    with install_lock(p):
        if dry_run and (p['home'] / 'transaction.json').exists():
            raise ValueError('Native transaction recovery is pending')
        if not dry_run:
            recover_transaction(p)
        return _prune_unlocked(p, keep_backups=keep_backups, keep_releases=keep_releases, dry_run=dry_run)


def _prune_unlocked(p, *, keep_backups=2, keep_releases=2, dry_run=False):
    """Prune an instance while the caller holds its install lock."""
    backups = _prune_root(p['storage'], 'backups')
    releases = _prune_root(p['home'], 'releases')
    receipts = _prune_root(p['home'], 'receipts')
    protected_backups, protected_releases = set(), set()
    current = p['home'] / 'current'
    if current.exists() or current.is_symlink():
        active = current.resolve(strict=True)
        if active.parent != releases or not active.is_dir():
            raise ValueError('Current release is outside this instance')
        protected_releases.add(active)
    try:
        backup = _rollback_reference(p['home'] / 'rollback.json', 'backup', backups, missing_ok=True)
        if backup is not None:
            protected_backups.add(backup)
            protected_releases.add(_rollback_reference(backup / 'release.json', 'release', releases))
    except (KeyError, OSError, RuntimeError, TypeError, ValueError) as exc:
        raise ValueError(f'Cannot prune with invalid rollback.json or release.json: {exc}') from exc

    backup_candidates = _prune_candidates(backups, protected_backups, backups=True)
    kept_backups, removed_backups = backup_candidates[:keep_backups], backup_candidates[keep_backups:]
    for retained in kept_backups:
        try:
            release = _rollback_reference(retained / 'release.json', 'release', releases, missing_ok=True)
        except FileNotFoundError:
            continue  # A previous cleanup may already have removed this release.
        except (KeyError, OSError, RuntimeError, TypeError, ValueError) as exc:
            raise ValueError(f'Cannot prune with invalid release.json in {retained.name}: {exc}') from exc
        if release is not None:
            protected_releases.add(release)

    release_candidates = _prune_candidates(releases, protected_releases)
    kept_releases, removed_releases = release_candidates[:keep_releases], release_candidates[keep_releases:]
    removed_directories = removed_backups + removed_releases
    removed_release_names = {path.name for path in removed_releases}
    removed_receipts = []
    reclaimed_bytes = sum(file.stat().st_size for directory in removed_directories for file in directory.rglob('*')
                          if not file.is_symlink() and file.is_file())
    if receipts.exists():
        for receipt in sorted(receipts.iterdir()):
            info = receipt.lstat()
            if receipt.suffix != '.json' or not stat.S_ISREG(info.st_mode):
                continue
            release = releases / receipt.stem
            if receipt.stem in removed_release_names or release.is_symlink() or not release.is_dir():
                removed_receipts.append(receipt)
                reclaimed_bytes += info.st_size

    if not dry_run:
        for directory in removed_directories:
            shutil.rmtree(directory)
        for receipt in removed_receipts:
            receipt.unlink()
    return {'dry_run': bool(dry_run), 'protected_backups': list(map(str, sorted(protected_backups))),
            'kept_backups': list(map(str, kept_backups)), 'removed_backups': list(map(str, removed_backups)),
            'protected_releases': list(map(str, sorted(protected_releases))),
            'kept_releases': list(map(str, kept_releases)), 'removed_releases': list(map(str, removed_releases)),
            'removed_receipts': list(map(str, removed_receipts)), 'reclaimed_bytes': reclaimed_bytes}


def installation_receipt(p, release, archive_sha256=None):
    """Keep the outer archive digest outside its own payload and bind it to this release."""
    manifest = (release / 'manifest.json').read_bytes()
    info = json.loads(manifest)
    if archive_sha256 is not None and not re.fullmatch(r'[a-f0-9]{64}', archive_sha256):
        raise ValueError('Invalid installation archive digest')
    receipts = p['home'] / 'receipts'
    durable_mkdir(receipts)
    receipt = {'format_version': 1, 'service_name': p['name'], 'release_path': str(release.resolve()),
               'version': info['version'], 'manifest_sha256': hashlib.sha256(manifest).hexdigest(),
               'archive_sha256': archive_sha256, 'installed_at': time.time()}
    atomic(receipts / (release.name + '.json'), json.dumps(receipt, sort_keys=True) + '\n')
    return receipt


def update_units(p):
    return tuple(p['unit'].with_name(p['name'] + '-update.' + suffix) for suffix in ('path', 'service'))


def unit_wants(unit):
    return unit.parent / 'multi-user.target.wants' / unit.name


def set_unit_enabled(unit, enabled):
    verb = 'enable' if enabled else 'disable'
    command(['systemctl', verb, '--no-reload', unit.name])
    if unit_wants(unit).parent.is_dir():
        fsync_dir(unit_wants(unit).parent)
    fsync_dir(unit.parent)


def configure_recovery(p):
    # Run independently of current and BindPaths so a partially swapped data
    # directory or EnvironmentFile cannot prevent recovery from starting.
    unit = p['unit'].with_name(p['name'] + '-recovery.service')
    script = p['home'] / 'recover.py'
    atomic(script, Path(__file__).read_text(encoding='utf-8'))
    atomic(unit, f"""[Unit]
Description=Recover interrupted LovestDNS installation ({p['name']})
Before={p['unit'].name}
RequiresMountsFor={p['home']} {p['storage']}
ConditionPathExists={p['home']}/transaction.json

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 {script} --instance {shlex.quote(instance_key(p))} recover --boot
TimeoutStartSec=infinity

[Install]
WantedBy=multi-user.target
""", 0o644)
    dropin = p['unit'].with_name(p['unit'].name + '.d')
    durable_mkdir(dropin, 0o755)
    atomic(dropin / '10-recovery.conf', f'[Unit]\nRequires={unit.name}\nAfter={unit.name}\n', 0o644)
    # The independent boot link also covers the first install before the
    # main service is enabled. Flush it before changing live files.
    set_unit_enabled(unit, True)
    command(['systemctl', 'daemon-reload'])


def instance_key(p):
    return p['name'].removeprefix('lovestdns').removeprefix('-')


def configure_online_updater(p, release):
    """The privileged installer owns the fixed worker units and protocol path."""
    root = p['storage'] / 'updates'
    path_unit, worker_unit = update_units(p)
    if not (release / 'app/native/update_worker.py').is_file():
        # A rollback to a release predating browser updates must not leave a
        # watcher invoking code that is no longer part of the active package.
        command(['systemctl', 'stop', '--no-block', path_unit.name], check=False, capture=True)
        for unit in (path_unit, worker_unit):
            if unit.exists():
                set_unit_enabled(unit, False)
        durable_unlink(root / 'protocol.json')
        return
    durable_mkdir(root)
    instance = instance_key(p)
    invocation = f'{release}/venv/bin/python -m native.update_worker --instance {shlex.quote(instance)}'
    atomic(worker_unit, f"""[Unit]
Description=LovestDNS verified software update ({p['name']})
Wants=network-online.target
After=network-online.target {p['name']}-recovery.service
StartLimitIntervalSec=0

[Service]
Type=oneshot
Environment=PYTHONPATH={release}/app
Environment=PYTHONDONTWRITEBYTECODE=1
Environment=PYTHONUNBUFFERED=1
Environment=PIP_NO_CACHE_DIR=1
ExecStart={invocation}
ExecStopPost={invocation} --recover
TimeoutStartSec=1200
TimeoutStopSec=300
KillMode=control-group
UMask=0077
PrivateTmp=true
PrivateDevices=true
{SERVICE_HARDENING}
# The verified host installer can provision Debian packages through apt/dpkg.
NoNewPrivileges=true
RestrictSUIDSGID=true
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK
MemoryMax=768M
CPUQuota=100%

[Install]
WantedBy=multi-user.target
""", 0o644)
    atomic(path_unit, f"""[Unit]
Description=LovestDNS software update requests ({p['name']})

[Path]
PathExists={root}/request.json
Unit={worker_unit.name}

[Install]
WantedBy=multi-user.target
""", 0o644)
    atomic(root / 'protocol.json', json.dumps({'schema_version': 1, 'service_name': worker_unit.name}))
    # The .path handles queued requests. The worker also checks for an
    # interrupted job when started at boot, even with no request file.
    set_unit_enabled(worker_unit, True)
    set_unit_enabled(path_unit, True)
    command(['systemctl', 'daemon-reload'])
    command(['systemctl', 'start', path_unit.name])
    command(['systemctl', 'is-active', '--quiet', path_unit.name])


def service_files(p, *, include_control):
    path_unit, worker_unit = update_units(p)
    files = {'config': (p['config'], 0o600), 'unit': (p['unit'], 0o644),
             'update_path': (path_unit, 0o644), 'update_unit': (worker_unit, 0o644),
             'update_protocol': (p['storage'] / 'updates/protocol.json', 0o600)}
    if include_control:
        files['ctl'] = (p['ctl'], 0o755)
    return files


def save_transaction(p, transaction, state):
    transaction['state'] = state
    atomic(p['home'] / 'transaction.json', json.dumps(transaction, sort_keys=True) + '\n')


def begin_transaction(p, action, release, previous, was_active, *, backup=None):
    storage = p['storage']
    for name in DATA_NAMES:
        live = storage / name
        if live.is_symlink() or (live.exists() and (not live.is_dir() or live.stat().st_dev != storage.stat().st_dev)):
            raise ValueError(f'{live} must be a directory on the instance storage filesystem')
    backups = storage / 'backups'
    if backups.exists() and (backups.is_symlink() or backups.stat().st_dev != storage.stat().st_dev):
        raise ValueError('Backups must be on the instance storage filesystem')
    suffix = secrets.token_hex(8)
    staging = storage / (('.rollback-' if action == 'restore' else '.install-') + suffix)
    if action == 'upgrade':
        stamp = time.strftime('%Y%m%d-%H%M%S')
        for _ in range(16):
            displaced = backups / f'{stamp}-{secrets.token_hex(2)}'
            if not (displaced.exists() or displaced.is_symlink()):
                break
        else:
            raise FileExistsError('Could not reserve a unique rollback backup directory')
        backup = displaced
    else:
        displaced = backups / (('pre-rollback-' if action == 'restore' else 'pre-install-') + suffix)
    files = service_files(p, include_control=action != 'restore')
    transaction = {'schema_version': 1, 'action': action, 'target_release': str(release),
                   'previous_release': str(previous) if previous else None,
                   'backup': str(backup) if backup else None, 'displaced': str(displaced), 'stage': str(staging),
                   'was_active': was_active, 'originals': {name: (storage / name).is_dir() for name in DATA_NAMES},
                   'settings': {key: path.read_text(encoding='utf-8') if path.exists() else None
                                for key, (path, _) in files.items()},
                   'enabled_units': [unit.name for unit in (p['unit'], *update_units(p)) if unit_wants(unit).is_symlink()],
                   'swaps': {}}
    save_transaction(p, transaction, 'preparing')
    return transaction


def import_tree(source, target):
    """Copy a quiescent Docker volume without carrying over its access modes."""
    if not stat.S_ISDIR(source.lstat().st_mode):
        raise ValueError('Import requires a real directory')
    target.mkdir(mode=0o700)
    for entry in source.iterdir():
        destination = target / entry.name
        info = entry.lstat()
        if stat.S_ISDIR(info.st_mode):
            import_tree(entry, destination)
        elif stat.S_ISREG(info.st_mode):
            flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_BINARY', 0)
            with os.fdopen(os.open(entry, flags), 'rb') as src:
                if not os.path.samestat(info, os.fstat(src.fileno())):
                    raise ValueError('Import source changed during copy')
                with destination.open('xb') as dst:
                    destination.chmod(0o600)
                    shutil.copyfileobj(src, dst)
        else:
            raise ValueError(f'Unsupported link or special file in import: {entry.name}')


def stage_data(transaction, source, import_data=None):
    stage = Path(transaction['stage'])
    action = transaction['action']
    for name in DATA_NAMES:
        origin = source / name
        if name == 'data' and import_data is not None:
            import_tree(import_data, stage / name)
        elif origin.is_dir():
            skip_cache = name == 'data' and action in {'upgrade', 'restore'}
            def ignore(directory, entries):
                return EPHEMERAL_CACHE_FILES if skip_cache and Path(directory) == origin else ()
            shutil.copytree(origin, stage / name, symlinks=True, ignore=ignore)
        else:
            (stage / name).mkdir(mode=0o700)
    # Allocate mandatory files first. A cold cache must never prevent recovery.
    if action == 'upgrade' and import_data is None:
        for name in EPHEMERAL_CACHE_FILES:
            src, dst = source / 'data' / name, stage / 'data' / name
            try:
                info = src.lstat()
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(info.st_mode):
                raise ValueError('Invalid Redis cache file')
            try:
                os.link(src, dst)
            except OSError:
                try:
                    check_disk_space((stage, info.st_size))
                except ValueError:
                    print('Insufficient space for warm cache; starting cold', file=sys.stderr)
                else:
                    shutil.copy2(src, dst)
    fsync_tree(stage)


def publish_data(p, transaction):
    storage = p['storage']
    stage, displaced = Path(transaction['stage']), Path(transaction['displaced'])
    save_transaction(p, transaction, 'mutating')
    for name in DATA_NAMES:
        live = storage / name
        if transaction['originals'][name]:
            fsync_tree(live)
            transaction['swaps'][name] = 'displacing'
            save_transaction(p, transaction, 'mutating')
            durable_rename(live, displaced / name)
        transaction['swaps'][name] = 'replacing'
        save_transaction(p, transaction, 'mutating')
        durable_rename(stage / name, live)
        transaction['swaps'][name] = 'replaced'
        save_transaction(p, transaction, 'mutating')


def complete_transaction(p, transaction):
    displaced = Path(transaction['displaced'])
    if transaction['state'] == 'committed':
        pointer = p['home'] / 'rollback.json'
        if transaction['action'] == 'install':
            durable_unlink(pointer)
        else:
            for name in EPHEMERAL_CACHE_FILES:
                cached = displaced / 'data' / name
                try:
                    info = cached.lstat()
                except FileNotFoundError:
                    continue
                if stat.S_ISREG(info.st_mode):
                    durable_unlink(cached)
            atomic(pointer, json.dumps({'backup': str(displaced)}) + '\n')
    directories = [Path(transaction['stage'])]
    if transaction['state'] != 'committed' or transaction['action'] == 'install':
        directories.append(displaced)
    if transaction['state'] != 'committed' and transaction['action'] != 'restore':
        release = Path(transaction['target_release'])
        directories.append(release)
        durable_unlink(p['home'] / 'receipts' / (release.name + '.json'))
    for directory in directories:
        if directory.is_dir():
            shutil.rmtree(directory)
            fsync_dir(directory.parent)
    durable_unlink(p['home'] / 'transaction.json')


def restore_settings(p, transaction, *, boot):
    path_unit, _ = update_units(p)
    path_enabled = path_unit.name in transaction['enabled_units']
    if not boot and not path_enabled and path_unit.is_file():
        # The path unit orders before its worker. ExecStopPost may be
        # recovering this transaction while the worker is stopping.
        command(['systemctl', 'stop', '--no-block', path_unit.name])
    units = (p['unit'], *update_units(p))
    for unit in units:
        if unit.name not in transaction['enabled_units'] and unit_wants(unit).is_symlink():
            set_unit_enabled(unit, False)
    for key, (path, mode) in service_files(p, include_control=transaction['action'] != 'restore').items():
        previous = transaction['settings'][key]
        if previous is None:
            durable_unlink(path)
        else:
            atomic(path, previous, mode)
    for unit in units:
        if unit.name in transaction['enabled_units'] and not unit_wants(unit).is_symlink():
            set_unit_enabled(unit, True)
    command(['systemctl', 'daemon-reload'])
    if not boot and path_enabled:
        command(['systemctl', 'start', '--no-block', path_unit.name])


def recover_transaction(p, *, boot=False):
    """Replay the committed pointer or undo an interrupted change under install_lock."""
    journal = p['home'] / 'transaction.json'
    if journal.is_symlink():
        raise ValueError('Invalid native transaction journal path')
    if not journal.exists():
        return False
    transaction = json.loads(journal.read_text(encoding='utf-8'))
    state = transaction['state']
    if (transaction.get('schema_version') != 1 or transaction['action'] not in {'install', 'upgrade', 'restore'}
            or state not in {'preparing', 'stopping', 'mutating', 'reverted', 'committed'}):
        raise ValueError('Invalid native transaction journal')
    if state == 'mutating':
        if not boot and p['unit'].is_file():
            stop(p)
        storage = p['storage']
        stage, displaced = Path(transaction['stage']), Path(transaction['displaced'])
        # Directory presence is authoritative if power was lost between a
        # rename and its checkpoint. Each reverse rename can also be replayed.
        for name in reversed(DATA_NAMES):
            live, old, staged = storage / name, displaced / name, stage / name
            if transaction['originals'][name] and old.is_dir():
                if live.is_dir():
                    durable_rename(live, staged)
                durable_rename(old, live)
            elif not transaction['originals'][name] and live.is_dir() and not staged.exists():
                durable_rename(live, staged)
        current = p['home'] / 'current'
        if previous := transaction['previous_release']:
            if current.resolve() != Path(previous):
                switch(current, Path(previous))
        else:
            durable_unlink(current)
        restore_settings(p, transaction, boot=boot)
        save_transaction(p, transaction, 'reverted')
    if not boot and state in {'stopping', 'mutating', 'reverted'} and transaction['was_active']:
        command(['systemctl', 'reset-failed', p['name'] + '.service'], check=False, capture=True)
        command(['systemctl', 'start', p['name'] + '.service'])
        healthy(p)
    complete_transaction(p, transaction)
    return True


def recover_after_failure(p):
    try:
        recover_transaction(p)
    except Exception as error:
        print(f'Native recovery remains pending: {error}', file=sys.stderr)


def install(args, package):
    manifest = verify_package(package)
    p = paths(args.instance)
    with install_lock(p):
        recover_transaction(p)
        current = p['home'] / 'current'
        previous = current.resolve() if current.exists() else None
        was_active = is_active(p)
        incomplete_install = (previous is not None and not was_active and not p['ctl'].is_file()
                              and not (p['home'] / 'rollback.json').exists())
        old = None if incomplete_install else previous
        release = p['home'] / 'releases' / manifest['version']
        if old and json.loads((old / 'manifest.json').read_text())['version'] == manifest['version']:
            raise ValueError('This version is already active; use the installed control command')
        while release.exists() or release.is_symlink():
            release = release.with_name(manifest['version'] + '-retry-' + secrets.token_hex(8))

        values = DEFAULTS.copy()
        if p['config'].exists():
            values.update(read_env(p['config']))
        if args.config:
            values.update(read_env(args.config))
        validate_config(values)
        if not was_active:
            preflight_ports(values)
        if p['storage'].is_symlink():
            raise ValueError('Instance storage cannot be a symbolic link')
        data_source = p['storage'] / 'data'
        import_data = None
        if not old and args.import_data:
            source = Path(args.import_data)
            if source.is_symlink():
                raise ValueError('Import source cannot be a symbolic link')
            source = source.resolve(strict=True)
            storage = p['storage'].resolve()
            if source == storage or source in storage.parents or storage in source.parents:
                raise ValueError('Import source must be separate from instance storage')
            populated = data_source.is_dir() and any(data_source.iterdir())
            if not source.is_dir() or (populated and not incomplete_install):
                raise ValueError('Import requires a directory and an empty target data directory')
            if populated:
                print('Retaining data from the previous installation attempt.', file=sys.stderr)
            else:
                import_data = source
        wheel_bytes = 0
        for wheel in (package / 'wheels').glob('*.whl'):
            with zipfile.ZipFile(wheel) as archive:
                wheel_bytes += sum(item.file_size for item in archive.infolist())
        data_exclude = EPHEMERAL_CACHE_FILES if old and import_data is None else ()
        data_bytes = tree_size(import_data or data_source, exclude_top_files=data_exclude) + tree_size(p['storage'] / 'state')
        check_disk_space((p['home'], tree_size(package) + wheel_bytes), (p['storage'], data_bytes),
                         (tempfile.gettempdir(), wheel_bytes))

        transaction = begin_transaction(p, 'upgrade' if old else 'install', release, previous, was_active)
        try:
            configure_recovery(p)
            dependencies()
            durable_mkdir(p['config'].parent)
            durable_mkdir(p['storage'])
            if os.name == 'posix':
                p['storage'].chmod(0o700)
            durable_mkdir(release.parent, 0o755)
            release.mkdir(mode=0o755)
            shutil.copytree(package, release, dirs_exist_ok=True)
            # Build and verify the new runtime before stopping the active one.
            command([sys.executable, '-m', 'venv', str(release / 'venv')])
            command([str(release / 'venv/bin/python'), '-m', 'pip', 'install', '--no-index', '--require-hashes', '--only-binary=:all:',
                     '--find-links', str(release / 'wheels'),
                     '-r', str(release / 'requirements.lock.txt')])
            for name, arguments in (('redis-server', ['--version']), ('unbound', ['-V']), ('mosdns', ['version']), ('dnscrypt-proxy', ['-version'])):
                command([str(release / 'core' / name), *arguments], capture=True)
            filter_binary = release / 'components/mosdns-filter'
            if filter_binary.is_file():
                command([str(filter_binary), 'version'], capture=True)
            fsync_tree(release)
            fsync_dir(release.parent)
            installation_receipt(p, release, getattr(args, 'sha256', None))

            save_transaction(p, transaction, 'stopping')
            if previous or was_active:
                stop(p)
            check_disk_space((p['storage'],
                              tree_size(import_data or data_source, exclude_top_files=data_exclude)
                              + tree_size(p['storage'] / 'state')))
            displaced, stage = Path(transaction['displaced']), Path(transaction['stage'])
            durable_mkdir(displaced)
            durable_mkdir(stage)
            stage_data(transaction, p['storage'], import_data)
            publish_data(p, transaction)
            if old:
                record_backup(transaction)
            write_env(p['config'], values)
            atomic(p['unit'], service_unit(p, values), 0o644)
            switch(current, release)
            command(['systemctl', 'daemon-reload'])
            command(['systemctl', 'reset-failed', p['name'] + '.service'], check=False, capture=True)
            command(['systemctl', 'start', p['name'] + '.service'])
            result = healthy(p)
            configure_online_updater(p, release)
            ctl = '#!/bin/sh\nexec /usr/bin/python3 ' + shlex.quote(str(p['home'] / 'current/install.py')) + ' --instance ' + shlex.quote(args.instance) + ' "$@"\n'
            atomic(p['ctl'], ctl, 0o755)
            set_unit_enabled(p['unit'], True)
            command(['systemctl', 'daemon-reload'])
            save_transaction(p, transaction, 'committed')
            complete_transaction(p, transaction)
        except BaseException:
            recover_after_failure(p)
            raise

        try:
            _prune_unlocked(p, keep_backups=2, keep_releases=2)
        except (OSError, ValueError) as exc:
            print(f'Could not prune old backups and releases: {exc}', file=sys.stderr)
    print(json.dumps({'installed': manifest['version'], 'service': p['name'], 'config_file': str(p['config']),
                      'control': str(p['ctl']), 'rollback_backup': transaction['backup'], **result}))


def record_backup(transaction):
    directory = Path(transaction['displaced'])
    for name in DATA_NAMES:
        durable_mkdir(directory / name)
    for name, key, mode in (('service.env', 'config', 0o600), ('service.unit', 'unit', 0o644)):
        atomic(directory / name, transaction['settings'][key], mode)
    atomic(directory / 'release.json', json.dumps({'release': transaction['previous_release'],
                                                   'was_active': transaction['was_active']}))


def restore(p, backup, *, manual=False):
    # The caller holds install_lock, as for an upgrade.
    old = _rollback_reference(backup / 'release.json', 'release', (p['home'] / 'releases').resolve())
    current = p['home'] / 'current'
    prior = current.resolve(strict=True)
    candidate_env = (backup / 'service.env').read_text(encoding='utf-8')
    candidate_unit = (backup / 'service.unit').read_text(encoding='utf-8')
    for name in DATA_NAMES:
        if not (backup / name).is_dir() or (backup / name).is_symlink():
            raise ValueError(f'Rollback backup lacks a valid {name} directory')
    check_disk_space((p['home'], 0), (p['storage'], sum(
        tree_size(backup / name, exclude_top_files=EPHEMERAL_CACHE_FILES if name == 'data' else ())
        for name in DATA_NAMES)),
                     (tempfile.gettempdir(), 0))
    transaction = begin_transaction(p, 'restore', old, prior, manual and is_active(p), backup=backup)
    try:
        configure_recovery(p)
        durable_mkdir(Path(transaction['stage']))
        durable_mkdir(Path(transaction['displaced']))
        stage_data(transaction, backup)
        save_transaction(p, transaction, 'stopping')
        if manual:
            stop(p)
        publish_data(p, transaction)
        record_backup(transaction)
        atomic(p['config'], candidate_env, 0o600)
        atomic(p['unit'], candidate_unit, 0o644)
        switch(current, old)
        configure_online_updater(p, old)
        command(['systemctl', 'daemon-reload'])
        command(['systemctl', 'reset-failed', p['name'] + '.service'], check=False, capture=True)
        result = None
        if manual:
            command(['systemctl', 'start', p['name'] + '.service'])
            result = healthy(p)
        save_transaction(p, transaction, 'committed')
        complete_transaction(p, transaction)
        return result
    except BaseException:
        recover_after_failure(p)
        raise


def _retention_count(value):
    count = int(value)
    if not 0 <= count <= 100:
        raise argparse.ArgumentTypeError('expected an integer between 0 and 100')
    return count


def recover(p, *, boot):
    try:
        with install_lock(p):
            if boot and (p['home'] / 'transaction.json').exists() and is_active(p):
                # A live worker can run the startup check with DNS already
                # active. Its normal recovery path can stop and restart DNS.
                return
            pending = recover_transaction(p, boot=boot)
    except InstallBusy:
        if not boot:
            raise
        # A live installer started the main service for its readiness check.
        return
    if pending and boot:
        # An interrupted first upgrade may restore a worker predating
        # boot enablement. Its ExecStopPost can still reconcile the old job.
        _, worker_unit = update_units(p)
        status = p['storage'] / 'updates/status.json'
        if status.is_file() and worker_unit.is_file():
            command(['systemctl', 'start', '--no-block', worker_unit.name], check=False, capture=True)


def instance_module(p, relative):
    # lovestdnsctl is standalone. Load only the installed, read-only release.
    path = p['home'] / 'current/app' / relative
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def template_memory(p, api, raw):
    data = p['storage'] / 'data'
    env = {**DEFAULTS, **read_env(p['config'])}
    validate_config(env)
    custom = instance_module(p, 'runtime/custom_env.py')
    ceiling = int(env['MEMORY_MAX_MB'])
    env = api.effective_env(data, env, custom.parse_overrides)
    resources = instance_module(p, 'runtime/resources.py')
    # The caller's login session can belong to a different cgroup.
    pid = command(['systemctl', 'show', '-p', 'MainPID', '--value', p['name'] + '.service'],
                  capture=True, check=False).stdout.strip()
    membership = '/proc/' + pid + '/cgroup' if pid.isdigit() and pid != '0' else '/proc/self/cgroup'
    available = resources.memory_budget(limits=resources.cgroup_limits(membership=membership),
                                        ceiling_mb=ceiling)
    probe = instance_module(p, 'backend/runtime_client.py')
    prior = os.environ.get('SUITE_RUN_DIR')
    try:
        os.environ['SUITE_RUN_DIR'] = str(p['run'])
        sample = probe.snapshot()
    finally:
        if prior is None:
            os.environ.pop('SUITE_RUN_DIR', None)
        else:
            os.environ['SUITE_RUN_DIR'] = prior
    return api.redis_memory(raw, sample, env, available)


def templates(p, action='status', name=None, *, force=False, no_restart=False):
    api = instance_module(p, 'runtime/template_diagnostics.py')
    data, core = p['storage'] / 'data', p['home'] / 'current/core'
    if p['storage'].is_symlink():
        raise ValueError('Refusing symbolic-link storage directory')
    if action == 'status':
        entries = []
        for filename in api.TEMPLATE_NAMES:
            mode, raw, builtin = api.inspect(data, core, filename)
            item = {'name': filename, 'mode': mode}
            if mode == 'compatibility':
                item['semantic_diff'] = api.semantic_diff(builtin, raw)
                if filename == 'redis.conf':
                    memory = item['redis_memory'] = template_memory(p, api, raw)
                    item['target_mem4'] = f"{memory['target_maxmemory_bytes'] // api.MIB}mb"
            entries.append(item)
        return {'templates': entries}

    mode, raw, builtin = api.inspect(data, core, name)
    if action == 'diff':
        if mode != 'compatibility':
            return f'{name}: {mode} (no override)'
        signs = {'same': ' ', 'add': '+', 'remove': '-'}
        return '\n'.join(signs[row['kind']] + ' ' + row['text']
                         for row in api.semantic_diff(builtin, raw, preview=False)) or 'No substantive changes'
    if action != 'reset':
        raise ValueError('Unknown templates action')
    if mode != 'compatibility':
        return {'name': name, 'mode': mode, 'changed': False, 'message': '无需恢复，已使用内置模板或没有覆盖文件'}
    if name == 'redis.conf':
        memory = template_memory(p, api, raw)
        if memory['memory_risk'] and not force:
            budget = memory['recommended_budget_mb']
            redis_mb = memory.get('recommended_redis_maxmemory_mb')
            target = memory['target_maxmemory_bytes']
            reasons = []
            if target < (memory['current_maxmemory_bytes'] or 0):
                reasons.append('原模板的固定上限')
            if target * 100 < (memory['used_memory_bytes'] or 0) * 115:
                reasons.append('已用内存的 115%')
            if redis_mb and budget:
                advice = f"请先在 {p['config']} 中设置 REDIS_MAXMEMORY_MB=\"{redis_mb}\"（或提高 CACHE_BUDGET_MB 至 {budget}）。"
            elif redis_mb:
                advice = f"请先在 {p['config']} 中设置 REDIS_MAXMEMORY_MB=\"{redis_mb}\"。"
            elif budget:
                advice = f"请先在 {p['config']} 中提高 CACHE_BUDGET_MB 至 {budget}。"
            else:
                advice = ''
            raise ValueError(f"拒绝恢复：目标上限 {target // api.MIB} MiB 低于{'和'.join(reasons)}，可能导致大量缓存淘汰。"
                             f"{advice}请核对主机和服务内存余量、安全模式，并执行 templates status 后再试。"
                             "确认接受风险才可使用 --force。")
    backups = p['storage'] / 'backups'
    folder = backups / 'legacy-templates'
    for parent in (backups, folder):
        if parent.is_symlink():
            raise ValueError('Refusing symbolic-link backup directory')
    durable_mkdir(folder)
    backup = folder / (name + '.' + time.strftime('%Y%m%d-%H%M%S') + f'-{time.time_ns() % 10**9:09d}.bak')
    source = data / name
    if backup.exists() or backup.is_symlink() or api.read_file(source) != raw:
        raise ValueError('Template or backup changed, please retry')
    # Publish a durable private copy before removing the override. A crash
    # between operations leaves both files intact, even across mount points.
    atomic(backup, raw.decode('utf-8'))
    if api.read_file(source) != raw:
        raise ValueError('Template changed during backup, please retry')
    durable_unlink(source)
    result = {'name': name, 'changed': True, 'backup': str(backup), 'health': None, 'restarted': False}
    if not no_restart:
        try:
            command(['systemctl', 'restart', p['name'] + '.service'])
            result['restarted'] = True
            result['health'] = healthy(p)
        except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
            result['health'] = {'core_healthy': False, 'message': '重启或健康检查失败，请查看组件日志'}
            raise RuntimeError(json.dumps(result, ensure_ascii=False)) from exc
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--instance', default='')
    commands = parser.add_subparsers(dest='action', required=True)
    for name in ('install', 'upgrade'):
        mode = commands.add_parser(name)
        mode.add_argument('--config', type=Path)
        mode.add_argument('--import-data', type=Path)
        if name == 'upgrade':
            mode.add_argument('archive', type=Path)
            mode.add_argument('--sha256', required=True)
        else:
            mode.add_argument('--sha256', help=argparse.SUPPRESS)
    for name in ('status', 'health', 'start', 'stop', 'restart', 'logs', 'rollback', 'password'):
        commands.add_parser(name)
    commands.add_parser('recover').add_argument('--boot', action='store_true', help=argparse.SUPPRESS)
    template = commands.add_parser('templates', help='Inspect or archive compatibility templates')
    template.set_defaults(operation='status', filename=None, force=False, no_restart=False)
    actions = template.add_subparsers()
    actions.add_parser('status')
    for operation in ('diff', 'reset'):
        action = actions.add_parser(operation, allow_abbrev=False)
        action.set_defaults(operation=operation)
        action.add_argument('filename', choices=('redis.conf', 'unbound.conf', 'mosdns.yaml', 'dnscrypt.toml'))
        if operation == 'reset':
            action.add_argument('--force', action='store_true')
            action.add_argument('--no-restart', action='store_true')
    cleanup = commands.add_parser('prune', help='Remove unreferenced backups and releases')
    cleanup.add_argument('--keep-backups', type=_retention_count, default=2, help='Unreferenced backups to keep (default: 2)')
    cleanup.add_argument('--keep-releases', type=_retention_count, default=2, help='Unreferenced releases to keep (default: 2)')
    cleanup.add_argument('--dry-run', action='store_true', help='List paths and bytes without deleting them')
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error('Run as root or through sudo')
    p = paths(args.instance)
    if args.action == 'install':
        if args.sha256 is not None and not re.fullmatch(r'[a-f0-9]{64}', args.sha256):
            raise ValueError('Invalid installation archive digest')
        install(args, Path(__file__).resolve().parent)
    elif args.action == 'upgrade':
        with tempfile.TemporaryDirectory(prefix='lovestdns-upgrade-') as directory:
            install(args, unpack_upgrade(args.archive, args.sha256, Path(directory)))
    elif args.action == 'health':
        print(json.dumps(healthy(p, timeout=10)))
    elif args.action == 'templates':
        if args.operation == 'reset':
            with install_lock(p):
                result = templates(p, 'reset', args.filename, force=args.force, no_restart=args.no_restart)
        else:
            result = templates(p, args.operation, args.filename)
        print(result if isinstance(result, str) else json.dumps(result, ensure_ascii=False))
    elif args.action == 'prune':
        print(json.dumps(prune(p, keep_backups=args.keep_backups, keep_releases=args.keep_releases, dry_run=args.dry_run)))
    elif args.action == 'recover':
        recover(p, boot=args.boot)
    elif args.action == 'rollback':
        with install_lock(p):
            recover_transaction(p)
            backup = _rollback_reference(p['home'] / 'rollback.json', 'backup', (p['storage'] / 'backups').resolve())
            print(json.dumps(restore(p, backup, manual=True)))
    elif args.action == 'logs':
        command(['journalctl', '-u', p['name'] + '.service', '-n', '80', '--no-pager'])
    elif args.action == 'password':
        current = p['home'] / 'current'
        command([str(current / 'venv/bin/python'), str(current / 'app/backend/browser_auth.py'),
                 '--state-dir', str(p['storage'] / 'state')])
    else:
        if args.action in {'start', 'restart'}:
            command(['systemctl', 'reset-failed', p['name'] + '.service'], check=False, capture=True)
        command(['systemctl', args.action, p['name'] + '.service'])
        if args.action in {'start', 'restart'}:
            print(json.dumps(healthy(p)))


if __name__ == '__main__':
    try:
        main()
    except (ValueError, RuntimeError, OSError, subprocess.CalledProcessError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
