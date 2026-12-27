"""Restart only the fixed DNS components; keep Web, collector and task worker alive."""
from contextlib import ExitStack
import time
import xmlrpc.client

from native.environment import validate
from native import rule_journal
from runtime.component import read_overrides, wait_redis, has_port
from runtime.locking import CONFIG_FILES, CORE_RELOAD, DNS_FILTER, REDIS_SNAPSHOT, maintenance_locks
from runtime.maintenance import ActionFailed
from native.backup import create as create_runtime_backup
from runtime.observer import UnixTransport, UnixHTTPConnection

ORDER = ('redis', 'unbound-raw', 'dnscrypt', 'dnscrypt-socks', 'unbound-forward', 'mosdns', 'watcher', 'cron', 'updater')
ACTIVE = {'RUNNING', 'STARTING', 'BACKOFF'}


class ControlConnection(UnixHTTPConnection):
    def connect(self):
        super().connect()
        self.sock.settimeout(150)


class ControlTransport(UnixTransport):
    def make_connection(self, host):
        return ControlConnection(host)


def control(action, name):
    if action not in {'start', 'stop'} or name not in {*ORDER, 'bootstrap'}:
        raise ValueError('Unsupported DNS component')
    with xmlrpc.client.ServerProxy('http://localhost/RPC2', transport=ControlTransport()) as rpc:
        if action == 'stop':
            rpc.supervisor.stopProcess(name, True)
        else:
            rpc.supervisor.startProcess(name, True)


def stop(core):
    for name in ('bootstrap', *reversed(ORDER)):
        if core.states().get(name, {}).get('statename') in ACTIVE:
            control('stop', name)


def preflight(core):
    # The updater still owns the runtime backup until its journal is closed.
    # Recheck under CORE_RELOAD before rotating backups or stopping services.
    if rule_journal.pending(core):
        raise ValueError('规则更新尚未完成，请等待恢复或在主机上重启原生服务')
    core.environment()
    validate(read_overrides(core.data / 'custom_env.ini'))
    before = core.states()
    if before.get('bootstrap', {}).get('statename') in ACTIVE:
        raise ValueError('核心正在初始化，请稍后重试')
    if before.get('redis', {}).get('statename') != 'RUNNING':
        raise ValueError('Redis 未运行，请先在主机检查服务')
    return before


def restart(core):
    with maintenance_locks(core.state, REDIS_SNAPSHOT), ExitStack() as locks:
        preflight(core)
        # A verified BGSAVE happens before any service is stopped. Redis is stopped
        # last and started first, retaining both databases across mode changes.
        core.save_snapshot_unlocked()
        locks.enter_context(maintenance_locks(core.state, CORE_RELOAD, DNS_FILTER, CONFIG_FILES))
        before = preflight(core)
        from runtime.config_state import inputs, record
        recorded_inputs = inputs(core.data)
        backup = create_runtime_backup(core)
        changed = False
        try:
            changed = True
            stop(core)
            for name in ('ready', 'mosdns-env.json'):
                (core.run / name).unlink(missing_ok=True)
            control('start', 'bootstrap')
            deadline = time.monotonic() + 240
            while time.monotonic() < deadline:
                state = core.states().get('bootstrap', {})
                if state.get('statename') in {'EXITED', 'FATAL', 'STOPPED'}:
                    if state.get('statename') != 'EXITED' or state.get('exitstatus') != 0:
                        raise ValueError('新配置初始化失败')
                    if not (core.run / 'ready').exists():
                        raise ValueError('新配置未完成初始化')
                    env = core.environment()
                    required = ['redis', 'unbound-raw', 'watcher']
                    if env.get('CNAUTO') != 'no':
                        required += ['mosdns', 'unbound-forward', 'dnscrypt']
                        if has_port(env.get('SOCKS5')):
                            required.append('dnscrypt-socks')
                    for name in required:
                        core.wait_running(name)
                    probe = core.probe()
                    record(core, "restart_dns_core", recorded_inputs)
                    return {'state': 'restarted_unverified', 'verified': False, 'probe': probe,
                            'message': 'DNS 核心已按保存配置重启，服务已响应；请查询目标域名验证规则。'}
                time.sleep(0.5)
            raise ValueError('新配置初始化超时')
        except Exception as exc:
            rollback = {'attempted': changed, 'runtime_restored': False, 'service_running': False}
            try:
                stop(core)
                backup.restore()
                if core.run / 'mosdns-env.json' not in backup.paths:
                    (core.run / 'mosdns-env.json').unlink(missing_ok=True)
                rollback['runtime_restored'] = True
                for name in ORDER:
                    # Cron schedules the next updater. Never wait for a one-shot job.
                    if name != 'updater' and before.get(name, {}).get('statename') in ACTIVE:
                        control('start', name)
                        core.wait_running(name)
                        if name == 'redis':
                            wait_redis()
                core.probe()
                (core.run / 'ready').touch()
                rollback['service_running'] = True
            except Exception:
                rollback['error'] = '旧运行配置恢复失败，请检查主机服务及 bootstrap 日志'
            raise ActionFailed('DNS 重启失败；保存的配置仍保留，请检查回退结果后修正配置', {'rollback': rollback}) from exc
