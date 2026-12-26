#!/usr/bin/env python3
#
# NWS Alert Dashboard
# Copyright (C) 2026 Rob Wolff <rob@borked.io>
# Licensed under the GNU General Public License v3.0 or later.
#
"""In-depth synthetic NWS alert & smart-home MQTT simulator.

Builds realistic, unmistakably `[TEST]`-labeled warnings with configurable:
  - Polygon proximity around home `LOCATION` (`inside` | `near` | `far` | `none`)
  - Spotter / Law Enforcement / Emergency Management source attribution
  - Full NWS Impact-Based Warning (IBW) hazard tags + PDS / Emergency flags
  - 16-point storm motion vectors (`TIME...MOT...LOC`)
  - Full lifecycle actions (`NEW` issuance, `CON` in-place escalation/update,
    and `CAN` early cancellation triggering `{MQTT_TOPIC}/clear`)
"""
import datetime
import json
import math
import os
import sys
import time
from pathlib import Path
from typing import Any, Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import alerts as alertdb
import config as cfg
import hazards as haz_mod
from ingest import IncomingAlert, ingest

COMPASS_DEG = {
    'N': 0, 'NNE': 22, 'NE': 45, 'ENE': 68,
    'E': 90, 'ESE': 112, 'SE': 135, 'SSE': 158,
    'S': 180, 'SSW': 202, 'SW': 225, 'WSW': 248,
    'W': 270, 'WNW': 292, 'NW': 315, 'NNW': 338,
}

HAIL_NAME_BY_IN = {
    0.25: 'pea', 0.50: 'marble', 0.75: 'penny', 0.88: 'nickel',
    1.00: 'quarter', 1.25: 'half dollar', 1.50: 'ping pong ball',
    1.75: 'golf ball', 2.00: 'hen egg', 2.50: 'tennis ball',
    2.75: 'baseball', 3.00: 'teacup', 4.00: 'softball',
}

SPOTTER_SOURCES = {
    'radar':        'Doppler radar indicated',
    'spotters':     'Trained weather spotters confirmed',
    'leo':          'Law enforcement confirmed',
    'leo_spotters': 'Law enforcement and trained weather spotters confirmed',
    'em':           'County emergency management reported',
    'em_leo':       'Law enforcement and county emergency management confirmed',
    'broadcast':    'Broadcast media and storm chasers confirmed',
    'public':       'Public reports indicated',
    'gauges':       'Automated rain gauges and Doppler radar indicated',
}


def resolve_home_coords() -> list[float]:
    """Best-effort `[lat, lon]` matching `hazards.get_home_coords()` first."""
    hc = haz_mod.get_home_coords()
    if hc:
        return [hc[0], hc[1]]
    zdir = Path(cfg.env('MAP_CACHE_DIR', '/alerts/mapdata')) / 'zones'
    if zdir.is_dir():
        for p in sorted(zdir.glob('*.geojson'))[:3]:
            try:
                geom = json.loads(p.read_text()).get('geometry') or {}
                ring = geom.get('coordinates', [[]])[0]
                if geom.get('type') == 'MultiPolygon' and ring:
                    ring = ring[0]
                pts = [pt for pt in ring if isinstance(pt, (list, tuple)) and len(pt) >= 2]
                if pts:
                    lon = sum(pt[0] for pt in pts) / len(pts)
                    lat = sum(pt[1] for pt in pts) / len(pts)
                    return [lat, lon]
            except Exception:
                pass
    return [42.48, -83.15]


def _offset_latlon(lat: float, lon: float, east_mi: float, north_mi: float) -> tuple[float, float]:
    mi_per_deg_lat = 111.132 * 0.621371
    mi_per_deg_lon = max(12.0, 111.320 * math.cos(math.radians(lat)) * 0.621371)
    return (round(lat + north_mi / mi_per_deg_lat, 5),
            round(lon + east_mi / mi_per_deg_lon, 5))


