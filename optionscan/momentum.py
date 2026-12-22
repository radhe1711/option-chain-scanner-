"""The largest move the index is likely to make, as opposed to where it settles.

`density.py` answers where NIFTY FINISHES. A seller of a short strike also cares
whether it is TOUCHED on the way there, and that is a different statistic: the
running maximum of the path, not its endpoint. A 90% probability of profit says
nothing about how often the position is under water before expiry.

For driftless Brownian motion the running maximum is closed form. The
reflection principle maps every path that crosses level m and ends below it
onto its mirror image ending above, so

    P(max over [0,T] >= m) = 2 * P(W_T >= m)

From that, with sigma the log-return standard deviation over the whole period:

    p-th percentile of the maximum   sigma * Phi^-1((1+p)/2)
    mean maximum                     sigma * sqrt(2/pi)   ~ 0.798 sigma
    mean high-low range              sigma * sqrt(8/pi)   ~ 1.596 sigma
    probability of touching m        2 * (1 - Phi(m/sigma))

The mean maximum being only 0.798 sigma is the part that catches people out: a
"1 sigma expected move" is a close-to-close number, and the typical largest
excursion inside the period is smaller than it, while the 95th percentile of
that excursion is nearly 2 sigma. Those are three different questions.

No VIX input here; the page shows India VIX and the range it implies beside this,
for reference. VIX is a constant-maturity variance swap rate built out of NIFTY
option prices, so the chain the scanner already holds is the same information at
the actual expiry, one step closer to the source. The implied-to-realised haircut is the same `model.vrp` the
density uses, so there is one volatility premium in this program, not two.

shortcut: range PERCENTILES are not reported, only the mean range. The CDF of
the range of Brownian motion is an infinite series (Feller) and simulating it
costs a 20,000-path loop per scan; the maximum-move percentiles below are
closed form, exact, and are what a strike is actually tested against. Add the
series if someone needs "the 80th percentile of high-low" specifically.
"""
import datetime as dt

import numpy as np
from scipy.special import ndtr, ndtri

SESSION_MINUTES = 375.0          # NSE cash session, 09:15 to 15:30 IST
MEAN_MAX = np.sqrt(2.0 / np.pi)  # E[max] / sigma
MEAN_RANGE = np.sqrt(8.0 / np.pi)


# Weekdays NSE's F&O market is closed: circulars NSE/FAOP/71777 and NSE/FAOP/78112.
# shortcut: ends with 2027; add 2028 when NSE publishes it in December 2027.
HOLIDAYS = {
    "2026-12-25": "Christmas", "2027-01-26": "Republic Day", "2027-03-10": "Id-ul-Fitr",
    "2027-03-22": "Holi", "2027-03-26": "Good Friday", "2027-04-14": "Ambedkar Jayanti",
    "2027-04-15": "Ram Navami", "2027-04-19": "Mahavir Jayanti", "2027-05-17": "Bakri Id",
    "2027-06-16": "Muharram", "2027-10-29": "Diwali",
}


def trading_day(day):
    """Whether NSE trades on this date.

    shortcut: a special session (Muhurat, a budget Saturday) counts as closed; add
    its hours if anyone trades options in it.
    """
    return day.weekday() < 5 and day.isoformat() not in HOLIDAYS


def minutes_left(now=None, session_minutes=SESSION_MINUTES):
    """Minutes of today's session still to come.

    The local clock is taken to be IST, which is the assumption cli.year_fraction
    already makes when it puts expiry settlement at 15:30 without a timezone.
    Before the open the whole session is ahead; after the close, or on a day
    without trading, nothing is.
    """
    now = now or dt.datetime.now()
    if not trading_day(now.date()):
        return 0.0
    close = now.replace(hour=15, minute=30, second=0, microsecond=0)
    if now <= now.replace(hour=9, minute=15, second=0, microsecond=0):
        return float(session_minutes)
    return float(np.clip((close - now).total_seconds() / 60.0, 0.0, session_minutes))


def market_open(now=None):
    """Whether NSE is trading now, by the local clock, taken to be IST."""
    now = now or dt.datetime.now()
    return trading_day(now.date()) and dt.time(9, 15) <= now.time() <= dt.time(15, 30)


def session_sigma(atm_vol, vrp, gap_share, mins_left, session_minutes=SESSION_MINUTES,
                  trading_days=252):
    """Log-return sigma for the part of the session still to come.

    atm_vol is annualised, so sigma_day = atm_vol / sqrt(trading_days) -- the
    "rule of 16". Three corrections then apply, each a variance argument:

      * gap_share: close-to-close variance includes the overnight gap, and a
        move measured from today's open cannot contain it. Keep sqrt(g).
      * 1 - vrp: implied volatility prints above the volatility that gets
        realised. Same haircut density.to_real_world applies, same config key.
      * mins_left / session_minutes: variance accrues with time, so what is
        left of the session scales by the square root of what is left of it.
    """
    if not 0.0 <= vrp < 1.0:
        raise ValueError("vrp must be in [0, 1)")
    if not 0.0 < gap_share <= 1.0:
        raise ValueError("gap_share must be in (0, 1]")
    sigma_day = atm_vol / np.sqrt(trading_days)
    return float(sigma_day * np.sqrt(gap_share) * (1.0 - vrp)
                 * np.sqrt(max(mins_left, 0.0) / session_minutes))


def horizon_sigma(atm_vol, vrp, T):
    """Log-return sigma from now to expiry, under the real-world measure.

    Matches density.to_real_world, which scales total variance by (1-vrp)^2 and
    therefore volatility by (1-vrp). The two must agree or the touch
    probabilities would contradict the probabilities of profit.
    """
    return float(atm_vol * (1.0 - vrp) * np.sqrt(max(T, 0.0)))


def max_move(sigma, p=None):
    """Largest move from the start of the period, in log units.

    p is a probability the move stays inside; p=None gives the mean maximum.
    """
    if sigma <= 0:
        return 0.0
    if p is None:
        return float(sigma * MEAN_MAX)
    if not 0.0 < p < 1.0:
        raise ValueError("p must be in (0, 1)")
    return float(sigma * ndtri((1.0 + p) / 2.0))


def mean_range(sigma):
    """Mean high minus low over the period, in log units."""
    return float(max(sigma, 0.0) * MEAN_RANGE)


def touch_prob(sigma, move):
    """Probability the index touches `move` (log units) on one named side."""
    if sigma <= 0 or move <= 0:
        return 0.0
    return float(np.clip(2.0 * (1.0 - ndtr(move / sigma)), 0.0, 1.0))


def levels(spot, sigma, probs=(0.50, 0.80, 0.95)):
    """Rows of (label, up_pts, up_level, down_pts, down_level) for a report.

    A log move of m is +spot*(e^m - 1) points up and spot*(1 - e^-m) points
    down, so the two legs are not the same number of points. Reporting one for
    both would misplace the lower level, which is the one a put spread sits on.
    """
    out = []
    for p in (None,) + tuple(probs):
        m = max_move(sigma, p)
        # float(), not numpy scalars: these rows are returned over JSON and
        # flask's jsonify cannot serialise numpy types.
        out.append(("average" if p is None else f"{p:.0%}",
                    float(spot * (np.exp(m) - 1.0)), float(spot * np.exp(m)),
                    float(spot * (1.0 - np.exp(-m))), float(spot * np.exp(-m))))
    return out
