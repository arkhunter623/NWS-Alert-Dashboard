# MQTT & Node-RED Smart-Home Integration Guide

This document is the complete contract for **NWS Alert Dashboard's** MQTT integration (`scripts/mqtt_pub.py`). It covers every published topic, every JSON field and data type, how 3-tier offline failover populates fields when the internet goes down, and ready-to-use **Node-RED** recipes for smart-home automations.

---

## 1. Backwards-Compatibility Guarantee

Every legacy topic and field from earlier versions is preserved **verbatim in name, structure, and JSON data type**:

- **`{MQTT_TOPIC}/alert`** keeps all 17 original keys unchanged:
  `id`, `eee`, `event_name`, `alert_time`, `expires_at`, `priority`, `headline`, `severity`, `first_source`, `sources` (object), `fips` (array), `ugc` (array), `is_test` (`0` or `1` integer), `vtec_key`, `kind`, `has_geometry` (boolean), and `areas` (string).
- **`{MQTT_TOPIC}/active`** keeps `count` (integer), `alerts` (array), and `updated` (epoch float) at the top level.
- End-of-alert lifecycle messages (`cancelled` / `expired`) publish to a **dedicated `{MQTT_TOPIC}/clear` topic** rather than `{MQTT_TOPIC}/alert`, so existing Node-RED flows wired to `{MQTT_TOPIC}/alert` that do not filter on `msg.payload.kind` will **never** accidentally trigger sirens/lights when an alert expires.

---

## 2. Configuration Settings

All MQTT settings can be edited **live without restarting the container** under **Admin → Integrations (MQTT)** (or seeded via `.env`):

| Setting | Default | Description |
|---|---|---|
| `MQTT_ENABLED` | `false` | Master switch for MQTT publishing. |
| `MQTT_HOST` | `mosquitto` | Broker hostname or IP address. |
| `MQTT_PORT` | `1883` | Broker TCP port (`1883` plain, typically `8883` with TLS). |
| `MQTT_TLS` | `false` | Enable TLS encryption when connecting to the broker. |
| `MQTT_USER` | *(blank)* | Optional broker username. |
| `MQTT_PASS` | *(blank)* | Optional broker password. |
| `MQTT_TOPIC` | `nws-alerts` | Base topic prefix (trailing slashes stripped automatically). |
| `MQTT_TEST_TOPIC_MODE` | `normal` | Where dashboard `[TEST]` alerts go:<br>• `normal` — `{MQTT_TOPIC}/alert` with `is_test: 1` (default)<br>• `separate` — `{MQTT_TOPIC}/test` so dashboard tests never trigger live house flows<br>• `off` — do not publish test alerts to MQTT at all |
| `MQTT_FILTER_MODE` | `all_nontest` | Independent MQTT event filter (under **Advanced Options**):<br>• `all_nontest` — All real alerts, excluding routine `RWT`/`RMT`/`NPT` tests *(Default)*<br>• `all` — Every ingested alert including routine broadcast tests<br>• `follow_notify` — Match the Notifications tab allowlist (`NOTIFY_EVENT_CODES`)<br>• `min_priority_3` — Moderate & above (Priority ≥ 3)<br>• `min_priority_4` — High & above (Priority ≥ 4)<br>• `min_priority_5` — Critical only (Priority 5)<br>• `custom` — Custom per-event allowlist in `MQTT_EVENT_CODES` |
| `MQTT_EVENT_CODES` | *(blank)* | Space-separated 3-letter event codes allowed on MQTT when `MQTT_FILTER_MODE=custom`. |
| `MQTT_PUBLISH_RWT` | `false` | Allow real NWS `RWT` / `RMT` broadcast tests onto MQTT even when `MQTT_FILTER_MODE` excludes routine tests (phones/ntfy stay silent). |
| `MQTT_PROMOTE_FIRST_RWT_TO_RMT` | `false` | Automatically impose the **1st real NWS `RWT` of each local calendar month** (`SITE_TIMEZONE` / `TZ`) as **`eee: "RMT"` (`"Required Monthly Test"`)** over MQTT so Node-RED can run monthly sounding-device / fire-alarm checks, while weeks 2–5 stay `eee: "RWT"` for weekly checks. Remembered across container restarts. |
| `MQTT_PUBLISH_UPDATES` | `true` | Publish in-place merges/revisions (`kind: "update"`) to `{MQTT_TOPIC}/alert` (life-safety escalations still publish even when `false`). |
| `MQTT_PUBLISH_AUDIO_READY` | `true` | Publish `kind: "audio_ready"` when a NOAA Weather Radio `.wav` finishes recording. |
| `MQTT_PUBLISH_CLEAR` | `true` | Publish end-of-alert `cancelled` / `expired` messages to `{MQTT_TOPIC}/clear`. |
| `MQTT_PUBLISH_STATUS` | `true` | Publish retained heartbeat & source health to `{MQTT_TOPIC}/status`. |
| `SITE_TIMEZONE` | *(blank → `TZ` → host local time)* | IANA timezone (e.g. `America/Chicago`) used to decide which calendar month an `RWT` belongs to for monthly `RMT` promotion. Lives under **Admin → General & UI**. |
| `PUBLIC_BASE_URL` | *(blank)* | Optional external base URL (e.g. `https://nwsalerts.example.com`). When set, `map_url` and `audio_url` become full clickable/playable URLs; otherwise they emit relative paths (`/maps/...`, `/audio/...`). Lives under **Admin → General & UI**. |

