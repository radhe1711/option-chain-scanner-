"""The chance of reaching a level by expiry, and the level the evidence points to.

WHAT CARRIES THE NUMBER, measured on 2009-2026 daily data for 5 indices and 50
stocks, 21 sessions ahead, weights fitted only on the past (README section 1b):

  * The option chain: how far the level is, how long is left, how volatile the
    asset is, and the skew. This is nearly all of it.
  * The upward drift of Indian equities over their own forward. Real: it improves
    unseen years by 2.3% on indices and 1% on stocks.
  * Everything else -- 20-day move, interest rates, VIX, US stocks, crude, rupee.
    No single one predicts a month ahead reliably, and thirteen of them at their
    best-fit weights made unseen years 5.9% WORSE. Shrunk hard they are harmless,
    so that is the size they are given.

News, FII/DII positions and option walls could not be tested on history, so each
gets no more weight than the strongest tested parameter earned. All of it is in
config.yaml under `outlook:`; with that block missing the answer is the chain's.
"""
import csv
import datetime as dt
import re
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, wait
from email.utils import parsedate_to_datetime

import numpy as np
import requests
from scipy.special import ndtr

YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/"
NEWS = "https://news.google.com/rss/search"
POSITIONS = "https://nsearchives.nseindia.com/content/nsccl/fao_participant_oi_{:%d%m%Y}.csv"
MACRO_NEWS = "RBI OR repo rate OR Fed OR inflation OR crude OR rupee OR FII india market"

# key: (ticker, label, look-back in sessions)
MACRO = {"rates": ("^TNX", "US 10-year interest rate", 20),
         "vix": ("^INDIAVIX", "India VIX", 5),
         "us_stocks": ("^GSPC", "US stocks (S&P 500)", 20),
         "crude": ("BZ=F", "Crude oil", 20),
         "rupee": ("INR=X", "Dollar against rupee", 20)}

POOL = ThreadPoolExecutor(12)
_CACHE = {}


def _get(url, **params):
    r = requests.get(url, params=params, headers={"User-Agent": "optionscan/1.0"}, timeout=8)
    r.raise_for_status()
    return r


def _cached(fn, *args):
    """fn(*args), at most once an hour. A dead source costs its own parameter,
    never the scan: it comes back as None and is tried again in five minutes."""
    hit = _CACHE.get((fn, args))
    if hit and time.time() - hit[0] < (300 if hit[1] is None else 3600):
        return hit[1]
    try:
        val = fn(*args)
    except Exception:
        val = None
    _CACHE[fn, args] = (time.time(), val)
    return val


# --- sources -----------------------------------------------------------------

def prices(ticker):
    """Five years of daily (close, high, low), oldest first."""
    q = _get(YAHOO + requests.utils.quote(ticker), range="5y", interval="1d"
             ).json()["chart"]["result"][0]["indicators"]["quote"][0]
    a = np.array([q["close"], q["high"], q["low"]], float)
    a = a[:, np.isfinite(a).all(0) & (a > 0).all(0)]
    return a if a.shape[1] > 100 else None


def positions():
    """FII and DII net index-futures contracts, latest and a week earlier.

    NSE publishes this file every evening. Its cash-market FII/DII figure is not
    used: that is only served to a browser session on their site.
    """
    def nearest(day):
        for back in range(5):                       # weekends and holidays
            d = day - dt.timedelta(days=back)
            try:
                rows = csv.reader(_get(POSITIONS.format(d)).text.splitlines()[1:])
            except requests.HTTPError:
                continue
            t = {r[0].strip(): r for r in rows if len(r) > 2}
            return d, {k: int(t[k][1]) - int(t[k][2]) for k in ("FII", "DII")}, int(t["TOTAL"][1])
        raise LookupError("no participant file this week")
    d1, now, total = nearest(dt.date.today())
    d0, then, _ = nearest(d1 - dt.timedelta(days=7))
    return {"as_of": d1.isoformat(), "since": d0.isoformat(), "total": total, "net": now,
            "change": {k: now[k] - then[k] for k in now}}


_UP = re.compile(r"\b(gains?|rise[sn]?|rising|rose|rall(?:y|ies|ied)|surges?|jumps?|soars?|climbs?|"
                 r"up|higher|green|positive|inflows?|buying|rate cuts?|cuts? (?:repo |interest |key )*rates?|"
                 r"upgrades?|outperform\w*|cheers?|rebounds?|recover\w*|optimis\w*|upside|beats?|"
                 r"strong\w*|(?:record|new) highs?|trade deal|bullish|boosts?|tailwinds?|claws? back|"
                 r"no more (?:\w+ )*hikes?|end to (?:\S+ )*hik\w+)\b", re.I)
