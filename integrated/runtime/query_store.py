"""Private, bounded SQLite event storage, separate from configuration/history."""
from collections import Counter
from contextlib import closing, contextmanager
from ipaddress import IPv6Address
import json
import sqlite3
from sys import float_info
import threading
import time

from runtime.filter_events import ROUTE_GROUPS
from runtime.source_devices import address_owners, observed_ip

SLOW_THRESHOLD_MS = 1000
SQLITE_FULL = getattr(sqlite3, 'SQLITE_FULL', 13)


class CompactionError(sqlite3.OperationalError):
    """Raised when rows were cleared but physical file compaction did not finish."""


def _is_sqlite_full(exc):
    code = getattr(exc, 'sqlite_errorcode', None)
    if code is not None:
        return code == SQLITE_FULL
    return 'database or disk is full' in str(exc).lower()
MAX_ROWS = 100000
MAX_AGE = 24 * 3600
# Room for a day at ~65k observed events, including the time and block indexes.
# Keep a second database-sized budget for a full transaction in WAL mode.
DATABASE_BYTES = 96 * 1024 * 1024
STORAGE_BYTES = 200 * 1024 * 1024
CAPACITY_TIERS = {
    'standard': (MAX_ROWS, MAX_AGE, DATABASE_BYTES, STORAGE_BYTES),
    'large': (200000, 48 * 3600, 192 * 1024 * 1024, 400 * 1024 * 1024),
    'xlarge': (400000, 72 * 3600, 384 * 1024 * 1024, 800 * 1024 * 1024),
}


def capacity_limits(env=None):
    tier = ((env or {}).get('QUERY_RECORD_CAPACITY') or '').strip().lower()
    return CAPACITY_TIERS.get(tier, CAPACITY_TIERS['standard'])
PAGE_BYTES = 4096
WAL_FRAME_BYTES = PAGE_BYTES + 24
WAL_HEADER_BYTES = 32
WAL_INDEX_RESERVE = 256 * 1024
MAX_COVERAGE_INTERVALS = 2048
BLOCK_PREDICATE = "filter_action = 'block'"
BLOCK_INDEX = f'CREATE INDEX blocked_seq ON events(seq) WHERE {BLOCK_PREDICATE}'
TYPED_COLUMNS = {
    'schema_ver': 'INTEGER NOT NULL DEFAULT 0',
    'outcome': 'TEXT',
    'rcode': 'TEXT',
    'elapsed_ms': 'REAL',
    'filter_action': 'TEXT',
    'timing_scope': 'TEXT',
    'resolution_route': 'TEXT',
    'resolution_trigger': 'TEXT',
    'upstream_ms': 'REAL',
}
RETENTION_SCHEMA = 'CREATE TABLE IF NOT EXISTS retention (singleton INTEGER PRIMARY KEY CHECK(singleton=1), lost_before REAL NOT NULL)'