---

## 3. Topic Map & Alert Lifecycle

Assuming `MQTT_TOPIC=nws-alerts`:

| Topic | QoS | Retained? | When It Fires | Best Use in Node-RED |
|---|---|---|---|---|
| `nws-alerts/alert` | `1` | **No** | • `kind: "new"` — first notification of an alert<br>• `kind: "audio_ready"` — NOAA Weather Radio `.wav` finished recording<br>• `kind: "update"` — content merge, NWS revision/escalation, or offline radio Whisper transcript | One-shot triggers: TTS voice announcements, sirens, push alerts, logging. |
| `nws-alerts/active` | `1` | **Yes** | Every new/updated/cleared alert **and** whenever an active alert expires on an API poll cycle (only when state changes). | Stateful automations: status LEDs, wall-tablet banners, Home Assistant sensors (`max_priority`, `all_clear`, `any_in_polygon`). |
| `nws-alerts/clear` | `1` | **No** | Exactly **once** per notified alert when it ends — either early via NWS `CAN`/`EXP`/`UPG` (`clear_reason: "cancelled"`) or naturally when `expires_at` passes (`clear_reason: "expired"`). | Resetting storm modes, restoring normal house lighting when `msg.payload.all_clear === true`. |
| `nws-alerts/status` | `1` | **Yes** | Every alert event + every ~60s heartbeat while running; broker Last Will sets `{"status": "offline"}` on unexpected disconnect. | Watchdog flow alerting you if the weather monitor or RTL-SDR/NWWS feed drops offline. |
| `nws-alerts/test` | `1` | **No** | Only when `MQTT_TEST_TOPIC_MODE=separate` and an admin sends a live test alert from the dashboard. | Safe sandbox input in Node-RED for testing new flows without firing production triggers. |

### Lifecycle Flow

```
  [Alert Arrives]
         │
         ▼
  nws-alerts/alert  (kind: "new")          + refreshes retained nws-alerts/active
         │
         ├──► (If Radio source, ~35–90s later after NNNN EOM tone)
         │    nws-alerts/alert  (kind: "audio_ready", audio_url populated)
         │
         ├──► (If Local LAN Whisper STT enabled on Radio)
         │    nws-alerts/alert  (kind: "update", transcript + voice hazards/motion populated)
         │
         ├──► (If NWS reissues/extends/escalates warning, or second source enriches polygon/text)
         │    nws-alerts/alert  (kind: "update", update_count++, is_escalation true/false)
         │
         ▼
  [NWS Cancels Early (CAN)  OR  Clock Passes expires_at]
         │
         ▼
  nws-alerts/clear  (kind: "clear", clear_reason: "cancelled" | "expired", all_clear: true/false)
                                           + refreshes retained nws-alerts/active (count decremented)
```

---

## 4. 3-Tier Failover: What Populates When Internet Goes Out?

During severe weather, internet connections can fail while VHF NOAA Weather Radio keeps broadcasting. Here is what each tier provides to MQTT:

| Field Group | Tier 1: NWWS-OI (XMPP Push) | Tier 2: NOAA REST API | Tier 3a: Radio Stage 1 (`t = 0s` SAME Tone, 100% Offline) | Tier 3b: Radio Stage 2 (`t ≈ +45s` Local LAN Whisper STT, 100% Offline) |
|---|---|---|---|---|
| `eee`, `event_name`, `priority`, `fips`, `areas`, `expires_at` | Yes | Yes | **Yes (Instant)** | Yes |
| Offline rendered `map_url` PNG | Storm polygon | Storm polygon | **County boundary map (Offline)** | County boundary map |
| Storm polygon (`in_polygon`, `distance_mi`) | Yes (`LAT...LON`) | Yes (GeoJSON) | `null` (county-level only) | `null` |
| `headline`, `description`, `instruction` | Raw text | Full structured text | `null` | **`transcript` populated** |
| `audio_url` (`.wav` broadcast) | `null` | `null` | `null` at `t=0s`, **populated at `audio_ready`** | **Yes** |
| `hazards` (`max_wind_mph`, `max_hail_in`, `tornado_detection`, `pds`, `emergency`) | Parsed from NWS IBW tags | Parsed from CAP `parameters` | Defaults (`false` / `null`) | **Parsed from spoken NWS broadcast!** |
| `storm_motion` (`toward_compass`, `speed_mph`, ...) | Parsed from `TIME...MOT...LOC` | Parsed from `eventMotionDescription` | `null` | **Parsed from *"moving NE at 35 mph"*!** |

> **Merge protection:** Offline radio STT **only fills missing (`null`) hazard/motion fields** (`overwrite=False`). If NWWS-OI or the NOAA REST API is online, authoritative NWS wire tags always take precedence.

---

## 5. Payload Reference: `{MQTT_TOPIC}/alert` (and items in `active.alerts[]`)

### Example JSON Payload (`nws-alerts/alert`)

```json
{
  "id": "1798245165-47d5c897",
  "kind": "new",
  "eee": "TOR",
  "original_eee": "TOR",
  "promoted_to_rmt": false,
  "event_name": "Tornado Warning",
  "priority": 5,
  "severity": "Extreme",
  "vtec_key": "KDTX.TO.W.0017.2026",
  "vtec_action": "NEW",
  "is_escalation": false,
  "is_test": 0,
  "alert_time": 1798245165.12,
  "onset": 1798245160.0,
  "expires_at": 1798247500.0,
  "updated_at": null,
  "update_count": 0,
  "first_source": "nwws",
  "sources": {
    "nwws": 1798245165.12,
    "api": 1798245171.44
  },
  "fips": ["026017", "026157"],
  "ugc": ["MIC017", "MIC157"],
  "areas": "MI - Bay, Tuscola",
  "headline": "Tornado Warning issued June 10 at 8:36PM EDT until 9:15PM EDT by NWS Detroit/Pontiac MI",
  "description": "At 836 PM EDT, a severe thunderstorm capable of producing a tornado was located over Munger...",
  "instruction": "TAKE COVER NOW! Move to a basement or an interior room on the lowest floor of a sturdy building...",
  "transcript": null,
  "has_geometry": true,
  "in_polygon": true,
  "distance_km": 0.0,
  "distance_mi": 0.0,
  "hazards": {
    "tornado_detection": "RADAR INDICATED",
    "tornado_damage_threat": null,
    "thunderstorm_damage_threat": null,
    "flash_flood_detection": null,
    "flash_flood_damage_threat": null,
    "snow_squall_impact": null,
    "waterspout_detection": null,
    "max_wind_mph": null,
    "max_hail_in": 1.25,
    "pds": false,
    "emergency": false
  },
  "storm_motion": {
    "from_deg": 251,
    "toward_deg": 71,
    "toward_compass": "ENE",
    "speed_kt": 28,
    "speed_mph": 32,
    "lat": 43.5,
    "lon": -83.74,
    "track": [[43.5, -83.74]]
  },
  "map_file": "1798245165-47d5c897.png",
  "map_path": "/maps/1798245165-47d5c897.png",
  "map_url": "https://nwsalerts.example.com/maps/1798245165-47d5c897.png",
  "audio_file": null,
  "audio_path": null,
  "audio_url": null
}
```

### Top-Level Alert Fields

