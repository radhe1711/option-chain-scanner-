"""Local web UI for the scanner.

Binds to 127.0.0.1 by default and on purpose. The process holds Dhan
credentials and has no login of its own, so it must not be exposed. To reach it
from another machine, tunnel instead:

    ssh -N -L 8000:127.0.0.1:8000 you@your-server

The scan itself is the same `cli.run` the command line uses, so the UI cannot
drift away from the tested engine.
"""
import argparse
import os
import pathlib
import secrets
import socket
import threading
import webbrowser

import numpy as np
import yaml
from flask import Flask, jsonify, request

from . import __version__, auth, cli, dhan, instruments, momentum, outlook, settings, synthetic

app = Flask(__name__)
UI = pathlib.Path(__file__).with_name("ui.html")
CFG_PATH = None                # resolved in main(); see optionscan.settings
_lock = threading.Lock()      # one scan at a time: Dhan allows 1 chain call / 3s

# A per-process token, handed to the page and required back on every credentials
# call. Without it any website the user has open could POST to this server:
# a browser sends cross-origin requests to 127.0.0.1 happily, and this app has
# no login. The token is readable only by a page served from this origin, which
# the same-origin policy keeps a foreign site from fetching.
_CSRF = secrets.token_urlsafe(32)
_HOST = "127.0.0.1"
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")


@app.errorhandler(Exception)
def failed(e):
    """Whatever goes wrong reaches the page as a message it can show. Without this
    the page gets an HTML error it cannot read and reports nonsense about JSON."""
    code = getattr(e, "code", None)
    return jsonify({"error": f"{type(e).__name__}: {e}"}), code if isinstance(code, int) else 500


CRED_FIELDS = ("DHAN_CLIENT_ID", "DHAN_PIN", "DHAN_TOTP_SECRET", "DHAN_ACCESS_TOKEN")

# Files an older version of this program wrote. Nothing writes them now; they
# are listed so the page can offer to delete them, because a 24-hour token left
# in a file is both a dead token and account access sitting on the disk.
LEGACY_FILES = (settings.USER_DIR / ".env", pathlib.Path("~/.dhan/token.json").expanduser())


def _guard():
    """None if the request may touch credentials, else a (json, status) refusal."""
    if _HOST not in LOCAL_HOSTS:
        return jsonify({"error": "credentials are editable only when the server is "
                                 "bound to localhost; use an SSH tunnel"}), 403
    sent = request.headers.get("X-Optionscan-Token", "")
    if not secrets.compare_digest(sent, _CSRF):
        return jsonify({"error": "bad or missing page token; reload the page"}), 403
    return None


def _cred_status():
    """Which credentials are held, and whether a token is live. Never the values.

    This must NOT re-read a .env file: it is polled by the page, and reloading
    would quietly put back whatever the user just pressed Forget to remove.
    """
    have, left = auth.held()
    fields = {k: bool(os.environ.get(k)) for k in CRED_FIELDS}
    return {
        "fields": fields,
        "stored": "memory",
        "token_held": have,
        "token_seconds_left": None if left is None else int(left),
        "can_refresh": all(fields[k] for k in
                           ("DHAN_CLIENT_ID", "DHAN_PIN", "DHAN_TOTP_SECRET")),
        "legacy_files": [str(p) for p in LEGACY_FILES if p.is_file()],
    }


@app.get("/api/credentials")
def credentials_get():
    bad = _guard()
    return bad or jsonify(_cred_status())


@app.post("/api/credentials")
def credentials_put():
    bad = _guard()
    if bad:
        return bad
    body = request.get_json(force=True) or {}
    values = {k: str(body.get(k, "") or "").strip() for k in CRED_FIELDS}
    if not any(values.values()):
        return jsonify({"error": "nothing to save"}), 400
    cid = values["DHAN_CLIENT_ID"]
    if cid and not cid.isdigit():
        return jsonify({"error": "client id must be numeric"}), 400
    # Keep whatever the user left blank rather than wiping it, so changing only
    # the PIN does not silently delete the TOTP secret.
    for k in CRED_FIELDS:
        if not values[k] and os.environ.get(k):
            values[k] = os.environ[k]
    if not values["DHAN_CLIENT_ID"]:
        return jsonify({"error": "enter your client id too; Dhan requires it "
                                 "alongside the token on every request"}), 400
    # Memory only. Nothing is written to the disk, so the 24-hour token cannot
    # outlive the session that it was valid for, and closing the program leaves
    # no account access behind on the machine.
    for k, v in values.items():
        if v:
            os.environ[k] = v
        else:
            os.environ.pop(k, None)
    # A token derived from the previous credentials would be reused against the
    # new client id and fail.
    auth.forget()
    return jsonify({"stored": "memory", **_cred_status()})


