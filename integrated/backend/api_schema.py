"""Concrete OpenAPI 3.1 schemas, shared by docs and response contract tests."""
import re
from api_v1 import DIAGNOSTIC_OPERATIONS, OPERATIONS, READ_OPERATIONS


def ref(name):
    return {"$ref": "#/components/schemas/" + name}


def obj(properties, required=()):
    return {"type": "object", "properties": properties, "required": list(required)}


def array(items, **kwargs):
    return {"type": "array", "items": items, **kwargs}


def dictionary(values):
    return {"type": "object", "additionalProperties": values}


def openapi_document(version):
    text = {"type": "string"}
    boolean = {"type": "boolean"}
    number = {"type": "number"}
    nonnegative = {"type": "number", "minimum": 0}
    integer = {"type": "integer", "minimum": 0}
    nullable_number = {"type": ["number", "null"], "minimum": 0}
    nullable_text = {"type": ["string", "null"]}
    timestamp = {"type": "number", "description": "Unix UTC 时间戳，单位秒，可含小数"}
    port = {"type": "integer", "minimum": 1, "maximum": 65535}
    digest = {"type": "string", "pattern": "^[a-f0-9]{64}$"}
    nullable_digest = {"type": ["string", "null"], "pattern": "^[a-f0-9]{64}$"}
    file_version = {"type": "string", "pattern": "^(?:[a-f0-9]{64}|missing)$"}
    record_types = ["A", "AAAA", "CNAME", "NS", "MX", "TXT", "SRV", "PTR", "SVCB", "HTTPS"]
    states = ["queued", "running", "succeeded", "failed", "interrupted"]
    conditions = {"auto_reload": boolean, "requires_reload": boolean, "requires_restart": boolean,
                  "watched_now": boolean, "condition": text, "verified": {"type": "boolean", "const": False}}
    schemas = {
        "Meta": obj({"api_version": {"type": "string", "const": "1"}, "request_id": {"type": "string", "pattern": "^[A-Za-z0-9_-]{8,64}$"}}, ["api_version", "request_id"]),
        "Error": obj({"error": obj({"code": {"type": "string", "enum": ["INVALID_ARGUMENT", "UNAUTHORIZED", "FORBIDDEN", "API_DISABLED", "NOT_FOUND", "METHOD_NOT_ALLOWED", "CONFLICT", "PRECONDITION_FAILED", "PAYLOAD_TOO_LARGE", "UNSUPPORTED_MEDIA_TYPE", "UNAVAILABLE", "SAVE_UNCONFIRMED", "STALE_DATA", "INTERNAL_ERROR"]}, "message": text}, ["code", "message"]), "meta": ref("Meta")}, ["error", "meta"]),
        "Instance": obj({"id": {"type": "string", "format": "uuid", "description": "状态卷持久身份；Web/容器同卷重启保留，删除状态卷生成新身份，克隆状态卷会复制身份"}, "name": text, "kind": {"const": "paopaodns"}, "edition": {"const": "integrated"}, "version": text}, ["id", "name", "kind", "edition", "version"]),
        "CoreBuild": obj({"image": text, "source_commit": text, "components": {"anyOf": [{"type": "null"}, obj({"selected": array(text), "versions": dictionary(text), "lock_sha256": digest}, ["selected", "versions", "lock_sha256"])]}}, ["image", "source_commit"]),
        "InstallationReceipt": obj({'status': {'enum': ['missing', 'mismatch', 'recorded']}, 'archive_sha256': nullable_digest,
            'manifest_sha256': nullable_digest, 'installed_at': nullable_number}, ['status', 'archive_sha256', 'manifest_sha256', 'installed_at']),
        "Installation": obj({'source': {'enum': ['unavailable', 'native_service_environment']},
            **{key: nullable_text for key in ('service_name', 'control_command', 'config_file', 'data_dir', 'state_dir', 'release_path')},
            'receipt': ref('InstallationReceipt')}, ['source', 'service_name', 'control_command', 'config_file', 'data_dir', 'state_dir', 'release_path', 'receipt']),
        "Provenance": obj({'source': {'const': 'installed_metadata'},
            'application': obj({'source_commit': nullable_text, 'source_sha256': nullable_digest, 'method': nullable_text}, ['source_commit', 'source_sha256', 'method']),
            'frontend': obj({'source_commit': nullable_text, 'source_sha256': nullable_digest, 'manifest_sha256': nullable_digest,
                'dependency_mode': nullable_text, 'working_tree_modified': {'type': ['boolean', 'null']}},
                ['source_commit', 'source_sha256', 'manifest_sha256', 'dependency_mode', 'working_tree_modified']),
            'base_package': obj({'version': nullable_text, 'archive_sha256': nullable_digest}, ['version', 'archive_sha256']),
            'process_files_verified': {'const': False}}, ['source', 'application', 'frontend', 'base_package', 'process_files_verified']),
        "Capabilities": obj({"edition": {"const": "integrated"}, "version": text, "api_version": {"const": "1"}, "instance_id": {"type": "string", "format": "uuid"}, "name": text,
            "access_role": {"enum": ["admin", "observer"]}, "core": ref("CoreBuild"), "deployment": {"enum": ["native", "container"]},
            "installation": ref("Installation"), "provenance": ref("Provenance"),
            "dns_defaults": obj({"server": text, "port": port}, ["server", "port"]),
            "record_types": array({"enum": record_types}), "features": dictionary(boolean), "runtime_error": nullable_text,
            "maintenance": obj({"available": boolean, "phase": text}, ["available", "phase"]),
            "permissions": obj({key: boolean for key in ("observe", "diagnose", "configure", "maintain")}, ["observe", "diagnose", "configure", "maintain"])},
            ["edition", "version", "api_version", "instance_id", "name", "access_role", "core", "dns_defaults", "record_types", "features", "permissions"]),
        "Freshness": obj({"age_seconds": nonnegative, "max_age_seconds": {"type": "integer", "const": 25}}, ["age_seconds", "max_age_seconds"]),
        "Component": obj({"statename": text, "pid": integer, "start": timestamp, "exitstatus": {"type": "integer"}}, ["statename", "pid", "start", "exitstatus"]),
        "Layer": obj({"available": boolean, "counters": dictionary(nonnegative), "qps": nullable_number,
            "cache_hit_ratio": {"type": ["number", "null"], "minimum": 0, "maximum": 1}, "comparable": boolean,
            "comparison_reason": {"enum": ["comparable", "first_sample", "clock_changed", "process_changed", "missing_counters", "counters_reset"]},
            "window_seconds": nullable_number, "error": text}, ["available"]),
        "RedisInfo": obj({**{key: integer for key in ["used_memory", "maxmemory", "evicted_keys", "keyspace_hits", "keyspace_misses", "loading", "rdb_last_save_time", "rdb_changes_since_last_save", "rdb_bgsave_in_progress"]},
            "rdb_last_bgsave_status": text, "redis_version": text,
            **{key: obj({"keys": integer, "expires": integer, "avg_ttl": integer}) for key in ("db0", "db1")}}),
        "Redis": obj({"available": boolean, "info": ref("RedisInfo"), "error": text}, ["available"]),
        "Persistence": obj({"scope": text, "last_save_time": nullable_number, "last_save_status": nullable_text,
            "saving": nullable_number, "loading": nullable_number, "changes_since_save": nullable_number,
            "rdb_bytes": nullable_number, "disk_free_bytes": nonnegative, "storage_error": text, "warnings": array(text)}, ["scope", "warnings"]),
        "Runtime": obj({"schema_version": {"const": 1}, "sampled_at": timestamp, "interval_seconds": nonnegative, "ready": boolean,
            "rule_update": obj({"phase": {"enum": ["running", "succeeded", "failed", "interrupted"]},
                "failed_step": {"enum": ["recovery", "download", "ready", "apply", "record"]},
                "last_success_at": timestamp, "next_attempt_at": timestamp, "recovery_pending": boolean},
                ["phase", "recovery_pending"]),
            "core_healthy": boolean, "components": dictionary(ref("Component")), "layers": dictionary(ref("Layer")),
            "redis": ref("Redis"), "persistence": ref("Persistence"), "freshness": ref("Freshness"), "dns": ref("DnsListeners")},
            ["schema_version", "sampled_at", "ready", "core_healthy", "components", "layers", "freshness"]),
        "Metric": obj({"name": {"enum": ["qps", "cache_hit_ratio", "used_memory"]}, "source": {"enum": ["unbound", "redis"]},
            "layer": {"enum": ["recursive", "forward", "shared"]}, "unit": {"enum": ["queries/second", "ratio", "bytes"]},
            "value": nullable_number, "available": boolean, "unavailable_reason": nullable_text, "window_seconds": nullable_number},
            ["name", "source", "layer", "unit", "value", "available", "unavailable_reason", "window_seconds"]),
        "Metrics": obj({"sampled_at": timestamp, "interval_seconds": nonnegative, "freshness": ref("Freshness"), "metrics": array(ref("Metric"))}, ["sampled_at", "interval_seconds", "freshness", "metrics"]),
        "Answer": obj({"name": text, "type": text, "class": integer, "ttl": {"type": "integer", "minimum": 0, "maximum": 4294967295}, "value": text}, ["name", "type", "ttl", "value"]),
        "DnsResult": obj({"available": boolean, "responded": boolean, "domain": text, "record_type": {"enum": record_types}, "server": text, "port": port,
            "answers": array(ref("Answer")), "authority": array(ref("Answer")), "additional": array(ref("Answer")), "results": array(text), "transport": {"enum": ["udp", "tcp"]}, "tcp_fallback": boolean, "udp_truncated": boolean,
            "checked_at": {"type": "string", "format": "date-time"}, "elapsed_ms": nonnegative,
            "status": {"enum": ["ok", "no_records", "dns_error", "incomplete", "timeout", "network_error", "invalid_response", "invalid_input", "probe_error"]},
            "error": text, "rcode": text, "rcode_value": integer, "truncated": boolean, "authoritative": boolean, "recursion_available": boolean,
            "counts": obj({key: integer for key in ("questions", "answers", "authority", "additional")}),
            "debug": array(obj({"name": text, "value": text, "ttl": integer}, ["name", "value", "ttl"]))},
            ["available", "responded", "domain", "record_type", "server", "port", "answers", "results", "transport", "tcp_fallback", "udp_truncated", "checked_at", "elapsed_ms", "status"]),
        "DnsReport": obj({"schema_version": {"const": 1}, "kind": {"const": "paopaodns-dns-report"}, "started_utc": {"type": "string", "format": "date-time"},
            "method": text, "tests": array(obj({"label": text, "result": ref("DnsResult")}, ["label", "result"]), minItems=1, maxItems=4)}, ["schema_version", "kind", "started_utc", "method", "tests"]),
        "DnsHealth": obj({"pass": boolean, "server": text, "port": port, "error": text,
            "tests": dictionary(obj({"domain": text, "resolved": boolean, "result": ref("DnsResult")}, ["domain", "resolved"]))}, ["pass", "server", "port", "tests"]),
        "File": obj({"revision": digest, "filename": text, "content": text, **conditions}, ["revision", "filename", "content", *conditions]),
        "SavedFile": obj({"revision": digest, "filename": text, "message": text, **conditions}, ["revision", "filename", "message", *conditions]),
        "Status": obj({"data_dir": text, "data_readable": boolean, "data_writable": boolean, "auth_enabled": boolean,
            "env": dictionary(text), "files": dictionary(boolean), "files_info": dictionary(obj({"exists": boolean, **conditions}, ["exists", *conditions]))},
            ["data_dir", "data_readable", "data_writable", "auth_enabled", "env", "files", "files_info"]),
        "Env": dictionary(text),
        "Revision": obj({"id": integer, "created_at": timestamp, "sha256": digest, "bytes": integer, "reason": text}, ["id", "created_at", "sha256", "bytes", "reason"]),
        "History": obj({"filename": text, "revisions": array(ref("Revision"), maxItems=20)}, ["filename", "revisions"]),
        "RevisionContent": obj({"filename": text, "revision": integer, "content": text}, ["filename", "revision", "content"]),
        "ApplyPlan": obj({"sha256": digest, "inputs": dictionary(digest), "candidate_sha256": digest, "candidate": text, "notice": text}, ["sha256", "inputs", "candidate_sha256", "candidate", "notice"]),
        "TaskResult": obj({"message": text, "error": text, "state": {"enum": ["applied_unverified", "restarted_unverified", "saved"]}, "verified": boolean,
            "input_sha256": digest, "runtime_sha256": digest, "saved_at": timestamp, "bytes": integer, "changes_after_save": nullable_number,
            "probe": obj({"responded": boolean, "rcode": integer, "scope": text}, ["responded", "rcode"]),
            "rollback": obj({"attempted": boolean, "runtime_restored": boolean, "service_running": boolean, "error": text}, ["runtime_restored", "service_running"])}),
        "Task": obj({"id": {"type": "string", "pattern": "^[a-f0-9]{32}$"}, "action": {"enum": ["apply_custom_mod", "save_redis_snapshot", "restart_dns_core"]},
            "expected_sha256": {"type": ["string", "null"], "pattern": "^[a-f0-9]{64}$"}, "state": {"enum": states}, "created": timestamp, "updated": timestamp,
            "result": {"anyOf": [ref("TaskResult"), {"type": "null"}]}}, ["id", "action", "state", "created", "updated", "result"]),
        "Tasks": obj({"tasks": array(ref("Task"), maxItems=20)}, ["tasks"]),
        "TaskResponse": obj({"task": ref("Task")}, ["task"]),
        "Logs": obj({"component": text, "lines": array(text, maxItems=200), "error": text}, ["component", "lines"]),
        "Query": obj({"domain": {"type": "string", "maxLength": 253, "example": "example.com"}, "record_type": {"enum": record_types, "default": "A"},
            "server": text, "port": port, "transport": {"enum": ["udp", "tcp"], "default": "udp"}}, ["domain"]),
        "Target": obj({"label": {"type": "string", "minLength": 1, "maxLength": 40}, "server": text, "port": port, "transport": {"enum": ["udp", "tcp"]}}, ["server", "port"]),
        "TaskSubmission": {**obj({"action": {"enum": ["apply_custom_mod", "save_redis_snapshot", "restart_dns_core"]}, "request_id": {"type": "string", "pattern": "^[a-f0-9]{32}$", "description": "幂等编号。网络重试复用；与 X-Request-ID 不同"},
            "expected_sha256": {"type": ["string", "null"], "pattern": "^[a-f0-9]{64}$", "description": "应用时为预览 sha256，快照和重启必须为 null；不是文件保存的并发版本检查"}}, ["action", "request_id", "expected_sha256"]), "additionalProperties": False},
    }
    schemas['DnsListenerEndpoint'] = obj({'address': text, 'port': port, 'transport': {'enum': ['udp', 'tcp']},
        'family': {'enum': [4, 6]}, 'wildcard': boolean}, ['address', 'port', 'transport', 'family', 'wildcard'])
    schemas['DnsListenerProcess'] = obj({'available': boolean, 'reason': {'enum': [None, 'not_running', 'unconfirmed']},
        'pid': integer, 'start_ticks': text, 'endpoints': array(ref('DnsListenerEndpoint'))}, ['available', 'reason', 'endpoints'])
    schemas['DnsListeners'] = obj({'source': {'const': 'linux_process_sockets'}, 'scope': {'const': 'service_network_namespace'},
        'mode': {'enum': ['automatic', 'manual', 'unknown']}, 'entry_component': {'enum': [None, 'mosdns', 'unbound-raw']},
        'client_path_verified': {'const': False}, 'listeners': dictionary(ref('DnsListenerProcess'))},
        ['source', 'scope', 'mode', 'entry_component', 'client_path_verified', 'listeners'])
    schemas['ConfigStateRow'] = obj({'filename': text, 'revision': file_version, 'state': {'enum': ['unknown', 'recorded', 'changed']},
        'recorded_revision': {'anyOf': [file_version, {'type': 'null'}]}, 'recorded_at': nullable_number, 'action': nullable_text, 'verified': {'const': False}},
        ['filename', 'revision', 'state', 'recorded_revision', 'recorded_at', 'action', 'verified'])
    schemas['ConfigState'] = obj({'files': array(ref('ConfigStateRow')), 'sampled_at': timestamp, 'scope': text, 'verified': {'const': False}},
                                ['files', 'sampled_at', 'scope', 'verified'])
    schemas["Comparison"] = obj({"domain": schemas["Query"]["properties"]["domain"], "record_type": schemas["Query"]["properties"]["record_type"], "targets": array(ref("Target"), minItems=1, maxItems=4)}, ["domain", "targets"])
    event_fields = {'id': text, 'sequence': integer, 'observed_at': timestamp,
        'response_at': nullable_number, 'source_ip': text, 'source_port': port,
        'entry_address': text, 'entry_port': port, 'component': {'enum': ['mosdns', 'unbound-raw']},
        'transport': {'enum': ['udp', 'tcp']}, 'domain': text, 'qtype': integer, 'qclass': integer,
        'record_type': text, 'same_key_packets': integer, 'rcode': nullable_text,
        'rcode_value': nullable_number, 'answer_count': nullable_number,
        'addresses': array(text, maxItems=4), 'addresses_complete': boolean,
        'truncated': {'type': ['boolean', 'null']}, 'elapsed_ms': nullable_number,
        'outcome': {'enum': ['response_observed', 'no_response_observed']},
        'timing_scope': {'enum': ['passive_entry_packet_interval', 'mosdns_entry_processing']}, 'branch': {'type': 'null'}, 'cache_hit': {'type': 'null'}}
    revision = {'type': 'string', 'pattern': '^(?:[a-f0-9]{64})?$'}
    filter_fields = {'action': {'enum': ['block', 'allow', 'pass']}, 'revision': revision,
                     'id': text, 'source': text, 'source_id': text, 'rule': text, 'until': integer}
    schemas['FilterDecision'] = obj(filter_fields, ['action', 'revision'])
    from runtime.filter_events import CACHE_ROUTES, FORWARD_ROUTES
    route = {'enum': [*CACHE_ROUTES, *FORWARD_ROUTES]}
    resolution = {'oneOf': [
        {**obj({'route': {'enum': list(CACHE_ROUTES)}}, ['route']), 'additionalProperties': False},
        {**obj({'route': {'enum': list(FORWARD_ROUTES)}, 'upstream_ms': {'type': 'number', 'minimum': 0, 'maximum': 30000}},
               ['route', 'upstream_ms']), 'additionalProperties': False}]}
    schemas['QueryEvent'] = obj({**event_fields, 'filter': ref('FilterDecision'), 'resolution': resolution}, list(event_fields))
    recording_fields = {'enabled': boolean, 'active': boolean, 'phase': {'enum': ['disabled', 'starting', 'recording', 'unavailable']},
        'reason': nullable_text, 'sampled_at': timestamp, 'session_id': text,
        'source': {'enum': ['linux_passive_entry_packets', 'mosdns_entry_events']}, 'scope': {'const': 'service_network_namespace'},
        'timing_scope': {'enum': ['passive_entry_packet_interval', 'mosdns_entry_processing']}, 'endpoints': array(obj({'address': text, 'port': port,
            'transport': {'enum': ['udp', 'tcp']}, 'component': text, 'pid': integer, 'start_ticks': text}, ['address', 'port', 'transport', 'component', 'pid', 'start_ticks'])),
        'counters': dictionary(integer), 'queue_depth': integer, 'retained_rows': integer, 'database_bytes': integer,
        'memory_limits': obj({key: integer for key in ('event_queue', 'pending_queries', 'tcp_streams', 'response_wait_seconds')}, ['event_queue', 'pending_queries', 'tcp_streams', 'response_wait_seconds']),
        'limits': obj({key: integer for key in ('retention_seconds', 'rows', 'storage_bytes', 'database_bytes')}, ['retention_seconds', 'rows', 'storage_bytes', 'database_bytes'])}
    schemas['QueryRecording'] = obj(recording_fields, list(recording_fields))
    instance = {'type': 'string', 'format': 'uuid'}
    schemas['SourceDevices'] = obj({'instance_id': instance, 'devices': dictionary(text)}, ['instance_id', 'devices'])
    device_id = {'type': 'string', 'pattern': '^[a-f0-9]{32}$'}
    bindings = {'type': 'string', 'pattern': '^[a-f0-9]{64}$'}
    interface = {'type': 'string', 'pattern': '^[A-Za-z0-9_][A-Za-z0-9_.:-]{0,14}$'}
    scope = {'type': 'string', 'pattern': '^[A-Za-z0-9_][A-Za-z0-9_.:-]{0,14}@[0-9a-f]{12}$'}
    mac = {'type': 'string', 'pattern': '^(?:[0-9a-f]{2}:){5}[0-9a-f]{2}$'}
    mac_link = {'scope': scope, 'mac': mac}
    source_group = {'device_id': device_id, 'name': text, 'addresses': array(text),
                    'binding_revision': bindings, 'legacy_ip': nullable_text,
                    'macs': array(obj(mac_link, list(mac_link))), 'mac_revision': bindings}
    schemas['SourceDeviceGroups'] = obj({'instance_id': instance, 'groups': array(obj(source_group, list(source_group))),
                                         'catalog_revision': bindings}, ['instance_id', 'groups', 'catalog_revision'])
    evidence = {**mac_link, 'interface': interface,
                'state': {'enum': ['reachable', 'stale', 'delay', 'probe', 'permanent']},
                'confirmed_age': nullable_number, 'last_query': timestamp, 'local_admin': boolean, 'confirmable': boolean}
    hint = {**evidence, 'device_id': device_id, 'name': text}
    source_item = {'ip': text, 'count': integer, 'last_seen': timestamp, 'mac_hint': obj(hint, list(hint))}
    pending = {'instance_id': instance, 'status': ref('QueryRecording'), 'start': integer, 'end': integer,
               'snapshot': integer, 'catalog_revision': bindings, 'total': integer,
               'coverage': {'enum': ['complete', 'partial', 'unknown']}, 'history_changed': boolean,
               'next_offset': nullable_number, 'items': array(obj(source_item, ['ip', 'count', 'last_seen']), maxItems=100)}
    schemas['PendingSources'] = obj(pending, list(pending))
    interfaces = array(interface, maxItems=16)
    schemas['SourceMacSettings'] = obj({'instance_id': instance, 'available': boolean, 'links': array(interface),
                                        'link_networks': dictionary(array(text)), 'interfaces': interfaces, 'revision': bindings},
                                       ['instance_id', 'available', 'links', 'link_networks', 'interfaces', 'revision'])
    schemas['SourceMacEvidence'] = obj({'instance_id': instance,
        'status': {'enum': ['recording_off', 'unavailable', 'no_interfaces', 'no_recent_query', 'no_evidence',
                   'ambiguous_interface', 'shared_or_gateway', 'query_before_neighbor', 'observed']},
        'evidence': {'anyOf': [obj(evidence, list(evidence)), {'type': 'null'}]}},
        ['instance_id', 'status', 'evidence'])
    from runtime.source_devices import ACTION_FIELDS
    action_props = {'ip': text, 'name': {'type': 'string', 'minLength': 1, 'maxLength': 64}, 'device_id': device_id,
                    'previous_device_id': {'anyOf': [device_id, {'type': 'null'}]},
                    'binding_revision': bindings, 'allow_duplicate': boolean,
                    'legacy_ip': {'type': 'string', 'minLength': 1, 'maxLength': 128}, **mac_link}
    schemas['SourceDeviceAction'] = {'oneOf': [
        {**obj({'action': {'const': action}, **{key: action_props[key] for key in keys},
                **({'mac_revision': bindings} if action == 'delete' else {})}, ['action', *keys]),
         'additionalProperties': False} for action, keys in ACTION_FIELDS.items()]}
    schemas['QueryRecords'] = obj({'instance_id': instance, 'status': ref('QueryRecording'),
        'events': array(ref('QueryEvent'), maxItems=100), 'next_before': nullable_number,
        'history_changed': boolean, 'snapshot': integer, 'device_revision': bindings},
        ['instance_id', 'status', 'events', 'next_before'])
    rank = array(obj({'value': text, 'count': integer}, ['value', 'count']), maxItems=10)
    device_rank = array(obj({'value': text, 'count': integer, 'device_id': device_id, 'name': text,
                             'binding_revision': bindings}, ['value', 'count']), maxItems=10)
    bucket = obj({'start': integer, 'end': integer, 'count': integer,
                  'coverage': {'enum': ['complete', 'partial', 'unknown']}}, ['start', 'end', 'count', 'coverage'])
    summary = {'instance_id': instance, 'status': ref('QueryRecording'), 'start': integer, 'end': integer,
        'snapshot': integer, 'total': integer, 'source_count': integer, 'latency_samples': integer, 'latency_scopes': dictionary(integer),
        'p95_ms': nullable_number,
        'buckets': array(bucket, maxItems=24), 'domains': rank, 'sources': rank,
        'evaluated': integer, 'blocked': integer, 'blocked_sources': rank}
    paths = array(obj({'route': route, 'count': integer, 'mean_upstream_ms': nullable_number},
                      ['route', 'count', 'mean_upstream_ms']), maxItems=len(route['enum']))
    schemas['QuerySummary'] = obj({**summary, 'p99_ms': nullable_number, 'resolution_paths': paths,
                                  'device_sources': device_rank, 'blocked_device_sources': device_rank,
                                  'catalog_revision': bindings},
                                  list(summary))
    interval = {'enum': [0, 21600, 86400, 604800]}
    counts = {key: integer for key in ('valid', 'duplicates', 'ignored', 'invalid', 'unsupported', 'protected')}
    issue = {'line': integer, 'rule': text, 'kind': text, 'reason': text, 'truncated': boolean}
    preview_counts = {**counts, 'types': array(text), 'issues': array(obj(issue, list(issue)), maxItems=100)}
    preview = {'id': text, 'name': text, 'host': text,
               'parse': obj({**preview_counts, 'scopes': dictionary(integer)}, list(preview_counts))}
    source_type = {'enum': ['block', 'allow'], 'default': 'block'}
    subscription = {'id': text, 'name': text, 'host': text, 'enabled': boolean, 'interval': interval, 'updated': integer,
                    'parse': obj({**counts, 'scopes': dictionary(integer)}, list(counts))}
    job = {'id': text, 'action': text, 'phase': {'enum': ['pending', 'succeeded', 'failed']}, 'message': text}
    filter_status = {'enabled': boolean, 'local_rules': text, 'sources': array(obj({**subscription, 'type': source_type}, list(subscription)), maxItems=12),
                     'allow': dictionary(nullable_number), 'rules': integer, 'revision': revision,
                     'mode': {'enum': ['recursive', 'mosdns', 'unavailable']}, 'available': boolean,
                     'live_revision': {'type': ['string', 'null']}, 'live_enabled': boolean,
                     'draft': {'anyOf': [obj({**preview, 'type': source_type, 'source_id': text}, list(preview)), {'type': 'null'}]},
                     'jobs': array(obj(job, list(job)), maxItems=8)}
    schemas['FilterStatus'] = obj(filter_status, list(filter_status))
    schemas['FilterCheck'] = obj({**filter_fields, 'action': {'enum': ['block', 'allow', 'pass', 'disabled']}, 'domain': text},
                                 ['domain', 'action', 'revision'])
    schemas['FilterJob'] = obj({'id': text}, ['id'])
    action_fields = {
        'configure': {'enabled': boolean, 'local_rules': text},
        'preview': {'name': text, 'url': text, 'interval': interval},
        'refresh': {'id': text},
        'apply_preview': {'preview': text, 'partial': boolean},
        'subscription': {'id': text, 'enabled': boolean, 'interval': interval, 'remove': boolean},
        'allow': {'domain': text, 'mode': {'enum': ['permanent', 'temporary', 'remove']}},
    }
    schemas['FilterAction'] = {'oneOf': [
        {**obj({'action': {'const': action}, 'revision': revision, **props,
                **({'type': source_type} if action == 'preview' else {})}, ['action', 'revision', *props]), 'additionalProperties': False}
        for action, props in action_fields.items()]}
    output = {"config_state": "ConfigState", "instance": "Instance", "capabilities": "Capabilities", "runtime": "Runtime", "metrics": "Metrics", "status": "Status", "env": "Env", "file_read": "File", "file_write": "SavedFile", "dns_query": "DnsResult", "dns_compare": "DnsReport", "dns_health": "DnsHealth", "apply_plan": "ApplyPlan", "task_list": "Tasks", "task_submit": "TaskResponse", "task_read": "TaskResponse", "history_list": "History", "history_read": "RevisionContent", "history_restore": "SavedFile", "logs": "Logs",
              'query_recording_status': 'QueryRecording', 'query_recording_configure': 'QueryRecording', 'query_records_clear': 'QueryRecording',
              'query_records_recent': 'QueryRecords', 'query_records_summary': 'QuerySummary',
              'source_devices_list': 'SourceDevices', 'source_devices_write': 'SourceDevices',
              'source_device_groups_list': 'SourceDeviceGroups', 'source_device_groups_change': 'SourceDeviceGroups',
              'source_device_pending': 'PendingSources',
              'source_mac_settings_read': 'SourceMacSettings', 'source_mac_settings_write': 'SourceMacSettings',
              'source_mac_evidence': 'SourceMacEvidence',
              'dns_filter_status': 'FilterStatus', 'dns_filter_check': 'FilterCheck', 'dns_filter_action': 'FilterJob'}
    for name in set(output.values()):
        schemas[name + "Response"] = obj({"data": ref(name), "meta": ref("Meta")}, ["data", "meta"])
    operations = OPERATIONS + [("/instance", "GET", "instance", None, "持久实例身份"), ("/capabilities", "GET", "capabilities", None, "版本、权限与能力"),
        ("/runtime", "GET", "runtime", None, "当前分层运行快照"), ("/metrics", "GET", "metrics", None, "带单位和来源的指标"), ("/openapi.json", "GET", "schema", None, "OpenAPI 契约")]
    paths = {}
    for route, method, operation, _, title in operations:
        route = re.sub(r"<(?:int:)?(\w+)>", r"{\1}", route)
        parameters = [{"name": "X-Request-ID", "in": "header", "schema": {"type": "string", "pattern": "^[A-Za-z0-9_-]{8,64}$"}}]
        for name in re.findall(r"{(\w+)}", route):
            parameters.append({"name": name, "in": "path", "required": True, "schema": integer if name == "revision" else text})
        if operation == "dns_health":
            parameters += [{"name": name, "in": "query", "schema": prop} for name, prop in (("server", text), ("port", port))]
        if operation == 'query_records_recent':
            parameters += [{'name': name, 'in': 'query', 'schema': prop} for name, prop in (
                ('limit', {'type': 'integer', 'minimum': 1, 'maximum': 100, 'default': 50}),
                ('before', {'type': 'integer', 'minimum': 1}), ('source', text), ('domain', {'type': 'string', 'maxLength': 253}),
                ('qtype', {'type': 'integer', 'minimum': 0, 'maximum': 65535}),
                ('exact', {'type': 'string', 'maxLength': 1021}), ('response', text), ('decision', {'enum': ['block', 'allow', 'pass']}),
                ('start', integer), ('end', integer), ('snapshot', integer),
                ('device_id', device_id), ('device_revision', bindings))]
        if operation == 'query_records_summary':
            parameters.append({'name': 'hours', 'in': 'query', 'schema': {'type': 'integer', 'enum': [1, 24], 'default': 1}})
            parameters.append({'name': 'group', 'in': 'query', 'schema': {'const': 'devices'}})
        if operation == 'source_device_pending':
            parameters += [{'name': name, 'in': 'query', 'schema': prop} for name, prop in (
                ('hours', {'type': 'integer', 'enum': [1, 24], 'default': 1}),
                ('limit', {'type': 'integer', 'minimum': 1, 'maximum': 100, 'default': 25}),
                ('offset', integer), ('search', {'type': 'string', 'maxLength': 45}), ('end', integer),
                ('snapshot', integer), ('catalog_revision', bindings))]
        if operation == 'source_mac_evidence':
            parameters.append({'name': 'ip', 'in': 'query', 'required': True, 'schema': text})
        if operation == 'dns_filter_check':
            parameters.append({'name': 'domain', 'in': 'query', 'required': True, 'schema': text})
        success = "202" if operation in ("task_submit", "dns_filter_action") else "200"
        paths.setdefault(route, {})[method.lower()] = endpoint = {"operationId": operation, "summary": title,
            "description": "管理或只读 Token" if operation in READ_OPERATIONS else "仅管理 Token", "parameters": parameters, "security": [{"BearerToken": []}],
            "x-allowed-roles": ["admin", "observer"] if operation in READ_OPERATIONS else ["admin"],
            "responses": {success: {"description": "DNS 查询完成请检查 available/status；任务完成不代表规则已验证", "headers": {"X-Request-ID": {"schema": text}},
                "content": {"application/json": {"schema": ref(output[operation] + "Response") if operation != "schema" else {"type": "object"}}}},
                **{str(code): {"description": label, "content": {"application/json": {"schema": ref("Error")}}} for code, label in [(400, "输入无效"), (401, "未认证"), (403, "权限不足"), (404, "对象不存在或已过保留期"), (405, "方法不支持"), (409, "冲突"), (412, "文件版本已改变"), (413, "内容过大"), (415, "内容类型无效"), (500, "服务异常"), (503, "采集/维护服务不可用或样本过期")]}}
        }
        if operation in DIAGNOSTIC_OPERATIONS:
            endpoint['description'] = '管理 Token 可指定诊断目标。只读 Token 仅可使用实例默认 DNS 地址及端口。'
        for response in endpoint["responses"].values():
            response["headers"] = {"X-Request-ID": {"schema": schemas["Meta"]["properties"]["request_id"]},
                                   "Cache-Control": {"schema": {"type": "string", "const": "no-store"}}}
        endpoint["responses"]["503"]["description"] = "UNAVAILABLE：采集/维护服务不可用；STALE_DATA：样本年龄大于 25 秒、未来时间或无效时间戳。无 data 字段。"
        endpoint['responses']['403']['description'] = 'FORBIDDEN：权限不足；API_DISABLED：外部 Token 接入已关闭。默认关闭，可在网页服务信息开启。'
        if operation in {"file_read", "file_write", "history_restore"}:
            endpoint['responses'][success]['headers']['ETag'] = {'description': '当前文件原始字节的强版本', 'schema': {'type': 'string', 'pattern': '^"[a-f0-9]{64}"$'}}
        if operation in {"file_write", "history_restore"}:
            endpoint['parameters'] += [
                {'name': 'If-Match', 'in': 'header', 'description': '单个读取时返回的强 ETag；与正文条件同时传入时必须一致', 'schema': {'type': 'string', 'pattern': '^"[a-f0-9]{64}"$'}},
                {'name': 'If-None-Match', 'in': 'header', 'description': '仅创建尚不存在的文件；不可与 If-Match 同用', 'schema': {'const': '*'}}]
        body = {"dns_query": ref("Query"), "dns_compare": ref("Comparison"), "task_submit": ref("TaskSubmission"), "file_write": obj({"content": text, "expected_revision": file_version}, ["content"]), "history_restore": obj({"expected_revision": file_version})}.get(operation)
        if operation == 'query_recording_configure':
            body = {**obj({'enabled': boolean}, ['enabled']), 'additionalProperties': False}
        if operation == 'source_devices_write':
            body = {**obj({'ip': text, 'name': {'type': 'string', 'maxLength': 64}}, ['ip', 'name']), 'additionalProperties': False}
        if operation == 'source_device_groups_change':
            body = ref('SourceDeviceAction')
        if operation == 'source_mac_settings_write':
            body = {**obj({'interfaces': interfaces, 'revision': bindings}, ['interfaces', 'revision']), 'additionalProperties': False}
        if operation == 'dns_filter_action':
            body = ref('FilterAction')
        if body:
            endpoint["requestBody"] = {"required": operation != "history_restore", "content": {"application/json": {"schema": body}}}
    # Browser-only adapter; bearer credentials never authorize these operations.
    gateway_types = {
        'GatewayConfig': obj({'revision': text, 'enabled': boolean, 'has_token': boolean, **{k: nullable_text for k in ('url', 'instance_id', 'name', 'version')}}, ['revision', 'enabled', 'has_token']),
        'GatewaySummary': obj({'instance': obj({'id': text, 'name': nullable_text, 'version': nullable_text, 'kind': nullable_text}, ['id']), 'features': dictionary(boolean), 'mode': nullable_text, 'runtime': obj({'status': nullable_text, 'core_responding': boolean, 'outbound_reachable': nullable_text, 'forwarding_verified': boolean}), 'freshness': obj({'stale': boolean, 'age_seconds': nonnegative, 'max_age_seconds': nonnegative}), 'sampled_at': nullable_number, 'fetched_at': nullable_number}, ['instance', 'features', 'mode', 'runtime', 'freshness']),
        'GatewayConnections': obj({'items': array(obj({k: nullable_text for k in ('id', 'source', 'domain', 'client', 'destination')})), 'view': text, 'scope': text, 'filter_scope': text, 'complete_history': {'const': False}}, ['items', 'view', 'scope', 'filter_scope', 'complete_history']),
        'GatewayFakeIP': obj({**{k: nullable_text for k in ('status', 'source', 'domain', 'fakeip', 'cidr', 'validity')}, 'historical_ownership_verified': boolean, 'sampled_at': nullable_number, 'fetched_at': nullable_number}),
    }
    schemas.update(gateway_types)
    for name in gateway_types:
        schemas[name + 'Response'] = obj({'data': ref(name), 'meta': ref('Meta')}, ['data', 'meta'])
    gateway_ops = [('config', 'get', 'gateway_config', 'GatewayConfig'), ('config', 'put', 'gateway_save', 'GatewayConfig'), ('config', 'delete', 'gateway_disconnect', 'GatewayConfig'), ('test', 'post', 'gateway_test', 'GatewaySummary'), ('summary', 'get', 'gateway_summary', 'GatewaySummary'), ('connections', 'get', 'gateway_connections', 'GatewayConnections'), ('fakeip', 'get', 'gateway_fakeip', 'GatewayFakeIP')]
    for route, method, operation, schema in gateway_ops:
        endpoint = {'operationId': operation, 'description': 'Browser administrator session only; writes require CSRF. Optional, no background polling.', 'security': [{'BrowserSession': []}], 'x-allowed-roles': ['browser_admin'], 'responses': {'200': {'description': 'Success', 'content': {'application/json': {'schema': ref(schema + 'Response')}}}}}
        endpoint['responses'].update({str(code): {'description': 'Request rejected or gateway unavailable', 'content': {'application/json': {'schema': ref('Error')}}} for code in (400, 401, 403, 409, 502, 503)})
        for response in endpoint['responses'].values():
            response['headers'] = {'X-Request-ID': {'schema': schemas['Meta']['properties']['request_id']},
                                   'Cache-Control': {'schema': {'type': 'string', 'const': 'no-store'}}}
        if operation in ('gateway_save', 'gateway_test'):
            body = obj({'url': text, 'token': {'type': 'string', 'writeOnly': True}, 'expected_revision': text}, ['url'] + (['expected_revision'] if operation == 'gateway_save' else []))
            endpoint['requestBody'] = {'required': True, 'content': {'application/json': {'schema': body}}}
        elif operation == 'gateway_disconnect': endpoint['requestBody'] = {'required': True, 'content': {'application/json': {'schema': obj({'expected_revision': text}, ['expected_revision'])}}}
        paths.setdefault('/gateway/' + route, {})[method] = endpoint
    return {"openapi": "3.1.0", "info": {"title": "LovestDNS Integration API", "version": version, "description": "DNS 专用接口。Unix 时间戳单位秒；interval_seconds 为目标采集周期，window_seconds 为实际比较窗口。过期数据返回 503。详见 docs/integration-api.md。"}, "servers": [{"url": "/api/v1"}], "paths": paths, "components": {"securitySchemes": {"BrowserSession": {"type": "apiKey", "in": "cookie", "name": "lovestdns_session"}, "BearerToken": {"type": "http", "scheme": "bearer"}}, "schemas": schemas}}
