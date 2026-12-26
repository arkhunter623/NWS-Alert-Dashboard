#!/usr/bin/env python3
#
# NWS Alert Dashboard
# Copyright (C) 2026 Rob Wolff <rob@borked.io>
# Licensed under the GNU General Public License v3.0 or later.
#
"""Phase 3 & Phase 4 tests:
  - Admin settings schema, validation, secret preservation/clearing, anti-lockout
  - User management guardrails (no self-demote/disable/delete, last-admin guard)
  - Specific-event test alerts (TOR P5 routing, synthetic polygon, dry-run silent mode)
  - Dismiss, restore (undismiss), and permanent delete (with audio/map file cleanup)
  - Admin template rendering & module compilation
"""
import json
import os
import py_compile
import shutil
import sys
import tempfile
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

import admin_schema
import alerts as alertdb
import auth
import config
import ingest as ing
import settings
from ingest import IncomingAlert
from jinja2 import Environment, FileSystemLoader

_PASS = 0
_FAIL = 0
_TMP_DIRS = []
NOTIFS = []
PUSHES = []


def _fake_notify(title, body, priority=3, topic='nws', attach_path=None):
    NOTIFS.append({'title': title, 'body': body, 'priority': priority, 'topic': topic})
    return True


def _fake_push(title, body, priority, eee=''):
    PUSHES.append({'title': title, 'priority': priority, 'eee': eee})


ing.notifier.send = _fake_notify
ing.pushdb.send_push = _fake_push
os.environ['NOTIFY_MAP_ATTACH'] = 'false'
os.environ['NOTIFY_MAP_FOLLOWUP'] = 'false'


def check(name, cond, detail=''):
    global _PASS, _FAIL
    if cond:
        _PASS += 1
        print(f'  ok    {name}')
    else:
        _FAIL += 1
        print(f'  FAIL  {name}  {detail}')


def fresh_env():
    d = tempfile.mkdtemp(prefix='nws_p34_')
    _TMP_DIRS.append(d)
    alertdb.DB_PATH = os.path.join(d, 'alerts.db')
    alertdb.AUDIO_DIR = os.path.join(d, 'audio')
    alertdb.MAPS_DIR = os.path.join(d, 'maps')
    alertdb._initialized = False
    settings.invalidate_cache()
    NOTIFS.clear()
    PUSHES.clear()
    return d


def test_admin_schema_and_lockout_guards():
    print('admin_schema: snapshot sources, validation, secret keep/clear, anti-lockout')
    fresh_env()
    os.environ['SITE_TITLE'] = 'Env Weather'
    try:
        snap0 = admin_schema.snapshot()
        check('env source detected', snap0['SITE_TITLE']['source'] == 'env'
              and snap0['SITE_TITLE']['value'] == 'Env Weather')
        check('default source detected', snap0['RADAR_OPACITY']['source'] == 'default')

        # Save live + restart settings + secret
        rk = admin_schema.validate_and_save({
            'SITE_TITLE': 'Admin Weather HQ',
            'RADAR_OPACITY': '0.7',
            'MQTT_PASS': 'initial-mqtt-secret',
            'RADIO_FREQUENCY': '162.550',
        })
        check('RADIO_FREQUENCY flagged in restart_keys', 'RADIO_FREQUENCY' in rk
              and 'SITE_TITLE' not in rk, rk)

        snap1 = admin_schema.snapshot()
        check('DB override reflected in snapshot',
              snap1['SITE_TITLE']['source'] == 'db'
              and snap1['SITE_TITLE']['value'] == 'Admin Weather HQ')
        check('secret value never exposed in snapshot',
              snap1['MQTT_PASS']['value'] == '' and snap1['MQTT_PASS']['has_secret'] is True)
        check('secret readable internally via config.env',
              config.env('MQTT_PASS') == 'initial-mqtt-secret')

        # Blank secret input preserves existing secret
        admin_schema.validate_and_save({'MQTT_PASS': '', 'SITE_FOOTER': 'Updated'})
        check('blank secret preserves existing secret',
              config.env('MQTT_PASS') == 'initial-mqtt-secret')

        # Explicit clear_secrets erases stored secret
        admin_schema.validate_and_save({'MQTT_PASS': ''}, clear_secrets=['MQTT_PASS'])
        check('clear_secrets clears stored secret', config.env('MQTT_PASS') == '')

        # Reject unknown key & out-of-bounds float
        rejected_unknown = False
        try:
            admin_schema.validate_and_save({'NOT_A_REAL_SETTING': '123'})
        except ValueError:
            rejected_unknown = True
        check('unknown setting key rejected', rejected_unknown)

        rejected_range = False
        try:
            admin_schema.validate_and_save({'RADAR_OPACITY': '2.5'})
        except ValueError:
            rejected_range = True
        check('out-of-bounds numeric value rejected', rejected_range)

        # Anti-lockout: cannot disable local login while OIDC is disabled
        lockout_blocked = False
        try:
            admin_schema.validate_and_save({'OIDC_ALLOW_LOCAL_LOGIN': False})
        except ValueError:
            lockout_blocked = True
        check('anti-lockout blocks disabling local login when OIDC is off', lockout_blocked)

        # Anti-lockout: cannot enable OIDC without issuer + client_id
        incomplete_oidc = False
        try:
            admin_schema.validate_and_save({'OIDC_ENABLED': True})
        except ValueError:
            incomplete_oidc = True
        check('anti-lockout blocks enabling OIDC without issuer & client_id', incomplete_oidc)
    finally:
        os.environ.pop('SITE_TITLE', None)