@app.post("/api/credentials/forget")
def credentials_forget():
    """Drop everything held, and optionally delete what an older version wrote."""
    bad = _guard()
    if bad:
        return bad
    body = request.get_json(silent=True) or {}
    for k in CRED_FIELDS:
        os.environ.pop(k, None)
    auth.forget()
    deleted = []
    if body.get("delete_files"):
        for f in LEGACY_FILES:
            try:
                f.unlink()
                deleted.append(str(f))
            except FileNotFoundError:
                pass
            except OSError as e:
                return jsonify({"error": f"could not delete {f}: {e}"}), 400
    return jsonify({"deleted": deleted, **_cred_status()})


@app.post("/api/credentials/test")
def credentials_test():
    bad = _guard()
    if bad:
        return bad
    try:
        token, cid = dhan.credentials()
        cfg = _cfg()
        inst = instruments.resolve(None, cfg)      # the default instrument
        expiries = dhan.expiry_list(inst["scrip"], inst["segment"])
    except Exception as e:
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 400
    return jsonify({"ok": True, "client_id": cid, "token_chars": len(token),
                    "expiries": expiries[:5]})


def _cfg():
    return yaml.safe_load(settings.config_path(CFG_PATH).read_text(encoding="utf-8"))


def _thin(x, n=240):
    # 6 significant figures, not 6 decimal places: density values are around
    # 5e-4, so rounding to a fixed number of decimals flattens the curve into a
    # handful of steps.
    idx = np.linspace(0, len(x) - 1, n).astype(int)
    return [float(f"{float(v):.6g}") for v in np.asarray(x)[idx]]


@app.get("/")
def index():
    # Explicit encoding: Path.read_text() defaults to the locale codepage, which
    # on Windows is cp1252, so the UTF-8 rupee and multiplication signs in the
    # page come back as mojibake while the header still claims utf-8.
    page = (UI.read_text(encoding="utf-8").replace("__CSRF__", _CSRF)
            .replace("__VERSION__", __version__))
    return page, 200, {"Content-Type": "text/html; charset=utf-8",
                       "Cache-Control": "no-store"}


@app.get("/api/instruments")
def instrument_list():
    """Names for the instrument box: indices from config, stocks from the master.

    No credentials are touched, so this carries no page token, like /api/expiries.
    """
    cfg = _cfg()
    try:
        names = instruments.search(request.args.get("q", ""), cfg,
                                   limit=int(request.args.get("limit", 20)))
    except Exception as e:
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 400
    configured = list(cfg.get("instruments") or {})
    return jsonify({"instruments": names, "indices": configured,
                    "default": cfg["market"].get("instrument", "NIFTY")})


@app.get("/api/expiries")
def expiries():
    if request.args.get("synthetic") == "true":
        return jsonify({"expiries": ["synthetic"]})
    try:
        cfg = _cfg()
        inst = instruments.resolve(request.args.get("instrument"), cfg)
        return jsonify({"expiries": dhan.expiry_list(inst["scrip"], inst["segment"]),
                        "instrument": inst})
    except Exception as e:
        return jsonify({"error": str(e)}), 400


@app.get("/api/vix")
def india_vix():
    """India VIX and NIFTY for the header and the range calculator, from Dhan."""
    try:
        nifty, vix = dhan.last_prices("IDX_I", 13, 21)         # Dhan's ids for the two
    except Exception as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"vix": vix, "nifty": nifty, "market_open": momentum.market_open()})


DIRECTIONS = ("bullish", "bearish", "neutral")
ACTIONS = ("buy", "sell")


