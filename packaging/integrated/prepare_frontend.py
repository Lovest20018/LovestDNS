"""Copy the self-contained integrated UI into a build directory."""
from pathlib import Path
import shutil
import sys


def prepare(root, frontend):
    root, frontend = Path(root), Path(frontend)
    required = ('index.html', 'package.json', 'package-lock.json', 'eslint.config.js',
                'tsconfig.json', 'tsconfig.app.json', 'tsconfig.node.json', 'vite.config.ts',
                'src/App.tsx', 'src/api.ts', 'src/main.tsx', 'src/types.ts')
    if not all((frontend / path).is_file() for path in required):
        raise ValueError('Integrated frontend is missing required project files')
    shutil.copytree(frontend, root, dirs_exist_ok=True, copy_function=shutil.copyfile,
                    ignore=shutil.ignore_patterns('node_modules', 'dist', 'dist-ssr',
                                                  '__pycache__', '.vite', '*.tsbuildinfo'))


if __name__ == "__main__":
    prepare(*sys.argv[1:])