| Key | Type | Nullable? | Description |
|---|---|---|---|
| `id` | `string` | No | Canonical dashboard alert ID (stable across merges from radio, NWWS, and API). |
| `kind` | `string` | No | `"new"` \| `"update"` \| `"audio_ready"` (on `/alert`), `"active"` (inside `/active.alerts[]`), `"clear"` (on `/clear`). |
| `eee` | `string` | Yes | 3-letter SAME / pseudo-EEE event code (`"TOR"`, `"SVR"`, `"FFW"`, `"WSW"`, `"RWT"`, `"RMT"`, etc. — see `EVENTS.md`). When monthly promotion fires, this is imposed as `"RMT"`. |
| `original_eee` | `string` | Yes | Original unpromoted event code (`"RWT"` when promoted to `"RMT"`, otherwise identical to `eee`). |
| `promoted_to_rmt` | `boolean` | No | `true` when this alert was the 1st real `RWT` of the local calendar month and promoted to `"RMT"` via `MQTT_PROMOTE_FIRST_RWT_TO_RMT`. |
| `event_name` | `string` | No | Human-readable NWS event title (`"Tornado Warning"`, or `"Required Monthly Test"` when promoted). |
| `priority` | `number` (int) | No | Configured priority `1–5` (`5` = Critical, `4` = High, `3` = Moderate, `2` = Low). |
| `severity` | `string` | Yes | NWS CAP severity: `"Extreme"`, `"Severe"`, `"Moderate"`, `"Minor"`, or `null` (radio-only). |
| `vtec_key` | `string` | Yes | Deduplication VTEC series key (`"KDTX.TO.W.0017.2026"`), or `null` for non-VTEC / radio-only alerts. |
| `vtec_action` | `string` | Yes | Latest NWS VTEC action code: `"NEW"`, `"CON"` (continued), `"EXT"` (extended time), `"EXA"`/`"EXB"` (area change), `"CAN"` (cancelled), `"EXP"` (expiring), `"UPG"` (upgraded), `"COR"` (correction), or `null`. |
| `is_escalation` | `boolean` | No | `true` if the alert escalated (severity rose, tornado upgraded to `"OBSERVED"`, or gained PDS / Tornado Emergency / Flash Flood Emergency wording). |
| `is_test` | `number` (`0`\|`1`) | No | `1` for dashboard test alerts, `0` for real alerts (kept as `0`/`1` integer for legacy flow compatibility). |
| `alert_time` | `number` (float) | No | Issuance Unix timestamp (seconds UTC). |
| `onset` | `number` (float) | Yes | Event onset Unix timestamp (seconds UTC), if distinct from `alert_time`. |
| `expires_at` | `number` (float) | Yes | Expiration Unix timestamp (seconds UTC). |
| `updated_at` | `number` (float) | Yes | Unix timestamp of the most recent content revision, or `null` if never revised. |
| `update_count` | `number` (int) | No | Number of in-place NWS content revisions (`0` on initial issuance). |
| `first_source` | `string` | No | Which source landed first: `"nwws"`, `"radio"`, `"api"`, or `"test"`. |
| `sources` | `object` | No | Map of `{source_name: arrival_unix_ts}` for every source that has seen this alert. |
| `fips` | `string[]` | Yes | 6-digit `PSSCCC` county codes (`["026163"]`). |
| `ugc` | `string[]` | Yes | NWS county/forecast UGC zone IDs (`["MIC163", "MIZ076"]`). |
| `areas` | `string` | No | Human-readable grouped county summary (`"MI - Oakland, Wayne"`, `""` if unknown). |
| `headline` | `string` | Yes | Short NWS headline summary. |
| `description` | `string` | Yes | Full NWS warning text (what/where/impacts). |
| `instruction` | `string` | Yes | NWS protective action instructions (*"TAKE COVER NOW!..."*) — ideal for smart-speaker TTS. |
| `transcript` | `string` | Yes | Local LAN Whisper speech-to-text transcript of the NOAA Weather Radio voice broadcast. |
| `has_geometry` | `boolean` | No | `true` if a storm polygon GeoJSON is attached to this alert. |
| `in_polygon` | `boolean` | Yes | `true` if your configured `LOCATION` (`lat,lon`) is **inside** the storm polygon; `false` if outside; `null` if the alert has no polygon (county/zone-wide product or radio-only) or `LOCATION` is unset. |
| `distance_km` | `number` (float) | Yes | Shortest distance in kilometers from `LOCATION` to the storm polygon edge (`0.0` when `in_polygon === true`, `null` when `in_polygon === null`). |
| `distance_mi` | `number` (float) | Yes | Shortest distance in miles from `LOCATION` to the storm polygon edge (`0.0` when `in_polygon === true`, `null` when `in_polygon === null`). |
| `hazards` | `object` | **Never `null`** | Impact-Based Warning hazard object (always contains all 11 keys below). |
| `storm_motion` | `object` | Yes | Storm movement vector from `TIME...MOT...LOC` / spoken radio motion, or `null`. |
| `map_file` / `map_path` / `map_url` | `string` | Yes | Rendered offline PNG map filename, relative path (`/maps/<id>.png`), and full URL (if `PUBLIC_BASE_URL` is set). |
| `audio_file` / `audio_path` / `audio_url` | `string` | Yes | Recorded 16 kHz WAV broadcast filename, relative path (`/audio/<id>.wav`), and full URL. |