_DOWN = re.compile(r"\b(falls?|fell|falling|slips?|slides?|slumps?|tanks?|tumbles?|crash\w*|plunges?|"
                   r"drops?|declines?|loss(?:es)?|lower|down|red|negative|sell-?offs?|outflows?|selling|"
                   r"(?:rate|repo) hikes?|hike[sd]?|rising (?:\w+ )*rates|hawkish|war|tariffs?|downgrades?|pressure|weak\w*|"
                   r"fears?|recession|headwinds?|hurt|crisis|drags?|eases?|cools?|bearish|worsens?)\b", re.I)
# "Crude rises" is bad news for Indian stocks and "inflation eases" is good news,
# so when the headline is about one of these and not about stocks, it is flipped.
_INVERSE = re.compile(r"\b(crude|oil|brent|inflation|cpi|yields?|vix|dollar)\b", re.I)
_STOCKS = re.compile(r"\b(nifty|sensex|stocks?|shares?|markets?|equit\w+|rupee|rates?|hikes?)\b", re.I)


def headline_score(title):
    """+1 good for Indian stocks, -1 bad, 0 unclear.

    shortcut: counts words, so it misses irony and context; swap in a language
    model if this parameter ever earns a real weight.
    """
    # "Nikkei rises after Wall Street rally; Sensex, Nifty fall" is about the last part.
    title = next((c for c in re.split(r"[;:|\u2013]", title)
                  if re.search(r"nifty|sensex", c, re.I)), title)
    net = len(_UP.findall(title)) - len(_DOWN.findall(title))
    if _INVERSE.search(title) and not _STOCKS.search(title):
        net = -net
    return (net > 0) - (net < 0)


def news(query):
    """Headlines of the last 14 days, newest first, each scored."""
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=14)
    out = {}
    for it in ET.fromstring(_get(NEWS, q=f"{query} when:14d", hl="en-IN", gl="IN",
                                 ceid="IN:en").content).iter("item"):
        title, when = it.findtext("title") or "", parsedate_to_datetime(it.findtext("pubDate"))
        if when >= since:
            out.setdefault(title.rpartition(" - ")[0] or title, {
                "title": title, "date": when.date().isoformat(),
                "link": it.findtext("link") or "", "score": headline_score(title)})
    return sorted(out.values(), key=lambda h: h["date"], reverse=True)


def context(inst):
    """Everything about `inst` that is not in its option chain. Never raises."""
    name = inst["name"]
    own = inst.get("yahoo") or f"{name}.NS"
    jobs = {"own": (prices, own), "positions": (positions,),
            "news": (news, inst.get("news") or f"{name} share"),
            "macro_news": (news, MACRO_NEWS)}
    jobs.update({k: (prices, v[0]) for k, v in MACRO.items()})
    fs = {k: POOL.submit(_cached, *job) for k, job in jobs.items()}
    wait(fs.values(), timeout=12)                   # a slow source is picked up next scan
    return {k: f.result() if f.done() else None for k, f in fs.items()}


# --- the estimate ------------------------------------------------------------

def touch_ratio(m, mu, s):
    """P(touch a level) / P(finish beyond it), for Brownian motion with drift.

    m is the log distance to the level, mu the drift TOWARDS it, s the sd, all to
    expiry. With mu = 0 this is the reflection principle's factor of 2.
    """
    end = ndtr((mu - m) / s)
    return float((end + np.exp(2 * mu * m / s**2) * ndtr(-(m + mu) / s)) / end) if end > 0 else 2.0


def chances(dens, spot, sigma, level, shift):
    """(finish at or beyond `level`, touch it at any time before expiry).

    The finish comes off the chain's own distribution, skew included, moved by
    `shift` in log terms. The touch scales it by the closed-form ratio.
    """
    up = level >= spot
    moved = level * np.exp(-shift)
    finish = dens.prob(dens.s >= moved if up else dens.s <= moved)
    mu = np.log(dens.forward / spot) + shift - sigma**2 / 2
    sign = 1 if up else -1
    ratio = touch_ratio(sign * np.log(level / spot), sign * mu, sigma)
    return finish, float(min(1.0, finish * ratio))


def _walls(df, spot, sigma):
    """(support, resistance): the heaviest put strike below and call strike above."""
    near = df[(np.log(df.strike / spot).abs() <= 2 * sigma)]
    lo, hi = near[near.strike < spot], near[near.strike > spot]
    if not (lo.pe_oi.max() > 0 and hi.ce_oi.max() > 0):
        return None, None
    return (tuple(map(float, lo.loc[lo.pe_oi.idxmax(), ["strike", "pe_oi"]])),
            tuple(map(float, hi.loc[hi.ce_oi.idxmax(), ["strike", "ce_oi"]])))


