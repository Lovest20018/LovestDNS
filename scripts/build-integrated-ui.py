"""Build the native console in a clean build directory."""
import argparse
import hashlib
import json
from pathlib import Path
import runpy
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def assemble(target):
    target = Path(target)
    # Validate the resolved cleanup boundary before touching an incremental tree.
    build_root = ROOT / '.build'
    if (build_root.resolve() != build_root or target.is_symlink()
            or getattr(target, 'is_junction', lambda: False)()
            or target.resolve().parent != build_root):
        raise ValueError('UI build target must be a direct directory under .build')
    target.mkdir(parents=True, exist_ok=True)
    for child in target.iterdir():
        if child.name == 'node_modules':
            continue
        if child.is_symlink() or child.is_file():
            child.unlink()
        elif getattr(child, 'is_junction', lambda: False)():
            child.rmdir()
        else:
            shutil.rmtree(child)
    runpy.run_path(str(ROOT / "packaging/integrated/prepare_frontend.py"))["prepare"](
        target, ROOT / "integrated/frontend")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--reuse-dependencies", action="store_true", help="Reuse .build/integrated-web/node_modules for local development")
    args = parser.parse_args()
    target = ROOT / ".build/integrated-web"
    assemble(target)
    npm = shutil.which("npm.cmd" if sys.platform == "win32" else "npm")
    if not npm:
        raise SystemExit("Node.js/npm is required")
    modules = target / "node_modules"
    if modules.is_symlink() or getattr(modules, 'is_junction', lambda: False)():
        raise SystemExit("Remove the linked node_modules from the build directory before installing or reusing dependencies")
    if args.reuse_dependencies and not modules.exists():
        raise SystemExit("Build dependencies are missing; omit --reuse-dependencies to install them from the integrated lockfile")
    accepted_build_advisories = []
    if not args.reuse_dependencies:
        subprocess.run([npm, "ci", "--no-audit"], cwd=target, check=True)
        accepted_build_advisories = runpy.run_path(str(ROOT / "packaging/integrated/audit_frontend.py"))["audit"](target, npm)
    subprocess.run([npm, "run", "build"], cwd=target, check=True)
    subprocess.run([npm, "run", "lint"], cwd=target, check=True)
    # Keep the text and version of each runtime dependency with the generated UI.
    packages = json.loads((target / 'package-lock.json').read_text(encoding='utf-8'))['packages']
    notices = []
    for name, entry in sorted(packages.items()):
        if not name or entry.get('dev'):
            continue
        folder = target / name
        license_file = next((path for path in folder.iterdir()
                             if path.is_file() and path.name.lower() in ('license', 'license.txt', 'license.md')), None)
        if license_file is None:
            raise ValueError('Missing frontend dependency license: ' + name)
        notices.append(f"{name} {entry['version']}\n{license_file.read_text(encoding='utf-8')}")
    (target / 'dist/THIRD-PARTY.txt').write_text('\n\n'.join(notices), encoding='utf-8')
    manifest = {
        'schema_version': 1,
        'source_commit': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
        'working_tree_modified': bool(subprocess.check_output(['git', 'status', '--porcelain'], cwd=ROOT, text=True).strip()),
        'dependency_mode': 'development-reuse' if args.reuse_dependencies else 'npm-ci',
        'accepted_build_advisories': accepted_build_advisories,
        'lock_sha256': hashlib.sha256((target / 'package-lock.json').read_bytes()).hexdigest(),
        'node_version': subprocess.check_output([shutil.which('node'), '--version'], text=True).strip(),
        'source_snapshot': runpy.run_path(str(ROOT / 'scripts/source-provenance.py'))['source_summary'](),
        'artifacts': {str(path.relative_to(target / 'dist')).replace('\\', '/'): hashlib.sha256(path.read_bytes()).hexdigest()
                      for path in sorted((target / 'dist').rglob('*')) if path.is_file()},
    }
    (target / 'dist/build-manifest.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
    print(f"Integrated UI: {target / 'dist'}")


if __name__ == "__main__":
    main()