@app.post("/api/scan")
def scan():
    body = request.get_json(force=True)
    # Validate at the boundary: an unknown direction simply matches no template,
    # so without this the scan would return an empty list and the user would be
    # told nothing passed the filters, which is not what went wrong.
    target = None
    if body.get("mode") == "range":
        raw = str(body.get("range", "")).strip()
        # "auto" is a sentinel the scan resolves once the density exists, since
        # the band is read off that density. It cannot be parsed here.
        if raw.lower() == "auto":
            target = "auto"
        else:
            try:
                target = cli.parse_range(raw)
            except ValueError as e:
                return jsonify({"error": str(e)}), 400
    else:
        if body.get("direction") not in DIRECTIONS:
            return jsonify({"error": f"direction must be one of {', '.join(DIRECTIONS)}"}), 400
        if body.get("action") not in ACTIONS:
            return jsonify({"error": f"action must be one of {', '.join(ACTIONS)}"}), 400
    if body.get("sort") is not None and body["sort"] not in cli.SORTS:
        return jsonify({"error": f"sort must be one of {', '.join(cli.SORTS)}"}), 400
    cfg = _cfg()
    # One vrp, settled once and then used for the check, the scan and the reply.
    # These were three separate expressions, so the number that was validated
    # was not the number that ran: a body carrying "vrp": null passed the check
    # as 0.0 and then reached float(None) inside the scan, which surfaced as a
    # TypeError instead of a message the user can act on. Every numeric field
    # from the body is cast here, at the boundary, for the same reason.
    try:
        vrp = cfg["model"]["vrp"] if body.get("vrp") is None else float(body["vrp"])
        level = None if body.get("target") in (None, "") else float(body["target"])
        for key in ("min_pop", "min_credit_to_width", "top_n", "min_margin"):
            if body.get(key) is not None:
                cfg["scan"][key] = float(body[key])
    except (TypeError, ValueError):
        return jsonify({"error": "target, vrp, min_pop, min_credit_to_width, top_n and "
                                 "min_margin must be numbers"}), 400
    if level is not None and not 0 < level < float("inf"):
        return jsonify({"error": "target must be a price level above zero"}), 400
    if not 0.0 <= vrp < 1.0:
        return jsonify({"error": "vrp must be between 0 and 1"}), 400
    if not 0.0 <= cfg["scan"]["min_pop"] <= 1.0:
        return jsonify({"error": "the minimum probability must be between 0 and 1: "
                                 "for 60%, enter 0.6"}), 400
    if body.get("fills", "touch") not in ("touch", "mid"):
        return jsonify({"error": "fills must be touch or mid"}), 400
    if body.get("measure", "real_world") not in ("real_world", "risk_neutral"):
        return jsonify({"error": "measure must be real_world or risk_neutral"}), 400
    cfg["fills"]["model"] = body.get("fills", cfg["fills"]["model"])
    cfg["scan"]["top_n"] = min(max(cfg["scan"]["top_n"], 1), 100)
    try:
        inst = instruments.resolve(body.get("instrument"), cfg)
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 400
    # The lot size decides every rupee in the reply, so it comes from the
    # instrument rather than from a constant that suited a different one.
    cfg["market"]["lot_size"] = inst["lot_size"]
    cfg["market"]["strike_step"] = inst["strike_step"]
    try:
        with _lock:
            if body.get("synthetic"):
                oc, spot = synthetic.build()
                T, expiry, context = synthetic.TRUTH["T"], "synthetic", None
            else:
                # News and flows load while Dhan answers.
                pending = outlook.POOL.submit(outlook.context, inst)
                oc, spot, expiry = cli.fetch_chain(inst, body.get("expiry"))
                inst["lot_size"] = cfg["market"]["lot_size"] = instruments.lot_size(inst, expiry)
                T, context = cli.year_fraction(expiry), pending.result()
            rows, forward, atm_vol, diag, dens = cli.run(
                cfg, body.get("direction"), body.get("action"), oc, spot, T,
                body.get("measure", cfg["model"]["measure"]), vrp,
                target=target, sort=body.get("sort"), level=None if target else level,
                context=context, kind=inst["kind"])
    except ValueError as e:                  # a request the scan refused, in plain words
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 400

    target = diag["target"]      # "auto" comes back from run() as real bounds
    # The window the chart is drawn over. A 1-in-1000 window is far too wide to
    # read: the put wing's vol makes it reach -23% against +8%, so most of the
    # plot is a flat line over index levels that will not occur, and the strikes
    # that matter are squeezed into a fifth of it. The central 99% still holds
    # every break-even and every strike in play. Max profit and max loss are
    # measured over the wider 1-in-10,000 window and come from the table, not
    # from the edge of this picture.
    lo, hi = dens.quantile(5e-3), dens.quantile(1 - 5e-3)
    win = (dens.s >= lo) & (dens.s <= hi)
    out = []
    for i, r in enumerate(rows[: int(cfg["scan"]["top_n"])], 1):
        out.append({
            "rank": i, "name": r["name"],
            "legs": [{"qty": l["qty"], "strike": l["strike"], "right": l["right"], "fill": l["fill"]}
                     for l in sorted(r["legs"], key=lambda x: x["strike"])],
            "pop": r["pop"], "ev": r["ev"], "ev_per_margin": r["ev_per_margin"],
            "pnl_at_level": r.get("pnl_at_level"), "p_in_range": r.get("p_in_range"), "min_pnl_in_range": r.get("min_pnl_in_range"),
            "max_profit": r["max_profit"], "max_loss": r["max_loss"], "cvar5": r["cvar5"],
            "margin": r["margin"], "net_cashflow": r["net_cashflow"],
            "credit_to_width": r["credit_to_width"], "entry_costs": r["entry_costs"],
            "stt": r["cost_breakdown"]["stt"], "breakevens": r["breakevens"],
            "greeks": r["greeks"], "pnl": _thin(r["pnl_curve"][win]),
        })
    return jsonify({
        "meta": {
            "instrument": inst["name"], "kind": inst["kind"],
            "lot_size": inst["lot_size"], "strike_step": diag["strike_step"],
            "expiry": expiry, "spot": spot, "forward": forward, "atm_vol": atm_vol,
            "days": T * 365, "measure": dens.label,
            "vrp": vrp,
            "candidates": len(rows),
            "parity_resid": diag["parity_resid"],
            "martingale_err": diag["martingale_error_pts"],
            "smile_strikes": diag["iv_strikes"], "dropped": diag["iv_strikes_dropped_noisy"],
            "iv_vs_broker": diag["iv_vs_broker_max_abs"],
            "mass_outside": diag["mass_outside_quoted_strikes"],
            "sort": diag["sort"], "market_open": diag["market_open"],
            "holiday": diag["holiday"],
            "impossible": diag["impossible"], "neg_mass": diag["negative_mass_clipped"],
            "momentum": diag["momentum"], "outlook": diag["outlook"],
            "auto_range_prob": diag.get("auto_range_prob"),
            "range": list(target) if target else None,
            "p_range": (dens.prob((dens.s >= target[0]) & (dens.s <= target[1]))
                        if target else None),
        },
        "grid": _thin(dens.s[win]), "density": _thin(dens.q[win]),
        "rows": out,
    })


