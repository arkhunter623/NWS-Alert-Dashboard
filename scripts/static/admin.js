// NWS Alert Dashboard — Admin Panel Controller
const _ACFG_EL = document.getElementById('admin-config');
const ADMIN_CFG = _ACFG_EL ? JSON.parse(_ACFG_EL.textContent) : {};

const APP_BASE    = ADMIN_CFG.base || '';
const CSRF_TOKEN  = ADMIN_CFG.csrfToken || '';
const ME_USER     = ADMIN_CFG.user || {};
const EVENT_GROUPS = ADMIN_CFG.eventGroups || [];
const TEST_EEE    = new Set(ADMIN_CFG.testEee || []);

const esc = s => String(s ?? '')
  .replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');

// ── Accessible Theme Picker ──────────────────────────────────────────────────
const VALID_THEMES = new Set(['auto', 'dark', 'light', 'rose', 'sakura', 'ocean', 'high-contrast']);
function currentAdminTheme() {
  const stored = localStorage.getItem('theme');
  if (stored && VALID_THEMES.has(stored)) return stored;
  const def = document.documentElement.getAttribute('data-default-theme') || 'auto';
  return VALID_THEMES.has(def) ? def : 'auto';
}
function syncAdminThemeSelect() {
  const sel = document.getElementById('theme-select');
  if (sel) sel.value = currentAdminTheme();
}
function setAdminTheme(t) {
  const chosen = VALID_THEMES.has(t) ? t : 'auto';
  if (chosen === 'auto') document.documentElement.removeAttribute('data-theme');
  else document.documentElement.setAttribute('data-theme', chosen);
  localStorage.setItem('theme', chosen);
  syncAdminThemeSelect();
}
syncAdminThemeSelect();

function _headers() {
  return {'Content-Type': 'application/json', 'X-CSRF-Token': CSRF_TOKEN};
}

