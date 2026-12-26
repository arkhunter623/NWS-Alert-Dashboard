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

const _HAIL_LABELS = {
  '0.25': 'Pea', '0.5': 'Marble', '0.75': 'Penny', '0.88': 'Nickel',
  '1': 'Quarter', '1.25': 'Half Dollar', '1.5': 'Ping Pong',
  '1.75': 'Golf Ball', '2': 'Hen Egg', '2.5': 'Tennis Ball',
  '2.75': 'Baseball', '3': 'Teacup', '4': 'Softball',
};

function _parseJsonObj(val) {
  if (!val) return null;
  if (typeof val === 'object') return val;
  try { return JSON.parse(val); } catch (_) { return null; }
}

function ibwChipsHtml(a) {
  const h = _parseJsonObj(a.hazards) || {};
  const m = _parseJsonObj(a.storm_motion);
  const chips = [];

  if (h.emergency) chips.push(['crit', 'EMERGENCY']);
  if (h.pds) chips.push(['crit', 'PDS']);
  if (a.is_escalation && !h.emergency && !h.pds) chips.push(['crit', 'ESCALATED']);

  if (h.tornado_detection) {
    const cls = h.tornado_detection === 'OBSERVED' ? 'crit'
              : (h.tornado_detection === 'RADAR INDICATED' ? 'high' : 'mod');
    chips.push([cls, `TORNADO: ${h.tornado_detection}`]);
  }
  if (h.tornado_damage_threat) {
    chips.push(['crit', `TOR THREAT: ${h.tornado_damage_threat}`]);
  }
  if (h.thunderstorm_damage_threat) {
    const cls = h.thunderstorm_damage_threat === 'DESTRUCTIVE' ? 'crit' : 'high';
    chips.push([cls, `SVR THREAT: ${h.thunderstorm_damage_threat}`]);
  }
  if (h.flash_flood_detection) {
    const cls = h.flash_flood_detection === 'OBSERVED' ? 'crit' : 'high';
    chips.push([cls, `FLOOD: ${h.flash_flood_detection}`]);
  }
  if (h.flash_flood_damage_threat) {
    const cls = h.flash_flood_damage_threat === 'CATASTROPHIC' ? 'crit' : 'high';
    chips.push([cls, `FLOOD THREAT: ${h.flash_flood_damage_threat}`]);
  }
  if (h.snow_squall_impact) {
    chips.push([h.snow_squall_impact === 'SIGNIFICANT' ? 'high' : 'mod',
                `SQUALL: ${h.snow_squall_impact}`]);
  }
  if (h.waterspout_detection) {
    chips.push(['mod', `WATERSPOUT: ${h.waterspout_detection}`]);
  }
  if (h.max_wind_mph) {
    const cls = h.max_wind_mph >= 80 ? 'crit' : (h.max_wind_mph >= 65 ? 'high' : '');
    chips.push([cls, `WIND: ${h.max_wind_mph} MPH`]);
  }
  if (h.max_hail_in) {
    const lbl = _HAIL_LABELS[String(Number(h.max_hail_in))];
    const cls = h.max_hail_in >= 2.0 ? 'crit' : (h.max_hail_in >= 1.25 ? 'high' : '');
    chips.push([cls, `HAIL: ${h.max_hail_in}"${lbl ? ' (' + lbl + ')' : ''}`]);
  }
  if (m && m.toward_compass && m.speed_mph) {
    chips.push(['', `MOVING ${m.toward_compass} @ ${m.speed_mph} MPH`]);
  }

  if (!chips.length) return '';
  return `<div class="ibw-chips">${chips.map(([cls, txt]) =>
    `<span class="ibw-chip${cls ? ' ' + cls : ''}">${esc(txt)}</span>`
  ).join('')}</div>`;
}

