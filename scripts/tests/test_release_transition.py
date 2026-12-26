"""Native release gates must test the artifact that will later be drafted."""
import hashlib
import json
from pathlib import Path
import runpy

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
baseline = runpy.run_path(str(ROOT / 'scripts/prepare-baseline.py'))
pair = baseline['validate_pair']


def workflow(name):
    path = ROOT / '.github/workflows' / (name + '.yml')
    return yaml.load(path.read_text(encoding='utf-8'), Loader=yaml.BaseLoader)


@pytest.mark.parametrize('current, version', [
    ('1.0.0', '1.0.0-test.1'), ('1.0.0', '1.0.0'), ('1.0.0', '0.3.4'), ('1.0.0', 'wrong'),
])
def test_baseline_rejects_non_upgrades(current, version):
    with pytest.raises(ValueError, match='strict upgrade'):
        pair(current, version)


def test_lifecycle_uses_online_baseline_and_real_candidate():
    lock = baseline['LOCK']
    assert len(bytes.fromhex(lock['sha256'][lock['online']])) == 32
    candidate = runpy.run_path(str(ROOT / 'scripts/test-native-lifecycle.py'))['CANDIDATE']
    pair(lock['online'], candidate, components_only=True)
    with pytest.raises(ValueError, match='strict upgrade'):
        pair('1.0.0', '0.3.4', components_only=True)
    with pytest.raises(ValueError, match='strict upgrade'):
        pair('0.3.4', '0.3.4', components_only=True)
    pair('1.0.0', '1.0.1-dev.1')
    with pytest.raises(ValueError, match='require --archive'):
        baseline['prepare'](None, '0.2.8')


def test_release_drafts_only_after_reusable_checks():
    assert workflow('release')['on']['push'] == {'tags': ['v*']}
    release = workflow('release')['jobs']
    assert release['draft']['if'] == "github.ref_type == 'tag'"

    verify = release['verify']['steps'][-1]
    assert 'origin/main' in verify['run'] and 'APPROVED_ROOT' not in verify['run']
    assert '--components-only' in json.dumps(workflow('integrated-check'))
    assert set(release['draft']['needs']) == {'package', 'verify-suite'}
    assert release['package']['with']['lifecycle'] == 'true'
    assert release['package']['uses'] == './.github/workflows/native-package.yml'
    assert release['verify-suite']['uses'] == './.github/workflows/integrated-check.yml'
    for name in ('native-package', 'integrated-check'):
        spec = workflow(name)
        assert 'workflow_call' in spec['on']
        assert 'scripts/prepare-baseline.py' in json.dumps(spec)
    native = workflow('native-package')['jobs']
    assert native['lifecycle']['strategy']['matrix'] == {
        'suite': ['bookworm', 'trixie'], 'scenario': '${{ fromJSON(needs.native.outputs.scenarios) }}'}
    plan = next(step['run'] for step in native['native']['steps'] if step.get('id') == 'plan')
    assert '["fresh","upgrade"]' in plan and '== workflow_dispatch' in plan
    guest = native['lifecycle']['steps'][-1]['run']
    assert '--components-only' not in guest
    assert 'prepare-baseline.py --output' in guest
    assert '--include="$packages"' in guest
    asset = native['native']['steps'][-1]['with']['name']
    assert release['draft']['steps'][1]['with']['name'] == asset
    assert native['lifecycle']['steps'][1]['with']['name'] == asset
    draft = release['draft']['steps'][-1]['run']
    assert '--draft' in draft and '--verify-tag' in draft and 'install.py.sha256' in draft
    assert 'build-native-package.py' not in draft


def test_runtime_licenses_match_packaged_libraries(tmp_path):
    install = runpy.run_path(str(ROOT / 'scripts/build-native-package.py'))['install_notices']
    lib = tmp_path / 'components/unbound/lib'
    lib.mkdir(parents=True)
    (lib / 'libssl.so.3').write_bytes(b'fixture')
    install(tmp_path)
    inventory = json.loads((tmp_path / 'runtime-inventory.json').read_bytes())
    assert inventory == {'components/unbound/lib/libssl.so.3': 'runtime-licenses/openssl.txt'}
    records = json.loads((tmp_path / 'runtime-licenses.json').read_bytes())
    for name, entry in records.items():
        assert hashlib.sha256((tmp_path / 'runtime-licenses' / (name + '.txt')).read_bytes()).hexdigest() == entry['sha256']
    packages = json.loads((ROOT / 'packaging/components.lock.json').read_bytes())['builder']['packages']
    version = next(x.split('=')[1].split('-')[0] for x in packages if x.startswith('libexpat='))
    assert '/R_' + version.replace('.', '_') + '/' in records['expat']['url']
    (lib / 'lib-unreviewed.so.1').write_bytes(b'fixture')
    with pytest.raises(ValueError, match='Unmapped runtime library'):
        install(tmp_path)
