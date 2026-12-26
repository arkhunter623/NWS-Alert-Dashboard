#!/usr/bin/env python3
#
# NWS Alert Dashboard
# Copyright (C) 2026 Rob Wolff <rob@borked.io>
# Licensed under the GNU General Public License v3.0 or later.
#
"""Unit & integration tests for Phase 1 + Phase 2:
  - Encrypted SQLite settings store & config.py precedence
  - Argon2id local authentication, sessions, CSRF, and rate limiting
  - OIDC Authorization Code + PKCE (S256), Login-CSRF binding, RS256/ES256 JWKS
  - Jinja2 template syntax & Python module compilation
"""
import base64
import hashlib
import json
import os
import py_compile
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

import alerts as alertdb
import auth
import config
import oidc
import settings

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa, utils
from jinja2 import Environment, FileSystemLoader

_PASS = 0
_FAIL = 0
_TMP_DIRS = []


def check(name, cond, detail=''):
    global _PASS, _FAIL
    if cond:
        _PASS += 1
        print(f'  ok    {name}')
    else:
        _FAIL += 1
        print(f'  FAIL  {name}  {detail}')


def fresh_env():
    d = tempfile.mkdtemp(prefix='nws_test_')
    _TMP_DIRS.append(d)
    alertdb.DB_PATH = os.path.join(d, 'alerts.db')
    alertdb._initialized = False
    settings.invalidate_cache()
    oidc._discovery_cache.clear()
    oidc._jwks_cache.clear()
    return d


def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b'=').decode('ascii')


