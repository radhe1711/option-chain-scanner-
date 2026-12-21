"""Headless DhanHQ access-token management.

Dhan access tokens are valid for 24 HOURS. The 30-day tokens that older guides
describe were withdrawn to comply with exchange and SEBI rules, so a daily
refresh cannot be avoided -- but it can be made hands-off. Dhan exposes a
direct TOTP endpoint:

    POST https://auth.dhan.co/app/generateAccessToken?dhanClientId=&pin=&totp=

Given the TOTP shared secret, the code is generated locally, so no browser and
no typing is involved. The token is cached on disk and reused until it is close
to expiry, which means a scheduled scan refreshes at most once a day by itself.

SECURITY, stated plainly: the client id, the PIN and the TOTP secret together
are full account access, and putting them on one machine collapses two factors
into one. Keep them in a 0600 file on a machine only you reach, whitelist that
machine's static IP in the Dhan API settings, and never put them in a repo.
"""
import json
import os
import pathlib
import time

import requests

AUTH_BASE = "https://auth.dhan.co"
CACHE = pathlib.Path(os.environ.get("DHAN_TOKEN_CACHE", "~/.dhan/token.json")).expanduser()
REFRESH_MARGIN_S = 30 * 60      # refresh when under half an hour remains


def _read_cache():
    try:
        d = json.loads(CACHE.read_text())
        if d.get("access_token") and d.get("expires_at", 0) - time.time() > REFRESH_MARGIN_S:
            return d["access_token"]
    except (OSError, ValueError, KeyError):
        pass
    return None


def _write_cache(token, expires_at):
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(json.dumps({"access_token": token, "expires_at": expires_at}))
    CACHE.chmod(0o600)


def _generate(client_id, pin, totp_secret):
    try:
        import pyotp
    except ImportError:
        raise RuntimeError("pip install pyotp  (needed to generate the TOTP code locally)")
    code = pyotp.TOTP(totp_secret).now()
    r = requests.post(f"{AUTH_BASE}/app/generateAccessToken",
                      params={"dhanClientId": client_id, "pin": pin, "totp": code},
                      headers={"Accept": "application/json"}, timeout=20)
    if r.status_code != 200:
        raise RuntimeError(f"token generation failed ({r.status_code}): {r.text[:300]}")
    body = r.json()
    token = body.get("accessToken") or body.get("access_token")
    if not token:
        raise RuntimeError(f"no access token in response: {body}")
    # Trust the server's expiry when it sends one, otherwise assume 24h less a margin.
    expires_at = body.get("expiryTime")
    if isinstance(expires_at, (int, float)) and expires_at > 1e9:
        expires_at = float(expires_at if expires_at < 1e12 else expires_at / 1000.0)
    else:
        expires_at = time.time() + 23 * 3600
    return token, expires_at


def access_token():
    """A valid token, from cache, from a TOTP refresh, or from the environment."""
    manual = os.environ.get("DHAN_ACCESS_TOKEN")
    if manual:
        return manual                      # pasted token wins, for a quick one-off run
    cached = _read_cache()
    if cached:
        return cached
    client_id = os.environ.get("DHAN_CLIENT_ID")
    pin, secret = os.environ.get("DHAN_PIN"), os.environ.get("DHAN_TOTP_SECRET")
    if not (client_id and pin and secret):
        raise RuntimeError(
            "No usable Dhan token. Either export DHAN_ACCESS_TOKEN for a one-off run, or set\n"
            "DHAN_CLIENT_ID, DHAN_PIN and DHAN_TOTP_SECRET for hands-off daily refresh.\n"
            "See README.md > Credentials.")
    token, exp = _generate(client_id, pin, secret)
    _write_cache(token, exp)
    return token
