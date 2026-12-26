// NWS Alert Dashboard — Frontend Application
const _CFG_EL = document.getElementById('app-config');
const APP_CFG = _CFG_EL ? JSON.parse(_CFG_EL.textContent) : {};

const APP_BASE     = APP_CFG.base || '';
const RADAR        = APP_CFG.radar || {};
const PUSH_ENABLED = !!APP_CFG.pushEnabled;
const CAN_MANAGE   = !!APP_CFG.canManage;
const CSRF_TOKEN   = APP_CFG.csrfToken || '';
const EAS_GROUPS   = APP_CFG.eventGroups || [];
const TEST_CATALOG = APP_CFG.testCatalog || [];
const TEST_EEE     = new Set(APP_CFG.testEee || []);

window.APP_BASE = APP_BASE;

const esc = s => String(s ?? '')
  .replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');

const PC = p => p >= 5 ? 'p5' : p === 4 ? 'p4' : p === 3 ? 'p3' : 'p2';
const PL = p => p >= 5 ? 'CRITICAL' : p === 4 ? 'HIGH' : p === 3 ? 'MODERATE' : 'LOW';

function fmtTime(ts) {
  return new Date(ts * 1000).toLocaleString();
}

// Local wall-clock h:mm, shared by the alert time range and the radar timeline.
function fmtClock(ts) {
  return new Date(ts * 1000).toLocaleTimeString([], {hour:'numeric', minute:'2-digit'});
}

function fmtTimeRange(alertTime, expiresAt) {
  const fmtDate = ts => new Date(ts * 1000).toLocaleDateString([], {month:'short', day:'numeric'});
  const fmtT    = fmtClock;
  const a = new Date(alertTime * 1000);
  const issued = `${fmtDate(alertTime)}, ${fmtT(alertTime)}`;
  if (!expiresAt) return issued;
  const e = new Date(expiresAt * 1000);
  const end = a.toDateString() === e.toDateString()
    ? fmtT(expiresAt)
    : `${fmtDate(expiresAt)}, ${fmtT(expiresAt)}`;
  return `${issued} – ${end}`;
}

function fmtCountdown(expiresAt) {
  const secs = Math.round(expiresAt - Date.now() / 1000);
  if (secs <= 0) return 'expiring…';
  const d = Math.floor(secs / 86400);
  const h = Math.floor((secs % 86400) / 3600);
  const m = Math.floor((secs % 3600) / 60);
  const s = secs % 60;
  const parts = [];
  if (d > 0) parts.push(`${d}d`);
  if (h > 0) parts.push(`${h}h`);
  if (m > 0) parts.push(`${m}m`);
  if (s > 0 || parts.length === 0) parts.push(`${s}s`);
  return `expires in ${parts.join(' ')}`;
}

function audioHtml(a) {
  if (!a.audio_file) return '';
  return `<audio controls src="${APP_BASE}/audio/${esc(a.id)}.wav"></audio>`;
}

function fmtRecvTime(ts) {
  // h:mm:ss tt, e.g. "3:04:09 PM" — for ordering sources by arrival.
  return new Date(ts * 1000).toLocaleTimeString([],
    {hour: 'numeric', minute: '2-digit', second: '2-digit', hour12: true});
}

function srcBadges(a) {
  let obj = {};
  try { obj = JSON.parse(a.sources || '{}'); } catch(_) {}
  // Earliest-received source first, so chip order matches arrival order.
  let srcs = Object.entries(obj)
    .map(([s, ts]) => [s, Number(ts)])
    .sort((x, y) => x[1] - y[1]);
  if (a.is_test) srcs.push(['test', null]);
  if (a.promoted_rmt) srcs.push(['rmt', null]);
  const lbl = {radio: 'RADIO', nwws: 'NWWS', api: 'API', test: 'TEST', rmt: 'MQTT → RMT'};
  return srcs.map(([s, ts]) => {
    const cls = s === 'rmt' ? 'test' : s;
    const tip = s === 'rmt'
      ? ' title="1st RWT of month — imposed as RMT over MQTT"'
      : (ts ? ` title="received ${esc(fmtRecvTime(ts))}"` : '');
    return `<span class="src-badge src-${esc(cls)}"${tip}>${lbl[s] || esc(s).toUpperCase()}</span>`;
  }).join('');
}

function technicalHtml(a) {
  // SAME/EEE header fields — technical, shown at the bottom of the full text.
  const rows = [];
  if (a.eee) rows.push(`<div class="eee">EEE: ${esc(a.eee)}</div>`);
  // header_message is the raw SAME header for radio; for rich sources it falls
  // back to the event name, which the card already shows — skip that duplicate.
  const hdr = (a.header_message || '').trim();
  if (hdr && hdr.toLowerCase() !== (a.event_name || '').trim().toLowerCase()) {
    rows.push(`<div class="header-msg">${esc(hdr)}</div>`);
  }
  const badges = srcBadges(a);
  if (badges) rows.push(`<div class="src-badges">${badges}</div>`);
  return rows.length ? `<div class="alert-technical">${rows.join('')}</div>` : '';
}

function headlineHtml(a) {
  const headline = (a.headline || '').trim();
  const headDiv  = headline ? `<div class="headline">${esc(headline)}</div>` : '';
  const areasDiv = a.areas ? `<div class="areas-line">${esc(a.areas)}</div>` : '';
  return headDiv + areasDiv;
}