def synthetic_polygon(mode: str = 'inside', toward_deg: float = 68.0,
                      home: Optional[list[float]] = None) -> Optional[dict]:
    """Build a closed GeoJSON flared NWS storm-warning polygon oriented along
    `toward_deg` with deterministic proximity to home `LOCATION`:
      - 'inside' : encloses home (`in_polygon=True`, `distance_mi=0.0`)
      - 'near'   : passes ~3.5 miles off home (`in_polygon=False`, `distance_mi≈3.5`)
      - 'far'    : ~15.4 miles away in county (`in_polygon=False`, `distance_mi≈15.4`)
      - 'none'   : returns None (`has_geometry=False`, `in_polygon=None`)
    """
    if mode == 'none':
        return None
    lat, lon = home if home else resolve_home_coords()
    rad = math.radians(toward_deg)
    ux, uy = math.sin(rad), math.cos(rad)
    px, py = uy, -ux

    cross_shift = 0.0
    if mode == 'near':
        cross_shift = 7.6
    elif mode == 'far':
        cross_shift = 19.5

    local_verts = [
        (-4.0, -3.2 + cross_shift),
        (-4.0,  3.2 + cross_shift),
        ( 8.5,  5.8 + cross_shift),
        ( 8.5, -5.8 + cross_shift),
    ]
    ring = []
    for along, cross in local_verts:
        east_mi = along * ux + cross * px
        north_mi = along * uy + cross * py
        vlat, vlon = _offset_latlon(lat, lon, east_mi, north_mi)
        ring.append([vlon, vlat])
    ring.append(list(ring[0]))
    return {'type': 'Polygon', 'coordinates': [ring]}


def _synthetic_storm_cell(mode: str, toward_deg: float,
                          home: Optional[list[float]] = None) -> tuple[float, float]:
    lat, lon = home if home else resolve_home_coords()
    rad = math.radians(toward_deg)
    ux, uy = math.sin(rad), math.cos(rad)
    px, py = uy, -ux
    cross_shift = 7.6 if mode == 'near' else (19.5 if mode == 'far' else 0.0)
    along = -2.2
    return _offset_latlon(lat, lon, along * ux + cross_shift * px, along * uy + cross_shift * py)


def sanitize_test_hazards(raw_haz: Any, eee: str) -> Optional[dict]:
    if not isinstance(raw_haz, dict):
        if eee == 'TOR':
            return {'tornado_detection': 'RADAR INDICATED', 'max_hail_in': 1.25}
        if eee == 'SVR':
            return {'tornado_detection': 'POSSIBLE', 'max_wind_mph': 65, 'max_hail_in': 1.0}
        if eee == 'FFW':
            return {'flash_flood_detection': 'RADAR INDICATED'}
        if eee == 'EWW':
            return {'max_wind_mph': 115}
        if eee == 'SQW':
            return {'snow_squall_impact': 'SIGNIFICANT', 'max_wind_mph': 50}
        return None

    allowed_enums = {
        'tornado_detection':          {'POSSIBLE', 'RADAR INDICATED', 'OBSERVED'},
        'tornado_damage_threat':      {'CONSIDERABLE', 'CATASTROPHIC'},
        'thunderstorm_damage_threat': {'CONSIDERABLE', 'DESTRUCTIVE'},
        'flash_flood_detection':      {'RADAR INDICATED', 'RADAR AND GAUGE INDICATED', 'OBSERVED'},
        'flash_flood_damage_threat':  {'CONSIDERABLE', 'CATASTROPHIC'},
        'snow_squall_impact':         {'GENERAL', 'SIGNIFICANT'},
        'waterspout_detection':       {'POSSIBLE', 'RADAR INDICATED', 'OBSERVED'},
    }
    out = haz_mod.empty_hazards()
    for k, valid in allowed_enums.items():
        v = str(raw_haz.get(k) or '').strip().upper()
        if v in valid:
            out[k] = v

    raw_wind = raw_haz.get('max_wind_mph')
    if raw_wind not in (None, '', 0, '0'):
        try:
            out['max_wind_mph'] = max(10, min(250, int(float(raw_wind))))
        except (TypeError, ValueError):
            pass

    raw_hail = raw_haz.get('max_hail_in')
    if raw_hail not in (None, '', 0, '0', 0.0):
        try:
            out['max_hail_in'] = round(max(0.25, min(6.0, float(raw_hail))), 2)
        except (TypeError, ValueError):
            pass

    out['pds'] = bool(raw_haz.get('pds'))
    out['emergency'] = bool(raw_haz.get('emergency'))
    return out


