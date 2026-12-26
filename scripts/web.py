#!/usr/bin/env python3
#
# NWS Alert Dashboard
# Copyright (C) 2026 Rob Wolff <rob@borked.io>
# Licensed under the GNU General Public License v3.0 or later.
#
"""Flask web frontend for NWS Alert Dashboard."""
import os
import sys

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPT_DIR)

import functools
import json
import re
import struct
import threading
import time
from pathlib import Path
from urllib.parse import quote

from flask import (
    Flask,
    Response,
    abort,
    g,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    send_file,
    stream_with_context,
)

import admin_schema
import alerts as alertdb
import auth
import config as cfg
import fips_lookup
import oidc
import push as pushdb
import settings

app = Flask(
    __name__,
    template_folder=str(Path(SCRIPT_DIR) / 'templates'),
    static_folder=None,
)

# Optional reverse-proxy support (e.g. nginx/SWAG/Traefik/Caddy terminating TLS
# or mounting under a sub-path like /radio/). Enable ONLY behind a trusted proxy
# that sets and strips X-Forwarded-* headers authoritatively.
if os.environ.get('TRUST_PROXY', '').strip().lower() in ('1', 'true', 'yes', 'on'):
    from werkzeug.middleware.proxy_fix import ProxyFix
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

# Changes on each container start — forces SW / static asset cache refresh after updates
_BOOT = int(time.time())

DERIVED_JSON = '/alerts/derived_config.json'


# ── Helpers & dynamic configuration ───────────────────────────────────────────

def _base_prefix() -> str:
    """Reverse-proxy mount prefix (request.script_root), restricted to URL-safe chars."""
    return re.sub(r'[^A-Za-z0-9/_-]', '', request.script_root or '')


def _cookie_path() -> str:
    base = _base_prefix()
    return base if base else '/'


def _cookie_secure() -> bool:
    return bool(request.is_secure or cfg.env_bool('AUTH_COOKIE_SECURE', False))


def _json_for_script(obj) -> str:
    """json.dumps safe for embedding inside a <script type="application/json"> tag."""
    return json.dumps(obj).replace('</', '<\\/').replace('<!--', '<\\!--')


_VALID_THEMES = frozenset({'auto', 'dark', 'light', 'rose', 'sakura', 'ocean', 'high-contrast'})


def _default_theme() -> str:
    t = cfg.env('SITE_DEFAULT_THEME', 'auto').strip().lower()
    return t if t in _VALID_THEMES else 'auto'


def _site_title() -> str:
    return cfg.env('SITE_TITLE', 'NWS Alert Dashboard') or 'NWS Alert Dashboard'


def _site_footer() -> str:
    return cfg.env('SITE_FOOTER', '')


def _cached_zone_name(ugc: str) -> str:
    """County/zone name from the offline map cache (fallback for the subtitle)."""
    if not ugc:
        return ''
    p = Path(cfg.env('MAP_CACHE_DIR', '/alerts/mapdata')) / 'zones' / f'{ugc}.geojson'
    try:
        with open(p) as f:
            return (json.load(f).get('name') or '').strip()
    except (OSError, ValueError):
        return ''


def _resolved_subtitle() -> str:
    """SITE_SUBTITLE if set, else the detected location as 'City, County, ST'."""
    explicit = cfg.env('SITE_SUBTITLE', '').strip()
    if explicit:
        return explicit
    try:
        with open(DERIVED_JSON) as f:
            info = json.load(f)
    except (OSError, ValueError):
        info = {}
    near       = (info.get('near') or '').strip()
    county_ugc = (info.get('county_ugc') or '').strip()
    state  = county_ugc[:2] if len(county_ugc) >= 2 and county_ugc[:2].isalpha() else ''
    county = (info.get('county_name') or '').strip() or _cached_zone_name(county_ugc)
    if near:
        parts = [near]
        if county:
            parts.append(f'{county} County')
        if state:
            parts.append(state)
        return ', '.join(parts)
    return cfg.env('LOCATION', '').strip()


def _radar_cfg() -> dict:
    """Client config for the animated radar overlay (IEM NEXRAD N0Q tiles) and
    the home-location pin."""
    home = None
    try:
        with open(DERIVED_JSON) as f:
            loc = json.load(f).get('location')
        if isinstance(loc, (list, tuple)) and len(loc) == 2:
            home = [float(loc[0]), float(loc[1])]
    except (OSError, ValueError, TypeError):
        pass
    opacity = cfg.env_float('RADAR_OPACITY', 0.55)
    return {
        'enabled':      cfg.env_bool('RADAR_ENABLED', True),
        'home':         home,
        'tile':         cfg.env('RADAR_TILE_URL',
                                'https://mesonet.agron.iastate.edu/cache/tile.py/'
                                '1.0.0/ridge::USCOMP-N0Q-{stamp}/{z}/{x}/{y}.png'),
        'stepMin':      cfg.env_int('RADAR_STEP_MIN', 5),
        'lookbackMin':  cfg.env_int('RADAR_LOOKBACK_MIN', 20),
        'maxFrames':    cfg.env_int('RADAR_MAX_FRAMES', 24),
        'maxSpanHours': cfg.env_int('RADAR_MAX_SPAN_HOURS', 2),
        'opacity':      opacity,
        'frameMs':      cfg.env_int('RADAR_FRAME_MS', 450),
        'dwellMs':      cfg.env_int('RADAR_DWELL_MS', 1400),
        'latencySec':   cfg.env_int('RADAR_LATENCY_SEC', 300),
    }


def _manifest(base: str = '') -> dict:
    return {
        'name': _site_title(),
        'short_name': 'NWS Alerts',
        'description': 'Multi-source NWS alert monitor (NWWS-OI, weather radio, REST API)',
        'start_url': base + '/',
        'scope': base + '/',
        'display': 'standalone',
        'background_color': '#0f1117',
        'theme_color': '#0f1117',
        'icons': [
            {'src': base + '/icons/icon-192.png', 'sizes': '192x192', 'type': 'image/png', 'purpose': 'any maskable'},
            {'src': base + '/icons/icon-512.png', 'sizes': '512x512', 'type': 'image/png', 'purpose': 'any maskable'},
        ],
    }


