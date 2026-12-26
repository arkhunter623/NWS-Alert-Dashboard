#!/usr/bin/env python3
#
# NWS Alert Dashboard
# Copyright (C) 2026 Rob Wolff <rob@borked.io>
# Licensed under the GNU General Public License v3.0 or later.
#
"""Declarative schema, state snapshot, and input validation for Admin Panel settings."""
import os
import sys
from typing import Any, Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import auth
import config
import settings

# Default NOTIFY_EVENT_CODES / PRIORITY_* from .env.example so the interactive
# matrix starts with sensible defaults even when .env leaves them blank.
DEFAULT_PRIORITY_5 = 'TOR EVI FFW EAN NUW'
DEFAULT_PRIORITY_4 = (
    'BZW EQW EVA EWW FRW SPW SVR TOA WSW HWW LEW RHW FLW CEM LAE CHW HMW BHW '
    'EHW ECW WCW RFW HZW ISW LKW XHW HFW GLW SRW SEW SUW AFW UPW TYW BLU'
)
DEFAULT_PRIORITY_3 = (
    'ADR BWW CDW CWW DBA DBW DEW FCW FSW FZW IFW LSW NIC POS SPS SSW SVA SVS '
    'TOE TRA WFA WSA SQW EHA HTY ECA WCY WCA WWY WIY FGY FRY FZA HZA FWA DUY '
    'AQA SMY DUW CFY CFS LFW LFA LFY LFS HYY BZA LKA LKY ZRY ZFY CWY XHA TSY '
    'SUY RPS BHS ASY AFY LWY BSY GLA SRA HFA SEA SCY SIY RBY SWY BWY UPY UPA '
    'LOY MFY MWS TYA TYS'
)

