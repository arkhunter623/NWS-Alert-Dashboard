#!/usr/bin/env python3
#
# NWS Alert Dashboard
# Copyright (C) 2026 Rob Wolff <rob@borked.io>
# Licensed under the GNU General Public License v3.0 or later.
#
"""NWS Impact-Based Warning (IBW) hazard parsing, storm motion vectors,
standardized NOAA Weather Radio voice phraseology parsing, and home-location
point-in-polygon / distance calculations.

Pure functions (plus a small helper to read the configured home coordinates)
with zero network I/O — works identically online and 100% offline.
"""
import json
import math
import os
import re
import sys
from typing import Any, Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config

DERIVED_JSON = '/alerts/derived_config.json'

# Canonical keys always present in every serialized `hazards` object so
# downstream Node-RED / Home Assistant templates never hit undefined sub-objects.
HAZARD_KEYS = (
    'tornado_detection',           # "POSSIBLE" | "RADAR INDICATED" | "OBSERVED" | None
    'tornado_damage_threat',       # "CONSIDERABLE" | "CATASTROPHIC" | None
    'thunderstorm_damage_threat',  # "CONSIDERABLE" | "DESTRUCTIVE" | None
    'flash_flood_detection',       # "RADAR INDICATED" | "RADAR AND GAUGE INDICATED" | "OBSERVED" | None
    'flash_flood_damage_threat',   # "CONSIDERABLE" | "CATASTROPHIC" | None
    'snow_squall_impact',          # "SIGNIFICANT" | "GENERAL" | None
    'waterspout_detection',        # "POSSIBLE" | "RADAR INDICATED" | "OBSERVED" | None
    'max_wind_mph',                # int | None
    'max_hail_in',                 # float | None
    'pds',                         # bool
    'emergency',                   # bool
)

_TORNADO_DET_RANK = {'POSSIBLE': 1, 'RADAR INDICATED': 2, 'OBSERVED': 3}
_THREAT_RANK = {'GENERAL': 1, 'SIGNIFICANT': 2, 'CONSIDERABLE': 3, 'DESTRUCTIVE': 4, 'CATASTROPHIC': 5}

_PDS_RE = re.compile(r'particularly\s+dangerous\s+situation', re.I)
_EMERG_RE = re.compile(r'(tornado|flash\s+flood)\s+emergency', re.I)

# NWWS raw product IBW tag regexes (bottom of segment, between && and $$)
_TAG_TOR_RE   = re.compile(r'^\s*TORNADO\.\.\.\s*([A-Z ]+?)\s*$', re.M)
_TAG_TORDT_RE = re.compile(r'^\s*TORNADO DAMAGE THREAT\.\.\.\s*([A-Z ]+?)\s*$', re.M)
_TAG_SVRDT_RE = re.compile(r'^\s*THUNDERSTORM DAMAGE THREAT\.\.\.\s*([A-Z ]+?)\s*$', re.M)
_TAG_FF_RE    = re.compile(r'^\s*FLASH FLOOD\.\.\.\s*([A-Z ]+?)\s*$', re.M)
_TAG_FFDT_RE  = re.compile(r'^\s*FLASH FLOOD DAMAGE THREAT\.\.\.\s*([A-Z ]+?)\s*$', re.M)
_TAG_SQ_RE    = re.compile(r'^\s*SNOW SQUALL IMPACT\.\.\.\s*([A-Z ]+?)\s*$', re.M)
_TAG_WS_RE    = re.compile(r'^\s*WATERSPOUT\.\.\.\s*([A-Z ]+?)\s*$', re.M)
_TAG_WIND_RE  = re.compile(r'^\s*(?:MAX )?WIND(?: GUST)?\.\.\.\s*[<>]?\s*(\d+)\s*(MPH|KTS?|KNOTS?)\s*$', re.M | re.I)
_TAG_HAIL_RE  = re.compile(r'^\s*(?:MAX )?HAIL(?: SIZE)?\.\.\.\s*[<>]?\s*(\d+(?:\.\d+)?)\s*(?:IN|INCHES)?\s*$', re.M | re.I)