def _service_worker_js(base: str) -> str:
    return f"""\
const CACHE = 'nwr-{_BOOT}';
const BASE = '{base}';
const STATIC = [
  BASE + '/manifest.json',
  BASE + '/static/style.css?v={_BOOT}',
  BASE + '/static/app.js?v={_BOOT}',
  BASE + '/static/leaflet/leaflet.css',
  BASE + '/static/leaflet/leaflet.js',
  BASE + '/icons/icon-192.png',
  BASE + '/icons/icon-512.png',
  BASE + '/icons/notif-icon.png'
];

self.addEventListener('install', e => {{
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(STATIC)).then(() => self.skipWaiting()));
}});

self.addEventListener('activate', e => {{
  e.waitUntil(
    caches.keys()
      .then(keys => Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k))))
      .then(() => self.clients.claim())
  );
}});

self.addEventListener('fetch', e => {{
  if (e.request.method !== 'GET') return;
  const p = new URL(e.request.url).pathname;
  if (p.startsWith(BASE + '/api/') || p === BASE + '/events' || p === BASE + '/stream' ||
      p.startsWith(BASE + '/audio/') || p.startsWith(BASE + '/push/') ||
      p === BASE + '/login' || p === BASE + '/logout' || p === BASE + '/setup' ||
      p.startsWith(BASE + '/auth/') || p.startsWith(BASE + '/admin')) return;

  // Network-first for HTML navigations so auth state and live settings are never stale.
  if (e.request.mode === 'navigate' || p === BASE + '/' || p === '/') {{
    e.respondWith(
      fetch(e.request).catch(() => caches.match(e.request))
    );
    return;
  }}

  e.respondWith(
    caches.match(e.request).then(cached => {{
      if (cached) return cached;
      return fetch(e.request).then(resp => {{
        if (resp.ok) caches.open(CACHE).then(c => c.put(e.request, resp.clone()));
        return resp;
      }});
    }})
  );
}});

self.addEventListener('push', e => {{
  let d = {{}};
  try {{ d = e.data ? e.data.json() : {{}}; }} catch(_) {{}}
  const p = d.priority || 3;
  e.waitUntil(
    self.registration.showNotification(d.title || 'NWR Alert', {{
      body:              d.body || '',
      icon:              BASE + '/icons/icon-192.png',
      badge:             BASE + '/icons/notif-icon.png',
      tag:               'nwr-' + p,
      renotify:          true,
      requireInteraction: p >= 4,
      data:              {{ url: BASE + '/' }}
    }})
  );
}});

self.addEventListener('notificationclick', e => {{
  e.notification.close();
  e.waitUntil(
    clients.matchAll({{type: 'window', includeUncontrolled: true}}).then(list => {{
      for (const c of list) {{ if ('focus' in c) return c.focus(); }}
      return clients.openWindow(e.notification.data?.url || BASE + '/');
    }})
  );
}});
"""


def _notifiable_event_groups():
    """Event groups for the web push picker, limited to codes NOTIFY_EVENT_CODES allows."""
    allowed = cfg.notify_event_codes()
    if not allowed:
        return cfg.event_groups_display()
    out = []
    for group, codes in cfg.event_groups_display():
        kept = [cn for cn in codes if cn[0] in allowed]
        if kept:
            out.append([group, kept])
    return out


def _safe_next_url(raw_next: str) -> str:
    """Restrict post-login redirects to same-origin relative paths."""
    base = _base_prefix()
    default = base + '/'
    cand = (raw_next or '').strip()
    if not cand:
        return default
    if not cand.startswith('/') or cand.startswith('//') or cand.startswith('/\\'):
        return default
    if any(ord(ch) < 32 for ch in cand):
        return default
    if base and not cand.startswith(base + '/') and cand != base:
        return base + cand
    return cand


def _oidc_redirect_uri() -> str:
    pub = cfg.env('PUBLIC_BASE_URL').strip().rstrip('/')
    if pub:
        return f'{pub}/auth/oidc/callback'
    return request.url_root.rstrip('/') + '/auth/oidc/callback'


def _set_session_cookie(resp, raw_token: str, ttl: int):
    resp.set_cookie(
        auth.SESSION_COOKIE,
        raw_token,
        max_age=ttl,
        httponly=True,
        secure=_cookie_secure(),
        samesite='Lax',
        path=_cookie_path(),
    )


def _clear_session_cookie(resp):
    resp.delete_cookie(
        auth.SESSION_COOKIE,
        path=_cookie_path(),
        httponly=True,
        secure=_cookie_secure(),
        samesite='Lax',
    )


# ── Request hooks & auth decorators ───────────────────────────────────────────

_PUBLIC_ENDPOINTS = frozenset({
    'login',
    'logout',
    'setup',
    'oidc_login',
    'oidc_callback',
    'auth_me',
    'manifest',
    'service_worker',
    'icon',
    'serve_static',
})


@app.before_request
def _load_session_and_enforce_gate():
    raw_token = request.cookies.get(auth.SESSION_COOKIE)
    sess = auth.get_session(raw_token)
    g.session = sess
    g.user = sess['user'] if sess else None
    g.csrf_token = sess['csrf_token'] if sess else ''

    if not cfg.env_bool('AUTH_REQUIRE_LOGIN', False):
        return None
    if request.endpoint in _PUBLIC_ENDPOINTS:
        return None
    if g.user is not None:
        return None

    base = _base_prefix()
    if request.method == 'GET' and (
        request.endpoint == 'index'
        or 'text/html' in (request.headers.get('Accept') or '')
        and not request.path.startswith('/api/')
        and request.endpoint not in ('events', 'audio_stream')
    ):
        if auth.needs_initial_setup():
            return redirect(base + '/setup')
        target = (base + request.full_path.rstrip('?')) if base else request.full_path.rstrip('?')
        return redirect(f'{base}/login?next={quote(target, safe="/?=&")}')

    return jsonify({'error': 'Authentication required'}), 401


@app.after_request
def _security_headers(resp):
    resp.headers.setdefault('X-Content-Type-Options', 'nosniff')
    resp.headers.setdefault('X-Frame-Options', 'SAMEORIGIN')
    resp.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
    if (request.endpoint in ('login', 'setup', 'oidc_login', 'oidc_callback', 'auth_me', 'admin_page')
            or request.path.startswith('/api/admin/')):
        resp.headers['Cache-Control'] = 'no-store'
    return resp


