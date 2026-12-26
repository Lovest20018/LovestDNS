"""Create an isolated test baseline from a verified native archive or locked bundle."""
import argparse
import hashlib
import json
from pathlib import Path
import runpy
import shutil
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument('--package', type=Path)
    inputs.add_argument('--bundle', type=Path)
    parser.add_argument('--sha256', help='Trusted native archive SHA-256')
    args = parser.parse_args()
    if args.output.exists():
        parser.error('Output must be a new directory')
    bundle = runpy.run_path(str(ROOT / 'packaging/components/bundle.py'))
    if args.bundle:
        lock = json.loads((ROOT / 'packaging/components.lock.json').read_text())
        bundle['install'](args.bundle, args.output, lock)
    else:
        if not args.sha256 or hashlib.sha256(args.package.read_bytes()).hexdigest() != args.sha256:
            parser.error('Missing or incorrect native archive digest')
        extract = runpy.run_path(str(ROOT / 'scripts/refresh-native-package.py'))['extract']
        verify = runpy.run_path(str(ROOT / 'packaging/native/install.py'))['verify_package']
        with tempfile.TemporaryDirectory() as directory:
            package, _ = extract(args.package, Path(directory))
            manifest = verify(package)
            for names in bundle['NAMES'].values():
                if any('core/' + name not in manifest['files'] for name in names):
                    raise ValueError('Incomplete native baseline')
            for name in ('core', 'lib', 'libexec', 'components'):
                if (package / name).is_dir():
                    shutil.copytree(package / name, args.output / name)
    print('Verified baseline:', args.output)


if __name__ == '__main__':
    main()
