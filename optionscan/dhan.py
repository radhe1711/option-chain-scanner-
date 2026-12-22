"""DhanHQ v2 option chain client.

Dhan allows one request every 3 seconds for the SAME asset and expiry; different
ones can go together. Asking again sooner is refused, and too often gets the client
id blocked, so within those 3 seconds the last answer is used again.
"""
import os
import time

import requests

from . import auth
from .auth import access_token

BASE = "https://api.dhan.co/v2"
_MIN_GAP = 3.2
_REFUSED = 8.0                  # how long Dhan keeps refusing, once it starts
_recent = {}                    # request -> (when, answer)


def _post(path, token, client_id, payload, timeout=15):
    key = path, token, client_id, repr(payload)
    when, answer = _recent.get(key, (0.0, None))
    if time.time() - when < _MIN_GAP:
        return answer
    # Dhan refuses about every 11th different asset, however slowly they are asked
    # for, and goes on refusing it for 4 to 7 seconds. So one more try, after that.
    for attempt in range(2):
        try:
            r = requests.post(f"{BASE}{path}", json=payload, timeout=timeout, headers={
                "access-token": token, "client-id": client_id,
                "Accept": "application/json", "Content-Type": "application/json"})
        except requests.RequestException as e:
            raise RuntimeError("Could not reach Dhan. Check the internet connection and try "
                               f"again ({type(e).__name__})") from e
        if r.status_code != 429 or attempt:
            break
        time.sleep(_REFUSED)
    if r.status_code == 429:
        raise RuntimeError("Dhan is refusing requests because they came too fast. Wait a few "
                           "seconds and scan again")
    if r.status_code in (401, 403):
        # Several causes share this status, so Dhan's own reply is always shown.
        # A missing Data API subscription is not the token's fault: keep it.
        why = r.text.strip()[:300]
        if "subscribed" in why.lower():
            raise RuntimeError("Your Dhan account has no active Data API subscription, "
                               f"which the option chain needs. Dhan said: {why}")
        auth.invalidate(token)
        raise RuntimeError(
            f"Dhan rejected the login (HTTP {r.status_code}). Access tokens last 24 "
            "hours, so the usual cause is an old one: open Credentials and paste "
            f"today's token, and check the client id. Dhan said: {why}")
    if r.status_code >= 400:
        raise RuntimeError(f"Dhan could not answer (HTTP {r.status_code}). "
                           f"Dhan said: {r.text.strip()[:300]}")
    body = r.json()
    if body.get("status") in ("failure", "failed"):
        raise RuntimeError(f"Dhan error: {body.get('remarks') or body}")
    _recent[key] = time.time(), body["data"]
    return body["data"]


def credentials():
    cid = os.environ.get("DHAN_CLIENT_ID")
    if not cid:
        raise RuntimeError(
            "No Dhan credentials yet. Open Credentials and enter your client id "
            "and today's access token, or tick 'Dry run, no broker' to try the "
            "scanner without an account.")
    return access_token(), cid


def expiry_list(scrip, segment):
    token, cid = credentials()
    return _post("/optionchain/expirylist", token, cid,
                 {"UnderlyingScrip": int(scrip), "UnderlyingSeg": segment})


def option_chain(scrip, segment, expiry):
    token, cid = credentials()
    d = _post("/optionchain", token, cid,
              {"UnderlyingScrip": int(scrip), "UnderlyingSeg": segment, "Expiry": expiry})
    return d["oc"], float(d["last_price"])


def last_prices(segment, *scrips):
    """The latest traded price of each instrument, in one request."""
    token, cid = credentials()
    d = _post("/marketfeed/ltp", token, cid, {segment: [int(s) for s in scrips]})
    return [float(d[segment][str(s)]["last_price"]) for s in scrips]
