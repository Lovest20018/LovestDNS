"""Optional DNS source hints. No DNS query path or address binding depends on these."""
from contextlib import closing, contextmanager
from functools import lru_cache
import ipaddress
import json
from pathlib import Path
import re
import secrets
import socket
import sqlite3
import struct
import time

from runtime.atomic_io import private_database
from runtime.source_devices import SourceConflict, read_devices_and_interfaces, source_ip
from runtime import source_neighbors
from runtime.query_capture import local_addresses

DATABASE = 'source-observations.sqlite'
RETENTION = 30 * 86400
MAX_SOURCES = 512
MAX_LOOKUPS = 8
INTERVAL = 30
LAN = tuple(map(ipaddress.ip_network, ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', 'fc00::/7')))
DEFAULT = {'enabled': False, 'server': '', 'port': 53, 'revision': 0}


def private(ip):
    address = ipaddress.ip_address(ip)
    return any(address in network for network in LAN)


@lru_cache(maxsize=1)
def vendors():
    groups = json.loads(Path(__file__).with_name('source_oui.json').read_text(encoding='utf-8'))
    return {prefix: name for name, values in groups.items() for prefix in values.split()}


def validate(value):
    if (not isinstance(value, dict) or set(value) != set(DEFAULT)
            or type(value['enabled']) is not bool or type(value['revision']) is not int
            or type(value['port']) is not int or not 1 <= value['port'] <= 65535
            or not isinstance(value['server'], str)):
        raise ValueError('自动观测设置无效，端口须为 1–65535')
    server = value['server'].strip()
    if server:
        server = source_ip(server)
        if not private(server):
            raise ValueError('PTR 服务器只接受私网 IPv4 或 IPv6 ULA 地址')
    return {**value, 'server': server}


def reverse_lookup(ip, server, port):
    # Connected UDP, RD=0. Never use the instance resolver or fall back to public DNS.
    from dns_wire import parse_response
    if not private(ip) or not private(server) or ip == server:
        return None, 300
    domain = ipaddress.ip_address(ip).reverse_pointer
    ident = secrets.randbits(16)
    question = b''.join(bytes([len(x)]) + x.encode('ascii') for x in domain.split('.'))
    packet = struct.pack('!6H', ident, 0, 1, 0, 0, 0) + question + b'\0\0\x0c\0\x01'
    with socket.socket(socket.AF_INET6 if ':' in server else socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(1)
        sock.connect((server, port))
        sock.send(packet)
        answer = parse_response(sock.recv(4096), ident, domain, 'PTR')
    rows = [item for item in answer['answers'] if item['type'] == 'PTR'
            and item['class'] == 1 and item['name'].lower() == domain]
    if answer['truncated'] or answer['rcode_value'] or len(rows) != 1:
        return None, 300
    name = rows[0]['value'].rstrip('.')
    if (not 0 < len(name) <= 253 or
            any(not re.fullmatch(r'[a-zA-Z0-9_](?:[a-zA-Z0-9_-]{0,61}[a-zA-Z0-9_])?', x)
                for x in name.split('.'))):
        return None, 300
    return name, min(1800, rows[0]['ttl'])


@contextmanager
def database(state):
    path = private_database(state / DATABASE)
    with closing(sqlite3.connect(path, timeout=1)) as db, db:
        db.execute('CREATE TABLE IF NOT EXISTS settings(id INTEGER PRIMARY KEY, data TEXT NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS observations(ip TEXT PRIMARY KEY, last_seen REAL, data TEXT NOT NULL)')
        yield db


def configuration(db):
    row = db.execute('SELECT data FROM settings WHERE id=1').fetchone()
    return validate(json.loads(row[0])) if row else DEFAULT.copy()


def configure(state, value):
    settings = validate(value)
    if settings['enabled'] and settings['server'] and source_neighbors.supported():
        if settings['server'] in local_addresses():
            raise ValueError('PTR 服务器不能是本机地址')
    with database(state) as db:
        db.execute('BEGIN IMMEDIATE')
        old = configuration(db)
        if settings['revision'] != old['revision']:
            raise SourceConflict('自动观测设置已更新，请刷新后重试')
        if (settings['server'], settings['port']) != (old['server'], old['port']):
            for ip, data in db.execute('SELECT ip,data FROM observations').fetchall():
                item = json.loads(data)
                item.update(name=None, expires=0)
                db.execute('UPDATE observations SET data=? WHERE ip=?', (json.dumps(item), ip))
        settings['revision'] += 1
        db.execute('INSERT OR REPLACE INTO settings VALUES(1,?)', (json.dumps(settings),))


def clear(state):
    if (state / DATABASE).exists():
        with database(state) as db:
            db.execute('DELETE FROM observations')


def rows(db, now):
    items = {}
    for ip, data in db.execute('SELECT ip,data FROM observations WHERE last_seen>=? ORDER BY last_seen DESC LIMIT ?',
                               (now - RETENTION, MAX_SOURCES)):
        item = json.loads(data)
        item['history'] = [entry for entry in item['history'] if entry['at'] >= now - RETENTION]
        items[ip] = item
    return items


def snapshot(state, now=None):
    now = time.time() if now is None else now
    if not (state / DATABASE).exists():
        return {'settings': DEFAULT.copy(), 'items': []}
    with database(state) as db:
        db.execute('BEGIN')
        settings = configuration(db)
        saved = rows(db, now) if settings['enabled'] else {}
    if not saved:
        return {'settings': settings, 'items': []}
    devices, links = read_devices_and_interfaces(state)
    known = {(m['scope'], m['mac']): d for d in devices for m in d['macs']}
    owners = {ip: d for d in devices for ip in d['addresses']}
    result = []
    for ip, item in saved.items():
        mac, scope = item['mac'], item['scope']
        if scope and scope.split('@')[0] not in links:
            continue
        name = item['name'] if item['expires'] > now and not item['candidate'] else None
        local = bool(mac and int(mac[:2], 16) & 2)
        vendor = vendors().get(mac.replace(':', '')[:6].upper()) if mac and not local else None
        owner = owners.get(ip)
        expected = {m['mac'] for m in owner['macs'] if m['scope'] == scope} if owner else set()
        profile = owner.get('profile_macs', {}).get(ip) if owner else None
        changed = bool(mac and ((profile and profile != mac) or
                       (mac not in expected if expected else not profile and item['history'])))
        hint = item.get('late_hint')
        if hint and (hint['scope'].split('@')[0] not in links or
                     not 0 <= now - hint['at'] <= source_neighbors.QUERY_MAX_AGE):
            hint = None
        match = known.get((scope, mac)) if 0 <= now - item['last_seen'] <= source_neighbors.QUERY_MAX_AGE else None
        result.append({'ip': ip, 'mac': mac, 'scope': scope, 'local_admin': local, 'vendor': vendor,
                       'name': name, 'confirmed_name': match['name'] if match and not item['candidate'] else None,
                       'first_seen': item['first_seen'], 'last_seen': item['last_seen'],
                       'late_hint': hint, 'pending': bool(item['candidate']), 'changed': changed, 'history': item['history']})
    return {'settings': settings, 'items': result}


def observe(previous, stamp, evidence):
    """A changed MAC requires two distinct recent queries and two observations."""
    scope = evidence['scope'] if evidence else None
    mac = evidence['mac'] if evidence else None
    if previous and previous['scope'] and scope != previous['scope']:
        previous = None
    item = dict(previous or {'first_seen': stamp, 'last_seen': stamp, 'mac': None, 'scope': None,
                             'name': None, 'expires': 0, 'candidate': None, 'history': []})
    if evidence:
        item.pop('late_hint', None)
    if mac and item['mac'] and item['mac'] != mac:
        if item['candidate'] != mac or stamp - item['last_seen'] > source_neighbors.QUERY_MAX_AGE:
            item.update(candidate=mac, name=None, expires=0, last_seen=stamp)
            return item
        if stamp <= item['last_seen']:
            return item
        item['history'] = [{'mac': item['mac'], 'at': stamp}, *item['history'][:9]]
    if mac and mac != item['mac']:
        item.update(name=None, expires=0)
    item.update(scope=scope, mac=mac, last_seen=stamp, candidate=None)
    return item


class Sampler:
    def __init__(self, recorder):
        self.recorder = recorder
        self.active = {}
        self.prune_at = 0

    def remember(self, events):
        # Called under the recorder state lock after successful batch storage.
        for event in events:
            ip = event['source_ip']
            stamp = event['observed_at']
            self.active[ip] = max(stamp, self.active.pop(ip, 0))
        while len(self.active) > MAX_SOURCES:
            self.active.pop(next(iter(self.active)))

    def collect(self):
        rec = self.recorder
        if not (rec.state / DATABASE).exists():
            return
        now = time.time()
        with rec.lock:
            generation = rec.generation
            active = {ip: stamp for ip, stamp in self.active.items()
                      if 0 <= now - stamp <= source_neighbors.QUERY_MAX_AGE}
            self.active = active.copy()
            enabled = rec.enabled and not rec.clearing
        with database(rec.state) as db:
            if now >= self.prune_at:
                db.execute('DELETE FROM observations WHERE last_seen<?', (now - RETENTION,))
                for ip, data in db.execute('SELECT ip,data FROM observations').fetchall():
                    item = json.loads(data)
                    if item['history'] and item['history'][-1]['at'] < now - RETENTION:
                        item['history'] = [h for h in item['history'] if h['at'] >= now - RETENTION]
                        db.execute('UPDATE observations SET data=? WHERE ip=?', (json.dumps(item), ip))
                self.prune_at = now + 3600
            settings = configuration(db)
            if not enabled or not settings['enabled'] or not active or not source_neighbors.supported():
                return
            saved = rows(db, now)
        _, links = read_devices_and_interfaces(rec.state)
        inventory = rec.mac_inventory(links, fresh=True) if links else None
        server = settings['server']
        locals_ = local_addresses() if server else set()
        if server in locals_:
            server = ''
        updates = {}
        due = []
        for raw, stamp in active.items():
            ip = source_ip(raw)
            if ip in locals_ or not source_neighbors.usable_ip(ipaddress.ip_address(ip)):
                continue
            old = saved.get(ip)
            if old and old['scope'] and old['scope'].split('@')[0] not in links:
                old = None
            status, evidence = inventory.lookup(ip, stamp) if inventory else ('no_evidence', None)
            allow_ptr = server and ip != server and private(ip)
            if not evidence or not evidence['confirmable']:
                if status in {'ambiguous_interface', 'shared_or_gateway'}:
                    continue
                hint = inventory.late_hint(ip, stamp) if status == 'query_before_neighbor' else None
                if not hint and not allow_ptr:
                    continue
                # A PTR refresh must not refresh the timestamp of an old MAC or
                # count as a second observation following a lease change.
                item = dict(old) if old and old['scope'] else observe(old, stamp, None)
                if hint:
                    item['late_hint'] = hint
            else:
                item = observe(old, stamp, evidence)
            if item != old:
                updates[ip] = item
            if allow_ptr and not item['candidate'] and item['expires'] <= now:
                due.append((item['expires'], ip, item))
        # Limit the work per pass. Network waits hold neither database nor recorder locks.
        for _, ip, item in sorted(due)[:MAX_LOOKUPS]:
            with rec.lock:
                if rec.generation != generation or rec.stopped.is_set():
                    return
            # Re-read the opt-in before each subsequent network request. The
            # endpoint may have been disabled while a previous packet timed out.
            with database(rec.state) as db:
                if configuration(db) != settings:
                    return
            try:
                name, ttl = reverse_lookup(ip, server, settings['port'])
            except (OSError, ValueError, struct.error):
                name, ttl = None, 300
            item.update(name=name, expires=time.time() + ttl)
            updates[ip] = item
        if not updates:
            return
        with database(rec.state) as db:
            db.execute('BEGIN IMMEDIATE')
            if configuration(db) != settings:
                return
            with rec.lock:
                if rec.generation != generation or not rec.enabled or rec.clearing:
                    return
            db.executemany('INSERT OR REPLACE INTO observations VALUES(?,?,?)',
                           [(ip, item['last_seen'], json.dumps(item)) for ip, item in updates.items()])
            db.execute('DELETE FROM observations WHERE ip IN (SELECT ip FROM observations '
                       'ORDER BY last_seen DESC LIMIT -1 OFFSET ?)', (MAX_SOURCES,))

    def run(self):
        delay = INTERVAL
        while not self.recorder.stopped.wait(delay):
            started = time.monotonic()
            try:
                self.collect()
            except (OSError, ValueError, TypeError, KeyError, sqlite3.Error, RuntimeError):
                self.recorder.count('observation_errors')
            delay = max(1, INTERVAL - (time.monotonic() - started))