function headlineHtml(a) {
  const headline = (a.headline || '').trim();
  const headDiv  = headline ? `<div class="headline">${esc(headline)}</div>` : '';
  const areasDiv = a.areas ? `<div class="areas-line">${esc(a.areas)}</div>` : '';
  return headDiv + areasDiv + ibwChipsHtml(a);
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
  } else if (active && a.is_test) {
    if (a.vtec_key) {
      btns.push(`<button class="dismiss-btn" data-id="${esc(a.id)}" onclick="openTestModalForUpdate(this.dataset.id)" title="Escalate or revise this active test alert in place (fires MQTT kind='update')">Escalate / Update</button>`);
      btns.push(`<button class="dismiss-btn" data-id="${esc(a.id)}" onclick="cancelTestAlert(this)" title="Cancel this test alert early and emit MQTT /clear (clear_reason='cancelled')">End (MQTT Clear)</button>`);
    }
    btns.push(`<button class="dismiss-btn delete-btn" data-id="${esc(a.id)}" onclick="deleteAlert(this)" title="Permanently delete test alert and its map file">Delete</button>`);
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

// ── Configurable Test Alert & Smart-Home Simulator Modal ─────────────────────
const _TEST_PRIO_MAP = {};
let _testSelectBuilt = false;

const _COMPASS_DEG_MAP = {
  N: 0, NNE: 22, NE: 45, ENE: 68, E: 90, ESE: 112, SE: 135, SSE: 158,
  S: 180, SSW: 202, SW: 225, WSW: 248, W: 270, WNW: 292, NW: 315, NNW: 338,
};

const _TEST_SCENARIOS = {
  tor_observed_leo: {
    eee: 'TOR', poly: 'inside', spotter: 'leo_spotters', dir: 'NE', spd: 40,
    torDet: 'OBSERVED', torThreat: '', svrThreat: '', wind: '', hail: '1.75',
    ffDet: '', ffThreat: '', sq: '', ws: '', pds: false, emerg: false,
  },
  tor_pds: {
    eee: 'TOR', poly: 'inside', spotter: 'leo_spotters', dir: 'ENE', spd: 45,
    torDet: 'OBSERVED', torThreat: 'CONSIDERABLE', svrThreat: '', wind: '', hail: '2.50',
    ffDet: '', ffThreat: '', sq: '', ws: '', pds: true, emerg: false,
  },
  tor_emergency: {
    eee: 'TOR', poly: 'inside', spotter: 'em_leo', dir: 'ENE', spd: 50,
    torDet: 'OBSERVED', torThreat: 'CATASTROPHIC', svrThreat: '', wind: '', hail: '2.75',
    ffDet: '', ffThreat: '', sq: '', ws: '', pds: true, emerg: true,
  },
  tor_radar: {
    eee: 'TOR', poly: 'inside', spotter: 'radar', dir: 'ENE', spd: 35,
    torDet: 'RADAR INDICATED', torThreat: '', svrThreat: '', wind: '', hail: '1.25',
    ffDet: '', ffThreat: '', sq: '', ws: '', pds: false, emerg: false,
  },
  tor_nearmiss: {
    eee: 'TOR', poly: 'near', spotter: 'spotters', dir: 'N', spd: 30,
    torDet: 'OBSERVED', torThreat: '', svrThreat: '', wind: '', hail: '1.50',
    ffDet: '', ffThreat: '', sq: '', ws: '', pds: false, emerg: false,
  },
  svr_destructive: {
    eee: 'SVR', poly: 'inside', spotter: 'spotters', dir: 'E', spd: 50,
    torDet: 'POSSIBLE', torThreat: '', svrThreat: 'DESTRUCTIVE', wind: '85', hail: '2.75',
    ffDet: '', ffThreat: '', sq: '', ws: '', pds: false, emerg: false,
  },
  svr_standard: {
    eee: 'SVR', poly: 'inside', spotter: 'radar', dir: 'E', spd: 40,
    torDet: 'POSSIBLE', torThreat: '', svrThreat: '', wind: '65', hail: '1.00',
    ffDet: '', ffThreat: '', sq: '', ws: '', pds: false, emerg: false,
  },
  ffw_emergency: {
    eee: 'FFW', poly: 'inside', spotter: 'em_leo', dir: 'NONE', spd: 20,
    torDet: '', torThreat: '', svrThreat: '', wind: '', hail: '',
    ffDet: 'OBSERVED', ffThreat: 'CATASTROPHIC', sq: '', ws: '', pds: false, emerg: true,
  },
  sqw_significant: {
    eee: 'SQW', poly: 'inside', spotter: 'radar', dir: 'SE', spd: 45,
    torDet: '', torThreat: '', svrThreat: '', wind: '50', hail: '',
    ffDet: '', ffThreat: '', sq: 'SIGNIFICANT', ws: '', pds: false, emerg: false,
  },
  rmt_monthly: {
    eee: 'RMT', poly: 'none', spotter: 'radar', dir: 'NONE', spd: 25,
    torDet: '', torThreat: '', svrThreat: '', wind: '', hail: '',
    ffDet: '', ffThreat: '', sq: '', ws: '', pds: false, emerg: false,
  },
};

function _setVal(id, val) {
  const el = document.getElementById(id);
  if (el) el.value = val ?? '';
}

function _setChk(id, val) {
  const el = document.getElementById(id);
  if (el) el.checked = !!val;
}

function _activeTestAlerts() {
  const now = Date.now() / 1000;
  return allAlerts.filter(a => a.is_test && a.vtec_key && a.expires_at && a.expires_at > now);
}

function _populateTargetSelect(preferredId) {
  const sel = document.getElementById('test-target-id');
  if (!sel) return;
  const list = _activeTestAlerts();
  if (!list.length) {
    sel.innerHTML = '<option value="">(No active test alerts found — issue a NEW test first)</option>';
    return;
  }
  sel.innerHTML = list.map(a =>
    `<option value="${esc(a.id)}"${a.id === preferredId ? ' selected' : ''}>` +
    `${esc(a.eee || '?')} — ${esc(a.event_name)} (${esc(fmtClock(a.alert_time))})</option>`
  ).join('');
}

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
  applyTestScenario('tor_radar');
}

