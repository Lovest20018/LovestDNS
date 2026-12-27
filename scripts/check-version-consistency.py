"""Check the release version in the server, installer, docs and lifecycle checks."""
import ast
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
VERSION = r'\d+\.\d+\.\d+(?:-[0-9A-Za-z]+(?:[.-][0-9A-Za-z]+)*)?'
DOCS = {
    'README.md': (r'\[下载 v(VERSION)\]', r'releases/(?:tag|download)/v(VERSION)(?=[)/])',
                  r'--version (VERSION)\s'),
    'docs/README.md': (r'当前源码版本（`v(VERSION)`）',),
    'integrated/README.md': (r'当前源码版本为 `(VERSION)`',),
    '.github/workflows/native-package.yml': (r'candidate_version: "(VERSION)"',),
    'scripts/test-native-lifecycle.py': (r"CANDIDATE = '(VERSION)'",),
    'docs/verification.md': (r'当前源码版本为 `(VERSION)`',),
    'docs/project-layout.md': (r'当前源码版本为 `(VERSION)`',),
    'docs/roadmap.md': (r'^v(VERSION) 面向', r'v(VERSION) 的尾延迟表现'),
    'docs/lovestdns-native-deployment.md': (r'v(VERSION) 正式版', r'releases/download/v(VERSION)/', r'默认选择 `(VERSION)`',
                                           r'cd lovestdns-(VERSION)\s',
                                           r'--version (VERSION)\s'),
}


def constant(source, name):
    values = [statement.value for statement in ast.parse(source).body if isinstance(statement, ast.Assign)
              and any(isinstance(target, ast.Name) and target.id == name for target in statement.targets)]
    if len(values) != 1 or not isinstance(values[0], ast.Constant) or not isinstance(values[0].value, str):
        raise ValueError(f'Expected one literal {name} assignment')
    return values[0].value


def check(root):
    sources = {
        'integrated/backend/server.py': lambda text: [constant(text, 'VERSION')],
        'install.py': lambda text: [constant(text, 'DEFAULT_VERSION')],
    }
    versions, failures, contents = {}, [], {}
    for name in (*sources, *DOCS):
        try:
            content = contents[name] = (root / name).read_text(encoding='utf-8')
            if name in sources:
                versions[name] = sources[name](content)
            else:
                matches = [re.findall(pattern.replace('VERSION', VERSION), content, re.M) for pattern in DOCS[name]]
                if not all(matches):
                    failures.append(f'{name}: missing a release version reference')
                versions[name] = sorted({value for group in matches for value in group})
        except (SyntaxError, ValueError, OSError, KeyError, TypeError) as error:
            failures.append(f'{name}: {error}')
    server = 'integrated/backend/server.py'
    expected, = versions.get(server, [None])
    if not isinstance(expected, str) or not re.fullmatch(VERSION, expected):
        failures.append(f'{server}: invalid VERSION {expected!r}')
    # Candidate sources must not make the installer download an unpublished tag.
    downloads = {'install.py', 'README.md', 'docs/lovestdns-native-deployment.md'}
    stable = versions.get('install.py', [None])[0] if expected and '-' in expected else expected
    if not stable or not re.fullmatch(r'\d+\.\d+\.\d+', stable):
        failures.append(f'Invalid stable download version: {stable!r}')
    for name, values in versions.items():
        reference = stable if name in downloads else expected
        if values != [reference]:
            origin = 'install.py' if name in downloads and stable != expected else server
            failures.append(f'{name}: found {values!r}, expected {reference!r} from {origin}')
    for name in ('README.md', 'docs/README.md', 'docs/lovestdns-native-deployment.md'):
        if name in contents and f'releases/v{expected}.md' not in contents[name]:
            failures.append(f'{name}: missing release notes for {expected}')
    if not (root / 'docs/releases' / f'v{expected}.md').is_file():
        failures.append(f'Missing release notes file for {expected}')
    return expected, failures


if __name__ == '__main__':
    version, errors = check(ROOT)
    if errors:
        print('\n'.join(errors), file=sys.stderr)
        raise SystemExit(1)
    print(f'Source and stable download versions checked across {2 + len(DOCS)} files ({version}).')
