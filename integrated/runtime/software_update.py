"""Bounded, host-local protocol for the independent native update worker."""
from contextlib import contextmanager
import base64
import binascii
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from runtime.atomic_io import atomic_json

REPOSITORY = 'Lovest20018/LovestDNS'
ASSET = 'lovestdns-native-debian-amd64.tar.gz'
MAX_ARCHIVE = 256 * 1024 * 1024
UPLOAD_CHUNK_BYTES = 512 * 1024
UPLOAD_TTL = 3600
MAX_UPLOADS = 2
BUSY = {'queued', 'checking', 'downloading', 'verifying', 'installing'}
VERSION = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,119}')
DIGEST = re.compile(r'[a-f0-9]{64}')
UPLOAD_ID = re.compile(r'[a-f0-9]{32}')
SEMVER = re.compile(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)'
                    r'(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?'
                    r'(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?')
RELEASE_MESSAGES = {
    'newer': '发现可更新版本',
    'same': '当前版本已是所选通道的最新版本',
    'older': '当前版本高于所选通道的最新版本',
    'unknown': '暂无法比较版本，请在主机核对安装版本',
}


class UpdateError(ValueError):
    pass


class UpdateBusy(UpdateError):
    pass


def _version_precedence(version):
    if not isinstance(version, str) or len(version) > 120:
        return None
    match = SEMVER.fullmatch(version)
    if match is None:
        return None
    major, minor, patch, prerelease = match.groups()
    order = []
    for identifier in prerelease.split('.') if prerelease else ():
        if identifier.isdigit():
            if len(identifier) > 1 and identifier.startswith('0'):
                return None
            order.append((0, int(identifier)))
        else:
            order.append((1, identifier))
    return (int(major), int(minor), int(patch)), prerelease is None, tuple(order)


def release_relation(current, candidate):
    installed = _version_precedence(current)
    offered = _version_precedence(candidate)
    if installed is None or offered is None:
        return 'unknown'
    if offered == installed:
        return 'same'
    return 'newer' if offered > installed else 'older'


def require_upgrade(current, candidate):
    relation = release_relation(current, candidate)
    if relation != 'newer':
        raise UpdateError(RELEASE_MESSAGES[relation] + '。网页更新仅支持升级到较新的版本。')


def read_json(path, default=None):
    path = Path(path)
    if path.is_symlink():
        raise UpdateError('更新记录路径无效')
    try:
        with path.open('rb') as source:
            payload = source.read(64 * 1024 + 1)
    except FileNotFoundError:
        return default
    if len(payload) > 64 * 1024:
        raise UpdateError('更新记录超过大小限制')
    value = json.loads(payload)
    if not isinstance(value, dict):
        raise UpdateError('更新记录格式无效')
    return value


@contextmanager
def protocol_lock(root):
    path = Path(root) / 'request-lock.sqlite'
    if path.is_symlink():
        raise UpdateError('更新锁路径无效')
    db = sqlite3.connect(path, timeout=2)
    try:
        db.execute('CREATE TABLE IF NOT EXISTS guard (id INTEGER PRIMARY KEY)')
        db.execute('BEGIN IMMEDIATE')
        yield
        db.commit()
    except sqlite3.OperationalError as exc:
        raise UpdateBusy('已有更新操作进行中，请稍后重新读取状态') from exc
    finally:
        db.close()


def supported(root):
    root = Path(root)
    if not root.is_dir() or root.is_symlink():
        return False
    return (read_json(root / 'protocol.json', {}) or {}).get('schema_version') == 1


def reconcile_status(root):
    """Read and repair queued status while holding protocol_lock."""
    root = Path(root)
    value = read_json(root / 'status.json', {})
    if value.get('phase') == 'queued':
        # The worker moves to checking before removing the request. A missing
        # request here means publication was interrupted before it could claim.
        try:
            (root / 'request.json').lstat()
        except FileNotFoundError:
            value.update(phase='failed', message='更新任务提交中断，请重试', finished_at=time.time())
            atomic_json(root / 'status.json', value)
    return value


