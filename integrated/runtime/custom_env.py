"""Parse the assignment format accepted by the configuration API."""
from fnmatch import fnmatchcase
import re

RESERVED = ('PATH', 'PYTHON*', 'LOVESTDNS_*', 'LD_*', 'BASH_ENV', 'ENV',
            'SUITE_STATE_DIR', 'SUITE_RUN_DIR', 'SUITE_DIST_DIR', 'SUITE_BUILD_INFO',
            'SUITE_DNS_PORT', 'SUITE_READ_TOKEN', 'WEB_*', 'DNSPORT', 'DNS_TEST_*',
            'DNS_BIND_ADDRESS', 'FORWARD_BIND_ADDRESS', 'INTERNAL_PORT_BASE', 'REDIS_MAXMEMORY_MB')


def validate_overrides(values):
    if any(fnmatchcase(key, pattern) for key in values for pattern in RESERVED):
        raise ValueError('Reserved runtime environment key in custom_env.ini; use the systemd instance configuration')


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
