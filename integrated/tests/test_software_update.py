"""Management authentication, fixed release source and durable queue boundaries."""
from concurrent.futures import ThreadPoolExecutor
import copy
import json
import threading
import time
import urllib.request

import pytest
import server
from browser_auth import COOKIE
from runtime import software_update as update
from test_browser_auth import provision
from test_integrated_api import anonymous as client, AUTH


@pytest.fixture
def updates(client, monkeypatch):
    root = client[2].parent / 'updates'
    root.mkdir()
    update.atomic_json(root / 'protocol.json', {'schema_version': 1})
    monkeypatch.setenv('LOVESTDNS_SYSTEMD', '1')
    monkeypatch.setenv('LOVESTDNS_UPDATE_DIR', str(root))
    return root


def checked(root, version='9.9.9-rc.1'):
    release = {'version': version, 'archive_sha256': 'a' * 64, 'archive_bytes': 1234,
               'prerelease': True, 'published_at': '2026-01-01T00:00:00Z',
               'url': f'https://github.com/Lovest20018/LovestDNS/releases/tag/v{version}', 'notes': 'Test release'}
    update.atomic_json(root / 'status.json', {'phase': 'ready', 'checked_at': time.time(), 'release': release})
    return {'action': 'apply', 'version': release['version'], 'archive_sha256': release['archive_sha256']}


def test_updates_require_changed_password_browser_session_not_api_tokens(client, updates):
    api = client[0]
    for method in ('get', 'post'):
        response = getattr(api, method)('/auth/software-update', headers=AUTH, json={'action': 'check'})
        assert response.status_code == 401
    assert api.get('/auth/session').status_code == 200
    initial = (client[2] / 'admin-password.initial').read_text().strip()
    session = api.post('/auth/login', json={'password': initial}).get_json()
    assert api.get('/auth/software-update').status_code == 403
    assert api.post('/auth/software-update', json={'action': 'check'},
                    headers={'X-CSRF-Token': session['csrf_token']}).status_code == 403
    assert not (updates / 'request.json').exists()


@pytest.mark.parametrize('headers', [{}, {'X-CSRF-Token': 'wrong'},
    {'Origin': 'https://cross-site.example'}, {'Sec-Fetch-Site': 'cross-site'}])
def test_update_submission_rejects_missing_csrf_and_cross_origin(client, updates, headers):
    csrf = provision(client)
    sent = {'X-CSRF-Token': csrf, **headers} if headers.get('Origin') or headers.get('Sec-Fetch-Site') else headers
    result = client[0].post('/auth/software-update', json={'action': 'check'}, headers=sent)
    assert result.status_code == 403
    assert not (updates / 'request.json').exists()


def test_browser_check_is_durable_and_duplicate_click_cannot_start_another(client, updates):
    csrf = provision(client)
    api = client[0]
    result = api.post('/auth/software-update', json={'action': 'check'}, headers={'X-CSRF-Token': csrf})
    assert result.status_code == 202 and result.headers['Cache-Control'] == 'no-store'
    job = result.get_json()
    assert job['phase'] == 'queued' and job['action'] == 'check'
    assert update.read_json(updates / 'request.json')['job_id'] == job['job_id']
    assert api.post('/auth/software-update', json={'action': 'check'}, headers={'X-CSRF-Token': csrf}).status_code == 409
    assert api.get('/auth/software-update').get_json()['job_id'] == job['job_id']


@pytest.mark.parametrize('payload', [
    {'action': 'apply', 'version': 'test.next', 'archive_sha256': 'a' * 64},
    {'action': 'check', 'url': 'https://other.example/install.py'},
    {'action': 'check', 'instance': 'another-instance'},
    {'action': 'shell', 'command': 'anything'}, [], None,
])
def test_client_cannot_select_unchecked_package_url_command_or_instance(client, updates, payload):
    csrf = provision(client)
    result = client[0].post('/auth/software-update', json=payload, headers={'X-CSRF-Token': csrf})
    assert result.status_code in {400, 415}
    assert not (updates / 'request.json').exists()