def sanitize_test_motion(raw_mot: Any, eee: str, polygon_mode: str,
                         home: Optional[list[float]] = None) -> tuple[Optional[dict], float]:
    if not isinstance(raw_mot, dict):
        if eee == 'TOR':
            t_comp, spd_mph = 'ENE', 35
        elif eee in ('SVR', 'EWW'):
            t_comp, spd_mph = 'E', 45
        elif eee in ('SQW', 'SMW'):
            t_comp, spd_mph = 'SE', 40
        else:
            return None, 68.0
    else:
        t_comp = str(raw_mot.get('toward_compass') or '').strip().upper()
        if not t_comp or t_comp == 'NONE':
            return None, 68.0
        if t_comp not in COMPASS_DEG:
            t_comp = 'ENE'
        try:
            spd_mph = max(5, min(120, int(float(raw_mot.get('speed_mph', 35)))))
        except (TypeError, ValueError):
            spd_mph = 35

    toward_deg = COMPASS_DEG[t_comp]
    from_deg = (toward_deg + 180) % 360
    speed_kt = max(1, round(spd_mph / 1.15078))
    slat, slon = _synthetic_storm_cell(polygon_mode, toward_deg, home=home)
    return {
        'from_deg': from_deg,
        'toward_deg': toward_deg,
        'toward_compass': t_comp,
        'speed_kt': speed_kt,
        'speed_mph': spd_mph,
        'lat': slat,
        'lon': slon,
        'track': [[slat, slon]],
    }, float(toward_deg)


