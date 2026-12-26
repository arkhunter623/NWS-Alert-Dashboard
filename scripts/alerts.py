# NWS Alert Dashboard
# Copyright (C) 2026 Rob Wolff <rob@borked.io>
# Licensed under the GNU General Public License v3.0 or later.

"""Shared alert persistence — SQLite-backed, safe for concurrent writers.

Multi-source schema: each row is one canonical alert that may have been seen
by any combination of sources (radio / nwws / api). Dedup and merge logic
lives in ingest.py; this module owns the schema and low-level queries.
"""
import json
import os
import sqlite3
import time
import uuid
from pathlib import Path

DB_PATH   = os.environ.get('ALERTS_DB_PATH', '/alerts/alerts.db')
AUDIO_DIR = os.environ.get('ALERTS_AUDIO_DIR', '/alerts/audio')
MAPS_DIR  = os.environ.get('ALERTS_MAPS_DIR', '/alerts/maps')
_SIGNAL   = Path('/tmp/alerts_updated')

# Columns added by the multi-source rearchitecture (June 2026).
_MIGRATION_COLUMNS = [
    ('vtec_key',    'TEXT'),    # 'KDTX.TO.W.0042.2026'
    ('vtec_action', 'TEXT'),    # latest VTEC action seen (NEW/CON/EXT/CAN/...)
    ('api_id',      'TEXT'),    # api.weather.gov properties.id
    ('nwws_id',     'TEXT'),    # NWWS-OI product id
    ('sources',     'TEXT'),    # JSON {"radio": ts, "api": ts, ...}
    ('first_source', 'TEXT'),
    ('fips',        'TEXT'),    # JSON list of 6-digit PSSCCC codes
    ('ugc',         'TEXT'),    # JSON list of UGC codes
    ('headline',    'TEXT'),
    ('description', 'TEXT'),
    ('instruction', 'TEXT'),
    ('raw_product', 'TEXT'),    # NWWS raw text product
    ('geometry',    'TEXT'),    # GeoJSON geometry (storm polygon)
    ('severity',    'TEXT'),
    ('onset',       'REAL'),
    ('notified_at', 'REAL'),    # set once by whichever source notifies first
    ('map_file',    'TEXT'),    # '{id}.png' under /alerts/maps
    ('map_sent',    'INTEGER DEFAULT 0'),
    ('is_test',     'INTEGER DEFAULT 0'),
    ('updated_at',   'REAL'),               # last content revision time
    ('update_count', 'INTEGER DEFAULT 0'),  # number of content revisions seen
    ('renotified_at', 'REAL'),              # last re-notification (throttle clock)
    ('revisions',    'TEXT'),               # JSON array of prior-version snapshots
    ('dismissed_at', 'REAL'),               # hidden from the dashboard by an operator
    ('hazards',      'TEXT'),               # JSON dict of NWS IBW hazard tags
    ('storm_motion', 'TEXT'),               # JSON dict of TIME...MOT...LOC storm vector
    ('is_escalation', 'INTEGER DEFAULT 0'), # 1 if alert escalated (PDS/Emergency/Observed TOR)
    ('mqtt_notified', 'INTEGER DEFAULT 0'), # 1 if published to MQTT as a new alert
    ('mqtt_cleared', 'INTEGER DEFAULT 0'),  # 1 once /clear lifecycle event was emitted
    ('promoted_rmt', 'INTEGER DEFAULT 0'),  # 1 if 1st RWT of month was promoted to RMT on MQTT
    ('mqtt_include_active', 'INTEGER DEFAULT 0'),  # 1 if a test alert opted into retained /active
]


def _signal():
    """Touch a file so the SSE endpoint knows to push a fresh snapshot."""
    _SIGNAL.touch()