def free_port(host, port):
    """`port`, or the next one up that nothing answers on.

    A scanner window left open from an older version keeps its port, and Windows
    lets a second program bind the same one. The new version then starts without
    complaint while the browser goes on showing the old one.
    """
    while True:
        try:
            socket.create_connection((host, port), timeout=0.5).close()
        except OSError:
            return port
        port += 1


def window():
    """Show the app in a window of its own. Closing the window ends the program."""
    import webview
    from werkzeug.serving import make_server
    server = make_server(_HOST, 0, app, threaded=True)      # 0: any free port
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://{_HOST}:{server.server_port}"
    win = webview.create_window("Option Structure Scanner", url, maximized=True, text_select=True)

    def started():
        # A PC without Microsoft's WebView2 falls back to Internet Explorer,
        # which cannot draw this page.
        if webview.renderer == "mshtml":
            webbrowser.open(url)
            win.load_html("<h3>Opened in your browser</h3><p>Keep this window open while you use "
                          "the scanner. To have it open here instead, install Microsoft Edge "
                          "WebView2 Runtime and start the scanner again.</p>")
    # debug is what turns on right-click > Paste, which a daily token needs.
    webview.settings["OPEN_DEVTOOLS_IN_DEBUG"] = False
    webview.start(started, debug=True)
    server.shutdown()


def main(argv=None):
    p = argparse.ArgumentParser(description="Web UI for the NIFTY structure scanner.")
    p.add_argument("--host", default="127.0.0.1", help="keep this local; tunnel over SSH instead")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--config", help="path to config.yaml; found automatically if omitted")
    p.add_argument("--open", action="store_true", dest="open_browser",
                   help="open the UI in the default browser once the server is up")
    p.add_argument("--window", action="store_true",
                   help="open in a window of its own instead of a browser (Windows app)")
    a = p.parse_args(argv)
    global CFG_PATH, _HOST
    _HOST = a.host
    env = settings.load_env()
    CFG_PATH = a.config
    cfg_file = settings.config_path(CFG_PATH)
    print(f"config  {cfg_file}")
    print(f"env     {env or 'none found; using the shell environment'}")
    if a.host not in ("127.0.0.1", "localhost"):
        print("WARNING: this server has no login and holds your Dhan credentials.\n"
              "         Binding beyond localhost exposes your account. Use an SSH tunnel.")
    if a.window:
        return window()
    port = free_port(a.host, a.port)
    if port != a.port:
        print(f"NOTE: port {a.port} is taken, probably by an older scanner window that is\n"
              "      still open. Close that window; this one carries on beside it.")
    url = f"http://{a.host}:{port}"
    print(f"version {__version__}\nscanner UI -> {url}")
    if a.open_browser:
        # Fires on a timer because app.run blocks. 1.2s is enough for the socket
        # to be listening; the browser retries anyway if it is early.
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    app.run(host=a.host, port=port, threaded=True)


if __name__ == "__main__":
    main()