function _applyEventDefaults(eee) {
  if (eee === 'TOR') applyTestScenario('tor_radar', true);
  else if (eee === 'SVR') applyTestScenario('svr_standard', true);
  else if (eee === 'FFW') {
    _setVal('test-poly-mode', 'inside'); _setVal('test-spotter', 'gauges');
    _setVal('test-mot-dir', 'NONE');
    _setVal('test-tor-det', ''); _setVal('test-tor-threat', ''); _setVal('test-svr-threat', '');
    _setVal('test-wind', ''); _setVal('test-hail', '');
    _setVal('test-ff-det', 'RADAR INDICATED'); _setVal('test-ff-threat', '');
    _setVal('test-sq-impact', ''); _setVal('test-ws-det', '');
    _setChk('test-pds', false); _setChk('test-emerg', false);
  } else if (eee === 'SQW') applyTestScenario('sqw_significant', true);
  else if (eee === 'EWW') {
    _setVal('test-poly-mode', 'inside'); _setVal('test-spotter', 'radar');
    _setVal('test-mot-dir', 'E'); _setVal('test-mot-spd', '65');
    _setVal('test-tor-det', ''); _setVal('test-tor-threat', ''); _setVal('test-svr-threat', '');
    _setVal('test-wind', '115'); _setVal('test-hail', '');
    _setVal('test-ff-det', ''); _setVal('test-ff-threat', '');
    _setVal('test-sq-impact', ''); _setVal('test-ws-det', '');
    _setChk('test-pds', false); _setChk('test-emerg', false);
  } else if (eee === 'SMW') {
    _setVal('test-poly-mode', 'inside'); _setVal('test-spotter', 'radar');
    _setVal('test-mot-dir', 'SE'); _setVal('test-mot-spd', '35');
    _setVal('test-tor-det', ''); _setVal('test-tor-threat', ''); _setVal('test-svr-threat', '');
    _setVal('test-wind', '50'); _setVal('test-hail', '0.75');
    _setVal('test-ff-det', ''); _setVal('test-ff-threat', '');
    _setVal('test-sq-impact', ''); _setVal('test-ws-det', 'POSSIBLE');
    _setChk('test-pds', false); _setChk('test-emerg', false);
  } else {
    _setVal('test-poly-mode', TEST_EEE.has(eee) ? 'none' : 'inside');
    _setVal('test-spotter', 'radar');
    _setVal('test-mot-dir', 'NONE');
    _setVal('test-tor-det', ''); _setVal('test-tor-threat', ''); _setVal('test-svr-threat', '');
    _setVal('test-wind', ''); _setVal('test-hail', '');
    _setVal('test-ff-det', ''); _setVal('test-ff-threat', '');
    _setVal('test-sq-impact', ''); _setVal('test-ws-det', '');
    _setChk('test-pds', false); _setChk('test-emerg', false);
  }
}