def build_test_bulletin(eee: str, event_name: str, action: str, duration_mins: int,
                        dry_run: bool, polygon_mode: str, spotter_key: str,
                        hazards: Optional[dict], motion: Optional[dict],
                        now: float) -> tuple[str, str, str]:
    h = haz_mod.normalize_hazards(hazards)
    src_phrase = SPOTTER_SOURCES.get(spotter_key, SPOTTER_SOURCES['radar'])

    if action in ('CAN', 'EXP'):
        headline = f'[TEST] {event_name} CANCELLED — synthetic all-clear test.'
        desc = (
            '*** THIS IS A SYNTHETIC TEST CANCELLATION — NO REAL WEATHER EMERGENCY EXISTS ***\n\n'
            f'The synthetic test {event_name} ({eee}) has been cancelled early from the dashboard '
            'to test end-of-alert lifecycle and MQTT /clear automations.'
        )
        instr = 'TEST ALL-CLEAR — Normal automated systems and lighting may be restored.'
        return headline, desc, instr

    prefix_tags = ['[TEST]']
    if h['emergency']:
        prefix_tags.append('EMERGENCY')
    elif h['pds']:
        prefix_tags.append('PDS')
    elif h['tornado_detection'] == 'OBSERVED':
        prefix_tags.append('CONFIRMED')
    if action in ('CON', 'EXT', 'EXA', 'EXB'):
        prefix_tags.append('UPDATE')

    src_short = {
        'leo': 'Law Enforcement',
        'spotters': 'Storm Spotters',
        'leo_spotters': 'LEO & Storm Spotters',
        'em': 'Emergency Mgmt',
        'em_leo': 'LEO & Emergency Mgmt',
        'broadcast': 'Broadcast Media',
        'public': 'Public Report',
        'gauges': 'Rain Gauges & Radar',
        'radar': 'Doppler Radar',
    }.get(spotter_key, 'Doppler Radar')

    if eee == 'DMO':
        default_headline = '[TEST] This is a test of the alert pipeline — notifications, map rendering, and integrations.'
    else:
        mot_bit = f" · Moving {motion['toward_compass']} at {motion['speed_mph']} mph" if motion else ''
        default_headline = f"{' '.join(prefix_tags)} {event_name} ({src_short}){mot_bit}"

    lines = ['*** THIS IS A SYNTHETIC TEST ALERT — NO REAL WEATHER EMERGENCY EXISTS ***', '']
    if h['emergency']:
        if eee == 'FFW':
            lines += ['...FLASH FLOOD EMERGENCY FOR SIMULATED TEST AREA...',
                      'THIS IS A PARTICULARLY DANGEROUS SITUATION. SEEK HIGHER GROUND NOW!', '']
        else:
            lines += ['...TORNADO EMERGENCY FOR SIMULATED TEST AREA...',
                      'THIS IS A PARTICULARLY DANGEROUS SITUATION. TAKE COVER NOW!', '']
    elif h['pds']:
        lines += ['...THIS IS A PARTICULARLY DANGEROUS SITUATION...', '']

    mot_sentence = (
        f", moving {motion['toward_compass']} at {motion['speed_mph']} mph"
        if motion else ', nearly stationary'
    )
    if eee == 'TOR':
        if h['tornado_detection'] == 'OBSERVED':
            what_who = 'a confirmed large and extremely dangerous tornado' if (h['pds'] or h['emergency']) else 'a confirmed tornado'
        else:
            what_who = 'a severe thunderstorm capable of producing a tornado'
        lines.append(f'* WHAT/WHERE...{src_phrase} {what_who} near the simulated test area{mot_sentence}.')
    elif eee == 'SVR':
        lines.append(f'* WHAT/WHERE...{src_phrase} a severe thunderstorm{mot_sentence}.')
    elif eee == 'FFW':
        lines.append(f'* WHAT/WHERE...{src_phrase} flash flooding across the simulated test area.')
    else:
        lines.append(f'* WHAT/WHERE...{src_phrase} {event_name.lower()} conditions{mot_sentence}.')

    haz_parts = []
    if h['tornado_detection'] == 'OBSERVED':
        haz_parts.append('Damaging tornado on the ground')
    elif h['tornado_detection'] == 'RADAR INDICATED':
        haz_parts.append('Tornado')
    elif h['tornado_detection'] == 'POSSIBLE':
        haz_parts.append('Tornado possible')
    if h['max_wind_mph']:
        haz_parts.append(f"{h['max_wind_mph']} mph wind gusts")
    if h['max_hail_in']:
        hname = HAIL_NAME_BY_IN.get(round(float(h['max_hail_in']), 2))
        haz_parts.append(f"{h['max_hail_in']} inch" + (f' ({hname} size)' if hname else '') + ' hail')
    if h['flash_flood_detection']:
        haz_parts.append(f"Life-threatening flash flooding ({h['flash_flood_detection'].lower()})"
                         if h['emergency'] else 'Flash flooding')
    if h['snow_squall_impact']:
        haz_parts.append(f"Whiteout snow squall ({h['snow_squall_impact'].lower()} impact)")
    if haz_parts:
        lines.append(f"* HAZARD...{' and '.join(haz_parts)}.")
    lines.append(f'* SOURCE...{src_phrase}.')

    prox_desc = {
        'inside': 'Direct hit polygon (encloses configured home LOCATION — in_polygon: true).',
        'near':   'Near-miss polygon (~3.5 miles from configured home LOCATION — in_polygon: false).',
        'far':    'Distant county polygon (~15 miles from configured home LOCATION — in_polygon: false).',
        'none':   'County/zone-wide alert without storm polygon (simulates radio-only / non-polygon product — in_polygon: null).',
    }.get(polygon_mode, '')
    if prox_desc:
        lines.append(f'* SIMULATION GEOMETRY...{prox_desc}')

    exp_note = (
        'Marked expired immediately for history testing.'
        if duration_mins == 0
        else f"Expires in {duration_mins} minute{'s' if duration_mins != 1 else ''}."
    )
    if dry_run:
        exp_note += ' (Dashboard-only dry run — external notifications & MQTT skipped.)'
    lines.append(f'* TEST LIFECYCLE...Action={action}. {exp_note} Auto-purged after 24 hours.')

    tag_lines = []
    if motion and motion.get('lat') is not None and motion.get('lon') is not None:
        utc_hhmm = datetime.datetime.fromtimestamp(now, datetime.timezone.utc).strftime('%H%MZ')
        lat_code = int(round(abs(motion['lat']) * 100))
        lon_code = int(round(abs(motion['lon']) * 100))
        tag_lines.append(
            f"TIME...MOT...LOC {utc_hhmm} {motion['from_deg']:03d}DEG "
            f"{motion['speed_kt']}KT {lat_code:04d} {lon_code:04d}"
        )
    if h['tornado_detection']:
        tag_lines.append(f"TORNADO...{h['tornado_detection']}")
    if h['tornado_damage_threat']:
        tag_lines.append(f"TORNADO DAMAGE THREAT...{h['tornado_damage_threat']}")
    if h['thunderstorm_damage_threat']:
        tag_lines.append(f"THUNDERSTORM DAMAGE THREAT...{h['thunderstorm_damage_threat']}")
    if h['flash_flood_detection']:
        tag_lines.append(f"FLASH FLOOD...{h['flash_flood_detection']}")
    if h['flash_flood_damage_threat']:
        tag_lines.append(f"FLASH FLOOD DAMAGE THREAT...{h['flash_flood_damage_threat']}")
    if h['snow_squall_impact']:
        tag_lines.append(f"SNOW SQUALL IMPACT...{h['snow_squall_impact']}")
    if h['waterspout_detection']:
        tag_lines.append(f"WATERSPOUT...{h['waterspout_detection']}")
    if h['max_hail_in'] is not None:
        tag_lines.append(f"MAX HAIL SIZE...{h['max_hail_in']:.2f} IN")
    if h['max_wind_mph'] is not None:
        tag_lines.append(f"MAX WIND GUST...{h['max_wind_mph']} MPH")

    if tag_lines:
        lines += ['', '&&', *tag_lines, '$$']
    lines += ['', '*** END OF SYNTHETIC TEST ALERT ***']

    if h['emergency'] and eee == 'TOR':
        instr = ('TEST ONLY (TORNADO EMERGENCY SIMULATION) — In a real Tornado Emergency, '
                 'a confirmed violent tornado is on the ground. Move underground or to an '
                 'interior survival shelter immediately!')
    elif h['pds'] or h['tornado_detection'] == 'OBSERVED':
        instr = ('TEST ONLY (CONFIRMED TORNADO SIMULATION) — In a real warning, a tornado is '
                 'on the ground. TAKE COVER NOW in a basement or interior room on the lowest floor!')
    elif eee == 'TOR':
        instr = ('TEST ONLY — For a real Tornado Warning, move to a basement or interior room '
                 'on the lowest floor of a sturdy building.')
    elif eee == 'FFW':
        instr = ("TEST ONLY — Move to higher ground immediately. Turn around, don't drown when "
                 'encountering flooded roads.')
    elif eee == 'SVR' and h['thunderstorm_damage_threat'] == 'DESTRUCTIVE':
        instr = ('TEST ONLY (DESTRUCTIVE STORM SIMULATION) — Remain indoors away from windows; '
                 'life-threatening wind and baseball-size hail simulated.')
    elif eee == 'SQW':
        instr = ('TEST ONLY — Slow down or delay travel; sudden whiteout conditions and icy '
                 'roadways simulated.')
    else:
        instr = 'TEST ONLY — This is a synthetic test alert; no real protective action is required.'

    return default_headline, '\n'.join(lines), instr


