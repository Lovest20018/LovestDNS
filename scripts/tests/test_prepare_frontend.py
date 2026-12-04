"""Verify isolated assembly preserves explicit overlays across repeated runs."""
import hashlib
from pathlib import Path
import runpy
import shutil
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[2]
prepare = runpy.run_path(str(ROOT / "packaging/integrated/prepare_frontend.py"))["prepare"]


class FrontendAssemblyTests(unittest.TestCase):
    def test_repeated_assembly_preserves_overlay_editors_and_single_api_adapter(self):
        overlay = ROOT / "integrated/frontend"
        with TemporaryDirectory() as directory:
            target = Path(directory)
            shutil.copytree(ROOT / "web/src", target / "src")
            shutil.copyfile(ROOT / "web/index.html", target / "index.html")
            prepare(target, overlay)

            def digest():
                return {str(path.relative_to(target)): hashlib.sha256(path.read_bytes()).hexdigest()
                        for path in target.rglob("*") if path.is_file()}

            first = digest()
            prepare(target, overlay)
            self.assertEqual(first, digest(), "reassembly must not inject duplicate adapters or patches")
            for name in ("DomainListPage.tsx", "TtlRulesPage.tsx", "AdvancedConfigPage.tsx"):
                self.assertEqual((target / "src/pages" / name).read_bytes(),
                                 (overlay / "src/pages" / name).read_bytes())
            api = (target / "src/api.ts").read_text(encoding="utf-8")
            self.assertEqual(api.count("import { suiteFetch as apiFetch }"), 1)
            self.assertEqual(api, (overlay / 'src/api.ts').read_text(encoding='utf-8'))
            self.assertIn('expected_revision: expectedRevision', api)

    def test_overlay_excludes_generated_files_at_every_level(self):
        with TemporaryDirectory() as directory:
            target, overlay = (Path(directory) / name for name in ('target', 'overlay'))
            (target / 'node_modules').mkdir(parents=True)
            (target / 'node_modules/cache').write_text('keep')
            (target / 'index.html').write_text('<title>PaoPaoDNS Web UI</title>')
            (overlay / 'src').mkdir(parents=True)
            for name in ('App.tsx', 'api.ts'):
                (overlay / 'src' / name).write_text(name)
            for base in (overlay, overlay / 'src'):
                for name in ('node_modules', 'dist', '__pycache__', '.vite'):
                    (base / name).mkdir()
                    (base / name / 'cache').write_text('stale overlay output')

            prepare(target, overlay)

            self.assertEqual(
                {file.relative_to(target).as_posix() for file in target.rglob('*') if file.is_file()},
                {'index.html', 'node_modules/cache', 'src/App.tsx', 'src/api.ts'})
            self.assertEqual((target / 'node_modules/cache').read_text(), 'keep')

    def test_clean_assembly_removes_deleted_overlay_but_preserves_dependency_cache(self):
        build = runpy.run_path(str(ROOT / 'scripts/build-integrated-ui.py'))
        assemble = build['assemble']
        with TemporaryDirectory() as directory:
            fixture = Path(directory)
            (fixture / 'web/src').mkdir(parents=True)
            (fixture / 'web/index.html').write_text('<title>PaoPaoDNS Web UI</title>')
            (fixture / 'web/src/base.ts').write_text('base')
            overlay = fixture / 'integrated/frontend/src'
            overlay.mkdir(parents=True)
            (overlay / 'App.tsx').write_text('overlay')
            (overlay / 'api.ts').write_text('explicit adapter')
            deleted = overlay / 'removed.ts'
            deleted.write_text('obsolete')
            packaging = fixture / 'packaging/integrated'
            packaging.mkdir(parents=True)
            shutil.copyfile(ROOT / 'packaging/integrated/prepare_frontend.py', packaging / 'prepare_frontend.py')
            assemble.__globals__['ROOT'] = fixture
            target = fixture / '.build/integrated-web'
            (target / 'node_modules').mkdir(parents=True)
            (target / 'node_modules/cache').write_text('keep')
            assemble(target)
            self.assertTrue((target / 'src/removed.ts').exists())
            deleted.unlink()
            assemble(target)
            self.assertFalse((target / 'src/removed.ts').exists())
            self.assertEqual((target / 'node_modules/cache').read_text(), 'keep')
            self.assertEqual((target / 'src/base.ts').read_text(), 'base')
            with self.assertRaises(ValueError):
                assemble(fixture / 'outside-build')


if __name__ == "__main__":
    unittest.main()