function onTestEventChange(resetDefaults) {
  const sel = document.getElementById('test-eee');
  const badge = document.getElementById('test-prio-badge');
  if (!sel || !badge) return;
  const prio = _TEST_PRIO_MAP[sel.value] || 3;
  const cls = PC(prio);
  badge.textContent = `${PL(prio)} (P${prio})`;
  badge.className = `badge ${cls}`;
  if (resetDefaults) _applyEventDefaults(sel.value);
  updateTestPreview();
}

function applyTestScenario(key, keepEvent) {
  _ensureTestSelect();
  const s = _TEST_SCENARIOS[key];
  if (!s) return;
  const actSel = document.getElementById('test-action');
  if (actSel && actSel.value === 'CAN') {
    actSel.value = 'NEW';
    onTestActionChange();
  }
  if (!keepEvent && s.eee) {
    const sel = document.getElementById('test-eee');
    if (sel && !sel.disabled) sel.value = s.eee;
  }
  _setVal('test-poly-mode', s.poly);
  _setVal('test-spotter', s.spotter);
  _setVal('test-mot-dir', s.dir);
  _setVal('test-mot-spd', s.spd);
  _setVal('test-tor-det', s.torDet);
  _setVal('test-tor-threat', s.torThreat);
  _setVal('test-svr-threat', s.svrThreat);
  _setVal('test-wind', s.wind);
  _setVal('test-hail', s.hail);
  _setVal('test-ff-det', s.ffDet);
  _setVal('test-ff-threat', s.ffThreat);
  _setVal('test-sq-impact', s.sq);
  _setVal('test-ws-det', s.ws);
  _setChk('test-pds', s.pds);
  _setChk('test-emerg', s.emerg);
  onTestEventChange(false);
}

function onThreatAutoFlags() {
  const tt = (document.getElementById('test-tor-threat') || {}).value || '';
  const ft = (document.getElementById('test-ff-threat') || {}).value || '';
  if (tt === 'CATASTROPHIC' || ft === 'CATASTROPHIC') {
    _setChk('test-emerg', true);
    if (tt === 'CATASTROPHIC') _setChk('test-pds', true);
  } else if (tt === 'CONSIDERABLE') {
    _setChk('test-pds', true);
  }
  updateTestPreview();
}

function onTestActionChange(preferredId) {
  const action = (document.getElementById('test-action') || {}).value || 'NEW';
  const targetWrap = document.getElementById('test-target-wrap');
  const cfgWrap = document.getElementById('test-config-fields');
  const eeeSel = document.getElementById('test-eee');
  const submitBtn = document.getElementById('test-submit-btn');

  if (action === 'NEW') {
    if (targetWrap) targetWrap.style.display = 'none';
    if (cfgWrap) cfgWrap.style.display = '';
    if (eeeSel) eeeSel.disabled = false;
    if (submitBtn) submitBtn.textContent = 'Send Test Alert';
  } else {
    if (targetWrap) targetWrap.style.display = '';
    _populateTargetSelect(preferredId);
    if (cfgWrap) cfgWrap.style.display = action === 'CAN' ? 'none' : '';
    if (eeeSel) eeeSel.disabled = true;
    onTestTargetChange();
    if (submitBtn) {
      submitBtn.textContent = action === 'CAN'
        ? 'Cancel Test & Send MQTT /clear'
        : 'Send Test Update / Escalation';
    }
  }
  updateTestPreview();
}