def test_apply_is_pinned_to_fresh_check_and_blocks_config_writes_only_during_upgrade(client, updates):
    csrf = provision(client)
    api, data, _ = client
    payload = checked(updates)
    changed = {**payload, 'archive_sha256': 'b' * 64}
    assert api.post('/auth/software-update', json=changed, headers={'X-CSRF-Token': csrf}).status_code == 400
    assert api.get('/auth/software-update').get_json()['release_relation'] == 'newer'
    result = api.post('/auth/software-update', json=payload, headers={'X-CSRF-Token': csrf})
    assert result.status_code == 202
    blocked = api.put('/api/v1/file/custom_env.ini', json={'content': 'CNAUTO="no"\n'}, headers={'X-CSRF-Token': csrf})
    assert blocked.status_code == 503 and blocked.get_json()['error']['code'] == 'UNAVAILABLE'
    assert not (data / 'custom_env.ini').exists()
    assert api.post('/auth/password', json={}, headers={'X-CSRF-Token': csrf}).status_code == 503
    assert api.get('/api/v1/capabilities').status_code == 200
    assert api.get('/auth/software-update').get_json()['job_id'] == result.get_json()['job_id']
    status = update.read_json(updates / 'status.json')
    update.atomic_json(updates / 'status.json', {**status, 'phase': 'failed'})
    assert api.put('/api/v1/file/custom_env.ini', json={'content': 'CNAUTO="no"\n'}, headers={'X-CSRF-Token': csrf}).status_code == 200


def test_expired_check_cannot_be_applied(updates):
    payload = checked(updates)
    status = update.read_json(updates / 'status.json')
    update.atomic_json(updates / 'status.json', {**status, 'checked_at': time.time() - 3601})
    with pytest.raises(update.UpdateError, match='重新检查'):
        update.queue(updates, payload, '0.2.3-rc.1')


def test_lost_apply_request_no_longer_blocks_api_writes(client, updates):
    csrf = provision(client)
    api, data, _ = client
    queued = update.queue(updates, checked(updates), server.VERSION)
    (updates / 'request.json').unlink()

    saved = api.put('/api/v1/file/custom_env.ini', json={'content': 'CNAUTO="no"\n'},
                    headers={'X-CSRF-Token': csrf})
    assert saved.status_code == 200 and (data / 'custom_env.ini').exists()
    status = api.get('/auth/software-update').get_json()
    assert status['phase'] == 'failed' and status['job_id'] == queued['job_id']


def test_status_repairs_interrupted_queue_publication(updates, monkeypatch):
    atomic_json = update.atomic_json

    def interrupt(path, value):
        if path.name == 'request.json':
            raise InterruptedError
        atomic_json(path, value)

    monkeypatch.setattr(update, 'atomic_json', interrupt)
    with pytest.raises(InterruptedError):
        update.queue(updates, {'action': 'check'}, server.VERSION)
    assert update.read_json(updates / 'status.json')['phase'] == 'queued'
    value = update.status(updates, server.VERSION)
    assert value['phase'] == 'failed' and value['finished_at'] is not None
    assert update.read_json(updates / 'status.json')['phase'] == 'failed'


def test_queue_replaces_orphan_without_a_status_read(updates):
    original = update.queue(updates, {'action': 'check'}, server.VERSION)
    (updates / 'request.json').unlink()

    replacement = update.queue(updates, {'action': 'check'}, server.VERSION)
    assert replacement['phase'] == 'queued' and replacement['job_id'] != original['job_id']
    assert update.read_json(updates / 'request.json')['job_id'] == replacement['job_id']


def test_status_waits_for_a_live_queue_to_publish_its_request(updates, monkeypatch):
    atomic_json = update.atomic_json
    publishing, observed, finish = threading.Event(), threading.Event(), threading.Event()

    def pause(path, value):
        if path.name == 'request.json':
            publishing.set()
            assert finish.wait(2)
        atomic_json(path, value)

    def observe():
        observed.set()
        return update.status(updates, server.VERSION)

    monkeypatch.setattr(update, 'atomic_json', pause)
    with ThreadPoolExecutor(max_workers=2) as pool:
        queued = pool.submit(update.queue, updates, {'action': 'check'}, server.VERSION)
        try:
            assert publishing.wait(2)
            status = pool.submit(observe)
            assert observed.wait(2)
            from concurrent.futures import TimeoutError as FutureTimeoutError
            with pytest.raises((TimeoutError, FutureTimeoutError)):
                status.result(timeout=.1)
        finally:
            finish.set()
        assert status.result(timeout=2)['job_id'] == queued.result(timeout=2)['job_id']
        assert status.result()['phase'] == 'queued'