def _require_admin(fn):
    """Require an authenticated admin session (for read-only admin GET routes)."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        if g.user is None:
            return jsonify({'error': 'Authentication required'}), 401
        if not g.user.get('is_admin'):
            return jsonify({'error': 'Administrator privileges required'}), 403
        return fn(*args, **kwargs)
    return wrapper


def _require_admin_csrf(fn):
    """Require an authenticated admin session and a valid per-session CSRF token."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        if g.user is None:
            return jsonify({'error': 'Authentication required'}), 401
        if not g.user.get('is_admin'):
            return jsonify({'error': 'Administrator privileges required'}), 403
        provided = (
            request.headers.get('X-CSRF-Token')
            or request.form.get('csrf_token')
            or ((request.get_json(silent=True) or {}).get('csrf_token')
                if request.is_json else None)
        )
        if not auth.verify_csrf(g.csrf_token, provided):
            return jsonify({'error': 'Invalid or missing CSRF token'}), 403
        return fn(*args, **kwargs)
    return wrapper


# ── Authentication & Setup Routes ─────────────────────────────────────────────

def _fmt_retry(secs: int) -> str:
    mins, rem = divmod(max(1, int(secs)), 60)
    return f'{mins}m {rem}s' if mins else f'{rem}s'


@app.route('/setup', methods=['GET', 'POST'])
def setup():
    auth.init_auth()
    base = _base_prefix()
    if auth.user_count() > 0:
        if request.method == 'GET':
            return redirect(base + ('/' if g.user else '/login'))
        abort(403)

    existing_pre = request.cookies.get(auth.PRE_CSRF_COOKIE)
    error = None
    username = ''
    display_name = ''
    status_code = 200

    if request.method == 'POST':
        form_csrf = request.form.get('csrf_token', '')
        username = (request.form.get('username') or '').strip()
        display_name = (request.form.get('display_name') or '').strip()
        password = request.form.get('password') or ''
        confirm = request.form.get('password_confirm') or ''

        if not auth.verify_pre_csrf('setup', existing_pre, form_csrf):
            error = 'Your setup form expired. Please submit again.'
            status_code = 403
        elif password != confirm:
            error = 'Passwords do not match.'
            status_code = 400
        else:
            try:
                user = auth.create_local_user(
                    username=username,
                    password=password,
                    display_name=display_name,
                    is_admin=True,
                    first_user_only=True,
                )
                raw_token, _, ttl = auth.create_session(
                    user['id'],
                    ip_address=request.remote_addr or '',
                    user_agent=request.headers.get('User-Agent', ''),
                )
                resp = make_response(redirect(base + '/'))
                _set_session_cookie(resp, raw_token, ttl)
                resp.delete_cookie(auth.PRE_CSRF_COOKIE, path=_cookie_path())
                return resp
            except PermissionError:
                return redirect(base + '/login')
            except ValueError as e:
                error = str(e)
                status_code = 400

    cookie_nonce, form_token = auth.issue_pre_csrf('setup', existing_pre)
    resp = make_response(render_template(
        'setup.html',
        base=base,
        boot=_BOOT,
        title=_site_title(),
        subtitle=_resolved_subtitle(),
        form_csrf=form_token,
        username=username,
        display_name=display_name,
        error=error,
        require_login=cfg.env_bool('AUTH_REQUIRE_LOGIN', False),
        default_theme=_default_theme(),
    ), status_code)
    resp.set_cookie(
        auth.PRE_CSRF_COOKIE,
        cookie_nonce,
        max_age=7200,
        httponly=True,
        secure=_cookie_secure(),
        samesite='Lax',
        path=_cookie_path(),
    )
    return resp


@app.route('/login', methods=['GET', 'POST'])
def login():
    auth.init_auth()
    base = _base_prefix()
    next_url = _safe_next_url(request.values.get('next', ''))

    if g.user is not None:
        return redirect(next_url)
    if auth.needs_initial_setup():
        return redirect(base + '/setup')

    existing_pre = request.cookies.get(auth.PRE_CSRF_COOKIE)
    error = None
    notice = 'Signed out.' if request.args.get('logged_out') == '1' else None
    username = ''
    status_code = 200
    extra_headers = {}

    if request.method == 'POST':
        username = (request.form.get('username') or '').strip()
        password = request.form.get('password') or ''
        form_csrf = request.form.get('csrf_token', '')
        ip = request.remote_addr or 'unknown'

        if not oidc.allow_local_login():
            error = 'Local password login is disabled; please sign in with SSO.'
            status_code = 403
        elif not auth.verify_pre_csrf('login', existing_pre, form_csrf):
            error = 'Your sign-in form expired. Please try again.'
            status_code = 403
        else:
            allowed, retry_after = auth.check_rate_limit(ip, username)
            if not allowed:
                error = (f'Too many failed sign-in attempts. '
                         f'Please wait {_fmt_retry(retry_after)} before trying again.')
                status_code = 429
                extra_headers['Retry-After'] = str(retry_after)
            else:
                user = auth.authenticate_local(username, password)
                if not user:
                    auth.record_failed_attempt(ip, username)
                    error = 'Invalid username or password.'
                    status_code = 401
                else:
                    auth.clear_failed_attempts(ip, username)
                    raw_token, _, ttl = auth.create_session(
                        user['id'],
                        ip_address=ip,
                        user_agent=request.headers.get('User-Agent', ''),
                    )
                    resp = make_response(redirect(next_url))
                    _set_session_cookie(resp, raw_token, ttl)
                    resp.delete_cookie(auth.PRE_CSRF_COOKIE, path=_cookie_path())
                    return resp

    cookie_nonce, form_token = auth.issue_pre_csrf('login', existing_pre)
    resp = make_response(render_template(
        'login.html',
        base=base,
        boot=_BOOT,
        title=_site_title(),
        subtitle=_resolved_subtitle(),
        oidc_enabled=oidc.is_enabled(),
        oidc_provider_name=oidc.provider_name(),
        allow_local_login=oidc.allow_local_login(),
        form_csrf=form_token,
        next_url=next_url,
        username=username,
        error=error,
        notice=notice,
        require_login=cfg.env_bool('AUTH_REQUIRE_LOGIN', False),
        default_theme=_default_theme(),
    ), status_code)
    for hk, hv in extra_headers.items():
        resp.headers[hk] = hv
    resp.set_cookie(
        auth.PRE_CSRF_COOKIE,
        cookie_nonce,
        max_age=7200,
        httponly=True,
        secure=_cookie_secure(),
        samesite='Lax',
        path=_cookie_path(),
    )
    return resp


