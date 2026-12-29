"""Local DNS source names and their explicitly confirmed address bindings."""
from contextlib import closing, contextmanager
from hashlib import sha256
import ipaddress
import json
from pathlib import Path
import re
import sqlite3
import uuid


DATABASE = 'source-devices.sqlite'
DEVICE_ID = re.compile(r'[0-9a-f]{32}')
BINDING_REVISION = re.compile(r'[0-9a-f]{64}')
LINK_NAME = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_.:-]{0,14}')
LINK_SCOPE = re.compile(rf'{LINK_NAME.pattern}@[0-9a-f]{{12}}')
MAC_ADDRESS = re.compile(r'(?:[0-9a-f]{2}:){5}[0-9a-f]{2}')
ADDRESS_ERROR = '请输入完整的 IPv4 或 IPv6 地址'
DEVICE_CHANGED = '设备或其地址归属已变更，请重新读取后再操作'
MAC_CHANGED = '近期查询或 MAC 证据已变化，请重新读取后确认'


class SourceConflict(Exception):
    pass


def source_ip(value, *, legacy=False):
    if not isinstance(value, str) or len(value) > 45 or '%' in value:
        raise ValueError(ADDRESS_ERROR)
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        raise ValueError(ADDRESS_ERROR) from None
    if not legacy and address.version == 6 and address.ipv4_mapped is not None:
        return str(address.ipv4_mapped)
    return str(address)


def observed_ip(value):
    if ':' not in value:
        return value
    try:
        return source_ip(value)
    except ValueError:
        return value


def source_name(value, *, empty=False):
    if not isinstance(value, str) or re.search(r'[\x00-\x1f\x7f]', value):
        raise ValueError('备注名称须在 64 个字符以内，且不能包含控制字符')
    name = value.strip()
    if len(name) > 64 or (not name and not empty):
        raise ValueError('请输入 1 至 64 个字符的备注名称')
    return name


def _revision(value):
    return sha256(json.dumps(value, ensure_ascii=True, separators=(',', ':')).encode()).hexdigest()


def binding_revision(addresses):
    return _revision(sorted(addresses))


def _addresses(db, device_id):
    return [row[0] for row in db.execute('SELECT ip FROM device_addresses WHERE device_id=? ORDER BY ip', (device_id,))]


def _profiles(db):
    # Optional, additive table. A pre-import v2 database is still readable by the recorder.
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='device_profiles'").fetchone():
        yield from db.execute('''SELECT p.device_id,p.ip,p.mac FROM device_profiles p
                                 JOIN device_addresses a ON a.ip=p.ip AND a.device_id=p.device_id ORDER BY p.ip''')


def _mac_revision(macs, profiles):
    return _revision([macs, profiles] if profiles else macs)


def catalog(db):
    devices = {}
    for device_id, name, legacy_ip, ip in db.execute('''SELECT g.id,g.name,g.legacy_ip,a.ip
            FROM device_groups g LEFT JOIN device_addresses a ON a.device_id=g.id ORDER BY g.id,a.ip'''):
        if device_id not in devices:
            devices[device_id] = {'device_id': device_id, 'name': name, 'legacy_ip': legacy_ip, 'addresses': [], 'macs': []}
        if ip is not None:
            devices[device_id]['addresses'].append(ip)
    if db.execute('PRAGMA user_version').fetchone()[0] >= 2:
        for device_id, scope, mac in db.execute('SELECT device_id,scope,mac FROM device_macs ORDER BY scope,mac'):
            devices[device_id]['macs'].append({'scope': scope, 'mac': mac})
    for owner, ip, mac in _profiles(db):
        devices[owner].setdefault('profile_macs', {})[ip] = mac
    for device in devices.values():
        device['binding_revision'] = binding_revision(device['addresses'])
        device['mac_revision'] = _mac_revision(device['macs'], device.get('profile_macs'))
    return sorted(devices.values(), key=lambda device: (device['name'].casefold(), device['device_id']))