def test_user_management_guardrails():
    print('user management: role/disable/delete + self-lockout & last-admin protection')
    fresh_env()
    admin1 = auth.create_local_user('admin1', 'first-admin-passphrase-123', is_admin=True)
    user2 = auth.create_local_user('operator2', 'second-user-passphrase-123', is_admin=False)

    # Cannot self-demote, self-disable, or self-delete
    for label, fn in [
        ('self-demote blocked', lambda: auth.update_user(admin1['id'], actor_user_id=admin1['id'], is_admin=False)),
        ('self-disable blocked', lambda: auth.update_user(admin1['id'], actor_user_id=admin1['id'], disabled=True)),
        ('self-delete blocked', lambda: auth.delete_user(admin1['id'], actor_user_id=admin1['id'])),
    ]:
        blocked = False
        try:
            fn()
        except ValueError:
            blocked = True
        check(label, blocked)

    # Promote user2, create a session for user2, then disable user2 -> session revoked!
    promoted = auth.update_user(user2['id'], actor_user_id=admin1['id'], is_admin=True)
    check('promoted user2 to admin', promoted['is_admin'] is True)

    tok2, _, _ = auth.create_session(user2['id'])
    check('user2 session active before disable', auth.get_session(tok2) is not None)
    auth.update_user(user2['id'], actor_user_id=admin1['id'], disabled=True)
    check('disabling user2 revokes their active session', auth.get_session(tok2) is None)

    # Delete user2
    check('admin1 can delete user2', auth.delete_user(user2['id'], actor_user_id=admin1['id']) is True)
    check('only admin1 remains', len(auth.list_users()) == 1)