@app.route('/logout', methods=['POST'])
def logout():
    base = _base_prefix()
    if g.user is not None:
        provided = request.headers.get('X-CSRF-Token') or request.form.get('csrf_token')
        if not auth.verify_csrf(g.csrf_token, provided):
            abort(403)
        auth.revoke_session(request.cookies.get(auth.SESSION_COOKIE))

    dest = (base + '/login?logged_out=1') if cfg.env_bool('AUTH_REQUIRE_LOGIN', False) else (base + '/')
    resp = make_response(redirect(dest))
    _clear_session_cookie(resp)
    return resp


@app.route('/auth/oidc/login')
def oidc_login():
    base = _base_prefix()
    next_url = _safe_next_url(request.args.get('next', ''))
    if not oidc.is_enabled():
        return redirect(base + '/login')
    try:
        auth_url, browser_bind = oidc.start_login(_oidc_redirect_uri(), next_url=next_url)
    except oidc.OIDCError as e:
        cookie_nonce, form_token = auth.issue_pre_csrf('login', request.cookies.get(auth.PRE_CSRF_COOKIE))
        resp = make_response(render_template(
            'login.html',
            base=base,
            boot=_BOOT,
            title=_site_title(),
            subtitle=_resolved_subtitle(),
            oidc_enabled=oidc.is_enabled(),
            oidc_provider_name=oidc.provider_name(),
            allow_local_login=oidc.allow_local_login(),
            form_csrf=form_token,
            next_url=next_url,
            username='',
            error=str(e),
            notice=None,
            require_login=cfg.env_bool('AUTH_REQUIRE_LOGIN', False),
            default_theme=_default_theme(),
        ), 502)
        resp.set_cookie(auth.PRE_CSRF_COOKIE, cookie_nonce, max_age=7200,
                        httponly=True, secure=_cookie_secure(), samesite='Lax',
                        path=_cookie_path())
        return resp

    resp = make_response(redirect(auth_url))
    resp.set_cookie(
        auth.OIDC_BIND_COOKIE,
        browser_bind,
        max_age=600,
        httponly=True,
        secure=_cookie_secure(),
        samesite='Lax',
        path=_cookie_path(),
    )
    return resp


@app.route('/auth/oidc/callback')
def oidc_callback():
    base = _base_prefix()
    idp_err = request.args.get('error')
    if idp_err:
        desc = request.args.get('error_description') or idp_err
        err_msg = f'SSO sign-in failed: {desc}'
        status_code = 400
    else:
        code = request.args.get('code', '')
        state = request.args.get('state', '')
        browser_bind = request.cookies.get(auth.OIDC_BIND_COOKIE)
        try:
            user, next_url = oidc.complete_login(
                code=code,
                state=state,
                browser_bind=browser_bind,
                redirect_uri=_oidc_redirect_uri(),
            )
            # Replace any prior session cookie cleanly
            if request.cookies.get(auth.SESSION_COOKIE):
                auth.revoke_session(request.cookies.get(auth.SESSION_COOKIE))
            raw_token, _, ttl = auth.create_session(
                user['id'],
                ip_address=request.remote_addr or '',
                user_agent=request.headers.get('User-Agent', ''),
            )
            resp = make_response(redirect(_safe_next_url(next_url)))
            _set_session_cookie(resp, raw_token, ttl)
            resp.delete_cookie(auth.OIDC_BIND_COOKIE, path=_cookie_path())
            return resp
        except oidc.OIDCError as e:
            err_msg = str(e)
            status_code = 401

    cookie_nonce, form_token = auth.issue_pre_csrf('login', request.cookies.get(auth.PRE_CSRF_COOKIE))
    resp = make_response(render_template(
        'login.html',
        base=base,
        boot=_BOOT,
        title=_site_title(),
        subtitle=_resolved_subtitle(),
        oidc_enabled=oidc.is_enabled(),
        oidc_provider_name=oidc.provider_name(),
        allow_local_login=oidc.allow_local_login(),
        form_csrf=form_token,
        next_url=base + '/',
        username='',
        error=err_msg,
        notice=None,
        require_login=cfg.env_bool('AUTH_REQUIRE_LOGIN', False),
        default_theme=_default_theme(),
    ), status_code)
    resp.delete_cookie(auth.OIDC_BIND_COOKIE, path=_cookie_path())
    resp.set_cookie(auth.PRE_CSRF_COOKIE, cookie_nonce, max_age=7200,
                    httponly=True, secure=_cookie_secure(), samesite='Lax',
                    path=_cookie_path())
    return resp


@app.route('/api/auth/me')
def auth_me():
    can_manage = bool(g.user and g.user.get('is_admin'))
    return jsonify({
        'authenticated': g.user is not None,
        'user': g.user,
        'can_manage': can_manage,
        'oidc_enabled': oidc.is_enabled(),
        'oidc_provider_name': oidc.provider_name() if oidc.is_enabled() else None,
        'needs_setup': auth.needs_initial_setup(),
    })


# ── Dashboard & PWA Routes ────────────────────────────────────────────────────

def _test_catalog():
    """Full event group catalog with configured priority for the Admin test-alert picker."""
    out = []
    for group, codes in cfg.EVENT_GROUPS:
        items = []
        for code in codes:
            name = cfg.EVENT_CODE_NAMES.get(code, code)
            prio, _ = cfg.priority_for_eee(code)
            items.append([code, name, prio])
        out.append([group, items])
    return out


def _home_coords():
    """Best-effort [lat, lon] for synthesizing a local test-alert polygon."""
    rad = _radar_cfg()
    if rad.get('home'):
        return rad['home']
    loc_str = cfg.env('LOCATION', '').strip()
    if ',' in loc_str:
        parts = loc_str.split(',', 1)
        try:
            return [float(parts[0].strip()), float(parts[1].strip())]
        except ValueError:
            pass
    # Fallback: centroid of first cached zone GeoJSON if available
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