# Each entry: key -> metadata dict
# restart: None (live), 'nwws' (NWWS reconnect/restart), 'container' (container restart)
SCHEMA: dict[str, dict[str, Any]] = {
    # ── General & UI ──────────────────────────────────────────────────────────
    'SITE_TITLE':          {'tab': 'general', 'type': 'str',   'default': 'NWS Alert Dashboard'},
    'SITE_SUBTITLE':       {'tab': 'general', 'type': 'str',   'default': ''},
    'SITE_FOOTER':         {'tab': 'general', 'type': 'str',   'default': ''},
    'SITE_DEFAULT_THEME':  {'tab': 'general', 'type': 'enum',  'default': 'auto',
                            'choices': ('auto', 'dark', 'light', 'rose', 'sakura', 'ocean', 'high-contrast')},
    'SITE_TIMEZONE':       {'tab': 'general', 'type': 'str',   'default': ''},
    'LOCATION':            {'tab': 'general', 'type': 'str',   'default': '', 'restart': 'container'},
    'DEDUP_WINDOW_SECS':   {'tab': 'general', 'type': 'int',   'default': 600, 'min': 30, 'max': 86400},
    'WEB_PUSH_ENABLED':    {'tab': 'general', 'type': 'bool',  'default': True},
    'PUSH_VAPID_EMAIL':    {'tab': 'general', 'type': 'str',   'default': 'admin@localhost'},
    'RADAR_ENABLED':       {'tab': 'general', 'type': 'bool',  'default': True},
    'RADAR_TILE_URL':      {'tab': 'general', 'type': 'str',
                            'default': 'https://mesonet.agron.iastate.edu/cache/tile.py/1.0.0/ridge::USCOMP-N0Q-{stamp}/{z}/{x}/{y}.png'},
    'RADAR_OPACITY':       {'tab': 'general', 'type': 'float', 'default': 0.55, 'min': 0.0, 'max': 1.0},
    'RADAR_STEP_MIN':      {'tab': 'general', 'type': 'int',   'default': 5, 'min': 1, 'max': 60},
    'RADAR_LOOKBACK_MIN':  {'tab': 'general', 'type': 'int',   'default': 20, 'min': 5, 'max': 240},
    'RADAR_MAX_FRAMES':    {'tab': 'general', 'type': 'int',   'default': 24, 'min': 2, 'max': 120},
    'RADAR_MAX_SPAN_HOURS':{'tab': 'general', 'type': 'int',   'default': 2, 'min': 1, 'max': 24},
    'RADAR_FRAME_MS':      {'tab': 'general', 'type': 'int',   'default': 450, 'min': 100, 'max': 5000},
    'RADAR_DWELL_MS':      {'tab': 'general', 'type': 'int',   'default': 1400, 'min': 100, 'max': 10000},
    'RADAR_LATENCY_SEC':   {'tab': 'general', 'type': 'int',   'default': 300, 'min': 0, 'max': 3600},
    'MAP_ENABLED':         {'tab': 'general', 'type': 'bool',  'default': True},
    'MAP_BUFFER_KM':       {'tab': 'general', 'type': 'int',   'default': 120, 'min': 10, 'max': 1000, 'restart': 'container'},
    'MAP_ZOOM_MIN':        {'tab': 'general', 'type': 'int',   'default': 6, 'min': 3, 'max': 12, 'restart': 'container'},
    'MAP_ZOOM_MAX':        {'tab': 'general', 'type': 'int',   'default': 11, 'min': 5, 'max': 15, 'restart': 'container'},
    'MAP_TILE_URL':        {'tab': 'general', 'type': 'str',
                            'default': 'https://tile.openstreetmap.org/{z}/{x}/{y}.png', 'restart': 'container'},
    'MAP_REFRESH_DAYS':    {'tab': 'general', 'type': 'int',   'default': 30, 'min': 1, 'max': 365},
    'AUDIO_RETAIN_DAYS':   {'tab': 'general', 'type': 'int',   'default': 365, 'min': 0, 'max': 36500},
    'DB_RETAIN_DAYS':      {'tab': 'general', 'type': 'int',   'default': 0, 'min': 0, 'max': 36500},

    # ── Notifications & Event Routing ─────────────────────────────────────────
    'NOTIFY_URLS':               {'tab': 'notifications', 'type': 'str',  'default': '', 'secret': True},
    'NTFY_URL':                  {'tab': 'notifications', 'type': 'str',  'default': ''},
    'NTFY_USER':                 {'tab': 'notifications', 'type': 'str',  'default': ''},
    'NTFY_PASS':                 {'tab': 'notifications', 'type': 'str',  'default': '', 'secret': True},
    'NTFY_PRIORITY_5_TOPIC':     {'tab': 'notifications', 'type': 'str',  'default': 'nws'},
    'NTFY_PRIORITY_4_TOPIC':     {'tab': 'notifications', 'type': 'str',  'default': 'nws'},
    'NTFY_PRIORITY_3_TOPIC':     {'tab': 'notifications', 'type': 'str',  'default': 'nws'},
    'NTFY_TOPIC_DEFAULT':        {'tab': 'notifications', 'type': 'str',  'default': 'nws'},
    'NTFY_PRIORITY_DEFAULT':     {'tab': 'notifications', 'type': 'int',  'default': 3, 'min': 1, 'max': 5},
    'NOTIFY_EVENT_CODES':        {'tab': 'notifications', 'type': 'str',  'default': ''},
    'NOTIFY_PRIORITY_5_CODES':   {'tab': 'notifications', 'type': 'str',  'default': DEFAULT_PRIORITY_5},
    'NOTIFY_PRIORITY_4_CODES':   {'tab': 'notifications', 'type': 'str',  'default': DEFAULT_PRIORITY_4},
    'NOTIFY_PRIORITY_3_CODES':   {'tab': 'notifications', 'type': 'str',  'default': DEFAULT_PRIORITY_3},
    'NOTIFY_MAP_ATTACH':         {'tab': 'notifications', 'type': 'bool', 'default': True},
    'NOTIFY_MAP_FOLLOWUP':       {'tab': 'notifications', 'type': 'bool', 'default': True},
    'RENOTIFY_ON_UPDATE':        {'tab': 'notifications', 'type': 'enum', 'default': 'escalation',
                                  'choices': ('off', 'escalation', 'all')},
    'RENOTIFY_MIN_INTERVAL_SECS':{'tab': 'notifications', 'type': 'int',  'default': 600, 'min': 0, 'max': 86400},
    'REVISION_HISTORY_MAX':      {'tab': 'notifications', 'type': 'int',  'default': 12, 'min': 1, 'max': 100},

    # ── Sources (Filters, API, NWWS-OI, Radio) ────────────────────────────────
    'FILTER_SAME_CODES':         {'tab': 'sources', 'type': 'str',   'default': '', 'restart': 'container'},
    'FILTER_ZONES':              {'tab': 'sources', 'type': 'str',   'default': ''},
    'API_ENABLED':               {'tab': 'sources', 'type': 'bool',  'default': True, 'restart': 'container'},
    'API_ZONES':                 {'tab': 'sources', 'type': 'str',   'default': ''},
    'API_POLL_SECS':             {'tab': 'sources', 'type': 'int',   'default': 120, 'min': 15, 'max': 3600},
    'API_POLL_SECS_DEGRADED':    {'tab': 'sources', 'type': 'int',   'default': 30, 'min': 10, 'max': 1800},
    'API_BASE_URL':              {'tab': 'sources', 'type': 'str',   'default': 'https://api.weather.gov'},
    'API_USER_AGENT':            {'tab': 'sources', 'type': 'str',   'default': 'nws-alert-dashboard (you@example.com)'},
    'NWWS_ENABLED':              {'tab': 'sources', 'type': 'bool',  'default': False, 'restart': 'container'},
    'NWWS_USER':                 {'tab': 'sources', 'type': 'str',   'default': '', 'restart': 'nwws'},
    'NWWS_PASS':                 {'tab': 'sources', 'type': 'str',   'default': '', 'secret': True, 'restart': 'nwws'},
    'NWWS_SERVERS':              {'tab': 'sources', 'type': 'str',
                                  'default': 'nwws-oi-cprk.weather.gov nwws-oi-bldr.weather.gov', 'restart': 'nwws'},
    'NWWS_ROOM':                 {'tab': 'sources', 'type': 'str',
                                  'default': 'nwws@conference.nwws-oi.weather.gov', 'restart': 'nwws'},
    'NWWS_RESOURCE':             {'tab': 'sources', 'type': 'str',   'default': 'nwws', 'restart': 'nwws'},
    'NWWS_CONNECT_TIMEOUT':      {'tab': 'sources', 'type': 'float', 'default': 10.0, 'min': 2.0, 'max': 120.0, 'restart': 'nwws'},
    'NWWS_PILS':                 {'tab': 'sources', 'type': 'str',
                                  'default': 'TOR SVR SVS FFW FFS FLW FLS FFA EWW SMW MWS SQW WSW NPW WCN WOU SEL SPS CEM CDW LAE EVI SPW HLS CFW'},
    'NWWS_OFFICES':              {'tab': 'sources', 'type': 'str',   'default': ''},
    'NWWS_LOG_ONLY':             {'tab': 'sources', 'type': 'bool',  'default': False, 'restart': 'nwws'},
    'RADIO_ENABLED':             {'tab': 'sources', 'type': 'bool',  'default': True, 'restart': 'container'},
    'RADIO_RECORD_TESTS':        {'tab': 'sources', 'type': 'bool',  'default': False},
    'RADIO_FREQUENCY':           {'tab': 'sources', 'type': 'str',   'default': '', 'restart': 'container'},
    'RADIO_FREQUENCY_FALLBACK':  {'tab': 'sources', 'type': 'str',   'default': '', 'restart': 'container'},
    'RADIO_SILENCE_TIMEOUT_HOURS':{'tab': 'sources', 'type': 'int',  'default': 24, 'min': 1, 'max': 720, 'restart': 'container'},
    'RADIO_FAILBACK_HOURS':      {'tab': 'sources', 'type': 'int',   'default': 72, 'min': 1, 'max': 720, 'restart': 'container'},
    'RADIO_GAIN':                {'tab': 'sources', 'type': 'str',   'default': '49.6', 'restart': 'container'},
    'RADIO_PPM':                 {'tab': 'sources', 'type': 'int',   'default': 0, 'min': -500, 'max': 500, 'restart': 'container'},
    'RADIO_BANDWIDTH':           {'tab': 'sources', 'type': 'str',   'default': '48k', 'restart': 'container'},
    'RADIO_VOICE_WAIT':          {'tab': 'sources', 'type': 'int',   'default': 180, 'min': 15, 'max': 600},
    'RADIO_HEADER_LEAD_SECS':    {'tab': 'sources', 'type': 'int',   'default': 7, 'min': 0, 'max': 30},
    'RADIO_EOM_TRAIL_SECS':      {'tab': 'sources', 'type': 'int',   'default': 3, 'min': 0, 'max': 30},
    'RADIO_STT_ENABLED':         {'tab': 'sources', 'type': 'bool',  'default': False},
    'RADIO_STT_ONLY_WHEN_UNENRICHED': {'tab': 'sources', 'type': 'bool', 'default': False},
    'RADIO_STT_PROVIDER':        {'tab': 'sources', 'type': 'enum',  'default': 'wyoming',
                                  'choices': ('wyoming', 'openai_http')},
    'RADIO_STT_WYOMING_HOST':    {'tab': 'sources', 'type': 'str',   'default': 'wyoming-whisper'},
    'RADIO_STT_WYOMING_PORT':    {'tab': 'sources', 'type': 'int',   'default': 10300, 'min': 1, 'max': 65535},
    'RADIO_STT_HTTP_URL':        {'tab': 'sources', 'type': 'str',   'default': 'http://whisper:8000/v1/audio/transcriptions'},
    'RADIO_STT_HTTP_MODEL':      {'tab': 'sources', 'type': 'str',   'default': 'Systran/faster-whisper-base.en'},
    'RADIO_STT_HTTP_KEY':        {'tab': 'sources', 'type': 'str',   'default': '', 'secret': True},
    'RADIO_STT_LANGUAGE':        {'tab': 'sources', 'type': 'str',   'default': 'en'},
    'RADIO_STT_TIMEOUT_SECS':    {'tab': 'sources', 'type': 'float', 'default': 90.0, 'min': 5.0, 'max': 600.0},

    # ── Integrations (MQTT — backwards-compatible additive schema) ────────────
    'MQTT_ENABLED':              {'tab': 'integrations', 'type': 'bool', 'default': False},
    'MQTT_HOST':                 {'tab': 'integrations', 'type': 'str',  'default': 'mosquitto'},
    'MQTT_PORT':                 {'tab': 'integrations', 'type': 'int',  'default': 1883, 'min': 1, 'max': 65535},
    'MQTT_TLS':                  {'tab': 'integrations', 'type': 'bool', 'default': False},
    'MQTT_USER':                 {'tab': 'integrations', 'type': 'str',  'default': ''},
    'MQTT_PASS':                 {'tab': 'integrations', 'type': 'str',  'default': '', 'secret': True},
    'MQTT_TOPIC':                {'tab': 'integrations', 'type': 'str',  'default': 'nws-alerts'},
    'MQTT_TEST_TOPIC_MODE':      {'tab': 'integrations', 'type': 'enum', 'default': 'normal',
                                  'choices': ('normal', 'separate', 'off')},
    'MQTT_FILTER_MODE':          {'tab': 'integrations', 'type': 'enum', 'default': 'all_nontest',
                                  'choices': ('all_nontest', 'all', 'follow_notify',
                                              'min_priority_3', 'min_priority_4',
                                              'min_priority_5', 'custom')},
    'MQTT_EVENT_CODES':          {'tab': 'integrations', 'type': 'str',  'default': ''},
    'MQTT_PUBLISH_RWT':          {'tab': 'integrations', 'type': 'bool', 'default': False},
    'MQTT_PROMOTE_FIRST_RWT_TO_RMT': {'tab': 'integrations', 'type': 'bool', 'default': False},
    'MQTT_PUBLISH_UPDATES':      {'tab': 'integrations', 'type': 'bool', 'default': True},
    'MQTT_PUBLISH_AUDIO_READY':  {'tab': 'integrations', 'type': 'bool', 'default': True},
    'MQTT_PUBLISH_CLEAR':        {'tab': 'integrations', 'type': 'bool', 'default': True},
    'MQTT_PUBLISH_STATUS':       {'tab': 'integrations', 'type': 'bool', 'default': True},
    'UPTIME_PUSH_URL':           {'tab': 'integrations', 'type': 'str',  'default': '', 'restart': 'container'},

    # ── Auth & OIDC SSO ───────────────────────────────────────────────────────
    'AUTH_REQUIRE_LOGIN':        {'tab': 'auth', 'type': 'bool', 'default': False},
    'AUTH_SESSION_HOURS':        {'tab': 'auth', 'type': 'int',  'default': 168, 'min': 1, 'max': 8760},
    'AUTH_MAX_LOGIN_ATTEMPTS':   {'tab': 'auth', 'type': 'int',  'default': 5, 'min': 3, 'max': 100},
    'AUTH_LOCKOUT_WINDOW_SECS':  {'tab': 'auth', 'type': 'int',  'default': 900, 'min': 60, 'max': 86400},
    'AUTH_COOKIE_SECURE':        {'tab': 'auth', 'type': 'bool', 'default': False},
    'OIDC_ENABLED':              {'tab': 'auth', 'type': 'bool', 'default': False},
    'OIDC_PROVIDER_NAME':        {'tab': 'auth', 'type': 'str',  'default': 'SSO'},
    'OIDC_ISSUER_URL':           {'tab': 'auth', 'type': 'str',  'default': ''},
    'OIDC_CLIENT_ID':            {'tab': 'auth', 'type': 'str',  'default': ''},
    'OIDC_CLIENT_SECRET':        {'tab': 'auth', 'type': 'str',  'default': '', 'secret': True},
    'OIDC_SCOPES':               {'tab': 'auth', 'type': 'str',  'default': 'openid profile email'},
    'OIDC_GROUPS_CLAIM':         {'tab': 'auth', 'type': 'str',  'default': 'groups'},
    'OIDC_ADMIN_GROUP':          {'tab': 'auth', 'type': 'str',  'default': ''},
    'OIDC_ALLOW_VIEWERS':        {'tab': 'auth', 'type': 'bool', 'default': False},
    'OIDC_ALLOW_LOCAL_LOGIN':    {'tab': 'auth', 'type': 'bool', 'default': True},
    'PUBLIC_BASE_URL':           {'tab': 'auth', 'type': 'str',  'default': ''},
}