// ── Field definitions & layout groups ────────────────────────────────────────
const FIELD_GROUPS = {
  'grid-general-core': [
    {key: 'SITE_TITLE',         label: 'Site Title', hint: 'Header & PWA title'},
    {key: 'SITE_SUBTITLE',      label: 'Site Subtitle', hint: 'Blank = auto-detected city/county from LOCATION'},
    {key: 'SITE_FOOTER',        label: 'Site Footer', hint: 'Optional footer text'},
    {key: 'SITE_DEFAULT_THEME', label: 'Default Site Color Theme',
     choiceLabels: {
       auto:            'Auto (follow visitor OS light/dark)',
       dark:            'Dark (Midnight)',
       light:           'Light (Daylight)',
       rose:            'Rose (Pink Dark — WCAG AA)',
       sakura:          'Sakura (Pink Light — WCAG AA)',
       ocean:           'Ocean (Deep Teal — WCAG AA)',
       'high-contrast': 'High Contrast (ADA / WCAG AAA)',
     }},
    {key: 'LOCATION',           label: 'Home Coordinates (lat,lon)', hint: 'e.g. 42.48,-83.15 — used by autosetup & map home pin'},
    {key: 'SITE_TIMEZONE',      label: 'Local Timezone (IANA)', hint: 'e.g. America/Chicago — used for monthly RWT→RMT rollover; blank uses container TZ'},
    {key: 'PUBLIC_BASE_URL',    label: 'Public Base URL (optional)', full: true,
     hint: 'e.g. https://nwsalerts.example.com — used for full MQTT map_url/audio_url links & OIDC callback URL'},
    {key: 'DEDUP_WINDOW_SECS',  label: 'Cross-Source Dedup Window (s)', hint: 'Seconds within which radio/NWWS/API match heuristically'},
    {key: 'WEB_PUSH_ENABLED',  label: 'Enable Browser Web Push UI'},
    {key: 'PUSH_VAPID_EMAIL',  label: 'Web Push VAPID Contact Email'},
  ],
  'grid-general-radar': [
    {key: 'RADAR_ENABLED',        label: 'Enable Animated NEXRAD Radar'},
    {key: 'RADAR_OPACITY',        label: 'Radar Layer Opacity (0–1)', step: '0.05'},
    {key: 'RADAR_STEP_MIN',       label: 'Frame Step (minutes)'},
    {key: 'RADAR_LOOKBACK_MIN',   label: 'Minimum Lookback (minutes)'},
    {key: 'RADAR_MAX_FRAMES',     label: 'Max Animation Frames'},
    {key: 'RADAR_MAX_SPAN_HOURS', label: 'History Max Span (hours)'},
    {key: 'RADAR_FRAME_MS',       label: 'Playback Frame Delay (ms)'},
    {key: 'RADAR_DWELL_MS',       label: 'Newest Frame Dwell (ms)'},
    {key: 'RADAR_LATENCY_SEC',    label: 'Publish Latency Offset (s)'},
    {key: 'RADAR_TILE_URL',       label: 'Radar Tile URL Template', full: true},
  ],
  'grid-general-maps': [
    {key: 'MAP_ENABLED',       label: 'Enable Offline Map PNG Renderer'},
    {key: 'MAP_BUFFER_KM',     label: 'Tile Cache Buffer (km)'},
    {key: 'MAP_ZOOM_MIN',      label: 'Cached Min Zoom'},
    {key: 'MAP_ZOOM_MAX',      label: 'Cached Max Zoom'},
    {key: 'MAP_REFRESH_DAYS',  label: 'Cache Refresh Interval (days)'},
    {key: 'AUDIO_RETAIN_DAYS', label: 'Audio & Map Retention (days)', hint: '0 = keep forever'},
    {key: 'DB_RETAIN_DAYS',    label: 'Alert DB Row Retention (days)', hint: '0 = keep forever'},
    {key: 'MAP_TILE_URL',      label: 'Base Map Tile URL Template', full: true},
  ],
  'grid-notif-targets': [
    {key: 'NOTIFY_URLS', label: 'Apprise Notification URLs (space-separated)', full: true,
     hint: 'e.g. discord://id/token tgram://bot/chat — encrypted at rest'},
    {key: 'NTFY_URL',    label: 'ntfy Server Base URL', hint: 'e.g. https://ntfy.example.com'},
    {key: 'NTFY_USER',   label: 'ntfy Username (optional)'},
    {key: 'NTFY_PASS',   label: 'ntfy Password / Token (optional)'},
  ],
  'grid-notif-behavior': [
    {key: 'NTFY_PRIORITY_5_TOPIC',      label: 'Priority 5 (Critical) ntfy Topic'},
    {key: 'NTFY_PRIORITY_4_TOPIC',      label: 'Priority 4 (High) ntfy Topic'},
    {key: 'NTFY_PRIORITY_3_TOPIC',      label: 'Priority 3 (Moderate) ntfy Topic'},
    {key: 'NTFY_TOPIC_DEFAULT',         label: 'Default ntfy Topic'},
    {key: 'NTFY_PRIORITY_DEFAULT',      label: 'Default Priority (1–5)'},
    {key: 'RENOTIFY_ON_UPDATE',         label: 'Re-notify on In-Place Update'},
    {key: 'RENOTIFY_MIN_INTERVAL_SECS', label: 'Re-notify Throttle Interval (s)'},
    {key: 'REVISION_HISTORY_MAX',       label: 'Max Saved Revisions per Alert'},
    {key: 'NOTIFY_MAP_ATTACH',          label: 'Attach Offline Polygon Map PNG'},
    {key: 'NOTIFY_MAP_FOLLOWUP',        label: 'Send Map Follow-up on Late Polygon'},
  ],
  'grid-sources-filters': [
    {key: 'FILTER_SAME_CODES', label: 'SAME County Codes (6-digit PSSCCC, space-separated)', full: true,
     hint: 'e.g. 026163 026125 — blank uses LOCATION auto-derived county'},
    {key: 'FILTER_ZONES',      label: 'Forecast Zone UGCs (space-separated)', full: true,
     hint: 'e.g. MIZ076 MIZ069 — used for zone-only winter/advisory products'},
  ],
  'grid-sources-api': [
    {key: 'API_ENABLED',            label: 'Enable NOAA REST API Poller'},
    {key: 'API_ZONES',              label: 'Polled UGC Counties & Zones (space-separated)'},
    {key: 'API_POLL_SECS',          label: 'Normal Poll Interval (s)'},
    {key: 'API_POLL_SECS_DEGRADED', label: 'Degraded Poll Interval (s, when NWWS down)'},
    {key: 'API_USER_AGENT',         label: 'API User-Agent (NWS requires contact email)', full: true},
    {key: 'API_BASE_URL',           label: 'API Base URL', full: true},
  ],
  'grid-sources-nwws': [
    {key: 'NWWS_ENABLED',         label: 'Enable NWWS-OI XMPP Client'},
    {key: 'NWWS_LOG_ONLY',        label: 'Soak / Log-Only Mode (parse without ingesting)'},
    {key: 'NWWS_USER',            label: 'NWWS-OI Username'},
    {key: 'NWWS_PASS',            label: 'NWWS-OI Password'},
    {key: 'NWWS_CONNECT_TIMEOUT', label: 'TCP Pre-Flight Timeout (s)', step: '0.5'},
    {key: 'NWWS_RESOURCE',        label: 'XMPP Resource'},
    {key: 'NWWS_SERVERS',         label: 'NWWS-OI XMPP Servers (space-separated)', full: true},
    {key: 'NWWS_ROOM',            label: 'NWWS-OI MUC Room JID', full: true},
    {key: 'NWWS_PILS',            label: 'Accepted 3-Letter AWIPS PIL Prefixes', full: true},
    {key: 'NWWS_OFFICES',         label: 'Restrict Issuing Offices (blank = all matching counties)', full: true},
  ],
  'grid-sources-radio': [
    {key: 'RADIO_ENABLED',               label: 'Enable RTL-SDR Weather Radio Pipeline'},
    {key: 'RADIO_RECORD_TESTS',          label: 'Save Broadcast WAV for Routine Weekly/Monthly Tests'},
    {key: 'RADIO_FREQUENCY',             label: 'Primary NWR Frequency (MHz)', hint: '162.400–162.550'},
    {key: 'RADIO_FREQUENCY_FALLBACK',    label: 'Fallback Frequencies (MHz, space-separated)'},
    {key: 'RADIO_GAIN',                  label: 'RTL-SDR Gain (0=auto, 49.6=max)'},
    {key: 'RADIO_PPM',                   label: 'RTL-SDR PPM Offset'},
    {key: 'RADIO_BANDWIDTH',             label: 'FM Bandwidth'},
    {key: 'RADIO_SILENCE_TIMEOUT_HOURS', label: 'Silence Timeout Before Freq Rotate (h)'},
    {key: 'RADIO_FAILBACK_HOURS',        label: 'Return to Primary Freq After (h)'},
    {key: 'RADIO_VOICE_WAIT',            label: 'Max Voice Recording Wait (s)'},
    {key: 'RADIO_HEADER_LEAD_SECS',      label: 'Audio Lead-In Before Header (s)'},
    {key: 'RADIO_EOM_TRAIL_SECS',        label: 'Audio Trail After EOM (s)'},
  ],
  'grid-sources-stt': [
    {key: 'RADIO_STT_ENABLED',              label: 'Enable Local LAN Whisper Transcription'},
    {key: 'RADIO_STT_ONLY_WHEN_UNENRICHED', label: 'Skip STT When Internet Wire/API Already Enriched Alert'},
    {key: 'RADIO_STT_PROVIDER',             label: 'Local STT Protocol', hint: 'wyoming (TCP 10300) or openai_http'},
    {key: 'RADIO_STT_LANGUAGE',             label: 'Audio Language Code'},
    {key: 'RADIO_STT_WYOMING_HOST',         label: 'Wyoming Whisper Hostname / IP'},
    {key: 'RADIO_STT_WYOMING_PORT',         label: 'Wyoming Whisper TCP Port'},
    {key: 'RADIO_STT_HTTP_URL',             label: 'OpenAI-Compatible Whisper HTTP URL', full: true},
    {key: 'RADIO_STT_HTTP_MODEL',           label: 'Whisper Model Name (openai_http mode)'},
    {key: 'RADIO_STT_HTTP_KEY',             label: 'Optional HTTP Bearer API Key'},
    {key: 'RADIO_STT_TIMEOUT_SECS',         label: 'Transcription Timeout (s)'},
  ],
  'grid-integrations-mqtt': [
    {key: 'MQTT_ENABLED', label: 'Enable MQTT Publishing'},
    {key: 'MQTT_TLS',     label: 'Use TLS Encryption (e.g. Port 8883)'},
    {key: 'MQTT_TOPIC',   label: 'Base MQTT Topic', hint: 'Publishes /alert, /active, /clear, /status'},
    {key: 'MQTT_HOST',    label: 'MQTT Broker Hostname / IP'},
    {key: 'MQTT_PORT',    label: 'MQTT Broker Port'},
    {key: 'MQTT_USER',    label: 'MQTT Username (optional)'},
    {key: 'MQTT_PASS',    label: 'MQTT Password (optional)'},
  ],
  'grid-integrations-mqtt-adv': [
    {key: 'MQTT_FILTER_MODE', label: 'MQTT Event Filter',
     choiceLabels: {
       all_nontest:    'All real alerts — exclude routine tests (Default)',
       all:            'All ingested alerts (including weekly/monthly tests)',
       follow_notify:  'Match Notifications tab allowlist (NOTIFY_EVENT_CODES)',
       min_priority_3: 'Moderate & above (Priority ≥ 3)',
       min_priority_4: 'High & above — Warnings & Major Watches (Priority ≥ 4)',
       min_priority_5: 'Critical only — Tornado / Flash Flood / Evac (Priority 5)',
       custom:         'Custom event selection…',
     }},
    {key: 'MQTT_TEST_TOPIC_MODE', label: 'Dashboard Test Alert Routing',
     choiceLabels: {
       normal:   'normal — publish to {topic}/alert with is_test=1',
       separate: 'separate — isolate on {topic}/test',
       off:      'off — never publish dashboard tests to MQTT',
     }},
    {key: 'MQTT_PUBLISH_RWT',               label: 'Publish Weekly/Monthly Broadcast Tests (RWT / RMT) to MQTT',
     hint: 'Lets real NWS weekly tests trigger Node-RED weekly homelab checks while phones stay silent'},
    {key: 'MQTT_PROMOTE_FIRST_RWT_TO_RMT',  label: 'Impose 1st RWT of Each Month as RMT Over MQTT',
     hint: 'Promotes the first real RWT of each calendar month to eee="RMT" for monthly sounder/fire-alarm checks'},
    {key: 'MQTT_PUBLISH_UPDATES',     label: 'Publish In-Place Alert Updates & Merges (/alert)'},
    {key: 'MQTT_PUBLISH_AUDIO_READY', label: 'Publish Radio Broadcast WAV Ready Events (audio_ready)'},
    {key: 'MQTT_PUBLISH_CLEAR',       label: 'Publish End-of-Alert Cancelled / Expired Events (/clear)'},
    {key: 'MQTT_PUBLISH_STATUS',      label: 'Publish Retained Source Health Heartbeat (/status)'},
  ],
  'grid-integrations-health': [
    {key: 'UPTIME_PUSH_URL', label: 'Uptime Kuma Push Heartbeat URL', full: true},
  ],
  'grid-auth-policy': [
    {key: 'AUTH_REQUIRE_LOGIN',       label: 'Require Login to View Dashboard (Private Mode)'},
    {key: 'AUTH_COOKIE_SECURE',       label: 'Force Secure Cookie Flag (HTTPS-only)'},
    {key: 'AUTH_SESSION_HOURS',       label: 'Session Lifetime (hours)'},
    {key: 'AUTH_MAX_LOGIN_ATTEMPTS',  label: 'Max Failed Login Attempts Before Lockout'},
    {key: 'AUTH_LOCKOUT_WINDOW_SECS', label: 'Lockout Sliding Window (seconds)'},
  ],
  'grid-auth-oidc': [
    {key: 'OIDC_ENABLED',           label: 'Enable OIDC Single Sign-On'},
    {key: 'OIDC_ALLOW_LOCAL_LOGIN', label: 'Keep Local Password Login Enabled (Break-Glass)'},
    {key: 'OIDC_PROVIDER_NAME',     label: 'SSO Button Provider Label', hint: 'e.g. Authentik, Pocket ID, Authelia'},
    {key: 'OIDC_ISSUER_URL',        label: 'OIDC Issuer URL', full: true,
     hint: 'Provider URL serving /.well-known/openid-configuration'},
    {key: 'OIDC_CLIENT_ID',         label: 'OIDC Client ID'},
    {key: 'OIDC_CLIENT_SECRET',     label: 'OIDC Client Secret (optional for public PKCE clients)'},
    {key: 'OIDC_SCOPES',            label: 'Requested OIDC Scopes'},
    {key: 'OIDC_GROUPS_CLAIM',      label: 'Groups Claim Name'},
    {key: 'OIDC_ADMIN_GROUP',       label: 'Required Admin Group (blank = all IdP-allowed users)'},
    {key: 'OIDC_ALLOW_VIEWERS',     label: 'Allow Non-Admin Group Users as Read-Only Viewers'},
  ],
};

