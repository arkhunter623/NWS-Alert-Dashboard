#!/usr/bin/env python3
#
# NWS Alert Dashboard
# Copyright (C) 2026 Rob Wolff <rob@borked.io>
# Licensed under the GNU General Public License v3.0 or later.
#
"""Optional MQTT publishing for Node-RED and Home Assistant integrations.

Topics published (where `{topic}` is `MQTT_TOPIC`, default `nws-alerts`):
  - `{topic}/alert`   — QoS 1 event stream (`kind`: 'new' | 'update' | 'audio_ready')
  - `{topic}/active`  — QoS 1 RETAINED summary + rollups of all unexpired non-test alerts
  - `{topic}/clear`   — QoS 1 end-of-alert lifecycle event (`clear_reason`: 'cancelled' | 'expired')
  - `{topic}/status`  — QoS 1 RETAINED heartbeat & per-source health snapshot
  - `{topic}/test`    — QoS 1 test-alert target when `MQTT_TEST_TOPIC_MODE=separate`

Backwards compatibility guarantee:
  Every legacy field name, JSON type (`is_test` as 0/1 integer, `sources` object,
  `fips`/`ugc` arrays), and topic structure is strictly preserved; all Phase 5
  enrichments are purely additive. See `MQTT.md` for full schema & Node-RED recipes.
"""
import datetime
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import alerts as alertdb
import config
import fips_lookup
import hazards as haz_mod

# Legacy fields preserved verbatim in name and type, plus additive scalar fields
_LEGACY_FIELDS = (
    'id', 'eee', 'event_name', 'alert_time', 'expires_at',
    'priority', 'headline', 'severity', 'first_source',
    'sources', 'fips', 'ugc', 'is_test', 'vtec_key',
)

_last_active_sig = None
_last_status_ts = 0.0
_STATUS_HEARTBEAT_SECS = 60.0


def current_year_month(ts: Optional[float] = None) -> str:
    """Local `YYYY-MM` string using `SITE_TIMEZONE`, `TZ`, or host local timezone."""
    epoch = time.time() if ts is None else float(ts)
    tz_name = (config.env('SITE_TIMEZONE', '').strip()
               or os.environ.get('TZ', '').strip())
    if tz_name:
        try:
            return datetime.datetime.fromtimestamp(epoch, ZoneInfo(tz_name)).strftime('%Y-%m')
        except (ZoneInfoNotFoundError, ValueError):
            pass
    return datetime.datetime.fromtimestamp(epoch).astimezone().strftime('%Y-%m')


def _maybe_claim_rmt_promotion(row: dict):
    """Evaluate and atomically claim monthly RWT → RMT promotion on new alert arrival."""
    if row.get('promoted_rmt') or row.get('is_test'):
        return
    eee = (row.get('eee') or '').strip()
    ym = current_year_month(row.get('alert_time') or time.time())
    if eee == 'RMT':
        alertdb.record_real_rmt_month(ym, alert_id=row.get('id') or '')
        return
    if eee == 'RWT' and config.env_bool('MQTT_PROMOTE_FIRST_RWT_TO_RMT', False) and row.get('id'):
        if alertdb.claim_monthly_rmt_promotion(row['id'], ym):
            row['promoted_rmt'] = 1
            print(f"mqtt: promoted first RWT of {ym} ({row['id']}) → RMT over MQTT",
                  flush=True)


def _public_url(rel_path: Optional[str]) -> Optional[str]:
    if not rel_path:
        return None
    base = config.env('PUBLIC_BASE_URL', '').strip().rstrip('/')
    return f'{base}{rel_path}' if base else rel_path