function detailsHtml(a) {
  const head = headlineHtml(a);
  const tech = technicalHtml(a);
  let body = '';
  if (a.description) {
    const instr = a.instruction
      ? '\n\nPRECAUTIONARY/PREPAREDNESS ACTIONS:\n\n' + a.instruction : '';
    body = `<details class="alert-details" data-fulltext="${esc(a.id)}">` +
           `<summary>Full alert text</summary>` +
           `<pre class="alert-text">${esc(a.description + instr)}</pre>` +
           tech + `</details>`;
  } else {
    // No full text panel — keep the technical header visible inline.
    body = tech;
  }
  return head + body;
}

function voiceHtml(a) {
  let body = '';
  if (a.transcript) {
    body = `<div class="transcript">${esc(a.transcript)}</div>`;
  } else if (a.transcript_status === 'pending') {
    body = `<div class="transcript-pending">Transcribing broadcast audio…</div>`;
  } else if (a.transcript_status === 'failed') {
    body = `<div class="transcript-failed">Offline transcription unavailable.</div>`;
  }
  if (!a.audio_file && !body) return '';
  return `<div class="transcript-wrap">
    <div class="transcript-label">Broadcast Recording</div>
    ${body}${audioHtml(a)}
  </div>`;
}

// ── Per-alert maps (Leaflet over the local tile cache) ───────────────────────
const PRIORITY_HEX = {5: '#dc2626', 4: '#ea580c', 3: '#ca8a04', 2: '#2563eb', 1: '#64748b'};
let _maps = {};       // alert id → L.map
let _mapMeta = {zoom_min: 6, zoom_max: 11, ready: true};

function mapHtml(a, active) {
  if (typeof L === 'undefined') return '';
  if (!a.geometry && !a.fips && !a.ugc) return '';
  // Active alerts show their map expanded by default; history stays collapsed.
  return `<details class="alert-details" data-mapdetails="${esc(a.id)}"${active ? ' open' : ''}
            ontoggle="if(this.open) initAlertMap('${esc(a.id)}')">
    <summary>Map</summary><div class="alert-map" id="map-${esc(a.id)}"></div>
  </details>`;
}

function initOpenMaps() {
  // <details open> rendered from a string never fires ontoggle, so initialize
  // any already-open map panels (default-open active alerts) explicitly.
  document.querySelectorAll('details[data-mapdetails][open]')
    .forEach(d => initAlertMap(d.dataset.mapdetails));
}

async function initAlertMap(id) {
  if (_maps[id]) { _maps[id].invalidateSize(); return; }
  const a = allAlerts.find(x => x.id === id);
  const el = document.getElementById('map-' + id);
  if (!a || !el) return;

  let geojson = null;
  if (a.geometry) {
    try { geojson = JSON.parse(a.geometry); } catch(_) {}
  }
  if (!geojson) {
    const keys = [];
    try { keys.push(...JSON.parse(a.fips || '[]')); } catch(_) {}
    try { keys.push(...JSON.parse(a.ugc || '[]').filter(u => u[2] === 'Z')); } catch(_) {}
    if (keys.length) {
      try {
        const r = await fetch(APP_BASE + '/api/zonegeo?fips=' + encodeURIComponent(keys.join(',')));
        if (r.ok) {
          const fc = await r.json();
          if (fc.features.length) geojson = fc;
        }
      } catch(_) {}
    }
  }
  if (!geojson) { el.innerHTML = '<div class="empty">No map data cached.</div>'; return; }

  const map = L.map(el, {attributionControl: false, zoomSnap: 0.5});
  L.tileLayer(APP_BASE + '/tiles/{z}/{x}/{y}.png', {
    minZoom: Math.max(3, _mapMeta.zoom_min - 1),
    maxZoom: _mapMeta.zoom_max + 2,
    minNativeZoom: _mapMeta.zoom_min,
    maxNativeZoom: _mapMeta.zoom_max,
  }).addTo(map);
  L.control.attribution({prefix: false})
    .addAttribution('&copy; OpenStreetMap contributors').addTo(map);
  const color = PRIORITY_HEX[a.priority] || PRIORITY_HEX[3];
  const layer = L.geoJSON(geojson, {
    style: {color: color, weight: 3, fillColor: color, fillOpacity: 0.25},
  }).addTo(map);
  map.fitBounds(layer.getBounds().pad(0.25));
  _maps[id] = map;

  addHomePin(map);
  if (radarRelevant(a)) {
    const active = !!(a.expires_at && a.expires_at > Date.now() / 1000);
    setupRadar(id, a, map, el, active);
  }
}

function saveOpenMaps() {
  return Array.from(document.querySelectorAll('[data-mapdetails]'))
    .filter(d => d.open).map(d => d.dataset.mapdetails);
}

function destroyMaps() {
  Object.values(_radar).forEach(R => { try { clearTimeout(R.timer); } catch(_) {} });
  _radar = {};
  Object.values(_maps).forEach(m => { try { m.remove(); } catch(_) {} });
  _maps = {};
}

function restoreOpenMaps(ids) {
  ids.forEach(id => {
    const d = document.querySelector(`[data-mapdetails="${CSS.escape(id)}"]`);
    if (d) d.open = true;   // ontoggle fires initAlertMap
  });
}

// Preserve which text/revision panels are expanded across an SSE re-render, so a
// background update doesn't collapse the alert the user is reading. Keyed by a
// data-<attr> holding the alert id.
function saveOpenPanels(attr) {
  return Array.from(document.querySelectorAll(`[data-${attr}]`))
    .filter(d => d.open).map(d => d.dataset[attr]);
}