def _synthetic_polygon():
    """Build a closed GeoJSON storm-warning polygon (~15 km) around the home location."""
    lat, lon = _home_coords()
    dlat = 0.075
    dlon = 0.10
    ring = [
        [round(lon - dlon, 5),       round(lat - dlat * 0.8, 5)],
        [round(lon + dlon * 0.6, 5), round(lat - dlat, 5)],
        [round(lon + dlon * 1.1, 5), round(lat + dlat * 0.9, 5)],
        [round(lon - dlon * 0.4, 5), round(lat + dlat * 1.1, 5)],
        [round(lon - dlon, 5),       round(lat - dlat * 0.8, 5)],
    ]
    return {'type': 'Polygon', 'coordinates': [ring]}


def _is_radio_alive() -> bool:
    if not cfg.env_bool('RADIO_ENABLED', True):
        return False
    try:
        return (time.time() - os.path.getmtime('/tmp/radio_alive')) < 30
    except OSError:
        return False


@app.route('/')
def index():
    base = _base_prefix()
    can_manage = bool(g.user and g.user.get('is_admin'))
    push_enabled = cfg.env_bool('WEB_PUSH_ENABLED', True)
    radio_enabled = cfg.env_bool('RADIO_ENABLED', True)
    radio_alive = _is_radio_alive()
    needs_setup = auth.needs_initial_setup()
    show_login_btn = (g.user is None) and (not needs_setup) and (
        auth.user_count() > 0 or oidc.is_enabled()
    )

    app_cfg = {
        'base': base,
        'radar': _radar_cfg(),
        'pushEnabled': push_enabled,
        'canManage': can_manage,
        'csrfToken': g.csrf_token if g.user else '',
        'user': g.user,
        'eventGroups': _notifiable_event_groups(),
        'testCatalog': _test_catalog() if can_manage else [],
        'testEee': sorted(cfg.TEST_EEE),
    }

    return render_template(
        'index.html',
        base=base,
        boot=_BOOT,
        title=_site_title(),
        subtitle=_resolved_subtitle(),
        footer=_site_footer(),
        radio_enabled=radio_enabled,
        radio_alive=radio_alive,
        user=g.user,
        csrf_token=g.csrf_token,
        can_manage=can_manage,
        needs_setup=needs_setup,
        show_login_btn=show_login_btn,
        default_theme=_default_theme(),
        app_config_json=_json_for_script(app_cfg),
    )


@app.route('/manifest.json')
def manifest():
    return Response(json.dumps(_manifest(_base_prefix())),
                    mimetype='application/manifest+json',
                    headers={'Cache-Control': 'no-cache'})


@app.route('/sw.js')
def service_worker():
    body = _service_worker_js(_base_prefix())
    return Response(body, mimetype='application/javascript',
                    headers={'Service-Worker-Allowed': '/', 'Cache-Control': 'no-cache'})


@app.route('/icons/<filename>')
def icon(filename):
    path = _safe_path(Path(SCRIPT_DIR) / 'icons', filename)
    if not path.exists() or path.suffix != '.png':
        abort(404)
    return send_file(path, mimetype='image/png')


@app.route('/static/<path:filename>')
def serve_static(filename):
    path = _safe_path(Path(SCRIPT_DIR) / 'static', filename)
    if not path.exists() or not path.is_file():
        abort(404)
    resp = send_file(path)
    resp.headers['Cache-Control'] = 'public, max-age=86400'
    return resp


# ── Web Push Routes ───────────────────────────────────────────────────────────

@app.route('/push/vapid-public-key')
def push_public_key():
    return jsonify({'key': pushdb.get_public_key()})


@app.route('/push/subscribe', methods=['POST'])
def push_subscribe():
    if not (request.content_type or '').startswith('application/json'):
        abort(415)
    data = request.get_json(silent=True) or {}
    try:
        sub      = data['subscription']
        codes    = data.get('eventCodes')  # list of EEE strings, or null for preset
        endpoint = sub['endpoint']
        p256dh   = sub['keys']['p256dh']
        auth_key = sub['keys']['auth']
        min_pri  = int(data.get('minPriority', 3))
    except (KeyError, TypeError, ValueError):
        abort(400)
    pushdb.save_subscription(endpoint, p256dh, auth_key, min_pri, event_codes=codes)
    return jsonify({'ok': True})


@app.route('/push/info')
def push_info():
    endpoint = request.args.get('endpoint', '')
    prefs    = pushdb.get_subscription_prefs(endpoint)
    if not prefs:
        abort(404)
    return jsonify(prefs)


@app.route('/push/unsubscribe', methods=['POST'])
def push_unsubscribe():
    if not (request.content_type or '').startswith('application/json'):
        abort(415)
    data = request.get_json(silent=True) or {}
    endpoint = data.get('endpoint')
    if not endpoint:
        abort(400)
    pushdb.delete_subscription(endpoint)
    return jsonify({'ok': True})


# ── Live Radio Stream & Alert API ─────────────────────────────────────────────

def _wav_header(sample_rate=22050, channels=1, bits=16):
    byte_rate   = sample_rate * channels * bits // 8
    block_align = channels * bits // 8
    h  = struct.pack('<4sI4s', b'RIFF', 0xFFFFFFFF, b'WAVE')
    h += struct.pack('<4sIHHIIHH', b'fmt ', 16, 1, channels,
                     sample_rate, byte_rate, block_align, bits)
    h += struct.pack('<4sI', b'data', 0xFFFFFFFF)
    return h


@app.route('/stream')
def audio_stream():
    if not _is_radio_alive():
        abort(503)

    @stream_with_context
    def generate():
        yield _wav_header()
        try:
            with open('/tmp/audio_fifo', 'rb') as f:
                while True:
                    chunk = f.read(4096)
                    if not chunk:
                        break
                    yield chunk
        except OSError:
            pass
    return Response(generate(), mimetype='audio/wav',
                    headers={'Cache-Control': 'no-cache, no-store'})


