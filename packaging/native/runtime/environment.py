"""Keep configuration variables from replacing the native service environment."""
from fnmatch import fnmatchcase
import os
import re
import sys

from runtime.component import read_overrides

RESERVED = ('PATH', 'PYTHON*', 'LOVESTDNS_*', 'LD_*', 'BASH_ENV', 'ENV',
            'SUITE_STATE_DIR', 'SUITE_RUN_DIR', 'SUITE_DIST_DIR', 'SUITE_BUILD_INFO',
            'SUITE_DNS_PORT', 'SUITE_READ_TOKEN', 'WEB_*', 'DNSPORT', 'DNS_TEST_*',
            'DNS_BIND_ADDRESS', 'FORWARD_BIND_ADDRESS', 'INTERNAL_PORT_BASE')
DEFAULT_INTERNAL_PORT_BASE = 5301


def internal_port_base(values):
    raw = values.get('INTERNAL_PORT_BASE', str(DEFAULT_INTERNAL_PORT_BASE))
    if not isinstance(raw, str) or not re.fullmatch(r'[0-9]{4,5}', raw) or not 1024 <= int(raw) <= 65500:
        raise ValueError('Invalid INTERNAL_PORT_BASE (expected 1024..65500)')
    return int(raw)


def validate(values):
    if any(fnmatchcase(key, pattern) for key in values for pattern in RESERVED):
        raise ValueError('Reserved runtime environment key in custom_env.ini; use the systemd instance configuration')


if __name__ == '__main__':
    internal_port_base(os.environ)
    validate(read_overrides(sys.argv[1]))