let _settingsState = {};
let _clearSecrets = new Set();
let _activeTab = 'general';

function switchTab(tab) {
  _activeTab = tab;
  document.querySelectorAll('.admin-tab').forEach(b =>
    b.classList.toggle('active', b.dataset.tab === tab));
  document.querySelectorAll('.admin-pane').forEach(p =>
    p.classList.toggle('active', p.id === `pane-${tab}`));
  const bar = document.getElementById('save-toolbar');
  if (bar) bar.style.display = (tab === 'dismissed') ? 'none' : 'flex';
  if (tab === 'dismissed') loadDismissed();
  if (tab === 'auth') loadUsers();
  if (tab === 'sources') refreshSourceChips();
}

function setStatus(msg, kind = '') {
  const el = document.getElementById('save-status');
  if (!el) return;
  el.textContent = msg;
  el.className = 'admin-status' + (kind ? ` ${kind}` : '');
}

// ── Render Settings Fields ───────────────────────────────────────────────────

function _badgesHtml(key, info) {
  const pills = [];
  if (info.source === 'db') {
    pills.push(`<span class="src-pill db" title="Overridden in SQLite settings">DB</span>`);
    pills.push(`<button type="button" class="reset-link" onclick="resetSetting('${esc(key)}')" title="Revert to .env / default">reset</button>`);
  } else if (info.source === 'env') {
    pills.push(`<span class="src-pill env" title="Loaded from .env environment">ENV</span>`);
  } else {
    pills.push(`<span class="src-pill" title="Using built-in default">DEF</span>`);
  }
  if (info.restart === 'container') {
    pills.push(`<span class="src-pill restart" title="Applies after container restart">restart</span>`);
  } else if (info.restart === 'nwws') {
    pills.push(`<span class="src-pill restart" title="Applies on NWWS reconnect/restart">nwws</span>`);
  }
  return `<span class="setting-badges">${pills.join('')}</span>`;
}