@pytest.mark.parametrize(('version', 'relation', 'message'), [
    ('0.2.2', 'older', '当前版本高于所选通道的最新版本'),
    ('0.2.3-rc.1', 'same', '当前版本已是所选通道的最新版本'),
    ('test.next', 'unknown', '暂无法比较版本'),
])
def test_web_update_only_accepts_a_newer_release(client, updates, monkeypatch, version, relation, message):
    monkeypatch.setattr(server, 'VERSION', '0.2.3-rc.1')
    csrf = provision(client)
    payload = checked(updates, version)
    original = update.read_json(updates / 'status.json')
    update.atomic_json(updates / 'status.json', {**original, 'message': '发现可更新版本'})

    api = client[0]
    response = api.get('/auth/software-update')
    assert response.status_code == 200
    result = response.get_json()
    assert result['release_relation'] == relation
    assert message in result['message']
    assert result['release']['version'] == version

    response = api.post('/auth/software-update', json=payload, headers={'X-CSRF-Token': csrf})
    assert response.status_code == 400
    assert message in response.get_json()['error']
    assert not (updates / 'request.json').exists()


@pytest.mark.parametrize(('current', 'candidate', 'relation'), [
    ('0.2.3-rc.2', '0.2.3-rc.10', 'newer'),
    ('0.2.3-rc.10', '0.2.3-rc.2', 'older'),
    ('0.2.3-rc.2', '0.2.3', 'newer'),
    ('0.2.3', '0.2.3-rc.2', 'older'),
    ('0.2.3+one', '0.2.3+two', 'same'),
    ('0.2.3-rc.2', '0.2.3-rc.02', 'unknown'),
    ('custom-build', '0.2.3', 'unknown'),
])
def test_release_relation_uses_semantic_version_precedence(current, candidate, relation):
    assert update.release_relation(current, candidate) == relation


def test_cross_worker_queue_admits_one_job(updates):
    def submit(_):
        try:
            return update.queue(updates, {'action': 'check'}, 'test.old')['job_id']
        except update.UpdateBusy:
            return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, range(2)))
    accepted = [value for value in results if value]
    assert len(accepted) == 1
    assert update.read_json(updates / 'request.json')['job_id'] == accepted[0]


def test_status_uses_running_version_after_service_restart(updates):
    update.atomic_json(updates / 'status.json', {'phase': 'succeeded', 'current_version': 'test.old'})
    assert update.status(updates, 'test.new')['current_version'] == 'test.new'


def test_missing_systemd_environment_has_no_update_queue(client, monkeypatch):
    provision(client)
    monkeypatch.delenv('LOVESTDNS_SYSTEMD', raising=False)
    result = client[0].get('/auth/software-update').get_json()
    assert result['supported'] is False


def release(version, published, **changes):
    base = f'https://github.com/{update.REPOSITORY}/releases/download/v{version}/'
    return {'tag_name': 'v' + version, 'draft': False, 'prerelease': True, 'published_at': published,
            'body': 'Release notes', 'assets': [{'name': name, 'size': 103 if name.endswith('.sha256') else 2000,
              'browser_download_url': base + name, 'digest': None} for name in (update.ASSET, update.ASSET + '.sha256')], **changes}