function onTestTargetChange() {
  const action = (document.getElementById('test-action') || {}).value || 'NEW';
  if (action === 'NEW') return;
  const tid = (document.getElementById('test-target-id') || {}).value || '';
  const row = allAlerts.find(x => x.id === tid);
  if (!row) return;
  const eeeSel = document.getElementById('test-eee');
  if (eeeSel && row.eee) {
    eeeSel.value = row.eee;
    onTestEventChange(false);
  }
}

function _collectTestHazards() {
  const windRaw = ((document.getElementById('test-wind') || {}).value || '').trim();
  const hailRaw = ((document.getElementById('test-hail') || {}).value || '').trim();
  return {
    tornado_detection: (document.getElementById('test-tor-det') || {}).value || null,
    tornado_damage_threat: (document.getElementById('test-tor-threat') || {}).value || null,
    thunderstorm_damage_threat: (document.getElementById('test-svr-threat') || {}).value || null,
    flash_flood_detection: (document.getElementById('test-ff-det') || {}).value || null,
    flash_flood_damage_threat: (document.getElementById('test-ff-threat') || {}).value || null,
    snow_squall_impact: (document.getElementById('test-sq-impact') || {}).value || null,
    waterspout_detection: (document.getElementById('test-ws-det') || {}).value || null,
    max_wind_mph: windRaw ? parseInt(windRaw, 10) : null,
    max_hail_in: hailRaw ? parseFloat(hailRaw) : null,
    pds: !!(document.getElementById('test-pds') || {}).checked,
    emergency: !!(document.getElementById('test-emerg') || {}).checked,
  };
}

function _collectTestMotion() {
  const dir = (document.getElementById('test-mot-dir') || {}).value || 'NONE';
  if (!dir || dir === 'NONE') return {toward_compass: 'NONE'};
  const spd = parseInt((document.getElementById('test-mot-spd') || {}).value || '35', 10) || 35;
  return {toward_compass: dir, speed_mph: spd};
}

