#!/usr/bin/env python3
#
# NWS Alert Dashboard
# Copyright (C) 2026 Rob Wolff <rob@borked.io>
# Licensed under the GNU General Public License v3.0 or later.
#
"""Phase 5 test suite:
  1. NWWS IBW hazard & TIME...MOT...LOC parsing against real fixtures (TORDTX, SVRDTX)
  2. CAP api.weather.gov hazard & motion parsing
  3. Offline radio voice phraseology hazard & motion parsing (spoken mph, NWS hail table, PDS, confirmed TOR)
  4. Loopback TCP Wyoming Faster-Whisper protocol E2E transcription + DB enrichment
  5. Home-location point-in-polygon & mile/km distance math
  6. MQTT backwards-compatibility, additive payloads, /active rollups, /clear (CAN + natural expiry), /status, and test-topic routing
"""
import io
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent.parent
FIX_DIR = Path(__file__).resolve().parent / 'fixtures'
sys.path.insert(0, str(SCRIPT_DIR))

import admin_schema
import alerts as alertdb
import config
import hazards
import ingest as ing
import mqtt_pub
import nws_api
import radio_stt
import settings
from ingest import IncomingAlert

_PASS = 0
_FAIL = 0
_TMP_DIRS = []
_PUBLISHED = []   # list of (topic, parsed_json, qos, retain)

ing.notifier.send = lambda *a, **kw: True
ing.pushdb.send_push = lambda *a, **kw: None
os.environ['NOTIFY_MAP_ATTACH'] = 'false'
os.environ['NOTIFY_MAP_FOLLOWUP'] = 'false'


class _FakePublishInfo:
    def wait_for_publish(self, timeout=10):
        return True


class _FakeMQTTClient:
    def loop_start(self):
        pass

    def loop_stop(self):
        pass

    def disconnect(self):
        pass

    def publish(self, topic, payload, qos=0, retain=False):
        _PUBLISHED.append((topic, json.loads(payload), qos, retain))
        return _FakePublishInfo()


mqtt_pub._client = lambda topic_base='nws-alerts': _FakeMQTTClient()


def check(name, cond, detail=''):
    global _PASS, _FAIL
    if cond:
        _PASS += 1
        print(f'  ok    {name}')
    else:
        _FAIL += 1
        print(f'  FAIL  {name}  {detail}')


def fresh_env():
    d = tempfile.mkdtemp(prefix='nws_p5_')
    _TMP_DIRS.append(d)
    alertdb.DB_PATH = os.path.join(d, 'alerts.db')
    alertdb.AUDIO_DIR = os.path.join(d, 'audio')
    alertdb.MAPS_DIR = os.path.join(d, 'maps')
    alertdb._initialized = False
    settings.invalidate_cache()
    mqtt_pub._last_active_sig = None
    mqtt_pub._last_status_ts = 0.0
    _PUBLISHED.clear()
    return d