function _renderField(def) {
  const info = _settingsState[def.key] || {value: '', type: 'str', source: 'default'};
  const id = `cfg-${def.key}`;
  const hint = def.hint ? `<div class="form-hint">${esc(def.hint)}</div>` : '';

  if (info.type === 'bool') {
    return `<div class="setting-item${def.full ? ' full' : ''}">
      <div class="setting-head">
        <span class="setting-key">${esc(def.key)}</span>
        ${_badgesHtml(def.key, info)}
      </div>
      <label class="check-row" style="margin:.25rem 0 0">
        <input type="checkbox" id="${id}" data-cfg-key="${esc(def.key)}"${info.value ? ' checked' : ''}>
        <span>${esc(def.label)}</span>
      </label>
      ${hint}
    </div>`;
  }

  if (info.type === 'enum' && info.choices) {
    const labels = def.choiceLabels || {};
    const opts = info.choices.map(c =>
      `<option value="${esc(c)}"${String(info.value) === c ? ' selected' : ''}>${esc(labels[c] || c)}</option>`
    ).join('');
    const extraOnChange = def.key === 'MQTT_FILTER_MODE' ? ' onchange="onMqttFilterModeChange()"' : '';
    return `<div class="setting-item${def.full ? ' full' : ''}">
      <div class="setting-head">
        <label class="setting-key" for="${id}" title="${esc(def.key)}">${esc(def.label)}</label>
        ${_badgesHtml(def.key, info)}
      </div>
      <select class="form-input" id="${id}" data-cfg-key="${esc(def.key)}"${extraOnChange}>${opts}</select>
      ${hint}
    </div>`;
  }

  if (info.is_secret) {
    const clearing = _clearSecrets.has(def.key);
    const ph = clearing
      ? '(will be cleared on Save)'
      : (info.has_secret ? '•••••••• (configured — leave blank to keep)' : 'Not set');
    return `<div class="setting-item${def.full ? ' full' : ''}">
      <div class="setting-head">
        <label class="setting-key" for="${id}" title="${esc(def.key)}">${esc(def.label)}</label>
        ${_badgesHtml(def.key, info)}
      </div>
      <div class="secret-wrap">
        <input class="form-input" type="password" id="${id}" data-cfg-key="${esc(def.key)}"
               value="" placeholder="${esc(ph)}" autocomplete="new-password"
               oninput="_onSecretType('${esc(def.key)}')">
        ${info.has_secret ? `<button type="button" class="page-btn" onclick="toggleClearSecret('${esc(def.key)}')">${clearing ? 'Keep' : 'Clear'}</button>` : ''}
      </div>
      ${hint}
    </div>`;
  }

  const inputType = (info.type === 'int' || info.type === 'float') ? 'number' : 'text';
  const stepAttr = def.step ? ` step="${esc(def.step)}"` : (info.type === 'float' ? ' step="any"' : '');
  return `<div class="setting-item${def.full ? ' full' : ''}">
    <div class="setting-head">
      <label class="setting-key" for="${id}" title="${esc(def.key)}">${esc(def.label)}</label>
      ${_badgesHtml(def.key, info)}
    </div>
    <input class="form-input" type="${inputType}"${stepAttr} id="${id}"
           data-cfg-key="${esc(def.key)}" value="${esc(info.value ?? '')}">
    ${hint}
  </div>`;
}

function _onSecretType(key) {
  if (_clearSecrets.has(key)) {
    _clearSecrets.delete(key);
  }
}

function toggleClearSecret(key) {
  if (_clearSecrets.has(key)) _clearSecrets.delete(key);
  else {
    _clearSecrets.add(key);
    const el = document.getElementById(`cfg-${key}`);
    if (el) el.value = '';
  }
  renderAllFieldGrids();
}

function renderAllFieldGrids() {
  for (const [gridId, defs] of Object.entries(FIELD_GROUPS)) {
    const el = document.getElementById(gridId);
    if (el) el.innerHTML = defs.map(_renderField).join('');
  }
  renderEventMatrix();
  renderMqttAdvanced();
}

// ── Event Code & Priority Routing Matrix ─────────────────────────────────────

function _codeSet(key) {
  const raw = String((_settingsState[key] || {}).value || '').trim();
  return raw ? new Set(raw.split(/\s+/)) : new Set();
}