def _resolve_hazards(row: dict) -> dict[str, Any]:
    raw = row.get('hazards')
    if isinstance(raw, dict):
        return haz_mod.normalize_hazards(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            return haz_mod.normalize_hazards(json.loads(raw))
        except ValueError:
            pass
    # Fallback extraction for legacy rows without a stored `hazards` JSON column
    if row.get('raw_product'):
        parsed = haz_mod.parse_nwws_hazards(row['raw_product'])
        if parsed:
            return haz_mod.normalize_hazards(parsed)
    if row.get('transcript'):
        parsed = haz_mod.parse_voice_hazards(row['transcript'], eee=row.get('eee'))
        if parsed:
            return haz_mod.normalize_hazards(parsed)
    text = ' '.join(filter(None, (row.get('headline'), row.get('description'), row.get('instruction'))))
    if text:
        parsed = haz_mod.parse_cap_hazards({}, headline=row.get('headline'),
                                           description=row.get('description'),
                                           instruction=row.get('instruction'))
        if parsed:
            return haz_mod.normalize_hazards(parsed)
    return haz_mod.empty_hazards()


def _resolve_motion(row: dict) -> Optional[dict[str, Any]]:
    raw = row.get('storm_motion')
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            val = json.loads(raw)
            if isinstance(val, dict):
                return val
        except ValueError:
            pass
    if row.get('raw_product'):
        return haz_mod.parse_nwws_motion(row['raw_product'])
    if row.get('transcript'):
        return haz_mod.parse_voice_motion(row['transcript'])
    return None


def _row_payload(row: dict, kind: str,
                 home: Optional[tuple[float, float]] = None) -> dict[str, Any]:
    is_promoted = bool(row.get('promoted_rmt'))
    orig_eee = row.get('eee')

    # 1. Legacy fields (100% preserved; RWT→RMT promotion imposes RMT when active)
    out: dict[str, Any] = {k: row.get(k) for k in _LEGACY_FIELDS}
    for k in ('sources', 'fips', 'ugc'):
        if isinstance(out.get(k), str):
            try:
                out[k] = json.loads(out[k])
            except ValueError:
                pass
    if is_promoted:
        out['eee'] = 'RMT'
        out['event_name'] = 'Required Monthly Test'
    out['original_eee'] = orig_eee
    out['promoted_to_rmt'] = is_promoted
    out['is_test'] = int(bool(row.get('is_test')))
    out['kind'] = kind
    out['has_geometry'] = bool(row.get('geometry'))
    out['areas'] = (fips_lookup.format_grouped_cached(row['fips'])
                    if row.get('fips') else '')

    # 2. Additive lifecycle, text, TTS, and media fields
    haz = _resolve_hazards(row)
    mot = _resolve_motion(row)
    prox = haz_mod.home_proximity(row.get('geometry'), home=home)

    map_file = row.get('map_file')
    audio_file = row.get('audio_file')
    map_path = f'/maps/{map_file}' if map_file else None
    audio_path = f'/audio/{audio_file}' if audio_file else None

    out['vtec_action'] = row.get('vtec_action')
    out['is_escalation'] = bool(
        row.get('is_escalation') or haz.get('pds') or haz.get('emergency')
    )
    out['onset'] = row.get('onset')
    out['updated_at'] = row.get('updated_at')
    out['update_count'] = int(row.get('update_count') or 0)
    out['description'] = row.get('description')
    out['instruction'] = row.get('instruction')
    out['transcript'] = row.get('transcript')

    # 3. Home point-in-polygon & distance
    out['in_polygon'] = prox['in_polygon']
    out['distance_km'] = prox['distance_km']
    out['distance_mi'] = prox['distance_mi']

    # 4. NWS IBW hazard tags & storm motion vector
    out['hazards'] = haz
    out['storm_motion'] = mot

    # 5. Ready-to-use media paths & URLs
    out['map_file'] = map_file
    out['map_path'] = map_path
    out['map_url'] = _public_url(map_path)
    out['audio_file'] = audio_file
    out['audio_path'] = audio_path
    out['audio_url'] = _public_url(audio_path)
    return out


def _build_active_summary(rows: list[dict], now: float,
                          home: Optional[tuple[float, float]] = None) -> dict[str, Any]:
    """Build retained `{topic}/active` payload with backwards-compatible `count`,
    `alerts`, `updated` plus top-level rollups for single-node Node-RED checks."""
    if home is None:
        home = haz_mod.get_home_coords()
    alerts = [_row_payload(r, 'active', home=home) for r in rows]

    # Sort copy by (priority DESC, alert_time DESC) to identify top active threat
    ranked = sorted(alerts, key=lambda a: (int(a.get('priority') or 0), float(a.get('alert_time') or 0)),
                    reverse=True)
    top = ranked[0] if ranked else None

    active_eees: list[str] = []
    for a in ranked:
        c = a.get('eee')
        if c and c not in active_eees:
            active_eees.append(c)

    dists = [a['distance_mi'] for a in alerts if a.get('distance_mi') is not None]
    winds = [a['hazards']['max_wind_mph'] for a in alerts
             if a.get('hazards', {}).get('max_wind_mph') is not None]
    hails = [a['hazards']['max_hail_in'] for a in alerts
             if a.get('hazards', {}).get('max_hail_in') is not None]

    return {
        # Legacy top-level keys (100% preserved)
        'count': len(alerts),
        'alerts': alerts,
        'updated': now,
        # Additive top-level rollups
        'all_clear': len(alerts) == 0,
        'max_priority': int(top['priority']) if top else 0,
        'top_eee': top.get('eee') if top else None,
        'top_event_name': top.get('event_name') if top else None,
        'active_eees': active_eees,
        'any_in_polygon': any(a.get('in_polygon') is True for a in alerts),
        'nearest_distance_mi': min(dists) if dists else None,
        'max_wind_mph': max(winds) if winds else None,
        'max_hail_in': max(hails) if hails else None,
        'any_observed_tornado': any(
            a.get('hazards', {}).get('tornado_detection') == 'OBSERVED' for a in alerts
        ),
        'any_emergency_or_pds': any(
            bool(a.get('is_escalation')
                 or a.get('hazards', {}).get('pds')
                 or a.get('hazards', {}).get('emergency'))
            for a in alerts
        ),
    }


def _build_status_payload(now: float, active_count: int) -> dict[str, Any]:
    radio_en = config.env_bool('RADIO_ENABLED', True)
    radio_ok = False
    if radio_en:
        try:
            radio_ok = (now - os.path.getmtime('/tmp/radio_alive')) < 30
        except OSError:
            radio_ok = False
    try:
        freq = Path('/tmp/current_freq').read_text().strip()
    except OSError:
        freq = None

    src = config.get_source_status()
    nwws = src.get('nwws', {})
    api = src.get('api', {})
    api_last = api.get('last_success_ts')
    return {
        'status': 'online',
        'updated': now,
        'active_count': active_count,
        'sources': {
            'radio': {'enabled': radio_en, 'online': radio_ok, 'frequency_mhz': freq},
            'nwws': {
                'enabled': config.env_bool('NWWS_ENABLED', False),
                'online': bool(nwws.get('connected')),
                'last_product_ts': nwws.get('last_product_ts'),
            },
            'api': {
                'enabled': config.env_bool('API_ENABLED', True),
                'online': bool(api_last and (now - api_last) < 600),
                'last_success_ts': api_last,
            },
        },
    }


def _client(topic_base: str):
    import paho.mqtt.client as mqtt
    try:
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)  # paho 2.x
    except (AttributeError, TypeError):
        client = mqtt.Client()                                  # paho 1.x
    if config.env_bool('MQTT_TLS', False):
        client.tls_set()
    user = config.env('MQTT_USER')
    if user:
        client.username_pw_set(user, config.env('MQTT_PASS'))
    client.will_set(
        f'{topic_base}/status',
        json.dumps({'status': 'offline', 'updated': time.time()}),
        qos=1,
        retain=True,
    )
    client.connect(config.env('MQTT_HOST', 'mosquitto'),
                   config.env_int('MQTT_PORT', 1883), keepalive=15)
    return client