function restoreOpenPanels(attr, ids) {
  ids.forEach(id => {
    const d = document.querySelector(`[data-${attr}="${CSS.escape(id)}"]`);
    if (d) d.open = true;
  });
}

// ── Home-location pin ────────────────────────────────────────────────────────
const _BLANK_TILE =
  'data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7';

function addHomePin(map) {
  if (!RADAR.home) return;
  const icon = L.divIcon({
    className: 'home-pin',
    html: '<svg viewBox="0 0 384 512" width="11" height="14">' +
          '<path d="M172.268 501.67C26.97 291.031 0 269.413 0 192 0 85.961 ' +
          '85.961 0 192 0s192 85.961 192 192c0 77.413-26.97 99.031-172.268 ' +
          '309.67-9.535 13.774-29.93 13.773-39.464 0z" fill="#000"/></svg>',
    iconSize: [11, 14], iconAnchor: [5.5, 14],
  });
  L.marker(RADAR.home, {icon, interactive: true, keyboard: false})
    .bindTooltip('You are here').addTo(map);
}

// ── Animated radar overlay (IEM NEXRAD N0Q tiles; online enrichment) ──────────
let _radar = {};
const _RADAR_RE =
  /tornado|thunderstorm|flood|winter (storm|weather)|snow|blizzard|ice storm|sleet|squall|hurricane|tropical|storm surge|special (weather|marine)/i;

function radarRelevant(a) {
  if (!RADAR.enabled || !RADAR.tile) return false;
  const n = a.event_name || '';
  if (/coastal flood|lakeshore flood/i.test(n)) return false;
  if (/\bwatch\b/i.test(n)) return false;
  return _RADAR_RE.test(n);
}

function _stamp(t) {
  const d = new Date(t * 1000), p = x => String(x).padStart(2, '0');
  return `${d.getUTCFullYear()}${p(d.getUTCMonth() + 1)}${p(d.getUTCDate())}` +
         `${p(d.getUTCHours())}${p(d.getUTCMinutes())}`;
}

function radarFrames(a, active) {
  const base = (RADAR.stepMin || 5) * 60;
  let end = active ? (Date.now() / 1000 - (RADAR.latencySec || 300))
                   : (a.expires_at || a.alert_time);
  let start = Math.floor((a.onset || a.alert_time) / base) * base;
  const lookback = (RADAR.lookbackMin || 20) * 60;
  start = Math.min(start, Math.floor((end - lookback) / base) * base);
  if (!active) {
    const maxSpan = (RADAR.maxSpanHours || 2) * 3600;
    start = Math.max(start, Math.floor((end - maxSpan) / base) * base);
  }
  end = Math.max(end, start);
  let step = base;
  const max = RADAR.maxFrames || 24;
  if ((end - start) / step + 1 > max) {
    step = Math.ceil(((end - start) / base + 1) / max) * base;
  }
  const frames = [];
  for (let t = start; t <= end + 1; t += step) frames.push(t);
  if (!frames.length) frames.push(start);
  return frames;
}

function _radarLayer(R, t) {
  const key = _stamp(t);
  if (R.layers[key]) return R.layers[key];
  const lyr = L.tileLayer(RADAR.tile.replace('{stamp}', key), {
    opacity: 0, zIndex: 5,
    maxNativeZoom: _mapMeta.zoom_max, maxZoom: _mapMeta.zoom_max + 2,
    errorTileUrl: _BLANK_TILE,
  });
  lyr._radLoaded = false;
  lyr.on('load', () => { lyr._radLoaded = true; });
  lyr.addTo(R.map);
  R.layers[key] = lyr;
  return lyr;
}

function radarShow(R, i) {
  R.idx = (i % R.frames.length + R.frames.length) % R.frames.length;
  const t = R.frames[R.idx];
  const cur = _radarLayer(R, t);

  const reveal = () => {
    Object.values(R.layers).forEach(l => { if (l !== cur) l.setOpacity(0); });
    cur.setOpacity(RADAR.opacity ?? 0.75);
  };
  if (cur._radLoaded) reveal();
  else cur.once('load', () => { if (R.frames[R.idx] === t) reveal(); });

  if (R.els.time)   R.els.time.textContent = fmtClock(t);
  if (R.els.slider) { R.els.slider.max = R.frames.length - 1; R.els.slider.value = R.idx; }
}

function radarTick(R) {
  const wasLast = R.idx === R.frames.length - 1;
  radarShow(R, R.idx + 1);
  _radarLayer(R, R.frames[(R.idx + 1) % R.frames.length]);
  const delay = wasLast ? (RADAR.dwellMs || 1400) : (RADAR.frameMs || 450);
  R.timer = setTimeout(() => radarTick(R), delay);
}

function radarPlay(R) {
  R.playing = true;
  if (R.els.btn) R.els.btn.textContent = '⏸';
  clearTimeout(R.timer);
  radarTick(R);
}

function radarPause(R) {
  R.playing = false;
  if (R.els.btn) R.els.btn.textContent = '▶';
  clearTimeout(R.timer);
}