function renderEventMatrix() {
  const container = document.getElementById('event-matrix');
  if (!container) return;
  const rawGate = String((_settingsState.NOTIFY_EVENT_CODES || {}).value || '').trim();
  const allAllowed = rawGate === '';
  const gateSet = _codeSet('NOTIFY_EVENT_CODES');
  const p5 = _codeSet('NOTIFY_PRIORITY_5_CODES');
  const p4 = _codeSet('NOTIFY_PRIORITY_4_CODES');
  const p3 = _codeSet('NOTIFY_PRIORITY_3_CODES');

  const allCb = document.getElementById('notify-all-gate');
  if (allCb) allCb.checked = allAllowed;

  container.innerHTML = EVENT_GROUPS.map(([group, codes]) => {
    const rows = codes.map(([code, name]) => {
      const checked = allAllowed ? true : gateSet.has(code);
      const prio = p5.has(code) ? '5' : p4.has(code) ? '4' : p3.has(code) ? '3' : 'def';
      return `<div class="matrix-row">
        <label class="matrix-left" title="${esc(code)} — ${esc(name)}">
          <input type="checkbox" class="matrix-enable" data-code="${esc(code)}"
                 ${checked ? 'checked' : ''} ${allAllowed ? 'disabled' : ''}>
          <span class="matrix-code">${esc(code)}</span>
          <span class="matrix-name">${esc(name)}</span>
        </label>
        <select class="matrix-prio" data-prio-code="${esc(code)}" title="Notification priority">
          <option value="5"${prio === '5' ? ' selected' : ''}>P5 Crit</option>
          <option value="4"${prio === '4' ? ' selected' : ''}>P4 High</option>
          <option value="3"${prio === '3' ? ' selected' : ''}>P3 Mod</option>
          <option value="def"${prio === 'def' ? ' selected' : ''}>Default</option>
        </select>
      </div>`;
    }).join('');
    return `<div class="matrix-group">
      <div class="notif-group-label">${esc(group)}</div>
      ${rows}
    </div>`;
  }).join('');
}

function onNotifyAllGateToggle() {
  const allAllowed = document.getElementById('notify-all-gate').checked;
  document.querySelectorAll('.matrix-enable').forEach(cb => {
    cb.disabled = allAllowed;
    if (allAllowed) cb.checked = true;
  });
}

function matrixPreset(mode) {
  const allCb = document.getElementById('notify-all-gate');
  if (allCb) allCb.checked = false;
  document.querySelectorAll('.matrix-enable').forEach(cb => {
    cb.disabled = false;
    const code = cb.dataset.code;
    if (mode === 'none') {
      cb.checked = false;
    } else if (mode === 'nontest') {
      cb.checked = !TEST_EEE.has(code);
    } else if (mode === 'warnings') {
      const sel = document.querySelector(`.matrix-prio[data-prio-code="${CSS.escape(code)}"]`);
      const p = sel ? sel.value : 'def';
      cb.checked = !TEST_EEE.has(code) && (p === '5' || p === '4' || code.endsWith('W'));
    }
  });
}

function _collectMatrixUpdates() {
  const allAllowed = (document.getElementById('notify-all-gate') || {}).checked;
  const enabled = [];
  const p5 = [], p4 = [], p3 = [];

  document.querySelectorAll('.matrix-enable').forEach(cb => {
    if (cb.checked) enabled.push(cb.dataset.code);
  });
  document.querySelectorAll('.matrix-prio').forEach(sel => {
    const c = sel.dataset.prioCode;
    if (sel.value === '5') p5.push(c);
    else if (sel.value === '4') p4.push(c);
    else if (sel.value === '3') p3.push(c);
  });

  return {
    NOTIFY_EVENT_CODES: allAllowed ? '' : enabled.join(' '),
    NOTIFY_PRIORITY_5_CODES: p5.join(' '),
    NOTIFY_PRIORITY_4_CODES: p4.join(' '),
    NOTIFY_PRIORITY_3_CODES: p3.join(' '),
  };
}

// ── Advanced MQTT Event Filter Grid ──────────────────────────────────────────

const _MQTT_MODE_SUMMARY = {
  all_nontest:    'Default: All Non-Tests',
  all:            'All Alerts (+Tests)',
  follow_notify:  'Follows Notifications',
  min_priority_3: 'Priority ≥ 3',
  min_priority_4: 'Priority ≥ 4',
  min_priority_5: 'Critical Only (P5)',
  custom:         'Custom Events',
};

function renderMqttAdvanced() {
  const grid = document.getElementById('mqtt-event-grid');
  if (!grid) return;
  const savedCodes = _codeSet('MQTT_EVENT_CODES');
  // If MQTT_EVENT_CODES hasn't been customized yet, pre-check non-test events so
  // switching to "Custom" starts from a sensible baseline rather than all-empty.
  const prefillNonTest = savedCodes.size === 0
    && String((_settingsState.MQTT_FILTER_MODE || {}).value || 'all_nontest') !== 'custom';

  grid.innerHTML = EVENT_GROUPS.map(([group, codes]) =>
    `<div><div class="notif-group-label">${esc(group)}</div>` +
    codes.map(([code, name]) => {
      const checked = prefillNonTest ? !TEST_EEE.has(code) : savedCodes.has(code);
      return `<label class="notif-code"><input type="checkbox" class="mqtt-code-cb" value="${esc(code)}"` +
             (checked ? ' checked' : '') +
             `><span>${esc(code)}</span> ${esc(name)}</label>`;
    }).join('') + `</div>`
  ).join('');

  onMqttFilterModeChange(true);
}

function onMqttFilterModeChange(initialLoad = false) {
  const sel = document.getElementById('cfg-MQTT_FILTER_MODE');
  const wrap = document.getElementById('mqtt-custom-wrap');
  const badge = document.getElementById('mqtt-filter-summary');
  const details = document.getElementById('mqtt-advanced');
  const mode = sel ? sel.value : 'all_nontest';
  if (wrap) wrap.style.display = (mode === 'custom') ? '' : 'none';
  if (badge) {
    const cnt = mode === 'custom'
      ? document.querySelectorAll('.mqtt-code-cb:checked').length
      : null;
    badge.textContent = mode === 'custom' && cnt !== null
      ? `Custom (${cnt})`
      : (_MQTT_MODE_SUMMARY[mode] || mode);
  }
  if (initialLoad && details && mode === 'custom') {
    details.open = true;
  }
}