def should_publish_row(row: dict) -> bool:
    """Evaluate whether `row` passes the configured MQTT event filter.

    Modes (`MQTT_FILTER_MODE`, default `all_nontest`):
      - `all_nontest`    : every real alert; excludes routine RWT/RMT/NPT broadcast tests
      - `all`            : every alert including routine broadcast tests
      - `follow_notify`  : mirror `NOTIFY_EVENT_CODES` (same gate as Apprise/ntfy/Web Push)
      - `min_priority_3` : priority >= 3 (Moderate+)
      - `min_priority_4` : priority >= 4 (High+)
      - `min_priority_5` : priority >= 5 (Critical only)
      - `custom`         : explicit allowlist in `MQTT_EVENT_CODES`

    Dashboard test alerts (`is_test=1`) are controlled separately by
    `MQTT_TEST_TOPIC_MODE` (`normal` | `separate` | `off`) so testing from the UI
    still works regardless of which real-event filter is chosen.
    """
    if row.get('is_test'):
        return config.env('MQTT_TEST_TOPIC_MODE', 'normal').strip().lower() != 'off'

    eee = (row.get('eee') or '').strip()
    prio = int(row.get('priority') or 0)
    mode = config.env('MQTT_FILTER_MODE', 'all_nontest').strip().lower()

    # Dedicated weekly/monthly homelab test override: allows real RWT/RMT broadcasts
    # onto MQTT even when weather filter mode excludes routine tests or low priorities.
    if eee in ('RWT', 'RMT') and (
        config.env_bool('MQTT_PUBLISH_RWT', False)
        or config.env_bool('MQTT_PROMOTE_FIRST_RWT_TO_RMT', False)
    ):
        return True

    if mode == 'all':
        return True
    if mode == 'follow_notify':
        allowed = config.notify_event_codes()
        return (not allowed) or (eee in allowed)
    if mode == 'min_priority_3':
        return prio >= 3 and not config.is_test_eee(eee)
    if mode == 'min_priority_4':
        return prio >= 4 and not config.is_test_eee(eee)
    if mode == 'min_priority_5':
        return prio >= 5 and not config.is_test_eee(eee)
    if mode == 'custom':
        custom_codes = set(config.env_list('MQTT_EVENT_CODES'))
        return bool(eee) and (eee in custom_codes)

    # Default: 'all_nontest'
    return not config.is_test_eee(eee)