# TIME...MOT...LOC 0036Z 251DEG 28KT 4350 8374 [4183 8424 ...]
_TML_NWWS_RE = re.compile(
    r'TIME\.\.\.MOT\.\.\.LOC\s+\d{4}Z\s+(\d{1,3})DEG\s+(\d{1,3})KT((?:\s+\d{3,5})+)',
    re.I,
)
# CAP eventMotionDescription: "2026-06-11T00:36:00-00:00...storm...251DEG...28KT...43.50,-83.74"
_TML_CAP_RE = re.compile(
    r'(\d{1,3})DEG\.\.\.(\d{1,3})KT\.\.\.([-\d.,\s]+)',
    re.I,
)

# Official NWS Directive 10-511 hail size comparison terms → diameter in inches
_NWS_HAIL_TERMS = [
    ('softball',        4.00),
    ('grapefruit',      4.00),
    ('teacup',          3.00),
    ('large apple',     3.00),
    ('baseball',        2.75),
    ('tennis ball',     2.50),
    ('hen egg',         2.00),
    ('lime',            2.00),
    ('golf ball',       1.75),
    ('ping pong ball',  1.50),
    ('ping-pong ball',  1.50),
    ('walnut',          1.50),
    ('half dollar',     1.25),
    ('half-dollar',     1.25),
    ('quarter',         1.00),
    ('nickel',          0.88),
    ('penny',           0.75),
    ('dime',            0.75),
    ('marble',          0.50),
    ('mothball',        0.50),
    ('pea',             0.25),
]

_WORD_NUMS = {
    'zero': 0, 'one': 1, 'two': 2, 'three': 3, 'four': 4, 'five': 5,
    'six': 6, 'seven': 7, 'eight': 8, 'nine': 9, 'ten': 10,
    'eleven': 11, 'twelve': 12, 'thirteen': 13, 'fourteen': 14, 'fifteen': 15,
    'sixteen': 16, 'seventeen': 17, 'eighteen': 18, 'nineteen': 19,
    'twenty': 20, 'thirty': 30, 'forty': 40, 'fifty': 50,
    'sixty': 60, 'seventy': 70, 'eighty': 80, 'ninety': 90,
    'hundred': 100,
}

_COMPASS_16 = [
    'N', 'NNE', 'NE', 'ENE', 'E', 'ESE', 'SE', 'SSE',
    'S', 'SSW', 'SW', 'WSW', 'W', 'WNW', 'NW', 'NNW',
]

_SPOKEN_DIRS = [
    ('north-northeast', 22), ('north northeast', 22),
    ('east-northeast',  68), ('east northeast',  68),
    ('east-southeast', 112), ('east southeast', 112),
    ('south-southeast', 158), ('south southeast', 158),
    ('south-southwest', 202), ('south southwest', 202),
    ('west-southwest', 248), ('west southwest', 248),
    ('west-northwest', 292), ('west northwest', 292),
    ('north-northwest', 338), ('north northwest', 338),
    ('northeast', 45),
    ('southeast', 135),
    ('southwest', 225),
    ('northwest', 315),
    ('north', 0),
    ('east', 90),
    ('south', 180),
    ('west', 270),
]


def empty_hazards() -> dict[str, Any]:
    return {
        'tornado_detection': None,
        'tornado_damage_threat': None,
        'thunderstorm_damage_threat': None,
        'flash_flood_detection': None,
        'flash_flood_damage_threat': None,
        'snow_squall_impact': None,
        'waterspout_detection': None,
        'max_wind_mph': None,
        'max_hail_in': None,
        'pds': False,
        'emergency': False,
    }


def normalize_hazards(h: Optional[dict]) -> dict[str, Any]:
    """Ensure a clean dict containing all canonical `HAZARD_KEYS`."""
    out = empty_hazards()
    if not isinstance(h, dict):
        return out
    for k in HAZARD_KEYS:
        if k in ('pds', 'emergency'):
            out[k] = bool(h.get(k))
        elif h.get(k) is not None:
            out[k] = h[k]
    return out


