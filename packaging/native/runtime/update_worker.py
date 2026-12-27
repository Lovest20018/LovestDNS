"""Run one verified release update outside the DNS/Web service's cgroup."""
import argparse
import importlib.util
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time

from native import release_download
from runtime.locking import maintenance_lock
from runtime import software_update as protocol
from runtime import update_network


def installed_version(home):
    return json.loads((Path(home) / 'current/manifest.json').read_text())['version']


def change(root, value, phase, message, **extra):
    value.update(phase=phase, message=message, updated_at=time.time(), **extra)
    with protocol.protocol_lock(root):
        protocol.atomic_json(root / 'status.json', value)


def claim(root):
    with protocol.protocol_lock(root):
        request = root / 'request.json'
        try:
            job = protocol.read_json(request)
            value = protocol.read_json(root / 'status.json', {})
        except (ValueError, OSError):
            if request.exists() or request.is_symlink():
                request.replace(root / 'rejected-request.json')
            protocol.atomic_json(root / 'status.json', {'phase': 'failed', 'action': None,
                'message': '主机更新记录损坏，未执行安装；请核对后重新检查更新', 'finished_at': time.time()})
            return None
        if job is None:
            return None
        if (isinstance(value.get('job_id'), str) and job.get('job_id') == value['job_id']
                and value.get('phase') in protocol.BUSY - {'queued'}):
            # The BUSY status became durable before removal of this request.
            # After a crash the same request must never be executed again.
            request.unlink()
            return None
        action = job.get('action')
        fields = {'job_id', 'action', 'created_at', 'previous_version'}
        if action == 'apply':
            fields |= {'version', 'archive_sha256'}
        elif action == 'apply-local':
            fields |= {'upload_id', 'archive_sha256'}
        if (set(job) != fields or action not in {'check', 'apply', 'apply-local'}
                or not isinstance(job.get('job_id'), str)
                or not re.fullmatch(r'[a-f0-9]{32}', job['job_id'])
                or not isinstance(job.get('previous_version'), str)
                or not protocol.VERSION.fullmatch(job['previous_version'])
                or (action == 'apply-local' and (not isinstance(job.get('upload_id'), str)
                    or not protocol.UPLOAD_ID.fullmatch(job['upload_id'])
                    or not isinstance(job.get('archive_sha256'), str)
                    or not protocol.DIGEST.fullmatch(job['archive_sha256'])))
                or value.get('job_id') != job['job_id'] or value.get('phase') != 'queued'):
            request.replace(root / 'rejected-request.json')
            protocol.atomic_json(root / 'status.json', {'phase': 'failed', 'action': None,
                'message': '主机更新任务记录不一致，未执行安装；请重新检查更新', 'finished_at': time.time()})
            return None
        phase = 'verifying' if action == 'apply-local' else 'checking'
        msg = '正在校验本地安装包与包内文件，DNS 继续运行' if action == 'apply-local' else '正在检查官方发行版'
        value.update(phase=phase, message=msg, started_at=time.time())
        protocol.atomic_json(root / 'status.json', value)
        (root / 'request.json').unlink()
        return value


def load_installer(path):
    spec = importlib.util.spec_from_file_location('native_host_installer', path)
    installer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(installer)
    return installer


def healthy_current(p, timeout=10):
    installer = load_installer(p['home'] / 'current/install.py')
    installer.healthy(p, timeout=timeout)
    return True


def recover_installer(p):
    if (p['home'] / 'transaction.json').exists():
        script = p['home'] / 'recover.py'
        instance = p['name'].removeprefix('lovestdns').removeprefix('-')
        subprocess.run([sys.executable, str(script), '--instance', instance, 'recover'], check=True)


def confirmed(p, value, timeout=10):
    digest = value.get('archive_sha256')
    if not isinstance(digest, str) or not protocol.DIGEST.fullmatch(digest) or installed_version(p['home']) != value.get('version'):
        return False
    current = (p['home'] / 'current').resolve()
    receipt = protocol.read_json(p['home'] / 'receipts' / (current.name + '.json'), {})
    return receipt.get('archive_sha256') == digest and healthy_current(p, timeout)