def test_latest_native_release_includes_prereleases_and_ignores_incomplete_or_draft(monkeypatch):
    values = [release('0.2.9', '2026-04-01T00:00:00Z', prerelease=False),
              release('0.2.10-rc.2', '2026-03-01T00:00:00Z'),
              release('0.2.10-rc.10', '2026-01-01T00:00:00Z'),
              release('0.3.0', '2026-05-01T00:00:00Z', draft=True),
              release('0.4.0', '2026-06-01T00:00:00Z', assets=[]),
              release('test.nonsemver', '2026-07-01T00:00:00Z')]
    urls = []
    def fetch(url, limit):
        urls.append(url)
        return (('a' * 64 + '  ' + update.ASSET + '\n').encode()
                if url.endswith('.sha256') else json.dumps(values).encode())
    monkeypatch.setattr(update, 'public_bytes', fetch)
    result = update.checked_release(channel='preview')
    assert result['version'] == '0.2.10-rc.10' and result['prerelease'] is True and result['archive_sha256'] == 'a' * 64
    assert urls[1] == f'https://github.com/{update.REPOSITORY}/releases/download/v0.2.10-rc.10/{update.ASSET}.sha256'


def test_preview_prefers_final_release_over_its_later_published_prerelease(monkeypatch):
    values = [release('1.0.0-rc.10', '2026-06-01T00:00:00Z'),
              release('1.0.0', '2026-01-01T00:00:00Z', prerelease=False)]
    monkeypatch.setattr(update, 'public_bytes', lambda url, limit: (
        ('a' * 64 + '  ' + update.ASSET).encode() if url.endswith('.sha256') else json.dumps(values).encode()))
    assert update.checked_release(channel='preview')['version'] == '1.0.0'


@pytest.mark.parametrize('fault', ['url', 'asset', 'duplicate', 'size', 'version'])
def test_invalid_release_metadata_never_becomes_an_install_target(fault):
    value = copy.deepcopy(release('test.new', '2026-02-01T00:00:00Z'))
    if fault == 'url': value['assets'][0]['browser_download_url'] = 'https://other.example/' + update.ASSET
    if fault == 'asset': value['assets'][0]['name'] = 'install.sh'
    if fault == 'duplicate': value['assets'].append(value['assets'][0])
    if fault == 'size': value['assets'][0]['size'] = update.MAX_ARCHIVE + 1
    if fault == 'version': value['tag_name'] = 'v../escape'
    assert update.release_summary(value) is None


def test_release_checksum_must_match_github_asset_digest(monkeypatch):
    value = release('test.new', '2026-02-01T00:00:00Z')
    value['assets'][0]['digest'] = 'sha256:' + 'b' * 64
    monkeypatch.setattr(update, 'public_bytes', lambda url, limit: (
        ('a' * 64 + '  ' + update.ASSET).encode() if url.endswith('.sha256') else json.dumps(value).encode()))
    with pytest.raises(update.UpdateError, match='摘要'):
        update.checked_release('test.new', channel='preview')


def test_metadata_and_checksum_share_explicit_update_transport(monkeypatch):
    marker, seen = object(), []
    def fetch(url, limit, *, opener):
        seen.append(opener)
        return (('a' * 64 + '  ' + update.ASSET).encode() if url.endswith('.sha256')
                else json.dumps(release('0.2.10', '2026-02-01T00:00:00Z', prerelease=False)).encode())
    monkeypatch.setattr(update, 'public_bytes', fetch)
    assert update.checked_release(opener=marker)['version'] == '0.2.10'
    assert seen == [marker, marker]


def test_stable_channel_uses_latest_official_release_and_never_accepts_prerelease(monkeypatch):
    urls = []
    value = release('0.1.0', '2026-02-01T00:00:00Z', prerelease=False)
    def fetch(url, limit):
        urls.append(url)
        return (('a' * 64 + '  ' + update.ASSET).encode() if url.endswith('.sha256')
                else json.dumps(value).encode())
    monkeypatch.setattr(update, 'public_bytes', fetch)
    assert update.checked_release()['version'] == '0.1.0'
    assert urls[0].endswith('/releases/latest')
    value['prerelease'] = True
    with pytest.raises(update.UpdateError, match='正式版'):
        update.checked_release()
    with pytest.raises(update.UpdateError, match='正式版'):
        update.checked_release('0.1.0')


@pytest.mark.parametrize('url', ['http://github.com/file', 'https://other.example/file',
    'https://github.com:444/file', 'https://user:password@github.com/file'])
