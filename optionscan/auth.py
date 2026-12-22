"""Headless DhanHQ access-token management.

Dhan access tokens are valid for 24 HOURS. The 30-day tokens that older guides
describe were withdrawn to comply with exchange and SEBI rules, so a daily
refresh cannot be avoided -- but it can be made hands-off. A pasted token is
renewed while it still works (GET https://api.dhan.co/v2/RenewToken), and Dhan
exposes a direct TOTP endpoint for a new one at any time:

    POST https://auth.dhan.co/app/generateAccessToken?dhanClientId=&pin=&totp=

Given the TOTP shared secret, the code is generated locally, so no browser and
no typing is involved.

NO CREDENTIAL IS WRITTEN TO DISK. The token lives in this process and dies with it.
A pasted token used to be saved to ~/.optionscan/.env, where it had no expiry
recorded and still took priority over everything else, so it kept being sent
after Dhan had expired it.

SECURITY, stated plainly: the client id, the PIN and the TOTP secret together
are full account access, and holding all three on one machine collapses two
factors into one. Prefer pasting the daily access token, which expires by
itself. Whitelist the machine's static IP in the Dhan API settings, and never
put any of it in a repo.
"""
import base64
import json
import os
import re
import threading
import time

import requests

AUTH_BASE = "https://auth.dhan.co"
API_BASE = "https://api.dhan.co/v2"
REFRESH_MARGIN_S = 30 * 60      # refresh when under half an hour remains
RETRY_S = 150                   # Dhan gives out one token per two minutes

# The whole credential store: this dict and os.environ, both of which are this
# process's memory. Closing the program forgets everything.
_LIVE = {"token": None, "expires_at": 0.0, "next_try": 0.0, "refusals": 0, "why": ""}
_LOCK = threading.Lock()        # two requests at once must not both log in


def remember(token, expires_at=None):
    _LIVE["token"] = token or None
    _LIVE["expires_at"] = float(expires_at or (time.time() + 23 * 3600))


def forget():
    """Start over: no token, and logging in is allowed again."""
    _LIVE.update(token=None, expires_at=0.0, next_try=0.0, refusals=0, why="")


def invalidate(token):
    """Dhan refused this token: drop it, held or pasted, so a retry can recover.

    Keeping a token Dhan has rejected turns one 401 into every later call
    failing the same way, and hides the working TOTP path behind it. One that was
    replaced while the refused request was under way is left alone.
    """
    with _LOCK:
        if _LIVE["token"] == token:
            _LIVE.update(token=None, expires_at=0.0)
        if os.environ.get("DHAN_ACCESS_TOKEN") == token:
            del os.environ["DHAN_ACCESS_TOKEN"]


def _expiry(token):
    """When this token dies, which Dhan writes inside it. None if it does not say."""
    try:
        body = token.split(".")[1]
        return float(json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))["exp"])
    except (IndexError, KeyError, TypeError, ValueError):
        return None


def held():
    """(have a token, seconds left on it). Never the token itself."""
    if os.environ.get("DHAN_ACCESS_TOKEN"):
        dies = _expiry(os.environ["DHAN_ACCESS_TOKEN"])
        return True, None if dies is None else max(0.0, dies - time.time())
    if not _LIVE["token"]:
        return False, 0.0
    return True, max(0.0, _LIVE["expires_at"] - time.time())


def _generate(client_id, pin, totp_secret):
    try:
        import pyotp
    except ImportError:
        raise RuntimeError("pip install pyotp  (needed to generate the TOTP code locally)")
    code = pyotp.TOTP(totp_secret).now()
    try:
        r = requests.post(f"{AUTH_BASE}/app/generateAccessToken",
                          params={"dhanClientId": client_id, "pin": pin, "totp": code},
                          headers={"Accept": "application/json"}, timeout=20)
    except requests.RequestException as e:         # its own text carries the PIN
        raise ConnectionError(f"could not reach Dhan ({type(e).__name__})") from None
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


def _renew(client_id, token):
    """Swap a token Dhan still accepts for one with a new 24 hours. The old one dies."""
    try:
        r = requests.get(f"{API_BASE}/RenewToken", timeout=20,
                         headers={"access-token": token, "dhanClientId": client_id})
    except requests.RequestException as e:
        raise ConnectionError(f"could not reach Dhan ({type(e).__name__})") from None
    # Found by its shape: Dhan's documents disagree on the name of the field.
    new = re.search(r"eyJ[\w-]+\.[\w-]+\.[\w-]+", r.text)
    if r.status_code != 200 or not new or not _expiry(new[0]):
        raise RuntimeError(f"Dhan would not renew the token (HTTP {r.status_code})")
    return new[0], _expiry(new[0])


def access_token():
    """The token in hand, exchanged for a new one before its 24 hours are up.

    With a PIN and TOTP secret the new one comes from a fresh login, which works
    even after the old one has died. With only a pasted token it is renewed, which
    Dhan allows only while the old one is alive, so the program has to be running.

    The page asks every few seconds, so a refused login must not be repeated at that
    pace: wrong PINs lock the account. One try per RETRY_S, and after two refusals
    none until the credentials are entered again.
    """
    with _LOCK:
        token, left = os.environ.get("DHAN_ACCESS_TOKEN") or _LIVE["token"], held()[1]
        if token and (left is None or left > REFRESH_MARGIN_S):
            return token
        client_id = os.environ.get("DHAN_CLIENT_ID")
        pin, secret = os.environ.get("DHAN_PIN"), os.environ.get("DHAN_TOTP_SECRET")
        login = client_id and pin and secret
        if (login or token) and _LIVE["refusals"] < 2 and time.time() >= _LIVE["next_try"]:
            _LIVE["next_try"] = time.time() + RETRY_S
            try:
                new, expires_at = (_generate(client_id, pin, secret) if login
                                   else _renew(client_id, token))
            except ConnectionError as e:
                _LIVE["why"] = str(e)
            except (RuntimeError, ValueError) as e:
                _LIVE["why"], _LIVE["refusals"] = str(e), _LIVE["refusals"] + 1
            else:
                _LIVE["refusals"] = 0
                if login:
                    os.environ.pop("DHAN_ACCESS_TOKEN", None)
                    remember(new, expires_at)
                else:
                    os.environ["DHAN_ACCESS_TOKEN"] = new
                return new
        if token:
            return token                   # it may have minutes left; Dhan decides
        if login:
            raise RuntimeError(f"No new Dhan token: {_LIVE['why']}. " + (
                "Open Credentials and enter your PIN and TOTP secret again."
                if _LIVE["refusals"] > 1 else "It will be asked for again in two minutes."))
        raise RuntimeError(
            "No usable Dhan token. Paste today's access token in the credentials "
            "panel, or give your client id, PIN and TOTP secret there and it will "
            "derive one itself. Neither is written to disk.")