def test_nwws_and_cap_hazard_motion_parsers():
    print('NWWS & CAP parsers: real fixtures TORDTX.txt / SVRDTX.txt + CAP parameters')
    tor_txt = (FIX_DIR / 'TORDTX.txt').read_text()
    svr_txt = (FIX_DIR / 'SVRDTX.txt').read_text()

    tor_h = hazards.parse_nwws_hazards(tor_txt)
    tor_m = hazards.parse_nwws_motion(tor_txt)
    check('TORDTX tornado_detection RADAR INDICATED',
          tor_h and tor_h['tornado_detection'] == 'RADAR INDICATED', tor_h)
    check('TORDTX max_hail_in 1.25', tor_h and tor_h['max_hail_in'] == 1.25, tor_h)
    check('TORDTX TIME...MOT...LOC parsed (251° -> toward 71° ENE, 28 kt / 32 mph)',
          tor_m and tor_m['from_deg'] == 251 and tor_m['toward_deg'] == 71
          and tor_m['toward_compass'] == 'ENE' and tor_m['speed_kt'] == 28
          and tor_m['speed_mph'] == 32 and tor_m['lat'] == 43.5 and tor_m['lon'] == -83.74,
          tor_m)

    svr_h = hazards.parse_nwws_hazards(svr_txt)
    svr_m = hazards.parse_nwws_motion(svr_txt)
    check('SVRDTX TORNADO...POSSIBLE + 60 MPH wind + 0.75 IN hail',
          svr_h and svr_h['tornado_detection'] == 'POSSIBLE'
          and svr_h['max_wind_mph'] == 60 and svr_h['max_hail_in'] == 0.75, svr_h)
    check('SVRDTX multi-point squall line track parsed (3 points)',
          svr_m and len(svr_m['track']) == 3 and svr_m['speed_kt'] == 48, svr_m)

    cap_feat = {
        'properties': {
            'id': 'urn:oid:test.cap.1',
            'event': 'Tornado Warning',
            'sent': '2026-06-11T00:36:00+00:00',
            'expires': '2026-06-11T01:15:00+00:00',
            'severity': 'Extreme',
            'headline': 'Tornado Warning',
            'description': 'THIS IS A PARTICULARLY DANGEROUS SITUATION.',
            'instruction': 'TAKE COVER NOW!',
            'geocode': {'SAME': ['026163'], 'UGC': ['MIC163']},
            'parameters': {
                'VTEC': ['/O.NEW.KDTX.TO.W.0099.260611T0036Z-260611T0115Z/'],
                'tornadoDetection': ['OBSERVED'],
                'tornadoDamageThreat': ['CONSIDERABLE'],
                'maxHailSize': ['1.75'],
                'maxWindGust': ['75 MPH'],
                'eventMotionDescription': ['2026-06-11T00:36:00-00:00...storm...240DEG...35KT...42.33,-83.05'],
            },
        },
        'geometry': None,
    }
    inc = nws_api.feature_to_incoming(cap_feat)
    check('CAP parameters parsed into IncomingAlert.hazards',
          inc.hazards and inc.hazards['tornado_detection'] == 'OBSERVED'
          and inc.hazards['tornado_damage_threat'] == 'CONSIDERABLE'
          and inc.hazards['max_hail_in'] == 1.75 and inc.hazards['max_wind_mph'] == 75
          and inc.hazards['pds'] is True, inc.hazards)
    check('CAP eventMotionDescription parsed into IncomingAlert.storm_motion',
          inc.storm_motion and inc.storm_motion['from_deg'] == 240
          and inc.storm_motion['toward_deg'] == 60 and inc.storm_motion['speed_kt'] == 35,
          inc.storm_motion)


def test_offline_voice_phraseology_and_wyoming_stt():
    print('Offline Radio Failover: NWS voice phraseology parser + loopback Wyoming TCP STT')
    fresh_env()

    spoken = (
        'The National Weather Service in Omaha has issued a Tornado Warning. '
        'This is a particularly dangerous situation. At 6:45 PM Central Daylight Time, '
        'a confirmed large and extremely dangerous tornado was located near Papillion, '
        'moving east-northeast at thirty-five miles per hour. '
        'Hazard, damaging tornado, golf ball size hail, and seventy mile per hour wind gusts. '
        'Take cover now!'
    )
    vh = hazards.parse_voice_hazards(spoken, eee='TOR')
    vm = hazards.parse_voice_motion(spoken)
    check('voice parser detects OBSERVED tornado + PDS + CONSIDERABLE threat',
          vh and vh['tornado_detection'] == 'OBSERVED' and vh['pds'] is True
          and vh['tornado_damage_threat'] == 'CONSIDERABLE', vh)
    check('voice parser maps "golf ball size hail" -> 1.75 in & "seventy mph" -> 70 mph',
          vh and vh['max_hail_in'] == 1.75 and vh['max_wind_mph'] == 70, vh)
    check('voice parser extracts spoken motion (moving ENE at 35 mph)',
          vm and vm['toward_compass'] == 'ENE' and vm['speed_mph'] == 35, vm)

    # Create a tiny valid 16 kHz mono WAV file and spin up a real loopback TCP Wyoming server
    wav_file = os.path.join(_TMP_DIRS[-1], 'radio_sample.wav')
    with wave.open(wav_file, 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b'\x00\x00' * 1600)   # 0.1s of silence PCM

    received_events = []
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(('127.0.0.1', 0))
    srv.listen(1)
    port = srv.getsockname()[1]

    def _mock_wyoming_server():
        conn, _ = srv.accept()
        with conn:
            rf = conn.makefile('rb')
            while True:
                ev_type, ev_data, payload = radio_stt._read_wyoming_event(rf)
                received_events.append((ev_type, ev_data, len(payload)))
                if ev_type == 'audio-stop':
                    resp = json.dumps({
                        'type': 'transcript',
                        'data': {'text': spoken},
                    }) + '\n'
                    conn.sendall(resp.encode('utf-8'))
                    break
            rf.close()
        srv.close()

    t = threading.Thread(target=_mock_wyoming_server, daemon=True)
    t.start()
    settings.set_many({
        'RADIO_STT_ENABLED': 'true',
        'RADIO_STT_PROVIDER': 'wyoming',
        'RADIO_STT_WYOMING_HOST': '127.0.0.1',
        'RADIO_STT_WYOMING_PORT': str(port),
    })
    out_text = radio_stt.transcribe(wav_file)
    t.join(timeout=5)
    ev_names = [e[0] for e in received_events]
    check('Wyoming TCP client sent transcribe → audio-start → audio-chunk → audio-stop',
          ev_names == ['transcribe', 'audio-start', 'audio-chunk', 'audio-stop'], ev_names)
    check('Wyoming TCP client returned exact transcript', out_text == spoken)

    # Verify DB radio enrichment fills transcript/hazards WITHOUT overwriting wire tags
    now = time.time()
    aid = ing.ingest(IncomingAlert(
        source='radio', event_name='Tornado Warning', eee='TOR',
        issue_ts=now, fips={'031055'}, expires_ts=now + 1800,
        raw_text='The National Weather Service in OMAHA has issued a Tornado Warning...',
    ))
    updated_row, esc = alertdb.apply_radio_transcript(aid, out_text, voice_hazards=vh, voice_motion=vm)
    check('radio transcript stored & flagged escalation offline',
          updated_row['transcript'] == spoken and updated_row['transcript_status'] == 'done'
          and esc is True and updated_row['is_escalation'] == 1)
    saved_h = json.loads(updated_row['hazards'])
    check('offline voice hazards persisted on radio row',
          saved_h['max_hail_in'] == 1.75 and saved_h['max_wind_mph'] == 70)