def _parameters(ctx, walls, spot, sigma):
    """[(key, label, what it reads now, score)], score None when unavailable."""
    clip = lambda x, n=2.5: float(np.clip(x, -n, n))
    own, rows = ctx.get("own"), []
    if own is None:
        rows.append(("move_20d", "Last 20 sessions", "unavailable", None))
    else:
        r = np.diff(np.log(own[0]))
        m = r[-20:].sum()
        rows.append(("move_20d", "Last 20 sessions", f"{np.expm1(m):+.1%}",
                     clip(m / (r[-60:].std() * np.sqrt(20)))))

    heads = (ctx.get("news") or []) + (ctx.get("macro_news") or [])
    good, bad = (sum(h["score"] == s for h in heads) for s in (1, -1))
    rows.append(("news", "News, last 14 days",
                 f"{good} positive, {bad} negative of {len(heads)} headlines" if heads
                 else "unavailable", (good - bad) / (good + bad + 10) if heads else None))

    p = ctx.get("positions")
    if p:
        said = ", ".join(f"{k} {'bought' if v >= 0 else 'sold'} {abs(v):,}" for k, v in p["change"].items())
        rows.append(("fii_dii", "FII and DII money, last 7 days",
                     f"{said} index futures (to {p['as_of']})",
                     clip(sum(p["change"].values()) / (0.10 * p["total"]), 1)))
    else:
        rows.append(("fii_dii", "FII and DII money, last 7 days", "unavailable", None))

    (sup, res) = walls
    rows.append(("walls", "Option support and resistance",
                 f"support {sup[0]:,.0f}, resistance {res[0]:,.0f}" if sup else "unavailable",
                 clip(((sup[0] + res[0]) / 2 - spot) / (spot * sigma), 1) if sup else None))

    for key, (_, label, n) in MACRO.items():
        a = ctx.get(key)
        if a is None:
            rows.append((key, label, "unavailable", None))
            continue
        x = a[0] if key == "rates" else np.log(a[0])
        d = (x[n:] - x[:-n])[-750:]
        rows.append((key, label, f"{a[0][-1]:.2f}%, {d[-1]:+.2f} in {n} sessions" if key == "rates"
                     else f"{np.expm1(d[-1]):+.1%} in {n} sessions",
                     clip((d[-1] - d.mean()) / d.std())))
    return rows


def estimate(dens, df, spot, T, sigma, cfg, level=None, ctx=None, kind="index"):
    """The scanner's own target for expiry, the chance of `level`, and why."""
    o, ctx = cfg.get("outlook") or {}, ctx or {}
    weights = o.get("weights") or {}
    # Weights are in sd per unit of score at one month, and a steady push matters
    # less against the noise the shorter the horizon is.
    size = min(1.0, np.sqrt(T * 365 / 30)) * (o.get("stock_scale", 0.4) if kind == "stock" else 1.0)
    points = lambda log: float(spot * np.expm1(log))
    drift = float(o.get("drift_per_year", 0.0)) * T
    walls = _walls(df, spot, sigma)
    middle = float(dens.quantile(0.5))
    why = [{"key": "chain", "label": "Option chain: futures price and skew",
            "points": middle - spot, "reading": f"middle of its own odds is {middle:,.0f}",
            "tested": True},
           {"key": "drift", "label": "Long-run upward drift", "points": points(drift),
            "reading": f"{o.get('drift_per_year', 0.0):.0%} a year above the futures price",
            "tested": True}]
    shift = drift
    for key, label, reading, score in _parameters(ctx, walls, spot, sigma):
        push = float(weights.get(key, 0.0)) * (score or 0.0) * size * sigma
        shift += push
        why.append({"key": key, "label": label, "reading": reading,
                    "points": None if score is None else points(push),
                    "tested": key not in ("news", "fii_dii", "walls")})

    marks = [("Heaviest put strike (support)", walls[0]), ("Heaviest call strike (resistance)", walls[1])]
    levels = [{"label": n, "at": w[0]} for n, w in marks if w]
    own = ctx.get("own")
    # Some indices borrow a sister index for their trend; its price levels are not theirs.
    if own is not None and abs(own[0][-1] / spot - 1) < 0.05:
        for n, days in (("20-day", 20), ("52-week", 250)):
            levels += [{"label": f"{n} high", "at": float(own[1][-days:].max())},
                       {"label": f"{n} low", "at": float(own[2][-days:].min())}]
    for lv in levels:
        lv["on_the_way"] = level is not None and min(spot, level) < lv["at"] <= max(spot, level)

    heads = (ctx.get("news") or []) + (ctx.get("macro_news") or [])
    at = lambda q: float(dens.quantile(q) * np.exp(shift))
    out = {"target": at(0.5), "low": at(0.1), "high": at(0.9), "why": why,
           "levels": sorted(levels, key=lambda x: x["at"]),
           "headlines": sorted((h for h in heads if h["score"]),
                               key=lambda h: h["date"], reverse=True)[:8]}
    if level is not None:
        finish, touch = chances(dens, spot, sigma, level, shift)
        out.update(level=float(level), finish=finish, touch=touch,
                   chain_finish=chances(dens, spot, sigma, level, 0.0)[0])
    return out