def _typed_current(key: str, meta: dict[str, Any]) -> Any:
    t = meta['type']
    default = meta['default']
    if t == 'bool':
        return config.env_bool(key, bool(default))
    if t == 'int':
        return config.env_int(key, int(default))
    if t == 'float':
        return config.env_float(key, float(default))
    val = config.env(key, str(default))
    return val


def snapshot() -> dict[str, dict[str, Any]]:
    """Return every managed setting's effective value, source, and secret status."""
    db_all = settings.get_all_settings(mask_secrets=False)
    out: dict[str, dict[str, Any]] = {}
    for key, meta in SCHEMA.items():
        is_secret = bool(meta.get('secret') or key in settings.SECRET_KEYS)
        env_raw = os.environ.get(key)
        if key in db_all:
            source = 'db'
        elif env_raw is not None and env_raw.strip() != '':
            source = 'env'
        else:
            source = 'default'

        raw_val = _typed_current(key, meta)
        has_secret = bool(str(raw_val)) if is_secret else False
        out[key] = {
            'value': '' if is_secret else raw_val,
            'has_secret': has_secret,
            'is_secret': is_secret,
            'source': source,
            'type': meta['type'],
            'tab': meta['tab'],
            'restart': meta.get('restart'),
            'choices': list(meta['choices']) if 'choices' in meta else None,
        }
    return out