def _active_rows(now: float) -> list[dict]:
    """Unexpired alert rows matching the MQTT filter for `/active` (excludes test
    alerts unless `mqtt_include_active` was explicitly opted into for testing)."""
    return [r for r in alertdb.get_alerts(100)
            if r.get('expires_at') and r['expires_at'] > now
            and (not r.get('is_test') or r.get('mqtt_include_active'))
            and should_publish_row(r)]


def _active_sig(rows: list[dict]) -> tuple:
    """Change-detection signature for an active set."""
    return tuple(sorted(
        (r['id'], round(r['expires_at']), int(r.get('update_count') or 0),
         int(r.get('is_escalation') or 0),
         bool(r.get('audio_file')), bool(r.get('transcript')))
        for r in rows
    ))


def _target_alert_topic(topic_base: str, row: dict) -> Optional[str]:
    """Resolve destination topic for `/alert` vs `/test` (or None if tests off)."""
    if not row.get('is_test'):
        return f'{topic_base}/alert'
    mode = config.env('MQTT_TEST_TOPIC_MODE', 'normal').strip().lower()
    if mode == 'off':
        return None
    if mode == 'separate':
        return f'{topic_base}/test'
    return f'{topic_base}/alert'


def _clear_payload(row: dict, reason: str, now: float,
                   remaining_active: list[dict],
                   home: Optional[tuple[float, float]] = None) -> dict[str, Any]:
    payload = _row_payload(row, 'clear', home=home)
    payload['clear_reason'] = reason      # 'cancelled' | 'expired'
    payload['cleared_at'] = now
    payload['remaining_active_count'] = len(remaining_active)
    payload['all_clear'] = len(remaining_active) == 0
    return payload


def publish_clear(row: dict, reason: str = 'cancelled'):
    """Emit a deterministic `{topic}/clear` event once for a cancelled/expired alert."""
    global _last_active_sig, _last_status_ts
    if not config.env_bool('MQTT_ENABLED', False):
        return
    if not config.env_bool('MQTT_PUBLISH_CLEAR', True):
        return
    if not should_publish_row(row):
        return
    if not row.get('is_test') and not alertdb.claim_mqtt_clear(row['id']):
        return

    topic = config.env('MQTT_TOPIC', 'nws-alerts').rstrip('/')
    now = time.time()
    home = haz_mod.get_home_coords()
    rows = _active_rows(now)
    summary = _build_active_summary(rows, now, home=home)
    clear_msg = _clear_payload(row, reason=reason, now=now,
                               remaining_active=rows, home=home)
    pub_status = config.env_bool('MQTT_PUBLISH_STATUS', True)

    client = _client(topic)
    try:
        client.loop_start()
        client.publish(f'{topic}/clear', json.dumps(clear_msg), qos=1).wait_for_publish(10)
        client.publish(f'{topic}/active', json.dumps(summary),
                       qos=1, retain=True).wait_for_publish(10)
        if pub_status:
            client.publish(f'{topic}/status',
                           json.dumps(_build_status_payload(now, len(rows))),
                           qos=1, retain=True).wait_for_publish(10)
            _last_status_ts = now
        _last_active_sig = _active_sig(rows)
        print(f"mqtt: published clear ({reason}) for {row.get('id')} "
              f'({len(rows)} remaining active)', flush=True)
    finally:
        client.loop_stop()
        client.disconnect()