def test_specific_test_alerts_and_delete_restore():
    print('Phase 4: specific TOR test alert, dry-run silent polygon test, restore & hard delete')
    fresh_env()
    settings.set_setting('NOTIFY_PRIORITY_5_CODES', 'TOR EVI FFW EAN NUW')
    now = time.time()

    # 1. Live specific-event test alert (TOR Tornado Warning) -> routes to Priority 5!
    tor_id = ing.ingest(IncomingAlert(
        source='test',
        event_name='Tornado Warning',
        issue_ts=now,
        eee='TOR',
        vtec={'action': 'NEW', 'office': 'TEST', 'phen': 'TO', 'sig': 'W',
              'etn': '0000', 'key': 'TEST.TO.W.00000001'},
        fips={'026163'},
        expires_ts=now + 900,
        headline='[TEST] Tornado Warning — synthetic dashboard test alert.',
        description='Test Tornado Warning',
        is_test=True,
        silent=False,
    ))
    tor_row = alertdb.get_alert(tor_id)
    check('TOR test alert routed to Priority 5 (CRITICAL)', tor_row['priority'] == 5, tor_row['priority'])
    check('live test alert sent 1 notification tagged [TEST]',
          len(NOTIFS) == 1 and NOTIFS[0]['title'].startswith('[TEST]')
          and NOTIFS[0]['priority'] == 5, NOTIFS)

    # 2. Dry-run test alert with synthetic polygon -> stored in DB, 0 external notifications!
    NOTIFS.clear()
    PUSHES.clear()
    poly = {
        'type': 'Polygon',
        'coordinates': [[[-83.25, 42.42], [-83.09, 42.405], [-83.04, 42.548],
                         [-83.19, 42.563], [-83.25, 42.42]]],
    }
    dry_id = ing.ingest(IncomingAlert(
        source='test',
        event_name='Flash Flood Warning',
        issue_ts=now,
        eee='FFW',
        vtec={'action': 'NEW', 'office': 'TEST', 'phen': 'FF', 'sig': 'W',
              'etn': '0000', 'key': 'TEST.FF.W.00000002'},
        fips={'026163'},
        expires_ts=now + 900,
        headline='Dry-run Flash Flood test',
        geometry=poly,
        is_test=True,
        silent=True,
    ))
    dry_row = alertdb.get_alert(dry_id)
    check('dry-run test alert stored with synthetic polygon',
          dry_row is not None and json.loads(dry_row['geometry'])['type'] == 'Polygon')
    check('dry-run test alert fired ZERO notifications & pushes',
          len(NOTIFS) == 0 and len(PUSHES) == 0, (NOTIFS, PUSHES))

    # 3. Dismiss -> get_dismissed_alerts -> undismiss (restore)
    alertdb.dismiss_alert(tor_id)
    dismissed_ids = [r['id'] for r in alertdb.get_dismissed_alerts()]
    check('dismissed alert appears in get_dismissed_alerts()', tor_id in dismissed_ids)
    check('undismiss_alert restores alert to main dashboard',
          alertdb.undismiss_alert(tor_id) is True
          and any(r['id'] == tor_id for r in alertdb.get_alerts(10)))

    # 4. Hard delete removes SQLite row AND associated audio/map files from disk
    Path(alertdb.AUDIO_DIR).mkdir(parents=True, exist_ok=True)
    Path(alertdb.MAPS_DIR).mkdir(parents=True, exist_ok=True)
    wav_path = Path(alertdb.AUDIO_DIR) / f'{dry_id}.wav'
    png_path = Path(alertdb.MAPS_DIR) / f'{dry_id}.png'
    wav_path.write_bytes(b'RIFF....WAVE')
    png_path.write_bytes(b'\x89PNG\r\n')
    alertdb.update_alert_audio(dry_id, f'{dry_id}.wav')
    alertdb.set_map_file(dry_id, f'{dry_id}.png')

    check('delete_alert returns True', alertdb.delete_alert(dry_id) is True)
    check('DB row permanently removed', alertdb.get_alert(dry_id) is None)
    check('audio & map files unlinked from disk',
          (not wav_path.exists()) and (not png_path.exists()))


def test_admin_template_and_compile():
    print('compile & template check: all Python modules + admin.html rendering')
    py_files = sorted(SCRIPT_DIR.glob('*.py'))
    ok_all = True
    for p in py_files:
        try:
            py_compile.compile(str(p), doraise=True)
        except py_compile.PyCompileError as e:
            ok_all = False
            print(f'    compile error: {e}')
    check(f'all {len(py_files)} Python scripts compile cleanly', ok_all)

    env = Environment(loader=FileSystemLoader(str(SCRIPT_DIR / 'templates')), autoescape=True)
    html = env.get_template('admin.html').render(
        base='', boot=999, title='NWS Alert Dashboard', subtitle='Oakland County, MI',
        footer='', user={'id': 1, 'display_name': 'Nix', 'is_admin': True},
        csrf_token='csrf-xyz', admin_config_json=json.dumps({'base': ''}),
    )
    check('admin.html renders all 6 tabs cleanly',
          all(lbl in html for lbl in (
              'General &amp; UI', 'Notifications &amp; Routing', 'Sources',
              'Integrations (MQTT)', 'Auth &amp; Users', 'Dismissed Alerts'
          )))

    idx_html = env.get_template('index.html').render(
        base='', boot=999, title='NWS Alert Dashboard', subtitle='Omaha, NE',
        footer='', radio_enabled=False, radio_alive=False,
        user={'id': 1, 'display_name': 'Nix', 'is_admin': True},
        csrf_token='csrf-xyz', can_manage=True, needs_setup=False,
        show_login_btn=False, default_theme='auto', app_config_json='{}',
    )
    check('index.html renders Test Alert & Smart-Home Simulator modal cleanly',
          'Test Alert &amp; Smart-Home Simulator' in idx_html
          and 'tor_observed_leo' in idx_html and 'test-tor-det' in idx_html)