function updateTestPreview() {
  const box = document.getElementById('test-mqtt-preview');
  if (!box) return;
  const action = (document.getElementById('test-action') || {}).value || 'NEW';
  const eee = (document.getElementById('test-eee') || {}).value || 'TOR';
  const dry = !!(document.getElementById('test-dryrun') || {}).checked;
  if (dry) {
    box.innerHTML = '<strong>MQTT Preview:</strong> <em>Skipped (dashboard-only dry run checked).</em>';
    return;
  }
  if (action === 'CAN') {
    box.innerHTML = '<strong>MQTT Preview:</strong> Publishes <code>{topic}/clear</code> with ' +
      '<code>kind: "clear"</code>, <code>clear_reason: "cancelled"</code>, <code>is_test: 1</code> ' +
      '+ refreshes retained <code>{topic}/active</code>.';
    return;
  }

  const poly = (document.getElementById('test-poly-mode') || {}).value || 'inside';
  const h = _collectTestHazards();
  const m = _collectTestMotion();
  const kind = action === 'NEW' ? 'new' : 'update';
  const proxTxt = poly === 'inside' ? 'true (0.0 mi)'
                : (poly === 'near' ? 'false (~3.5 mi)'
                : (poly === 'far' ? 'false (~15.4 mi)' : 'null (no polygon)'));
  const bits = [
    `<code>kind: "${kind}"</code>`,
    `<code>is_test: 1</code>`,
    `<code>eee: "${esc(eee)}"</code>`,
    `<code>in_polygon: ${proxTxt}</code>`,
  ];
  if (h.pds || h.emergency || (action !== 'NEW' && h.tornado_detection === 'OBSERVED')) {
    bits.push('<code>is_escalation: true</code>');
  }
  if (h.tornado_detection) bits.push(`<code>tornado_detection: "${esc(h.tornado_detection)}"</code>`);
  if (h.tornado_damage_threat) bits.push(`<code>tornado_damage_threat: "${esc(h.tornado_damage_threat)}"</code>`);
  if (h.thunderstorm_damage_threat) bits.push(`<code>thunderstorm_damage_threat: "${esc(h.thunderstorm_damage_threat)}"</code>`);
  if (h.flash_flood_detection) bits.push(`<code>flash_flood_detection: "${esc(h.flash_flood_detection)}"</code>`);
  if (h.flash_flood_damage_threat) bits.push(`<code>flash_flood_damage_threat: "${esc(h.flash_flood_damage_threat)}"</code>`);
  if (h.snow_squall_impact) bits.push(`<code>snow_squall_impact: "${esc(h.snow_squall_impact)}"</code>`);
  if (h.waterspout_detection) bits.push(`<code>waterspout_detection: "${esc(h.waterspout_detection)}"</code>`);
  if (h.max_wind_mph) bits.push(`<code>max_wind_mph: ${h.max_wind_mph}</code>`);
  if (h.max_hail_in) bits.push(`<code>max_hail_in: ${h.max_hail_in}</code>`);
  if (h.pds) bits.push('<code>pds: true</code>');
  if (h.emergency) bits.push('<code>emergency: true</code>');
  if (m.toward_compass && m.toward_compass !== 'NONE') {
    const tdeg = _COMPASS_DEG_MAP[m.toward_compass] ?? 68;
    const fdeg = (tdeg + 180) % 360;
    const kt = Math.max(1, Math.round(m.speed_mph / 1.15078));
    bits.push(`<code>storm_motion: ${esc(m.toward_compass)} (${tdeg}&deg;) @ ${m.speed_mph} mph / ${kt} kt (from ${fdeg}&deg;)</code>`);
  } else {
    bits.push('<code>storm_motion: null</code>');
  }
  if ((document.getElementById('test-mqtt-active') || {}).checked) {
    bits.push('<code>+ retained /active</code>');
  }
  const locWarn = !RADAR.home
    ? '<br><em>Tip: Configure <code>LOCATION</code> (lat,lon) in Admin &rarr; General &amp; UI so live MQTT computes <code>in_polygon</code>.</em>'
    : '';
  box.innerHTML = `<strong>MQTT Payload Preview:</strong> ${bits.join(' &middot; ')}${locWarn}`;
}

function updateDryRunHint() {
  const dry = (document.getElementById('test-dryrun') || {}).checked;
  const hint = document.getElementById('test-mode-hint');
  if (hint) {
    if (dry) {
      hint.className = 'auth-alert ok';
      hint.innerHTML = 'Dry-run mode: renders on the dashboard &amp; map only — Apprise, Web Push, and MQTT stay silent.';
    } else {
      hint.className = 'auth-alert err';
      hint.innerHTML = 'Live pipeline mode: fires real notifications (Apprise, Web Push, and MQTT) prefixed with <strong>[TEST]</strong>. ' +
                       '<em>(If a Node-RED Function checks <code>if (a.is_test) return null;</code>, allow <code>is_test === 1</code> while testing.)</em>';
    }
  }
  updateTestPreview();
}

function openTestModal() {
  const modal = document.getElementById('test-modal');
  if (!modal) return;
  _ensureTestSelect();
  _setVal('test-action', 'NEW');
  onTestActionChange();
  updateDryRunHint();
  modal.style.display = 'flex';
}