function setupRadar(id, a, map, mapEl, active) {
  const R = {map, a, active, frames: radarFrames(a, active), layers: {},
             idx: 0, timer: null, playing: false, els: {}};

  const bar = document.createElement('div');
  bar.className = 'radar-ctl';
  bar.innerHTML =
    '<button class="radar-play" type="button" aria-label="Play/pause radar">⏸</button>' +
    `<input type="range" class="radar-slider" min="0" max="${R.frames.length - 1}" value="0">` +
    '<span class="radar-time"></span><span class="radar-tag">RADAR</span>';
  mapEl.insertAdjacentElement('afterend', bar);
  R.els = {
    btn:    bar.querySelector('.radar-play'),
    slider: bar.querySelector('.radar-slider'),
    time:   bar.querySelector('.radar-time'),
  };
  R.els.btn.addEventListener('click', () => R.playing ? radarPause(R) : radarPlay(R));
  R.els.slider.addEventListener('input', e => {
    radarPause(R);
    radarShow(R, Number(e.target.value));
  });

  _radar[id] = R;
  radarShow(R, R.frames.length - 1);
  radarPlay(R);
}

function _pruneRadarLayers(R) {
  const keep = new Set(R.frames.map(_stamp));
  for (const [k, l] of Object.entries(R.layers)) {
    if (!keep.has(k)) { try { R.map.removeLayer(l); } catch(_) {} delete R.layers[k]; }
  }
}

function radarExtend() {
  Object.values(_radar).forEach(R => {
    if (!R.active) return;
    const f = radarFrames(R.a, true);
    if (f.length > R.frames.length) {
      R.frames = f;
      if (R.els.slider) R.els.slider.max = f.length - 1;
      _pruneRadarLayers(R);
    }
  });
}
if (RADAR.enabled && RADAR.tile) setInterval(radarExtend, 60000);

const _REV_LABEL = {headline: 'headline', description: 'alert text',
  instruction: 'instructions', geometry: 'warning area', severity: 'severity',
  hazards: 'hazard tags'};

function updatedBadge(a) {
  const n = a.update_count || 0;
  if (!n) return '';
  const when = a.updated_at ? `Last updated ${fmtTime(a.updated_at)}` : 'Updated';
  return `<span class="updated-badge" title="${esc(when)} · ${n} update${n === 1 ? '' : 's'}">` +
         `UPDATED${n > 1 ? ' ×' + n : ''}</span>`;
}

function revisionsHtml(a) {
  let revs = [];
  try { revs = JSON.parse(a.revisions || '[]'); } catch(_) {}
  if (!revs.length) return '';
  const entries = revs.slice().reverse().map(r => {
    const changed = Object.keys(_REV_LABEL).filter(k => k in r)
      .map(k => _REV_LABEL[k]).join(', ');
    const prior = (r.description || r.headline)
      ? `<pre>${esc(r.description || r.headline)}</pre>` : '';
    return `<div class="rev-entry">
      <div class="rev-when">${esc(fmtTime(r.ts))}${r.action ? ' · ' + esc(r.action) : ''}</div>
      <div class="rev-fields">Changed: ${esc(changed || '—')}</div>
      ${prior}
    </div>`;
  }).join('');
  return `<details class="revisions" data-revisions="${esc(a.id)}">
    <summary>Revision history (${revs.length})</summary>${entries}
  </details>`;
}

function cardActionsHtml(a, active) {
  if (!CAN_MANAGE) return '';
  const btns = [];
  if (active && !a.is_test) {
    btns.push(`<button class="dismiss-btn" data-id="${esc(a.id)}" onclick="dismissAlert(this)" title="Hide this active alert without causing re-notification">Dismiss</button>`);
  } else {
    if (!a.is_test) {
      btns.push(`<button class="dismiss-btn" data-id="${esc(a.id)}" onclick="dismissAlert(this)" title="Hide from dashboard (restorable in Admin)">Dismiss</button>`);
    }
    btns.push(`<button class="dismiss-btn delete-btn" data-id="${esc(a.id)}" onclick="deleteAlert(this)" title="Permanently delete alert and its audio/map files">Delete</button>`);
  }
  return `<div class="card-footer">${btns.join('')}</div>`;
}

function card(a, active) {
  const pc = PC(a.priority);
  const activeBadge = active
    ? `<span class="active-badge">ACTIVE</span>` : '';
  const countdown = active && a.expires_at
    ? `<div class="expires" data-expires="${a.expires_at}">${fmtCountdown(a.expires_at)}</div>`
    : '';
  return `
  <div class="card ${pc}${active ? ' active' : ''}${a.is_test ? ' test' : ''}">
    <div class="card-header">
      <span class="event-name">
        <span class="badge">${PL(a.priority)}</span>${esc(a.event_name)}${activeBadge}${updatedBadge(a)}
      </span>
      <span class="card-meta">${fmtTimeRange(a.alert_time, a.expires_at)}</span>
    </div>
    ${countdown}
    ${detailsHtml(a)}
    ${mapHtml(a, active)}
    ${revisionsHtml(a)}
    ${voiceHtml(a)}
    ${cardActionsHtml(a, active)}
  </div>`;
}

function _authHeaders() {
  const h = {'Content-Type': 'application/json'};
  if (CSRF_TOKEN) h['X-CSRF-Token'] = CSRF_TOKEN;
  return h;
}