def _conn():
    conn = sqlite3.connect(DB_PATH, timeout=10, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def new_alert_id() -> str:
    return f"{int(time.time())}-{uuid.uuid4().hex[:8]}"


_initialized = False


def init_db():
    global _initialized
    if _initialized:
        return
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    Path(AUDIO_DIR).mkdir(parents=True, exist_ok=True)
    Path(MAPS_DIR).mkdir(parents=True, exist_ok=True)
    with _conn() as c:
        c.execute('PRAGMA journal_mode=WAL')
        c.execute('''
            CREATE TABLE IF NOT EXISTS alerts (
                id                TEXT PRIMARY KEY,
                eee               TEXT,
                event_name        TEXT NOT NULL,
                alert_time        REAL NOT NULL,
                expires_at        REAL,
                priority          INTEGER NOT NULL,
                topic             TEXT,
                header_message    TEXT,
                transcript        TEXT,
                transcript_status TEXT NOT NULL DEFAULT 'skipped',
                audio_file        TEXT,
                created_at        REAL NOT NULL
            )
        ''')
        for col, decl in _MIGRATION_COLUMNS:
            try:
                c.execute(f'ALTER TABLE alerts ADD COLUMN {col} {decl}')
                if col == 'mqtt_cleared':
                    # Mark already-expired historical rows cleared so the upgrade
                    # does not emit /clear events for old past alerts.
                    c.execute(
                        'UPDATE alerts SET mqtt_cleared = 1 '
                        'WHERE expires_at IS NOT NULL AND expires_at <= ?',
                        (time.time(),)
                    )
            except sqlite3.OperationalError:
                pass  # column already exists
        c.execute('CREATE INDEX IF NOT EXISTS idx_alerts_time ON alerts(alert_time)')
        c.execute('CREATE INDEX IF NOT EXISTS idx_alerts_api ON alerts(api_id)')
        c.execute('CREATE INDEX IF NOT EXISTS idx_alerts_vtec ON alerts(vtec_key)')
        c.execute('''CREATE UNIQUE INDEX IF NOT EXISTS idx_alerts_vtec_unique
                     ON alerts(vtec_key) WHERE vtec_key IS NOT NULL''')
        # Backfill pre-rearchitecture rows (radio was the only source then).
        c.execute('''
            UPDATE alerts
               SET first_source = 'radio',
                   sources      = json_object('radio', alert_time),
                   notified_at  = alert_time
             WHERE first_source IS NULL
        ''')
        c.commit()
    _initialized = True


def parse_expires_at(tttt: str, alert_time: float) -> float:
    """Convert SAME purge field (4-digit HHMM) to an expiry timestamp.

    SAME TTTT is HH (00-99) followed by MM (00-59). A garbled radio decode like
    '9999' would otherwise yield a multi-day 'active' alert that pollutes the
    candidate set and dashboard, so out-of-range values fall back to 1 h."""
    try:
        if len(tttt) < 4:
            raise ValueError('short')
        hh, mm = int(tttt[:2]), int(tttt[2:4])
        if not (0 <= hh <= 99 and 0 <= mm < 60) or (hh == 0 and mm == 0):
            raise ValueError('out of range')
        return alert_time + hh * 3600 + mm * 60
    except (ValueError, TypeError):
        return alert_time + 3600  # default 1 h if unparseable/garbled


# ── Row access for ingest (callers pass a live connection so that match +
#    write happen inside one BEGIN IMMEDIATE transaction) ─────────────────────

def transaction():
    """Connection with an immediate write lock; caller commits/closes."""
    init_db()
    conn = _conn()
    conn.execute('BEGIN IMMEDIATE')
    return conn


def find_by_vtec_key(conn, vtec_key: str):
    row = conn.execute('SELECT * FROM alerts WHERE vtec_key = ?', (vtec_key,)).fetchone()
    return dict(row) if row else None


def find_by_native_id(conn, column: str, value: str):
    assert column in ('api_id', 'nwws_id')
    row = conn.execute(f'SELECT * FROM alerts WHERE {column} = ?', (value,)).fetchone()
    return dict(row) if row else None


def find_candidates(conn, now: float, window_secs: int = 1800):
    """Rows that could heuristically match a new arrival: recent or unexpired.

    LIMIT is generous so a large outbreak (many simultaneous active warnings in
    the area) can't evict the true match from the candidate set and cause a
    duplicate row + duplicate notification."""
    rows = conn.execute(
        '''SELECT * FROM alerts
            WHERE alert_time > ? OR (expires_at IS NOT NULL AND expires_at > ?)
            ORDER BY alert_time DESC LIMIT 200''',
        (now - window_secs, now)
    ).fetchall()
    return [dict(r) for r in rows]


def insert_full(conn, row: dict):
    cols = ', '.join(row.keys())
    qs   = ', '.join('?' * len(row))
    conn.execute(f'INSERT INTO alerts ({cols}) VALUES ({qs})', list(row.values()))


def merge_alert(conn, alert_id: str, fields: dict):
    if not fields:
        return
    sets = ', '.join(f'{k} = ?' for k in fields)
    conn.execute(f'UPDATE alerts SET {sets} WHERE id = ?',
                 list(fields.values()) + [alert_id])


def claim_notification(conn, alert_id: str, now: float) -> bool:
    """Atomically claim the right to notify. True for exactly one caller."""
    cur = conn.execute(
        'UPDATE alerts SET notified_at = ? WHERE id = ? AND notified_at IS NULL',
        (now, alert_id))
    return cur.rowcount == 1


# ── Standalone helpers (own their connection) ─────────────────────────────────

def update_alert_audio(alert_id, audio_file):
    with _conn() as c:
        c.execute('UPDATE alerts SET audio_file = ? WHERE id = ?',
                  (audio_file, alert_id))
        c.commit()
    _signal()


def set_transcript_status(alert_id: str, status: str):
    with _conn() as c:
        c.execute('UPDATE alerts SET transcript_status = ? WHERE id = ?',
                  (status, alert_id))
        c.commit()
    _signal()


def apply_radio_transcript(alert_id: str, transcript_text: str,
                           voice_hazards=None, voice_motion=None):
    """Persist offline radio STT transcript and fill any missing hazards/motion.

    Never overwrites rich wire/API hazard fields (`overwrite=False`). Returns
    `(updated_row_dict_or_None, newly_escalated_bool)`.
    """
    import os as _os
    import sys as _sys
    _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
    import hazards as haz_mod

    conn = transaction()
    newly_escalated = False
    try:
        row = conn.execute('SELECT * FROM alerts WHERE id = ?', (alert_id,)).fetchone()
        if not row:
            conn.rollback()
            return None, False
        cur = dict(row)
        updates = {
            'transcript': transcript_text,
            'transcript_status': 'done',
        }
        old_haz = None
        if cur.get('hazards'):
            try:
                old_haz = json.loads(cur['hazards'])
            except ValueError:
                old_haz = None
        merged_json, changed = haz_mod.merge_hazards(
            cur.get('hazards'), voice_hazards, overwrite=False
        )
        if merged_json and (changed or not cur.get('hazards')):
            updates['hazards'] = merged_json
            if haz_mod.hazards_escalated(old_haz, voice_hazards) and not cur.get('is_escalation'):
                updates['is_escalation'] = 1
                newly_escalated = True

        if voice_motion and not cur.get('storm_motion'):
            updates['storm_motion'] = json.dumps(voice_motion)

        merge_alert(conn, alert_id, updates)
        conn.commit()
        fresh = conn.execute('SELECT * FROM alerts WHERE id = ?', (alert_id,)).fetchone()
        out = dict(fresh) if fresh else None
    finally:
        conn.close()
    _signal()
    return out, newly_escalated


def mark_mqtt_notified(alert_id: str):
    """Record that an alert was published to MQTT so `/clear` fires when it ends."""
    init_db()
    with _conn() as c:
        c.execute('UPDATE alerts SET mqtt_notified = 1 WHERE id = ?', (alert_id,))
        c.commit()


_RMT_MONTH_KEY = '_INTERNAL_LAST_RMT_MONTH'
_RMT_ALERT_KEY = '_INTERNAL_LAST_RMT_ALERT_ID'
_RMT_TS_KEY    = '_INTERNAL_LAST_RMT_TS'


def get_rmt_latch_status() -> dict:
    """Return `{month, alert_id, promoted_at}` for the monthly RWT→RMT latch."""
    init_db()
    import settings as _settings
    _settings.init_settings()
    out = {'month': None, 'alert_id': None, 'promoted_at': None}
    with _conn() as c:
        rows = c.execute(
            'SELECT key, value FROM settings WHERE key IN (?, ?, ?)',
            (_RMT_MONTH_KEY, _RMT_ALERT_KEY, _RMT_TS_KEY)
        ).fetchall()
    for r in rows:
        if r['key'] == _RMT_MONTH_KEY and r['value']:
            out['month'] = r['value']
        elif r['key'] == _RMT_ALERT_KEY and r['value']:
            out['alert_id'] = r['value']
        elif r['key'] == _RMT_TS_KEY and r['value']:
            try:
                out['promoted_at'] = float(r['value'])
            except ValueError:
                pass
    return out


def reset_rmt_latch():
    """Clear the monthly RWT→RMT latch so the next real RWT promotes to RMT."""
    init_db()
    import settings as _settings
    _settings.init_settings()
    with _conn() as c:
        c.execute(
            'DELETE FROM settings WHERE key IN (?, ?, ?)',
            (_RMT_MONTH_KEY, _RMT_ALERT_KEY, _RMT_TS_KEY)
        )
        c.commit()
    _settings._touch_signal()
    _settings.invalidate_cache()


def record_real_rmt_month(year_month: str, alert_id: str = ''):
    """If a genuine RMT arrives first in `year_month`, satisfy the monthly latch."""
    if not year_month:
        return
    init_db()
    import settings as _settings
    _settings.init_settings()
    now = time.time()
    conn = transaction()
    try:
        row = conn.execute(
            'SELECT value FROM settings WHERE key = ?', (_RMT_MONTH_KEY,)
        ).fetchone()
        if not row or row['value'] < year_month:
            for k, v in ((_RMT_MONTH_KEY, year_month),
                         (_RMT_ALERT_KEY, alert_id or 'native-rmt'),
                         (_RMT_TS_KEY, str(now))):
                conn.execute('''
                    INSERT INTO settings (key, value, is_secret, updated_at)
                    VALUES (?, ?, 0, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                ''', (k, v, now))
        conn.commit()
    finally:
        conn.close()
    _settings._touch_signal()
    _settings.invalidate_cache()


def claim_monthly_rmt_promotion(alert_id: str, year_month: str) -> bool:
    """Atomically promote the first real RWT of `year_month` to RMT.

    Idempotent for the promoted `alert_id` across merges, audio_ready, and /clear,
    persisted in SQLite so container restarts mid-month never double-fire monthly
    sounding-device tests. Synthetic dashboard test alerts (`is_test=1`) never
    consume the real monthly calendar latch.
    """
    if not alert_id or not year_month:
        return False
    init_db()
    import settings as _settings
    _settings.init_settings()
    now = time.time()
    promoted = False
    newly_claimed = False
    conn = transaction()
    try:
        arow = conn.execute(
            'SELECT id, eee, is_test, promoted_rmt FROM alerts WHERE id = ?',
            (alert_id,)
        ).fetchone()
        if not arow:
            conn.rollback()
            return False
        if arow['promoted_rmt']:
            conn.commit()
            return True
        if arow['is_test'] or arow['eee'] != 'RWT':
            conn.commit()
            return False

        srow = conn.execute(
            'SELECT value FROM settings WHERE key = ?', (_RMT_MONTH_KEY,)
        ).fetchone()
        if srow and srow['value'] >= year_month:
            conn.commit()
            return False

        conn.execute('UPDATE alerts SET promoted_rmt = 1 WHERE id = ?', (alert_id,))
        for k, v in ((_RMT_MONTH_KEY, year_month),
                     (_RMT_ALERT_KEY, alert_id),
                     (_RMT_TS_KEY, str(now))):
            conn.execute('''
                INSERT INTO settings (key, value, is_secret, updated_at)
                VALUES (?, ?, 0, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            ''', (k, v, now))
        conn.commit()
        promoted = True
        newly_claimed = True
    finally:
        conn.close()

    if newly_claimed:
        _settings._touch_signal()
        _settings.invalidate_cache()
        _signal()
    return promoted


def claim_mqtt_clear(alert_id: str) -> bool:
    """Atomically mark an alert's end-of-lifecycle MQTT /clear event as sent."""
    init_db()
    with _conn() as c:
        cur = c.execute(
            'UPDATE alerts SET mqtt_cleared = 1 WHERE id = ? AND COALESCE(mqtt_cleared, 0) = 0',
            (alert_id,)
        )
        c.commit()
        return cur.rowcount == 1


def find_newly_expired_for_mqtt(now: float, max_age_secs: int = 7200) -> list[dict]:
    """MQTT-published non-test alerts that recently expired and haven't emitted /clear yet."""
    init_db()
    with _conn() as c:
        rows = c.execute(
            '''SELECT * FROM alerts
                WHERE (COALESCE(mqtt_notified, 0) = 1 OR notified_at IS NOT NULL)
                  AND COALESCE(is_test, 0) = 0
                  AND COALESCE(mqtt_cleared, 0) = 0
                  AND expires_at IS NOT NULL
                  AND expires_at <= ?
                  AND expires_at > ?
                ORDER BY expires_at ASC LIMIT 50''',
            (now, now - max_age_secs)
        ).fetchall()
    return [dict(r) for r in rows]


def update_alert(alert_id, transcript, transcript_status, audio_file=None):
    """Legacy helper (pre-rearchitecture transcript flow)."""
    with _conn() as c:
        c.execute('''
            UPDATE alerts
               SET transcript=?, transcript_status=?, audio_file=?
             WHERE id=?
        ''', (transcript, transcript_status, audio_file, alert_id))
        c.commit()
    _signal()


def set_map_file(alert_id, map_file, map_sent=None):
    with _conn() as c:
        if map_sent is None:
            c.execute('UPDATE alerts SET map_file = ? WHERE id = ?', (map_file, alert_id))
        else:
            c.execute('UPDATE alerts SET map_file = ?, map_sent = ? WHERE id = ?',
                      (map_file, int(map_sent), alert_id))
        c.commit()
    _signal()


def get_alerts(limit=100, include_dismissed=False):
    """Newest alerts first. Dismissed rows are hidden by default; they stay in
    the DB (and in get_alert) so a re-notification can bring them back."""
    init_db()
    where = '' if include_dismissed else 'WHERE dismissed_at IS NULL '
    with _conn() as c:
        rows = c.execute(
            f'SELECT * FROM alerts {where}ORDER BY alert_time DESC LIMIT ?', (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


def get_alert(alert_id):
    init_db()
    with _conn() as c:
        row = c.execute('SELECT * FROM alerts WHERE id=?', (alert_id,)).fetchone()
    return dict(row) if row else None


def dismiss_alert(alert_id) -> bool:
    """Hide an alert from the dashboard. True if a row was newly dismissed.

    Deliberately a soft flag, not a DELETE: api_poller re-ingests every active
    alert each cycle and dedup is DB-driven, so a deleted row would be recreated
    with notified_at NULL and notify a second time. Audio and map files are left
    for cleanup() to reclaim by age.
    """
    init_db()
    with _conn() as c:
        n = c.execute(
            'UPDATE alerts SET dismissed_at = ? WHERE id = ? AND dismissed_at IS NULL',
            (time.time(), alert_id)
        ).rowcount
        c.commit()
    if n:
        _signal()
    return bool(n)


def undismiss_alert(alert_id) -> bool:
    """Restore a previously dismissed alert back onto the dashboard."""
    init_db()
    with _conn() as c:
        n = c.execute(
            'UPDATE alerts SET dismissed_at = NULL WHERE id = ? AND dismissed_at IS NOT NULL',
            (alert_id,)
        ).rowcount
        c.commit()
    if n:
        _signal()
    return bool(n)


def get_dismissed_alerts(limit=200):
    """Return dismissed alerts, most recently dismissed first."""
    init_db()
    with _conn() as c:
        rows = c.execute(
            'SELECT * FROM alerts WHERE dismissed_at IS NOT NULL '
            'ORDER BY dismissed_at DESC LIMIT ?',
            (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


def _safe_unlink(base_dir: str, filename: str):
    if not filename:
        return
    try:
        base = Path(base_dir).resolve()
        target = (base / filename).resolve()
        if base in target.parents and target.is_file():
            target.unlink()
    except OSError:
        pass


def delete_alert(alert_id) -> bool:
    """Permanently delete an alert row and its audio/map files from disk.

    Callers should restrict hard-deletion to test alerts or expired alerts:
    deleting a still-active real alert would cause api_poller to re-ingest and
    re-notify on its next poll cycle.
    """
    init_db()
    with _conn() as c:
        row = c.execute(
            'SELECT id, audio_file, map_file FROM alerts WHERE id = ?',
            (alert_id,)
        ).fetchone()
        if not row:
            return False
        c.execute('DELETE FROM alerts WHERE id = ?', (alert_id,))
        c.commit()
    _safe_unlink(AUDIO_DIR, row['audio_file'])
    _safe_unlink(MAPS_DIR, row['map_file'])
    _signal()
    return True


def cleanup():
    """Purge old audio/map files, expired test alerts, and old DB records."""
    import config
    audio_days = config.env_int('AUDIO_RETAIN_DAYS', 365)
    db_days    = config.env_int('DB_RETAIN_DAYS', 0)
    now        = time.time()
    init_db()

    if audio_days > 0:
        cutoff = now - audio_days * 86400
        with _conn() as c:
            rows = c.execute(
                'SELECT id, audio_file, map_file FROM alerts '
                'WHERE (audio_file IS NOT NULL OR map_file IS NOT NULL) AND alert_time < ?',
                (cutoff,)
            ).fetchall()
            for row in rows:
                for d, f in ((AUDIO_DIR, row['audio_file']), (MAPS_DIR, row['map_file'])):
                    if f:
                        try:
                            (Path(d) / f).unlink()
                        except OSError:
                            pass
            if rows:
                c.execute(
                    'UPDATE alerts SET audio_file = NULL, map_file = NULL WHERE alert_time < ?',
                    (cutoff,)
                )
                c.commit()
        print(f'cleanup: purged audio/maps for {len(rows)} alert(s) older than {audio_days}d', flush=True)

    # Test alerts live for 24 h
    with _conn() as c:
        test_rows = c.execute(
            'SELECT id, audio_file, map_file FROM alerts WHERE is_test = 1 AND alert_time < ?',
            (now - 86400,)
        ).fetchall()
        for row in test_rows:
            for d, f in ((AUDIO_DIR, row['audio_file']), (MAPS_DIR, row['map_file'])):
                if f:
                    try:
                        (Path(d) / f).unlink()
                    except OSError:
                        pass
        if test_rows:
            c.execute('DELETE FROM alerts WHERE is_test = 1 AND alert_time < ?', (now - 86400,))
            c.commit()
            print(f'cleanup: deleted {len(test_rows)} test alert(s)', flush=True)

    if db_days > 0:
        cutoff = now - db_days * 86400
        with _conn() as c:
            n = c.execute('SELECT COUNT(*) FROM alerts WHERE alert_time < ?', (cutoff,)).fetchone()[0]
            c.execute('DELETE FROM alerts WHERE alert_time < ?', (cutoff,))
            c.commit()
        print(f'cleanup: deleted {n} DB record(s) older than {db_days}d', flush=True)