def has_any_hazard(h: Optional[dict]) -> bool:
    if not isinstance(h, dict):
        return False
    for k in HAZARD_KEYS:
        val = h.get(k)
        if k in ('pds', 'emergency'):
            if val:
                return True
        elif val is not None:
            return True
    return False


def _deg_to_compass(deg: float) -> str:
    idx = int(((deg % 360) + 11.25) // 22.5) % 16
    return _COMPASS_16[idx]


def _parse_wind_str(s: str) -> Optional[int]:
    if not s:
        return None
    m = re.search(r'(\d+)\s*(MPH|KTS?|KNOTS?)?', str(s), re.I)
    if not m:
        return None
    val = int(m.group(1))
    unit = (m.group(2) or 'MPH').upper()
    if unit.startswith('K'):
        val = round(val * 1.15078)
    return val


def _parse_hail_str(s: str) -> Optional[float]:
    if not s:
        return None
    m = re.search(r'(\d+(?:\.\d+)?)', str(s))
    if not m:
        return None
    return round(float(m.group(1)), 2)


# ── NWWS-OI & CAP structured parsers ──────────────────────────────────────────

def parse_nwws_hazards(text: str) -> Optional[dict[str, Any]]:
    """Extract IBW hazard tags and PDS/Emergency flags from raw NWWS product text."""
    if not text:
        return None
    h = empty_hazards()

    for rx, key in (
        (_TAG_TOR_RE,   'tornado_detection'),
        (_TAG_TORDT_RE, 'tornado_damage_threat'),
        (_TAG_SVRDT_RE, 'thunderstorm_damage_threat'),
        (_TAG_FF_RE,    'flash_flood_detection'),
        (_TAG_FFDT_RE,  'flash_flood_damage_threat'),
        (_TAG_SQ_RE,    'snow_squall_impact'),
        (_TAG_WS_RE,    'waterspout_detection'),
    ):
        m = rx.search(text)
        if m:
            h[key] = ' '.join(m.group(1).upper().split())

    mw = _TAG_WIND_RE.search(text)
    if mw:
        h['max_wind_mph'] = _parse_wind_str(f'{mw.group(1)} {mw.group(2)}')

    mh = _TAG_HAIL_RE.search(text)
    if mh:
        h['max_hail_in'] = _parse_hail_str(mh.group(1))

    if _PDS_RE.search(text):
        h['pds'] = True
    if _EMERG_RE.search(text):
        h['emergency'] = True

    return h if has_any_hazard(h) else None


def parse_cap_hazards(params: Optional[dict], headline: Optional[str] = None,
                      description: Optional[str] = None,
                      instruction: Optional[str] = None) -> Optional[dict[str, Any]]:
    """Extract IBW hazard tags from `api.weather.gov` `properties.parameters`."""
    params = params or {}
    h = empty_hazards()

    def _first(name: str) -> Optional[str]:
        v = params.get(name)
        if isinstance(v, list) and v:
            return str(v[0]).strip()
        if isinstance(v, str) and v.strip():
            return v.strip()
        return None

    for cap_key, out_key in (
        ('tornadoDetection',         'tornado_detection'),
        ('tornadoDamageThreat',      'tornado_damage_threat'),
        ('thunderstormDamageThreat', 'thunderstorm_damage_threat'),
        ('flashFloodDetection',      'flash_flood_detection'),
        ('flashFloodDamageThreat',   'flash_flood_damage_threat'),
        ('snowSquallImpact',         'snow_squall_impact'),
        ('waterspoutDetection',      'waterspout_detection'),
    ):
        val = _first(cap_key)
        if val:
            h[out_key] = ' '.join(val.upper().split())

    wind = _first('maxWindGust')
    if wind:
        h['max_wind_mph'] = _parse_wind_str(wind)

    hail = _first('maxHailSize')
    if hail:
        h['max_hail_in'] = _parse_hail_str(hail)

    combined_text = ' '.join(filter(None, (headline, description, instruction)))
    if combined_text:
        if _PDS_RE.search(combined_text):
            h['pds'] = True
        if _EMERG_RE.search(combined_text):
            h['emergency'] = True

    return h if has_any_hazard(h) else None


def parse_nwws_motion(text: str) -> Optional[dict[str, Any]]:
    """Parse NWWS `TIME...MOT...LOC` line into a storm motion vector dict."""
    if not text:
        return None
    m = _TML_NWWS_RE.search(text)
    if not m:
        return None
    from_deg = int(m.group(1)) % 360
    speed_kt = int(m.group(2))
    nums = [int(x) for x in m.group(3).split()]
    track = []
    for i in range(0, len(nums) - 1, 2):
        lat = round(nums[i] / 100.0, 4)
        lon = -round(nums[i + 1] / 100.0, 4)
        if lon > -30:
            lon = round(lon - 100.0, 4)
        track.append([lat, lon])
    toward_deg = (from_deg + 180) % 360
    return {
        'from_deg': from_deg,
        'toward_deg': toward_deg,
        'toward_compass': _deg_to_compass(toward_deg),
        'speed_kt': speed_kt,
        'speed_mph': round(speed_kt * 1.15078),
        'lat': track[0][0] if track else None,
        'lon': track[0][1] if track else None,
        'track': track,
    }


def parse_cap_motion(params: Optional[dict]) -> Optional[dict[str, Any]]:
    """Parse `api.weather.gov` `parameters.eventMotionDescription`."""
    if not params:
        return None
    raw_list = params.get('eventMotionDescription')
    raw = raw_list[0] if isinstance(raw_list, list) and raw_list else (
        raw_list if isinstance(raw_list, str) else ''
    )
    if not raw:
        return None
    m = _TML_CAP_RE.search(raw)
    if not m:
        return None
    from_deg = int(m.group(1)) % 360
    speed_kt = int(m.group(2))
    track = []
    for pair in m.group(3).strip().split():
        if ',' in pair:
            la, lo = pair.split(',', 1)
            try:
                track.append([round(float(la), 4), round(float(lo), 4)])
            except ValueError:
                pass
    toward_deg = (from_deg + 180) % 360
    return {
        'from_deg': from_deg,
        'toward_deg': toward_deg,
        'toward_compass': _deg_to_compass(toward_deg),
        'speed_kt': speed_kt,
        'speed_mph': round(speed_kt * 1.15078),
        'lat': track[0][0] if track else None,
        'lon': track[0][1] if track else None,
        'track': track,
    }


# ── Offline Radio Voice Transcript Parsers ────────────────────────────────────

def _spoken_number_to_int(phrase: str) -> Optional[int]:
    """Convert '70' or 'seventy' or 'one hundred ten' or 'sixty-five' to int."""
    s = phrase.strip().lower().replace('-', ' ')
    if s.isdigit():
        return int(s)
    tokens = [t for t in s.split() if t and t != 'and']
    if not tokens:
        return None
    total = 0
    current = 0
    for tok in tokens:
        if tok.isdigit():
            current += int(tok)
        elif tok == 'hundred':
            current = (current or 1) * 100
        elif tok in _WORD_NUMS:
            current += _WORD_NUMS[tok]
        else:
            return None
    total += current
    return total if total > 0 else None


_NUM_TOKEN_PAT = (
    r'(?:\d{1,3}|(?:one\s+hundred(?:\s+and)?\s+)?'
    r'(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)'
    r'(?:[-\s]+(?:one|two|three|four|five|six|seven|eight|nine))?'
    r'|one\s+hundred|ten|fifteen)'
)


def parse_voice_hazards(transcript: str, eee: Optional[str] = None) -> Optional[dict[str, Any]]:
    """Extract NWS IBW hazard values from a transcribed NOAA Weather Radio broadcast."""
    if not transcript or not transcript.strip():
        return None
    text = transcript.strip()
    low = text.lower()
    h = empty_hazards()

    if _PDS_RE.search(text):
        h['pds'] = True
    if _EMERG_RE.search(text):
        h['emergency'] = True

    # Tornado emergency / confirmed / radar-indicated / possible phraseology
    if 'tornado emergency' in low:
        h['tornado_detection'] = 'OBSERVED'
        h['tornado_damage_threat'] = 'CATASTROPHIC'
    elif any(p in low for p in (
        'confirmed tornado',
        'confirmed large',
        'confirmed extremely dangerous tornado',
        'weather spotters confirmed a tornado',
        'spotters confirmed a tornado',
        'law enforcement confirmed a tornado',
        'public confirmed a tornado',
        'damaging tornado was located',
        'tornado was located',
        'tornado on the ground',
    )):
        h['tornado_detection'] = 'OBSERVED'
        if h['pds']:
            h['tornado_damage_threat'] = 'CONSIDERABLE'
    elif any(p in low for p in (
        'capable of producing a tornado',
        'radar indicated rotation',
        'radar-indicated rotation',
    )) or (eee == 'TOR' and not h['tornado_detection']):
        h['tornado_detection'] = 'RADAR INDICATED'
        if h['pds']:
            h['tornado_damage_threat'] = 'CONSIDERABLE'
    elif any(p in low for p in (
        'a tornado is possible',
        'tornadoes are possible',
        'remain alert for a possible tornado',
        'possible tornado',
    )):
        h['tornado_detection'] = 'POSSIBLE'

    if 'flash flood emergency' in low:
        h['flash_flood_detection'] = 'OBSERVED'
        h['flash_flood_damage_threat'] = 'CATASTROPHIC'
    elif 'flash flooding is already occurring' in low or 'flash flooding is ongoing' in low:
        h['flash_flood_detection'] = 'OBSERVED'
        if h['pds']:
            h['flash_flood_damage_threat'] = 'CONSIDERABLE'

    # Wind gusts: e.g. "70 mph wind gusts", "seventy mile per hour wind gusts", "winds in excess of 80 mph"
    wind_candidates = []
    for rx in (
        rf'\b({_NUM_TOKEN_PAT})\s*(?:mph|miles?\s+per\s+hour)\s+wind',
        rf'wind\s+gusts?\s+(?:up\s+to|of|to|in\s+excess\s+of|over|near)\s+({_NUM_TOKEN_PAT})\s*(?:mph|miles?\s+per\s+hour)',
        rf'winds?\s+(?:up\s+to|in\s+excess\s+of|over|gusting\s+to)\s+({_NUM_TOKEN_PAT})\s*(?:mph|miles?\s+per\s+hour)',
    ):
        for m in re.finditer(rx, low):
            val = _spoken_number_to_int(m.group(1))
            if val and 30 <= val <= 220:
                wind_candidates.append(val)
    if wind_candidates:
        h['max_wind_mph'] = max(wind_candidates)
        if h['max_wind_mph'] >= 80 and eee == 'SVR':
            h['thunderstorm_damage_threat'] = 'DESTRUCTIVE'
        elif h['max_wind_mph'] >= 70 and eee == 'SVR':
            h['thunderstorm_damage_threat'] = 'CONSIDERABLE'

    # Hail size: official NWS named object comparisons + explicit inch measurements
    hail_candidates = []
    for term, inches in _NWS_HAIL_TERMS:
        if re.search(rf'\b{re.escape(term)}(?:[-\s]+sized?)?\s+hail\b', low) \
                or re.search(rf'\bhail\s+(?:up\s+to\s+(?:the\s+)?size\s+of\s+(?:a\s+|an\s+)?)?{re.escape(term)}s?\b', low):
            hail_candidates.append(inches)
    for m in re.finditer(r'\b(\d+(?:\.\d+)?)\s*(?:inch|in\.?)[-\s]*(?:diameter\s+)?hail\b', low):
        try:
            v = float(m.group(1))
            if 0.2 <= v <= 6.0:
                hail_candidates.append(round(v, 2))
        except ValueError:
            pass
    if hail_candidates:
        h['max_hail_in'] = max(hail_candidates)
        if h['max_hail_in'] >= 2.75 and eee == 'SVR':
            h['thunderstorm_damage_threat'] = 'DESTRUCTIVE'
        elif h['max_hail_in'] >= 1.75 and eee == 'SVR' and not h['thunderstorm_damage_threat']:
            h['thunderstorm_damage_threat'] = 'CONSIDERABLE'

    return h if has_any_hazard(h) else None


def parse_voice_motion(transcript: str) -> Optional[dict[str, Any]]:
    """Extract spoken storm motion, e.g. 'moving east-northeast at 35 mph'."""
    if not transcript:
        return None
    low = transcript.lower()
    for dir_phrase, toward_deg in _SPOKEN_DIRS:
        m = re.search(
            rf'\bmoving\s+{re.escape(dir_phrase)}\s+at\s+({_NUM_TOKEN_PAT})\s*(?:mph|miles?\s+per\s+hour)\b',
            low,
        )
        if m:
            mph = _spoken_number_to_int(m.group(1))
            if mph and 1 <= mph <= 130:
                from_deg = (toward_deg + 180) % 360
                return {
                    'from_deg': from_deg,
                    'toward_deg': toward_deg,
                    'toward_compass': _deg_to_compass(toward_deg),
                    'speed_kt': round(mph / 1.15078),
                    'speed_mph': mph,
                    'lat': None,
                    'lon': None,
                    'track': [],
                }
    return None


def hazards_escalated(old_h: Optional[dict], new_h: Optional[dict]) -> bool:
    """True when updated IBW tags represent a life-safety escalation
    (e.g. RADAR INDICATED → OBSERVED tornado, or new CONSIDERABLE/CATASTROPHIC/DESTRUCTIVE threat)."""
    if not new_h:
        return False
    old = normalize_hazards(old_h)
    new = normalize_hazards(new_h)
    if new['emergency'] and not old['emergency']:
        return True
    if new['pds'] and not old['pds']:
        return True
    if (_TORNADO_DET_RANK.get(new['tornado_detection'] or '', 0) >= 3
            and _TORNADO_DET_RANK.get(old['tornado_detection'] or '', 0) < 3):
        return True
    for k in ('tornado_damage_threat', 'thunderstorm_damage_threat', 'flash_flood_damage_threat'):
        if _THREAT_RANK.get(new[k] or '', 0) > _THREAT_RANK.get(old[k] or '', 0) \
                and _THREAT_RANK.get(new[k] or '', 0) >= 3:
            return True
    return False


def merge_hazards(existing_json: Optional[str], incoming: Optional[dict],
                  overwrite: bool = True) -> tuple[Optional[str], bool]:
    """Merge incoming hazards dict into existing JSON string.

    `overwrite=True` for rich wire sources (NWWS/API); `overwrite=False` for
    offline radio STT so voice inference only fills missing fields and never
    clobbers authoritative NWS wire tags.
    Returns `(new_json_or_none, changed_bool)`.
    """
    if not incoming or not has_any_hazard(incoming):
        return None, False
    cur = empty_hazards()
    had_existing = False
    if existing_json:
        try:
            parsed = json.loads(existing_json) if isinstance(existing_json, str) else existing_json
            if isinstance(parsed, dict):
                cur = normalize_hazards(parsed)
                had_existing = has_any_hazard(cur)
        except ValueError:
            pass

    inc = normalize_hazards(incoming)
    merged = dict(cur)
    changed = False
    for k in HAZARD_KEYS:
        if k in ('pds', 'emergency'):
            if inc[k] and not merged[k]:
                merged[k] = True
                changed = True
        else:
            if inc[k] is None:
                continue
            if merged[k] is None:
                merged[k] = inc[k]
                changed = True
            elif overwrite and inc[k] != merged[k]:
                merged[k] = inc[k]
                changed = True

    if not changed and had_existing:
        return None, False
    if not has_any_hazard(merged):
        return None, False
    return json.dumps(merged, sort_keys=True), changed


# ── Home-Location Point-in-Polygon & Distance ─────────────────────────────────

def get_home_coords() -> Optional[tuple[float, float]]:
    """Return `(lat, lon)` of home from `LOCATION` setting/env or `derived_config.json`."""
    loc_str = config.env('LOCATION', '').strip()
    if ',' in loc_str:
        a, b = loc_str.split(',', 1)
        try:
            return (float(a.strip()), float(b.strip()))
        except ValueError:
            pass
    try:
        with open(DERIVED_JSON) as f:
            loc = json.load(f).get('location')
        if isinstance(loc, (list, tuple)) and len(loc) == 2:
            return (float(loc[0]), float(loc[1]))
    except (OSError, ValueError, TypeError):
        pass
    return None


def _point_in_ring(lon: float, lat: float, ring: list) -> bool:
    """Ray-casting point-in-ring test for `[lon, lat]` coordinates."""
    inside = False
    n = len(ring)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        if ((yi > lat) != (yj > lat)) and (
            lon < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-15) + xi
        ):
            inside = not inside
        j = i
    return inside