async function dismissAlert(btn) {
  const id = btn.dataset.id;
  if (!confirm('Hide this alert from the dashboard? (You can restore it later in Admin → Dismissed Alerts.)')) return;
  btn.disabled = true;
  try {
    const r = await fetch(`${APP_BASE}/api/alerts/${encodeURIComponent(id)}/dismiss`,
                          {method: 'POST', headers: _authHeaders(), body: '{}'});
    if (r.status === 401) {
      window.location.href = `${APP_BASE}/login?next=${encodeURIComponent(window.location.pathname)}`;
      return;
    }
    if (!r.ok) {
      btn.disabled = false;
      alert(r.status === 403 ? 'Admin permission required to dismiss alerts.'
                             : 'Failed to dismiss alert.');
      return;
    }
    render(allAlerts.filter(a => a.id !== id));
  } catch (_) {
    btn.disabled = false;
    alert('Failed to dismiss alert.');
  }
}

async function deleteAlert(btn) {
  const id = btn.dataset.id;
  if (!confirm('Permanently delete this alert and any saved audio/map files?')) return;
  btn.disabled = true;
  try {
    const r = await fetch(`${APP_BASE}/api/alerts/${encodeURIComponent(id)}`,
                          {method: 'DELETE', headers: _authHeaders()});
    if (r.status === 401) {
      window.location.href = `${APP_BASE}/login?next=${encodeURIComponent(window.location.pathname)}`;
      return;
    }
    if (!r.ok) {
      btn.disabled = false;
      let msg = 'Failed to delete alert.';
      try { msg = (await r.json()).error || msg; } catch (_) {}
      alert(msg);
      return;
    }
    render(allAlerts.filter(a => a.id !== id));
  } catch (_) {
    btn.disabled = false;
    alert('Failed to delete alert.');
  }
}

function tickCountdowns() {
  document.querySelectorAll('[data-expires]').forEach(el => {
    el.textContent = fmtCountdown(parseFloat(el.dataset.expires));
  });
}

let allAlerts = [];
let hideTests = localStorage.getItem('hideTests') !== 'false';
let historyPage = 0;
const PAGE_SIZE = 3;

const isTestAlert = a => !!a.is_test || TEST_EEE.has(a.eee);

function applyTestUI() {
  const btn = document.getElementById('test-btn');
  if (btn) btn.style.display = CAN_MANAGE ? '' : 'none';
}

function saveAudioStates() {
  const states = {};
  document.querySelectorAll('.card audio').forEach(el => {
    if (el.currentTime > 0) states[el.src] = {t: el.currentTime, paused: el.paused};
  });
  return states;
}

function restoreAudioStates(states) {
  if (!Object.keys(states).length) return;
  document.querySelectorAll('.card audio').forEach(el => {
    const s = states[el.src];
    if (!s) return;
    el.addEventListener('loadedmetadata', () => {
      el.currentTime = s.t;
      if (!s.paused) el.play().catch(() => {});
    }, {once: true});
    el.load();
  });
}

function getHistory() {
  const now = Date.now() / 1000;
  let list = hideTests ? allAlerts.filter(a => !isTestAlert(a)) : allAlerts;
  list = list.filter(a => !a.expires_at || a.expires_at <= now);
  return applyHistoryFilters(list);
}

function applyHistoryFilters(list) {
  const q   = (document.getElementById('hist-search')   || {}).value || '';
  const pri = (document.getElementById('hist-priority') || {}).value || '';
  const needle = q.trim().toLowerCase();
  return list.filter(a => {
    if (pri && PL(a.priority) !== pri) return false;
    if (needle) {
      const hay = [a.event_name, a.headline, a.description, a.instruction,
                   a.header_message].filter(Boolean).join(' ').toLowerCase();
      if (!hay.includes(needle)) return false;
    }
    return true;
  });
}

function renderHistory(history) {
  const total = Math.max(1, Math.ceil(history.length / PAGE_SIZE));
  historyPage = Math.min(historyPage, total - 1);
  const slice = history.slice(historyPage * PAGE_SIZE, (historyPage + 1) * PAGE_SIZE);

  const countEl = document.getElementById('hist-count');
  if (countEl) countEl.textContent = history.length
    ? `${history.length} alert${history.length === 1 ? '' : 's'}` : '';

  let html = slice.length
    ? slice.map(a => card(a, false)).join('')
    : `<div class="empty">${filtersActive()
        ? 'No alerts match your filters.' : 'No historical alerts yet.'}</div>`;

  if (total > 1) {
    html += `<div class="pagination">
      <button class="page-btn" onclick="changePage(-1)" ${historyPage === 0 ? 'disabled' : ''}>&#8592; Prev</button>
      <span class="page-info">Page ${historyPage + 1} of ${total}</span>
      <button class="page-btn" onclick="changePage(1)" ${historyPage >= total - 1 ? 'disabled' : ''}>Next &#8594;</button>
    </div>`;
  }

  document.getElementById('history').innerHTML = html;
}

function changePage(delta) {
  historyPage += delta;
  const saved = saveAudioStates();
  renderHistory(getHistory());
  restoreAudioStates(saved);
}

const FILTER_IDS = ['hist-search', 'hist-priority'];

function filtersActive() {
  return FILTER_IDS.some(id => {
    const el = document.getElementById(id);
    return el && el.value.trim();
  });
}

function onFilterChange() {
  historyPage = 0;
  saveFilters();
  const saved = saveAudioStates();
  renderHistory(getHistory());
  restoreAudioStates(saved);
}

function saveFilters() {
  const vals = {};
  FILTER_IDS.forEach(id => { vals[id] = (document.getElementById(id) || {}).value || ''; });
  localStorage.setItem('histFilters', JSON.stringify(vals));
}

