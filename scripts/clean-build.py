"""Remove local .build outputs while keeping reusable development dependencies."""
import argparse
from pathlib import Path
import shutil
import stat

ROOT = Path(__file__).resolve().parents[1]


def is_junction(path):
    if hasattr(path, 'is_junction'):
        return path.is_junction()
    # Windows junctions must be removed as links on Python 3.11 as well.
    try:
        tag = getattr(stat, 'IO_REPARSE_TAG_MOUNT_POINT', None)
        return tag is not None and getattr(path.lstat(), 'st_reparse_tag', None) == tag
    except FileNotFoundError:
        return False


def is_link(path):
    return path.is_symlink() or is_junction(path)


def clean_build(root=ROOT, *, dry_run=False, keep_venv=True, keep_web_deps=True):
    root = Path(root).resolve(strict=True)
    build = root / '.build'
    if is_link(build) or build.resolve() != build:
        raise ValueError('Refusing a linked .build directory')
    if not build.exists():
        return []
    if not build.is_dir():
        raise ValueError('.build must be a directory')

    paths = []
    for child in sorted(build.iterdir()):
        if keep_venv and child.name == 'py312-venv':
            continue
        if (keep_web_deps and child.name == 'integrated-web'
                and child.is_dir() and not is_link(child) and child.resolve() == child):
            modules = child / 'node_modules'
            if modules.exists() or is_link(modules):
                paths.extend(entry for entry in sorted(child.iterdir()) if entry != modules)
                continue
        paths.append(child)

    if not dry_run:
        for path in paths:
            if (path.parent not in {build, build / 'integrated-web'}
                    or path.parent.resolve(strict=True) != path.parent):
                raise ValueError('Refusing to clean a path outside .build')
            if path.is_symlink():
                path.unlink()
            elif is_junction(path):
                path.rmdir()
            elif path.is_dir():
                if path.resolve() != path:
                    raise ValueError('Refusing to traverse a linked build directory')
                shutil.rmtree(path)
            else:
                path.unlink()
    return paths


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dry-run', action='store_true', help='List entries without removing them')
    parser.add_argument('--keep-venv', action=argparse.BooleanOptionalAction, default=True,
                        help='Keep .build/py312-venv (default: true)')
    parser.add_argument('--keep-web-deps', action=argparse.BooleanOptionalAction, default=True,
                        help='Keep .build/integrated-web/node_modules (default: true)')
    args = parser.parse_args(argv)
    root = ROOT.resolve()
    paths = clean_build(root, dry_run=args.dry_run, keep_venv=args.keep_venv, keep_web_deps=args.keep_web_deps)
    for path in paths:
        print(f'{"Would remove" if args.dry_run else "Removed"} {path.relative_to(root).as_posix()}')
    print(f'{len(paths)} entries {"selected" if args.dry_run else "removed"}.')


if __name__ == '__main__':
    main()
