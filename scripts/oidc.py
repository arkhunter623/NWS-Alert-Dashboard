#!/usr/bin/env python3
#
# NWS Alert Dashboard
# Copyright (C) 2026 Rob Wolff <rob@borked.io>
# Licensed under the GNU General Public License v3.0 or later.
#
"""OpenID Connect (OIDC) Relying Party implementation with PKCE (S256).

Supports standard OIDC Identity Providers (Authentik, Authelia, Pocket ID,
Keycloak, Zitadel, Okta, Google, etc.) via `.well-known/openid-configuration`
discovery, RFC 7636 PKCE (`S256`), browser-bound `state` (anti-Login-CSRF),
`nonce` verification, and asymmetric JWKS ID-token verification (`RS*`, `PS*`,
`ES*`, `EdDSA`).
"""
import base64
import hashlib
import hmac
import json
import os
import secrets
import sys
import threading
import time
from typing import Optional
from urllib.parse import urlencode, urlparse

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import auth
import config

try:
    from authlib.jose import JsonWebKey as _AuthlibJWK
    from authlib.jose import JsonWebToken as _AuthlibJWT
    _HAS_AUTHLIB = True
except ImportError:
    _HAS_AUTHLIB = False

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa, utils

_ALLOWED_ALGS = frozenset({
    'RS256', 'RS384', 'RS512',
    'PS256', 'PS384', 'PS512',
    'ES256', 'ES384', 'ES512',
    'EdDSA',
})

_cache_lock = threading.Lock()
_discovery_cache: dict[str, tuple[float, dict]] = {}
_jwks_cache: dict[str, tuple[float, dict]] = {}
_CACHE_TTL = 3600
_CLOCK_SKEW = 60


class OIDCError(Exception):
    """Raised when OIDC discovery, token exchange, or claim validation fails."""


def is_enabled() -> bool:
    return (config.env_bool('OIDC_ENABLED', False)
            and bool(config.env('OIDC_ISSUER_URL').strip())
            and bool(config.env('OIDC_CLIENT_ID').strip()))


def provider_name() -> str:
    return config.env('OIDC_PROVIDER_NAME', 'SSO').strip() or 'SSO'


def allow_local_login() -> bool:
    """Local login stays available unless OIDC is active AND local login is disabled."""
    if not is_enabled():
        return True
    return config.env_bool('OIDC_ALLOW_LOCAL_LOGIN', True)


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode('ascii')


def _b64url_decode(s: str) -> bytes:
    pad = '=' * ((4 - len(s) % 4) % 4)
    return base64.urlsafe_b64decode((s + pad).encode('ascii'))


def _validate_issuer_scheme(url: str):
    parsed = urlparse(url)
    if parsed.scheme == 'https':
        return
    if parsed.scheme == 'http' and (
        parsed.hostname in ('localhost', '127.0.0.1', '::1')
        or config.env_bool('OIDC_ALLOW_INSECURE_HTTP', False)
    ):
        return
    raise OIDCError('OIDC_ISSUER_URL must use https:// (or localhost for local testing).')


def get_discovery(force_refresh: bool = False) -> dict:
    """Fetch and cache the provider's `.well-known/openid-configuration`."""
    issuer = config.env('OIDC_ISSUER_URL').strip()
    if not issuer:
        raise OIDCError('OIDC_ISSUER_URL is not configured.')
    _validate_issuer_scheme(issuer)

    well_known = issuer.rstrip('/') + '/.well-known/openid-configuration'
    now = time.time()
    with _cache_lock:
        cached = _discovery_cache.get(well_known)
        if cached and not force_refresh and (now - cached[0]) < _CACHE_TTL:
            return cached[1]

    try:
        resp = requests.get(well_known, timeout=10, headers={'Accept': 'application/json'})
        resp.raise_for_status()
        doc = resp.json()
    except Exception as e:
        raise OIDCError(f'Failed to load OIDC discovery document: {e}') from e

    for req in ('issuer', 'authorization_endpoint', 'token_endpoint', 'jwks_uri'):
        if not doc.get(req):
            raise OIDCError(f"OIDC discovery document is missing required field '{req}'.")

    with _cache_lock:
        _discovery_cache[well_known] = (now, doc)
    return doc


