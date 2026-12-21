"""DhanHQ v2 option chain client.

The chain endpoint is capped at one unique request every 3 seconds, so the
throttle is not optional; exceeding it gets the client id blocked.
"""
import os
import time

import requests

from . import auth
from .auth import access_token

BASE = "https://api.dhan.co/v2"
_MIN_GAP = 3.05
_last = [0.0]


def _post(path, token, client_id, payload, timeout=15):
    wait = _MIN_GAP - (time.time() - _last[0])
    if wait > 0:
        time.sleep(wait)
    r = requests.post(f"{BASE}{path}", json=payload, timeout=timeout, headers={
        "access-token": token, "client-id": client_id,
        "Accept": "application/json", "Content-Type": "application/json"})
    _last[0] = time.time()
    if r.status_code == 429:
        raise RuntimeError("Dhan rate limit hit: option chain allows 1 request per 3 seconds")
    if r.status_code in (401, 403):
        # Several causes share this status, so Dhan's own reply is always shown.
        # A missing Data API subscription is not the token's fault: keep it.
        why = r.text.strip()[:300]
        if "subscribed" in why.lower():
            raise RuntimeError("Your Dhan account has no active Data API subscription, "
                               f"which the option chain needs. Dhan said: {why}")
        auth.invalidate()
        raise RuntimeError(
            f"Dhan rejected the login (HTTP {r.status_code}). Access tokens last 24 "
            "hours, so the usual cause is an old one: open Credentials and paste "
            f"today's token, and check the client id. Dhan said: {why}")
    r.raise_for_status()
    body = r.json()
    if body.get("status") == "failure":
        raise RuntimeError(f"Dhan error: {body.get('remarks') or body}")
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
