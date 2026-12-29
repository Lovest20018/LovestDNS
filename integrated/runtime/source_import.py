"""Offline IP / MAC / name exchange. Profile MACs never authorize live bindings."""
from collections import Counter, defaultdict
import csv
import io
import re

from runtime import source_devices as devices


HEADERS = ({'ip', 'ip地址', '地址', 'address', '来源ip'}, {'mac', 'mac地址', 'macaddress'},
           {'备注', '设备备注', '备注名称', '名称', 'name', 'comment', 'remark'})
MAX_ROWS = 1000


def parse(value):
    text = value.get('text')
    if (set(value) != {'action', 'text', 'overwrite', 'fill_mac', 'token'}
            or not isinstance(text, str) or len(text) > 262144
            or type(value['overwrite']) is not bool or type(value['fill_mac']) is not bool
            or (value['token'] is not None and (not isinstance(value['token'], str)
                or not devices.BINDING_REVISION.fullmatch(value['token'])))):
        raise ValueError('导入参数无效或内容过大')
    text = text.lstrip('\ufeff\r\n')
    if not text.strip() or '\ufffd' in text or '\x00' in text:
        raise ValueError('请使用 UTF-8 CSV 或从表格复制三列数据')
    delim = '\t' if '\t' in text.partition('\n')[0] else ','
    reader = csv.reader(io.StringIO(text, newline=''), delimiter=delim, strict=True)
    rows = []
    order = [0, 1, 2]
    try:
        for cells in reader:
            if not cells or (len(cells) == 1 and not cells[0].strip()):
                continue
            if len(rows) >= MAX_ROWS:
                raise ValueError('每次最多导入 1000 行，请分批处理')
            if len(cells) != 3:
                raise ValueError(f'第 {reader.line_num} 行需要 IP、MAC、备注三列')
            if reader.line_num == 1:
                labels = [re.sub(r'[\s_-]', '', cell.lower()) for cell in cells]
                if all(any(item in aliases for item in labels) for aliases in HEADERS):
                    order = [next(i for i, item in enumerate(labels) if item in aliases) for aliases in HEADERS]
                    continue
            ip, mac, name = (cells[i].strip() for i in order)
            row = dict(line=reader.line_num, ip=ip, mac=mac, name=name)
            try:
                row['ip'] = devices.source_ip(ip)
                if mac:
                    mac = mac.lower().replace('-', ':')
                    if re.fullmatch('[0-9a-f]{12}', mac):
                        mac = ':'.join(mac[i:i+2] for i in range(0, 12, 2))
                    if not devices.MAC_ADDRESS.fullmatch(mac) or int(mac[:2], 16) & 1 or mac == '00:00:00:00:00:00':
                        raise ValueError('需要有效的单播 MAC')
                    row['mac'] = mac
                # Undo the spreadsheet-safe prefix emitted by our exporter.
                if re.match(r"^'['=+@-]", name):
                    name = name[1:]
                row['name'] = devices.source_name(name, empty=True)
                row['name'].encode('utf-8')
            except (ValueError, UnicodeError) as exc:
                row['error'] = str(exc)
            rows.append(row)
    except csv.Error as exc:
        raise ValueError(f'第 {reader.line_num} 行的引号或字段长度无效') from exc
    if not rows:
        raise ValueError('没有可导入的设备')
    return rows


def plan(groups, rows, overwrite, fill_mac):
    owners = {ip: g for g in groups for ip in g['addresses']}
    known = defaultdict(set)
    for group in groups:
        for mac in [*group.get('profile_macs', {}).values(), *(m['mac'] for m in group['macs'])]:
            known[mac].add(group['device_id'])
    ips = Counter(row['ip'] for row in rows)
    macs = Counter(row['mac'] for row in rows if row['mac'])
    for row in rows:
        ip, mac, name = row['ip'], row['mac'], row['name']
        owner = owners.get(ip)
        profile = owner.get('profile_macs', {}).get(ip) if owner else None
        confirmed = {m['mac'] for m in owner['macs']} if owner else set()
        row.update(current=owner['name'] if owner else '', status='conflict')
        if 'error' in row:
            continue
        if ips[ip] > 1:
            row['error'] = 'IP 重复'
        elif mac and macs[mac] > 1:
            row['error'] = '表内 MAC 重复，请单独核对'
        elif mac and known[mac] - ({owner['device_id']} if owner else set()):
            row['error'] = 'MAC 已用于其他设备，请核对地址'
        elif mac and ((profile and profile != mac) or (confirmed and mac not in confirmed)):
            row['error'] = 'MAC 与档案或已有确认不符'
        elif not owner and not name:
            row['error'] = '新设备需要备注'
        elif not owner:
            row.update(status='create', save_mac=bool(mac))
        elif name and name != owner['name'] and overwrite and (len(owner['addresses']) > 1 or owner['legacy_ip']):
            row['error'] = '请单独编辑多地址或旧版设备'
        else:
            rename = bool(overwrite and name and name != owner['name'])
            save_mac = bool(fill_mac and mac and not profile)
            row.update(status='rename' if rename else 'fill' if save_mac else 'skip', save_mac=save_mac)
    return rows


def process(db, value, rows, instance):
    groups = devices.catalog(db)
    results = plan(groups, rows, value['overwrite'], value['fill_mac'])
    token = devices._revision([instance, groups, results, value['overwrite'], value['fill_mac']])
    if value['token'] is None:
        return {'instance_id': instance, 'token': token, 'rows': results}
    if value['token'] != token:
        raise devices.SourceConflict('设备或导入内容已变更，请重新预览')
    owners = devices.address_owners(groups)
    for row in results:
        if row['status'] in ('skip', 'conflict'):
            continue
        ip, name = row['ip'], row['name']
        if row['status'] == 'create':
            owners[ip] = devices._insert_device(db, name)
            devices._assign(db, ip, owners[ip], None)
        elif row['status'] == 'rename':
            db.execute('UPDATE device_groups SET name=? WHERE id=?', (name, owners[ip]))
        if row['save_mac']:
            db.execute('INSERT INTO device_profiles(ip,device_id,mac) VALUES (?,?,?)',
                       (ip, owners[ip], row['mac']))
    devices._projection(db)
