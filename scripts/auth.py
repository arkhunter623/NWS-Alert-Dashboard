#!/usr/bin/env python3
#
# NWS Alert Dashboard
# Copyright (C) 2026 Rob Wolff <rob@borked.io>
# Licensed under the GNU General Public License v3.0 or later.
#
"""Authentication, password hashing, server-side sessions, CSRF, and rate limiting.

Security design:
  - Passwords hashed with Argon2id (PHC format, m=64 MiB, t=3, p=4, 16-byte salt).
    Uses `argon2-cffi` when installed, with a native `cryptography` Argon2id
    fallback emitting/verifying the identical RFC 9106 PHC string.
  - Constant-time dummy Argon2id verification when a username is unknown or
    OIDC-only so login latency does not leak valid usernames.
  - Server-side sessions in SQLite storing ONLY SHA-256(session_token), never the
    raw cookie value, paired with a per-session 256-bit CSRF token.
  - Password changes immediately revoke other active sessions for that user.
  - Sliding-window brute-force rate limiting persisted in SQLite across threads
    and container restarts.
  - Pre-auth forms (/login, /setup) protected by HMAC-SHA256 double-submit CSRF
    bound to a short-lived HttpOnly cookie.
"""
import argparse
import getpass
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
from typing import Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config
import settings

SESSION_COOKIE = 'nws_session'
PRE_CSRF_COOKIE = 'nws_pre_csrf'
OIDC_BIND_COOKIE = 'nws_oidc_bind'

MIN_PASSWORD_LEN = 12
MAX_PASSWORD_LEN = 256
_USERNAME_RE = re.compile(r'^[A-Za-z0-9_.-]{3,64}$')

# Argon2id OWASP recommended parameters (64 MiB, 3 iterations, 4 lanes)
_ARGON_MEMORY_KIB = 65536
_ARGON_TIME_COST = 3
_ARGON_PARALLELISM = 4
_ARGON_HASH_LEN = 32
_ARGON_SALT_LEN = 16

try:
    from argon2 import PasswordHasher as _Argon2Hasher
    from argon2.exceptions import VerifyMismatchError as _Argon2Mismatch
    from argon2.exceptions import VerificationError as _Argon2VerifyErr
    from argon2.exceptions import InvalidHashError as _Argon2InvalidHash
    _PH = _Argon2Hasher(
        time_cost=_ARGON_TIME_COST,
        memory_cost=_ARGON_MEMORY_KIB,
        parallelism=_ARGON_PARALLELISM,
        hash_len=_ARGON_HASH_LEN,
        salt_len=_ARGON_SALT_LEN,
    )
except ImportError:
    _PH = None

from cryptography.exceptions import InvalidKey as _CryptoInvalidKey
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id as _CryptoArgon2id

_dummy_lock = threading.Lock()
_DUMMY_HASH: Optional[str] = None