class TestSimError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def run_test_alert(data: dict) -> dict[str, Any]:
    """Validate simulation options, ingest the synthetic test alert/update/clear,
    and return the JSON response payload."""
    action = str(data.get('vtec_action') or 'NEW').strip().upper()
    if action not in ('NEW', 'CON', 'EXT', 'EXA', 'EXB', 'COR', 'CAN', 'EXP'):
        raise TestSimError(f"Unsupported vtec_action '{action}'.", 400)

    target_id = str(data.get('target_alert_id') or '').strip()
    target_row = None
    if action != 'NEW':
        if target_id:
            target_row = alertdb.get_alert(target_id)
            if not target_row or not target_row.get('is_test'):
                raise TestSimError('Target active test alert not found.', 404)
        else:
            now_chk = time.time()
            active_tests = [r for r in alertdb.get_alerts(50)
                            if r.get('is_test') and r.get('expires_at') and r['expires_at'] > now_chk
                            and r.get('vtec_key')]
            if not active_tests:
                raise TestSimError('No active test alert available to update or cancel.', 400)
            target_row = active_tests[0]

    eee = str(data.get('eee') or (target_row.get('eee') if target_row else 'DMO')).strip().upper()
    if eee not in cfg.EVENT_CODE_NAMES:
        raise TestSimError(f"Unknown event code '{eee}'.", 400)
    if target_row and target_row.get('eee'):
        eee = target_row['eee']

    try:
        duration_mins = int(data.get('duration_mins', 15))
    except (TypeError, ValueError):
        raise TestSimError('duration_mins must be an integer.', 400)
    duration_mins = max(0, min(240, duration_mins))

    raw_poly_mode = data.get('polygon_mode')
    if raw_poly_mode is not None:
        polygon_mode = str(raw_poly_mode).strip().lower()
        if polygon_mode not in ('inside', 'near', 'far', 'none'):
            raise TestSimError(f"Invalid polygon_mode '{polygon_mode}'.", 400)
    else:
        polygon_mode = 'inside' if bool(data.get('include_polygon', False)) else 'none'

    dry_run = bool(data.get('dry_run', False))
    mqtt_include_active = bool(data.get('mqtt_include_active', False))
    spotter_key = str(data.get('spotter_source') or '').strip().lower()
    if spotter_key not in SPOTTER_SOURCES:
        spotter_key = 'radar'

    event_name = 'Test Message' if eee == 'DMO' else cfg.EVENT_CODE_NAMES[eee]
    phen, sig = cfg.EEE_TO_VTEC.get(eee, ('XX', 'T'))
    prio, _ = cfg.priority_for_eee(eee)
    sev_map = {5: 'Extreme', 4: 'Severe', 3: 'Moderate', 2: 'Minor', 1: 'Minor'}

    home = resolve_home_coords()
    sample_hazards = sanitize_test_hazards(data.get('hazards'), eee)
    sample_motion, toward_deg = sanitize_test_motion(
        data.get('storm_motion'), eee, polygon_mode, home=home
    )

    sev = sev_map.get(prio, 'Moderate')
    if sample_hazards and (
        sample_hazards.get('emergency')
        or sample_hazards.get('pds')
        or sample_hazards.get('tornado_detection') == 'OBSERVED'
        or sample_hazards.get('thunderstorm_damage_threat') == 'DESTRUCTIVE'
    ):
        sev = 'Extreme'

    now = time.time()
    expires_ts = (now - 1) if duration_mins == 0 else (now + duration_mins * 60)
    fips = sorted(cfg.filter_same_codes()) or ['026163']
    geometry = None if action in ('CAN', 'EXP') else synthetic_polygon(polygon_mode, toward_deg, home=home)

    if target_row and target_row.get('vtec_key'):
        vtec_key = target_row['vtec_key']
    else:
        unique_seq = f'{int(now * 1000) % 100000000:08d}'
        vtec_key = f'TEST.{phen}.{sig}.{unique_seq}'

    default_headline, default_desc, default_instr = build_test_bulletin(
        eee=eee, event_name=event_name, action=action, duration_mins=duration_mins,
        dry_run=dry_run, polygon_mode=polygon_mode, spotter_key=spotter_key,
        hazards=sample_hazards, motion=sample_motion, now=now,
    )
    custom_headline = str(data.get('headline') or '').strip()[:240]
    custom_desc = str(data.get('description') or '').strip()[:4000]
    custom_instr = str(data.get('instruction') or '').strip()[:1500]

    alert_id = ingest(IncomingAlert(
        source='test',
        event_name=event_name,
        issue_ts=now,
        eee=eee,
        vtec={'action': action, 'office': 'TEST', 'phen': phen, 'sig': sig,
              'etn': '0000', 'key': vtec_key},
        fips=set(fips),
        expires_ts=expires_ts,
        headline=custom_headline or default_headline,
        description=custom_desc or default_desc,
        instruction=custom_instr or default_instr,
        geometry=geometry,
        severity=sev,
        onset_ts=now,
        is_test=True,
        silent=dry_run,
        hazards=None if action in ('CAN', 'EXP') else sample_hazards,
        storm_motion=None if action in ('CAN', 'EXP') else sample_motion,
        mqtt_include_active=mqtt_include_active,
    ))
    prox = haz_mod.home_proximity(geometry, home=(home[0], home[1]))
    return {
        'id': alert_id,
        'eee': eee,
        'vtec_action': action,
        'event_name': event_name,
        'priority': prio,
        'dry_run': dry_run,
        'polygon_mode': polygon_mode,
        'include_polygon': polygon_mode != 'none',
        'in_polygon': prox['in_polygon'],
        'distance_mi': prox['distance_mi'],
        'hazards': haz_mod.normalize_hazards(sample_hazards),
        'storm_motion': sample_motion,
    }