def read_status(root):
    root = Path(root)
    value = read_json(root / 'status.json', {})
    if value.get('phase') == 'queued':
        with protocol_lock(root):
            return reconcile_status(root)
    return value


def status(root, current_version, *, locked=False):
    value = reconcile_status(root) if locked else read_status(root)
    release = value.get('release')
    relation = release_relation(current_version, release.get('version')) if isinstance(release, dict) else None
    if value.get('phase') == 'ready' and relation is not None:
        # Re-evaluate checks retained from before a host-side upgrade.
        value['message'] = RELEASE_MESSAGES[relation]
    return {'schema_version': 1, 'supported': True, 'phase': 'idle', 'job_id': None, 'action': None,
            'release': None, 'checked_at': None, 'message': '', **value,
            'current_version': current_version, 'release_relation': relation}


def queue(root, body, current_version):
    root = Path(root)
    if not supported(root):
        raise UpdateError('当前安装尚未启用网页更新，请先用安装包升级一次')
    if not isinstance(body, dict) or body.get('action') not in {'check', 'apply'}:
        raise UpdateError('更新操作无效')
    action = body['action']
    fields = {'action'} if action == 'check' else {'action', 'version', 'archive_sha256'}
    if set(body) != fields:
        raise UpdateError('更新参数无效')
    with protocol_lock(root):
        previous = status(root, current_version, locked=True)
        if previous['phase'] in BUSY or (root / 'request.json').exists():
            raise UpdateBusy('已有更新操作进行中，请等待完成')
        if action == 'apply':
            release = previous.get('release') or {}
            if (not isinstance(body['version'], str) or not VERSION.fullmatch(body['version'])
                    or not isinstance(body['archive_sha256'], str) or not DIGEST.fullmatch(body['archive_sha256'])
                    or release.get('version') != body['version']
                    or release.get('archive_sha256') != body['archive_sha256']
                    or not previous.get('checked_at')
                    or time.time() - previous['checked_at'] > 3600):
                raise UpdateError('请先重新检查更新，再确认已校验的新版本')
            require_upgrade(current_version, body['version'])
        job = {'job_id': secrets.token_hex(16), 'action': action, 'created_at': time.time(),
               'previous_version': current_version}
        if action == 'apply':
            job.update(version=body['version'], archive_sha256=body['archive_sha256'])
        queued = {'current_version': current_version, 'schema_version': 1, 'supported': True,
                  **job, 'phase': 'queued', 'finished_at': None,
                  'message': '等待主机检查更新' if action == 'check' else '更新任务已提交，正在准备'}
        # Publish status before waking the worker. If the producer exits before
        # writing the request, the next reader or submitter repairs the status.
        atomic_json(root / 'status.json', queued)
        atomic_json(root / 'request.json', job)
        return queued


def _upload_dir(root, upload_id):
    if not isinstance(upload_id, str) or not UPLOAD_ID.fullmatch(upload_id):
        raise UpdateError('上传编号无效')
    uploads = Path(root) / 'uploads'
    if uploads.is_symlink():
        raise UpdateError('上传目录路径无效')
    target = uploads / upload_id
    if target.is_symlink():
        raise UpdateError('上传目录路径无效')
    return uploads, target


def _upload_meta(target, upload_id):
    meta_path = target / 'metadata.json'
    value = read_json(meta_path)
    if not value or value.get('id') != upload_id:
        raise UpdateError('上传会话已失效，请重新选择文件上传')
    return value


def upload_clear(root, upload_id):
    _, target = _upload_dir(root, upload_id)
    if not target.exists():
        return
    for name in ('package.tar.gz', 'metadata.json'):
        path = target / name
        if path.is_symlink():
            raise UpdateError('上传文件路径无效')
        path.unlink(missing_ok=True)
    try:
        target.rmdir()
    except OSError:
        pass