def _coerce_value(key: str, raw: Any, meta: dict[str, Any]) -> str:
    t = meta['type']
    if t == 'bool':
        if isinstance(raw, bool):
            b = raw
        else:
            s = str(raw).strip().lower()
            if s not in ('true', 'false', '1', '0', 'yes', 'no', 'on', 'off'):
                raise ValueError(f'{key}: expected boolean value.')
            b = s in ('true', '1', 'yes', 'on')
        return 'true' if b else 'false'

    if t == 'int':
        s = str(raw).strip()
        if s == '':
            return str(meta['default'])
        try:
            v = int(s)
        except ValueError as e:
            raise ValueError(f'{key}: must be a whole number.') from e
        if 'min' in meta and v < meta['min']:
            raise ValueError(f"{key}: must be at least {meta['min']}.")
        if 'max' in meta and v > meta['max']:
            raise ValueError(f"{key}: must be at most {meta['max']}.")
        return str(v)

    if t == 'float':
        s = str(raw).strip()
        if s == '':
            return str(meta['default'])
        try:
            v = float(s)
        except ValueError as e:
            raise ValueError(f'{key}: must be a number.') from e
        if 'min' in meta and v < meta['min']:
            raise ValueError(f"{key}: must be at least {meta['min']}.")
        if 'max' in meta and v > meta['max']:
            raise ValueError(f"{key}: must be at most {meta['max']}.")
        return str(v)

    if t == 'enum':
        s = str(raw).strip().lower()
        if s not in meta['choices']:
            raise ValueError(f"{key}: must be one of {', '.join(meta['choices'])}.")
        return s

    # 'str'
    s = '' if raw is None else str(raw).strip()
    if any(ch in s for ch in ('\r', '\n', '\x00')):
        # Normalize multi-line lists (like space-separated NOTIFY_URLS or codes) into spaces
        s = ' '.join(s.replace('\x00', '').split())
    return s


