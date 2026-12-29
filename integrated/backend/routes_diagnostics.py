"""Bounded DNS diagnostic resolution and diagnostic handlers."""
from concurrent.futures import Future, TimeoutError as FutureTimeoutError
import ipaddress
import os
import socket
import struct
import threading
import time

from flask import g, has_request_context, jsonify, request
from werkzeug.exceptions import BadRequest
import app as base
from runtime.admission import CapacityBusy, slots

DNS_RESOLUTION_TIMEOUT = 1.0
DNS_RESOLUTION_SLOTS = threading.BoundedSemaphore(8)
_original_dns_port = base._normalize_dns_port


def diagnostic_default_port(server):
    if has_request_context() and 'diagnostic_port' in g:
        return g.diagnostic_port
    port = base.DNS_TEST_PORT
    if 'DNS_TEST_PORT' not in os.environ:
        raw = os.environ.get('SUITE_DNS_PORT')
        if not raw:
            env = server.boot_env()
            raw = env.get('DNSPORT') if env.get('CNAUTO') == 'no' else None
        port, _ = _original_dns_port(raw)
        port = port or base.DNS_TEST_PORT
    if has_request_context():
        g.diagnostic_port = port
    return port


def _normalize_diagnostic_port(server, port):
    return _original_dns_port(diagnostic_default_port(server) if port in (None, '') else port)


def _validate_diagnostic_address(ip):
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_link_local or ip.is_unspecified or ip.is_multicast or str(ip) == '255.255.255.255':
        raise BadRequest('DNS target must be a unicast address outside link-local ranges')


def _diagnostic_addresses(server, host, port, kind, deadline):
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        _validate_diagnostic_address(ip)
        if ip.version == 4:
            return [(socket.AF_INET, kind, 0, '', (str(ip), port))]
        if ip.scope_id is None:
            return [(socket.AF_INET6, kind, 0, '', (str(ip), port, 0, 0))]

    resolve_slots = server.DNS_RESOLUTION_SLOTS
    if not resolve_slots.acquire(blocking=False):
        raise TimeoutError('DNS server address resolution is busy')
    result = Future()

    def resolve():
        try:
            result.set_result(socket.getaddrinfo(host, port, socket.AF_UNSPEC, kind))
        except Exception as exc:
            result.set_exception(exc)
        finally:
            resolve_slots.release()

    try:
        threading.Thread(target=resolve, name='diagnostic-resolver', daemon=True).start()
    except RuntimeError:
        resolve_slots.release()
        raise OSError('DNS server address resolution could not start') from None
    try:
        addresses = result.result(timeout=min(server.DNS_RESOLUTION_TIMEOUT, deadline - time.monotonic()))
    except (TimeoutError, FutureTimeoutError):
        raise TimeoutError('DNS server address lookup timed out') from None
    for _, _, _, _, address in addresses:
        _validate_diagnostic_address(ipaddress.ip_address(address[0]))
    return addresses


def _exchange_dns(context, query, server, port, tcp=False):
    kind = socket.SOCK_STREAM if tcp else socket.SOCK_DGRAM
    deadline = time.monotonic() + base.DNS_TEST_TIMEOUT
    addresses = _diagnostic_addresses(context, server, port, kind, deadline)
    last_error = OSError('No DNS server address available')
    for family, sock_type, protocol, _, address in addresses:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError('DNS query timed out')
        try:
            # Connect to the same numeric address that passed validation.
            with socket.socket(family, sock_type, protocol) as connection:
                connection.settimeout(remaining)
                connection.connect(address)
                if tcp:
                    connection.sendall(struct.pack('!H', len(query)) + query)
                    size = struct.unpack('!H', base._recv_exact(connection, 2, deadline))[0]
                    return base._recv_exact(connection, size, deadline)
                connection.send(query)
                return connection.recv(65535)
        except OSError as exc:
            last_error = exc
    raise last_error


def _diagnostic_target(server, params):
    host, host_error = base._normalize_dns_server(params.get('server') or base.DNS_TEST_SERVER)
    port, port_error = _normalize_diagnostic_port(server, params.get('port'))
    return host, port, host_error or port_error


def _dns_test(server):
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({'error': 'Expected a JSON object'}), 400
    domain, domain_error = base._normalize_domain(body.get('domain', ''))
    record, record_error = base._normalize_record_type(body.get('record_type', 'A'))
    host, port, target_error = _diagnostic_target(server, body)
    transport = body.get('transport', 'udp')
    error = domain_error or record_error or target_error
    if transport not in ('udp', 'tcp'):
        error = error or 'Transport must be udp or tcp'
    if error:
        return jsonify({'error': error}), 400
    if transport == 'tcp':
        return jsonify(base._dns_lookup(domain, record, host, port, transport))
    return jsonify(base._dns_lookup(domain, record, host, port))


def _health_check(server):
    host, port, error = _diagnostic_target(server, request.args)
    if error:
        return jsonify({'error': error}), 400
    return jsonify(base._run_health_check(host, port))


def _limited_diagnostic(server, view):
    # Both legacy and v1 routes use the same cross-worker admission boundary.
    def limited(*args, **kwargs):
        try:
            with slots(server.RUN_DIR / 'diagnostic-slots', 2):
                return view(*args, **kwargs)
        except BadRequest as exc:
            return jsonify({'error': exc.description}), 400
        except CapacityBusy as exc:
            response = jsonify({'error': str(exc)})
            response.status_code = 503
            response.headers['Retry-After'] = '1'
            return response
    return limited
