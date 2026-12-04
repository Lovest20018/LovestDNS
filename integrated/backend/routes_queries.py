"""Query recording, filtered analytics and observed-source IPC reads."""
import re

from flask import jsonify, request
import runtime_client
from runtime import source_devices
from routes_devices import _ensure_source_devices


def _query_records(server, payload):
    from runtime.query_recorder import QueryRetry, validate_request
    try:
        normalized = validate_request(dict(payload))
        operation = normalized['operation']
        if (operation in ('observed_sources', 'mac_evidence') or normalized.get('group') == 'devices'
                or normalized.get('device_id')):
            _ensure_source_devices(server)
        value = runtime_client.query_records_request(normalized)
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