### `hazards` Sub-Object Keys (Always Present)

`msg.payload.hazards` is **guaranteed to be an object** (never `null` or `undefined`), so you can read `msg.payload.hazards.max_wind_mph` directly in Node-RED `switch` nodes without null-guard boilerplate:

| Key | Type | Possible Values |
|---|---|---|
| `hazards.tornado_detection` | `string \| null` | `"POSSIBLE"` (often attached to Severe T-Storm Warnings!) · `"RADAR INDICATED"` · `"OBSERVED"` (confirmed tornado on ground) · `null` |
| `hazards.tornado_damage_threat` | `string \| null` | `"CONSIDERABLE"` (PDS Tornado Warning) · `"CATASTROPHIC"` (Tornado Emergency) · `null` |
| `hazards.thunderstorm_damage_threat` | `string \| null` | `"CONSIDERABLE"` (70+ mph wind or 1.75"+ hail) · `"DESTRUCTIVE"` (80+ mph wind or 2.75"+ baseball hail — triggers WEA on phones) · `null` |
| `hazards.flash_flood_detection` | `string \| null` | `"RADAR INDICATED"` · `"RADAR AND GAUGE INDICATED"` · `"OBSERVED"` · `null` |
| `hazards.flash_flood_damage_threat` | `string \| null` | `"CONSIDERABLE"` · `"CATASTROPHIC"` (Flash Flood Emergency) · `null` |
| `hazards.snow_squall_impact` | `string \| null` | `"SIGNIFICANT"` · `"GENERAL"` · `null` |
| `hazards.waterspout_detection` | `string \| null` | `"POSSIBLE"` · `"RADAR INDICATED"` · `"OBSERVED"` · `null` |
| `hazards.max_wind_mph` | `number (int) \| null` | Peak wind gust in **MPH** (e.g. `60`, `70`, `80`, `115` — knots on marine/wire products are converted to MPH automatically). |
| `hazards.max_hail_in` | `number (float) \| null` | Peak hail diameter in **inches** (`0.75` penny, `1.0` quarter, `1.25` half-dollar, `1.5` ping-pong, `1.75` golf ball, `2.5` tennis ball, `2.75` baseball, `4.0` softball). |
| `hazards.pds` | `boolean` | `true` if the alert contains *"PARTICULARLY DANGEROUS SITUATION"*. |
| `hazards.emergency` | `boolean` | `true` if the alert contains *"TORNADO EMERGENCY"* or *"FLASH FLOOD EMERGENCY"*. |

### `storm_motion` Sub-Object Keys (`null` when stationary / non-convective)

> **Meteorological Note:** In raw NWS `TIME...MOT...LOC` lines, `251DEG` is the compass bearing the storm is coming **FROM** (like wind direction). To save mental math in Node-RED, `storm_motion` provides **both** `from_deg` (`251`) and `toward_deg` (`71`, `toward_compass: "ENE"`):

| Key | Type | Description |
|---|---|---|
| `from_deg` | `number (int)` | Bearing (0–359°) the storm is moving **from**. |
| `toward_deg` | `number (int)` | Bearing (0–359°) the storm is heading **toward**. |
| `toward_compass` | `string` | 16-point compass heading the storm is moving **toward** (`"N"`, `"NNE"`, `"NE"`, `"ENE"`, `"E"`, ...). |
| `speed_kt` | `number (int)` | Forward storm speed in knots. |
| `speed_mph` | `number (int)` | Forward storm speed in miles per hour. |
| `lat` / `lon` | `number \| null` | Leading centroid/point `[lat, lon]` from `TIME...MOT...LOC` (`null` on voice-only motion). |
| `track` | `number[][]` | Array of `[lat, lon]` points along the storm cell or squall line (`[]` on voice-only motion). |

---

## 6. Payload Reference: Retained `{MQTT_TOPIC}/active`

Because `nws-alerts/active` is **retained**, Node-RED receives the current state immediately upon deploying flows or reconnecting to Mosquitto.

```json
{
  "count": 2,
  "all_clear": false,
  "max_priority": 5,
  "top_eee": "TOR",
  "top_event_name": "Tornado Warning",
  "active_eees": ["TOR", "SVR"],
  "any_in_polygon": true,
  "nearest_distance_mi": 0.0,
  "max_wind_mph": 70,
  "max_hail_in": 1.75,
  "any_observed_tornado": false,
  "any_emergency_or_pds": false,
  "updated": 1798245171.44,
  "alerts": [ /* full alert objects identical to /alert */ ]
}
```