function mqttCodePreset(preset) {
  const p5 = _codeSet('NOTIFY_PRIORITY_5_CODES');
  const p4 = _codeSet('NOTIFY_PRIORITY_4_CODES');
  const notifyChecked = new Set(
    Array.from(document.querySelectorAll('.matrix-enable:checked')).map(el => el.dataset.code)
  );
  document.querySelectorAll('.mqtt-code-cb').forEach(cb => {
    const c = cb.value;
    if (preset === 'none') cb.checked = false;
    else if (preset === 'nontest') cb.checked = !TEST_EEE.has(c);
    else if (preset === 'warnings') cb.checked = !TEST_EEE.has(c) && (p5.has(c) || p4.has(c) || c.endsWith('W'));
    else if (preset === 'copy_notify') cb.checked = notifyChecked.has(c);
  });
  onMqttFilterModeChange(false);
}

function _collectMqttCustomUpdates() {
  const sel = document.getElementById('cfg-MQTT_FILTER_MODE');
  if (!sel || sel.value !== 'custom') return {};
  const codes = Array.from(document.querySelectorAll('.mqtt-code-cb:checked')).map(cb => cb.value);
  return {MQTT_EVENT_CODES: codes.join(' ')};
}

function renderRmtLatch(latch) {
  const el = document.getElementById('rmt-latch-info');
  if (!el || !latch) return;
  const cur = latch.current_month || '';
  if (latch.month && latch.month === cur) {
    const when = latch.promoted_at ? ` on ${new Date(latch.promoted_at * 1000).toLocaleString()}` : '';
    el.innerHTML = `Monthly RMT latch (<strong>${esc(cur)}</strong>): <strong style="color:var(--src-api)">Fired${esc(when)}</strong> — remaining RWTs this month stay <code>RWT</code>.`;
  } else {
    const prev = latch.month ? ` (last fired ${esc(latch.month)})` : '';
    el.innerHTML = `Monthly RMT latch (<strong>${esc(cur)}</strong>): <strong style="color:var(--src-test)">Armed</strong> — the next real NWS <code>RWT</code> will be imposed as <code>RMT</code>${prev}.`;
  }
}

async function resetRmtLatch(btn) {
  if (!confirm('Reset the monthly RMT latch so the next real NWS RWT promotes to RMT over MQTT?')) return;
  btn.disabled = true;
  try {
    const r = await fetch(APP_BASE + '/api/admin/actions/reset-rmt-latch', {
      method: 'POST', headers: _headers(), body: '{}',
    });
    const data = await r.json().catch(() => ({}));
    if (r.ok) {
      renderRmtLatch(data.rmt_latch);
      setStatus('Monthly RMT latch reset — next RWT will promote to RMT ✓', 'ok');
    } else {
      setStatus('Failed to reset monthly RMT latch.', 'err');
    }
  } catch (_) {
    setStatus('Network error resetting latch.', 'err');
  } finally {
    btn.disabled = false;
  }
}

// ── Load / Save / Reset Settings ─────────────────────────────────────────────

async function loadSettings() {
  setStatus('Loading settings…');
  try {
    const r = await fetch(APP_BASE + '/api/admin/settings');
    if (r.status === 401) { window.location.href = APP_BASE + '/login?next=' + encodeURIComponent(window.location.pathname); return; }
    if (!r.ok) throw new Error('HTTP ' + r.status);
    const data = await r.json();
    _settingsState = data.settings || {};
    _clearSecrets.clear();
    const cbUrl = document.getElementById('oidc-callback-url');
    if (cbUrl) cbUrl.textContent = data.oidc_redirect_uri || ADMIN_CFG.oidcRedirectUri || '';
    renderRmtLatch(data.rmt_latch);
    renderAllFieldGrids();
    setStatus('Settings loaded.', '');
  } catch (e) {
    setStatus('Failed to load settings: ' + e.message, 'err');
  }
}

