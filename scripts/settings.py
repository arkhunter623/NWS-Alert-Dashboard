#!/usr/bin/env python3
#
# NWS Alert Dashboard
# Copyright (C) 2026 Rob Wolff <rob@borked.io>
# Licensed under the GNU General Public License v3.0 or later.
#
"""Persistent runtime settings store in SQLite with Fernet encryption for secrets.

Precedence across the dashboard:
    SQLite `settings` table  →  environment (.env)  →  code default

Cross-process cache invalidation uses `/tmp/settings_updated`: writers touch the
sentinel after committing, and readers reload when its mtime changes (or when
the active DB path changes in tests). Reading a setting never creates the DB
file if it does not exist yet.
"""
import os
import sqlite3
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken

_SIGNAL = Path('/tmp/settings_updated')
_ENC_PREFIX = 'enc:v1:'

# Keys automatically encrypted at rest when stored in SQLite.
SECRET_KEYS = frozenset({
    'NWWS_PASS',
    'NTFY_PASS',
    'MQTT_PASS',
    'NOTIFY_URLS',
    'OIDC_CLIENT_SECRET',
    'AUTH_ADMIN_PASS',
    'RADIO_STT_HTTP_KEY',
})

_lock = threading.RLock()
_cache_db_path: Optional[str] = None
_cache_mtime: Optional[float] = None
_cache_loaded_at: float = 0.0
_cache_values: dict[str, str] = {}
_fernet_by_dir: dict[str, Fernet] = {}


def db_path() -> str:
    """Active SQLite path, honoring runtime test overrides on `alerts.DB_PATH`."""
    alerts_mod = sys.modules.get('alerts')
    if alerts_mod is not None and getattr(alerts_mod, 'DB_PATH', None):
        return alerts_mod.DB_PATH
    return os.environ.get('ALERTS_DB_PATH', '/alerts/alerts.db')


def _conn(path: Optional[str] = None):
    conn = sqlite3.connect(path or db_path(), timeout=10, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def _key_file_for(path: str) -> Path:
    return Path(path).resolve().parent / 'secret.key'


def get_master_key(path: Optional[str] = None) -> bytes:
    """Return the persistent 44-byte URL-safe base64 Fernet key for the DB dir.

    Generated atomically with 0600 permissions if absent.
    """
    target = path or db_path()
    key_file = _key_file_for(target)
    key_dir = key_file.parent
    with _lock:
        if key_file.exists():
            try:
                if key_file.stat().st_mode & 0o077:
                    os.chmod(key_file, 0o600)
            except OSError:
                pass
            return key_file.read_bytes().strip()

        key_dir.mkdir(parents=True, exist_ok=True)
        raw_key = Fernet.generate_key()
        fd, tmp = tempfile.mkstemp(dir=str(key_dir), prefix='.secret.key.')
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, 'wb') as f:
                f.write(raw_key + b'\n')
            # Link rather than clobber if another process raced us on first boot
            try:
                os.link(tmp, str(key_file))
            except FileExistsError:
                pass
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        return key_file.read_bytes().strip()


def _fernet(path: Optional[str] = None) -> Fernet:
    target = path or db_path()
    key_dir = str(_key_file_for(target).parent)
    with _lock:
        f = _fernet_by_dir.get(key_dir)
        if f is None:
            f = Fernet(get_master_key(target))
            _fernet_by_dir[key_dir] = f
        return f


def _encrypt(plaintext: str, path: Optional[str] = None) -> str:
    token = _fernet(path).encrypt(plaintext.encode('utf-8')).decode('ascii')
    return _ENC_PREFIX + token


def _decrypt(stored: str, path: Optional[str] = None) -> str:
    if not stored.startswith(_ENC_PREFIX):
        return stored
    token = stored[len(_ENC_PREFIX):].encode('ascii')
    try:
        return _fernet(path).decrypt(token).decode('utf-8')
    except InvalidToken:
        print('settings: WARNING — could not decrypt a secret setting (key mismatch)',
              flush=True)
        return ''


def _signal_mtime() -> Optional[float]:
    try:
        return os.path.getmtime(_SIGNAL)
    except OSError:
        return None


def _touch_signal():
    try:
        _SIGNAL.touch()
    except OSError:
        pass


def invalidate_cache():
    global _cache_db_path, _cache_mtime, _cache_loaded_at
    with _lock:
        _cache_db_path = None
        _cache_mtime = None
        _cache_loaded_at = 0.0
        _cache_values.clear()


