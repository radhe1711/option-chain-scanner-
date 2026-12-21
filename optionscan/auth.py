"""Headless DhanHQ access-token management.

Dhan access tokens are valid for 24 HOURS. The 30-day tokens that older guides
describe were withdrawn to comply with exchange and SEBI rules, so a daily
refresh cannot be avoided -- but it can be made hands-off. Dhan exposes a
direct TOTP endpoint:

    POST https://auth.dhan.co/app/generateAccessToken?dhanClientId=&pin=&totp=

Given the TOTP shared secret, the code is generated locally, so no browser and
no typing is involved.

NOTHING IS WRITTEN TO DISK. The token lives in this process and dies with it.
It was cached in ~/.dhan/token.json, which was wrong twice over: a 24-hour
token in a file is mostly a DEAD token handed to the next run -- the 401 the
chain endpoint returns -- and it leaves account access lying on the disk for a
day. Re-pasting a token, or re-deriving one from the TOTP secret, costs a
second; serving a stale one costs a confusing failure.

SECURITY, stated plainly: the client id, the PIN and the TOTP secret together
are full account access, and holding all three on one machine collapses two
factors into one. Prefer pasting the daily access token, which expires by
itself. Whitelist the machine's static IP in the Dhan API settings, and never
put any of it in a repo.
"""
import os
import time

import requests

AUTH_BASE = "https://auth.dhan.co"
REFRESH_MARGIN_S = 30 * 60      # refresh when under half an hour remains

# The whole credential store: this dict and os.environ, both of which are this
# process's memory. Closing the program forgets everything.
_LIVE = {"token": None, "expires_at": 0.0}


def remember(token, expires_at=None):
    _LIVE["token"] = token or None
    _LIVE["expires_at"] = float(expires_at or (time.time() + 23 * 3600))


def forget():
    """Drop the held token. The next call derives or asks for a new one."""
    _LIVE["token"], _LIVE["expires_at"] = None, 0.0


def invalidate():
    """Dhan refused the token: drop it AND the pasted one, so a retry can recover.

    Keeping a token Dhan has rejected turns one 401 into every later call
    failing the same way, and hides the working TOTP path behind it.
    """
    forget()
    os.environ.pop("DHAN_ACCESS_TOKEN", None)


def held():
    """(have a token, seconds left on it). Never the token itself."""
    if os.environ.get("DHAN_ACCESS_TOKEN"):
        return True, None                  # pasted: Dhan knows the expiry, we do not
    if not _LIVE["token"]:
        return False, 0.0
    return True, max(0.0, _LIVE["expires_at"] - time.time())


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
    """A valid token: the pasted one, the one held in memory, or a fresh TOTP one."""
    manual = os.environ.get("DHAN_ACCESS_TOKEN")
    if manual:
        return manual                      # pasted token wins, for the day it lasts
    if _LIVE["token"] and _LIVE["expires_at"] - time.time() > REFRESH_MARGIN_S:
        return _LIVE["token"]
    client_id = os.environ.get("DHAN_CLIENT_ID")
    pin, secret = os.environ.get("DHAN_PIN"), os.environ.get("DHAN_TOTP_SECRET")
    if not (client_id and pin and secret):
        raise RuntimeError(
            "No usable Dhan token. Paste today's access token in the credentials "
            "panel, or give your client id, PIN and TOTP secret there and it will "
            "derive one itself. Nothing is written to disk either way.")
    token, exp = _generate(client_id, pin, secret)
    remember(token, exp)
    return token