def test_polygon_proximity_and_mqtt_lifecycle():
    print('Polygon proximity + MQTT additive schema, rollups, /clear (CAN & natural expiry), test modes')
    fresh_env()
    settings.set_many({
        'MQTT_ENABLED': 'true',
        'MQTT_TOPIC': 'nws-alerts',
        'LOCATION': '42.50, -83.15',
        'PUBLIC_BASE_URL': 'https://alerts.home.arpa',
    })

    box_around_home = {
        'type': 'Polygon',
        'coordinates': [[
            [-83.25, 42.40], [-83.05, 42.40],
            [-83.05, 42.60], [-83.25, 42.60], [-83.25, 42.40],
        ]],
    }
    box_north_of_home = {
        'type': 'Polygon',
        'coordinates': [[
            [-83.25, 42.65], [-83.05, 42.65],
            [-83.05, 42.80], [-83.25, 42.80], [-83.25, 42.65],
        ]],
    }
    p_in = hazards.home_proximity(box_around_home)
    p_out = hazards.home_proximity(box_north_of_home)
    check('home inside polygon -> in_polygon=True, distance=0.0',
          p_in == {'in_polygon': True, 'distance_km': 0.0, 'distance_mi': 0.0}, p_in)
    # 0.15 deg latitude north of 42.50 is ~16.67 km (~10.36 mi)
    check('home outside polygon -> accurate mile/km distance (~10.36 mi)',
          p_out['in_polygon'] is False and 9.8 <= p_out['distance_mi'] <= 10.9, p_out)

    # 1. Ingest a new Tornado Warning -> verify /alert, /active, /status
    now = time.time()
    id1 = ing.ingest(IncomingAlert(
        source='api',
        event_name='Tornado Warning',
        eee='TOR',
        issue_ts=now,
        vtec={'action': 'NEW', 'office': 'KDTX', 'phen': 'TO', 'sig': 'W',
              'etn': '0055', 'key': 'KDTX.TO.W.0055.2026'},
        native_id='urn:oid:tor.55',
        fips={'026125'},
        ugc={'MIC125'},
        expires_ts=now + 1800,
        headline='Tornado Warning until 9:15 PM',
        description='Radar indicated tornado...',
        instruction='TAKE COVER NOW!',
        geometry=box_around_home,
        severity='Extreme',
        onset_ts=now,
        hazards={'tornado_detection': 'RADAR INDICATED', 'max_hail_in': 1.5, 'max_wind_mph': 70},
        storm_motion={'from_deg': 250, 'toward_deg': 70, 'toward_compass': 'ENE',
                      'speed_kt': 30, 'speed_mph': 35, 'lat': 42.48, 'lon': -83.2, 'track': []},
    ))

    by_topic = {t: (p, retain) for t, p, _, retain in _PUBLISHED}
    check('published /alert, retained /active, and retained /status',
          'nws-alerts/alert' in by_topic
          and by_topic['nws-alerts/active'][1] is True
          and by_topic['nws-alerts/status'][1] is True)

    al = by_topic['nws-alerts/alert'][0]
    legacy_keys = {
        'id', 'eee', 'event_name', 'alert_time', 'expires_at', 'priority',
        'headline', 'severity', 'first_source', 'sources', 'fips', 'ugc',
        'is_test', 'vtec_key', 'kind', 'has_geometry', 'areas',
    }
    check('all 17 legacy keys present with backwards-compatible types',
          legacy_keys.issubset(al.keys()) and al['is_test'] == 0
          and isinstance(al['sources'], dict) and al['fips'] == ['026125'])
    check('additive proximity, TTS instruction, hazards, and motion present',
          al['in_polygon'] is True and al['distance_mi'] == 0.0
          and al['instruction'] == 'TAKE COVER NOW!'
          and al['vtec_action'] == 'NEW'
          and al['hazards']['max_wind_mph'] == 70
          and al['hazards']['max_hail_in'] == 1.5
          and al['storm_motion']['toward_compass'] == 'ENE')

    act = by_topic['nws-alerts/active'][0]
    check('/active top-level rollups accurate',
          act['count'] == 1 and act['all_clear'] is False and act['max_priority'] == 5
          and act['top_eee'] == 'TOR' and act['any_in_polygon'] is True
          and act['max_wind_mph'] == 70 and act['max_hail_in'] == 1.5)

    # 2. NWS issues CAN cancellation -> emits nws-alerts/clear (cancelled) + resets /active
    _PUBLISHED.clear()
    ing.ingest(IncomingAlert(
        source='api', event_name='Tornado Warning', eee='TOR',
        issue_ts=now + 120,
        vtec={'action': 'CAN', 'office': 'KDTX', 'phen': 'TO', 'sig': 'W',
              'etn': '0055', 'key': 'KDTX.TO.W.0055.2026'},
        native_id='urn:oid:tor.55.can',
        fips={'026125'}, ugc={'MIC125'},
        expires_ts=now + 1800,
    ))
    clear_msgs = [p for t, p, _, _ in _PUBLISHED if t == 'nws-alerts/clear']
    act_after = [p for t, p, _, _ in _PUBLISHED if t == 'nws-alerts/active'][-1]
    check('CAN emits nws-alerts/clear once with clear_reason="cancelled" & all_clear=True',
          len(clear_msgs) == 1 and clear_msgs[0]['clear_reason'] == 'cancelled'
          and clear_msgs[0]['all_clear'] is True and clear_msgs[0]['id'] == id1)
    check('/active rollup resets to all_clear=True, max_priority=0',
          act_after['count'] == 0 and act_after['all_clear'] is True and act_after['max_priority'] == 0)

    # 3. Natural expiration via publish_active() emits nws-alerts/clear (expired) once
    id2 = ing.ingest(IncomingAlert(
        source='api', event_name='Severe Thunderstorm Warning', eee='SVR',
        issue_ts=now,
        vtec={'action': 'NEW', 'office': 'KDTX', 'phen': 'SV', 'sig': 'W',
              'etn': '0088', 'key': 'KDTX.SV.W.0088.2026'},
        native_id='urn:oid:svr.88',
        fips={'026125'}, ugc={'MIC125'},
        expires_ts=time.time() + 5,
    ))
    # Fast-forward row's expires_at by 10s in SQLite to simulate clock passing expiry
    with alertdb._conn() as c:
        c.execute('UPDATE alerts SET expires_at = ? WHERE id = ?', (time.time() - 5, id2))
        c.commit()
    _PUBLISHED.clear()
    mqtt_pub.publish_active()
    exp_clears = [p for t, p, _, _ in _PUBLISHED if t == 'nws-alerts/clear']
    check('natural expiry emits nws-alerts/clear with clear_reason="expired"',
          len(exp_clears) == 1 and exp_clears[0]['id'] == id2
          and exp_clears[0]['clear_reason'] == 'expired')

    _PUBLISHED.clear()
    mqtt_pub.publish_active()
    check('subsequent publish_active() does not duplicate /clear',
          not any(t == 'nws-alerts/clear' for t, _, _, _ in _PUBLISHED))

    # 4. Test-alert topic modes: separate vs off
    settings.set_setting('MQTT_TEST_TOPIC_MODE', 'separate')
    _PUBLISHED.clear()
    ing.ingest(IncomingAlert(
        source='test', event_name='Tornado Warning', eee='TOR',
        issue_ts=time.time(),
        vtec={'action': 'NEW', 'office': 'TEST', 'phen': 'TO', 'sig': 'W',
              'etn': '0000', 'key': 'TEST.TO.W.9991'},
        fips={'026125'}, expires_ts=time.time() + 600, is_test=True,
    ))
    check('MQTT_TEST_TOPIC_MODE=separate routes test to nws-alerts/test (not /alert)',
          any(t == 'nws-alerts/test' for t, _, _, _ in _PUBLISHED)
          and not any(t == 'nws-alerts/alert' for t, _, _, _ in _PUBLISHED))

    settings.set_setting('MQTT_TEST_TOPIC_MODE', 'off')
    _PUBLISHED.clear()
    ing.ingest(IncomingAlert(
        source='test', event_name='Tornado Warning', eee='TOR',
        issue_ts=time.time(),
        vtec={'action': 'NEW', 'office': 'TEST', 'phen': 'TO', 'sig': 'W',
              'etn': '0000', 'key': 'TEST.TO.W.9992'},
        fips={'026125'}, expires_ts=time.time() + 600, is_test=True,
    ))
    check('MQTT_TEST_TOPIC_MODE=off suppresses test alerts on MQTT', len(_PUBLISHED) == 0)