def get_jwks(jwks_uri: str, force_refresh: bool = False) -> dict:
    now = time.time()
    with _cache_lock:
        cached = _jwks_cache.get(jwks_uri)
        if cached and not force_refresh and (now - cached[0]) < _CACHE_TTL:
            return cached[1]

    try:
        resp = requests.get(jwks_uri, timeout=10, headers={'Accept': 'application/json'})
        resp.raise_for_status()
        jwks = resp.json()
    except Exception as e:
        raise OIDCError(f'Failed to load OIDC JWKS keys: {e}') from e

    if not isinstance(jwks.get('keys'), list):
        raise OIDCError('OIDC JWKS response contains no keys list.')

    with _cache_lock:
        _jwks_cache[jwks_uri] = (now, jwks)
    return jwks


# ── Step 1: Build authorization redirect with PKCE (S256) ─────────────────────

def start_login(redirect_uri: str, next_url: str = '/') -> tuple[str, str]:
    """Create PKCE/state/nonce state and return `(authorization_url, browser_bind_cookie)`."""
    if not is_enabled():
        raise OIDCError('OIDC SSO is not enabled.')
    doc = get_discovery()
    client_id = config.env('OIDC_CLIENT_ID').strip()
    scopes = config.env_list('OIDC_SCOPES', 'openid profile email')
    if 'openid' not in scopes:
        scopes.insert(0, 'openid')

    state = secrets.token_urlsafe(32)
    browser_bind = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    code_verifier = secrets.token_urlsafe(64)
    code_challenge = _b64url_encode(hashlib.sha256(code_verifier.encode('ascii')).digest())

    auth.save_oidc_state(
        state=state,
        browser_bind=browser_bind,
        oidc_nonce=nonce,
        code_verifier=code_verifier,
        next_url=next_url,
    )

    params = {
        'response_type': 'code',
        'client_id': client_id,
        'redirect_uri': redirect_uri,
        'scope': ' '.join(scopes),
        'state': state,
        'nonce': nonce,
        'code_challenge': code_challenge,
        'code_challenge_method': 'S256',
    }
    sep = '&' if '?' in doc['authorization_endpoint'] else '?'
    return doc['authorization_endpoint'] + sep + urlencode(params), browser_bind


# ── Step 2: Callback verification & JWS signature checking ────────────────────

def _jwk_to_public_key(jwk: dict):
    kty = jwk.get('kty')
    if kty == 'RSA':
        n = int.from_bytes(_b64url_decode(jwk['n']), 'big')
        e = int.from_bytes(_b64url_decode(jwk['e']), 'big')
        return rsa.RSAPublicNumbers(e, n).public_key()
    if kty == 'EC':
        crv_map = {
            'P-256': ec.SECP256R1(),
            'P-384': ec.SECP384R1(),
            'P-521': ec.SECP521R1(),
        }
        curve = crv_map.get(jwk.get('crv'))
        if not curve:
            raise OIDCError(f"Unsupported EC curve '{jwk.get('crv')}' in JWK.")
        x = int.from_bytes(_b64url_decode(jwk['x']), 'big')
        y = int.from_bytes(_b64url_decode(jwk['y']), 'big')
        return ec.EllipticCurvePublicNumbers(x, y, curve).public_key()
    if kty == 'OKP' and jwk.get('crv') == 'Ed25519':
        return ed25519.Ed25519PublicKey.from_public_bytes(_b64url_decode(jwk['x']))
    raise OIDCError(f"Unsupported JWK key type '{kty}'.")


def _verify_jws_cryptography(signing_input: bytes, signature: bytes, alg: str, jwk: dict):
    pub = _jwk_to_public_key(jwk)
    hash_map = {
        '256': hashes.SHA256(),
        '384': hashes.SHA384(),
        '512': hashes.SHA512(),
    }
    try:
        if alg.startswith('RS'):
            if not isinstance(pub, rsa.RSAPublicKey):
                raise OIDCError('Algorithm/key mismatch for RSA signature.')
            pub.verify(signature, signing_input, padding.PKCS1v15(), hash_map[alg[2:]])
        elif alg.startswith('PS'):
            if not isinstance(pub, rsa.RSAPublicKey):
                raise OIDCError('Algorithm/key mismatch for RSA-PSS signature.')
            h = hash_map[alg[2:]]
            pub.verify(signature, signing_input,
                       padding.PSS(mgf=padding.MGF1(h), salt_length=h.digest_size), h)
        elif alg.startswith('ES'):
            if not isinstance(pub, ec.EllipticCurvePublicKey):
                raise OIDCError('Algorithm/key mismatch for ECDSA signature.')
            # JWS encodes ECDSA signatures as fixed-width R || S; cryptography expects ASN.1 DER
            coord_len = {'ES256': 32, 'ES384': 48, 'ES512': 66}[alg]
            if len(signature) != coord_len * 2:
                raise OIDCError('Invalid ECDSA JWS signature length.')
            r = int.from_bytes(signature[:coord_len], 'big')
            s = int.from_bytes(signature[coord_len:], 'big')
            der_sig = utils.encode_dss_signature(r, s)
            pub.verify(der_sig, signing_input, ec.ECDSA(hash_map[alg[2:]]))
        elif alg == 'EdDSA':
            if not isinstance(pub, ed25519.Ed25519PublicKey):
                raise OIDCError('Algorithm/key mismatch for EdDSA signature.')
            pub.verify(signature, signing_input)
        else:
            raise OIDCError(f"Unsupported JWS algorithm '{alg}'.")
    except InvalidSignature as e:
        raise OIDCError('ID token signature verification failed.') from e