def _sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def _conn():
    conn = sqlite3.connect(settings.db_path(), timeout=10, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys = ON')
    return conn


# ── Password hashing (Argon2id) ───────────────────────────────────────────────

def hash_password(password: str) -> str:
    """Hash a plaintext password using Argon2id in standard PHC format."""
    if _PH is not None:
        return _PH.hash(password)
    kdf = _CryptoArgon2id(
        salt=os.urandom(_ARGON_SALT_LEN),
        length=_ARGON_HASH_LEN,
        iterations=_ARGON_TIME_COST,
        lanes=_ARGON_PARALLELISM,
        memory_cost=_ARGON_MEMORY_KIB,
    )
    return kdf.derive_phc_encoded(password.encode('utf-8'))


def verify_password(password: str, encoded_hash: str) -> bool:
    """Constant-time Argon2id password verification against a PHC string."""
    if not encoded_hash or not isinstance(password, str):
        return False
    if _PH is not None:
        try:
            return bool(_PH.verify(encoded_hash, password))
        except (_Argon2Mismatch, _Argon2VerifyErr, _Argon2InvalidHash):
            return False
    try:
        _CryptoArgon2id.verify_phc_encoded(password.encode('utf-8'), encoded_hash)
        return True
    except (_CryptoInvalidKey, ValueError, TypeError):
        return False


def needs_rehash(encoded_hash: str) -> bool:
    if not encoded_hash:
        return False
    if _PH is not None:
        try:
            return bool(_PH.check_needs_rehash(encoded_hash))
        except Exception:
            return False
    expected = f'$argon2id$v=19$m={_ARGON_MEMORY_KIB},t={_ARGON_TIME_COST},p={_ARGON_PARALLELISM}$'
    return not encoded_hash.startswith(expected)


def _dummy_hash() -> str:
    global _DUMMY_HASH
    with _dummy_lock:
        if _DUMMY_HASH is None:
            _DUMMY_HASH = hash_password(secrets.token_urlsafe(32))
        return _DUMMY_HASH


# ── Input validation ──────────────────────────────────────────────────────────

def validate_username(username: str) -> Optional[str]:
    """Return an error message if invalid, else None."""
    u = (username or '').strip()
    if not _USERNAME_RE.fullmatch(u):
        return 'Username must be 3–64 characters using letters, numbers, ".", "_", or "-".'
    return None


def validate_password(password: str, username: str = '') -> Optional[str]:
    """NIST SP 800-63B / OWASP ASVS password validation. Returns error or None."""
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_LEN:
        return f'Password must be at least {MIN_PASSWORD_LEN} characters long.'
    if len(password) > MAX_PASSWORD_LEN:
        return f'Password must not exceed {MAX_PASSWORD_LEN} characters.'
    if not password.strip():
        return 'Password cannot consist solely of whitespace.'
    if username and password.strip().lower() == username.strip().lower():
        return 'Password cannot be the same as your username.'
    return None


# ── Schema & bootstrap ────────────────────────────────────────────────────────

def init_auth():
    """Create auth tables if needed, run optional env bootstrap, and prune stale rows."""
    settings.init_settings()
    with _conn() as c:
        c.execute('PRAGMA journal_mode=WAL')
        c.execute('''
            CREATE TABLE IF NOT EXISTS users (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                username      TEXT NOT NULL UNIQUE COLLATE NOCASE,
                display_name  TEXT,
                email         TEXT,
                password_hash TEXT,
                auth_provider TEXT NOT NULL DEFAULT 'local',
                oidc_sub      TEXT UNIQUE,
                is_admin      INTEGER NOT NULL DEFAULT 1,
                disabled      INTEGER NOT NULL DEFAULT 0,
                created_at    REAL NOT NULL,
                last_login_at REAL
            )
        ''')
        c.execute('''
            CREATE TABLE IF NOT EXISTS sessions (
                token_hash   TEXT PRIMARY KEY,
                user_id      INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                csrf_token   TEXT NOT NULL,
                created_at   REAL NOT NULL,
                expires_at   REAL NOT NULL,
                last_seen_at REAL NOT NULL,
                ip_address   TEXT,
                user_agent   TEXT
            )
        ''')
        c.execute('CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id)')
        c.execute('CREATE INDEX IF NOT EXISTS idx_sessions_exp ON sessions(expires_at)')
        c.execute('''
            CREATE TABLE IF NOT EXISTS login_attempts (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                ip_address   TEXT NOT NULL,
                username     TEXT NOT NULL,
                attempted_at REAL NOT NULL
            )
        ''')
        c.execute('CREATE INDEX IF NOT EXISTS idx_attempts_ip ON login_attempts(ip_address, attempted_at)')
        c.execute('CREATE INDEX IF NOT EXISTS idx_attempts_user ON login_attempts(username, attempted_at)')
        c.execute('''
            CREATE TABLE IF NOT EXISTS oidc_states (
                state_hash         TEXT PRIMARY KEY,
                browser_nonce_hash TEXT NOT NULL,
                oidc_nonce         TEXT NOT NULL,
                code_verifier      TEXT NOT NULL,
                next_url           TEXT,
                created_at         REAL NOT NULL,
                expires_at         REAL NOT NULL
            )
        ''')
        c.commit()

    _maybe_seed_env_admin()
    cleanup_auth()


def _maybe_seed_env_admin():
    """Seed an initial admin user from AUTH_ADMIN_USER / AUTH_ADMIN_PASS when DB has no users."""
    seed_user = config.env('AUTH_ADMIN_USER').strip()
    seed_pass = config.env('AUTH_ADMIN_PASS')
    if not seed_user or not seed_pass:
        return
    if user_count() > 0:
        return
    u_err = validate_username(seed_user)
    p_err = validate_password(seed_pass, seed_user)
    if u_err or p_err:
        print(f'auth: WARNING — AUTH_ADMIN_USER/PASS invalid ({u_err or p_err}); skipping seed',
              flush=True)
        return
    try:
        create_local_user(seed_user, seed_pass, is_admin=True, first_user_only=True)
        print(f"auth: seeded initial admin user '{seed_user}' from environment", flush=True)
    except ValueError:
        pass


def cleanup_auth():
    """Purge expired sessions, expired OIDC auth states, and old login attempt records."""
    now = time.time()
    with _conn() as c:
        c.execute('DELETE FROM sessions WHERE expires_at <= ?', (now,))
        c.execute('DELETE FROM oidc_states WHERE expires_at <= ?', (now,))
        c.execute('DELETE FROM login_attempts WHERE attempted_at <= ?', (now - 86400,))
        c.commit()


# ── User management ───────────────────────────────────────────────────────────

def _public_user(row) -> dict:
    return {
        'id': row['id'],
        'username': row['username'],
        'display_name': row['display_name'] or row['username'],
        'email': row['email'] or '',
        'auth_provider': row['auth_provider'],
        'is_admin': bool(row['is_admin']),
        'disabled': bool(row['disabled']),
        'created_at': row['created_at'],
        'last_login_at': row['last_login_at'],
        'has_password': bool(row['password_hash']),
    }


def user_count() -> int:
    try:
        with _conn() as c:
            return int(c.execute('SELECT COUNT(*) FROM users').fetchone()[0])
    except sqlite3.Error:
        return 0


def local_admin_count() -> int:
    try:
        with _conn() as c:
            return int(c.execute(
                "SELECT COUNT(*) FROM users WHERE auth_provider = 'local' "
                "AND is_admin = 1 AND disabled = 0"
            ).fetchone()[0])
    except sqlite3.Error:
        return 0


def needs_initial_setup() -> bool:
    """True when no users exist yet and OIDC is not configured."""
    import oidc
    return user_count() == 0 and not oidc.is_enabled()


def list_users() -> list[dict]:
    init_auth()
    with _conn() as c:
        rows = c.execute('SELECT * FROM users ORDER BY id ASC').fetchall()
    return [_public_user(r) for r in rows]


def get_user_by_id(user_id: int) -> Optional[dict]:
    with _conn() as c:
        row = c.execute('SELECT * FROM users WHERE id = ?', (user_id,)).fetchone()
    return _public_user(row) if row else None


def create_local_user(username: str, password: str, display_name: str = '',
                      email: str = '', is_admin: bool = True,
                      first_user_only: bool = False) -> dict:
    """Create a local user with an Argon2id password hash.

    When `first_user_only=True` (used by `/setup`), creation runs inside an
    immediate transaction that aborts if any user already exists.
    """
    init_auth()
    username = (username or '').strip()
    u_err = validate_username(username)
    if u_err:
        raise ValueError(u_err)
    p_err = validate_password(password, username)
    if p_err:
        raise ValueError(p_err)

    pw_hash = hash_password(password)
    now = time.time()
    conn = _conn()
    try:
        conn.execute('BEGIN IMMEDIATE')
        if first_user_only:
            existing = conn.execute('SELECT COUNT(*) FROM users').fetchone()[0]
            if existing > 0:
                raise PermissionError('Initial setup has already been completed.')
        dup = conn.execute('SELECT id FROM users WHERE username = ? COLLATE NOCASE',
                           (username,)).fetchone()
        if dup:
            raise ValueError('That username is already taken.')
        cur = conn.execute('''
            INSERT INTO users
              (username, display_name, email, password_hash, auth_provider,
               is_admin, disabled, created_at)
            VALUES (?, ?, ?, ?, 'local', ?, 0, ?)
        ''', (username, (display_name or '').strip() or None,
              (email or '').strip() or None, pw_hash, int(bool(is_admin)), now))
        uid = cur.lastrowid
        row = conn.execute('SELECT * FROM users WHERE id = ?', (uid,)).fetchone()
        conn.commit()
        return _public_user(row)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def change_password(user_id: int, new_password: str,
                    keep_session_token: Optional[str] = None):
    """Update a local user's password and revoke other sessions."""
    init_auth()
    with _conn() as c:
        row = c.execute('SELECT * FROM users WHERE id = ?', (user_id,)).fetchone()
        if not row:
            raise ValueError('User not found.')
        if row['auth_provider'] != 'local':
            raise ValueError('SSO users authenticate through their OIDC provider.')
        err = validate_password(new_password, row['username'])
        if err:
            raise ValueError(err)
        pw_hash = hash_password(new_password)
        c.execute('UPDATE users SET password_hash = ? WHERE id = ?', (pw_hash, user_id))
        c.commit()
    revoke_user_sessions(user_id, keep_token=keep_session_token)


def _active_admin_count(conn) -> int:
    return int(conn.execute(
        'SELECT COUNT(*) FROM users WHERE is_admin = 1 AND disabled = 0'
    ).fetchone()[0])


def update_user(user_id: int, *, actor_user_id: int,
                display_name: Optional[str] = None,
                is_admin: Optional[bool] = None,
                disabled: Optional[bool] = None) -> dict:
    """Update a user's display name, admin role, or disabled status with lockout guards."""
    init_auth()
    conn = _conn()
    try:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('SELECT * FROM users WHERE id = ?', (user_id,)).fetchone()
        if not row:
            raise ValueError('User not found.')

        new_admin = bool(row['is_admin']) if is_admin is None else bool(is_admin)
        new_disabled = bool(row['disabled']) if disabled is None else bool(disabled)
        new_display = (row['display_name'] if display_name is None
                       else ((display_name or '').strip()[:64] or None))

        if user_id == actor_user_id:
            if not new_admin:
                raise ValueError('You cannot remove administrator rights from your own account.')
            if new_disabled:
                raise ValueError('You cannot disable your own account.')

        was_active_admin = bool(row['is_admin']) and not bool(row['disabled'])
        will_be_active_admin = new_admin and not new_disabled
        if was_active_admin and not will_be_active_admin:
            if _active_admin_count(conn) <= 1:
                raise ValueError('At least one active administrator account must remain.')

        conn.execute('''
            UPDATE users
               SET display_name = ?, is_admin = ?, disabled = ?
             WHERE id = ?
        ''', (new_display, int(new_admin), int(new_disabled), user_id))
        if new_disabled:
            conn.execute('DELETE FROM sessions WHERE user_id = ?', (user_id,))
        updated = conn.execute('SELECT * FROM users WHERE id = ?', (user_id,)).fetchone()
        conn.commit()
        return _public_user(updated)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def delete_user(user_id: int, *, actor_user_id: int) -> bool:
    """Delete a user account (and cascade-revoke their sessions) with lockout guards."""
    init_auth()
    if user_id == actor_user_id:
        raise ValueError('You cannot delete your own signed-in account.')
    conn = _conn()
    try:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('SELECT * FROM users WHERE id = ?', (user_id,)).fetchone()
        if not row:
            conn.rollback()
            return False
        if row['is_admin'] and not row['disabled'] and _active_admin_count(conn) <= 1:
            raise ValueError('Cannot delete the last remaining active administrator.')
        conn.execute('DELETE FROM sessions WHERE user_id = ?', (user_id,))
        conn.execute('DELETE FROM users WHERE id = ?', (user_id,))
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def authenticate_local(username: str, password: str) -> Optional[dict]:
    """Verify local username + password in constant time. Returns user dict or None."""
    init_auth()
    u = (username or '').strip()
    with _conn() as c:
        row = c.execute(
            'SELECT * FROM users WHERE username = ? COLLATE NOCASE', (u,)
        ).fetchone()

    if not row or not row['password_hash'] or row['auth_provider'] != 'local' or row['disabled']:
        # Always run Argon2id against a dummy hash so unknown/OIDC/disabled accounts
        # have the exact same response time as a bad password on a valid local user.
        verify_password(password or '', _dummy_hash())
        return None

    if not verify_password(password or '', row['password_hash']):
        return None

    now = time.time()
    with _conn() as c:
        if needs_rehash(row['password_hash']):
            c.execute('UPDATE users SET password_hash = ?, last_login_at = ? WHERE id = ?',
                      (hash_password(password), now, row['id']))
        else:
            c.execute('UPDATE users SET last_login_at = ? WHERE id = ?', (now, row['id']))
        c.commit()
        updated = c.execute('SELECT * FROM users WHERE id = ?', (row['id'],)).fetchone()
    return _public_user(updated)


def upsert_oidc_user(sub: str, preferred_username: str = '',
                     display_name: str = '', email: str = '',
                     is_admin: bool = True) -> dict:
    """Create or update an OIDC-authenticated user keyed by `oidc_sub`.

    Never collides with or overwrites a local account: if the preferred username
    matches an existing user, a suffix is appended automatically.
    """
    init_auth()
    if not sub:
        raise ValueError('OIDC subject (sub) claim is missing.')
    now = time.time()
    conn = _conn()
    try:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('SELECT * FROM users WHERE oidc_sub = ?', (sub,)).fetchone()
        if row:
            if row['disabled']:
                raise PermissionError('This user account is disabled.')
            conn.execute('''
                UPDATE users
                   SET display_name  = COALESCE(?, display_name),
                       email         = COALESCE(?, email),
                       is_admin      = ?,
                       last_login_at = ?
                 WHERE id = ?
            ''', ((display_name or '').strip() or None,
                  (email or '').strip() or None,
                  int(bool(is_admin)), now, row['id']))
            updated = conn.execute('SELECT * FROM users WHERE id = ?', (row['id'],)).fetchone()
            conn.commit()
            return _public_user(updated)

        # Sanitize candidate username from preferred_username / email / sub
        raw_base = (preferred_username or (email.split('@')[0] if email else '') or 'sso-user').strip()
        base = re.sub(r'[^A-Za-z0-9_.-]+', '-', raw_base).strip('.-') or 'sso-user'
        if len(base) < 3:
            base = f'sso-{base}'
        base = base[:56]
        candidate = base
        suffix = 1
        while conn.execute('SELECT 1 FROM users WHERE username = ? COLLATE NOCASE',
                           (candidate,)).fetchone():
            suffix += 1
            candidate = f'{base}-{suffix}'

        cur = conn.execute('''
            INSERT INTO users
              (username, display_name, email, password_hash, auth_provider,
               oidc_sub, is_admin, disabled, created_at, last_login_at)
            VALUES (?, ?, ?, NULL, 'oidc', ?, ?, 0, ?, ?)
        ''', (candidate, (display_name or '').strip() or candidate,
              (email or '').strip() or None, sub, int(bool(is_admin)), now, now))
        uid = cur.lastrowid
        created = conn.execute('SELECT * FROM users WHERE id = ?', (uid,)).fetchone()
        conn.commit()
        return _public_user(created)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# ── Brute-force login rate limiting ───────────────────────────────────────────

def _lockout_window() -> int:
    return max(60, config.env_int('AUTH_LOCKOUT_WINDOW_SECS', 900))


def _max_attempts() -> int:
    return max(3, config.env_int('AUTH_MAX_LOGIN_ATTEMPTS', 5))


def check_rate_limit(ip_address: str, username: str) -> tuple[bool, int]:
    """Return `(allowed, retry_after_secs)` for a login attempt."""
    init_auth()
    now = time.time()
    window = _lockout_window()
    cutoff = now - window
    max_user = _max_attempts()
    max_ip = max(max_user * 3, 15)
    ip = (ip_address or 'unknown').strip()
    user = (username or '').strip().lower()

    with _conn() as c:
        ip_rows = c.execute(
            'SELECT attempted_at FROM login_attempts '
            'WHERE ip_address = ? AND attempted_at > ? ORDER BY attempted_at ASC',
            (ip, cutoff)
        ).fetchall()
        if len(ip_rows) >= max_ip:
            retry = max(1, int(window - (now - ip_rows[0]['attempted_at'])) + 1)
            return False, retry

        if user:
            u_rows = c.execute(
                'SELECT attempted_at FROM login_attempts '
                'WHERE ip_address = ? AND username = ? AND attempted_at > ? '
                'ORDER BY attempted_at ASC',
                (ip, user, cutoff)
            ).fetchall()
            if len(u_rows) >= max_user:
                retry = max(1, int(window - (now - u_rows[0]['attempted_at'])) + 1)
                return False, retry

    return True, 0


def record_failed_attempt(ip_address: str, username: str):
    init_auth()
    with _conn() as c:
        c.execute(
            'INSERT INTO login_attempts (ip_address, username, attempted_at) VALUES (?, ?, ?)',
            ((ip_address or 'unknown').strip(), (username or '').strip().lower()[:64], time.time())
        )
        c.commit()


def clear_failed_attempts(ip_address: str, username: str):
    init_auth()
    with _conn() as c:
        c.execute(
            'DELETE FROM login_attempts WHERE ip_address = ? AND username = ?',
            ((ip_address or 'unknown').strip(), (username or '').strip().lower()[:64])
        )
        c.commit()


# ── Server-side sessions & CSRF ───────────────────────────────────────────────

def session_ttl_secs() -> int:
    hours = max(1, config.env_int('AUTH_SESSION_HOURS', 168))
    return hours * 3600


def create_session(user_id: int, ip_address: str = '',
                   user_agent: str = '') -> tuple[str, str, int]:
    """Create a server-side session. Returns `(raw_token, csrf_token, ttl_secs)`."""
    init_auth()
    raw_token = secrets.token_urlsafe(32)
    csrf_token = secrets.token_urlsafe(32)
    now = time.time()
    ttl = session_ttl_secs()
    with _conn() as c:
        c.execute('''
            INSERT INTO sessions
              (token_hash, user_id, csrf_token, created_at, expires_at,
               last_seen_at, ip_address, user_agent)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ''', (_sha256_hex(raw_token), user_id, csrf_token, now, now + ttl,
              now, (ip_address or '')[:64], (user_agent or '')[:256]))
        c.commit()
    return raw_token, csrf_token, ttl


def get_session(raw_token: Optional[str]) -> Optional[dict]:
    """Resolve a raw session cookie token to `{user: dict, csrf_token: str, expires_at: float}`."""
    if not raw_token or not isinstance(raw_token, str):
        return None
    if not os.path.exists(settings.db_path()):
        return None
    now = time.time()
    th = _sha256_hex(raw_token)
    try:
        with _conn() as c:
            row = c.execute('''
                SELECT s.token_hash, s.csrf_token, s.expires_at, s.last_seen_at,
                       u.id, u.username, u.display_name, u.email, u.password_hash,
                       u.auth_provider, u.is_admin, u.disabled, u.created_at, u.last_login_at
                  FROM sessions s
                  JOIN users u ON u.id = s.user_id
                 WHERE s.token_hash = ?
            ''', (th,)).fetchone()
            if not row:
                return None
            if row['expires_at'] <= now or row['disabled']:
                c.execute('DELETE FROM sessions WHERE token_hash = ?', (th,))
                c.commit()
                return None
            if (now - (row['last_seen_at'] or 0)) >= 60:
                c.execute('UPDATE sessions SET last_seen_at = ? WHERE token_hash = ?',
                          (now, th))
                c.commit()
    except sqlite3.Error:
        return None

    return {
        'user': _public_user(row),
        'csrf_token': row['csrf_token'],
        'expires_at': row['expires_at'],
    }


def revoke_session(raw_token: Optional[str]):
    if not raw_token:
        return
    try:
        with _conn() as c:
            c.execute('DELETE FROM sessions WHERE token_hash = ?', (_sha256_hex(raw_token),))
            c.commit()
    except sqlite3.Error:
        pass


def revoke_user_sessions(user_id: int, keep_token: Optional[str] = None):
    init_auth()
    with _conn() as c:
        if keep_token:
            c.execute('DELETE FROM sessions WHERE user_id = ? AND token_hash != ?',
                      (user_id, _sha256_hex(keep_token)))
        else:
            c.execute('DELETE FROM sessions WHERE user_id = ?', (user_id,))
        c.commit()


def verify_csrf(expected_csrf: str, provided_csrf: Optional[str]) -> bool:
    if not expected_csrf or not provided_csrf:
        return False
    return hmac.compare_digest(str(expected_csrf), str(provided_csrf))


# ── Pre-auth CSRF (for /login and /setup HTML forms) ──────────────────────────

def issue_pre_csrf(purpose: str, existing_cookie: Optional[str] = None) -> tuple[str, str]:
    """Return `(cookie_nonce, form_token)` for an unauthenticated HTML form."""
    cookie_nonce = existing_cookie if (existing_cookie and len(existing_cookie) >= 24) \
        else secrets.token_urlsafe(24)
    ts = int(time.time())
    key = settings.get_master_key()
    msg = f'{purpose}:{ts}:{cookie_nonce}'.encode('utf-8')
    sig = hmac.new(key, msg, hashlib.sha256).hexdigest()
    return cookie_nonce, f'{ts}.{sig}'


def verify_pre_csrf(purpose: str, cookie_nonce: Optional[str],
                    form_token: Optional[str], max_age: int = 7200) -> bool:
    if not cookie_nonce or not form_token or '.' not in form_token:
        return False
    ts_str, sig = form_token.split('.', 1)
    try:
        ts = int(ts_str)
    except ValueError:
        return False
    now = int(time.time())
    if ts > now + 60 or (now - ts) > max_age:
        return False
    key = settings.get_master_key()
    msg = f'{purpose}:{ts}:{cookie_nonce}'.encode('utf-8')
    expected = hmac.new(key, msg, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, sig)


# ── OIDC PKCE state storage ───────────────────────────────────────────────────

def save_oidc_state(state: str, browser_bind: str, oidc_nonce: str,
                    code_verifier: str, next_url: str = '/'):
    init_auth()
    now = time.time()
    with _conn() as c:
        c.execute('''
            INSERT INTO oidc_states
              (state_hash, browser_nonce_hash, oidc_nonce, code_verifier,
               next_url, created_at, expires_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        ''', (_sha256_hex(state), _sha256_hex(browser_bind), oidc_nonce,
              code_verifier, next_url or '/', now, now + 600))
        c.commit()


def consume_oidc_state(state: str, browser_bind: Optional[str]) -> Optional[dict]:
    """Atomically pop and verify an OIDC state + browser-binding cookie."""
    if not state or not browser_bind:
        return None
    init_auth()
    sh = _sha256_hex(state)
    bh = _sha256_hex(browser_bind)
    now = time.time()
    conn = _conn()
    try:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute(
            'SELECT * FROM oidc_states WHERE state_hash = ?', (sh,)
        ).fetchone()
        conn.execute('DELETE FROM oidc_states WHERE state_hash = ?', (sh,))
        conn.commit()
    except Exception:
        conn.rollback()
        return None
    finally:
        conn.close()

    if not row or row['expires_at'] <= now:
        return None
    if not hmac.compare_digest(row['browser_nonce_hash'], bh):
        return None
    return {
        'oidc_nonce': row['oidc_nonce'],
        'code_verifier': row['code_verifier'],
        'next_url': row['next_url'] or '/',
    }


# ── CLI administration (`docker exec ... python3 /app/scripts/auth.py ...`) ───

def _read_cli_password(from_stdin: bool, prompt: str = 'Password: ') -> str:
    if from_stdin:
        return sys.stdin.readline().rstrip('\r\n')
    p1 = getpass.getpass(prompt)
    p2 = getpass.getpass('Confirm password: ')
    if p1 != p2:
        raise ValueError('Passwords do not match.')
    return p1


def _cli():
    ap = argparse.ArgumentParser(description='Manage NWS Alert Dashboard users')
    sub = ap.add_subparsers(dest='cmd', required=True)

    c_add = sub.add_parser('create-admin', help='Create a local admin user')
    c_add.add_argument('username')
    c_add.add_argument('--password-stdin', action='store_true',
                       help='Read password from stdin instead of interactive prompt')

    c_rst = sub.add_parser('reset-password', help='Reset password for a local user')
    c_rst.add_argument('username')
    c_rst.add_argument('--password-stdin', action='store_true',
                       help='Read password from stdin instead of interactive prompt')

    sub.add_parser('list-users', help='List all users')
    args = ap.parse_args()

    init_auth()
    if args.cmd == 'list-users':
        for u in list_users():
            role = 'admin' if u['is_admin'] else 'viewer'
            state = 'disabled' if u['disabled'] else 'active'
            print(f"{u['id']:>3}  {u['username']:<24}  {u['auth_provider']:<6}  {role:<6}  {state}")
        return

    try:
        pw = _read_cli_password(args.password_stdin)
        if args.cmd == 'create-admin':
            user = create_local_user(args.username, pw, is_admin=True)
            print(f"Created admin user '{user['username']}' (id={user['id']}).")
        elif args.cmd == 'reset-password':
            with _conn() as c:
                row = c.execute('SELECT id FROM users WHERE username = ? COLLATE NOCASE',
                                (args.username.strip(),)).fetchone()
            if not row:
                raise ValueError(f"User '{args.username}' not found.")
            change_password(row['id'], pw)
            print(f"Updated password and revoked active sessions for '{args.username}'.")
    except Exception as e:
        print(f'error: {e}', file=sys.stderr)
        sys.exit(1)


if __name__ == '__main__':
    _cli()