function openTestModalForUpdate(alertId) {
  const modal = document.getElementById('test-modal');
  if (!modal) return;
  _ensureTestSelect();
  const row = allAlerts.find(x => x.id === alertId);
  _setVal('test-action', 'CON');
  onTestActionChange(alertId);
  if (row) {
    const h = _parseJsonObj(row.hazards) || {};
    const m = _parseJsonObj(row.storm_motion);
    _setVal('test-tor-det', h.tornado_detection || '');
    _setVal('test-tor-threat', h.tornado_damage_threat || '');
    _setVal('test-svr-threat', h.thunderstorm_damage_threat || '');
    _setVal('test-wind', h.max_wind_mph || '');
    _setVal('test-hail', h.max_hail_in ? Number(h.max_hail_in).toFixed(2) : '');
    _setVal('test-ff-det', h.flash_flood_detection || '');
    _setVal('test-ff-threat', h.flash_flood_damage_threat || '');
    _setVal('test-sq-impact', h.snow_squall_impact || '');
    _setVal('test-ws-det', h.waterspout_detection || '');
    _setChk('test-pds', !!h.pds);
    _setChk('test-emerg', !!h.emergency);
    _setChk('test-mqtt-active', !!row.mqtt_include_active);
    if (m && m.toward_compass) {
      _setVal('test-mot-dir', m.toward_compass);
      _setVal('test-mot-spd', m.speed_mph || 35);
    } else {
      _setVal('test-mot-dir', 'NONE');
    }
    _setVal('test-poly-mode', row.geometry ? 'inside' : 'none');
  }
  updateDryRunHint();
  modal.style.display = 'flex';
}

async function cancelTestAlert(btn) {
  const id = btn.dataset.id;
  btn.disabled = true;
  try {
    const r = await fetch(APP_BASE + '/api/test-alert', {
      method: 'POST',
      headers: _authHeaders(),
      body: JSON.stringify({vtec_action: 'CAN', target_alert_id: id}),
    });
    if (r.status === 401) {
      window.location.href = `${APP_BASE}/login?next=${encodeURIComponent(window.location.pathname)}`;
      return;
    }
    if (!r.ok) {
      btn.disabled = false;
      let msg = 'Failed to cancel test alert.';
      try { msg = (await r.json()).error || msg; } catch (_) {}
      alert(msg);
      return;
    }
  } catch (_) {
    btn.disabled = false;
    alert('Failed to cancel test alert.');
  }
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
  const action = (document.getElementById('test-action') || {}).value || 'NEW';
  const targetId = (document.getElementById('test-target-id') || {}).value || '';
  if (action !== 'NEW' && !targetId) {
    alert('No active test alert selected to update or cancel.');
    return;
  }
  const polyMode = (document.getElementById('test-poly-mode') || {}).value || 'inside';
  const payload = {
    vtec_action: action,
    target_alert_id: action !== 'NEW' ? targetId : '',
    eee: (document.getElementById('test-eee') || {}).value || 'DMO',
    duration_mins: parseInt((document.getElementById('test-duration') || {}).value || '15', 10),
    polygon_mode: polyMode,
    include_polygon: polyMode !== 'none',
    spotter_source: (document.getElementById('test-spotter') || {}).value || 'radar',
    hazards: _collectTestHazards(),
    storm_motion: _collectTestMotion(),
    headline: ((document.getElementById('test-headline') || {}).value || '').trim(),
    description: ((document.getElementById('test-desc') || {}).value || '').trim(),
    instruction: ((document.getElementById('test-instr') || {}).value || '').trim(),
    mqtt_include_active: !!(document.getElementById('test-mqtt-active') || {}).checked,
    dry_run: !!(document.getElementById('test-dryrun') || {}).checked,
  };

  const origLabel = submitBtn ? submitBtn.textContent : 'Send Test Alert';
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
      headBtn.textContent = action === 'CAN' ? 'Clear sent ✓'
                          : (payload.dry_run ? 'Dry-run sent ✓' : 'Test sent ✓');
      setTimeout(() => { headBtn.textContent = 'Send test alert'; }, 3500);
    }
  } catch (_) {
    alert('Failed to send test alert.');
  } finally {
    if (submitBtn) { submitBtn.disabled = false; submitBtn.textContent = origLabel; }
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