def verify_id_token(id_token: str, jwks_uri: str, expected_issuer: str,
                    client_id: str, expected_nonce: str) -> dict:
    """Verify ID token JWS signature and OIDC Core 1.0 §3.1.3.7 claims."""
    parts = (id_token or '').split('.')
    if len(parts) != 3:
        raise OIDCError('Malformed ID token JWT.')
    try:
        header = json.loads(_b64url_decode(parts[0]).decode('utf-8'))
        claims = json.loads(_b64url_decode(parts[1]).decode('utf-8'))
        signature = _b64url_decode(parts[2])
    except Exception as e:
        raise OIDCError(f'Could not decode ID token segments: {e}') from e

    alg = header.get('alg')
    if alg not in _ALLOWED_ALGS:
        raise OIDCError(f"Disallowed ID token signing algorithm '{alg}'.")

    kid = header.get('kid')
    jwks = get_jwks(jwks_uri)

    def _select_keys(keyset: dict) -> list[dict]:
        candidates = [k for k in keyset.get('keys', [])
                      if k.get('use', 'sig') == 'sig']
        if kid:
            matched = [k for k in candidates if k.get('kid') == kid]
            return matched
        return candidates

    keys = _select_keys(jwks)
    if not keys and kid:
        # Provider may have rotated signing keys — refresh JWKS once
        jwks = get_jwks(jwks_uri, force_refresh=True)
        keys = _select_keys(jwks)
    if not keys:
        raise OIDCError('No matching signing key found in provider JWKS.')

    if _HAS_AUTHLIB:
        try:
            jwt = _AuthlibJWT(list(_ALLOWED_ALGS))
            verified_claims = jwt.decode(id_token, _AuthlibJWK.import_key_set(jwks))
            claims = dict(verified_claims)
        except Exception as e:
            raise OIDCError(f'ID token signature check failed: {e}') from e
    else:
        signing_input = f'{parts[0]}.{parts[1]}'.encode('ascii')
        verified = False
        last_err = None
        for k in keys:
            try:
                _verify_jws_cryptography(signing_input, signature, alg, k)
                verified = True
                break
            except OIDCError as err:
                last_err = err
        if not verified:
            raise last_err or OIDCError('ID token signature check failed.')

    # Standard OIDC claim checks
    now = time.time()
    if claims.get('iss') != expected_issuer:
        raise OIDCError(f"ID token issuer mismatch (got '{claims.get('iss')}').")

    aud = claims.get('aud')
    if isinstance(aud, str):
        aud_list = [aud]
    elif isinstance(aud, list):
        aud_list = aud
    else:
        aud_list = []
    if client_id not in aud_list:
        raise OIDCError('ID token audience does not match OIDC_CLIENT_ID.')
    if len(aud_list) > 1 and claims.get('azp') and claims.get('azp') != client_id:
        raise OIDCError('ID token authorized party (azp) does not match OIDC_CLIENT_ID.')

    try:
        exp = float(claims['exp'])
    except (KeyError, TypeError, ValueError) as e:
        raise OIDCError('ID token is missing a valid exp claim.') from e
    if now >= exp + _CLOCK_SKEW:
        raise OIDCError('ID token has expired.')

    if 'nbf' in claims:
        try:
            if now + _CLOCK_SKEW < float(claims['nbf']):
                raise OIDCError('ID token is not yet valid (nbf).')
        except (TypeError, ValueError) as e:
            raise OIDCError('Invalid nbf claim in ID token.') from e

    if 'iat' in claims:
        try:
            if float(claims['iat']) > now + 300:
                raise OIDCError('ID token issued-at time (iat) is in the future.')
        except (TypeError, ValueError) as e:
            raise OIDCError('Invalid iat claim in ID token.') from e

    token_nonce = str(claims.get('nonce') or '')
    if not expected_nonce or not hmac.compare_digest(token_nonce, expected_nonce):
        raise OIDCError('ID token nonce mismatch.')

    if not claims.get('sub') or not isinstance(claims.get('sub'), str):
        raise OIDCError('ID token is missing subject (sub) claim.')

    return claims