@app.route('/api/status')
def status():
    try:
        freq = Path('/tmp/current_freq').read_text().strip()
    except OSError:
        freq = None
    map_meta = {}
    try:
        with open(Path(cfg.env('MAP_CACHE_DIR', '/alerts/mapdata')) / 'meta.json') as f:
            m = json.load(f)
        map_meta = {'zoom_min': m.get('zoom_min', 6), 'zoom_max': m.get('zoom_max', 11),
                    'ready': bool(m.get('complete'))}
    except (OSError, ValueError):
        pass
    radio_enabled = cfg.env_bool('RADIO_ENABLED', True)
    radio_alive = _is_radio_alive()
    src = cfg.get_source_status()
    nwws = src.get('nwws', {})
    api  = src.get('api', {})
    can_manage = bool(g.user and g.user.get('is_admin'))
    return jsonify({
        'frequency': freq,
        'radio': {'enabled': radio_enabled, 'alive': radio_alive},
        'nwws':  {'enabled': cfg.env_bool('NWWS_ENABLED', False),
                  'connected': bool(nwws.get('connected'))},
        'api':   {'enabled': cfg.env_bool('API_ENABLED', True),
                  'last_success_ts': api.get('last_success_ts')},
        'sources': src,
        'map': map_meta,
        'allow_dismiss': can_manage,
        'can_manage': can_manage,
    })


def _with_areas(alert: dict) -> dict:
    alert['areas'] = fips_lookup.format_grouped_cached(alert['fips']) if alert.get('fips') else ''
    return alert


def _alerts_json(limit=200):
    return [_with_areas(a) for a in alertdb.get_alerts(limit)]


@app.route('/events')
def events():
    @stream_with_context
    def generate():
        yield f'data: {json.dumps(_alerts_json())}\n\n'
        try:
            last_mtime = os.path.getmtime('/tmp/alerts_updated')
        except OSError:
            last_mtime = None
        tick = 0
        while True:
            time.sleep(1)
            tick += 1
            try:
                mtime = os.path.getmtime('/tmp/alerts_updated')
            except OSError:
                mtime = None
            if mtime != last_mtime:
                last_mtime = mtime
                yield f'data: {json.dumps(_alerts_json())}\n\n'
            elif tick % 15 == 0:
                yield 'event: ping\ndata: 1\n\n'
    return Response(generate(), mimetype='text/event-stream',
                    headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})


@app.route('/api/alerts')
def list_alerts():
    return jsonify(_alerts_json())


@app.route('/api/alerts/<alert_id>')
def get_alert(alert_id):
    alert = alertdb.get_alert(alert_id)
    if not alert:
        abort(404)
    return jsonify(_with_areas(alert))


@app.route('/api/alerts/<alert_id>/dismiss', methods=['POST'])
@_require_admin_csrf
def dismiss_alert(alert_id):
    """Hide an alert from the dashboard (soft flag; admin + CSRF protected)."""
    if not (request.content_type or '').startswith('application/json'):
        abort(415)
    if not alertdb.get_alert(alert_id):
        abort(404)
    alertdb.dismiss_alert(alert_id)
    return jsonify({'ok': True})


@app.route('/api/alerts/<alert_id>/undismiss', methods=['POST'])
@_require_admin_csrf
def undismiss_alert(alert_id):
    """Restore a previously dismissed alert onto the dashboard."""
    if not (request.content_type or '').startswith('application/json'):
        abort(415)
    if not alertdb.get_alert(alert_id):
        abort(404)
    alertdb.undismiss_alert(alert_id)
    return jsonify({'ok': True})


@app.route('/api/alerts/<alert_id>', methods=['DELETE'])
@_require_admin_csrf
def delete_alert_route(alert_id):
    """Permanently delete a test alert or expired alert and its disk artifacts."""
    row = alertdb.get_alert(alert_id)
    if not row:
        abort(404)
    now = time.time()
    if not row.get('is_test') and row.get('expires_at') and row['expires_at'] > now:
        return jsonify({
            'error': 'Active real alerts cannot be permanently deleted while unexpired '
                     '(the API poller would re-ingest and re-notify). Dismiss it instead, '
                     'then delete once expired.'
        }), 409
    alertdb.delete_alert(alert_id)
    return jsonify({'ok': True})


def _safe_path(base, filename):
    """Resolve filename under base, refusing path-traversal escapes (`..`, absolute paths)."""
    base = Path(base).resolve()
    path = (base / filename).resolve()
    if base != path and base not in path.parents:
        abort(404)
    return path


@app.route('/audio/<path:filename>')
def serve_audio(filename):
    if not filename.endswith('.wav'):
        abort(400)
    path = _safe_path(alertdb.AUDIO_DIR, filename)
    if not path.exists():
        abort(404)
    return send_file(path, mimetype='audio/wav')


@app.route('/maps/<path:filename>')
def serve_map(filename):
    if not filename.endswith('.png'):
        abort(400)
    path = _safe_path(alertdb.MAPS_DIR, filename)
    if not path.exists():
        abort(404)
    return send_file(path, mimetype='image/png')


@app.route('/tiles/<int:z>/<int:x>/<int:y>.png')
def serve_tile(z, x, y):
    path = Path(cfg.env('MAP_CACHE_DIR', '/alerts/mapdata')) / 'tiles' / str(z) / str(x) / f'{y}.png'
    if not path.exists():
        abort(404)
    resp = send_file(path, mimetype='image/png')
    resp.headers['Cache-Control'] = 'public, max-age=86400'
    return resp


@app.route('/api/zonegeo')
def zone_geo():
    """Cached zone geometries for the given fips/ugc list (county fallback maps)."""
    keys = [k for k in (request.args.get('fips', '') + ',' +
                        request.args.get('ugc', '')).replace(' ', ',').split(',') if k]
    zdir = Path(cfg.env('MAP_CACHE_DIR', '/alerts/mapdata')) / 'zones'
    feats = []
    for key in keys[:30]:
        if not re.fullmatch(r'[A-Za-z0-9]{6}', key):
            continue
        if key[0].isdigit():
            key = cfg.fips_to_county_ugc(cfg.normalize_same(key)) or key
        p = zdir / f'{key}.geojson'
        try:
            with open(p) as f:
                data = json.load(f)
            if data.get('geometry'):
                feats.append({'type': 'Feature', 'id': key,
                              'properties': {'name': data.get('name')},
                              'geometry': data['geometry']})
        except (OSError, ValueError):
            pass
    return jsonify({'type': 'FeatureCollection', 'features': feats})