def test_redirect_never_downgrades_tls_or_leaves_github(url):
    with pytest.raises(update.UpdateError):
        update.GitHubRedirect().redirect_request(urllib.request.Request('https://github.com/file'), None, 302, '', {}, url)


def test_local_upload_requires_csrf_and_stages_verified_chunks_and_protects_writes(client, updates):
    import base64
    import hashlib
    csrf = provision(client)
    api, data, _ = client
    raw = b'synthetic-lovestdns-archive-bytes' * 100
    digest = hashlib.sha256(raw).hexdigest()
    upload_id = '1' * 32

    assert api.post('/auth/software-update/upload', json={'operation': 'begin', 'id': upload_id, 'sha256': digest, 'size': len(raw)}).status_code == 403
    begin = api.post('/auth/software-update/upload', json={'operation': 'begin', 'id': upload_id, 'sha256': digest, 'size': len(raw)}, headers={'X-CSRF-Token': csrf})
    assert begin.status_code == 200 and begin.get_json()['received'] == 0
    mid = len(raw) // 2
    for offset, part in ((0, raw[:mid]), (mid, raw[mid:])):
        chunk = api.post('/auth/software-update/upload', json={'operation': 'chunk', 'id': upload_id, 'offset': offset, 'data': base64.b64encode(part).decode('ascii')}, headers={'X-CSRF-Token': csrf})
        assert chunk.status_code == 200 and chunk.get_json()['received'] == offset + len(part)
    commit = api.post('/auth/software-update/upload', json={'operation': 'commit', 'id': upload_id}, headers={'X-CSRF-Token': csrf})
    assert commit.status_code == 202
    queued = commit.get_json()
    assert queued['phase'] == 'queued' and queued['action'] == 'apply-local'
    assert update.read_json(updates / 'request.json')['upload_id'] == upload_id
    with pytest.raises(update.UpdateBusy):
        update.upload_cancel(updates, {'operation': 'cancel', 'id': upload_id})
    assert (updates / 'uploads' / upload_id / 'package.tar.gz').read_bytes() == raw
    update.atomic_json(updates / 'status.json', {**queued, 'phase': 'verifying'})
    (updates / 'request.json').unlink()
    with pytest.raises(update.UpdateBusy):
        update.upload_cancel(updates, {'operation': 'cancel', 'id': upload_id})
    # Config writes must be blocked while apply-local is active.
    assert api.put('/api/v1/file/custom_env.ini', json={'content': 'CNAUTO="no"\n'}, headers={'X-CSRF-Token': csrf}).status_code == 503


def test_local_upload_rejects_checksum_mismatch_and_supports_cancel(client, updates):
    import base64
    csrf = provision(client)
    api = client[0]
    raw = b'corrupted-package-content'
    upload_id = '2' * 32
    assert api.post('/auth/software-update/upload', json={'operation': 'begin', 'id': upload_id, 'sha256': 'f' * 64, 'size': len(raw)}, headers={'X-CSRF-Token': csrf}).status_code == 200
    assert api.post('/auth/software-update/upload', json={'operation': 'chunk', 'id': upload_id, 'offset': 0, 'data': base64.b64encode(raw).decode('ascii')}, headers={'X-CSRF-Token': csrf}).status_code == 200
    bad_commit = api.post('/auth/software-update/upload', json={'operation': 'commit', 'id': upload_id}, headers={'X-CSRF-Token': csrf})
    assert bad_commit.status_code == 400 and 'SHA-256' in bad_commit.get_json()['error']
    assert not (updates / 'uploads' / upload_id).exists()
    assert not (updates / 'request.json').exists()

    cancel_id = '3' * 32
    assert api.post('/auth/software-update/upload', json={'operation': 'begin', 'id': cancel_id, 'sha256': 'e' * 64, 'size': len(raw)}, headers={'X-CSRF-Token': csrf}).status_code == 200
    cancelled = api.post('/auth/software-update/upload', json={'operation': 'cancel', 'id': cancel_id}, headers={'X-CSRF-Token': csrf})
    assert cancelled.status_code == 200 and cancelled.get_json()['status'] == 'cancelled'
    assert not (updates / 'uploads' / cancel_id).exists()
