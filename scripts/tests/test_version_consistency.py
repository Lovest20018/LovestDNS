import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location('check_version_consistency', ROOT / 'scripts/check-version-consistency.py')
checker = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(checker)

RELEASE_FILES = ('integrated/backend/server.py', 'install.py', *checker.DOCS)


def test_current_release_version_is_consistent():
    version, diagnostics = checker.check(ROOT)
    assert version and not diagnostics


@pytest.mark.parametrize('drifted', RELEASE_FILES)
def test_reports_version_drift_in_each_release_file(tmp_path, drifted):
    version, _ = checker.check(ROOT)
    if drifted in ('install.py', 'README.md', 'docs/lovestdns-native-deployment.md'):
        version = checker.constant((ROOT / 'install.py').read_text(encoding='utf-8'), 'DEFAULT_VERSION')
    mismatched = '99.123.456'
    for name in RELEASE_FILES:
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        source = (ROOT / name).read_text(encoding='utf-8')
        target.write_text(source.replace(version, mismatched, 1) if name == drifted else source, encoding='utf-8')
    notes = ROOT / 'docs/releases' / f'v{checker.check(ROOT)[0]}.md'
    (tmp_path / 'docs/releases').mkdir()
    (tmp_path / 'docs/releases' / notes.name).write_bytes(notes.read_bytes())
    _, diagnostics = checker.check(tmp_path)
    assert any(drifted in line and version in line and mismatched in line for line in diagnostics)