function restoreFilters() {
  let vals = {};
  try { vals = JSON.parse(localStorage.getItem('histFilters') || '{}'); } catch(_) {}
  FILTER_IDS.forEach(id => {
    const el = document.getElementById(id);
    if (el && vals[id]) el.value = vals[id];
  });
}

function onHideRwtChange(cb) {
  hideTests = cb.checked;
  localStorage.setItem('hideTests', hideTests);
  render(allAlerts);
}

// ── Configurable Test Alert Modal ────────────────────────────────────────────
const _TEST_PRIO_MAP = {};
let _testSelectBuilt = false;

function _ensureTestSelect() {
  if (_testSelectBuilt) return;
  const sel = document.getElementById('test-eee');
  if (!sel) return;
  sel.innerHTML = TEST_CATALOG.map(([group, items]) =>
    `<optgroup label="${esc(group)}">` +
    items.map(([code, name, prio]) => {
      _TEST_PRIO_MAP[code] = prio;
      return `<option value="${esc(code)}"${code === 'TOR' ? ' selected' : ''}>${esc(code)} — ${esc(name)}</option>`;
    }).join('') +
    `</optgroup>`
  ).join('');
  _testSelectBuilt = true;
  onTestEventChange();
}

function onTestEventChange() {
  const sel = document.getElementById('test-eee');
  const badge = document.getElementById('test-prio-badge');
  if (!sel || !badge) return;
  const prio = _TEST_PRIO_MAP[sel.value] || 3;
  const cls = PC(prio);
  badge.textContent = `${PL(prio)} (P${prio})`;
  badge.className = `badge ${cls}`;
}

function pickTestPreset(code) {
  _ensureTestSelect();
  const sel = document.getElementById('test-eee');
  if (sel) {
    sel.value = code;
    onTestEventChange();
  }
}

function updateDryRunHint() {
  const dry = (document.getElementById('test-dryrun') || {}).checked;
  const hint = document.getElementById('test-mode-hint');
  if (!hint) return;
  if (dry) {
    hint.className = 'auth-alert ok';
    hint.innerHTML = 'Dry-run mode: renders on the dashboard &amp; map only — Apprise, Web Push, and MQTT stay silent.';
  } else {
    hint.className = 'auth-alert err';
    hint.innerHTML = 'Live pipeline mode: fires real notifications (Apprise, Web Push, and MQTT) prefixed with <strong>[TEST]</strong>.';
  }
}

function openTestModal() {
  const modal = document.getElementById('test-modal');
  if (!modal) return;
  _ensureTestSelect();
  updateDryRunHint();
  modal.style.display = 'flex';
}

function closeTestModal() {
  const modal = document.getElementById('test-modal');
  if (modal) modal.style.display = 'none';
}

function onModalBackdrop(e) {
  if (e.target && e.target.id === 'test-modal') closeTestModal();
}

document.addEventListener('keydown', e => {
  if (e.key === 'Escape') closeTestModal();
});

async function submitTestAlert(e) {
  e.preventDefault();
  const submitBtn = document.getElementById('test-submit-btn');
  const headBtn = document.getElementById('test-btn');
  const payload = {
    eee: (document.getElementById('test-eee') || {}).value || 'DMO',
    duration_mins: parseInt((document.getElementById('test-duration') || {}).value || '15', 10),
    headline: ((document.getElementById('test-headline') || {}).value || '').trim(),
    description: ((document.getElementById('test-desc') || {}).value || '').trim(),
    include_polygon: !!(document.getElementById('test-polygon') || {}).checked,
    dry_run: !!(document.getElementById('test-dryrun') || {}).checked,
  };

  if (submitBtn) { submitBtn.disabled = true; submitBtn.textContent = 'Sending…'; }
  try {
    const r = await fetch(APP_BASE + '/api/test-alert', {
      method: 'POST',
      headers: _authHeaders(),
      body: JSON.stringify(payload),
    });
    if (r.status === 401) {
      window.location.href = `${APP_BASE}/login?next=${encodeURIComponent(window.location.pathname)}`;
      return;
    }
    if (!r.ok) {
      let msg = 'Failed to send test alert.';
      try { msg = (await r.json()).error || msg; } catch (_) {}
      alert(msg);
      return;
    }
    // Ensure test alerts are visible so the admin immediately sees the injected card
    if (hideTests) {
      hideTests = false;
      localStorage.setItem('hideTests', 'false');
      const cb = document.getElementById('hide-rwt');
      if (cb) cb.checked = false;
      render(allAlerts);
    }
    closeTestModal();
    if (headBtn) {
      headBtn.textContent = payload.dry_run ? 'Dry-run sent ✓' : 'Test sent ✓';
      setTimeout(() => { headBtn.textContent = 'Send test alert'; }, 3500);
    }
  } catch (_) {
    alert('Failed to send test alert.');
  } finally {
    if (submitBtn) { submitBtn.disabled = false; submitBtn.textContent = 'Send Test Alert'; }
  }
}