def test_mqtt_advanced_filtering_and_env_upgrade_preservation():
    print('Advanced MQTT filtering (decoupled from ntfy) + .env-only upgrade dirty-save preservation')
    fresh_env()

    # 1. Verify dirty-only save does NOT shadow untouched .env settings into SQLite
    os.environ['API_ZONES'] = 'MIC125 MIC163'
    os.environ['RADIO_GAIN'] = '40'
    try:
        full_form = {k: info['value'] for k, info in admin_schema.snapshot().items()}
        full_form['SITE_TITLE'] = 'Upgraded Dashboard'   # user changed ONLY SITE_TITLE
        admin_schema.validate_and_save(full_form)
        snap = admin_schema.snapshot()
        check('changed setting stored in DB', snap['SITE_TITLE']['source'] == 'db')
        check('untouched .env settings stay ENV (never shadowed in SQLite)',
              snap['API_ZONES']['source'] == 'env' and snap['RADIO_GAIN']['source'] == 'env',
              (snap['API_ZONES']['source'], snap['RADIO_GAIN']['source']))
    finally:
        os.environ.pop('API_ZONES', None)
        os.environ.pop('RADIO_GAIN', None)

    # 2. Decoupled MQTT vs Notification gate: silence WWY on phone push (`NOTIFY_EVENT_CODES=TOR`),
    #    while MQTT default (`all_nontest`) still receives WWY!
    settings.set_many({
        'MQTT_ENABLED': 'true',
        'NOTIFY_EVENT_CODES': 'TOR',
        'MQTT_FILTER_MODE': 'all_nontest',
    })
    _PUBLISHED.clear()
    now = time.time()
    wwy_id = ing.ingest(IncomingAlert(
        source='api', event_name='Winter Weather Advisory', eee='WWY',
        issue_ts=now,
        vtec={'action': 'NEW', 'office': 'KDTX', 'phen': 'WW', 'sig': 'Y',
              'etn': '0012', 'key': 'KDTX.WW.Y.0012.2026'},
        native_id='urn:oid:wwy.12',
        fips={'026125'}, ugc={'MIC125'}, expires_ts=now + 3600,
    ))
    check('WWY silenced on phone notifications (notified_at is NULL)',
          alertdb.get_alert(wwy_id)['notified_at'] is None)
    check('WWY still published to MQTT under default all_nontest mode',
          any(t == 'nws-alerts/alert' and p['eee'] == 'WWY' for t, p, _, _ in _PUBLISHED))

    # 3. Routine broadcast test (RWT) excluded by default `all_nontest`, included by `all`
    _PUBLISHED.clear()
    ing.ingest(IncomingAlert(
        source='radio', event_name='Required Weekly Test', eee='RWT',
        issue_ts=now, fips={'026125'}, expires_ts=now + 900, raw_text='RWT',
    ))
    check('RWT excluded from MQTT by default all_nontest mode', len(_PUBLISHED) == 0)

    # 4. Custom MQTT allowlist (`MQTT_FILTER_MODE=custom`, `MQTT_EVENT_CODES=TOR FFW`)
    settings.set_many({
        'MQTT_FILTER_MODE': 'custom',
        'MQTT_EVENT_CODES': 'TOR FFW',
    })
    _PUBLISHED.clear()
    ing.ingest(IncomingAlert(
        source='api', event_name='Wind Advisory', eee='WIY',
        issue_ts=now,
        vtec={'action': 'NEW', 'office': 'KDTX', 'phen': 'WI', 'sig': 'Y',
              'etn': '0020', 'key': 'KDTX.WI.Y.0020.2026'},
        native_id='urn:oid:wiy.20',
        fips={'026125'}, ugc={'MIC125'}, expires_ts=now + 3600,
    ))
    check('WIY blocked by custom MQTT_EVENT_CODES="TOR FFW"', len(_PUBLISHED) == 0)

    ing.ingest(IncomingAlert(
        source='api', event_name='Flash Flood Warning', eee='FFW',
        issue_ts=now,
        vtec={'action': 'NEW', 'office': 'KDTX', 'phen': 'FF', 'sig': 'W',
              'etn': '0021', 'key': 'KDTX.FF.W.0021.2026'},
        native_id='urn:oid:ffw.21',
        fips={'026125'}, ugc={'MIC125'}, expires_ts=now + 3600,
    ))
    act_msgs = [p for t, p, _, _ in _PUBLISHED if t == 'nws-alerts/active']
    check('FFW allowed by custom MQTT_EVENT_CODES & /active excludes filtered-out advisories',
          any(t == 'nws-alerts/alert' and p['eee'] == 'FFW' for t, p, _, _ in _PUBLISHED)
          and act_msgs[-1]['active_eees'] == ['FFW'], act_msgs[-1] if act_msgs else None)