class ElapsedP95:
    """Nearest rank, like the window P95. Only one bounded group is kept at a time."""
    def __init__(self):
        self.values = []

    def step(self, ms):
        if ms is not None:
            self.values.append(ms)

    def finalize(self):
        if self.values:
            self.values.sort()
            return self.values[-1 - len(self.values) // 20]


def source_literals(addresses):
    """Match the forms emitted by the event sources and old mapped IPv4 rows."""
    literals = set()
    for value in addresses:
        ip = observed_ip(value)
        literals.add(ip)
        if ':' not in ip:
            mapped = '::ffff:' + ip
            literals.update((mapped, IPv6Address(mapped).compressed))
    return json.dumps(sorted(literals))


class Store:
    def __init__(self, directory, max_rows=MAX_ROWS, max_age=MAX_AGE, max_bytes=DATABASE_BYTES, storage_bytes=None):
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        if directory.is_symlink():
            raise ValueError('query_directory_is_link')
        self.path = directory / 'events.sqlite'
        if self.path.is_symlink():
            raise ValueError('query_database_is_link')
        if self.path.exists() and self.path.stat().st_size > max_bytes:
            raise ValueError('query_database_exceeds_limit')
        self.lock = threading.RLock()
        self.max_rows, self.max_age, self.max_bytes = max_rows, max_age, max_bytes
        self.storage_bytes = STORAGE_BYTES if storage_bytes is None else storage_bytes
        self.page_limit = max_bytes // PAGE_BYTES
        self.wal_path = self.path.with_suffix('.sqlite-wal')
        self.wal_autocheckpoint = max(1, min(64, self.page_limit // 4))
        self.wal_retain_bytes = WAL_HEADER_BYTES + self.wal_autocheckpoint * WAL_FRAME_BYTES
        # Reserve a full database's worth of WAL frames for one transaction,
        # plus space for SQLite's shared-memory WAL index.
        transaction_bytes = WAL_HEADER_BYTES + self.page_limit * WAL_FRAME_BYTES
        self.wal_headroom = min(4 * self.wal_retain_bytes,
                                self.storage_bytes - max_bytes - transaction_bytes - WAL_INDEX_RESERVE)
        if self.wal_headroom < 0:
            raise ValueError('query_database_exceeds_limit')
        self._writer = None
        self.has_typed_columns = self.has_block_index = False
        self.has_coverage = self.has_retention = self.has_time_index = False
        columns = ', '.join(f'{name} {definition}' for name, definition in TYPED_COLUMNS.items())
        try:
            with self._write_connection() as db, self._transaction(db):
                db.execute(f'''CREATE TABLE IF NOT EXISTS events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, observed REAL NOT NULL,
                    source TEXT NOT NULL, domain TEXT NOT NULL, qtype INTEGER NOT NULL,
                    payload TEXT NOT NULL, {columns})''')
                self.row_count = db.execute('SELECT count(*) FROM events').fetchone()[0]
            with self._write_connection() as db:
                self._ensure_optional_schema(db)
            self.path.chmod(0o600)
            self.prune()
        except BaseException:
            self.close()
            raise

    def connect(self, *, writer=False):
        db = sqlite3.connect(self.path, timeout=2, check_same_thread=not writer)
        try:
            if writer:
                db.execute(f'PRAGMA page_size={PAGE_BYTES}')
                if db.execute('PRAGMA page_size').fetchone()[0] != PAGE_BYTES:
                    raise ValueError('query_database_page_size')
                if db.execute('PRAGMA journal_mode=WAL').fetchone()[0] != 'wal':
                    raise sqlite3.OperationalError('query_database_journal_mode')
                db.execute(f'PRAGMA wal_autocheckpoint={self.wal_autocheckpoint}')
                db.execute(f'PRAGMA journal_size_limit={self.wal_retain_bytes}')
                # Commit each changed page once, even during clear or migration.
                db.execute('PRAGMA cache_spill=OFF')
            if db.execute(f'PRAGMA max_page_count={self.page_limit}').fetchone()[0] != self.page_limit:
                raise ValueError('query_database_exceeds_limit')
        except BaseException:
            db.close()
            raise
        return db

    @contextmanager
    def _transaction(self, db):
        try:
            wal_bytes = self.wal_path.stat().st_size
        except FileNotFoundError:
            wal_bytes = 0
        if wal_bytes > self.wal_headroom:
            # Autocheckpoint cannot reclaim pages pinned by an active reader.
            # Skip the write if the log can't make room without waiting on one.
            db.execute('PRAGMA busy_timeout=0')
            try:
                busy, _, _ = db.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()
            finally:
                db.execute('PRAGMA busy_timeout=2000')
            if busy:
                raise sqlite3.OperationalError('query_database_wal_budget')
        with db:
            db.execute('BEGIN')
            yield

    @contextmanager
    def _write_connection(self):
        with self.lock:
            if self._writer is not None:
                try:
                    # Check whether the connection is open without executing SQL.
                    self._writer.in_transaction
                except sqlite3.ProgrammingError:
                    self._writer = None
            if self._writer is None:
                self._writer = self.connect(writer=True)
            try:
                yield self._writer
            except sqlite3.Error:
                self.close()
                raise

    def close(self):
        with self.lock:
            if self._writer is not None:
                self._writer.close()
                self._writer = None

    def _create_if_space(self, db, statement):
        try:
            with self._transaction(db):
                db.execute(statement)
        except sqlite3.Error as exc:
            if not _is_sqlite_full(exc):
                raise
            return False
        return True

    def _ensure_optional_schema(self, db):
        # Older databases can lack the coverage tables and have no free page.
        if not self.has_retention:
            self.has_retention = self._create_if_space(db, RETENTION_SCHEMA)
        if not self.has_coverage:
            self.has_coverage = self._create_if_space(db, 'CREATE TABLE IF NOT EXISTS coverage (start INTEGER PRIMARY KEY, end INTEGER NOT NULL)')
        if not self.has_time_index:
            self.has_time_index = self._create_if_space(db, 'CREATE INDEX IF NOT EXISTS by_time ON events(observed)')
        if not self.has_typed_columns:
            columns = {row[1] for row in db.execute('PRAGMA table_info(events)')}
            try:
                with self._transaction(db):
                    for name, definition in TYPED_COLUMNS.items():
                        if name not in columns:
                            db.execute(f'ALTER TABLE events ADD COLUMN {name} {definition}')
            except sqlite3.Error as exc:
                if not _is_sqlite_full(exc):
                    raise
            else:
                self.has_typed_columns = True
        if self.has_typed_columns and not self.has_block_index:
            existing = db.execute("SELECT sql FROM sqlite_master WHERE type='index' AND name='blocked_seq'").fetchone()
            if existing == (BLOCK_INDEX,):
                self.has_block_index = True
                return
            try:
                with self._transaction(db):
                    db.execute('DROP INDEX IF EXISTS blocked_seq')
                    # Older events still read their other fields from the payload.
                    db.execute("""UPDATE events SET filter_action=json_extract(payload,'$.filter.action')
                                  WHERE schema_ver=0 AND json_extract(payload,'$.filter.action') IN ('block','allow','pass')""")
                    db.execute(BLOCK_INDEX)
            except sqlite3.Error as exc:
                if not _is_sqlite_full(exc):
                    raise
            else:
                self.has_block_index = True

    def prune(self, now=None):
        with self._write_connection() as db:
            with self._transaction(db):
                cutoff = (time.time() if now is None else now) - self.max_age
                removed_coverage = (db.execute('DELETE FROM coverage WHERE end <= ?', (cutoff,)).rowcount
                                    if self.has_coverage else 0)
                removed = db.execute('DELETE FROM events WHERE observed < ?', (cutoff,)).rowcount
                count = self.row_count - removed
                evicted = self.evict(db, count - self.max_rows) if count > self.max_rows else 0
            self.row_count -= removed + evicted
            if evicted:
                self.has_retention = True
            if removed or evicted or removed_coverage:
                self._ensure_optional_schema(db)

    def mark_loss(self, db, timestamp):
        if not self.has_retention:
            db.execute(RETENTION_SCHEMA)
        db.execute('INSERT INTO retention VALUES(1,?) ON CONFLICT(singleton) DO UPDATE SET lost_before=max(lost_before, excluded.lost_before)', (timestamp,))

    def evict(self, db, count):
        removed = db.execute('DELETE FROM events WHERE seq IN (SELECT seq FROM events ORDER BY seq LIMIT ?) RETURNING observed', (count,)).fetchall()
        if removed:
            self.mark_loss(db, max(row[0] for row in removed) + .001)
        return len(removed)

    def record_coverage(self, start, end):
        if start >= end:
            return
        with self._write_connection() as db, self._transaction(db):
            if not self.has_coverage:
                return
            previous = db.execute('SELECT start,end FROM coverage ORDER BY start DESC LIMIT 1').fetchone()
            if previous and previous[0] <= start <= previous[1]:
                db.execute('UPDATE coverage SET end=max(end,?) WHERE start=?', (end, previous[0]))
            else:
                db.execute('INSERT OR IGNORE INTO coverage VALUES(?,?)', (start, end))
                db.execute('DELETE FROM coverage WHERE start < (SELECT start FROM coverage ORDER BY start DESC LIMIT 1 OFFSET ?)',
                           (MAX_COVERAGE_INTERVALS - 1,))

    def invalidate_coverage_after(self, cutoff):
        with self._write_connection() as db, self._transaction(db):
            if not self.has_coverage:
                return
            db.execute('DELETE FROM coverage WHERE start >= ?', (cutoff,))
            db.execute('UPDATE coverage SET end=? WHERE end>?', (cutoff, cutoff))

    def append(self, events):
        if len(events) > 128:
            raise ValueError('event_batch_limit')
        with self._write_connection() as db:
            columns, placeholders = 'observed,source,domain,qtype,payload', '?,?,?,?,?'
            if self.has_typed_columns:
                columns += ',schema_ver,outcome,rcode,elapsed_ms,filter_action,timing_scope,resolution_route,upstream_ms,resolution_trigger'
                placeholders += ',1,?,?,?,?,?,?,?,?'
            values = []
            for event in events[-self.max_rows:]:
                row = (event['observed_at'], event['source_ip'], event['domain'], event['qtype'],
                       json.dumps(event, separators=(',', ':'), allow_nan=False))
                if self.has_typed_columns:
                    elapsed = event.get('elapsed_ms')
                    elapsed = (float(elapsed) if type(elapsed) in (int, float)
                               and -float_info.max <= elapsed <= float_info.max else None)
                    verdict = event.get('filter')
                    action = verdict.get('action') if isinstance(verdict, dict) else None
                    trace = event.get('resolution') or {}
                    row += (event.get('outcome'), event.get('rcode'), elapsed, action, event.get('timing_scope'),
                            trace.get('route'), trace.get('upstream_ms'), trace.get('trigger'))
                values.append(row)

            def insert():
                with self._transaction(db):
                    excess = max(0, self.row_count + len(values) - self.max_rows)
                    removed = self.evict(db, excess) if excess else 0
                    db.executemany(f'INSERT INTO events({columns}) VALUES({placeholders})', values)
                self.row_count += len(values) - removed
                if removed:
                    self.has_retention = True

            try:
                insert()
            except sqlite3.Error as exc:
                if not _is_sqlite_full(exc):
                    raise
                # FULL rolls back the batch. Bounded eviction+one retry avoids
                # growth, a retry loop, and any dependency on the DNS process.
                with self._transaction(db):
                    removed = self.evict(db, 1024)
                self.row_count -= removed
                if removed:
                    self.has_retention = True
                insert()

    @staticmethod
    def _event_column(column, path, has_typed):
        legacy = f"json_extract(payload,'$.{path}')"
        return f'CASE WHEN schema_ver=1 THEN {column} ELSE {legacy} END' if has_typed else legacy

    def recent(self, limit=50, before=None, source=None, domain=None, qtype=None, *,
               exact=None, response=None, start=None, end=None, snapshot=None, decision=None,
               addresses=None, route=None, trigger=None, min_elapsed_ms=None):
        cutoff = time.time() - self.max_age
        clauses, args = ['observed >= ?'], [max(cutoff, start or 0)]
        if end is not None:
            clauses.append('observed < ?')
            args.append(end)
        if snapshot is not None:
            clauses.append('seq <= ?')
            args.append(snapshot)
        if before is not None:
            clauses.append('seq < ?')
            args.append(before)
        if source:
            addresses = [source]
        if addresses is not None:
            if addresses:
                clauses.append('source COLLATE NOCASE IN (SELECT value FROM json_each(?))')
                args.append(source_literals(addresses))
            else:
                clauses.append('0')
        if domain:
            clauses.append("domain LIKE ? ESCAPE '\\'")
            args.append('%' + domain.lower().replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%')
        if exact:
            clauses.append('domain IN (?,?)')
            args.extend((exact, exact if exact == '.' else exact + '.'))
        if qtype is not None:
            clauses.append('qtype = ?')
            args.append(qtype)
        with closing(self.connect()) as db:
            # A migration can publish new flags after SQLite fixes the read snapshot.
            has_typed = self.has_typed_columns
            has_block = self.has_block_index
            has_retention = self.has_retention
            has_time_index = self.has_time_index
            db.execute('BEGIN')
            latest = db.execute("SELECT seq FROM sqlite_sequence WHERE name='events'").fetchone()
            lost_before = self.lost_before(db, cutoff, has_retention)
            # A full legacy database can lack the time index. Avoid a scan on page refresh.
            oldest = (db.execute('SELECT min(observed) FROM events WHERE observed>=?', (cutoff,)).fetchone()[0]
                      if has_time_index else None)
            if min_elapsed_ms is not None:
                elapsed = self._event_column('elapsed_ms', 'elapsed_ms', has_typed)
                outcome = self._event_column('outcome', 'outcome', has_typed)
                clauses.append(f"{outcome}='response_observed' AND typeof({elapsed}) IN ('integer','real') "
                               f"AND {elapsed} BETWEEN ? AND ?")
                args.extend((min_elapsed_ms, float_info.max))
            if response:
                column = 'outcome' if response == 'no_response_observed' else 'rcode'
                clauses.append(f'{self._event_column(column, column, has_typed)} = ?')
                args.append(response)
            if route:
                path = self._event_column('resolution_route', 'resolution.route', has_typed)
                action = self._event_column('filter_action', 'filter.action', has_typed)
                if route in ('unknown', 'attention'):
                    unknown = f"({path} IS NULL AND {action} IS NOT 'block')"
                    clauses.append(unknown if route == 'unknown' else f"({unknown} OR {path}='forward_failed')")
                elif route == 'direct':
                    routes = ROUTE_GROUPS[route]
                    clauses.append(f"({path} IN ({','.join('?' for _ in routes)}) OR {action}='block')")
                    args.extend(routes)
                else:
                    routes = ROUTE_GROUPS.get(route, (route,))
                    clauses.append(f"{path} IN ({','.join('?' for _ in routes)})")
                    args.extend(routes)
            if trigger:
                clauses.append(self._event_column('resolution_trigger', 'resolution.trigger', has_typed) + ' = ?')
                args.append(trigger)
            use_block_index = decision == 'block' and has_block
            if use_block_index:
                # The partial index already contains exactly the matching rows.
                clauses.append(BLOCK_PREDICATE)
            elif decision:
                clauses.append(f"{self._event_column('filter_action', 'filter.action', has_typed)} = ?")
                args.append(decision)
            table = 'events INDEXED BY blocked_seq' if use_block_index else 'events'
            rows = db.execute(f'SELECT seq,payload FROM {table} WHERE ' + ' AND '.join(clauses) + ' ORDER BY seq DESC LIMIT ?', (*args, limit + 1)).fetchall()
        return {'events': [dict(json.loads(payload), sequence=seq) for seq, payload in rows[:limit]],
                'oldest_retained': oldest, 'history_trimmed': lost_before > cutoff,
                'snapshot': snapshot if snapshot is not None else (latest[0] if latest else 0),
                'next_before': rows[limit - 1][0] if len(rows) > limit else None,
                'history_changed': snapshot is not None and start is not None and start < lost_before}

    @staticmethod
    def lost_before(db, cutoff, has_retention):
        if not has_retention:
            return cutoff
        row = db.execute('SELECT lost_before FROM retention WHERE singleton=1').fetchone()
        return max(cutoff, row[0]) if row else cutoff

    def analytics(self, hours, now=None, *, devices=None):
        end = int(time.time() if now is None else now)
        start = end - hours * 3600
        width = 300 if hours == 1 else 3600
        cutoff = end - self.max_age
        window = 'observed>=? AND observed<?'
        bounds = max(cutoff, start), end
        # Read one SQLite snapshot without holding the producer's application lock.
        with closing(self.connect()) as db:
            db.execute('PRAGMA temp_store=MEMORY')
            has_typed = self.has_typed_columns
            has_block_index = self.has_block_index
            has_retention = self.has_retention
            has_coverage = self.has_coverage
            db.execute('BEGIN')
            snapshot = db.execute("SELECT seq FROM sqlite_sequence WHERE name='events'").fetchone()
            lost_before = self.lost_before(db, cutoff, has_retention)
            coverage = []
            if has_coverage:
                coverage = db.execute('SELECT start,end FROM coverage WHERE end>? AND start<? ORDER BY start',
                                      (max(start, lost_before), end)).fetchall()
            # Large windows often include almost all retained events. Scan in
            # row order instead of chasing one table page per time-index entry.
            table = 'events'
            if self.has_time_index:
                first = db.execute('SELECT observed FROM events ORDER BY observed LIMIT 1').fetchone()
                if first and bounds[0] <= first[0] < end:
                    table = 'events NOT INDEXED'
            action = 'filter_action' if has_block_index else self._event_column('filter_action', 'filter.action', has_typed)
            route = self._event_column('resolution_route', 'resolution.route', has_typed)
            trigger = self._event_column('resolution_trigger', 'resolution.trigger', has_typed)
            upstream = self._event_column('upstream_ms', 'resolution.upstream_ms', has_typed)
            outcome = self._event_column('outcome', 'outcome', has_typed)
            elapsed = self._event_column('elapsed_ms', 'elapsed_ms', has_typed)
            scope = self._event_column('timing_scope', 'timing_scope', has_typed)
            # Release the WAL snapshot before ranking and sorting. Only the
            # compact projection is held in this connection's memory, never
            # the JSON payloads, and all views still use the same snapshot.
            db.execute(f'''CREATE TEMP TABLE overview AS
                SELECT CAST((observed-?)/? AS INTEGER) AS bucket, domain, source, {action} AS action,
                       CASE WHEN {route}='forward_failed' THEN
                           coalesce(json_extract(payload,'$.resolution.failure.reason'),'unknown') END AS reason,
                       CASE WHEN {route}='forward_failed' THEN CASE
                           WHEN json_extract(payload,'$.rcode')='NXDOMAIN' THEN 'nxdomain'
                           WHEN json_extract(payload,'$.rcode')='NOERROR' AND json_extract(payload,'$.answer_count')=0 THEN 'empty'
                           WHEN {outcome}='no_response_observed' THEN 'missing'
                           ELSE 'other' END END AS final,
                       {route} AS route, {trigger} AS basis, {upstream} AS upstream_ms, {scope} AS scope,
                       CASE WHEN {outcome}='response_observed' AND typeof({elapsed}) IN ('integer','real')
                                 AND {elapsed} BETWEEN 0 AND ? THEN {elapsed} END AS ms
                FROM {table} WHERE {window}''', (start, width, float_info.max, *bounds))
            db.commit()
            # Use the same explicit decisions for the chart and window totals.
            # REFUSED by itself is not evidence of local filtering.
            counts = {index: values for index, *values in db.execute('''
                SELECT bucket,count(*),
                       count(*) FILTER (WHERE action IN ('block','allow','pass')),
                       count(*) FILTER (WHERE action='block'),
                       count(*) FILTER (WHERE ms >= ?),
                       count(*) FILTER (WHERE route='forward_failed')
                FROM overview GROUP BY bucket''', (SLOW_THRESHOLD_MS,))}
            failures = db.execute('''SELECT reason,final,count(*) FROM overview
                WHERE route='forward_failed' GROUP BY reason,final ORDER BY reason,final''').fetchall()
            db.create_aggregate('elapsed_p95', 1, ElapsedP95)
            unknown = db.execute('''SELECT count(*),round(avg(ms),3),elapsed_p95(ms)
                FROM overview WHERE route IS NULL AND action IS NOT 'block' ''').fetchone()
            paths = db.execute('''SELECT route,count(*),round(avg(upstream_ms),3),round(avg(ms),3),elapsed_p95(ms)
                FROM overview WHERE route IS NOT NULL GROUP BY route ORDER BY 2 DESC,1''').fetchall()
            triggers = db.execute('''SELECT route,basis,count(*),round(avg(upstream_ms),3),round(avg(ms),3),elapsed_p95(ms)
                FROM overview WHERE basis IS NOT NULL GROUP BY route,basis ORDER BY route,basis''').fetchall()
            owners = address_owners(devices) if devices is not None else {}
            groups = {device['device_id']: device for device in devices or []}

            def owner(source):
                if source in owners:
                    return owners[source]
                ip = observed_ip(source)
                return owners.get(ip, ip)

            # Rank all source addresses before limiting, so several low-ranked
            # addresses of one device can still put it into the top ten.
            rankings = {}
            for view in ('cn', 'custom_forward'):
                routes = ROUTE_GROUPS.get(view, (view,))
                where = "WHERE route IN (" + ','.join('?' for _ in routes) + ")"
                top = db.execute(f'''SELECT domain,count(*) FROM overview {where}
                    GROUP BY domain ORDER BY count(*) DESC,domain LIMIT 10''', routes)
                items = {'domains': [{'value': v, 'count': n} for v, n in top]}
                sources = db.execute(f'''SELECT source,count(*) FROM overview {where}
                    GROUP BY source ORDER BY count(*) DESC,source''', routes)
                items['sources'] = []
                totals = Counter()
                for source, n in sources:
                    if len(items['sources']) < 10:
                        items['sources'].append({'value': source, 'count': n})
                    if devices is not None:
                        totals[owner(source)] += n
                if devices is not None:
                    items['device_sources'] = device_rank(totals, groups)
                rankings[view] = items
            domains = db.execute('''SELECT domain,count(*) FROM overview
                GROUP BY domain ORDER BY count(*) DESC,domain LIMIT 10''').fetchall()
            source_count, sources, blocked_sources, grouped_rows = db.execute('''
                WITH by_source AS MATERIALIZED (
                    SELECT source,count(*) AS total,
                        count(*) FILTER (WHERE action='block') AS blocked
                    FROM overview GROUP BY source
                )
                SELECT count(*),
                       (SELECT json_group_array(json_array(source,total)) FROM
                           (SELECT source,total FROM by_source ORDER BY total DESC,source LIMIT 10)),
                       (SELECT json_group_array(json_array(source,blocked)) FROM
                           (SELECT source,blocked FROM by_source WHERE blocked>0 ORDER BY blocked DESC,source LIMIT 10)),
                       (SELECT json_group_array(json_array(source,total,blocked)) FROM by_source WHERE ?)
                FROM by_source''',
                (devices is not None,)).fetchone()

            samples, p95, p99, scopes = db.execute('''
                WITH samples AS MATERIALIZED (
                    SELECT ms, COALESCE(NULLIF(NULLIF(scope, ''), 0), 'unknown') AS scope
                    FROM overview WHERE ms IS NOT NULL
                ), totals AS (SELECT count(*) AS n FROM samples),
                tail AS MATERIALIZED (
                    SELECT ms FROM samples ORDER BY ms DESC LIMIT (SELECT n/20+1 FROM totals)
                )
                SELECT n,
                       (SELECT min(ms) FROM tail),
                       (SELECT ms FROM tail ORDER BY ms DESC LIMIT 1
                        OFFSET (SELECT n/100 FROM totals)),
                       (SELECT json_group_object(scope,n) FROM (SELECT scope,count(*) AS n FROM samples GROUP BY scope))
                FROM totals''').fetchone()

        buckets = []
        for i, left in enumerate(range(start, end, width)):
            count, evaluated, blocked, slow, failed = counts.get(i, (0, 0, 0, 0, 0))
            buckets.append({'start': left, 'end': left + width, 'count': count,
                            'evaluated': evaluated, 'blocked': blocked, 'slow': slow, 'failed': failed,
                            'coverage': bucket_coverage(left, left + width, coverage, lost_before)})
        overview = {'start': start, 'end': end, 'snapshot': snapshot[0] if snapshot else 0,
                'total': sum(b['count'] for b in buckets), 'source_count': source_count,
                'latency_samples': samples, 'latency_scopes': json.loads(scopes), 'p95_ms': p95,
                'p99_ms': p99,
                'forward_failures': [{'reason': reason, 'final': final, 'count': n} for reason, final, n in failures],
                'route_rankings': rankings,
                'slow_count': sum(b['slow'] for b in buckets), 'slow_threshold_ms': SLOW_THRESHOLD_MS,
                'unknown_path': dict(zip(('count', 'mean_elapsed_ms', 'p95_elapsed_ms'), unknown)),
                'resolution_triggers': [
                    {'route': path, 'trigger': basis, 'count': n, 'mean_upstream_ms': ms,
                     'mean_elapsed_ms': mean, 'p95_elapsed_ms': tail}
                    for path, basis, n, ms, mean, tail in triggers],
                'resolution_paths': [
                    {'route': name, 'count': count, 'mean_upstream_ms': latency,
                     'mean_elapsed_ms': mean, 'p95_elapsed_ms': tail}
                    for name, count, latency, mean, tail in paths],
                'buckets': buckets, 'domains': [{'value': v, 'count': n} for v, n in domains],
                'sources': [{'value': v, 'count': n} for v, n in json.loads(sources)],
                'evaluated': sum(b['evaluated'] for b in buckets), 'blocked': sum(b['blocked'] for b in buckets),
                'blocked_sources': [{'value': v, 'count': n} for v, n in json.loads(blocked_sources)]}
        if devices is not None:
            grouped, grouped_blocks = Counter(), Counter()
            for source, count, blocked_count in json.loads(grouped_rows):
                key = owner(source)
                grouped[key] += count
                if blocked_count:
                    grouped_blocks[key] += blocked_count
            overview.update(device_sources=device_rank(grouped, groups),
                            blocked_device_sources=device_rank(grouped_blocks, groups))
        return overview

    def observed_sources(self, hours, limit, offset, search, owners, *, end=None, snapshot=None):
        cutoff = time.time() - self.max_age
        end = end if end is not None else int(time.time())
        start = end - hours * 3600
        with closing(self.connect()) as db:
            has_retention = self.has_retention
            has_coverage = self.has_coverage
            db.execute('BEGIN')
            latest = db.execute("SELECT seq FROM sqlite_sequence WHERE name='events'").fetchone()
            version = snapshot if snapshot is not None else (latest[0] if latest else 0)
            lost_before = self.lost_before(db, cutoff, has_retention)
            coverage = []
            if has_coverage:
                coverage = db.execute('SELECT start,end FROM coverage WHERE end>? AND start<?',
                                      (max(start, lost_before), end)).fetchall()
            rows = db.execute('''SELECT source,count(*),max(observed) FROM events
                WHERE observed>=? AND observed<? AND seq<=? GROUP BY source''',
                              (max(start, cutoff), end, version)).fetchall()
        pending = {}
        for source, count, last_seen in rows:
            ip = observed_ip(source)
            if ip in owners or search not in ip.casefold():
                continue
            entry = pending.setdefault(ip, {'ip': ip, 'count': 0, 'last_seen': last_seen})
            entry['count'] += count
            entry['last_seen'] = max(entry['last_seen'], last_seen)
        items = sorted(pending.values(), key=lambda row: (-row['last_seen'], row['ip']))
        return {'start': start, 'end': end, 'snapshot': version, 'total': len(items),
                'coverage': bucket_coverage(start, end, coverage, lost_before),
                'history_changed': snapshot is not None and start < lost_before,
                'items': items[offset:offset + limit],
                'next_offset': offset + limit if offset + limit < len(items) else None}

    def last_source(self, ip, now, max_age):
        with closing(self.connect()) as db:
            return db.execute('''SELECT max(observed) FROM events WHERE observed>=? AND observed<=?
                AND source COLLATE NOCASE IN (SELECT value FROM json_each(?))''',
                              (now - max_age, now, source_literals([ip]))).fetchone()[0]

    def clear(self):
        with self._write_connection() as db:
            with self._transaction(db):
                db.execute('DELETE FROM events')
                if self.has_coverage:
                    db.execute('DELETE FROM coverage')
                self.mark_loss(db, time.time())
            self.row_count = 0
            self.has_retention = True
            self._ensure_optional_schema(db)
            # Reclaim freed pages and truncate WAL so clearing allows shrinking
            # capacity tiers or downgrading without exceeding smaller limits.
            # Never swallow compaction failures; if a checkpoint is busy while
            # the database still exceeds the standard limit, fail loudly so
            # callers know downgrade is not yet safe.
            try:
                db.execute('VACUUM')
                busy, _, _ = db.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()
            except sqlite3.Error as exc:
                raise CompactionError('query_database_compact_failed') from exc
            if busy:
                if self.path.stat().st_size > min(self.max_bytes, DATABASE_BYTES):
                    raise CompactionError('query_database_compact_busy')
                return {'compacted': False, 'compact_reason': 'busy'}
            return {'compacted': True, 'compact_reason': None}

    def summary(self):
        # The writer publishes the count after each commit. Sampling it here
        # lets status remain responsive while SQLite is writing the next batch.
        return {'retained_rows': self.row_count, 'database_bytes': self.path.stat().st_size,
                'limits': {'retention_seconds': self.max_age, 'rows': self.max_rows,
                           'storage_bytes': self.storage_bytes, 'database_bytes': self.max_bytes}}


def rank(counts):
    return [{'value': value, 'count': count} for value, count in
            sorted(counts.items(), key=lambda row: (-row[1], row[0]))[:10]]


def device_rank(counts, groups):
    items = rank(counts)
    for item in items:
        device = groups.get(item['value'])
        if device:
            item.update(device_id=device['device_id'], name=device['name'], binding_revision=device['binding_revision'])
    return items


def bucket_coverage(start, end, intervals, lost_before):
    for left, right in intervals:
        left = max(left, lost_before)
        if left <= start and end <= right:
            return 'complete'
        if max(left, start) < min(right, end):
            return 'partial'
    return 'unknown'
