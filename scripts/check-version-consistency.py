"""Check the release version in the server, installer, docs and v1 manifest."""
import ast
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
VERSION = r'\d+\.\d+\.\d+(?:-[0-9A-Za-z]+(?:[.-][0-9A-Za-z]+)*)?'
DOCS = {
    'README.md': (r'\[下载 v(VERSION)\]', r'releases/(?:tag|download)/v(VERSION)(?=[)/])',
                  r'docs/releases/v(VERSION)\.md', r'--version (VERSION)\s'),
    'docs/project-layout.md': (r'当前正式版为 `(VERSION)`',),
    'docs/roadmap.md': (r'^v(VERSION) 正式发布', r'v(VERSION) 的尾延迟表现'),
    'docs/lovestdns-native-deployment.md': (r'releases/download/v(VERSION)/', r'默认选择 `(VERSION)`',
                                           r'cd lovestdns-(VERSION)\s', r'releases/v(VERSION)\.md',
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
        'docs/contracts/v1/manifest.json': lambda text: [json.loads(text)['candidate_version']],
    }
    versions, failures = {}, []
    for name in (*sources, *DOCS):
        try:
            content = (root / name).read_text(encoding='utf-8')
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
    for name, values in versions.items():
        if name != server and values != [expected]:
            failures.append(f'{name}: found {values!r}, expected {expected!r} from {server}')
    return expected, failures


if __name__ == '__main__':
    version, errors = check(ROOT)
    if errors:
        print('\n'.join(errors), file=sys.stderr)
        raise SystemExit(1)
    print(f'Release version is consistent across 7 files ({version}).')
