from test_integrated_api import AUTH, anonymous, client
from test_source_devices import GROUPS, bind, create, data
from runtime.source_devices import read_catalog


def upload(text, **options):
    return dict({'action': 'import', 'text': text, 'token': None, 'fill_mac': True, 'overwrite': False}, **options)


def apply(api, payload):
    preview = data(api.post(GROUPS, headers=AUTH, json=payload))
    saved = data(api.post(GROUPS, headers=AUTH, json={**payload, 'token': preview['token']}))
    return preview['rows'], saved['groups']


def test_csv_preview_commit_and_repeat(client):
    api, _, state = client
    body = upload('\ufeffIP,MAC,备注\r\n192.0.2.3,02-00-00-00-00-03,"打印机, ""东"""\r\n'
                  '::ffff:192.0.2.4,,NAS\r\n192.0.2.5,notvalid,bad')
    assert api.post(GROUPS, json=body).status_code == 403
    preview = data(api.post(GROUPS, headers=AUTH, json=body))
    assert read_catalog(state) == []
    assert [r['status'] for r in preview['rows']] == ['create', 'create', 'conflict']
    rows, groups = apply(api, body)
    assert len(groups) == 2 and groups == read_catalog(state)
    by_name = {g['name']: g for g in groups}
    printer = by_name['打印机, "东"']
    assert printer['profile_macs'] == {'192.0.2.3': '02:00:00:00:00:03'}
    assert printer['macs'] == [] and by_name['NAS']['addresses'] == ['192.0.2.4']
    repeat, same = apply(api, body)
    assert [r['status'] for r in repeat] == ['skip', 'skip', 'conflict']
    assert same == groups
    assert api.post(GROUPS, headers=AUTH, json={**body, 'token': preview['token']}).status_code == 409
    data(api.post(GROUPS, headers=AUTH, json=bind('192.0.2.3', by_name['NAS']['device_id'], printer['device_id'])))
    assert len(read_catalog(state)) == 1 and not read_catalog(state)[0].get('profile_macs')


def test_spreadsheet_fill_rename_conflict_and_stale_preview(client):
    api, _, state = client
    before = data(api.post(GROUPS, headers=AUTH, json=create('192.0.2.3', '保留')))['groups'][0]
    body = upload('备注\tMAC 地址\tIP 地址\n新名\t020000000003\t192.0.2.3')
    skipped, _ = apply(api, {**body, 'fill_mac': False})
    assert skipped[0]['status'] == 'skip'
    rows, groups = apply(api, body)
    assert rows[0]['status'] == 'fill' and groups[0]['name'] == '保留' and not groups[0]['macs']
    assert api.post(GROUPS, headers=AUTH, json=dict(action='delete', device_id=before['device_id'],
        mac_revision=before['mac_revision'], binding_revision=before['binding_revision'])).status_code == 409
    rows, groups = apply(api, {**body, 'overwrite': True})
    assert rows[0]['status'] == 'rename' and groups[0]['name'] == '新名'
    rows, same = apply(api, upload('192.0.2.3,020000000004,覆盖\n192.0.2.4,020000000003,移动', overwrite=True))
    assert all(r['status'] == 'conflict' for r in rows) and same == groups
    preview = data(api.post(GROUPS, headers=AUTH, json=body))
    data(api.post(GROUPS, headers=AUTH, json=dict(action='forget_profile', device_id=before['device_id'],
                                                 ip='192.0.2.3', mac='02:00:00:00:00:03')))
    assert api.post(GROUPS, headers=AUTH, json={**body, 'token': preview['token']}).status_code == 409
    assert 'profile_macs' not in read_catalog(state)[0]


def test_import_normalization_duplicates_and_bounds(client):
    api, _, _ = client
    for text in ('ip,mac,name', 'a,b', 'a,b,"broken', 'a,b,c\n'*1001, '\x00ab', 'a'*262145):
        assert api.post(GROUPS, headers=AUTH, json=upload(text)).status_code == 400
    rows, groups = apply(api, upload('192.0.2.3,,x\n::ffff:c000:203,,y\n192.0.2.4,010000000003,multicast\n'
        '192.0.2.5,020000000006,X\n192.0.2.6,02-00-00-00-00-06,Y\n192.0.2.7,,\n'
        "192.0.2.8,,'=safe"))
    assert all(row['status'] == 'conflict' for row in rows[:-1])
    assert len(groups) == 1 and groups[0]['name'] == '=safe'