async function saveAllSettings() {
  const btn = document.getElementById('save-btn');
  const updates = {};
  document.querySelectorAll('[data-cfg-key]').forEach(el => {
    const key = el.dataset.cfgKey;
    const info = _settingsState[key] || {};
    if (info.type === 'bool') {
      updates[key] = el.checked;
    } else {
      updates[key] = el.value;
    }
  });
  Object.assign(updates, _collectMatrixUpdates(), _collectMqttCustomUpdates());

  if (btn) { btn.disabled = true; btn.textContent = 'Saving…'; }
  setStatus('Saving settings…');
  try {
    const r = await fetch(APP_BASE + '/api/admin/settings', {
      method: 'POST',
      headers: _headers(),
      body: JSON.stringify({updates, clear_secrets: Array.from(_clearSecrets)}),
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) {
      setStatus(data.error || 'Failed to save settings.', 'err');
      return;
    }
    _settingsState = data.settings || _settingsState;
    _clearSecrets.clear();
    renderAllFieldGrids();
    const rk = data.restart_keys || [];
    if (rk.length) {
      setStatus(`Saved! Restart container/daemon to apply: ${rk.join(', ')}`, 'warn');
    } else {
      setStatus('All settings saved and active ✓', 'ok');
    }
  } catch (e) {
    setStatus('Network error while saving settings.', 'err');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Save Settings'; }
  }
}

async function resetSetting(key) {
  if (!confirm(`Revert ${key} back to its .env / default value?`)) return;
  try {
    const r = await fetch(`${APP_BASE}/api/admin/settings/${encodeURIComponent(key)}`, {
      method: 'DELETE',
      headers: _headers(),
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) {
      setStatus(data.error || `Failed to reset ${key}.`, 'err');
      return;
    }
    _settingsState = data.settings || _settingsState;
    _clearSecrets.delete(key);
    renderAllFieldGrids();
    setStatus(`Reverted ${key} to .env / default.`, 'ok');
  } catch (_) {
    setStatus(`Failed to reset ${key}.`, 'err');
  }
}

// ── Operational Actions & OIDC Discovery Test ────────────────────────────────

async function refreshSourceChips() {
  const el = document.getElementById('admin-source-chips');
  if (!el) return;
  try {
    const r = await fetch(APP_BASE + '/api/status');
    if (!r.ok) return;
    const st = await r.json();
    const now = Date.now() / 1000;
    const chip = (cls, lbl, on, ok) =>
      `<span class="src-badge ${cls}" style="${on && ok ? '' : 'opacity:.45'}">${esc(lbl)} ${!on ? 'OFF' : (ok ? '●' : '○')}</span>`;
    el.innerHTML = [
      chip('src-radio', 'RADIO', st.radio?.enabled, st.radio?.alive),
      chip('src-nwws',  'NWWS',  st.nwws?.enabled,  st.nwws?.connected),
      chip('src-api',   'API',   st.api?.enabled,   st.api?.last_success_ts && (now - st.api.last_success_ts) < 600),
    ].join('');
  } catch (_) {}
}

async function triggerPollNow(btn) {
  btn.disabled = true;
  try {
    const r = await fetch(APP_BASE + '/api/admin/actions/poll-now', {method: 'POST', headers: _headers(), body: '{}'});
    btn.textContent = r.ok ? 'Poll Triggered ✓' : 'Failed';
  } catch (_) {
    btn.textContent = 'Failed';
  }
  setTimeout(() => { btn.textContent = 'Trigger API Poll Now'; btn.disabled = false; refreshSourceChips(); }, 2500);
}

async function triggerCleanup(btn) {
  btn.disabled = true;
  try {
    const r = await fetch(APP_BASE + '/api/admin/actions/cleanup', {method: 'POST', headers: _headers(), body: '{}'});
    btn.textContent = r.ok ? 'Cleanup Complete ✓' : 'Failed';
  } catch (_) {
    btn.textContent = 'Failed';
  }
  setTimeout(() => { btn.textContent = 'Run Retention Cleanup Now'; btn.disabled = false; }, 2500);
}

function copyCallbackUrl(btn) {
  const txt = (document.getElementById('oidc-callback-url') || {}).textContent || '';
  if (!txt || !navigator.clipboard) return;
  navigator.clipboard.writeText(txt).then(() => {
    btn.textContent = 'Copied ✓';
    setTimeout(() => { btn.textContent = 'Copy'; }, 2000);
  });
}

async function testOidcDiscovery(btn) {
  const resEl = document.getElementById('oidc-test-result');
  const issuerInput = document.getElementById('cfg-OIDC_ISSUER_URL');
  const issuer = issuerInput ? issuerInput.value.trim() : '';
  btn.disabled = true;
  if (resEl) { resEl.textContent = 'Testing OIDC discovery…'; resEl.style.color = 'var(--muted)'; }
  try {
    const r = await fetch(APP_BASE + '/api/admin/oidc/test', {
      method: 'POST',
      headers: _headers(),
      body: JSON.stringify({issuer_url: issuer}),
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) {
      if (resEl) { resEl.textContent = data.error || 'Discovery failed.'; resEl.style.color = 'var(--p5)'; }
    } else {
      if (resEl) {
        resEl.textContent = `Verified ✓ Issuer: ${data.issuer} (${data.keys_count} JWKS signing key${data.keys_count === 1 ? '' : 's'})`;
        resEl.style.color = '#34d399';
      }
    }
  } catch (_) {
    if (resEl) { resEl.textContent = 'Network error running OIDC test.'; resEl.style.color = 'var(--p5)'; }
  } finally {
    btn.disabled = false;
  }
}

// ── User Management ──────────────────────────────────────────────────────────

async function loadUsers() {
  const tbody = document.getElementById('users-tbody');
  if (!tbody) return;
  try {
    const r = await fetch(APP_BASE + '/api/admin/users');
    if (!r.ok) throw new Error('HTTP ' + r.status);
    const {users} = await r.json();
    tbody.innerHTML = users.map(u => {
      const isMe = u.id === ME_USER.id;
      const last = u.last_login_at ? new Date(u.last_login_at * 1000).toLocaleString() : 'Never';
      const acts = [];
      if (u.auth_provider === 'local') {
        acts.push(`<button type="button" class="preset-chip" onclick="openPwModal(${u.id}, '${esc(u.username)}')">Password</button>`);
      }
      if (!isMe) {
        acts.push(`<button type="button" class="preset-chip" onclick="toggleUserRole(${u.id}, ${!u.is_admin})">${u.is_admin ? 'Make Viewer' : 'Make Admin'}</button>`);
        acts.push(`<button type="button" class="preset-chip" onclick="toggleUserDisabled(${u.id}, ${!u.disabled})">${u.disabled ? 'Enable' : 'Disable'}</button>`);
        acts.push(`<button type="button" class="preset-chip" style="border-color:var(--p5);color:var(--p5)" onclick="removeUser(${u.id}, '${esc(u.username)}')">Delete</button>`);
      } else {
        acts.push(`<span class="form-hint" style="margin:0">(You)</span>`);
      }
      return `<tr>
        <td><strong>${esc(u.username)}</strong></td>
        <td>${esc(u.display_name)}</td>
        <td><span class="src-pill ${u.auth_provider === 'oidc' ? 'env' : 'db'}">${esc(u.auth_provider)}</span></td>
        <td>${u.is_admin ? 'Admin' : 'Viewer'}</td>
        <td>${u.disabled ? '<span style="color:var(--p5)">Disabled</span>' : '<span style="color:#34d399">Active</span>'}</td>
        <td>${esc(last)}</td>
        <td><div class="inline-actions">${acts.join('')}</div></td>
      </tr>`;
    }).join('');
  } catch (e) {
    tbody.innerHTML = `<tr><td colspan="7">Failed to load users.</td></tr>`;
  }
}

function openCreateUserModal() {
  document.getElementById('nu-username').value = '';
  document.getElementById('nu-display').value = '';
  document.getElementById('nu-password').value = '';
  document.getElementById('nu-admin').checked = true;
  document.getElementById('create-user-modal').style.display = 'flex';
}
function closeCreateUserModal() {
  document.getElementById('create-user-modal').style.display = 'none';
}

async function submitCreateUser(e) {
  e.preventDefault();
  const payload = {
    username: document.getElementById('nu-username').value.trim(),
    display_name: document.getElementById('nu-display').value.trim(),
    password: document.getElementById('nu-password').value,
    is_admin: document.getElementById('nu-admin').checked,
  };
  const r = await fetch(APP_BASE + '/api/admin/users', {
    method: 'POST', headers: _headers(), body: JSON.stringify(payload),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) { alert(data.error || 'Failed to create user.'); return; }
  closeCreateUserModal();
  loadUsers();
}

function openPwModal(userId, username) {
  document.getElementById('pw-user-id').value = String(userId);
  document.getElementById('pw-modal-title').textContent = `Change Password — ${username}`;
  document.getElementById('pw-new').value = '';
  document.getElementById('pw-confirm').value = '';
  document.getElementById('pw-modal').style.display = 'flex';
}
function closePwModal() {
  document.getElementById('pw-modal').style.display = 'none';
}

async function submitChangePassword(e) {
  e.preventDefault();
  const uid = document.getElementById('pw-user-id').value;
  const p1 = document.getElementById('pw-new').value;
  const p2 = document.getElementById('pw-confirm').value;
  if (p1 !== p2) { alert('Passwords do not match.'); return; }
  const r = await fetch(`${APP_BASE}/api/admin/users/${encodeURIComponent(uid)}/password`, {
    method: 'POST', headers: _headers(), body: JSON.stringify({password: p1}),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) { alert(data.error || 'Failed to update password.'); return; }
  closePwModal();
  setStatus('Password updated and other sessions revoked ✓', 'ok');
}

async function toggleUserRole(uid, isAdmin) {
  const r = await fetch(`${APP_BASE}/api/admin/users/${uid}`, {
    method: 'PATCH', headers: _headers(), body: JSON.stringify({is_admin: isAdmin}),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) { alert(data.error || 'Failed to update role.'); return; }
  loadUsers();
}

async function toggleUserDisabled(uid, disabled) {
  const r = await fetch(`${APP_BASE}/api/admin/users/${uid}`, {
    method: 'PATCH', headers: _headers(), body: JSON.stringify({disabled}),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) { alert(data.error || 'Failed to update user.'); return; }
  loadUsers();
}

async function removeUser(uid, username) {
  if (!confirm(`Permanently delete user '${username}'?`)) return;
  const r = await fetch(`${APP_BASE}/api/admin/users/${uid}`, {
    method: 'DELETE', headers: _headers(),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) { alert(data.error || 'Failed to delete user.'); return; }
  loadUsers();
}

// ── Dismissed Alerts Tab ─────────────────────────────────────────────────────

const PL = p => p >= 5 ? 'CRITICAL' : p === 4 ? 'HIGH' : p === 3 ? 'MODERATE' : 'LOW';
const PC = p => p >= 5 ? 'p5' : p === 4 ? 'p4' : p === 3 ? 'p3' : 'p2';

async function loadDismissed() {
  const listEl = document.getElementById('dismissed-list');
  const cntEl = document.getElementById('dismissed-count');
  if (!listEl) return;
  try {
    const r = await fetch(APP_BASE + '/api/admin/dismissed');
    if (!r.ok) throw new Error('HTTP ' + r.status);
    const {alerts} = await r.json();
    if (cntEl) cntEl.textContent = alerts.length ? `(${alerts.length})` : '';
    if (!alerts.length) {
      listEl.innerHTML = '<div class="empty">No dismissed alerts.</div>';
      return;
    }
    const now = Date.now() / 1000;
    listEl.innerHTML = alerts.map(a => {
      const active = !!(a.expires_at && a.expires_at > now);
      const canHardDelete = !!a.is_test || !active;
      const disWhen = a.dismissed_at ? new Date(a.dismissed_at * 1000).toLocaleString() : '';
      return `<div class="card ${PC(a.priority)}${a.is_test ? ' test' : ''}">
        <div class="card-header">
          <span class="event-name">
            <span class="badge">${PL(a.priority)}</span>${esc(a.event_name)}
            ${active ? '<span class="active-badge">ACTIVE</span>' : ''}
            ${a.is_test ? '<span class="src-badge src-test">TEST</span>' : ''}
          </span>
          <span class="card-meta">Dismissed ${esc(disWhen)}</span>
        </div>
        ${a.headline ? `<div class="headline">${esc(a.headline)}</div>` : ''}
        ${a.areas ? `<div class="areas-line">${esc(a.areas)}</div>` : ''}
        <div class="card-footer">
          <button type="button" class="dismiss-btn" onclick="restoreDismissed('${esc(a.id)}')">Restore to Dashboard</button>
          <button type="button" class="dismiss-btn delete-btn"
                  ${canHardDelete ? '' : 'disabled title="Active NWS alerts cannot be deleted until expired (prevents re-notification)"'}
                  onclick="hardDeleteDismissed('${esc(a.id)}')">Delete Permanently</button>
        </div>
      </div>`;
    }).join('');
  } catch (_) {
    listEl.innerHTML = '<div class="empty">Failed to load dismissed alerts.</div>';
  }
}

async function restoreDismissed(id) {
  const r = await fetch(`${APP_BASE}/api/alerts/${encodeURIComponent(id)}/undismiss`, {
    method: 'POST', headers: _headers(), body: '{}',
  });
  if (!r.ok) { alert('Failed to restore alert.'); return; }
  loadDismissed();
}

async function hardDeleteDismissed(id) {
  if (!confirm('Permanently delete this alert and any saved audio/map files?')) return;
  const r = await fetch(`${APP_BASE}/api/alerts/${encodeURIComponent(id)}`, {
    method: 'DELETE', headers: _headers(),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) { alert(data.error || 'Failed to delete alert.'); return; }
  loadDismissed();
}

// Initialize Admin Panel
loadSettings();
loadUsers();
loadDismissed();
refreshSourceChips();
