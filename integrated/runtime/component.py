"""Execute a fixed component with the environment captured during bootstrap."""
import json
import os
from pathlib import Path
import re
import time

try:
    import tomllib
except ModuleNotFoundError:  # Ubuntu 22.04 / Python 3.10
    import tomli as tomllib

from runtime.custom_env import parse_overrides


def read_overrides(path):
    return parse_overrides(Path(path).read_bytes(), strict=False)


def filter_command(command, env, binary, state, run):
    if not binary.is_file():
        return command
    env['LOVESTDNS_FILTER_STATE'] = str(Path(state) / 'dns-filter')
    env['LOVESTDNS_FILTER_RUN'] = str(run)
    return [str(binary), *command[1:]]


def prepare_unbound(role, directory="/tmp"):
    if role not in {"raw", "forward"}:
        raise ValueError("Unknown Unbound role")
    path = Path(directory) / f"unbound_{role}.conf"
    text = path.read_text()
    # Apply to generated runtime files too: an existing /data template predates
    # the patched image template and must still get a separate local endpoint.
    match = re.search(r"(?m)^remote-control:\s*$", text)
    if match:
        following = re.search(r"(?m)^[a-zA-Z][\w-]*:", text[match.end():])
        end = match.end() + following.start() if following else len(text)
        block = text[match.end():end]
        block = re.sub(r"(?m)^\s+(?:control-enable|control-interface|control-use-cert):[^\n]*\n?", "", block)
        text = text[:match.end()] + f'\n    control-enable: yes\n    control-interface: /tmp/uc_{role}.sock\n    control-use-cert: no\n' + block + text[end:]
    else:
        text += f'\nremote-control:\n    control-enable: yes\n    control-interface: /tmp/uc_{role}.sock\n    control-use-cert: no\n'
    path.write_text(text)


def preserve_dnscrypt_defaults(path):
    """Keep the initial independent upgrade on the existing protocol policy."""
    info_path = Path(os.environ.get('SUITE_BUILD_INFO', '/opt/lovestdns/current/build-info.json'))
    try:
        components = json.loads(info_path.read_text()).get('components') or {}
    except FileNotFoundError:
        return
    if 'dnscrypt' not in components.get('selected', []):
        return
    path = Path(path)
    value = path.read_text()
    settings = tomllib.loads(value)
    # Insert defaults at TOML's top level, preserving explicit user choices.
    defaults = {'pqdnscrypt': 'false', 'lb_strategy': "'p2'"}
    missing = [f'{name} = {setting}' for name, setting in defaults.items() if name not in settings]
    if missing:
        path.write_text('# LovestDNS: preserve pre-upgrade protocol and resolver selection.\n' + '\n'.join(missing) + '\n' + value)


def has_port(value):
    return isinstance(value, str) and bool(re.search(r":[0-9]+$", value))


def wait_redis():
    from runtime.observer import redis_stats
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        try:
            if redis_stats()["loading"] == 0:
                return
        except (OSError, ValueError):
            pass
        time.sleep(1)
    raise TimeoutError("Redis did not become ready within 120 seconds")
