# NWS Alert Dashboard

A self-hosted National Weather Service alert monitor with **three independent alert sources**, cross-source deduplication, offline polygon maps, an integrated **Admin Panel**, **Local + OIDC Single Sign-On**, **offline LAN Whisper radio transcription**, and **Node-RED / Home Assistant smart-home MQTT**, all in one Docker container.

| Source | Transport | Latency | Works offline? | Needs |
|---|---|---|---|---|
| **NWWS-OI** | XMPP push from the NWS Weather Wire Service | seconds | no | [free NWS credentials](https://www.weather.gov/nwws/) |
| **NOAA Weather Radio** | RTL-SDR receiving NWR broadcasts (SAME/EAS decode + optional LAN Whisper STT) | seconds | **yes** | ~$30 RTL-SDR dongle |
| **NOAA REST API** | api.weather.gov polling | ≤ poll interval | no | nothing |

The same warning usually arrives on all three. The **ingest core** dedups them (VTEC event tracking plus SAME county/time heuristics), notifies **exactly once** via whichever source delivered first, and folds the richer details (headline, full text, storm polygon, Impact-Based Warning hazard tags, and storm motion) into one canonical alert record as they land. You get the alert as soon as the fastest source delivers it.

**If your internet goes down, the radio path keeps working.** Alerts are decoded off the air immediately from the SAME burst, the broadcast audio is recorded to `.wav`, maps fall back to locally cached county boundaries, and an optional **local LAN Whisper STT** hook transcribes the spoken broadcast and extracts wind speeds, hail sizes, tornado confirmation, and storm motion with zero cloud dependency.

Push notifications still travel over your network, so a phone only receives them while it is on the same LAN as the container, and many phones drop a Wi-Fi network once they detect it has no internet. If you are counting on the radio path during an outage, pin a device to the local network, run local Node-RED / Home Assistant MQTT automations on your LAN, or watch the dashboard directly—and always keep a battery-backed weather radio as your primary life-safety backstop.

> [!WARNING]
> **Unofficial project. Not affiliated with, endorsed by, or supported by NOAA or the National Weather Service.**
> Treat it as a *supplementary* monitor, **never your only source of life-safety warnings.** Software, hardware, radio reception, and network links can and do fail, delay, drop, or misreport alerts. Provided **with no warranty**. See [Disclaimer](#disclaimer) and [LICENSE](LICENSE).

---

## What's New in This Fork

- **Authentication & OIDC Single Sign-On**: Built-in local accounts (Argon2id password hashing, hashed server-side sessions, CSRF protection, sliding-window login rate limiting) alongside full **OpenID Connect (OIDC) SSO** with PKCE (`S256`) for Authentik, Authelia, Pocket ID, Keycloak, Zitadel, Okta, and more. Public read-only dashboard by default (`AUTH_REQUIRE_LOGIN=false`) with admin-gated controls, or full private mode (`AUTH_REQUIRE_LOGIN=true`).
- **6-Tab Live Admin Panel (`/admin`)**: Manage branding, default theme, radar, maps, retention, an interactive **Event Notification & Priority Routing Matrix**, API/NWWS/Radio sources, MQTT connection & advanced event filters, OIDC/local users, and dismissed alerts directly in the browser—with encrypted secret storage and dirty-only saves that never clobber untouched `.env` variables.
- **In-Depth Test Alert & Smart-Home Simulator + Main-Screen Dismiss/Delete**: Inject, escalate in place (`CON`), or cancel (`CAN` → `{MQTT_TOPIC}/clear`) realistic `[TEST]` alerts for **any NWS event code** (`TOR`, `SVR`, `FFW`, `SQW`, `EWW`, etc.) with 1-click tactical presets (e.g. *PDS Confirmed Tornado via Law Enforcement & Storm Spotters*, *Tornado Emergency*, *Near-Miss ~3.5 mi*, *Destructive 85 mph / Baseball Hail Supercell*, *Flash Flood Emergency*), configurable **polygon proximity around `LOCATION`** (`in_polygon: true`, near-miss `~3.5 mi`, distant `~15 mi`, or county-only `null`), full IBW hazard tags, 16-point storm motion vectors, optional retained `/active` inclusion, and a **dashboard-only dry-run toggle**. Signed-in admins can soft-dismiss active alerts (and restore them later) or permanently delete expired/test alerts and their audio/map files from the main screen.
- **ADA / WCAG 2.1 AA & AAA Color Themes**: Accessible header theme picker with **Auto**, **Dark**, **Light**, **Rose (Pink Dark)**, **Sakura (Pink Light)**, **Ocean**, and **High Contrast (WCAG AAA)** palettes, household `SITE_DEFAULT_THEME` config, `:focus-visible` keyboard outlines, and `prefers-reduced-motion` support.
- **Offline Radio LAN Whisper STT & NWS Voice Hazard Parser**: Optional local LAN transcription (`wyoming-faster-whisper` TCP or OpenAI-compatible Whisper HTTP) on recorded NOAA Weather Radio `.wav` files, paired with an NWS standardized voice phraseology parser that extracts spoken wind gusts, official NWS hail coin/ball sizes, radar-indicated vs. confirmed tornado status, PDS/Emergency wording, and storm motion when internet feeds are offline.
- **Smart-Home & Node-RED MQTT Upgrade ([`MQTT.md`](MQTT.md))**: 100% backwards-compatible `/alert` and retained `/active` topics enriched with home point-in-polygon (`in_polygon`, `distance_mi`, `distance_km`), Impact-Based Warning `hazards`, `storm_motion` vectors, TTS-ready `instruction`/`transcript`, `map_url`/`audio_url` (`audio_ready` events), `/active` top-level rollups, deterministic `/clear` (`cancelled` and natural `expired`), retained `/status` heartbeat + LWT, TLS support, independent **Advanced MQTT Event Filtering**, and **Monthly `RWT → RMT` Promotion** (imposes the 1st real NWS weekly test of each month as `eee="RMT"` over MQTT for automated monthly homelab/sounder checks while weeks 2–5 stay `RWT`).
- **Hardened NWWS-OI XMPP Failover**: Disables `slixmpp` Direct TLS probing on port 5222 for clean STARTTLS handshakes, adds a fast TCP pre-flight check before connecting so silently-dropping NWS servers rotate in seconds instead of hanging, enforces an XMPP/MUC join handshake watchdog, and resets reconnect backoff after healthy sessions.
- **Smart Live Radio Bar**: Automatically hides the Live Radio player (and returns `503` on `/stream` rather than blocking worker threads) whenever no RTL-SDR audio stream is actively flowing.

---

## Screenshots

| Dark theme | Light theme |
|---|---|
| ![Dashboard, dark theme](docs/desktop_dark.png) | ![Dashboard, light theme](docs/desktop_light.png) |

| Mobile push notification | Installed PWA |
|---|---|
| ![Push notification on a phone](docs/mobile_notification.png) | ![Installed PWA on a phone](docs/mobile_pwa.png) |

---

## Features

- **Web dashboard** (PWA): live-updating (SSE) active and historical alerts with source badges (`RADIO` / `NWWS` / `API` / `TEST`), full alert text, broadcast recordings, an auto-detecting live radio stream, searchable history, and interactive Leaflet maps served from a **local tile cache**. Seven WCAG-verified theme choices plus per-source health chips.
- **Animated radar**: per-alert maps overlay time-correct NEXRAD radar for precip/convective events, looping across the event while it's active and replaying its timeframe afterward, with a pin marking your location. Online enrichment only; offline notification maps remain untouched.
- **Alert updates & escalations**: in-place NWS revisions (reworded text, tightened polygon, raised severity, or upgraded IBW hazard tags like `RADAR INDICATED` → `OBSERVED`) update the alert in place with an **UPDATED** badge and collapsed revision history, with configurable re-notification on escalation (`RENOTIFY_ON_UPDATE`).
- **Broad event coverage**: all SAME/EAS codes plus common non-EAS advisories (excessive heat, extreme cold, red flag, dense fog, wind, marine, and more) that arrive via API or NWWS. See [`EVENTS.md`](EVENTS.md) and customize per-event routing in `/admin` → **Notifications & Routing**.
- **Alert maps**: per-alert PNGs rendered offline (Pillow over cached OSM tiles) and attached to notifications, showing the storm polygon when available and county/zone boundaries otherwise.
- **Notifications** via [Apprise](https://github.com/caronc/apprise): ntfy (with per-event priority and topic routing), Discord, Telegram, Pushover, email, and ~80 other services, plus browser Web Push with per-device priority or custom event filters.
- **Smart-home MQTT** for Node-RED and Home Assistant with independent event filtering, home-in-polygon proximity, IBW hazards, storm motion, rollups, and lifecycle `/clear` events (see [`MQTT.md`](MQTT.md)).
- **Location auto-setup**: set `LOCATION=lat,lon` and the county SAME code, UGC zones, and radio frequency scan list are derived automatically.
- **Resilient operations**: frequency rotation with silence detection and primary failback, rolling audio recorder, Uptime Kuma push heartbeat, and automated retention cleanup.

---

## Requirements

Docker and Docker Compose on **linux/amd64** or **linux/arm64**. The image builds natively on both (x86 servers, Raspberry Pi 4/5 64-bit, ARM VPS, Apple silicon).

32-bit ARM (`armhf` / `armv7l`, e.g. 32-bit Raspberry Pi OS) is **not** supported because NumPy and Pillow do not publish 32-bit ARM wheels. Use a 64-bit OS (`uname -m` → `aarch64`).

To cross-build on a faster x86 machine for a Pi:

```bash
docker buildx build --platform linux/arm64 -t nwsalertdashboard:arm64 .
```

### Windows

Docker Desktop (WSL2 backend) runs the internet-only setup (NWWS-OI + REST API) with no compose changes:

- **Clone inside the WSL2 filesystem, not `C:\`.** SQLite WAL mode requires POSIX file locking that is unreliable over `/mnt/c`. Keep the repository under e.g. `\\wsl$\Ubuntu\home\you\NWS-Alert-Dashboard`.
- **Line endings.** Ensure LF line endings on `scripts/*.sh` (`.gitattributes` enforces LF on fresh clones).
- **RTL-SDR on Windows** requires bridging USB into WSL2's `docker-desktop` distro via [usbipd-win](https://github.com/dorssel/usbipd-win) across every reboot/replug and is untested; a dedicated Linux host or Raspberry Pi is strongly recommended for the VHF radio path, or set `RADIO_ENABLED=false` on Windows.

---

## Quick Start (No SDR Needed)

```bash
git clone https://github.com/arkhunter623/NWS-Alert-Dashboard.git
cd NWS-Alert-Dashboard
cp .env.example .env
# Optional: set LOCATION=lat,lon, API_USER_AGENT contact email, and RADIO_ENABLED=false in .env
# (almost everything else can also be configured live in the /admin UI!)
docker compose up -d --build
```

1. Open `http://host:8082/setup` (or click **Setup Admin** in the header) to create your initial administrator account.
2. Open **Admin** (`/admin`) to configure notification targets (ntfy / Apprise), MQTT, themes, or OIDC Single Sign-On.
3. Back on the main dashboard, click **Send test alert** to open the **Test Alert & Smart-Home Simulator**—pick a tactical scenario (such as a *PDS Confirmed Tornado via LEO & Storm Spotters* with `in_polygon: true` and storm direction/speed), escalate an active test card in place, or send an early `End (MQTT Clear)` to test your Node-RED automations end to end!

---

## Adding the Radio Source (+ Optional Offline LAN Whisper STT)

1. Plug in an RTL-SDR dongle (RTL2832U) on a Linux host and confirm it appears: `lsusb | grep -i rtl`.
2. Copy the override file to pass the USB bus into the container (survives USB replug/reboot renumbering):
   ```bash
   cp compose.override.example.yaml compose.override.yaml
   ```
3. Set `RADIO_ENABLED=true` in `.env` (or **Admin → Sources**). Leave `RADIO_FREQUENCY` blank to auto-scan NWR channels derived from `LOCATION`, or enter your local transmitter frequency ([NWR station search](https://www.weather.gov/nwr/station_search)).
4. Rebuild/recreate:
   ```bash
   docker compose up -d --build --force-recreate
   ```

Reception notes: keep `RADIO_SQUELCH=0` (squelch can clip SAME bursts) and calibrate `RADIO_PPM` with `rtl_test -p` if needed. The Dockerfile pins Debian bullseye's `rtl-sdr 0.6.0-3` across `amd64`/`arm64` because the newer 2.0.2 fork silently ignores `-E deemp` FM de-emphasis.

### Optional: 100% Offline Local LAN Whisper Transcription

Digital SAME radio headers only encode event code, counties, and duration—spoken storm details (wind gusts, hail size, confirmed tornado vs. radar-indicated, storm motion) only exist in the voice broadcast. To extract them offline over your LAN:

1. Point **Admin → Sources → Offline Radio LAN Speech-to-Text** at an existing Home Assistant `wyoming-whisper` server (TCP port `10300`) or local OpenAI-compatible Whisper HTTP endpoint (`/v1/audio/transcriptions`), **or** add a companion container to `compose.override.yaml`:
   ```yaml
   services:
     wyoming-whisper:
       image: rhasspy/wyoming-whisper:latest
       container_name: wyoming-whisper
       restart: unless-stopped
       command: --model base.en --language en
       volumes:
         - ./whisper-data:/data
   ```
2. Check **Enable Local LAN Whisper Transcription** in **Admin → Sources** and click **Save Settings**.

---

## Adding NWWS-OI

1. [Request free NWWS-OI credentials](https://www.weather.gov/nwws/).
2. Set `NWWS_ENABLED=true`, `NWWS_USER`, and `NWWS_PASS` in `.env` or **Admin → Sources** (then restart the container if enabling `NWWS_ENABLED` for the first time).

The client alternates between the College Park and Boulder NWWS XMPP servers, runs a fast TCP pre-flight check (`NWWS_CONNECT_TIMEOUT`) and STARTTLS/MUC handshake watchdog so dead endpoints fail over within seconds, and maintains XEP-0199 keepalive pings. While NWWS-OI is healthy, REST polling relaxes to `API_POLL_SECS`; if NWWS-OI drops, polling tightens to `API_POLL_SECS_DEGRADED` automatically.

---

## Node-RED & Home Assistant (MQTT)

Enable MQTT in `.env` or **Admin → Integrations (MQTT)**. See **[`MQTT.md`](MQTT.md)** for the full payload schema, 3-tier offline failover table, and copy-pasteable Node-RED flows.

| Topic | Retained? | Purpose |
|---|---|---|
| `{MQTT_TOPIC}/alert` | No | Event stream (`kind`: `"new"`, `"audio_ready"`, `"update"`) with proximity (`in_polygon`, `distance_mi`), IBW `hazards` (`max_wind_mph`, `max_hail_in`, `tornado_detection`, `pds`, `emergency`), `storm_motion`, TTS `instruction`/`transcript`, and `map_url`/`audio_url`. |
| `{MQTT_TOPIC}/active` | **Yes** | Active non-test alerts summary plus top-level rollups (`all_clear`, `max_priority`, `top_eee`, `active_eees`, `any_in_polygon`, `nearest_distance_mi`, `max_wind_mph`, `max_hail_in`, `any_observed_tornado`). |
| `{MQTT_TOPIC}/clear` | No | Deterministic end-of-alert event fired once when an alert is cancelled by NWS (`clear_reason: "cancelled"`) or naturally passes `expires_at` (`clear_reason: "expired"`), including `all_clear`. |
| `{MQTT_TOPIC}/status` | **Yes** | Online/offline LWT heartbeat and per-source health (`radio`, `nwws`, `api`). |
| `{MQTT_TOPIC}/test` | No | Dedicated target for dashboard test alerts when `MQTT_TEST_TOPIC_MODE=separate`. |

Expand **Advanced Options — Event Filtering & Topic Controls** under **Admin → Integrations (MQTT)** to customize which events publish over MQTT (`all_nontest` default, `all`, `follow_notify`, `min_priority_3/4/5`, or `custom` per-event checkboxes) independently of your phone notification allowlist.

Example Home Assistant trigger:

```yaml
automation:
  - trigger:
      platform: mqtt
      topic: nws-alerts/alert
    condition: "{{ trigger.payload_json.priority >= 4 and not trigger.payload_json.is_test }}"
    action:
      service: notify.everyone
      data:
        title: "{{ trigger.payload_json.event_name }}"
        message: "{{ trigger.payload_json.instruction or trigger.payload_json.headline }}"
```

---

## ntfy on Android

Every alert is assigned a priority (`1–5`) from the **Event Notification & Priority Routing Matrix** (`NOTIFY_PRIORITY_*_CODES`), which maps onto Android notification channels in the [ntfy](https://ntfy.sh/) app:

- **Priority 5 (Critical — Tornado Warning, Flash Flood, Evacuation)** can pop up, sound an alarm, and **override Do Not Disturb**.
- **Priority 4 / 3** ring or buzz normally.
- **Low-priority advisories** can deliver silently, or route to dedicated topics via `NTFY_PRIORITY_*_TOPIC`.

---

## Configuration

Settings can be configured in `.env` (see [`.env.example`](.env.example)) **or live in the `/admin` panel** (`SQLite settings → .env → default` precedence):

| Variable | Default | What it does |
|---|---|---|
| `LOCATION` | none | Home `lat,lon`. Auto-derives county SAME code, UGC zones, map home pin, polygon distance, and radio scan list. |
| `SITE_TITLE` / `SITE_SUBTITLE` / `SITE_FOOTER` | auto | Dashboard branding; subtitle auto-fills from `LOCATION` when blank. |
| `SITE_DEFAULT_THEME` | `auto` | Default WCAG-verified theme: `auto`, `dark`, `light`, `rose` (Pink Dark), `sakura` (Pink Light), `ocean`, or `high-contrast`. |
| `RADIO_ENABLED` | `true` | Enable the NOAA Weather Radio (RTL-SDR) pipeline. |
| `RADIO_FREQUENCY` | scan | Primary NWR frequency in MHz (`162.400–162.550`); blank scans derived channels. |
| `RADIO_STT_ENABLED` | `false` | Transcribe recorded radio `.wav` audio over LAN (`wyoming` TCP or `openai_http`) and parse spoken hazards. |
| `NWWS_ENABLED` | `false` | Enable NWWS-OI XMPP push (`NWWS_USER`, `NWWS_PASS`, `NWWS_CONNECT_TIMEOUT`). |
| `API_ENABLED` | `true` | Enable `api.weather.gov` polling (`API_ZONES`, `API_POLL_SECS`, `API_USER_AGENT`). |
| `FILTER_SAME_CODES` / `FILTER_ZONES` | from `LOCATION` | Geographic county (`PSSCCC`) and forecast-zone (`UGC`) filters. |
| `NTFY_URL` / `NTFY_USER` / `NTFY_PASS` | none | ntfy server shortcut with per-priority topic routing. |
| `NOTIFY_URLS` | none | Space-separated Apprise URLs (Discord, Telegram, Pushover, email, …). |
| `NOTIFY_EVENT_CODES` | see example | Event codes allowed to send phone/Apprise/Web Push notifications. |
| `NOTIFY_PRIORITY_{5,4,3}_CODES` | built-in | Event codes mapped to each priority tier (`5` Critical, `4` High, `3` Moderate). |
| `RENOTIFY_ON_UPDATE` | `escalation` | Re-notify on in-place revisions: `off`, `escalation` (severity/IBW rise, PDS, Emergency), or `all`. |
| `MQTT_ENABLED` | `false` | Publish alert JSON to MQTT (`MQTT_HOST`, `MQTT_PORT`, `MQTT_TLS`, `MQTT_TOPIC`). |
| `MQTT_FILTER_MODE` | `all_nontest` | Independent MQTT event filter (`all_nontest`, `all`, `follow_notify`, `min_priority_3/4/5`, `custom`). |
| `MQTT_PUBLISH_RWT` / `MQTT_PROMOTE_FIRST_RWT_TO_RMT` | `false` | Allow real NWS `RWT`/`RMT` broadcasts onto MQTT (while phones stay silent) and promote the 1st `RWT` of each local calendar month (`SITE_TIMEZONE`) to `RMT` for monthly homelab/sounder tests. |
| `MQTT_TEST_TOPIC_MODE` | `normal` | Route dashboard test alerts on MQTT: `normal` (`/alert`), `separate` (`/test`), or `off`. |
| `MAP_ENABLED` / `RADAR_ENABLED` | `true` | Offline PNG polygon map renderer and animated dashboard NEXRAD radar overlay. |
| `WEB_PUSH_ENABLED` | `true` | Enable browser Web Push controls (`PUSH_VAPID_EMAIL`). |
| `AUTH_REQUIRE_LOGIN` | `false` | `false` = public read-only view + admin login for management; `true` = login required for entire app. |
| `OIDC_ENABLED` | `false` | Enable OIDC Single Sign-On (`OIDC_ISSUER_URL`, `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET`, `OIDC_ADMIN_GROUP`). |
| `PUBLIC_BASE_URL` | none | External URL (e.g. `https://nwsalerts.example.com`) for OIDC callbacks and full MQTT media URLs. |

### Authentication, Admin Panel & Security Architecture

By default (`AUTH_REQUIRE_LOGIN=false`), the main alert view stays **publicly readable** (zero friction on wall tablets and family phones), while all **management endpoints and UI controls** (`/admin`, configurable **Send Test Alert**, **Dismiss**, and **Delete**) require an authenticated administrator session:

- **Local Authentication (`scripts/auth.py`)**:
  - Passwords require at least 12 characters and are hashed using **Argon2id** (`m=64 MiB, t=3, p=4`, RFC 9106 PHC format) with constant-time dummy-hash verification on unknown accounts to prevent username enumeration.
  - Server-side sessions in SQLite store **only `SHA-256(session_token)`** (never raw cookie tokens), paired with `HttpOnly`, `SameSite=Lax`, `Secure` (over HTTPS) cookies, per-session 256-bit CSRF tokens (`X-CSRF-Token`), and automatic revocation of other sessions when a password changes.
  - Pre-auth `/login` and `/setup` forms use HMAC-SHA256 double-submit CSRF tokens bound to a short-lived `HttpOnly` cookie, plus persisted sliding-window brute-force rate limiting (`429 Too Many Requests` + `Retry-After`).
  - **First-run bootstrap**: When no users exist and OIDC is off, visit `/setup` once to create the initial local admin (after which `/setup` permanently locks), seed `AUTH_ADMIN_USER` + `AUTH_ADMIN_PASS` in `.env`, or run `docker exec -it nwsalertdashboard python3 /app/scripts/auth.py create-admin <username>` (and `reset-password <username>` for CLI recovery).
- **OpenID Connect (OIDC) SSO (`scripts/oidc.py`)**:
  - Works with Authentik, Authelia, Pocket ID, Keycloak, Zitadel, Okta, etc. via `.well-known/openid-configuration` discovery, Authorization Code flow + **PKCE (`S256`)**, browser-bound `state` cookie (anti-Login-CSRF), `nonce` verification, asymmetric JWKS verification (`RS*`, `PS*`, `ES*`, `EdDSA`), `/userinfo` enrichment, and optional `OIDC_ADMIN_GROUP` role mapping.
  - Register `https://<your-host>/auth/oidc/callback` in your Identity Provider (and set `TRUST_PROXY=1` behind a trusted reverse proxy or set `PUBLIC_BASE_URL`).
- **Admin Panel & Secret Storage (`scripts/settings.py`, `scripts/admin_schema.py`)**:
  - Runtime settings configured under `/admin` follow precedence **`SQLite settings` → `.env` → default** with `/tmp/settings_updated` cross-daemon cache invalidation.
  - Only settings explicitly changed in `/admin` are written to SQLite; untouched `.env` variables remain driven by `.env`.
  - Stored credentials (`NWWS_PASS`, `NTFY_PASS`, `MQTT_PASS`, `NOTIFY_URLS`, `OIDC_CLIENT_SECRET`, `RADIO_STT_HTTP_KEY`) are encrypted at rest with **Fernet** (`AES-128-CBC` + `HMAC-SHA256`) using an auto-generated `0600` `/alerts/secret.key`.
- **Private Dashboard Mode**: Set `AUTH_REQUIRE_LOGIN=true` (in `.env` or **Admin → Auth & Users**) to require sign-in before viewing any alerts, maps, SSE streams, or audio.
- **Web Push Enrollment**: If the dashboard is public (`AUTH_REQUIRE_LOGIN=false`) and you want to restrict *new* browser Web Push enrollments to your LAN, restrict `POST /push/subscribe` and `POST /push/unsubscribe` by IP at your reverse proxy (leaving `/push/vapid-public-key` and `/push/info` reachable).

### Upgrading an Existing `.env`-Only Instance

Upgrading from an upstream `.env`-only `nws-alert-dashboard` deployment is **in-place and non-destructive**:

1. **Back up your data volume** (optional safety snapshot):
   ```bash
   cp -a ./alerts ./alerts.backup-$(date +%Y%m%d)
   ```
2. **Keep your existing `.env`, `./alerts`, and `./recordings` mounts** and rebuild:
   ```bash
   docker compose up -d --build --force-recreate
   ```
3. **What migrates automatically on boot**:
   - `alerts.db` keeps all historical alerts, `.wav` recordings, `.png` maps, and cached OSM tiles/zones, adding new columns idempotently (`hazards`, `storm_motion`, `is_escalation`, `mqtt_notified`, `mqtt_cleared`—pre-existing expired alerts are marked cleared so they don't emit `/clear` events).
   - Existing `/alerts/vapid_private.pem` & `push_subscriptions` stay intact—already-subscribed phones and browsers continue receiving Web Push notifications without re-enrolling.
   - All existing `.env` settings continue to work as-is (`ENV` badge in `/admin`). Saving a change in `/admin` only overrides the specific field(s) you edited.
4. **Claim your Admin account**: Visit `https://<your-host>/setup` (or click **Setup Admin** in the header) to create your admin login, then optionally configure OIDC SSO under `/admin` → **Auth & Users**. *(Note: if you previously used nginx `deny all` blocks on `/api/test-alert` or `/api/alerts/.../dismiss`, remove or relax them if you want signed-in admins to use those buttons remotely—both endpoints now enforce server-side admin authentication + CSRF.)*

---

## Architecture

```
RADIO: rtl_fm → recorder.py → multimon-ng → dsame3 → notify.py ──┐
         └─► process_alert.py (.wav) → radio_stt.py (LAN Whisper)┼─► hazards.py
NWWS:  nwws_client.py (slixmpp STARTTLS/watchdog) → nwws_parse.py┼─► ingest.py ──► SQLite (WAL)
API:   api_poller.py (alerts/active + dynamic zones) → nws_api.py┘        │
                                                                          ├─► notifier.py (Apprise + maps.py PNG)
                                                                          ├─► push.py (Web Push)
                                                                          └─► mqtt_pub.py (/alert /active /clear /status)
web.py (Flask/Waitress: SSE, templates/static, /admin, /tiles) ◄── auth.py + oidc.py + settings.py
map_cache.py (startup: county/zone GeoJSON + regional OSM tiles → /alerts/mapdata)
```

---

## Testing

```bash
# Core cross-source dedup matrix & NWWS text parser suites
docker exec nwsalertdashboard python3 /app/scripts/tests/test_dedup.py
docker exec nwsalertdashboard python3 /app/scripts/tests/test_nwws_parse.py

# Encrypted settings, Argon2id local auth, sessions/CSRF/rate-limit, and OIDC PKCE/JWKS suite
docker exec nwsalertdashboard python3 /app/scripts/tests/test_auth_settings.py

# Admin schema/lockout guards, custom test alerts, delete/restore, and WCAG 2.1 CSS contrast audit
docker exec nwsalertdashboard python3 /app/scripts/tests/test_admin_phase34.py

# IBW hazard & motion parsers, loopback Wyoming TCP Whisper STT, polygon proximity, and MQTT suite
docker exec nwsalertdashboard python3 /app/scripts/tests/test_mqtt_phase5.py

# Full radio-path E2E: synthesizes a SAME weekly test through recorder → multimon-ng → dsame3 → notify
docker exec -e NTFY_TOPIC_DEFAULT=nws-test nwsalertdashboard \
  bash /app/scripts/tests/test_inject.sh

# Replay archived NWS text products through the NWWS ingest path
docker exec nwsalertdashboard python3 /app/scripts/nwws_client.py \
  --replay /app/scripts/tests/fixtures/TORDTX.txt --log-only
```

---

## Notes

- **ntfy map attachments** require `attachment-cache-dir` in your ntfy server config; without it the dashboard automatically falls back to text-only notifications.
- **MQTT & Node-RED / Home Assistant**: see [`MQTT.md`](MQTT.md) for the complete topic map, Impact-Based Warning hazard fields, offline radio STT failover, and Node-RED smart-home recipes.
- The OSM tile cache is a small one-time regional fetch (roughly 10 to 15 MB, throttled) consistent with the [OSM tile usage policy](https://operations.osmfoundation.org/policies/tiles/). Point `MAP_TILE_URL` at another provider or a self-hosted tile server if you need more.
- `api.weather.gov` requires a contact address in `API_USER_AGENT`.

---

## Disclaimer

This software is an independent, hobbyist project. It is **not** affiliated with, endorsed by, or supported by NOAA, the National Weather Service, or any government agency.

- **Not a primary warning source.** Use it to *supplement* official life-safety channels, never to replace them: NOAA Weather Radio, Wireless Emergency Alerts (WEA), outdoor sirens, TV and radio broadcasts, and the official [weather.gov](https://www.weather.gov/).
- **No guarantee of accuracy, completeness, or timeliness.** Alerts may be missed, delayed, duplicated, mis-prioritized, or rendered incorrectly. Radio reception depends on hardware, antenna, terrain, and transmitter status; the push and poll sources depend on third-party availability.
- **No warranty.** As stated in the [GPLv3 LICENSE](LICENSE), the software is provided "as is", without warranty of any kind. You assume all risk for how you deploy it and what you rely on it for.
- **Your responsibility:** comply with the terms of each data source you enable, including the [NWWS-OI](https://www.weather.gov/nwws/) usage guidelines, the [api.weather.gov](https://www.weather.gov/documentation/services-web-api) terms, and the [OpenStreetMap tile usage policy](https://operations.osmfoundation.org/policies/tiles/).

---

## Acknowledgements

Forked from and built upon **[Rob Wolff's NWS Alert Dashboard](https://github.com/robwolff3/NWS-Alert-Dashboard)**, along with excellent open-source projects:

- **[dsame3](https://github.com/jamieden/dsame3)** handles SAME/EAS message decoding (cloned and patched at build time).
- **[multimon-ng](https://github.com/EliasOenal/multimon-ng)** performs SAME/AFSK demodulation from the FM audio stream.
- **[rtl-sdr](https://osmocom.org/projects/rtl-sdr/wiki)** (Osmocom) provides the RTL2832U SDR tools, including `rtl_fm`.
- **[wyoming-whisper](https://github.com/rhasspy/wyoming-whisper)** / **Faster-Whisper** powers optional offline LAN radio voice transcription.
- **[slixmpp](https://slixmpp.readthedocs.io/)** is the XMPP client for the NWWS-OI feed.
- **[Apprise](https://github.com/caronc/apprise)** fans notifications out to dozens of services.
- **[Leaflet](https://leafletjs.com/)** renders interactive web maps over **[OpenStreetMap](https://www.openstreetmap.org/copyright)** base tiles (© OpenStreetMap contributors, [ODbL](https://opendatacommons.org/licenses/odbl/)).
- The Python stack: **[Pillow](https://python-pillow.org/)**, **[Flask](https://flask.palletsprojects.com/)**, **[waitress](https://github.com/Pylons/waitress)**, **[pywebpush](https://github.com/web-push-libs/pywebpush)**, **[paho-mqtt](https://github.com/eclipse/paho.mqtt.python)**, **[argon2-cffi](https://github.com/hynek/argon2-cffi)**, **[Authlib](https://github.com/lepture/authlib)**, and **[cryptography](https://cryptography.io/)**.

Alert data comes from the **U.S. National Weather Service and NOAA**: [api.weather.gov](https://www.weather.gov/documentation/services-web-api), the [NWWS-OI](https://www.weather.gov/nwws/) feed, and NOAA Weather Radio broadcasts. NWS products are public-domain U.S. government works.

## License

[GPLv3](LICENSE) — Original work © 2026 Rob Wolff `<rob@borked.io>`; fork enhancements licensed under the same GNU General Public License v3.0 or later.