def _extract_groups(claims: dict) -> set[str]:
    claim_name = config.env('OIDC_GROUPS_CLAIM', 'groups').strip() or 'groups'
    raw = claims.get(claim_name)
    if isinstance(raw, list):
        return {str(x).strip() for x in raw if str(x).strip()}
    if isinstance(raw, str):
        return {x.strip() for x in raw.replace(',', ' ').split() if x.strip()}
    return set()


def complete_login(code: str, state: str, browser_bind: Optional[str],
                   redirect_uri: str) -> tuple[dict, str]:
    """Complete OIDC callback. Returns `(user_dict, next_url)`."""
    if not is_enabled():
        raise OIDCError('OIDC SSO is not enabled.')
    if not code or not state:
        raise OIDCError('Missing authorization code or state parameter.')

    saved = auth.consume_oidc_state(state, browser_bind)
    if not saved:
        raise OIDCError('Invalid or expired SSO login state. Please try signing in again.')

    doc = get_discovery()
    client_id = config.env('OIDC_CLIENT_ID').strip()
    client_secret = config.env('OIDC_CLIENT_SECRET').strip()

    token_data = {
        'grant_type': 'authorization_code',
        'code': code,
        'redirect_uri': redirect_uri,
        'client_id': client_id,
        'code_verifier': saved['code_verifier'],
    }
    headers = {'Accept': 'application/json'}
    req_auth = None
    if client_secret:
        # Support standard client_secret_basic; also include client_secret in body
        # ONLY when basic auth is not accepted? Standard OIDC defaults to
        # client_secret_basic, unless token_endpoint_auth_methods_supported requires post.
        supported = doc.get('token_endpoint_auth_methods_supported') or ['client_secret_basic']
        if 'client_secret_basic' in supported:
            req_auth = (client_id, client_secret)
        else:
            token_data['client_secret'] = client_secret

    try:
        resp = requests.post(doc['token_endpoint'], data=token_data,
                             headers=headers, auth=req_auth, timeout=10)
        resp.raise_for_status()
        tokens = resp.json()
    except Exception as e:
        raise OIDCError(f'Token exchange with SSO provider failed: {e}') from e

    id_token = tokens.get('id_token')
    if not id_token:
        raise OIDCError('SSO provider did not return an id_token.')

    claims = verify_id_token(
        id_token=id_token,
        jwks_uri=doc['jwks_uri'],
        expected_issuer=doc['issuer'],
        client_id=client_id,
        expected_nonce=saved['oidc_nonce'],
    )

    # Enrich with UserInfo endpoint if available (Authentik/Authelia/Keycloak often
    # place profile, email, and groups on /userinfo rather than in id_token).
    access_token = tokens.get('access_token')
    userinfo_ep = doc.get('userinfo_endpoint')
    if access_token and userinfo_ep:
        try:
            u_resp = requests.get(
                userinfo_ep,
                headers={'Authorization': f'Bearer {access_token}',
                         'Accept': 'application/json'},
                timeout=10,
            )
            if u_resp.ok:
                u_info = u_resp.json()
                if u_info.get('sub') and u_info['sub'] != claims['sub']:
                    raise OIDCError('UserInfo sub claim did not match ID token sub.')
                for k, v in u_info.items():
                    claims.setdefault(k, v)
        except OIDCError:
            raise
        except Exception as e:
            print(f'oidc: userinfo fetch warning (continuing with ID token claims): {e}',
                  flush=True)

    admin_group = config.env('OIDC_ADMIN_GROUP').strip()
    if admin_group:
        groups = _extract_groups(claims)
        is_admin = admin_group in groups
        if not is_admin and not config.env_bool('OIDC_ALLOW_VIEWERS', False):
            raise OIDCError(
                f"Your SSO account is not a member of the required '{admin_group}' group."
            )
    else:
        is_admin = True

    pref_user = str(claims.get('preferred_username') or claims.get('nickname') or '')
    display_name = str(claims.get('name') or pref_user or claims.get('email') or '')
    email = str(claims.get('email') or '')

    try:
        user = auth.upsert_oidc_user(
            sub=claims['sub'],
            preferred_username=pref_user,
            display_name=display_name,
            email=email,
            is_admin=is_admin,
        )
    except PermissionError as e:
        raise OIDCError(str(e)) from e

    return user, (saved.get('next_url') or '/')