def upload_begin(root, body, current_version):
    root = Path(root)
    if not supported(root):
        raise UpdateError('当前安装尚未启用网页更新，请先用安装包升级一次')
    if not isinstance(body, dict) or set(body) != {'operation', 'id', 'sha256', 'size'}:
        raise UpdateError('上传参数无效')
    upload_id, digest, size = body.get('id'), body.get('sha256'), body.get('size')
    if (not isinstance(digest, str) or not DIGEST.fullmatch(digest)
            or type(size) is not int or not 0 < size <= MAX_ARCHIVE):
        raise UpdateError('安装包大小或 SHA-256 格式无效')
    uploads, target = _upload_dir(root, upload_id)
    with protocol_lock(root):
        previous = status(root, current_version, locked=True)
        if previous['phase'] in BUSY or (root / 'request.json').exists():
            raise UpdateBusy('已有更新操作进行中，请等待完成')
        uploads.mkdir(parents=True, exist_ok=True, mode=0o700)
        if target.exists():
            meta = _upload_meta(target, upload_id)
            if meta.get('sha256') != digest or meta.get('size') != size or meta.get('ready'):
                raise UpdateError('上传会话冲突，请重新选择文件上传')
            pkg = target / 'package.tar.gz'
            if pkg.is_symlink() or not pkg.is_file():
                raise UpdateError('上传文件状态异常，请重新上传')
            return {'id': upload_id, 'received': pkg.stat().st_size, 'chunk_bytes': UPLOAD_CHUNK_BYTES}
        active = reserved = 0
        now = time.time()
        for child in list(uploads.iterdir()):
            if child.is_symlink() or not child.is_dir() or not UPLOAD_ID.fullmatch(child.name):
                continue
            try:
                meta = _upload_meta(child, child.name)
            except UpdateError:
                upload_clear(root, child.name)
                continue
            if now - float(meta.get('created_at', 0)) > UPLOAD_TTL:
                upload_clear(root, child.name)
            else:
                active += 1
                package = child / 'package.tar.gz'
                received = package.lstat().st_size if package.exists() else 0
                reserved += max(0, meta['size'] - received)
        if active >= MAX_UPLOADS:
            raise UpdateBusy('已有未完成的上传会话，请稍后重试')
        if shutil.disk_usage(uploads).free < reserved + size * 2 + 384 * 1024 * 1024:
            raise UpdateError('磁盘可用空间不足，无法接收本地安装包')
        target.mkdir(mode=0o700)
        try:
            pkg = target / 'package.tar.gz'
            fd = os.open(pkg, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.close(fd)
            atomic_json(target / 'metadata.json', {
                'id': upload_id, 'sha256': digest, 'size': size,
                'created_at': now, 'ready': False,
            })
        except Exception:
            upload_clear(root, upload_id)
            raise
        return {'id': upload_id, 'received': 0, 'chunk_bytes': UPLOAD_CHUNK_BYTES}


def _require_upload_idle(root):
    if reconcile_status(root).get('phase') in BUSY or (root / 'request.json').exists():
        raise UpdateBusy('已有更新操作进行中，请等待完成')


def upload_chunk(root, body):
    root = Path(root)
    if not supported(root):
        raise UpdateError('当前安装尚未启用网页更新，请先用安装包升级一次')
    if not isinstance(body, dict) or set(body) != {'operation', 'id', 'offset', 'data'}:
        raise UpdateError('上传分片参数无效')
    upload_id, offset, encoded = body.get('id'), body.get('offset'), body.get('data')
    max_encoded = 4 * ((UPLOAD_CHUNK_BYTES + 2) // 3)
    if (type(offset) is not int or offset < 0
            or not isinstance(encoded, str) or not 0 < len(encoded) <= max_encoded):
        raise UpdateError('上传分片数据无效')
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        raise UpdateError('上传分片编码无效') from None
    if not 0 < len(raw) <= UPLOAD_CHUNK_BYTES:
        raise UpdateError('上传分片长度无效')
    _, target = _upload_dir(root, upload_id)
    with protocol_lock(root):
        _require_upload_idle(root)
        meta = _upload_meta(target, upload_id)
        if meta.get('ready') or offset + len(raw) > meta['size']:
            raise UpdateError('上传分片超出声明大小或已提交')
        pkg = target / 'package.tar.gz'
        if pkg.is_symlink() or not pkg.is_file():
            raise UpdateError('上传会话已失效，请重新选择文件上传')
        received = pkg.stat().st_size
        with pkg.open('r+b') as stream:
            if offset < received:
                stream.seek(offset)
                if offset + len(raw) > received or stream.read(len(raw)) != raw:
                    raise UpdateError('上传分片偏移不一致，请重新上传')
            elif offset == received:
                stream.seek(offset)
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
                received += len(raw)
            else:
                raise UpdateError('上传分片顺序异常，请重新上传')
        return {'id': upload_id, 'received': received}


def upload_cancel(root, body):
    root = Path(root)
    if not isinstance(body, dict) or set(body) != {'operation', 'id'}:
        raise UpdateError('取消上传参数无效')
    upload_id = body.get('id')
    _, target = _upload_dir(root, upload_id)
    with protocol_lock(root):
        _require_upload_idle(root)
        if target.exists() and _upload_meta(target, upload_id).get('ready'):
            raise UpdateBusy('安装包已提交，请读取更新状态')
        upload_clear(root, upload_id)
    return {'status': 'cancelled', 'id': upload_id}


def upload_commit(root, body, current_version):
    root = Path(root)
    if not supported(root):
        raise UpdateError('当前安装尚未启用网页更新，请先用安装包升级一次')
    if not isinstance(body, dict) or set(body) != {'operation', 'id'}:
        raise UpdateError('提交上传参数无效')
    upload_id = body.get('id')
    _, target = _upload_dir(root, upload_id)
    with protocol_lock(root):
        previous = status(root, current_version, locked=True)
        if previous['phase'] in BUSY or (root / 'request.json').exists():
            raise UpdateBusy('已有更新操作进行中，请等待完成')
        meta = _upload_meta(target, upload_id)
        if meta.get('ready'):
            raise UpdateError('该上传会话已提交，请勿重复提交')
        pkg = target / 'package.tar.gz'
        if pkg.is_symlink() or not pkg.is_file():
            raise UpdateError('上传文件缺失，请重新选择文件上传')
        if pkg.stat().st_size != meta['size']:
            raise UpdateError('安装包上传未完成，请重新上传')
        with pkg.open('rb') as stream:
            digest = hashlib.sha256()
            for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                digest.update(chunk)
            actual = digest.hexdigest()
        if actual != meta['sha256']:
            upload_clear(root, upload_id)
            raise UpdateError('安装包 SHA-256 与输入的校验值不一致，已拒绝安装')
        meta['ready'] = True
        atomic_json(target / 'metadata.json', meta)
        job = {
            'job_id': secrets.token_hex(16),
            'action': 'apply-local',
            'created_at': time.time(),
            'previous_version': current_version,
            'upload_id': upload_id,
            'archive_sha256': meta['sha256'],
        }
        queued = {'current_version': current_version, 'schema_version': 1, 'supported': True,
                  **job, 'phase': 'queued', 'finished_at': None,
                  'message': '本地安装包已上传校验，正在准备安装'}
        atomic_json(root / 'status.json', queued)
        atomic_json(root / 'request.json', job)
        return queued


class GitHubRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, newurl):
        target = urllib.parse.urlsplit(newurl)
        if (target.scheme != 'https' or target.hostname not in {
                'api.github.com', 'github.com', 'release-assets.githubusercontent.com',
                'objects.githubusercontent.com'} or target.port not in {None, 443}
                or target.username or target.password):
            raise UpdateError('GitHub 下载重定向地址无效')
        return super().redirect_request(request, fp, code, message, headers, newurl)


def public_bytes(url, limit, *, opener=None):
    parsed = urllib.parse.urlsplit(url)
    if (parsed.scheme != 'https' or parsed.hostname not in {'api.github.com', 'github.com'}
            or parsed.port not in {None, 443} or parsed.username or parsed.password):
        raise UpdateError('更新来源地址无效')
    request = urllib.request.Request(url, headers={'User-Agent': 'LovestDNS-native-updater',
        'Accept': 'application/vnd.github+json' if parsed.hostname == 'api.github.com' else 'application/octet-stream'})
    try:
        transport = opener or urllib.request.build_opener(urllib.request.ProxyHandler({}), GitHubRedirect())
        deadline = time.monotonic() + 60
        with transport.open(request, timeout=20) as response:
            data = bytearray()
            while True:
                chunk = response.read1(min(64 * 1024, limit + 1 - len(data)))
                if time.monotonic() > deadline:
                    raise TimeoutError('Update metadata deadline exceeded')
                data.extend(chunk)
                if not chunk or len(data) > limit:
                    break
    except (OSError, urllib.error.URLError, http.client.HTTPException) as exc:
        raise UpdateError('无法从 GitHub 获取更新，请检查更新专用代理或主机网络后重试') from exc
    if len(data) > limit:
        raise UpdateError('GitHub 更新信息超过大小限制')
    return bytes(data)


def release_summary(value):
    if not isinstance(value, dict) or value.get('draft') is not False:
        return None
    tag = value.get('tag_name')
    version = tag[1:] if isinstance(tag, str) and tag.startswith('v') else ''
    if not VERSION.fullmatch(version) or not isinstance(value.get('published_at'), str):
        return None
    assets = value.get('assets')
    if not isinstance(assets, list):
        return None
    base = f'https://github.com/{REPOSITORY}/releases/download/{tag}/'
    selected = {}
    for name in (ASSET, ASSET + '.sha256'):
        matches = [item for item in assets if isinstance(item, dict) and item.get('name') == name]
        if len(matches) != 1:
            return None
        asset = matches[0]
        size = asset.get('size')
        if (asset.get('browser_download_url') != base + name or type(size) is not int
                or not 0 < size <= (MAX_ARCHIVE if name == ASSET else 4096)):
            return None
        selected[name] = asset
    return {'version': version, 'prerelease': value.get('prerelease') is True,
            'published_at': value['published_at'], 'url': f'https://github.com/{REPOSITORY}/releases/tag/{tag}',
            'notes': str(value.get('body') or '')[:6000], 'archive_bytes': selected[ASSET]['size'],
            'github_digest': selected[ASSET].get('digest')}


def checked_release(version=None, *, opener=None, channel='stable'):
    if channel not in {'stable', 'preview'}:
        raise UpdateError('更新通道无效')
    def fetch(url, limit):
        return public_bytes(url, limit, **({'opener': opener} if opener is not None else {}))
    api = f'https://api.github.com/repos/{REPOSITORY}/releases'
    if version is not None:
        if not isinstance(version, str) or not VERSION.fullmatch(version):
            raise UpdateError('更新版本无效')
        candidates = [json.loads(fetch(api + '/tags/v' + version, 1024 * 1024))]
    elif channel == 'stable':
        candidates = [json.loads(fetch(api + '/latest', 1024 * 1024))]
    else:
        candidates = json.loads(fetch(api + '?per_page=20', 4 * 1024 * 1024))
        if not isinstance(candidates, list):
            raise UpdateError('GitHub 版本列表格式无效')
    releases = [release for candidate in candidates if (release := release_summary(candidate))]
    if channel == 'stable':
        releases = [release for release in releases if not release['prerelease']]
    if version is not None:
        releases = [release for release in releases if release['version'] == version]
    else:
        releases = [release for release in releases if _version_precedence(release['version']) is not None]
    if not releases:
        raise UpdateError('未找到完整发布的正式版 Debian amd64 原生安装包' if channel == 'stable'
                          else '未找到完整发布的 Debian amd64 原生安装包')
    # Explicit version requests identify one tag. Automatic checks order only
    # comparable releases by SemVer, irrespective of their publication dates.
    release = releases[0] if version is not None else max(releases, key=lambda item: _version_precedence(item['version']))
    url = f'https://github.com/{REPOSITORY}/releases/download/v{release["version"]}/{ASSET}.sha256'
    checksum = fetch(url, 4096).decode('ascii').strip()
    match = re.fullmatch(r'([a-f0-9]{64})  ' + re.escape(ASSET), checksum)
    if not match:
        raise UpdateError('发行版 SHA-256 文件格式无效')
    digest = match[1]
    if release['github_digest'] not in {None, 'sha256:' + digest}:
        raise UpdateError('GitHub 安装包摘要与校验文件不一致')
    return {key: value for key, value in release.items() if key != 'github_digest'} | {'archive_sha256': digest}