def publish_active(force: bool = False):
    """Refresh retained `{topic}/active` & `{topic}/status`, and emit `{topic}/clear`
    for any MQTT-published alerts that naturally aged past `expires_at`."""
    global _last_active_sig, _last_status_ts
    if not config.env_bool('MQTT_ENABLED', False):
        return

    now = time.time()
    rows = _active_rows(now)
    sig = _active_sig(rows)
    pub_clear = config.env_bool('MQTT_PUBLISH_CLEAR', True)
    pub_status = config.env_bool('MQTT_PUBLISH_STATUS', True)

    raw_expired = alertdb.find_newly_expired_for_mqtt(now) if pub_clear else []
    expired_unclaimed = [r for r in raw_expired if should_publish_row(r)]
    # Mark any filtered-out expired rows cleared so we don't re-scan them each cycle
    for skipped in raw_expired:
        if not should_publish_row(skipped):
            alertdb.claim_mqtt_clear(skipped['id'])

    status_due = pub_status and ((now - _last_status_ts) >= _STATUS_HEARTBEAT_SECS)

    if not force and not expired_unclaimed and sig == _last_active_sig and not status_due:
        return

    topic = config.env('MQTT_TOPIC', 'nws-alerts').rstrip('/')
    home = haz_mod.get_home_coords()
    summary = _build_active_summary(rows, now, home=home)

    to_clear = [r for r in expired_unclaimed if alertdb.claim_mqtt_clear(r['id'])]

    client = _client(topic)
    try:
        client.loop_start()
        for exp_row in to_clear:
            clear_msg = _clear_payload(exp_row, reason='expired', now=now,
                                       remaining_active=rows, home=home)
            client.publish(f'{topic}/clear', json.dumps(clear_msg),
                           qos=1).wait_for_publish(10)
            print(f"mqtt: published clear (expired) for {exp_row.get('id')}", flush=True)

        if force or to_clear or sig != _last_active_sig:
            client.publish(f'{topic}/active', json.dumps(summary),
                           qos=1, retain=True).wait_for_publish(10)
            _last_active_sig = sig
            print(f'mqtt: refreshed active summary ({len(rows)} active)', flush=True)

        if pub_status and (force or to_clear or status_due):
            client.publish(f'{topic}/status',
                           json.dumps(_build_status_payload(now, len(rows))),
                           qos=1, retain=True).wait_for_publish(10)
            _last_status_ts = now
    finally:
        client.loop_stop()
        client.disconnect()


def publish(row: dict, kind: str):
    """Publish one alert event (`new` | `update` | `audio_ready`) + refresh `/active` & `/status`."""
    global _last_active_sig, _last_status_ts
    if not config.env_bool('MQTT_ENABLED', False):
        return
    if not should_publish_row(row):
        return
    if kind == 'audio_ready' and not config.env_bool('MQTT_PUBLISH_AUDIO_READY', True):
        return
    if kind == 'update' and not config.env_bool('MQTT_PUBLISH_UPDATES', True):
        # Even when non-critical updates are suppressed on /alert, still allow
        # life-safety escalations through and refresh retained /active.
        if not row.get('is_escalation'):
            publish_active()
            return

    topic = config.env('MQTT_TOPIC', 'nws-alerts').rstrip('/')
    dest_topic = _target_alert_topic(topic, row)
    if dest_topic is None:
        return

    if kind == 'new':
        _maybe_claim_rmt_promotion(row)
        if not row.get('is_test') and row.get('id'):
            try:
                alertdb.mark_mqtt_notified(row['id'])
            except Exception:
                pass

    now = time.time()
    home = haz_mod.get_home_coords()
    rows = _active_rows(now)
    summary = _build_active_summary(rows, now, home=home)
    pub_status = config.env_bool('MQTT_PUBLISH_STATUS', True)

    client = _client(topic)
    try:
        client.loop_start()
        client.publish(dest_topic,
                       json.dumps(_row_payload(row, kind, home=home)),
                       qos=1).wait_for_publish(10)
        client.publish(f'{topic}/active',
                       json.dumps(summary),
                       qos=1, retain=True).wait_for_publish(10)
        if pub_status:
            client.publish(f'{topic}/status',
                           json.dumps(_build_status_payload(now, len(rows))),
                           qos=1, retain=True).wait_for_publish(10)
            _last_status_ts = now
        _last_active_sig = _active_sig(rows)
        print(f"mqtt: published {kind} → {dest_topic} for {row.get('id')} "
              f'({len(rows)} active)', flush=True)
    finally:
        client.loop_stop()
        client.disconnect()