def init_settings(path: Optional[str] = None):
    """Ensure the `settings` table and master encryption key exist."""
    target = path or db_path()
    Path(target).parent.mkdir(parents=True, exist_ok=True)
    get_master_key(target)
    with _conn(target) as c:
        c.execute('PRAGMA journal_mode=WAL')
        c.execute('''
            CREATE TABLE IF NOT EXISTS settings (
                key        TEXT PRIMARY KEY,
                value      TEXT NOT NULL,
                is_secret  INTEGER NOT NULL DEFAULT 0,
                updated_at REAL NOT NULL
            )
        ''')
        c.commit()


def _reload_if_needed():
    global _cache_db_path, _cache_mtime, _cache_loaded_at, _cache_values
    target = db_path()
    now = time.time()
    sig = _signal_mtime()

    with _lock:
        if (_cache_db_path == target
                and _cache_mtime == sig
                and (now - _cache_loaded_at) < 5.0):
            return

        if not os.path.exists(target):
            _cache_db_path = target
            _cache_mtime = sig
            _cache_loaded_at = now
            _cache_values = {}
            return

        values: dict[str, str] = {}
        try:
            with _conn(target) as c:
                rows = c.execute(
                    'SELECT key, value, is_secret FROM settings'
                ).fetchall()
            for r in rows:
                val = r['value']
                if r['is_secret'] or val.startswith(_ENC_PREFIX):
                    val = _decrypt(val, target)
                values[r['key']] = val
        except sqlite3.OperationalError:
            # `settings` table has not been created yet — treat as empty.
            values = {}
        except sqlite3.Error as e:
            print(f'settings: db read warning: {e}', flush=True)
            return

        _cache_db_path = target
        _cache_mtime = sig
        _cache_loaded_at = now
        _cache_values = values


def get_override(key: str) -> Optional[str]:
    """Return the DB-configured string value for `key`, or None if unset in DB."""
    _reload_if_needed()
    with _lock:
        return _cache_values.get(key)


def set_setting(key: str, value: str, is_secret: Optional[bool] = None):
    """Persist a single runtime setting in SQLite (encrypting secrets at rest)."""
    set_many({key: value}, secret_overrides={key: is_secret} if is_secret is not None else None)


def set_many(items: dict[str, str], secret_overrides: Optional[dict[str, bool]] = None):
    """Atomically persist multiple settings in SQLite and signal all processes."""
    if not items:
        return
    target = db_path()
    init_settings(target)
    now = time.time()
    overrides = secret_overrides or {}
    rows = []
    for k, v in items.items():
        s_val = '' if v is None else str(v)
        secret = overrides[k] if k in overrides and overrides[k] is not None else (k in SECRET_KEYS)
        stored = _encrypt(s_val, target) if (secret and s_val) else s_val
        rows.append((k, stored, int(bool(secret)), now))

    with _conn(target) as c:
        c.executemany('''
            INSERT INTO settings (key, value, is_secret, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value      = excluded.value,
                is_secret  = excluded.is_secret,
                updated_at = excluded.updated_at
        ''', rows)
        c.commit()
    _touch_signal()
    invalidate_cache()


def delete_setting(key: str) -> bool:
    """Remove a DB override so `key` falls back to `.env` / default."""
    target = db_path()
    if not os.path.exists(target):
        return False
    init_settings(target)
    with _conn(target) as c:
        n = c.execute('DELETE FROM settings WHERE key = ?', (key,)).rowcount
        c.commit()
    if n:
        _touch_signal()
        invalidate_cache()
    return bool(n)


def get_all_settings(mask_secrets: bool = True) -> dict[str, dict]:
    """Return metadata for every setting currently stored in SQLite."""
    target = db_path()
    if not os.path.exists(target):
        return {}
    out: dict[str, dict] = {}
    try:
        with _conn(target) as c:
            rows = c.execute(
                'SELECT key, value, is_secret, updated_at FROM settings ORDER BY key'
            ).fetchall()
    except sqlite3.Error:
        return {}

    for r in rows:
        if r['key'].startswith('_INTERNAL_'):
            continue
        secret = bool(r['is_secret'] or r['key'] in SECRET_KEYS)
        plain = _decrypt(r['value'], target) if (r['is_secret'] or r['value'].startswith(_ENC_PREFIX)) else r['value']
        out[r['key']] = {
            'value': ('••••••••' if (mask_secrets and secret and plain) else plain),
            'has_value': bool(plain),
            'is_secret': secret,
            'updated_at': r['updated_at'],
        }
    return out
