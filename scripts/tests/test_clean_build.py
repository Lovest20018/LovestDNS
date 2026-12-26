"""Cleanup is bounded to local build outputs, including Windows junctions."""
import os
from pathlib import Path
import runpy

import pytest

ROOT = Path(__file__).resolve().parents[2]
clean = runpy.run_path(str(ROOT / 'scripts/clean-build.py'))


def fixture(root):
    build = root / '.build'
    outputs = ('py312-venv/python', 'integrated-web/node_modules/cache', 'integrated-web/src/main.tsx',
               'integrated-web/dist/index.html', 'pytest-run/test-file', 'ui-optimization-1/screenshot.png', 'build.log')
    for name in outputs:
        path = build / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(name.encode())
    return build


def test_dry_run_lists_removals_and_leaves_files(tmp_path):
    build = fixture(tmp_path)
    paths = clean['clean_build'](tmp_path, dry_run=True)
    assert {path.relative_to(build).as_posix() for path in paths} == {
        'integrated-web/src', 'integrated-web/dist', 'pytest-run', 'ui-optimization-1', 'build.log'}
    assert all(path.exists() for path in paths)
    assert (build / 'py312-venv/python').exists()
    assert (build / 'integrated-web/node_modules/cache').exists()


@pytest.mark.parametrize('keep_venv,keep_web_deps', [(True, True), (False, True), (True, False), (False, False)])
def test_cleanup_preserves_only_selected_dependency_caches(tmp_path, keep_venv, keep_web_deps):
    build = fixture(tmp_path)
    clean['clean_build'](tmp_path, keep_venv=keep_venv, keep_web_deps=keep_web_deps)
    files = {path.relative_to(build).as_posix(): path.read_bytes() for path in build.rglob('*') if path.is_file()}
    expected = []
    if keep_venv:
        expected.append('py312-venv/python')
    if keep_web_deps:
        expected.append('integrated-web/node_modules/cache')
    assert files == {name: name.encode() for name in expected}
    assert clean['clean_build'](tmp_path, keep_venv=keep_venv, keep_web_deps=keep_web_deps) == []
    assert build.is_dir()


def directory_link(link, target):
    if os.name == 'nt':
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def test_cleanup_unlinks_build_entries_without_traversing_external_directories(tmp_path):
    root = tmp_path / 'repo'
    root.mkdir()
    build = fixture(root)
    outside = tmp_path / 'outside'
    outside.mkdir()
    marker = outside / 'keep'
    marker.write_bytes(b'untouched')
    directory_link(build / 'external', outside)
    directory_link(build / 'pytest-run/nested-link', outside)
    directory_link(build / 'integrated-web/src/nested-link', outside)
    clean['clean_build'](root)
    assert marker.read_bytes() == b'untouched'
    assert not (build / 'external').exists()
    assert not (build / 'pytest-run').exists()


def test_cleanup_refuses_linked_build_root(tmp_path):
    root = tmp_path / 'repo'
    root.mkdir()
    outside = tmp_path / 'outside'
    outside.mkdir()
    marker = outside / 'keep'
    marker.write_bytes(b'untouched')
    directory_link(root / '.build', outside)
    with pytest.raises(ValueError, match='linked .build'):
        clean['clean_build'](root)
    assert marker.read_bytes() == b'untouched'


def test_cleanup_cli_defaults_and_explicit_opt_out(tmp_path, monkeypatch, capsys):
    build = fixture(tmp_path)
    main = clean['main']
    monkeypatch.setitem(main.__globals__, 'ROOT', tmp_path)
    main(['--dry-run'])
    assert 'Would remove .build/pytest-run' in capsys.readouterr().out
    main([])
    assert (build / 'py312-venv/python').exists()
    assert (build / 'integrated-web/node_modules/cache').exists()
    main(['--no-keep-venv', '--no-keep-web-deps'])
    assert list(build.iterdir()) == []


def test_missing_build_directory_is_a_noop(tmp_path):
    assert clean['clean_build'](tmp_path) == []
    assert not (tmp_path / '.build').exists()