function render(alerts) {
  allAlerts = alerts;
  applyTestUI();
  const now = Date.now() / 1000;
  const vis = hideTests ? alerts.filter(a => !isTestAlert(a)) : alerts;
  const active  = vis.filter(a => a.expires_at && a.expires_at > now);

  const saved = saveAudioStates();
  const openMaps = saveOpenMaps();
  const openText = saveOpenPanels('fulltext');
  const openRevs = saveOpenPanels('revisions');
  destroyMaps();

  document.getElementById('active').innerHTML = active.length
    ? active.map(a => card(a, true)).join('')
    : '<div class="empty">No active alerts.</div>';

  renderHistory(getHistory());
  restoreAudioStates(saved);
  restoreOpenMaps(openMaps);
  restoreOpenPanels('fulltext', openText);
  restoreOpenPanels('revisions', openRevs);
  initOpenMaps();
}

setInterval(tickCountdowns, 1000);

async function pollStatus() {
  try {
    const r = await fetch(APP_BASE + '/api/status');
    if (r.ok) {
      const st = await r.json();
      renderSourceHealth(st);
      if (st.map && st.map.zoom_max) _mapMeta = st.map;
    }
  } catch(_) {}
  setTimeout(pollStatus, 30000);
}

function healthChip(cls, label, ok) {
  return `<span class="src-badge ${cls}" style="${ok ? '' : 'opacity:.4'}"` +
         ` title="${ok ? 'online' : 'down'}">${esc(label)} ${ok ? '●' : '○'}</span>`;
}

function renderSourceHealth(st) {
  const radio = st.radio || {};
  const nwws  = st.nwws  || {};
  const api   = st.api   || {};
  const now = Date.now() / 1000;
  const chips = [];
  const radioLive = !!(radio.enabled && radio.alive);

  // Only show the Live Radio player bar while an SDR tuner is actually streaming audio
  const playerWrap = document.getElementById('live-player');
  if (playerWrap) {
    playerWrap.style.display = radioLive ? '' : 'none';
    if (!radioLive) {
      const aud = document.getElementById('live-audio');
      if (aud && !aud.paused) { try { aud.pause(); } catch (_) {} }
    }
  }

  if (radio.enabled) {
    const ok = !!radio.alive;
    const freq = st.frequency && st.frequency !== '—' ? `${st.frequency} MHz` : 'RADIO';
    chips.push(healthChip('src-radio', ok ? freq : 'RADIO', ok));
  }
  if (nwws.enabled) {
    chips.push(healthChip('src-nwws', 'NWWS', !!nwws.connected));
  }
  if (api.enabled) {
    const ok = !!(api.last_success_ts && (now - api.last_success_ts) < 600);
    chips.push(healthChip('src-api', 'API', ok));
  }
  const el = document.getElementById('src-health');
  if (el) el.innerHTML = chips.join('');
}

function setUpdated(text) {
  const el = document.getElementById('status');
  if (el) el.textContent = text;
}

function connectSSE() {
  const es = new EventSource(APP_BASE + '/events');
  es.onopen = () => setUpdated('live');
  es.onmessage = (e) => {
    render(JSON.parse(e.data));
    setUpdated(`updated ${new Date().toLocaleTimeString()}`);
  };
  es.addEventListener('ping', () => {
    const cur = (document.getElementById('status') || {}).textContent;
    if (cur === 'live' || cur === 'loading…') setUpdated('live');
  });
  es.onerror = () => setUpdated('reconnecting…');
}

// ── Web Push ──────────────────────────────────────────────────────────────────
let _swReg = null;

function _b64ToUint8(b64) {
  const pad = '='.repeat((4 - b64.length % 4) % 4);
  const raw = atob((b64 + pad).replace(/-/g, '+').replace(/_/g, '/'));
  return Uint8Array.from(raw, c => c.charCodeAt(0));
}

function _buildEventGrid(checkedCodes) {
  document.getElementById('notif-groups').innerHTML = EAS_GROUPS.map(([group, codes]) =>
    `<div><div class="notif-group-label">${esc(group)}</div>` +
    codes.map(([code, name]) =>
      `<label class="notif-code"><input type="checkbox" value="${esc(code)}"` +
      (checkedCodes && checkedCodes.includes(code) ? ' checked' : '') +
      ` onchange="_saveCustomCodes()"><span>${esc(code)}</span> ${esc(name)}</label>`
    ).join('') + '</div>'
  ).join('');
}

async function _saveCustomCodes() {
  const sub = await _swReg.pushManager.getSubscription();
  if (!sub) return;
  const codes = Array.from(document.querySelectorAll('#notif-groups input:checked')).map(el => el.value);
  await fetch(APP_BASE + '/push/subscribe', {
    method: 'POST',
    headers: _authHeaders(),
    body: JSON.stringify({subscription: sub.toJSON(), eventCodes: codes}),
  });
}

function toggleCustomPanel() {
  const panel  = document.getElementById('notif-panel');
  const toggle = document.getElementById('notif-toggle');
  const opening = panel.style.display === 'none';
  panel.style.display  = opening ? '' : 'none';
  toggle.textContent   = opening ? '▴' : '▾';
}

async function _restorePrefs(sub) {
  try {
    const r = await fetch(APP_BASE + '/push/info?endpoint=' + encodeURIComponent(sub.endpoint));
    if (!r.ok) return;
    const {minPriority, eventCodes} = await r.json();
    const sel    = document.getElementById('notif-priority');
    const panel  = document.getElementById('notif-panel');
    const toggle = document.getElementById('notif-toggle');
    if (eventCodes !== null) {
      sel.value = 'custom';
      _buildEventGrid(eventCodes);
      panel.style.display  = 'none';
      toggle.style.display = '';
      toggle.textContent   = '▾';
    } else {
      sel.value            = String(minPriority || 3);
      panel.style.display  = 'none';
      toggle.style.display = 'none';
    }
  } catch(_) {}
}