When all alerts expire or clear:

```json
{
  "count": 0,
  "all_clear": true,
  "max_priority": 0,
  "top_eee": null,
  "top_event_name": null,
  "active_eees": [],
  "any_in_polygon": false,
  "nearest_distance_mi": null,
  "max_wind_mph": null,
  "max_hail_in": null,
  "any_observed_tornado": false,
  "any_emergency_or_pds": false,
  "updated": 1798247505.01,
  "alerts": []
}
```

---

## 7. Payload Reference: `{MQTT_TOPIC}/clear` & `{MQTT_TOPIC}/status`

### `{MQTT_TOPIC}/clear` (Unretained Lifecycle End Event)

Contains the full alert object (`kind: "clear"`) **plus** four lifecycle summary fields:

| Extra Key | Type | Description |
|---|---|---|
| `clear_reason` | `string` | `"cancelled"` (NWS issued `CAN`/`EXP`/`UPG` early) or `"expired"` (clock passed `expires_at`). |
| `cleared_at` | `number (float)` | Unix timestamp when the clear event was emitted. |
| `remaining_active_count` | `number (int)` | How many *other* non-test alerts are still active right now (`0` if everything is clear). |
| `all_clear` | `boolean` | `true` when `remaining_active_count === 0` (safe to turn off storm lighting/modes!). |

### `{MQTT_TOPIC}/status` (Retained Heartbeat & LWT)

```json
{
  "status": "online",
  "updated": 1798245200.0,
  "active_count": 0,
  "sources": {
    "radio": { "enabled": true, "online": true, "frequency_mhz": "162.550" },
    "nwws":  { "enabled": true, "online": true, "last_product_ts": 1798245192.1 },
    "api":   { "enabled": true, "online": true, "last_success_ts": 1798245180.4 }
  }
}
```

`sources.radio.frequency_mhz` is a **string** (or `null` if unknown). `api.online` is `true` when the last successful NOAA API poll was under 10 minutes ago.

**Offline (Last Will) payload** — set by the broker if the dashboard disconnects unexpectedly. It contains **only** two keys (no `active_count`, no `sources`):

```json
{ "status": "offline", "updated": 1798245100.0 }
```

> **Note:** `updated` in the LWT is the time the MQTT connection was *opened*, not the time it dropped. Always check `msg.payload.status` before reading `msg.payload.sources`.

---

## 8. Node-RED Smart-Home Cookbook

Set every `mqtt in` node in Node-RED to **Output: `a parsed JSON object`**.

### Recipe 1: Whole-House Status LEDs (Zero Function Code Needed!)
Subscribe an `mqtt in` node to **`nws-alerts/active`** → connect directly to a **`switch`** node checking **`msg.payload.max_priority`**:
- `== 0` → All clear (turn accent strip off / normal warm white)
- `== 5` → Critical (`TOR`, `FFW`, `EVI`) → pulsing red
- `== 4` → High (`SVR`, `WSW`, `EHW`) → orange
- `<= 3` → Watch / Advisory → yellow or blue

Because `nws-alerts/active` is retained and re-publishes automatically when the last alert expires, your LEDs always stay in sync—even across Node-RED restarts!

> [!NOTE]
> If `MQTT_PUBLISH_RWT` or `MQTT_PROMOTE_FIRST_RWT_TO_RMT` is enabled (or `MQTT_FILTER_MODE=all`), a real weekly/monthly test (`RWT`/`RMT`, priority 3, ~15 min long) **also appears in `nws-alerts/active`** while it is active, and emits a `nws-alerts/clear` (`clear_reason: "expired"`) when it ends. To keep LEDs from turning yellow every Wednesday, check `msg.payload.active_eees` in a Function node, or filter the `alerts` array:
>
> ```javascript
> const real = msg.payload.alerts.filter(a => !['RWT','RMT','NPT','DMO'].includes(a.original_eee));
> msg.payload.max_priority = real.reduce((m, a) => Math.max(m, a.priority || 0), 0);
> return msg;
> ```

### Recipe 2: Two-Tier Proximity Response (County vs. Direct Hit on House)
In a **Function** node wired to **`nws-alerts/alert`**:

```javascript
const a = msg.payload;
if (a.is_test) return null;                 // ignore test alerts (or set MQTT_TEST_TOPIC_MODE=separate)
if (a.kind !== 'new' && !a.is_escalation) return null;

// Direct threat: house is inside the NWS storm polygon, within 5 miles of it,
// OR polygon is unavailable (radio-only offline failover for a Priority 5 warning!)
const directHit =
    a.in_polygon === true ||
    (a.distance_mi !== null && a.distance_mi <= 5.0) ||
    (a.in_polygon === null && a.priority >= 5);

if (directHit && a.priority >= 4) {
    // Output 1 → High-urgency smart-home actions (wake bedroom lights, TTS siren)
    return [msg, null];
}
// Output 2 → County-wide awareness only (chime / wall-tablet notification)
return [null, msg];
```

### Recipe 3: Physical Home Protections from IBW `hazards`
In a **Function** node wired to **`nws-alerts/alert`** (`outputs: 3`):

```javascript
const a = msg.payload;
if (a.is_test || a.kind === 'audio_ready') return null;
const h = a.hazards;

const highWindOut = (h.max_wind_mph !== null && h.max_wind_mph >= 65)
    ? { payload: { wind_mph: h.max_wind_mph, event: a.event_name } } : null;

const largeHailOut = (h.max_hail_in !== null && h.max_hail_in >= 1.0)
    ? { payload: { hail_in: h.max_hail_in, note: `Pull cars in! Hail up to ${h.max_hail_in}" expected.` } } : null;

const confirmedTornadoOut = (h.tornado_detection === 'OBSERVED' || h.emergency || h.pds)
    ? { payload: a } : null;

// Output 1: Retract patio awning / pre-charge EcoFlow/UPS
// Output 2: Phone/speaker "Move cars into garage" hail alert
// Output 3: Confirmed Tornado / PDS / Emergency maximum alarm
return [highWindOut, largeHailOut, confirmedTornadoOut];
```

### Recipe 4: Smart-Speaker TTS (`instruction`) & Playing Offline Radio `.wav`
In a **Function** node wired to **`nws-alerts/alert`** (`outputs: 2`):

```javascript
const a = msg.payload;
if (a.is_test) return null;

// Output 2: When NOAA Weather Radio finishes recording the broadcast WAV,
// send audio_url to a Cast / Sonos / Home Assistant media_player.play_media node!
if (a.kind === 'audio_ready' && a.audio_url && a.priority >= 4) {
    return [null, { payload: { media_url: a.audio_url, media_type: 'audio/wav', event: a.event_name } }];
}

// Output 1: Instant spoken TTS announcement on new alert or escalation
if ((a.kind === 'new' || a.is_escalation) && a.priority >= 4) {
    const prox = a.in_polygon ? 'Your home is inside the warning polygon.'
               : (a.distance_mi !== null ? `Storm polygon is ${a.distance_mi} miles away.` : '');
    const action = a.instruction || a.headline || '';
    const speech = `${a.is_escalation ? 'Escalated Weather Alert: ' : 'Weather Alert: '}`
                 + `${a.event_name}. ${prox} ${action}`.replace(/\s+/g, ' ').trim();
    return [{ payload: speech }, null];
}
return null;
```

### Recipe 5: Safe "All-Clear" Reset Using `nws-alerts/clear`
If a Severe Thunderstorm Warning and a Tornado Warning overlap, you don't want the first one expiring to turn off your storm lights while the second warning is still active! Subscribe to **`nws-alerts/clear`**:

```javascript
// Fires whenever an individual warning is cancelled by NWS or expires
if (['RWT','RMT'].includes(msg.payload.original_eee)) return null; // ignore weekly/monthly test endings
if (msg.payload.all_clear === true) {
    // Zero active warnings remain — safe to restore normal house state!
    return { payload: 'restore_normal_mode', cleared_event: msg.payload.event_name };
}
return null;
```

### Recipe 6: Automated Weekly (`RWT`) & Monthly (`RMT`) Homelab / Sounding-Device Checks
NWS Weather Forecast Offices broadcast a `Required Weekly Test` (`RWT`) every Wednesday between 11 AM and Noon (and automatically postpone it if real severe weather threatens—making it a natural, fair-weather homelab test clock!), while never originating broadcast `RMT`s on NOAA Weather Radio.

1. In **`/admin` → Integrations (MQTT) → Advanced Options**, enable:
   - **Publish Weekly/Monthly Broadcast Tests (`RWT` / `RMT`) to MQTT** (`MQTT_PUBLISH_RWT`)
   - **Impose 1st `RWT` of Each Month as `RMT` Over MQTT** (`MQTT_PROMOTE_FIRST_RWT_TO_RMT`)
2. Wire `nws-alerts/alert` into a **Function** (or `switch`) node:

```javascript
const a = msg.payload;
if (a.kind !== 'new') return null;   // trigger once per test broadcast (ignore audio_ready/update)
// a.is_test === 1 means it came from the dashboard "Send test alert" button;
// a.promoted_to_rmt === true means a real over-the-air RWT was promoted.