def _rel_luminance(hex_color: str) -> float:
    h = hex_color.strip().lstrip('#')
    if len(h) == 3:
        h = ''.join(ch * 2 for ch in h)
    rgb = [int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4)]
    lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _contrast(c1: str, c2: str) -> float:
    l1, l2 = _rel_luminance(c1), _rel_luminance(c2)
    if l1 < l2:
        l1, l2 = l2, l1
    return (l1 + 0.05) / (l2 + 0.05)


def test_wcag_theme_contrast():
    import re
    print('ADA / WCAG 2.1 contrast audit across all CSS color themes (including Rose & Sakura pink)')
    css = (SCRIPT_DIR / 'static' / 'style.css').read_text()

    def _extract_vars(block: str) -> dict:
        return {m.group(1): m.group(2)
                for m in re.finditer(r'--([a-z0-9-]+)\s*:\s*(#[0-9a-fA-F]{3,6})', block)}

    root_m = re.search(r':root\s*\{([^}]+)\}', css)
    base_vars = _extract_vars(root_m.group(1)) if root_m else {}
    themes = {'dark': dict(base_vars)}
    for m in re.finditer(r':root\[data-theme="([a-z-]+)"\]\s*\{([^}]+)\}', css):
        merged = dict(base_vars)
        merged.update(_extract_vars(m.group(2)))
        themes[m.group(1)] = merged

    expected = {'dark', 'light', 'rose', 'sakura', 'ocean', 'high-contrast'}
    check('all 6 explicit themes present in style.css', expected.issubset(themes.keys()), list(themes.keys()))

    for tname in sorted(expected):
        tv = themes[tname]
        bgs = ('bg', 'surface', 'p5-bg', 'p4-bg', 'p3-bg', 'p2-bg')
        muted_min = 7.0 if tname == 'high-contrast' else 4.5
        bad = []
        for bg in bgs:
            r_txt = _contrast(tv['text'], tv[bg])
            if r_txt < 7.0:
                bad.append(f'text/{bg}={r_txt:.2f}')
            r_mut = _contrast(tv['muted'], tv[bg])
            if r_mut < muted_min:
                bad.append(f'muted/{bg}={r_mut:.2f}')
            for sc in ('src-radio', 'src-nwws', 'src-api', 'src-test'):
                r_sc = _contrast(tv[sc], tv[bg])
                if r_sc < 4.5:
                    bad.append(f'{sc}/{bg}={r_sc:.2f}')
        for p in ('p5', 'p4', 'p3', 'p2'):
            r_b = _contrast(tv[f'{p}-fg'], tv[p])
            if r_b < 4.5:
                bad.append(f'{p}-fg/{p}={r_b:.2f}')
        r_acc = _contrast(tv['accent-fg'], tv['accent'])
        if r_acc < 4.5:
            bad.append(f'accent-fg/accent={r_acc:.2f}')
        check(f"theme '{tname}' passes WCAG 2.1 AA/AAA contrast across all pairs",
              len(bad) == 0, bad)


if __name__ == '__main__':
    try:
        test_admin_schema_and_lockout_guards()
        test_user_management_guardrails()
        test_specific_test_alerts_and_delete_restore()
        test_admin_template_and_compile()
        test_wcag_theme_contrast()
    finally:
        for d in _TMP_DIRS:
            shutil.rmtree(d, ignore_errors=True)
    print(f'\n{_PASS} passed, {_FAIL} failed')
    sys.exit(1 if _FAIL else 0)