@app.route('/api/test-alert', methods=['POST'])
@_require_admin_csrf
def test_alert():
    """Inject a configurable test alert (specific event type, polygon, dry-run)."""
    if not (request.content_type or '').startswith('application/json'):
        abort(415)
    from ingest import IncomingAlert, ingest

    data = request.get_json(silent=True) or {}
    eee = str(data.get('eee') or 'DMO').strip().upper()
    if eee not in cfg.EVENT_CODE_NAMES:
        return jsonify({'error': f"Unknown event code '{eee}'."}), 400

    try:
        duration_mins = int(data.get('duration_mins', 15))
    except (TypeError, ValueError):
        return jsonify({'error': 'duration_mins must be an integer.'}), 400
    duration_mins = max(0, min(240, duration_mins))

    include_polygon = bool(data.get('include_polygon', False))
    dry_run = bool(data.get('dry_run', False))

    event_name = 'Test Message' if eee == 'DMO' else cfg.EVENT_CODE_NAMES[eee]
    phen, sig = cfg.EEE_TO_VTEC.get(eee, ('XX', 'T'))
    prio, _ = cfg.priority_for_eee(eee)
    sev_map = {5: 'Extreme', 4: 'Severe', 3: 'Moderate', 2: 'Minor', 1: 'Minor'}

    custom_headline = str(data.get('headline') or '').strip()[:240]
    custom_desc = str(data.get('description') or '').strip()[:4000]

    default_headline = (
        'This is a test of the alert pipeline — notifications, map rendering, and integrations.'
        if eee == 'DMO'
        else f'[TEST] {event_name} — synthetic dashboard test alert.'
    )
    exp_note = (
        'Marked expired immediately for history testing.'
        if duration_mins == 0
        else f'Expires in {duration_mins} minute{"s" if duration_mins != 1 else ""}.'
    )
    default_desc = (
        f'Test {event_name} ({eee}) generated from the dashboard'
        f'{" (dashboard-only dry run — notifications & MQTT skipped)" if dry_run else ""}. '
        f'{exp_note} Automatically purged after 24 hours.'
    )

    now = time.time()
    expires_ts = (now - 1) if duration_mins == 0 else (now + duration_mins * 60)
    fips = sorted(cfg.filter_same_codes()) or ['026163']
    geometry = _synthetic_polygon() if include_polygon else None
    unique_seq = f'{int(now * 1000) % 100000000:08d}'

    # Realistic sample IBW hazards, motion, and TTS instructions on severe test alerts
    sample_hazards = None
    sample_motion = None
    sample_instr = 'This is a synthetic test alert — no protective action is required.'
    if eee == 'TOR':
        sample_hazards = {'tornado_detection': 'RADAR INDICATED', 'max_hail_in': 1.25}
        sample_motion = {'from_deg': 245, 'toward_deg': 65, 'toward_compass': 'ENE',
                         'speed_kt': 30, 'speed_mph': 35, 'lat': None, 'lon': None, 'track': []}
        sample_instr = 'TEST ONLY — For a real Tornado Warning, move to a basement or interior room on the lowest floor.'
    elif eee == 'SVR':
        sample_hazards = {'tornado_detection': 'POSSIBLE', 'max_wind_mph': 65, 'max_hail_in': 1.0}
        sample_motion = {'from_deg': 260, 'toward_deg': 80, 'toward_compass': 'E',
                         'speed_kt': 40, 'speed_mph': 46, 'lat': None, 'lon': None, 'track': []}
    elif eee == 'FFW':
        sample_hazards = {'flash_flood_detection': 'RADAR INDICATED'}
        sample_instr = 'TEST ONLY — Turn around, don\'t drown when encountering flooded roads.'
    elif eee == 'EWW':
        sample_hazards = {'max_wind_mph': 115}

    alert_id = ingest(IncomingAlert(
        source='test',
        event_name=event_name,
        issue_ts=now,
        eee=eee,
        vtec={'action': 'NEW', 'office': 'TEST', 'phen': phen, 'sig': sig,
              'etn': '0000', 'key': f'TEST.{phen}.{sig}.{unique_seq}'},
        fips=set(fips),
        expires_ts=expires_ts,
        headline=custom_headline or default_headline,
        description=custom_desc or default_desc,
        instruction=sample_instr,
        geometry=geometry,
        severity=sev_map.get(prio, 'Moderate'),
        onset_ts=now,
        is_test=True,
        silent=dry_run,
        hazards=sample_hazards,
        storm_motion=sample_motion,
    ))
    return jsonify({
        'id': alert_id,
        'eee': eee,
        'event_name': event_name,
        'priority': prio,
        'dry_run': dry_run,
        'include_polygon': include_polygon,
    })


# ── Admin Panel UI & Management API ───────────────────────────────────────────

@app.route('/admin')
def admin_page():
    base = _base_prefix()
    if g.user is None:
        if auth.needs_initial_setup():
            return redirect(base + '/setup')
        return redirect(f"{base}/login?next={quote(base + '/admin')}")
    if not g.user.get('is_admin'):
        abort(403)

    admin_cfg = {
        'base': base,
        'csrfToken': g.csrf_token,
        'user': g.user,
        'oidcRedirectUri': _oidc_redirect_uri(),
        'eventGroups': cfg.event_groups_display(),
        'testEee': sorted(cfg.TEST_EEE),
    }
    return render_template(
        'admin.html',
        base=base,
        boot=_BOOT,
        title=_site_title(),
        subtitle=_resolved_subtitle(),
        footer=_site_footer(),
        user=g.user,
        csrf_token=g.csrf_token,
        default_theme=_default_theme(),
        admin_config_json=_json_for_script(admin_cfg),
    )


def _rmt_latch_payload() -> dict:
    import mqtt_pub
    st = alertdb.get_rmt_latch_status()
    st['current_month'] = mqtt_pub.current_year_month()
    return st


@app.route('/api/admin/settings')
@_require_admin
def admin_get_settings():
    return jsonify({
        'settings': admin_schema.snapshot(),
        'oidc_redirect_uri': _oidc_redirect_uri(),
        'rmt_latch': _rmt_latch_payload(),
    })