if (a.eee === 'RMT') {
    // Output 1: 1st Wednesday of the month (promoted from RWT → RMT, or manual RMT test)
    // Run full monthly checks: fire-alarm / siren sounders, strobes, UPS self-test!
    return [msg, null];
}
if (a.eee === 'RWT') {
    // Output 2: Weeks 2–5 of the month
    // Run quiet weekly homelab pipeline & sensor health check!
    return [null, msg];
}
return null;
```
*(Need to re-test your monthly flow mid-month? Either send a `RMT` test from **Send test alert**, or click **Reset Monthly RMT Latch** under **Admin → Integrations (MQTT) → Advanced Options** so the next over-the-air `RWT` promotes again.)*

---

## 9. Testing End-to-End Automations with the Smart-Home Simulator

Click **Send test alert** on the dashboard to open the **Test Alert & Smart-Home Simulator**. Every synthetic alert is unmistakably labeled **`[TEST]`** (`is_test: 1`) while populating realistic NWS warning text, `TIME...MOT...LOC` vectors, and Impact-Based Warning `hazards` tags so you can verify high-consequence Node-RED flows safely:

1. **Tactical Scenario Presets & Custom IBW / Motion Controls**:
   - **Tornado Scenarios**: *TOR Radar-Indicated*, *TOR Confirmed (LEO / Storm Spotter)* (`tornado_detection: "OBSERVED"`), *TOR PDS Confirmed* (`tornado_damage_threat: "CONSIDERABLE"`, `pds: true`), *TOR Emergency* (`tornado_damage_threat: "CATASTROPHIC"`, `pds: true`, `emergency: true`), and *TOR Near-Miss (~3.5 mi)*.
   - **Polygon Proximity Modes (`LOCATION`)**:
     - **Direct Hit (`inside`)** → `in_polygon: true`, `distance_mi: 0.0` (tests equipment auto-shutdowns & shelter-in-place triggers).
     - **Near Miss (`near`)** → `in_polygon: false`, `distance_mi ≈ 3.5` (tests 5-mile buffer alerts without tripping direct-hit shutdowns).
     - **Distant in County (`far`)** → `in_polygon: false`, `distance_mi ≈ 15.4` (verifies county-only awareness doesn't false-trip house shutdowns).
     - **No Polygon (`none`)** → `has_geometry: false`, `in_polygon: null` (tests county-wide advisories & offline SAME radio-only failover).
   - **Storm Motion & Spotter Attribution**: Pick any 16-point compass heading (`toward_compass`, `toward_deg`, meteorological `from_deg`, `speed_mph`, `speed_kt`, and upstream cell `[lat, lon]`) plus source attribution (*Law Enforcement & Storm Spotters*, *Emergency Management*, *Doppler Radar*, *Broadcast Media*, etc.).
2. **Full Lifecycle Testing (`NEW` → `Escalate / Update` → `End (MQTT Clear)`)**:
   - Once a test alert is active on the dashboard, click **`Escalate / Update`** right on the card (or choose `CON` in the modal) to upgrade e.g. `RADAR INDICATED` → `OBSERVED` (`PDS`) in place—emitting `kind: "update"` with `is_escalation: true` and `update_count: 1`.
   - Click **`End (MQTT Clear)`** on the active test card (or choose `CAN` in the modal) to cancel it early and emit `{MQTT_TOPIC}/clear` (`clear_reason: "cancelled"`) so you can verify your Node-RED recovery / power-restore flows.
   - Need to test stateful flows wired to retained `{MQTT_TOPIC}/active` (such as LED strips or Home Assistant sensors checking `any_observed_tornado` and `any_in_polygon`)? Check **Also include in retained MQTT `{topic}/active` rollup while active** in the simulator; ending or deleting the test alert immediately refreshes `{MQTT_TOPIC}/active` back to normal.
3. **Tip for Node-RED `is_test` Guards**:
   - Recipes 2–4 above include `if (a.is_test) return null;` so casual test clicks don't wake the house at 2 AM. When running a live drill against a specific Function node, either route tests to `nws-alerts/test` (`MQTT_TEST_TOPIC_MODE=separate`) with a parallel test input node wired into your flow, or use a Node-RED flow variable (`if (a.is_test && !flow.get('drill_mode')) return null;`).