@contextmanager
def read_database(state):
    path = state / DATABASE
    if path.is_symlink():
        raise ValueError('Source devices database must not be a symlink')
    if not path.exists():
        yield None
        return
    # Let SQLite recover a hot rollback journal left by another process.
    # mode=rw forbids creating a database during a read and query_only guards SQL.
    with closing(sqlite3.connect(path.absolute().as_uri() + '?mode=rw', uri=True, timeout=1)) as db:
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        yield db if db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='device_groups'").fetchone() else None


def read_catalog(state):
    with read_database(state) as db:
        return catalog(db) if db is not None else []


def read_devices_and_interfaces(state):
    with read_database(state) as db:
        if db is None:
            return [], []
        return catalog(db), trusted_interfaces(db)


def trusted_interfaces(db):
    if db.execute('PRAGMA user_version').fetchone()[0] < 2:
        return []
    return [row[0] for row in db.execute('SELECT name FROM source_mac_interfaces ORDER BY name')]


def validate_mac_settings(value):
    if not isinstance(value, dict) or set(value) != {'interfaces', 'revision'}:
        raise ValueError('MAC 建议设置参数无效')
    links, revision = value['interfaces'], value['revision']
    if (not isinstance(links, list) or len(links) > 16
            or any(not isinstance(link, str) or not LINK_NAME.fullmatch(link) for link in links)
            or len(set(links)) != len(links) or not isinstance(revision, str) or not BINDING_REVISION.fullmatch(revision)):
        raise ValueError('MAC 建议接口或设置版本无效')
    return sorted(links), revision


def mac_configuration(db):
    links = trusted_interfaces(db)
    return {'interfaces': links, 'revision': _revision(links)}


def save_mac_configuration(db, links, revision):
    if mac_configuration(db)['revision'] != revision:
        raise SourceConflict('MAC 建议设置已变化，请刷新后重试')
    db.execute('DELETE FROM source_mac_interfaces')
    db.executemany('INSERT INTO source_mac_interfaces VALUES (?)', ((link,) for link in links))


def catalog_revision(devices):
    return _revision([(item['device_id'], item['name'], item['binding_revision'], item['legacy_ip']) for item in devices])


def address_owners(devices):
    return {ip: device['device_id'] for device in devices for ip in device['addresses']}


def _projection(db):
    # Keep the old table readable for an offline export during a downgrade.
    db.execute('DELETE FROM devices')
    db.execute('''INSERT INTO devices (ip,name)
        SELECT a.ip,g.name FROM device_addresses a JOIN device_groups g ON g.id=a.device_id
        UNION ALL SELECT legacy_ip,name FROM device_groups WHERE legacy_ip IS NOT NULL''')


def migrate(db):
    version = db.execute('PRAGMA user_version').fetchone()[0]
    if version not in (0, 1, 2):
        raise sqlite3.DatabaseError('Unsupported source devices schema')
    if version == 0:
        _migrate_legacy(db)
    db.execute('''CREATE TABLE IF NOT EXISTS device_profiles (
        ip TEXT PRIMARY KEY REFERENCES device_addresses(ip) ON DELETE CASCADE,
        device_id TEXT NOT NULL REFERENCES device_groups(id) ON DELETE CASCADE,
        mac TEXT NOT NULL)''')
    if version == 2:
        return
    db.execute('CREATE TABLE source_mac_interfaces (name TEXT PRIMARY KEY NOT NULL)')
    db.execute('''CREATE TABLE device_macs (scope TEXT NOT NULL, mac TEXT NOT NULL,
                device_id TEXT NOT NULL REFERENCES device_groups(id) ON DELETE CASCADE,
                PRIMARY KEY (scope,mac))''')
    db.execute('CREATE INDEX device_macs_by_device ON device_macs(device_id)')
    db.execute('PRAGMA user_version=2')