def test_monthly_rwt_to_rmt_promotion():
    import datetime
    from zoneinfo import ZoneInfo
    print('Monthly RWT → RMT promotion: 1st RWT of month -> RMT, weeks 2-5 -> RWT, persists across restarts, month rollover & reset')
    fresh_env()
    settings.set_many({
        'MQTT_ENABLED': 'true',
        'MQTT_TOPIC': 'nws-alerts',
        'MQTT_FILTER_MODE': 'min_priority_4',   # strict weather filter
        'MQTT_PROMOTE_FIRST_RWT_TO_RMT': 'true',
        'NOTIFY_EVENT_CODES': 'TOR SVR FFW',    # keep phones silent on RWT!
        'SITE_TIMEZONE': 'America/Chicago',
    })

    cst = ZoneInfo('America/Chicago')
    jan_wk1 = datetime.datetime(2027, 1, 6, 11, 15, tzinfo=cst).timestamp()
    jan_wk2 = datetime.datetime(2027, 1, 13, 11, 15, tzinfo=cst).timestamp()
    feb_wk1 = datetime.datetime(2027, 2, 3, 11, 15, tzinfo=cst).timestamp()

    # 0. Synthetic dashboard test RWT (`is_test=1`) must NOT consume real monthly latch
    _PUBLISHED.clear()
    ing.ingest(IncomingAlert(
        source='test', event_name='Required Weekly Test', eee='RWT',
        issue_ts=jan_wk1 - 60, fips={'031055'}, expires_ts=jan_wk1 + 900,
        is_test=True,
    ))
    check('dashboard synthetic test RWT did not consume monthly latch',
          alertdb.get_rmt_latch_status()['month'] is None)

    # 1. First real radio RWT of January -> imposed as RMT on MQTT!
    _PUBLISHED.clear()
    rwt1_id = ing.ingest(IncomingAlert(
        source='radio', event_name='Required Weekly Test', eee='RWT',
        issue_ts=jan_wk1, fips={'031055'}, expires_ts=jan_wk1 + 900,
        raw_text='KOAX RWT week 1',
    ))
    al1 = [p for t, p, _, _ in _PUBLISHED if t == 'nws-alerts/alert']
    check('1st RWT of Jan published to MQTT despite min_priority_4 weather filter', len(al1) == 1)
    check('1st RWT of Jan imposed as eee="RMT" & "Required Monthly Test" with metadata',
          al1[0]['eee'] == 'RMT'
          and al1[0]['event_name'] == 'Required Monthly Test'
          and al1[0]['original_eee'] == 'RWT'
          and al1[0]['promoted_to_rmt'] is True, al1[0])
    check('phone notifications stayed silent on RWT',
          alertdb.get_alert(rwt1_id)['notified_at'] is None)
    check('SQLite alert row marked promoted_rmt=1 and latch set to 2027-01',
          alertdb.get_alert(rwt1_id)['promoted_rmt'] == 1
          and alertdb.get_rmt_latch_status()['month'] == '2027-01')

    # Follow-up audio_ready on the same alert keeps RMT identity consistently
    _PUBLISHED.clear()
    mqtt_pub.publish(alertdb.get_alert(rwt1_id), 'audio_ready')
    aud_msg = [p for t, p, _, _ in _PUBLISHED if t == 'nws-alerts/alert'][0]
    check('follow-up audio_ready on promoted alert preserves eee="RMT"',
          aud_msg['eee'] == 'RMT' and aud_msg['promoted_to_rmt'] is True)

    # 2. Simulate container restart (clear in-memory caches) -> 2nd RWT of January stays RWT!
    settings.invalidate_cache()
    _PUBLISHED.clear()
    ing.ingest(IncomingAlert(
        source='radio', event_name='Required Weekly Test', eee='RWT',
        issue_ts=jan_wk2, fips={'031055'}, expires_ts=jan_wk2 + 900,
        raw_text='KOAX RWT week 2',
    ))
    al2 = [p for t, p, _, _ in _PUBLISHED if t == 'nws-alerts/alert']
    check('2nd RWT of Jan stays eee="RWT" (weekly check only, survives restart)',
          len(al2) == 1 and al2[0]['eee'] == 'RWT'
          and al2[0]['event_name'] == 'Required Weekly Test'
          and al2[0]['promoted_to_rmt'] is False, al2[0])

    # 3. Rollover into February -> 1st RWT of Feb promotes to RMT automatically!
    _PUBLISHED.clear()
    ing.ingest(IncomingAlert(
        source='radio', event_name='Required Weekly Test', eee='RWT',
        issue_ts=feb_wk1, fips={'031055'}, expires_ts=feb_wk1 + 900,
        raw_text='KOAX RWT Feb week 1',
    ))
    al3 = [p for t, p, _, _ in _PUBLISHED if t == 'nws-alerts/alert']
    check('1st RWT of Feb rolls over and promotes to eee="RMT"',
          len(al3) == 1 and al3[0]['eee'] == 'RMT' and al3[0]['promoted_to_rmt'] is True
          and alertdb.get_rmt_latch_status()['month'] == '2027-02')

    # 4. Manual latch reset rearms current month
    alertdb.reset_rmt_latch()
    check('reset_rmt_latch() clears monthly latch',
          alertdb.get_rmt_latch_status()['month'] is None)
    _PUBLISHED.clear()
    ing.ingest(IncomingAlert(
        source='radio', event_name='Required Weekly Test', eee='RWT',
        issue_ts=feb_wk1 + 604800, fips={'031055'}, expires_ts=feb_wk1 + 605700,
        raw_text='KOAX RWT Feb week 2 after manual reset',
    ))
    al4 = [p for t, p, _, _ in _PUBLISHED if t == 'nws-alerts/alert']
    check('after manual reset, next RWT promotes to RMT on demand',
          len(al4) == 1 and al4[0]['eee'] == 'RMT')


