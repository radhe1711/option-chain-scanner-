"""Which instrument to scan, resolved from Dhan's own instrument master.

Nothing about an instrument is hardcoded here. The security id, the lot size
and the strike step all come from the master file Dhan publishes, because all
three change: NIFTY's lot has been 25, then 75, and is 65 in the current file.
A wrong lot size does not break the scan, it silently scales every rupee
figure -- expected value, margin, max loss, charges -- by the ratio of the
error, which is the worst kind of bug this program can have.

The master is ~29 MB of mostly option rows. Parsing it on every run would cost
seconds, so it is reduced once to the few hundred underlyings that matter and
that summary is cached. Indices listed in config.yaml work with no download at
all, so a first run with no network still scans NIFTY.
"""
import csv
import datetime as dt
import io
import json
import pathlib
import urllib.request

from . import settings

MASTER_URL = "https://images.dhan.co/api-data/api-scrip-master.csv"
# The number goes up when parse() changes, so a list made by an older version is not reused.
CACHE = settings.USER_DIR / "instruments-3.json"
MAX_AGE_DAYS = 7

# Column positions in the master. Named here so a reader can check them against
# the header row rather than counting commas.
C_EXCH, C_SEG, C_SECID, C_INSTR = 0, 1, 2, 3
C_SYMBOL, C_LOT, C_EXPIRY, C_STRIKE, C_SERIES = 5, 6, 8, 9, 14

OPTION_KINDS = {"OPTIDX": "index", "OPTSTK": "stock"}


def _modal_gap(strikes):
    """Most common gap between neighbouring strikes: the strike step."""
    s = sorted({round(float(x), 2) for x in strikes if x})
    gaps = {}
    for a, b in zip(s, s[1:]):
        g = round(b - a, 2)
        if g > 0:
            gaps[g] = gaps.get(g, 0) + 1
    return max(gaps, key=gaps.get) if gaps else None


def parse(text):
    """Master CSV text -> {symbol: {kind, exchange, lot_size, lots, strike_step}}.

    Only the nearest expiry of each underlying is used for the strike step, so
    a far-dated series listed on a coarser grid cannot widen it. `lots` holds the
    lot size of every expiry: when the exchange revises it, the old expiries keep
    the old one, and in December 2026 that was SENSEX and 35 stocks.
    """
    # Keyed by (exchange, symbol) throughout. The same name exists on both
    # exchanges with DIFFERENT security ids -- RELIANCE is 2885 on NSE and
    # 500325 on BSE -- and BSE rows come first in the file, so a single-keyed
    # lookup silently returns the wrong instrument for every F&O stock.
    rows, ids = {}, {}
    for r in csv.reader(io.StringIO(text)):
        if len(r) <= C_STRIKE or r[C_INSTR] == "SEM_INSTRUMENT_NAME":
            continue
        kind = OPTION_KINDS.get(r[C_INSTR])
        # An option reads NAME-EXPIRY-STRIKE-RIGHT, a share just NAME, and NAME may
        # hold a hyphen itself: BAJAJ-AUTO.
        key = (r[C_EXCH], r[C_SYMBOL].rsplit("-", 3)[0] if kind else r[C_SYMBOL])
        if kind:
            d = rows.setdefault(key, {"kind": kind, "lots": {}, "_strikes": {}})
            try:
                d["lots"][r[C_EXPIRY][:10]] = int(float(r[C_LOT]))
            except ValueError:
                pass
            d["_strikes"].setdefault(r[C_EXPIRY], []).append(r[C_STRIKE])
        elif r[C_INSTR] in ("INDEX", "EQUITY"):
            # The option chain is asked for by the UNDERLYING's security id.
            # A company's bonds can carry the same name as its share, and come first:
            # MOTHERSON. The share is the one in series EQ.
            if key not in ids or r[C_SERIES] == "EQ":
                ids[key] = r[C_SECID]

    built = {}
    for (exch, sym), d in rows.items():
        by_expiry = d.pop("_strikes")
        nearest = min(by_expiry) if by_expiry else None
        step = _modal_gap(by_expiry.get(nearest, []))
        sec = ids.get((exch, sym))
        if sec is None or not d["lots"] or step is None:
            continue           # not scannable without all three; skip silently
        built[(exch, sym)] = {"name": sym, "kind": d["kind"], "exchange": exch,
                              "scrip": int(sec), "lot_size": d["lots"][min(d["lots"])], "lots": d["lots"],
                              "strike_step": step}

    # One entry per name, NSE preferred: that is where index and stock F&O
    # volume is. SENSEX and BANKEX exist only on BSE and fall through to it.
    out = {}
    for exch in ("NSE", "BSE", "MCX"):
        for (e, sym), v in built.items():
            if e == exch and sym not in out:
                out[sym] = v
    return out


def _fetch():
    with urllib.request.urlopen(MASTER_URL, timeout=120) as r:
        return r.read().decode("utf-8", "replace")


def load(refresh=False):
    """Cached instrument table, downloading the master at most once a week.

    Returns {} rather than raising when the master cannot be reached: indices
    from config.yaml must keep working on a machine with no internet.
    """
    if not refresh and CACHE.is_file():
        age = dt.datetime.now() - dt.datetime.fromtimestamp(CACHE.stat().st_mtime)
        if age.days < MAX_AGE_DAYS:
            try:
                return json.loads(CACHE.read_text(encoding="utf-8"))
            except ValueError:
                pass
    try:
        table = parse(_fetch())
    except Exception:
        if CACHE.is_file():                      # stale beats nothing
            try:
                return json.loads(CACHE.read_text(encoding="utf-8"))
            except ValueError:
                return {}
        return {}
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(json.dumps(table), encoding="utf-8")
    return table


def resolve(name, cfg, table=None):
    """One instrument, ready to scan: name, scrip, segment, lot_size, strike_step.

    config.yaml wins over the master, so a value Dhan gets wrong, or one the
    user wants pinned, can be fixed without touching code.
    """
    name = (name or cfg["market"].get("instrument") or "NIFTY").strip().upper()
    over = (cfg.get("instruments") or {}).get(name)
    inst = dict(over) if over else None
    if inst is None:
        table = load() if table is None else table
        if name not in table:
            raise RuntimeError(
                f"{name} is not an index or stock with options that this scanner knows. Check "
                "the symbol: it is the NSE one, such as RELIANCE or M&M" if table else
                "could not download Dhan's list of stocks; check the internet connection. "
                "The indices still work without it")
        inst = dict(table[name])
    inst["name"] = name
    inst.setdefault("kind", "index")
    if not inst.get("segment"):
        inst["segment"] = "IDX_I" if inst["kind"] == "index" else "NSE_FNO"
    for key in ("lot_size", "strike_step", "scrip"):
        if inst.get(key) in (None, ""):
            raise RuntimeError(f"instrument {name!r} has no {key}")
    return inst


def lot_size(inst, expiry):
    """Lot size for one expiry of an instrument from resolve().

    Dhan's list decides, for the indices in config.yaml too. An expiry listed since
    the last download takes the lot of the one before it.
    """
    lots = inst.get("lots") or load().get(inst["name"], {}).get("lots")
    if not lots:
        return inst["lot_size"]
    return lots[max((e for e in lots if e <= expiry), default=min(lots))]


def search(q, cfg, limit=20):
    """Symbols matching a prefix, for the instrument box in the UI."""
    q = (q or "").strip().upper()
    names = sorted(set(load()) | set((cfg.get("instruments") or {})))
    hits = [n for n in names if n.startswith(q)] or [n for n in names if q in n]
    return hits[:limit]