def _migrate_legacy(db):
    db.execute('CREATE TABLE IF NOT EXISTS devices (ip TEXT PRIMARY KEY, name TEXT NOT NULL)')
    db.execute('CREATE TABLE device_groups (id TEXT PRIMARY KEY, name TEXT NOT NULL, legacy_ip TEXT UNIQUE)')
    db.execute('''CREATE TABLE device_addresses (ip TEXT PRIMARY KEY,
                device_id TEXT NOT NULL REFERENCES device_groups(id) ON DELETE CASCADE)''')
    db.execute('CREATE INDEX device_addresses_by_device ON device_addresses(device_id,ip)')
    rows = db.execute('SELECT ip,name FROM devices ORDER BY ip').fetchall()
    # An old native IPv4 remark was visible in records. If an old mapped alias
    # collides with it, retain that alias as a separate remark awaiting review.
    rows.sort(key=lambda row: row[0] != observed_ip(row[0]))
    assigned = set()
    for old_ip, name in rows:
        ip = observed_ip(old_ip)
        try:
            source_ip(ip)
            bound = ip not in assigned
        except ValueError:
            bound = False
        device_id = _insert_device(db, name, None if bound else old_ip)
        if bound:
            db.execute('INSERT INTO device_addresses VALUES (?,?)', (ip, device_id))
            assigned.add(ip)
    _projection(db)


def _insert_device(db, name, legacy_ip=None):
    device_id = uuid.uuid4().hex
    db.execute('INSERT INTO device_groups VALUES (?,?,?)', (device_id, name, legacy_ip))
    return device_id


def _prune(db, device_id):
    db.execute('''DELETE FROM device_groups WHERE id=? AND legacy_ip IS NULL
                  AND NOT EXISTS (SELECT 1 FROM device_addresses WHERE device_id=?)
                  AND NOT EXISTS (SELECT 1 FROM device_macs WHERE device_id=?)''', (device_id, device_id, device_id))


def _owner(db, ip):
    row = db.execute('SELECT device_id FROM device_addresses WHERE ip=?', (ip,)).fetchone()
    return row[0] if row else None


def _group(db, device_id):
    row = db.execute('SELECT name,legacy_ip FROM device_groups WHERE id=?', (device_id,)).fetchone()
    if row is None:
        raise SourceConflict(DEVICE_CHANGED)
    return row


def _check_owner(db, ip, expected):
    if _owner(db, ip) != expected:
        raise SourceConflict('地址归属已变更。请刷新后确认是否转移该地址')


def _assign(db, ip, device_id, previous):
    _, legacy_ip = _group(db, device_id)
    if _owner(db, ip) == device_id:
        return
    _check_owner(db, ip, previous)
    if previous:
        db.execute('DELETE FROM device_profiles WHERE ip=?', (ip,))
    db.execute('INSERT INTO device_addresses VALUES (?,?) ON CONFLICT(ip) DO UPDATE SET device_id=excluded.device_id',
               (ip, device_id))
    if legacy_ip is not None and observed_ip(legacy_ip) == ip:
        db.execute('UPDATE device_groups SET legacy_ip=NULL WHERE id=?', (device_id,))
    if previous:
        _prune(db, previous)


ACTION_FIELDS = {
    'create': ('ip', 'name', 'previous_device_id', 'allow_duplicate'),
    'bind': ('ip', 'device_id', 'previous_device_id'),
    'rename': ('device_id', 'name'),
    'unbind': ('ip', 'device_id'),
    'delete': ('device_id', 'binding_revision'),
    'discard_legacy': ('device_id', 'legacy_ip'),
    'confirm_mac': ('device_id', 'ip', 'scope', 'mac'),
    'accept_mac': ('device_id', 'ip', 'scope', 'mac'),
    'forget_mac': ('device_id', 'scope', 'mac'),
    'forget_profile': ('device_id', 'ip', 'mac'),
}
MAC_CONFIRMATIONS = {'confirm_mac', 'accept_mac'}