async function initPush() {
  if (!PUSH_ENABLED) return;
  if (!('serviceWorker' in navigator) || !('PushManager' in window)) return;
  try {
    _swReg = await navigator.serviceWorker.ready;
    document.getElementById('notif-bar').style.display = '';
    await _refreshPushUI();
  } catch(_) {}
}

async function _refreshPushUI() {
  const sub   = await _swReg.pushManager.getSubscription();
  const perm  = Notification.permission;
  const dot   = document.getElementById('notif-dot');
  const btn   = document.getElementById('notif-btn');
  const sel   = document.getElementById('notif-priority');
  const panel = document.getElementById('notif-panel');
  dot.className = 'notif-dot';
  if (perm === 'denied') {
    dot.classList.add('denied');
    btn.textContent = 'Blocked in browser';
    btn.disabled = true;
    sel.style.display = 'none';
    panel.style.display = 'none';
  } else if (sub) {
    dot.classList.add('active');
    btn.textContent = 'Disable';
    btn.disabled = false;
    btn.onclick = _disablePush;
    sel.style.display = '';
    await _restorePrefs(sub);
  } else {
    btn.textContent = 'Enable';
    btn.disabled = false;
    btn.onclick = _enablePush;
    sel.style.display = 'none';
    panel.style.display = 'none';
  }
}

async function _enablePush() {
  const perm = await Notification.requestPermission();
  if (perm !== 'granted') { await _refreshPushUI(); return; }
  const {key} = await fetch(APP_BASE + '/push/vapid-public-key').then(r => r.json());
  const sub = await _swReg.pushManager.subscribe({
    userVisibleOnly: true,
    applicationServerKey: _b64ToUint8(key),
  });
  await fetch(APP_BASE + '/push/subscribe', {
    method: 'POST',
    headers: _authHeaders(),
    body: JSON.stringify({subscription: sub.toJSON(), minPriority: 3}),
  });
  await _refreshPushUI();
}

async function _disablePush() {
  const sub = await _swReg.pushManager.getSubscription();
  if (sub) {
    await fetch(APP_BASE + '/push/unsubscribe', {
      method: 'POST',
      headers: _authHeaders(),
      body: JSON.stringify({endpoint: sub.endpoint}),
    });
    await sub.unsubscribe();
  }
  document.getElementById('notif-panel').style.display = 'none';
  await _refreshPushUI();
}

async function updatePriority() {
  const val    = document.getElementById('notif-priority').value;
  const panel  = document.getElementById('notif-panel');
  const toggle = document.getElementById('notif-toggle');
  if (val === 'custom') {
    if (!document.getElementById('notif-groups').children.length) _buildEventGrid(null);
    panel.style.display  = '';
    toggle.style.display = '';
    toggle.textContent   = '▴';
    return;
  }
  panel.style.display  = 'none';
  toggle.style.display = 'none';
  const sub = await _swReg.pushManager.getSubscription();
  if (!sub) return;
  await fetch(APP_BASE + '/push/subscribe', {
    method: 'POST',
    headers: _authHeaders(),
    body: JSON.stringify({subscription: sub.toJSON(), minPriority: parseInt(val, 10), eventCodes: null}),
  });
}

// ── Accessible Color Themes (WCAG 2.1 AA / AAA) ──────────────────────────────
const VALID_THEMES = new Set(['auto', 'dark', 'light', 'rose', 'sakura', 'ocean', 'high-contrast']);

function currentTheme() {
  const stored = localStorage.getItem('theme');
  if (stored && VALID_THEMES.has(stored)) return stored;
  const def = document.documentElement.getAttribute('data-default-theme') || 'auto';
  return VALID_THEMES.has(def) ? def : 'auto';
}
function setTheme(t) {
  const chosen = VALID_THEMES.has(t) ? t : 'auto';
  if (chosen === 'auto') document.documentElement.removeAttribute('data-theme');
  else document.documentElement.setAttribute('data-theme', chosen);
  localStorage.setItem('theme', chosen);
  syncThemeSelect();
}
function syncThemeSelect() {
  const sel = document.getElementById('theme-select');
  if (sel) sel.value = currentTheme();
}
syncThemeSelect();

// Only initialize dashboard widgets when on the main dashboard view
if (document.getElementById('active')) {
  const hideCb = document.getElementById('hide-rwt');
  if (hideCb) hideCb.checked = hideTests;
  restoreFilters();
  applyTestUI();
  pollStatus();
  connectSSE();
  initPush();

  // Live radio — green dot while playing, auto-reconnect on stream end
  (function() {
    const audio = document.getElementById('live-audio');
    const dot   = document.getElementById('live-dot');
    if (!audio) return;

    audio.addEventListener('playing', () => dot.classList.add('connected'));
    audio.addEventListener('pause',   () => dot.classList.remove('connected'));
    audio.addEventListener('ended',   reconnect);
    audio.addEventListener('error',   () => { dot.classList.remove('connected'); setTimeout(reconnect, 5000); });

    function reconnect() {
      if (audio.paused) return;
      dot.classList.remove('connected');
      audio.src = APP_BASE + '/stream?' + Date.now();
      audio.play().catch(() => {});
    }
  })();

  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.register(APP_BASE + '/sw.js', {scope: APP_BASE + '/'});
  }
}
