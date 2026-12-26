"""Query recording, filtered analytics and observed-source IPC reads."""
import math
import re

from flask import jsonify, request
import runtime_client
from runtime import source_devices
from routes_devices import _ensure_source_devices


def _valid_timing_summary(value):
    """Check new IPC fields as a group, accepting snapshots from older recorders."""
    from runtime.query_store import SLOW_THRESHOLD_MS

    def count(n, limit):
        return type(n) is int and type(limit) is int and 0 <= n <= limit

    def durations(row):
        if not isinstance(row, dict) or not {'mean_elapsed_ms', 'p95_elapsed_ms'} <= row.keys():
            return False
        pair = row['mean_elapsed_ms'], row['p95_elapsed_ms']
        return pair == (None, None) or all(type(ms) in (int, float) and 0 <= ms < math.inf for ms in pair)

    if not isinstance(value, dict):
        return False
    if not {'slow_count', 'slow_threshold_ms', 'unknown_path'}.intersection(value):
        return True
    unknown = value.get('unknown_path')
    buckets = value.get('buckets')
    if (value.get('slow_threshold_ms') != SLOW_THRESHOLD_MS
            or not count(value.get('slow_count'), value.get('latency_samples'))
            or not durations(unknown) or not count(unknown.get('count'), value.get('total'))
            or not isinstance(buckets, list)):
        return False
    for key in ('resolution_paths', 'resolution_triggers'):
        if not isinstance(value.get(key), list) or not all(map(durations, value[key])):
            return False
    return (all(isinstance(b, dict) and count(b.get('slow'), b.get('count'))
                and count(b.get('failed'), b.get('count')) for b in buckets)
            and sum(b['slow'] for b in buckets) == value['slow_count'])


def _query_records(server, payload):
    from runtime.query_recorder import QueryRetry, validate_request
    try:
        normalized = validate_request(dict(payload))
        operation = normalized['operation']
        if (operation in ('observed_sources', 'mac_evidence') or normalized.get('group') == 'devices'
                or normalized.get('device_id')):
            _ensure_source_devices(server)
        value = runtime_client.query_records_request(normalized)
        if operation == 'analytics' and not _valid_timing_summary(value):
            raise RuntimeError('查询记录统计格式无效')
        if operation in ('recent', 'analytics', 'observed_sources', 'mac_evidence'):
            from api_v1 import instance_identity
            value = {**value, 'instance_id': instance_identity(server.STATE_DIR)}
        return jsonify(value)
    except source_devices.SourceConflict as exc:
        return jsonify({'error': str(exc)}), 409
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    except QueryRetry as exc:
        return jsonify({'error': str(exc)}), 503, {'Retry-After': '1'}
    except RuntimeError as exc:
        return jsonify({'error': str(exc)}), 503


def query_recording_status(server):
    return _query_records(server, {'operation': 'status'})


def query_recording_configure(server):
    body = request.get_json()
    if not isinstance(body, dict) or set(body) != {'enabled'} or type(body['enabled']) is not bool:
        return jsonify({'error': '只接受 enabled 布尔值'}), 400
    return _query_records(server, {'operation': 'configure', **body})


def query_records_clear(server):
    return _query_records(server, {'operation': 'clear'})


def query_records_recent(server):
    from runtime.query_recorder import RECORD_FILTERS, RECORD_NUMBERS
    # The HTTP query and IPC request share an allowlist, including min_elapsed_ms and its bounds.
    if any(key in request.args and not request.args[key] for key in ('route', 'trigger')):
        return jsonify({'error': '分流筛选条件不能为空'}), 400
    return _query_records_params(server, 'recent', RECORD_FILTERS, RECORD_NUMBERS)


def query_records_summary(server):
    return _query_records_params(server, 'analytics', {'hours', 'group'}, {'hours'}, hours=1)


def source_device_pending(server):
    from runtime.query_recorder import OBSERVED_NUMBERS
    return _query_records_params(server, 'observed_sources', {*OBSERVED_NUMBERS, 'search', 'catalog_revision'},
                                 OBSERVED_NUMBERS, hours=1, offset=0, limit=25)


def source_mac_evidence(server):
    return _query_records_params(server, 'mac_evidence', {'ip'}, {})


def _query_records_params(server, operation, allowed, numbers, **defaults):
    if set(request.args) - allowed or any(len(request.args.getlist(k)) != 1 for k in request.args):
        return jsonify({'error': '查询筛选参数无效'}), 400
    payload = {'operation': operation, **request.args.to_dict()}
    try:
        for key in numbers:
            if key in payload:
                if not re.fullmatch(r'[0-9]{1,19}', payload[key]):
                    raise ValueError('数值筛选参数无效')
                payload[key] = int(payload[key])
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    return _query_records(server, {**defaults, **payload})
