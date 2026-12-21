"""Indian F&O transaction costs. Rates come from config.yaml, never from code."""
import numpy as np


def entry_costs(legs, lot, c):
    """Charges paid to open the position. Brokerage is per leg, one order each."""
    stt = exch = stamp = sebi = brok = 0.0
    for lg in legs:
        turnover = lg["fill"] * lot * abs(lg["qty"])
        if lg["qty"] < 0:
            stt += c["stt_sell_premium"] * turnover      # seller pays STT on premium
        else:
            stamp += c["stamp_duty_buy"] * turnover      # buyer pays stamp duty
        exch += c["exchange_txn"] * turnover
        sebi += c["sebi_turnover"] * turnover
        brok += c["brokerage_per_order"]
    gst = c["gst"] * (brok + exch + sebi)                 # GST never applies to STT or stamp
    total = stt + exch + stamp + sebi + brok + gst
    return total, {"stt": stt, "exchange": exch, "stamp": stamp,
                   "sebi": sebi, "brokerage": brok, "gst": gst}


def exercise_stt(legs, s_grid, lot, c):
    """STT on long legs that finish in the money and get exercised at expiry.

    Charged on intrinsic value, to the buyer. Short legs are assigned and attract
    nothing further, the seller having already paid STT on the premium.

    This is a function of where the index settles, so it belongs inside the
    payoff curve. Holding a hedged spread to expiry, which is the whole point of
    not using a stop, is exactly when it bites.
    """
    out = np.zeros_like(s_grid, dtype=float)
    for lg in legs:
        if lg["qty"] <= 0:
            continue
        K = lg["strike"]
        intrinsic = np.maximum(s_grid - K, 0.0) if lg["right"] == "CE" else np.maximum(K - s_grid, 0.0)
        out += c["stt_exercise_intrinsic"] * intrinsic * lot * lg["qty"]
    return out
