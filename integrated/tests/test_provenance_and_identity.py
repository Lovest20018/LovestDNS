"""Consumer-facing frozen fixtures must stay tied to actual provider behavior."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest

import server
from api_v1 import instance_identity
from test_integrated_api import anonymous, client, AUTH

ROOT = Path(__file__).resolve().parents[2]
PROVENANCE = ROOT / "scripts/source-provenance.py"


def test_source_provenance_covers_build_inputs_and_hashes_binary_bytes_exactly(tmp_path):
    fixture = tmp_path / 'source'
    files = {
        'scripts/browser.mjs': b'const value = 1;\r\n',
        'integrated/frontend/eslint.config.js': b'export default [];\r\n',
        'packaging/native/requirements.txt': b'Flask==3.1.1\r\n',
        'integrated/frontend/public/icon.png': b'\x89PNG\r\n\x1a\nbytes\r\n',
        'integrated/frontend/node_modules/ignored.js': b'ignored',
        'integrated/frontend/dist/ignored.png': b'ignored',
    }
    for name, data in files.items():
        path = fixture / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    summary = runpy.run_path(str(PROVENANCE))['source_summary']
    summary.__globals__.update(ROOT=fixture, SOURCE_ROOT_FILES=())
    actual = summary()['files']
    expected = {name: hashlib.sha256(data if name.endswith('.png') else data.replace(b'\r\n', b'\n')).hexdigest()
                for name, data in files.items() if 'ignored' not in name}
    assert actual == expected


@pytest.mark.parametrize("age,status,code", [(0, 200, None), (25, 200, None),
    (25.001, 503, "STALE_DATA"), (-0.001, 503, "STALE_DATA"),
    (None, 503, "STALE_DATA"), (True, 503, "STALE_DATA")])
def test_provider_freshness_exact_boundary(client, monkeypatch, age, status, code):
    now = 1792972800.0
    sample = {"schema_version": 1}
    sample["sampled_at"] = age if age is None or isinstance(age, bool) else now - age
    monkeypatch.setattr(server.runtime_client, "snapshot", lambda: sample)
    monkeypatch.setattr(server.runtime_client.time, "time", lambda: now)
    for operation in ("runtime", "metrics"):
        result = client[0].get("/api/v1/" + operation, headers=AUTH)
        assert result.status_code == status
        if code:
            assert result.get_json()["error"]["code"] == code and "data" not in result.get_json()


@pytest.mark.parametrize("trace_id", ["short", "with spaces here", "a" * 65, "trace-合法字符"])
def test_invalid_trace_ids_are_replaced(client, monkeypatch, trace_id):
    result = client[0].get("/api/v1/instance", headers={**AUTH, "X-Request-ID": trace_id})
    actual = result.headers["X-Request-ID"]
    assert actual != trace_id and re.fullmatch(r"[a-f0-9]{32}", actual)
    assert result.get_json()["meta"]["request_id"] == actual


def test_identity_survives_new_process_and_cloning_copies_identity(tmp_path):
    state = tmp_path / "state"
    with ThreadPoolExecutor(max_workers=4) as pool:
        identities = list(pool.map(lambda _: instance_identity(state), range(8)))
    assert len(set(identities)) == 1
    # A fresh interpreter models Web/worker restart without resetting state.
    program = "import sys; from pathlib import Path; from api_v1 import instance_identity; print(instance_identity(Path(sys.argv[1])))"
    result = subprocess.run([sys.executable, "-c", program, str(state)],
                            env={**os.environ, "PYTHONPATH": str(ROOT / "integrated/backend")},
                            capture_output=True, text=True, timeout=15, check=True)
    assert result.stdout.strip() == identities[0]
    clone = tmp_path / "clone"
    shutil.copytree(state, clone)
    assert instance_identity(clone) == identities[0]
    assert instance_identity(tmp_path / "new-volume") != identities[0]