@app.route('/api/admin/settings', methods=['POST'])
@_require_admin_csrf
def admin_save_settings():
    if not (request.content_type or '').startswith('application/json'):
        abort(415)
    data = request.get_json(silent=True) or {}
    updates = data.get('updates') or {}
    clear_secrets = data.get('clear_secrets') or []
    try:
        restart_keys = admin_schema.validate_and_save(updates, clear_secrets=clear_secrets)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    return jsonify({
        'ok': True,
        'restart_keys': restart_keys,
        'settings': admin_schema.snapshot(),
    })


@app.route('/api/admin/settings/<key>', methods=['DELETE'])
@_require_admin_csrf
def admin_reset_setting(key):
    if key not in admin_schema.SCHEMA:
        return jsonify({'error': f"Unknown setting '{key}'."}), 404
    settings.delete_setting(key)
    return jsonify({
        'ok': True,
        'settings': admin_schema.snapshot(),
    })


@app.route('/api/admin/oidc/test', methods=['POST'])
@_require_admin_csrf
def admin_test_oidc():
    """Verify OIDC discovery document & JWKS reachability before saving/enabling."""
    if not (request.content_type or '').startswith('application/json'):
        abort(415)
    import requests as _req
    data = request.get_json(silent=True) or {}
    issuer = str(data.get('issuer_url') or cfg.env('OIDC_ISSUER_URL') or '').strip()
    if not issuer:
        return jsonify({'error': 'Enter an OIDC Issuer URL first.'}), 400
    try:
        oidc._validate_issuer_scheme(issuer)
        wk_url = issuer.rstrip('/') + '/.well-known/openid-configuration'
        r = _req.get(wk_url, timeout=10, headers={'Accept': 'application/json'})
        r.raise_for_status()
        doc = r.json()
        for req_field in ('issuer', 'authorization_endpoint', 'token_endpoint', 'jwks_uri'):
            if not doc.get(req_field):
                return jsonify({'error': f"Discovery document missing '{req_field}'."}), 400
        jr = _req.get(doc['jwks_uri'], timeout=10, headers={'Accept': 'application/json'})
        jr.raise_for_status()
        jwks = jr.json()
        key_count = len(jwks.get('keys') or [])
    except Exception as e:
        return jsonify({'error': f'OIDC discovery test failed: {e}'}), 400

    return jsonify({
        'ok': True,
        'issuer': doc['issuer'],
        'authorization_endpoint': doc['authorization_endpoint'],
        'keys_count': key_count,
    })


@app.route('/api/admin/actions/poll-now', methods=['POST'])
@_require_admin_csrf
def admin_poll_now():
    try:
        Path('/tmp/poll_now').touch()
    except OSError as e:
        return jsonify({'error': str(e)}), 500
    return jsonify({'ok': True})


@app.route('/api/admin/actions/cleanup', methods=['POST'])
@_require_admin_csrf
def admin_run_cleanup():
    alertdb.cleanup()
    auth.cleanup_auth()
    return jsonify({'ok': True})


@app.route('/api/admin/actions/reset-rmt-latch', methods=['POST'])
@_require_admin_csrf
def admin_reset_rmt_latch():
    alertdb.reset_rmt_latch()
    return jsonify({'ok': True, 'rmt_latch': _rmt_latch_payload()})


@app.route('/api/admin/dismissed')
@_require_admin
def admin_list_dismissed():
    rows = [_with_areas(a) for a in alertdb.get_dismissed_alerts(200)]
    return jsonify({'alerts': rows})


@app.route('/api/admin/users')
@_require_admin
def admin_list_users():
    return jsonify({'users': auth.list_users()})


@app.route('/api/admin/users', methods=['POST'])
@_require_admin_csrf
def admin_create_user():
    if not (request.content_type or '').startswith('application/json'):
        abort(415)
    data = request.get_json(silent=True) or {}
    try:
        user = auth.create_local_user(
            username=str(data.get('username') or ''),
            password=str(data.get('password') or ''),
            display_name=str(data.get('display_name') or ''),
            email=str(data.get('email') or ''),
            is_admin=bool(data.get('is_admin', True)),
        )
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    return jsonify({'ok': True, 'user': user})


@app.route('/api/admin/users/<int:user_id>', methods=['PATCH'])
@_require_admin_csrf
def admin_update_user(user_id):
    if not (request.content_type or '').startswith('application/json'):
        abort(415)
    data = request.get_json(silent=True) or {}
    kwargs = {'actor_user_id': g.user['id']}
    if 'display_name' in data:
        kwargs['display_name'] = str(data['display_name'] or '')
    if 'is_admin' in data:
        kwargs['is_admin'] = bool(data['is_admin'])
    if 'disabled' in data:
        kwargs['disabled'] = bool(data['disabled'])
    try:
        user = auth.update_user(user_id, **kwargs)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    return jsonify({'ok': True, 'user': user})


@app.route('/api/admin/users/<int:user_id>/password', methods=['POST'])
@_require_admin_csrf
def admin_change_user_password(user_id):
    if not (request.content_type or '').startswith('application/json'):
        abort(415)
    data = request.get_json(silent=True) or {}
    new_pw = str(data.get('password') or '')
    keep_tok = request.cookies.get(auth.SESSION_COOKIE) if user_id == g.user['id'] else None
    try:
        auth.change_password(user_id, new_pw, keep_session_token=keep_tok)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    return jsonify({'ok': True})


@app.route('/api/admin/users/<int:user_id>', methods=['DELETE'])
@_require_admin_csrf
def admin_delete_user(user_id):
    try:
        deleted = auth.delete_user(user_id, actor_user_id=g.user['id'])
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    if not deleted:
        abort(404)
    return jsonify({'ok': True})


def _cleanup_loop():
    alertdb.cleanup()
    auth.cleanup_auth()
    while True:
        time.sleep(86400)
        alertdb.cleanup()
        auth.cleanup_auth()


if __name__ == '__main__':
    from waitress import serve
    alertdb.init_db()
    pushdb.init_push()
    auth.init_auth()
    threading.Thread(target=_cleanup_loop, daemon=True).start()
    threads = cfg.env_int('WEB_THREADS', 24)
    print(f'web: serving on 0.0.0.0:8082 via waitress ({threads} threads)',
          flush=True)
    serve(app, host='0.0.0.0', port=8082, threads=threads,
          channel_timeout=300, ident='nws-alert-dashboard')
