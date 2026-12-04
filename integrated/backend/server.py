"""Wire integrated domain handlers over the frozen standalone Flask application."""
from functools import partial, update_wrapper
import os
from pathlib import Path
import socket
import sys

from flask import jsonify
import app as base
from config_versions import revision as file_revision
from dns_wire import RECORD_TYPES, TYPE_NAMES, parse_response
from history import History
from installation import installation_summary
import runtime_client
import routes_config as config
import routes_devices as devices
import routes_diagnostics as diagnostics
import routes_filter as filtering
import routes_queries as queries
import routes_system as system
from api_v1 import register
from browser_auth import register as register_browser_auth
from software_update import register as register_software_update

app = base.app
if os.environ.get("SUITE_DIST_DIR"):
    app.static_folder = os.environ["SUITE_DIST_DIR"]
VERSION = "0.2.5"
STATE_DIR = Path(os.environ.get("SUITE_STATE_DIR", "/var/lib/paopaodns-suite"))
RUN_DIR = Path(os.environ.get("SUITE_RUN_DIR", "/run/paopaodns-suite"))
history = History(STATE_DIR)


def bind(handler):
    # Bind the shared instance context while retaining Flask endpoint names and
    # the server module's existing integration and fixture interfaces.
    return update_wrapper(partial(handler, sys.modules[__name__]), handler)


# Configuration and history.
SaveUnconfirmed = config.SaveUnconfirmed
safe_path = config.safe_path
_configuration_stamp = config._configuration_stamp
_configuration_bytes = config._configuration_bytes
_original_write = bind(config._original_write)
_write_with_history = bind(config._write_with_history)
historized_write = bind(config.historized_write)
_restore_failed_write = config._restore_failed_write
recover_configuration_history = bind(config.recover_configuration_history)
boot_env = bind(config.boot_env)
reload_info = bind(config.reload_info)
api_read_file = bind(config.api_read_file)
configuration_state = config.configuration_state
apply_plan = config.apply_plan
list_history = bind(config.list_history)
read_history = bind(config.read_history)
restore_history = bind(config.restore_history)
saved_file_revision = bind(config.saved_file_revision)

base._safe_path = safe_path
base._atomic_write = historized_write
base._restore_failed_write = _restore_failed_write
base._runtime_env = boot_env
base._file_reload_info = reload_info
app.view_functions['api_read_file'] = api_read_file
app.before_request(recover_configuration_history)
app.get('/api/config/state')(configuration_state)
app.get('/api/config/apply-plan')(apply_plan)
app.get('/api/history/<filename>')(list_history)
app.get('/api/history/<filename>/<int:revision>')(read_history)
app.post('/api/history/<filename>/<int:revision>/restore')(restore_history)

# Diagnostic transports and shared admission limits for legacy and v1.
DNS_RESOLUTION_TIMEOUT = diagnostics.DNS_RESOLUTION_TIMEOUT
DNS_RESOLUTION_SLOTS = diagnostics.DNS_RESOLUTION_SLOTS
diagnostic_default_port = bind(diagnostics.diagnostic_default_port)
_normalize_diagnostic_port = bind(diagnostics._normalize_diagnostic_port)
_validate_diagnostic_address = diagnostics._validate_diagnostic_address
_diagnostic_addresses = bind(diagnostics._diagnostic_addresses)
_exchange_dns = bind(diagnostics._exchange_dns)
_diagnostic_target = bind(diagnostics._diagnostic_target)
_dns_test = bind(diagnostics._dns_test)
_health_check = bind(diagnostics._health_check)
_limited_diagnostic = bind(diagnostics._limited_diagnostic)

base.DNS_TEST_SERVER = os.environ.get('DNS_TEST_SERVER', '127.0.0.1')
base.DNS_RECORD_TYPES = RECORD_TYPES
base.DNS_TYPE_NAMES = TYPE_NAMES
base._parse_dns_response = parse_response
base._exchange_dns = _exchange_dns
base._normalize_dns_port = _normalize_diagnostic_port
for name, handler in (('api_dns_test', _dns_test), ('api_dns_compare', base.api_dns_compare),
                      ('api_health_check', _health_check)):
    view = _limited_diagnostic(handler)
    setattr(base, name, view)
    app.view_functions[name] = view

# Query recording, source devices and DNS filters (v1 handlers).
_query_records = bind(queries._query_records)
_query_records_params = bind(queries._query_records_params)
query_recording_status = bind(queries.query_recording_status)
query_recording_configure = bind(queries.query_recording_configure)
query_records_clear = bind(queries.query_records_clear)
query_records_recent = bind(queries.query_records_recent)
query_records_summary = bind(queries.query_records_summary)
source_device_pending = bind(queries.source_device_pending)
source_mac_evidence = bind(queries.source_mac_evidence)
_source_device_inodes = devices._source_device_inodes
_ensure_source_devices = bind(devices._ensure_source_devices)
_source_device_db = bind(devices._source_device_db)
_source_devices = bind(devices._source_devices)
source_devices_list = bind(devices.source_devices_list)
source_devices_write = bind(devices.source_devices_write)
source_device_groups = bind(devices.source_device_groups)
source_mac_settings = bind(devices.source_mac_settings)
dns_filter_status = filtering.dns_filter_status
dns_filter_check = filtering.dns_filter_check
dns_filter_action = filtering.dns_filter_action
_filter_response = filtering._filter_response

# Instance information, runtime, maintenance and static assets.
build_info = system.build_info
capabilities = bind(system.capabilities)
maintenance_tasks = system.maintenance_tasks
maintenance_task = system.maintenance_task
submit_task = system.submit_task
runtime = system.runtime
core_logs = bind(system.core_logs)
serve_spa = bind(system.serve_spa)
security_headers = system.security_headers

app.get('/api/capabilities')(capabilities)
app.get('/api/maintenance/tasks')(maintenance_tasks)
app.post('/api/maintenance/tasks')(submit_task)
app.get('/api/runtime')(runtime)
app.get('/api/core-logs/<component>')(core_logs)
app.view_functions['serve_spa'] = serve_spa
app.after_request(security_headers)
app.after_request(saved_file_revision)

register(sys.modules[__name__])
register_browser_auth(sys.modules[__name__])
register_software_update(sys.modules[__name__])