def validate_action(value):
    action = value.get('action') if isinstance(value, dict) else None
    if not isinstance(action, str) or action not in ACTION_FIELDS:
        raise ValueError('设备操作参数无效')
    required = {'action', *ACTION_FIELDS[action]}
    optional = {'mac_revision'} if action == 'delete' else set()
    if not required <= set(value) <= required | optional:
        raise ValueError('设备操作参数无效')
    value = dict(value)
    for key, pattern in (('device_id', DEVICE_ID), ('previous_device_id', DEVICE_ID), ('binding_revision', BINDING_REVISION),
                         ('mac_revision', BINDING_REVISION), ('scope', LINK_SCOPE), ('mac', MAC_ADDRESS)):
        if key not in value or (key == 'previous_device_id' and value[key] is None):
            continue
        if not isinstance(value[key], str) or not pattern.fullmatch(value[key]):
            raise ValueError('设备、地址标识或绑定版本无效')
    if 'ip' in value:
        value['ip'] = source_ip(value['ip'].strip() if isinstance(value['ip'], str) else value['ip'])
    if 'name' in value:
        value['name'] = source_name(value['name'])
    if 'legacy_ip' in value and (not isinstance(value['legacy_ip'], str) or not 1 <= len(value['legacy_ip']) <= 128):
        raise ValueError('旧备注地址无效')
    if action == 'create' and type(value['allow_duplicate']) is not bool:
        raise ValueError('同名设备确认参数无效')
    return value


def mutate(db, value):
    action = value['action']
    device_id, ip = value.get('device_id'), value.get('ip')
    if action == 'create':
        previous = value['previous_device_id']
        _check_owner(db, ip, previous)
        name = value['name']
        if not value['allow_duplicate'] and any(old.lower() == name.lower()
                                                for (old,) in db.execute('SELECT name FROM device_groups')):
            raise SourceConflict('已有同名设备。请选择关联到已有设备，或确认新建设备')
        _assign(db, ip, _insert_device(db, name), previous)
    elif action == 'bind':
        _assign(db, ip, device_id, value['previous_device_id'])
    elif action == 'rename':
        _group(db, device_id)
        db.execute('UPDATE device_groups SET name=? WHERE id=?', (value['name'], device_id))
    elif action == 'unbind':
        if _owner(db, ip) is not None:
            _check_owner(db, ip, device_id)
            db.execute('DELETE FROM device_addresses WHERE ip=?', (ip,))
            _prune(db, device_id)
    elif action == 'delete':
        _group(db, device_id)
        macs = [{'scope': scope, 'mac': mac} for scope, mac in db.execute(
            'SELECT scope,mac FROM device_macs WHERE device_id=? ORDER BY scope,mac', (device_id,))]
        profiles = {ip: mac for owner, ip, mac in _profiles(db) if owner == device_id}
        if (binding_revision(_addresses(db, device_id)) != value['binding_revision']
                or ((macs or profiles or 'mac_revision' in value)
                    and value.get('mac_revision') != _mac_revision(macs, profiles))):
            raise SourceConflict(DEVICE_CHANGED)
        db.execute('DELETE FROM device_addresses WHERE device_id=?', (device_id,))
        db.execute('DELETE FROM device_macs WHERE device_id=?', (device_id,))
        db.execute('DELETE FROM device_groups WHERE id=?', (device_id,))
    elif action == 'forget_profile':
        _check_owner(db, ip, device_id)
        if not db.execute('DELETE FROM device_profiles WHERE ip=? AND device_id=? AND mac=?',
                          (ip, device_id, value['mac'])).rowcount:
            raise SourceConflict(DEVICE_CHANGED)
        return
    elif action == 'discard_legacy':
        _, legacy_ip = _group(db, device_id)
        if legacy_ip != value['legacy_ip']:
            raise SourceConflict(DEVICE_CHANGED)
        db.execute('UPDATE device_groups SET legacy_ip=NULL WHERE id=?', (device_id,))
        _prune(db, device_id)
    elif action in MAC_CONFIRMATIONS or action == 'forget_mac':
        _change_mac(db, value)
        if action != 'accept_mac':
            return
    _projection(db)


