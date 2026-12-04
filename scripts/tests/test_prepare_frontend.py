"""Verify that the build assembles only the self-contained integrated UI."""
import hashlib
from pathlib import Path
import runpy
import shutil
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[2]
prepare = runpy.run_path(str(ROOT / "packaging/integrated/prepare_frontend.py"))["prepare"]
FRONTEND = ROOT / "integrated/frontend"


class FrontendAssemblyTests(unittest.TestCase):
    def test_repeated_assembly_preserves_editors_and_single_api_adapter(self):
        with TemporaryDirectory() as directory:
            target = Path(directory)
            prepare(target, FRONTEND)

            def digest():
                return {str(path.relative_to(target)): hashlib.sha256(path.read_bytes()).hexdigest()
                        for path in target.rglob("*") if path.is_file()}

            first = digest()
            prepare(target, FRONTEND)
            self.assertEqual(first, digest(), "reassembly must not inject duplicate adapters or patches")
            for name in ("DomainListPage.tsx", "TtlRulesPage.tsx", "AdvancedConfigPage.tsx"):
                self.assertEqual((target / "src/pages" / name).read_bytes(),
                                 (FRONTEND / "src/pages" / name).read_bytes())
            api = (target / "src/api.ts").read_text(encoding="utf-8")
            self.assertEqual(api.count("import { suiteFetch as apiFetch }"), 1)
            self.assertEqual(api, (FRONTEND / 'src/api.ts').read_text(encoding='utf-8'))
            self.assertIn('expected_revision: expectedRevision', api)
            self.assertIn('<title>LovestDNS</title>', (target / 'index.html').read_text(encoding='utf-8'))
            self.assertIn('"strict": true', (target / 'tsconfig.app.json').read_text(encoding='utf-8'))
            self.assertTrue((target / 'src/types.ts').is_file())
            for name in ('pages/DeployPage.tsx', 'pages/OverviewPage.tsx', 'components/DnsDiagnostics.tsx',
                         'index.css', 'generators.ts', 'hooks.tsx', 'store.ts'):
                self.assertFalse((target / 'src' / name).exists(), name)
            self.assertFalse((target / 'public/icons.svg').exists())

    def test_source_excludes_generated_files_at_every_level(self):
        with TemporaryDirectory() as directory:
            target, frontend = (Path(directory) / name for name in ('target', 'frontend'))
            prepare(frontend, FRONTEND)
            (target / 'node_modules').mkdir(parents=True)
            (target / 'node_modules/cache').write_text('keep')
            for base in (frontend, frontend / 'src'):
                for name in ('node_modules', 'dist', 'dist-ssr', '__pycache__', '.vite'):
                    (base / name).mkdir()
                    (base / name / 'cache').write_text('stale output')
                (base / 'cache.tsbuildinfo').write_text('stale output')

            prepare(target, frontend)

            self.assertEqual(
                {file.relative_to(target).as_posix() for file in target.rglob('*') if file.is_file() and
                 file.name.startswith('cache')}, {'node_modules/cache'})
            self.assertEqual((target / 'node_modules/cache').read_text(), 'keep')

    def test_clean_assembly_removes_deleted_sources_but_preserves_dependency_cache(self):
        build = runpy.run_path(str(ROOT / 'scripts/build-integrated-ui.py'))
        assemble = build['assemble']
        with TemporaryDirectory() as directory:
            fixture = Path(directory).resolve()
            (fixture / 'web/src').mkdir(parents=True)
            (fixture / 'web/index.html').write_text('<title>PaoPaoDNS Web UI</title>')
            (fixture / 'web/src/base.ts').write_text('base')
            frontend = fixture / 'integrated/frontend'
            prepare(frontend, FRONTEND)
            deleted = frontend / 'src/removed.ts'
            deleted.write_text('obsolete')
            packaging = fixture / 'packaging/integrated'
            packaging.mkdir(parents=True)
            shutil.copyfile(ROOT / 'packaging/integrated/prepare_frontend.py', packaging / 'prepare_frontend.py')
            assemble.__globals__['ROOT'] = fixture
            target = fixture / '.build/integrated-web'
            (target / 'node_modules').mkdir(parents=True)
            (target / 'node_modules/cache').write_text('keep')
            (target / 'src').mkdir()
            (target / 'src/base.ts').write_text('stale standalone file')
            assemble(target)
            self.assertTrue((target / 'src/removed.ts').exists())
            self.assertFalse((target / 'src/base.ts').exists())
            deleted.unlink()
            assemble(target)
            self.assertFalse((target / 'src/removed.ts').exists())
            self.assertEqual((target / 'node_modules/cache').read_text(), 'keep')
            self.assertFalse((target / 'src/base.ts').exists())
            with self.assertRaises(ValueError):
                assemble(fixture / 'outside-build')

    def test_source_requires_its_own_project_files(self):
        with TemporaryDirectory() as directory:
            frontend = Path(directory) / 'frontend'
            prepare(frontend, FRONTEND)
            (frontend / 'tsconfig.app.json').unlink()
            with self.assertRaisesRegex(ValueError, 'missing required project files'):
                prepare(Path(directory) / 'target', frontend)


if __name__ == "__main__":
    unittest.main()
