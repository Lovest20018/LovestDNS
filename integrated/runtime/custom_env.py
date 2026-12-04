"""Parse the assignment format accepted by the configuration API."""
import re

ASSIGNMENT = re.compile(r'([_a-zA-Z0-9]+)="([^"]*)"')


def parse_overrides(data, *, strict=True):
    values = {}
    for number, raw in enumerate(data.decode("utf-8-sig").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = ASSIGNMENT.fullmatch(line)
        if match:
            values[match[1]] = match[2]
        elif strict:
            raise ValueError(f'custom_env.ini 第 {number} 行需要 KEY="VALUE" 格式')
    return values