def int_b64u(n: int, length: int = None) -> str:
    if length is None:
        length = max(1, (n.bit_length() + 7) // 8)
    return b64u(n.to_bytes(length, 'big'))


def sign_rs256_jwt(priv_key, kid: str, claims: dict) -> str:
    hdr = b64u(json.dumps({'alg': 'RS256', 'typ': 'JWT', 'kid': kid}).encode())
    pay = b64u(json.dumps(claims).encode())
    signing_input = f'{hdr}.{pay}'.encode('ascii')
    sig = priv_key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    return f'{hdr}.{pay}.{b64u(sig)}'


def sign_es256_jwt(priv_key, kid: str, claims: dict) -> str:
    hdr = b64u(json.dumps({'alg': 'ES256', 'typ': 'JWT', 'kid': kid}).encode())
    pay = b64u(json.dumps(claims).encode())
    signing_input = f'{hdr}.{pay}'.encode('ascii')
    der_sig = priv_key.sign(signing_input, ec.ECDSA(hashes.SHA256()))
    r, s = utils.decode_dss_signature(der_sig)
    raw_sig = r.to_bytes(32, 'big') + s.to_bytes(32, 'big')
    return f'{hdr}.{pay}.{b64u(raw_sig)}'


def test_settings_precedence_and_encryption():
    print('settings store: precedence (DB → env → default) & Fernet encryption at rest')
    d = fresh_env()
    os.environ['SITE_TITLE'] = 'From Env'
    os.environ['API_POLL_SECS'] = '120'
    try:
        check('falls back to env before DB exists', config.env('SITE_TITLE') == 'From Env')
        check('falls back to default when unset', config.env('SITE_FOOTER', 'Def') == 'Def')

        settings.set_setting('SITE_TITLE', 'From Admin DB')
        settings.set_setting('API_POLL_SECS', '45')
        settings.set_setting('OIDC_CLIENT_SECRET', 'super-secret-oidc-key')
        settings.set_setting('MQTT_PASS', 'node-red-secret-pass')

        check('DB overrides env string', config.env('SITE_TITLE') == 'From Admin DB')
        check('DB overrides env int', config.env_int('API_POLL_SECS', 120) == 45)
        check('secret transparently decrypted via config.env',
              config.env('OIDC_CLIENT_SECRET') == 'super-secret-oidc-key')

        # Verify secret.key permissions and raw ciphertext in SQLite
        key_file = Path(d) / 'secret.key'
        check('secret.key created with 0600 mode',
              key_file.exists() and (key_file.stat().st_mode & 0o777) == 0o600,
              oct(key_file.stat().st_mode) if key_file.exists() else 'missing')

        with sqlite3.connect(alertdb.DB_PATH) as c:
            raw_oidc = c.execute(
                "SELECT value, is_secret FROM settings WHERE key = 'OIDC_CLIENT_SECRET'"
            ).fetchone()
            raw_title = c.execute(
                "SELECT value, is_secret FROM settings WHERE key = 'SITE_TITLE'"
            ).fetchone()
        check('secret encrypted at rest in SQLite',
              raw_oidc[0].startswith('enc:v1:') and 'super-secret' not in raw_oidc[0]
              and raw_oidc[1] == 1, raw_oidc)
        check('non-secret stored cleanly', raw_title[0] == 'From Admin DB' and raw_title[1] == 0)

        masked = settings.get_all_settings(mask_secrets=True)
        check('get_all_settings masks secret values',
              masked['OIDC_CLIENT_SECRET']['value'] == '••••••••'
              and masked['OIDC_CLIENT_SECRET']['has_value'] is True)

        settings.delete_setting('SITE_TITLE')
        check('delete_setting reverts to env fallback', config.env('SITE_TITLE') == 'From Env')
    finally:
        os.environ.pop('SITE_TITLE', None)
        os.environ.pop('API_POLL_SECS', None)


def test_local_auth_argon2_sessions_csrf_ratelimit():
    print('local auth: Argon2id PHC, atomic setup lock, SHA-256 sessions, CSRF, rate limit')
    fresh_env()

    # Password validation
    check('rejects short password (<12)', auth.validate_password('short123', 'nix') is not None)
    check('rejects password == username',
          auth.validate_password('administrator1', 'Administrator1') is not None)
    check('accepts 12+ char passphrase',
          auth.validate_password('correct horse battery staple', 'nix') is None)

    # First-run atomic setup
    u1 = auth.create_local_user('nix_admin', 'yule-storm-watch-2026!',
                                display_name='Nix', is_admin=True, first_user_only=True)
    check('created initial admin user', u1['username'] == 'nix_admin' and u1['is_admin'] is True)

    locked = False
    try:
        auth.create_local_user('second_setup', 'another-valid-password-123', first_user_only=True)
    except PermissionError:
        locked = True
    check('first_user_only blocks second setup attempt', locked)

    # Verify PHC Argon2id hash stored in DB
    with sqlite3.connect(alertdb.DB_PATH) as c:
        pw_hash = c.execute('SELECT password_hash FROM users WHERE id = ?', (u1['id'],)).fetchone()[0]
    check('stored hash is RFC 9106 Argon2id PHC',
          pw_hash.startswith('$argon2id$v=19$m=65536,t=3,p=4$'), pw_hash)

    # Case-insensitive login + bad credentials rejection
    check('case-insensitive login succeeds',
          auth.authenticate_local('NIX_ADMIN', 'yule-storm-watch-2026!') is not None)
    check('wrong password rejected',
          auth.authenticate_local('nix_admin', 'wrong-password-attempt') is None)
    check('unknown user rejected cleanly',
          auth.authenticate_local('no_such_user', 'yule-storm-watch-2026!') is None)

    # Session hashing & CSRF
    raw_tok, csrf_tok, ttl = auth.create_session(u1['id'], '192.168.1.50', 'TestAgent/1.0')
    with sqlite3.connect(alertdb.DB_PATH) as c:
        stored_hashes = [r[0] for r in c.execute('SELECT token_hash FROM sessions').fetchall()]
    check('raw session token NEVER stored in SQLite',
          raw_tok not in stored_hashes and len(stored_hashes) == 1)

    sess = auth.get_session(raw_tok)
    check('session resolves user + csrf',
          sess is not None and sess['user']['username'] == 'nix_admin'
          and auth.verify_csrf(sess['csrf_token'], csrf_tok))
    check('bad csrf rejected', not auth.verify_csrf(sess['csrf_token'], 'forged-token'))

    # Password change revokes other sessions
    tok2, _, _ = auth.create_session(u1['id'], '192.168.1.51', 'OtherDevice')
    auth.change_password(u1['id'], 'updated-yule-passphrase-2027!', keep_session_token=raw_tok)
    check('kept current session after password change', auth.get_session(raw_tok) is not None)
    check('revoked other session after password change', auth.get_session(tok2) is None)
    check('old password no longer works',
          auth.authenticate_local('nix_admin', 'yule-storm-watch-2026!') is None)
    check('new password works',
          auth.authenticate_local('nix_admin', 'updated-yule-passphrase-2027!') is not None)

    auth.revoke_session(raw_tok)
    check('logout revokes session immediately', auth.get_session(raw_tok) is None)

    # Pre-auth form CSRF
    c_nonce, f_tok = auth.issue_pre_csrf('login')
    check('valid pre-auth CSRF accepted', auth.verify_pre_csrf('login', c_nonce, f_tok))
    check('cross-purpose pre-auth CSRF rejected', not auth.verify_pre_csrf('setup', c_nonce, f_tok))
    check('mismatched cookie pre-auth CSRF rejected',
          not auth.verify_pre_csrf('login', 'wrong-cookie-nonce-value-123456', f_tok))

    # Brute-force rate limiting
    os.environ['AUTH_MAX_LOGIN_ATTEMPTS'] = '4'
    try:
        ip = '10.0.0.99'
        for _ in range(4):
            ok, _ = auth.check_rate_limit(ip, 'nix_admin')
            assert ok
            auth.record_failed_attempt(ip, 'nix_admin')
        ok, retry = auth.check_rate_limit(ip, 'nix_admin')
        check('rate limiter locks out after max failed attempts', (not ok) and retry > 0, (ok, retry))
        auth.clear_failed_attempts(ip, 'nix_admin')
        ok2, _ = auth.check_rate_limit(ip, 'nix_admin')
        check('rate limiter clears after successful login', ok2)
    finally:
        os.environ.pop('AUTH_MAX_LOGIN_ATTEMPTS', None)


def test_oidc_pkce_and_jwks():
    print('OIDC SSO: discovery, PKCE S256, Login-CSRF defense, RS256 & ES256 JWKS, group RBAC')
    fresh_env()

    # Create a local user named 'alice' first to verify OIDC user collision safety
    auth.create_local_user('alice', 'local-alice-passphrase-123', is_admin=True)

    # Generate real RSA-2048 and EC P-256 signing keys for our mock IdP
    rsa_priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    rsa_nums = rsa_priv.public_key().public_numbers()
    rsa_jwk = {
        'kty': 'RSA', 'use': 'sig', 'alg': 'RS256', 'kid': 'rsa-key-1',
        'n': int_b64u(rsa_nums.n), 'e': int_b64u(rsa_nums.e),
    }

    ec_priv = ec.generate_private_key(ec.SECP256R1())
    ec_nums = ec_priv.public_key().public_numbers()
    ec_jwk = {
        'kty': 'EC', 'crv': 'P-256', 'use': 'sig', 'alg': 'ES256', 'kid': 'ec-key-1',
        'x': int_b64u(ec_nums.x, 32), 'y': int_b64u(ec_nums.y, 32),
    }

    issuer = 'https://sso.example.test/application/o/nws-alerts'
    redirect_uri = 'https://alerts.example.test/auth/oidc/callback'
    discovery_doc = {
        'issuer': issuer,
        'authorization_endpoint': f'{issuer}/authorize',
        'token_endpoint': f'{issuer}/token',
        'userinfo_endpoint': f'{issuer}/userinfo',
        'jwks_uri': f'{issuer}/jwks',
    }
    jwks_doc = {'keys': [rsa_jwk, ec_jwk]}

    settings.set_many({
        'OIDC_ENABLED': 'true',
        'OIDC_PROVIDER_NAME': 'Authentik',
        'OIDC_ISSUER_URL': issuer,
        'OIDC_CLIENT_ID': 'nws-dashboard-client',
        'OIDC_CLIENT_SECRET': 'oidc-secret-xyz',
        'OIDC_ADMIN_GROUP': 'weather-admins',
    })

    # Stub HTTP requests to our mock IdP
    captured_token_req = {}
    next_id_token = {'jwt': '', 'userinfo': {}}

    class _FakeResp:
        def __init__(self, data, status=200):
            self._data = data
            self.status_code = status
            self.ok = (200 <= status < 300)

        def raise_for_status(self):
            if not self.ok:
                raise RuntimeError(f'HTTP {self.status_code}')

        def json(self):
            return self._data

    orig_get, orig_post = oidc.requests.get, oidc.requests.post

    def fake_get(url, **kwargs):
        if url.endswith('/.well-known/openid-configuration'):
            return _FakeResp(discovery_doc)
        if url == discovery_doc['jwks_uri']:
            return _FakeResp(jwks_doc)
        if url == discovery_doc['userinfo_endpoint']:
            return _FakeResp(next_id_token['userinfo'])
        raise AssertionError(f'Unexpected GET {url}')

    def fake_post(url, data=None, **kwargs):
        assert url == discovery_doc['token_endpoint']
        captured_token_req.clear()
        captured_token_req.update(data or {})
        captured_token_req['_auth'] = kwargs.get('auth')
        return _FakeResp({'id_token': next_id_token['jwt'], 'access_token': 'acc-123'})

    oidc.requests.get = fake_get
    oidc.requests.post = fake_post
    try:
        # 1. Start OIDC login & inspect PKCE parameters
        auth_url, bind_cookie = oidc.start_login(redirect_uri, next_url='/')
        parsed = urlparse(auth_url)
        qs = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        check('PKCE S256 challenge sent', qs.get('code_challenge_method') == 'S256' and bool(qs.get('code_challenge')))
        check('state & nonce present', bool(qs.get('state')) and bool(qs.get('nonce')))

        # 2. Login-CSRF attempt (wrong browser_bind cookie) fails and consumes state
        csrf_blocked = False
        try:
            oidc.complete_login('code-1', qs['state'], 'attacker-cookie', redirect_uri)
        except oidc.OIDCError:
            csrf_blocked = True
        check('Login-CSRF (mismatched browser cookie) blocked', csrf_blocked)

        # 3. Valid RS256 login + PKCE code_verifier match + UserInfo group enrichment
        auth_url, bind_cookie = oidc.start_login(redirect_uri, next_url='/')
        qs = {k: v[0] for k, v in parse_qs(urlparse(auth_url).query).items()}
        now = int(time.time())
        next_id_token['jwt'] = sign_rs256_jwt(rsa_priv, 'rsa-key-1', {
            'iss': issuer,
            'sub': 'oidc-sub-alice-001',
            'aud': 'nws-dashboard-client',
            'exp': now + 300,
            'iat': now,
            'nonce': qs['nonce'],
        })
        next_id_token['userinfo'] = {
            'sub': 'oidc-sub-alice-001',
            'preferred_username': 'alice',
            'name': 'Alice (SSO)',
            'email': 'alice@example.test',
            'groups': ['weather-admins', 'home'],
        }
        user, next_url = oidc.complete_login('auth-code-rs256', qs['state'], bind_cookie, redirect_uri)

        # Verify PKCE S256 code_verifier sent to token endpoint actually hashes to code_challenge!
        expected_chal = b64u(hashlib.sha256(captured_token_req['code_verifier'].encode('ascii')).digest())
        check('PKCE code_verifier hashes to authorization code_challenge',
              expected_chal == qs['code_challenge'])
        check('client_secret_basic sent to token endpoint',
              captured_token_req['_auth'] == ('nws-dashboard-client', 'oidc-secret-xyz'))
        check('OIDC user created as admin without colliding with local alice',
              user['username'] == 'alice-2' and user['is_admin'] is True
              and user['auth_provider'] == 'oidc', user)

        # Replay of the same state must fail
        replayed = False
        try:
            oidc.complete_login('auth-code-rs256', qs['state'], bind_cookie, redirect_uri)
        except oidc.OIDCError:
            replayed = True
        check('replayed OIDC state rejected', replayed)

        # 4. Valid ES256 (ECDSA P-256) ID token verification
        auth_url2, bind2 = oidc.start_login(redirect_uri)
        qs2 = {k: v[0] for k, v in parse_qs(urlparse(auth_url2).query).items()}
        next_id_token['jwt'] = sign_es256_jwt(ec_priv, 'ec-key-1', {
            'iss': issuer,
            'sub': 'oidc-sub-bob-002',
            'aud': ['nws-dashboard-client'],
            'azp': 'nws-dashboard-client',
            'exp': now + 300,
            'iat': now,
            'nonce': qs2['nonce'],
            'preferred_username': 'bob',
            'groups': ['weather-admins'],
        })
        next_id_token['userinfo'] = {'sub': 'oidc-sub-bob-002'}
        bob, _ = oidc.complete_login('auth-code-es256', qs2['state'], bind2, redirect_uri)
        check('ES256 ID token verified & user provisioned', bob['username'] == 'bob' and bob['is_admin'])

        # 5. Missing required admin group rejected when OIDC_ALLOW_VIEWERS=false
        auth_url3, bind3 = oidc.start_login(redirect_uri)
        qs3 = {k: v[0] for k, v in parse_qs(urlparse(auth_url3).query).items()}
        next_id_token['jwt'] = sign_rs256_jwt(rsa_priv, 'rsa-key-1', {
            'iss': issuer, 'sub': 'oidc-sub-guest', 'aud': 'nws-dashboard-client',
            'exp': now + 300, 'iat': now, 'nonce': qs3['nonce'],
            'preferred_username': 'guest', 'groups': ['guests'],
        })
        next_id_token['userinfo'] = {'sub': 'oidc-sub-guest'}
        denied = False
        try:
            oidc.complete_login('code-guest', qs3['state'], bind3, redirect_uri)
        except oidc.OIDCError:
            denied = True
        check('non-member of OIDC_ADMIN_GROUP denied login', denied)

        # 6. Tampered signature & wrong nonce rejected
        bad_jwt = next_id_token['jwt'][:-4] + 'AAAA'
        sig_rejected = False
        try:
            oidc.verify_id_token(bad_jwt, discovery_doc['jwks_uri'], issuer,
                                 'nws-dashboard-client', qs3['nonce'])
        except oidc.OIDCError:
            sig_rejected = True
        check('tampered JWS signature rejected', sig_rejected)

        nonce_rejected = False
        try:
            oidc.verify_id_token(next_id_token['jwt'], discovery_doc['jwks_uri'], issuer,
                                 'nws-dashboard-client', 'wrong-nonce')
        except oidc.OIDCError:
            nonce_rejected = True
        check('mismatched ID token nonce rejected', nonce_rejected)
    finally:
        oidc.requests.get = orig_get
        oidc.requests.post = orig_post


def test_compilation_and_templates():
    print('syntax & template check: py_compile all scripts + Jinja2 template rendering')
    py_files = sorted(SCRIPT_DIR.glob('*.py'))
    all_compiled = True
    for p in py_files:
        try:
            py_compile.compile(str(p), doraise=True)
        except py_compile.PyCompileError as e:
            all_compiled = False
            print(f'    compile error in {p}: {e}')
    check(f'all {len(py_files)} Python modules compile cleanly', all_compiled)

    env = Environment(loader=FileSystemLoader(str(SCRIPT_DIR / 'templates')), autoescape=True)
    idx_html = env.get_template('index.html').render(
        base='', boot=12345, title='NWS Alert Dashboard', subtitle='Oakland County, MI',
        footer='Yule Edition', radio_enabled=True,
        user={'display_name': 'Nix', 'auth_provider': 'oidc', 'is_admin': True},
        csrf_token='csrf-123', can_manage=True, needs_setup=False, show_login_btn=False,
        app_config_json=json.dumps({'base': '', 'canManage': True}),
    )
    check('index.html renders admin controls when signed in',
          'Send test alert' in idx_html and 'Sign out' in idx_html and 'Nix' in idx_html)

    anon_html = env.get_template('index.html').render(
        base='', boot=12345, title='NWS Alert Dashboard', subtitle='Oakland County, MI',
        footer='', radio_enabled=False, user=None, csrf_token='',
        can_manage=False, needs_setup=False, show_login_btn=True,
        app_config_json=json.dumps({'base': '', 'canManage': False}),
    )
    check('index.html hides test button & shows Sign in when anonymous',
          'Send test alert' not in anon_html and 'Sign in' in anon_html)

    login_html = env.get_template('login.html').render(
        base='', boot=12345, title='NWS Alert Dashboard', subtitle='',
        oidc_enabled=True, oidc_provider_name='Authentik', allow_local_login=True,
        form_csrf='pre-csrf', next_url='/', username='', error=None, notice=None,
        require_login=False,
    )
    check('login.html renders both OIDC SSO button and local login form',
          'Sign in with Authentik' in login_html and 'name="password"' in login_html)

    setup_html = env.get_template('setup.html').render(
        base='', boot=12345, title='NWS Alert Dashboard', subtitle='',
        form_csrf='setup-csrf', username='', display_name='', error=None, require_login=False,
    )
    check('setup.html renders initial admin setup form',
          'Create Administrator Account' in setup_html and 'password_confirm' in setup_html)


if __name__ == '__main__':
    try:
        test_settings_precedence_and_encryption()
        test_local_auth_argon2_sessions_csrf_ratelimit()
        test_oidc_pkce_and_jwks()
        test_compilation_and_templates()
    finally:
        for d in _TMP_DIRS:
            shutil.rmtree(d, ignore_errors=True)
    print(f'\n{_PASS} passed, {_FAIL} failed')
    sys.exit(1 if _FAIL else 0)