def validate_and_save(updates: dict[str, Any],
                      clear_secrets: Optional[list[str]] = None) -> list[str]:
    """Validate and persist a batch of settings. Returns list of keys needing restart."""
    if not isinstance(updates, dict):
        raise ValueError('Invalid settings payload.')

    clear_set = set(clear_secrets or [])
    to_write: dict[str, str] = {}
    restart_keys: list[str] = []

    for key, raw_val in updates.items():
        meta = SCHEMA.get(key)
        if not meta:
            raise ValueError(f"Unknown setting '{key}'.")
        is_secret = bool(meta.get('secret') or key in settings.SECRET_KEYS)
        if is_secret:
            s = '' if raw_val is None else str(raw_val).strip()
            if not s and key not in clear_set:
                # Blank secret input = keep existing stored secret untouched
                continue
            to_write[key] = '' if key in clear_set else _coerce_value(key, s, meta)
        else:
            coerced = _coerce_value(key, raw_val, meta)
            to_write[key] = coerced

    for key in clear_set:
        if key in SCHEMA and (SCHEMA[key].get('secret') or key in settings.SECRET_KEYS):
            to_write.setdefault(key, '')

    # Anti-lockout safety checks on combined effective auth configuration
    def _eff(k: str) -> str:
        return to_write[k] if k in to_write else str(config.env(k, str(SCHEMA[k]['default'])))

    eff_oidc_on = _eff('OIDC_ENABLED').lower() in ('true', '1', 'yes', 'on')
    eff_issuer  = _eff('OIDC_ISSUER_URL').strip()
    eff_cid     = _eff('OIDC_CLIENT_ID').strip()
    eff_local   = _eff('OIDC_ALLOW_LOCAL_LOGIN').lower() in ('true', '1', 'yes', 'on')

    if eff_oidc_on and (not eff_issuer or not eff_cid):
        raise ValueError('OIDC_ISSUER_URL and OIDC_CLIENT_ID are required when OIDC SSO is enabled.')
    if not eff_local and not (eff_oidc_on and eff_issuer and eff_cid):
        raise ValueError('Cannot disable local login unless OIDC SSO is enabled and configured.')
    if not eff_local and auth.local_admin_count() > 0 and not eff_oidc_on:
        raise ValueError('Cannot disable local login while OIDC SSO is off.')

    # Only persist keys to SQLite that actually changed from the current
    # effective value (or are already overridden in SQLite), so saving one
    # field in `/admin` never shadows untouched `.env` variables!
    db_existing = set(settings.get_all_settings(mask_secrets=False).keys())
    dirty_to_write: dict[str, str] = {}
    for key, new_val in to_write.items():
        meta = SCHEMA[key]
        is_secret = bool(meta.get('secret') or key in settings.SECRET_KEYS)
        if is_secret or key in clear_set or key in db_existing:
            curr_raw = _typed_current(key, meta)
            curr_str = ('true' if curr_raw else 'false') if meta['type'] == 'bool' else str(curr_raw)
            if is_secret or key in clear_set or str(new_val) != curr_str:
                dirty_to_write[key] = new_val
                if meta.get('restart'):
                    restart_keys.append(key)
        else:
            curr_raw = _typed_current(key, meta)
            curr_str = ('true' if curr_raw else 'false') if meta['type'] == 'bool' else str(curr_raw)
            if str(new_val) != curr_str:
                dirty_to_write[key] = new_val
                if meta.get('restart'):
                    restart_keys.append(key)

    if dirty_to_write:
        settings.set_many(dirty_to_write)
    return restart_keys
