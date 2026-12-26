"""Keep configuration variables from replacing the native service environment."""
import os
import re
import sys

from runtime.component import read_overrides
from runtime.custom_env import validate_overrides as validate

DEFAULT_INTERNAL_PORT_BASE = 5301


def internal_port_base(values):
    raw = values.get('INTERNAL_PORT_BASE', str(DEFAULT_INTERNAL_PORT_BASE))
    if not isinstance(raw, str) or not re.fullmatch(r'[0-9]{4,5}', raw) or not 1024 <= int(raw) <= 65500:
        raise ValueError('Invalid INTERNAL_PORT_BASE (expected 1024..65500)')
    return int(raw)


if __name__ == '__main__':
    internal_port_base(os.environ)
    validate(read_overrides(sys.argv[1]))