def _point_in_polygon_rings(lon: float, lat: float, rings: list) -> bool:
    if not rings or not _point_in_ring(lon, lat, rings[0]):
        return False
    # Subtract any interior holes
    for hole in rings[1:]:
        if _point_in_ring(lon, lat, hole):
            return False
    return True


def _dist_to_segment_km(lat: float, lon: float,
                        lon1: float, lat1: float,
                        lon2: float, lat2: float) -> float:
    """Local equirectangular projection distance (km) from `(lat, lon)` to segment."""
    km_per_deg_lat = 111.132
    km_per_deg_lon = 111.320 * math.cos(math.radians(lat))

    px, py = 0.0, 0.0
    ax, ay = (lon1 - lon) * km_per_deg_lon, (lat1 - lat) * km_per_deg_lat
    bx, by = (lon2 - lon) * km_per_deg_lon, (lat2 - lat) * km_per_deg_lat

    dx, dy = bx - ax, by - ay
    seg_len_sq = dx * dx + dy * dy
    if seg_len_sq <= 1e-12:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / seg_len_sq))
    cx, cy = ax + t * dx, ay + t * dy
    return math.hypot(px - cx, py - cy)


def home_proximity(geometry: Any,
                   home: Optional[tuple[float, float]] = None) -> dict[str, Any]:
    """Compute `{in_polygon, distance_km, distance_mi}` for a GeoJSON geometry."""
    if home is None:
        home = get_home_coords()
    if home is None or not geometry:
        return {'in_polygon': None, 'distance_km': None, 'distance_mi': None}

    geom = geometry
    if isinstance(geom, str):
        try:
            geom = json.loads(geom)
        except ValueError:
            return {'in_polygon': None, 'distance_km': None, 'distance_mi': None}
    if not isinstance(geom, dict):
        return {'in_polygon': None, 'distance_km': None, 'distance_mi': None}

    gtype = geom.get('type')
    coords = geom.get('coordinates') or []
    if gtype == 'Polygon':
        polygons = [coords]
    elif gtype == 'MultiPolygon':
        polygons = coords
    else:
        return {'in_polygon': None, 'distance_km': None, 'distance_mi': None}

    h_lat, h_lon = home
    for poly_rings in polygons:
        if poly_rings and _point_in_polygon_rings(h_lon, h_lat, poly_rings):
            return {'in_polygon': True, 'distance_km': 0.0, 'distance_mi': 0.0}

    min_km = None
    for poly_rings in polygons:
        for ring in poly_rings:
            for i in range(len(ring) - 1):
                p1, p2 = ring[i], ring[i + 1]
                d = _dist_to_segment_km(h_lat, h_lon, p1[0], p1[1], p2[0], p2[1])
                if min_km is None or d < min_km:
                    min_km = d

    if min_km is None:
        return {'in_polygon': None, 'distance_km': None, 'distance_mi': None}

    return {
        'in_polygon': False,
        'distance_km': round(min_km, 2),
        'distance_mi': round(min_km * 0.621371, 2),
    }
