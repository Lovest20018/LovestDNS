"""Source device catalog, address ownership and MAC confirmation."""
from contextlib import closing, contextmanager
import sqlite3

from flask import request
import runtime_client
from runtime import source_devices, source_import
from state_database import create_database_inode, database_inode

_source_device_inodes = {}


def _ensure_source_devices(server):
    path = server.STATE_DIR.resolve() / source_devices.DATABASE
    if path.is_symlink():
        raise sqlite3.DatabaseError('Source devices database must not be a symlink')
    inode = database_inode(path)
    if inode is None or _source_device_inodes.get(path) != inode:
        with _source_device_db(server):
            pass


@contextmanager
def _source_device_db(server, write=False):
    root = server.STATE_DIR.resolve()
    path = root / source_devices.DATABASE
    if path.is_symlink():
        raise ValueError('Source devices database must not be a symlink')
    inode = database_inode(path)
    if inode is None:
        _source_device_inodes.pop(path, None)
        inode = create_database_inode(path)
    with closing(sqlite3.connect(path, timeout=5)) as db, db:
        if inode is None or _source_device_inodes.get(path) != inode:
            path.chmod(0o600)
            if not db.in_transaction:
                db.execute('BEGIN IMMEDIATE')
            source_devices.migrate(db)
            db.commit()
            if inode is not None and database_inode(path) == inode:
                _source_device_inodes[path] = inode
        if write:
            db.execute('PRAGMA foreign_keys=ON')
            db.execute('BEGIN IMMEDIATE')
        yield db


def _source_devices(server, ip=None, name=None):
    from api_v1 import instance_identity
    instance = instance_identity(server.STATE_DIR)
    try:
        with _source_device_db(server, write=ip is not None) as db:
            if ip is not None:
                source_devices.legacy_write(db, ip, name)
            return server.jsonify({'instance_id': instance, 'devices': dict(db.execute('SELECT ip, name FROM devices'))})
    except source_devices.SourceConflict as exc:
        return server.jsonify({'error': str(exc)}), 409


def source_devices_list(server):
    return _source_devices(server)


def source_devices_write(server):
    body = request.get_json()
    if not isinstance(body, dict) or set(body) != {'ip', 'name'} or not all(isinstance(value, str) for value in body.values()):
        return server.jsonify({'error': '请输入 IP 地址和备注名称'}), 400
    try:
        ip = body['ip'].strip()
        source_devices.source_ip(ip, legacy=True)
        name = source_devices.source_name(body['name'].strip(), empty=True)
    except ValueError as exc:
        return server.jsonify({'error': str(exc)}), 400
    return _source_devices(server, ip, name)


def source_device_groups(server):
    from api_v1 import instance_identity
    from runtime.query_recorder import QueryRetry
    instance = instance_identity(server.STATE_DIR)
    try:
        body = request.get_json() if request.method == 'POST' else None
        importing = isinstance(body, dict) and body.get('action') == 'import'
        if importing:
            rows = source_import.parse(body)
            action = None
        else:
            action = source_devices.validate_action(body) if request.method == 'POST' else None
    except ValueError as exc:
        return server.jsonify({'error': str(exc)}), 400
    try:
        if action is not None and action['action'] in source_devices.MAC_CONFIRMATIONS:
            # IPC only samples the neighbor. The transaction below still checks
            # the current catalog and ownership before it accepts the sample.
            result = runtime_client.query_records_request({'operation': 'mac_evidence', 'ip': action['ip']})
            evidence = result.get('evidence')
            if (not evidence or not evidence['confirmable']
                    or (evidence['scope'], evidence['mac']) != (action['scope'], action['mac'])):
                raise source_devices.SourceConflict(source_devices.MAC_CHANGED)
        with _source_device_db(server, write=action is not None or (importing and body['token'] is not None)) as db:
            if action is not None:
                source_devices.mutate(db, action)
            elif not db.in_transaction:
                db.execute('BEGIN')
            if importing:
                preview = source_import.process(db, body, rows, instance)
                if preview is not None:
                    return server.jsonify(preview)
            groups = source_devices.catalog(db)
        return server.jsonify({'instance_id': instance, 'groups': groups, 'catalog_revision': source_devices.catalog_revision(groups)})
    except source_devices.SourceConflict as exc:
        return server.jsonify({'error': str(exc)}), 409
    except QueryRetry as exc:
        return server.jsonify({'error': str(exc)}), 503, {'Retry-After': '1'}
    except RuntimeError as exc:
        return server.jsonify({'error': str(exc)}), 503


def source_mac_settings(server):
    from api_v1 import instance_identity
    instance = instance_identity(server.STATE_DIR)
    editing = request.method == 'PUT'
    try:
        links, revision = source_devices.validate_mac_settings(request.get_json()) if editing else ([], None)
    except ValueError as exc:
        return server.jsonify({'error': str(exc)}), 400
    try:
        inventory = runtime_client.query_records_request({'operation': 'mac_interfaces'})
    except RuntimeError:
        inventory = {'available': False, 'links': [], 'link_networks': {}}
    try:
        with _source_device_db(server, write=editing) as db:
            if editing:
                additions = set(links) - set(source_devices.trusted_interfaces(db))
                if additions and (not inventory['available'] or not additions <= set(inventory['links'])):
                    raise source_devices.SourceConflict('所选接口当前不可用，请刷新后重新选择')
                source_devices.save_mac_configuration(db, links, revision)
            return server.jsonify({'instance_id': instance, **inventory, **source_devices.mac_configuration(db)})
    except source_devices.SourceConflict as exc:
        return server.jsonify({'error': str(exc)}), 409


def source_observations(server):
    from api_v1 import instance_identity
    from runtime import source_observations as observations
    instance = instance_identity(server.STATE_DIR)
    try:
        if request.method == 'PUT':
            observations.configure(server.STATE_DIR, request.get_json())
        return server.jsonify({'instance_id': instance, **observations.snapshot(server.STATE_DIR)})
    except source_devices.SourceConflict as exc:
        return server.jsonify({'error': str(exc)}), 409
    except ValueError as exc:
        return server.jsonify({'error': str(exc)}), 400
    except (OSError, sqlite3.Error):
        return server.jsonify({'error': '自动观测暂不可用'}), 503