def apply(root, p, value, instance, *, opener, channel='stable'):
    if (not isinstance(value.get('version'), str) or not protocol.VERSION.fullmatch(value['version'])
            or not isinstance(value.get('archive_sha256'), str)
            or not protocol.DIGEST.fullmatch(value['archive_sha256'])):
        raise protocol.UpdateError('待更新版本或摘要无效')
    recover_installer(p)
    previous = installed_version(p['home'])
    if previous != value['previous_version']:
        raise protocol.UpdateError('当前安装版本已变化，请重新检查更新')
    protocol.require_upgrade(previous, value['version'])
    release = protocol.checked_release(value['version'], opener=opener, channel=channel)
    if release['archive_sha256'] != value['archive_sha256']:
        raise protocol.UpdateError('发行版摘要在确认后发生变化，请重新检查更新')
    if shutil.disk_usage(root).free < release['archive_bytes'] * 2 + 384 * 1024 * 1024:
        raise protocol.UpdateError('磁盘可用空间不足，尚未下载或停止 DNS 服务')
    change(root, value, 'downloading', '正在下载官方安装包，DNS 继续运行')
    with tempfile.TemporaryDirectory(prefix='work-', dir=root) as temporary:
        work = Path(temporary)
        last_update = 0.0

        def progress(size, attempt):
            nonlocal last_update
            now = time.monotonic()
            if now - last_update >= 3:
                last_update = now
                percent = min(100, size * 100 // release['archive_bytes'])
                change(root, value, 'downloading', f'正在下载安装包 {percent}%（第 {attempt} 次尝试）')

        try:
            archive, digest = release_download.download(value['version'], work, opener=opener, progress=progress)
        except InterruptedError:
            raise
        except (OSError, http.client.HTTPException) as exc:
            raise protocol.UpdateError(f'下载安装包或校验文件失败（{type(exc).__name__}），请检查网络、代理和磁盘') from exc
        if digest != value['archive_sha256'] or archive.stat().st_size != release['archive_bytes']:
            raise protocol.UpdateError('下载文件与已确认的发行版不一致，未开始安装')
        change(root, value, 'verifying', '正在校验安装包与包内文件，DNS 继续运行')
        package = release_download.unpack(archive, digest, work / 'payload')
        manifest = json.loads((package / 'manifest.json').read_text())
        if manifest.get('version') != value['version'] or manifest.get('installation_receipt_v1') is not True:
            raise protocol.UpdateError('安装包版本或安装收据协议不匹配，未开始安装')
        # Hold all maintenance domains through backup and install. The full
        # guard acquires them in the same order as the service workers.
        with maintenance_lock(p['storage'] / 'state', timeout=30):
            if installed_version(p['home']) != previous:
                raise protocol.UpdateError('当前安装版本已变化，请重新检查更新')
            change(root, value, 'installing', '正在备份并升级，DNS 和网页会短暂重启')
            log = root / ('install-' + value['job_id'] + '.log')
            with log.open('xb') as output:
                subprocess.run(release_download.installer_command(package, archive, digest, instance),
                               stdout=output, stderr=subprocess.STDOUT, check=True)
        if not confirmed(p, value):
            raise protocol.UpdateError('安装后未能确认新版本的健康状态和摘要收据，请检查主机')
    change(root, value, 'succeeded', '更新完成，DNS 与网页服务已通过健康检查',
           installed_version=value['version'], finished_at=time.time(), healthy=True)


def apply_local(root, p, value, instance):
    upload_id = value.get('upload_id')
    digest = value.get('archive_sha256')
    if (not isinstance(upload_id, str) or not protocol.UPLOAD_ID.fullmatch(upload_id)
            or not isinstance(digest, str) or not protocol.DIGEST.fullmatch(digest)):
        raise protocol.UpdateError('本地安装包参数无效')
    try:
        recover_installer(p)
        previous = installed_version(p['home'])
        if previous != value['previous_version']:
            raise protocol.UpdateError('当前安装版本已变化，请重新上传安装包')
        staged = root / 'uploads' / upload_id / 'package.tar.gz'
        if staged.is_symlink() or not staged.is_file():
            raise protocol.UpdateError('本地安装包文件缺失或已过期，请重新上传')
        size = staged.stat().st_size
        if not 0 < size <= protocol.MAX_ARCHIVE:
            raise protocol.UpdateError('本地安装包超出允许大小，未开始安装')
        if shutil.disk_usage(root).free < size * 2 + 384 * 1024 * 1024:
            raise protocol.UpdateError('磁盘可用空间不足，尚未停止 DNS 服务')
        with tempfile.TemporaryDirectory(prefix='work-', dir=root) as temporary:
            work = Path(temporary)
            archive = work / protocol.ASSET
            shutil.copyfile(staged, archive)
            change(root, value, 'verifying', '正在校验本地安装包与包内文件，DNS 继续运行')
            try:
                package = release_download.unpack(archive, digest, work / 'payload')
            except (ValueError, OSError) as exc:
                raise protocol.UpdateError('本地安装包校验未通过，未开始安装') from exc
            manifest = json.loads((package / 'manifest.json').read_text())
            target_version = manifest.get('version')
            if (not isinstance(target_version, str) or not protocol.VERSION.fullmatch(target_version)
                    or manifest.get('installation_receipt_v1') is not True):
                raise protocol.UpdateError('安装包版本或安装收据协议无效，未开始安装')
            protocol.require_upgrade(previous, target_version)
            change(root, value, 'verifying', f'校验通过，准备升级到 {target_version}', version=target_version)
            with maintenance_lock(p['storage'] / 'state', timeout=30):
                if installed_version(p['home']) != previous:
                    raise protocol.UpdateError('当前安装版本已变化，请重新上传安装包')
                change(root, value, 'installing', f'正在备份并安装本地包 {target_version}，DNS 和网页会短暂重启')
                log = root / ('install-' + value['job_id'] + '.log')
                with log.open('xb') as output:
                    subprocess.run(release_download.installer_command(package, archive, digest, instance),
                                   stdout=output, stderr=subprocess.STDOUT, check=True)
            if not confirmed(p, value):
                raise protocol.UpdateError('安装后未能确认新版本的健康状态和摘要收据，请检查主机')
        change(root, value, 'succeeded', f'本地安装包 {target_version} 更新完成，DNS 与网页服务已通过健康检查',
               installed_version=target_version, finished_at=time.time(), healthy=True)
    finally:
        with protocol.protocol_lock(root):
            protocol.upload_clear(root, upload_id)


def fail(root, p, value, message, *, timeout=10):
    current, healthy = None, False
    try:
        current = installed_version(p['home'])
        healthy = healthy_current(p, timeout)
    except Exception:
        pass
    is_install = value.get('action') in {'apply', 'apply-local'}
    recovered = is_install and current == value.get('previous_version') and healthy
    if recovered:
        message += '；原版本仍在正常运行'
    elif is_install and not healthy:
        message += '；服务健康状态未通过，请在主机检查或回退'
    change(root, value, 'failed', message, installed_version=current, healthy=healthy,
           previous_version_healthy=recovered, finished_at=time.time())


def run(p, instance):
    root = p['storage'] / 'updates'
    for work in root.glob('work-*'):
        if work.is_dir() and not work.is_symlink():
            shutil.rmtree(work)
    # Boot recovery is ordered by systemd. Runtime recovery must restart DNS
    # even for a check-only invocation or an interrupted manual upgrade.
    value = claim(root)
    if value is None:
        # A boot invocation can have no request because a previous worker
        # already claimed it. systemd only runs one worker for this instance.
        if protocol.read_status(root).get('phase') not in protocol.BUSY:
            recover_installer(p)
        recover(p)
        return
    try:
        if value['action'] == 'check':
            recover_installer(p)
        if value['action'] == 'apply-local':
            apply_local(root, p, value, instance)
        else:
            profile = update_network.load(root)
            transport = update_network.opener(profile)
            if value['action'] == 'check':
                release = protocol.checked_release(opener=transport, channel=profile['channel'])
                current = installed_version(p['home'])
                relation = protocol.release_relation(current, release['version'])
                change(root, value, 'ready', protocol.RELEASE_MESSAGES[relation],
                       release=release, checked_at=time.time(), finished_at=time.time())
            else:
                apply(root, p, value, instance, opener=transport, channel=profile['channel'])
    except InterruptedError:
        # ExecStopPost recovers after the child and its process group exit.
        raise
    except Exception as exc:
        if value['action'] in {'apply', 'apply-local'} and (p['home'] / 'transaction.json').exists():
            recover(p)
            return
        message = str(exc) if isinstance(exc, protocol.UpdateError) else (
            '检查更新失败，请稍后重试' if value['action'] == 'check' else '更新未完成，请核对结果后重试')
        phase = value.get('phase')
        fail(root, p, value, message)
        print(f"Native update failed: phase={phase} error={type(exc).__name__}", file=sys.stderr)
    finally:
        # Keep a bounded set of private installer logs; downloaded packages are
        # temporary and do not accumulate alongside rollback backups.
        logs = sorted(root.glob('install-*.log'), key=lambda path: path.stat().st_mtime, reverse=True)
        for path in logs[5:]:
            path.unlink()


def recover(p):
    root = p['storage'] / 'updates'
    value = protocol.read_status(root)
    if value.get('phase') not in protocol.BUSY - {'queued'}:
        return
    timeout = 240 if value.get('phase') == 'installing' else 10
    if value.get('action') in {'apply', 'apply-local'}:
        try:
            recover_installer(p)
            if confirmed(p, value, timeout=240):
                change(root, value, 'succeeded', '更新进程已结束，新版本与健康状态已重新确认',
                       installed_version=value['version'], healthy=True, finished_at=time.time())
                return
        except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
            print('Native update recovery: ' + type(exc).__name__, file=sys.stderr)
            timeout = 10
        finally:
            upload_id = value.get('upload_id')
            if value.get('action') == 'apply-local' and isinstance(upload_id, str) and protocol.UPLOAD_ID.fullmatch(upload_id):
                with protocol.protocol_lock(root):
                    protocol.upload_clear(root, upload_id)
    fail(root, p, value, '主机更新进程中断，未自动重复执行',
         timeout=timeout)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--instance', default='')
    parser.add_argument('--recover', action='store_true')
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error('Run through the installed systemd update service')
    os.umask(0o077)
    home = Path(__file__).resolve().parents[2]
    p = load_installer(home / 'install.py').paths(args.instance)
    root = p['storage'] / 'updates'
    if not protocol.supported(root) and not (args.recover and root.is_dir() and not root.is_symlink()):
        raise SystemExit('Native update protocol is not installed')
    def interrupted(_signal, _frame):
        raise InterruptedError('Update service interrupted')
    signal.signal(signal.SIGTERM, interrupted)
    recover(p) if args.recover else run(p, args.instance)


if __name__ == '__main__':
    main()