def _change_mac(db, value):
    operation, device_id, scope, mac = (value[key] for key in ('action', 'device_id', 'scope', 'mac'))
    _group(db, device_id)
    row = db.execute('SELECT device_id FROM device_macs WHERE scope=? AND mac=?', (scope, mac)).fetchone()
    owner = row[0] if row else None
    if operation == 'forget_mac':
        if owner is not None and owner != device_id:
            raise SourceConflict(DEVICE_CHANGED)
        db.execute('DELETE FROM device_macs WHERE scope=? AND mac=?', (scope, mac))
        _prune(db, device_id)
    elif scope.split('@', 1)[0] not in trusted_interfaces(db):
        raise SourceConflict(MAC_CHANGED)
    elif operation == 'confirm_mac':
        _check_owner(db, value['ip'], device_id)
        if owner is not None and owner != device_id:
            raise SourceConflict('此接口上的 MAC 已属于另一台设备，请先核对并解除原有确认')
        if owner is None:
            db.execute('INSERT INTO device_macs (scope,mac,device_id) VALUES (?,?,?)', (scope, mac, device_id))
    else:
        if owner != device_id:
            raise SourceConflict(MAC_CHANGED)
        _assign(db, value['ip'], device_id, None)


def legacy_write(db, raw_ip, name):
    ip = source_ip(raw_ip)
    alias = _legacy_alias(db, raw_ip, ip)
    device_id = alias or _owner(db, ip)
    if not name and device_id:
        if alias:
            db.execute('UPDATE device_groups SET legacy_ip=NULL WHERE id=?', (device_id,))
        else:
            db.execute('DELETE FROM device_addresses WHERE ip=?', (ip,))
        _prune(db, device_id)
    elif name and device_id:
        current, _ = _group(db, device_id)
        if name != current:
            addresses = _addresses(db, device_id)
            if len(addresses) > 1 or (alias and addresses):
                raise SourceConflict('该地址属于多地址设备，请在来源设备中改名，或先解绑此地址')
            db.execute('UPDATE device_groups SET name=? WHERE id=?', (name, device_id))
    elif name:
        _assign(db, ip, _insert_device(db, name), None)
    _projection(db)


def _legacy_alias(db, raw_ip, ip):
    exact = db.execute('SELECT id FROM device_groups WHERE legacy_ip=?', (raw_ip,)).fetchone()
    if exact:
        return exact[0]
    if raw_ip == ip:
        return None
    equivalent = source_ip(raw_ip, legacy=True)
    aliases = []
    for device_id, value in db.execute('SELECT id,legacy_ip FROM device_groups WHERE legacy_ip IS NOT NULL'):
        try:
            if source_ip(value, legacy=True) == equivalent:
                aliases.append(device_id)
        except ValueError:
            continue
    if len(aliases) > 1 or (aliases and equivalent == ip and _owner(db, ip)):
        raise SourceConflict('多个旧备注对应此地址。请在来源设备中确认或移除旧备注')
    return aliases[0] if aliases else None


def export_legacy_database(source, destination):
    """Build a separate, old-schema-only database for recovery after downgrade."""
    if source.is_symlink() or not source.is_file():
        raise ValueError('Expected a regular source devices database')
    with closing(sqlite3.connect(source.absolute().as_uri() + '?mode=ro', uri=True, timeout=2)) as db:
        rows = db.execute('SELECT ip,name FROM devices').fetchall()
    destination.touch(mode=0o600, exist_ok=False)
    try:
        with closing(sqlite3.connect(destination, timeout=2)) as db, db:
            db.execute('CREATE TABLE devices (ip TEXT PRIMARY KEY, name TEXT NOT NULL)')
            db.executemany('INSERT INTO devices VALUES (?,?)', rows)
    except BaseException:
        destination.unlink(missing_ok=True)
        raise
    return len(rows)


if __name__ == '__main__':
    import argparse

    parser = argparse.ArgumentParser(description='Export an IP-to-name database for an older LovestDNS release')
    parser.add_argument('source', type=Path, help='Source devices database saved before rollback')
    parser.add_argument('destination', type=Path, help='New SQLite file, which must not already exist')
    arguments = parser.parse_args()
    print(export_legacy_database(arguments.source, arguments.destination))