def test_indepth_test_simulator_api_and_lifecycle():
    print('In-depth Test Simulator: PDS/LEO spotter TOR, polygon proximity modes, storm motion, CON escalation & CAN /clear')
    fresh_env()
    import test_sim

    settings.set_many({
        'LOCATION': '41.2565,-95.9345',
        'MQTT_ENABLED': 'true',
        'MQTT_TOPIC': 'nws-alerts',
        'MQTT_TEST_TOPIC_MODE': 'normal',
    })

    # 1. Start with Radar-Indicated TOR in near-miss mode (~3.5 mi outside polygon)
    _PUBLISHED.clear()
    d1 = test_sim.run_test_alert({
        'vtec_action': 'NEW',
        'eee': 'TOR',
        'duration_mins': 15,
        'polygon_mode': 'near',
        'spotter_source': 'radar',
        'hazards': {'tornado_detection': 'RADAR INDICATED', 'max_hail_in': 1.25,
                    'pds': False, 'emergency': False},
        'storm_motion': {'toward_compass': 'NE', 'speed_mph': 35},
        'mqtt_include_active': True,
        'dry_run': False,
    })
    check('near-miss TOR returns in_polygon=False (~2.5-5.0 mi)',
          d1['in_polygon'] is False and 2.5 <= d1['distance_mi'] <= 5.0, d1)
    al_new = [p for t, p, _, _ in _PUBLISHED if t == 'nws-alerts/alert'][-1]
    act_new = [p for t, p, _, _ in _PUBLISHED if t == 'nws-alerts/active'][-1]
    check('MQTT /alert has kind="new", is_test=1, in_polygon=False, toward_compass="NE" (from 225 deg)',
          al_new['kind'] == 'new' and al_new['is_test'] == 1
          and al_new['in_polygon'] is False
          and al_new['storm_motion']['toward_compass'] == 'NE'
          and al_new['storm_motion']['toward_deg'] == 45
          and al_new['storm_motion']['from_deg'] == 225
          and al_new['storm_motion']['speed_mph'] == 35, al_new)
    check('mqtt_include_active=True opted test alert into retained /active',
          act_new['count'] == 1 and act_new['any_in_polygon'] is False, act_new)

    # 2. Escalate same active test alert (CON) -> PDS Confirmed Tornado via LEO & Storm Spotters + Direct Hit (inside)!
    _PUBLISHED.clear()
    d2 = test_sim.run_test_alert({
        'vtec_action': 'CON',
        'target_alert_id': d1['id'],
        'eee': 'TOR',
        'duration_mins': 30,
        'polygon_mode': 'inside',
        'spotter_source': 'leo_spotters',
        'hazards': {
            'tornado_detection': 'OBSERVED',
            'tornado_damage_threat': 'CONSIDERABLE',
            'max_hail_in': 2.50,
            'pds': True,
            'emergency': False,
        },
        'storm_motion': {'toward_compass': 'ENE', 'speed_mph': 45},
        'mqtt_include_active': True,
        'dry_run': False,
    })
    check('CON escalation updates same alert id in place & moves polygon to Direct Hit (in_polygon=True)',
          d2['id'] == d1['id'] and d2['in_polygon'] is True, d2)
    al_upd = [p for t, p, _, _ in _PUBLISHED if t == 'nws-alerts/alert'][-1]
    act_upd = [p for t, p, _, _ in _PUBLISHED if t == 'nws-alerts/active'][-1]
    check('MQTT /alert emits kind="update", is_escalation=True, OBSERVED, PDS, LEO/spotter text & ENE @ 45 mph',
          al_upd['kind'] == 'update'
          and al_upd['is_escalation'] is True
          and al_upd['update_count'] == 1
          and al_upd['in_polygon'] is True
          and al_upd['distance_mi'] == 0.0
          and al_upd['hazards']['tornado_detection'] == 'OBSERVED'
          and al_upd['hazards']['tornado_damage_threat'] == 'CONSIDERABLE'
          and al_upd['hazards']['pds'] is True
          and al_upd['hazards']['max_hail_in'] == 2.5
          and al_upd['storm_motion']['toward_compass'] == 'ENE'
          and al_upd['storm_motion']['speed_mph'] == 45
          and '[TEST]' in al_upd['headline']
          and 'Law enforcement and trained weather spotters' in al_upd['description'], al_upd)
    check('retained /active reflects any_observed_tornado=True, any_in_polygon=True, any_emergency_or_pds=True',
          act_upd['any_observed_tornado'] is True
          and act_upd['any_in_polygon'] is True
          and act_upd['any_emergency_or_pds'] is True, act_upd)

    # 3. Cancel active test alert (CAN) -> emits nws-alerts/clear ONLY (no spurious /alert) & resets /active!
    _PUBLISHED.clear()
    test_sim.run_test_alert({
        'vtec_action': 'CAN',
        'target_alert_id': d1['id'],
    })
    clr_msgs = [p for t, p, _, _ in _PUBLISHED if t == 'nws-alerts/clear']
    spurious_alerts = [p for t, p, _, _ in _PUBLISHED if t == 'nws-alerts/alert']
    act_clr = [p for t, p, _, _ in _PUBLISHED if t == 'nws-alerts/active'][-1]
    check('CAN emits nws-alerts/clear (clear_reason="cancelled") without firing nws-alerts/alert',
          len(clr_msgs) == 1 and clr_msgs[0]['clear_reason'] == 'cancelled'
          and clr_msgs[0]['id'] == d1['id'] and len(spurious_alerts) == 0,
          (clr_msgs, spurious_alerts))
    check('retained /active resets to count=0, all_clear=True after test CAN',
          act_clr['count'] == 0 and act_clr['all_clear'] is True, act_clr)

    # 4. Distant ('far' > 12 mi) & No-Polygon ('none' -> null) proximity modes
    r_far = test_sim.run_test_alert({
        'eee': 'SVR', 'polygon_mode': 'far', 'dry_run': True,
    })
    r_none = test_sim.run_test_alert({
        'eee': 'SVR', 'polygon_mode': 'none', 'dry_run': True,
    })
    check('far polygon_mode yields in_polygon=False & distance_mi >= 12.0; none yields in_polygon=None',
          r_far['in_polygon'] is False and r_far['distance_mi'] >= 12.0
          and r_none['in_polygon'] is None and r_none['include_polygon'] is False,
          (r_far, r_none))


if __name__ == '__main__':
    try:
        test_nwws_and_cap_hazard_motion_parsers()
        test_offline_voice_phraseology_and_wyoming_stt()
        test_polygon_proximity_and_mqtt_lifecycle()
        test_mqtt_advanced_filtering_and_env_upgrade_preservation()
        test_monthly_rwt_to_rmt_promotion()
        test_indepth_test_simulator_api_and_lifecycle()
    finally:
        for d in _TMP_DIRS:
            shutil.rmtree(d, ignore_errors=True)
    print(f'\n{_PASS} passed, {_FAIL} failed')
    sys.exit(1 if _FAIL else 0)
