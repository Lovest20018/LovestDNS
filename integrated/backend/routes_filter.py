"""DNS filter management and active-policy checks."""
from flask import jsonify, request
import runtime_client


def dns_filter_status():
    return _filter_response('filter_status')


def dns_filter_check():
    if set(request.args) != {'domain'} or len(request.args.getlist('domain')) != 1:
        return jsonify({'error': '只接受一个待检查域名'}), 400
    return _filter_response('filter_check', request.args['domain'])


def dns_filter_action():
    from runtime.dns_filter import validate_action
    try:
        body = validate_action(request.get_json())
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    return _filter_response('filter_action', body, status=202)


def _filter_response(operation, payload=None, *, status=200):
    try:
        return jsonify(runtime_client.manager_request(operation, payload)), status
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400 if operation == 'filter_check' else 409
    except RuntimeError as exc:
        return jsonify({'error': str(exc)}), 503
