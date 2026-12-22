# NIFTY hedged option structure scanner

Pick a direction and whether you want to buy or sell. It reads the live Dhan
option chain, extracts the market's own probability distribution for NIFTY at
expiry, and ranks every hedged structure it can build by expected value.

Every suggestion is defined-risk. No naked legs are ever produced.

## Download and run it (Windows, no Python needed)

1. Download `NIFTY-Option-Scanner-Setup.exe` from
   [Releases](https://github.com/radhe1711/option-chain-scanner-/releases) and run it.
2. Open **Option Structure Scanner** from your desktop or Start menu. It has its own
   window; closing that window closes the program.
3. Tick **Dry run, no broker** and press **Run scan** to try it with no account.
4. For the live chain, press **Dhan** in the top bar and enter your client id and
   today's access token. **Your credentials are never written to your computer.** What
   you type lives in the program's memory and is gone when you close it.
5. After a scan the prices stay live: the same scan is repeated every 5 seconds while
   the market is open, and once a minute while it is closed. **Pause** is under Run scan.
   News, FII/DII figures and daily history are fetched once an hour.

To update, run the newer Setup. It replaces the old version; the version you have is
shown beside the name at the top. To remove it, use Windows Settings > Apps.

Windows SmartScreen flags any installer that is not signed. **More info -> Run anyway.**
The build runs on a GitHub Windows runner from
[.github/workflows/build-windows.yml](.github/workflows/build-windows.yml): it runs the
test suite, installs the result, opens it from the desktop icon and runs a scan before
anything is published.

The window is drawn by Microsoft's WebView2, which Windows 11 includes and Windows 10
normally has. Without it the scanner says so and opens in your browser instead.

If you used a version before this one, delete the old `NIFTY-Option-Scanner.exe` from
Downloads. That one is a loose file, so the installer cannot replace it.

## Run it

```bash
pip install -e .
optionscan-setup                  # asks for the three Dhan values, once
optionscan-ui --open              # opens http://127.0.0.1:8000
```

`pip install -r requirements.txt` and `python -m optionscan.app` still work and
do the same thing. Installing the package additionally puts three commands on
the PATH, and those commands find `config.yaml` without being run from this
folder. `optionscan-ui --window` opens the app window on Windows.

| Command | What it does |
|---|---|
| `optionscan-setup` | For an unattended server run only: writes credentials to `~/.optionscan/.env` at mode 0600 and copies `config.yaml` beside them. The UI needs none of this and writes nothing. |
| `optionscan-setup --check` | Tests the stored credentials against Dhan and fetches an expiry list. Writes nothing. |
| `optionscan-ui` | The web UI. `--open` launches a browser, `--port` moves it. |
| `optionscan` | The command-line scanner. |

Config is looked for in the current directory, then `~/.optionscan`, then the
installed package folder. Credentials are read from the environment first and
from a `.env` file in those same places second, so an exported variable always
beats the file.

Tick **Dry run, no broker** to try the whole thing immediately with a generated
chain and no credentials.

The window has your view on the left, the ranked table on the right, and a
payoff chart with the probability distribution underneath it. Click any row to
redraw the chart for that structure. The grey bar across the top is the
calibration report; it turns amber when the fit is not trustworthy.

The server binds to `127.0.0.1` on purpose. It holds your Dhan credentials and
has no login of its own, so to reach it from elsewhere, tunnel:

```bash
ssh -N -L 8000:127.0.0.1:8000 you@your-server
```

Same engine from the command line, if you prefer it:

```bash
optionscan --direction bullish --action sell
optionscan --direction neutral --action sell --plot payoff.png
optionscan --direction bearish --action buy --synthetic
```

### Giving it a range instead of a direction

A direction is not the only kind of view. `--range` takes the band you expect
NIFTY to settle in and searches for the structure that earns its money from
time decay inside it:

```bash
optionscan --range 24800-25200
optionscan --range 24800-25200 --sort ev
```

Range mode differs from direction mode in four ways:

- **No direction filter.** Every template in `config.yaml` is enumerated, not
  just the ones tagged with one direction, because a band is not a direction.
- **The anchor search is widened** to reach your band. A band outside
  `scan.band_sigma` of the forward cannot otherwise be covered.
- **Only net-credit positions are kept** (`scan.require_credit_in_range`). A
  range view is a time-decay trade. Without this the ranking returns deep
  in-the-money debit spreads whose payoff inside the band is nearly flat: they
  "cover" the band, score a high probability of profit, and have a negative
  expected value.
- **Only structures profitable across the whole band survive**
  (`scan.require_range_cover`). A structure that loses money inside the band
  you named is not an answer to the question you asked, whatever its POP.

Each row additionally reports the worst P&L anywhere inside the band and the
probability the chain itself assigns to settling there.

---

## 0a. Indices and stocks

Pick **Index** or **Stock** at the top of the sidebar, or pass `--instrument`:

```bash
optionscan --instrument BANKNIFTY --direction neutral --action sell
optionscan -i RELIANCE --range auto
```

Seven indices work with no download, from `config.yaml`: NIFTY, BANKNIFTY,
FINNIFTY, MIDCPNIFTY, NIFTYNXT50, SENSEX, BANKEX. Any of the **218 NSE F&O
stocks** resolves by symbol from Dhan's published instrument master, which is
cached for a week in `~/.optionscan/instruments-3.json`. The range calculator
still defaults to NIFTY.

**The lot size now comes from that master, and this matters.** The old config
hardcoded `lot_size: 75` with a note to check it. The master says NIFTY's lot
is **65**, and it has been 25 and 75 before that. A wrong lot does not break a
scan: it silently multiplies every rupee of expected value, margin, loss and
charges by the ratio of the error. Strike step is taken from the live chain,
which is better still, because that is the grid the quotes are actually on.

Three things had to stop being NIFTY-shaped for a stock to scan at all:

| Was | Now | Why |
|---|---|---|
| `widths: [100, 200, 300, 500]` | `width_sigmas: [0.1 … 1.0]` | 100 points is two strikes on NIFTY and ten on a 300-rupee stock. Widths are now multiples of the one-sigma move, snapped to the grid, so one setting fits every underlying and widens with volatility. On NIFTY at 13.5% these come out as 100/200/300/500/750/950 — the old ladder, extended. |
| `atm_window: 0.03` fixed | widened until the fit has strikes | 3% of NIFTY is fifteen strikes; 3% of a 320-rupee stock on a 5-rupee grid is two, and the parity regression died with "chain too thin to calibrate". Parity holds exactly at every strike, so widening costs no accuracy. |
| `max_iv_uncertainty: 0.0025` | `0.0075`, or `0.06` of the instrument's own volatility | A fixed cut that suits NIFTY at 13% is impossible for a stock at 32%. Noisy quotes now count for less in the fit instead of being thrown away, so the cut can be loose: 31 more assets get an answer, at the same accuracy. |

The search also got wider: **105,628 distinct candidates on NIFTY, up from
52,389**, including two new shapes (broken-wing put and call butterflies).
Bounded loss is still decided by `is_defined_risk`, so nothing unhedged can
enter the ranking whatever is added to `config.yaml`; it is read off the
template's quantities, which is where the answer comes from, instead of being
re-derived for every candidate the template produces.

### How the scan stays under a second

Those 105,628 candidates used to be priced one at a time, each over a
4,001-point grid: about 420 million payoff values, 14 seconds on a laptop. None
of it is necessary. The payoff of an option structure is piecewise linear in the
settlement price, with a kink only at its own strikes, so

- expected value is a difference of two entries in the density's cumulative
  moments, per leg -- `Density.intrinsic_mean`;
- probability of profit comes off the exact break-even points, not off counting
  grid cells;
- the worst and best case sit at the grid points that bracket a kink, a dozen
  points instead of four thousand.

That is `payoff.screen`, and the whole search now runs in **0.3 seconds**, about
0.1 of which is calibrating the smile. `payoff.evaluate` still builds the real
curve for the handful of rows that get shown, and
`test_screen_matches_evaluate_on_every_template` holds the two to each other;
the printed ranking is unchanged, line for line.

What is left is the wait for Dhan, about half a second. An earlier version waited 3
seconds before every request, on the belief that Dhan allows one at a time. The limit
is one every 3 seconds for the *same* asset and expiry, checked against the live API,
so only a repeat of the same scan waits now.

---

## 1. Read this before you use the output

**Ranking by probability of profit does not work.** It is the one thing you
asked for and it is the one thing the scanner will not do by default.

For a hedged structure, probability of profit and payoff size are two ends of
the same stick. A 95% POP credit spread risks 19 to make 1. If the chain is
fairly priced, *every* structure on it has an expected value of exactly zero.
Ranking those by POP does not find the good one; it just returns the furthest
out-of-the-money spread, every single time. That is the trade that pays small
credits for months and then returns a year of them in one gap.

This is not an opinion. `test_zero_ev_under_risk_neutral` runs ~50,000
structures off a fairly priced chain and asserts that all of them have an
expected value of zero. Run it yourself.

**The default is now `sort: pop`, by request, and the above is why that is the
wrong default.** `scan.sort` in `config.yaml` takes `pop` or `ev`; the UI has a
**Rank by** switch. Two guards keep the POP ranking from being actively
dangerous and should not be removed: `min_credit_to_width`, which rejects the
far-OTM lottery spreads, and `min_ev: 0.0`, which drops any structure whose
expected value is negative. Without the EV floor the POP ranking returns
losing trades: it is just that they lose rarely.

The cost of the choice, measured on the synthetic chain for the band
24,800-25,200 and asserted in `test_pop_sort_costs_reward_against_ev_sort`:

| Ranked by | POP | EV | EV/margin | Worst P&L inside the band | Breakevens |
|---|---|---|---|---|---|
| `pop` | 93.3% | ₹147 | 0.09% | ₹819 | below 23,637 only |
| `ev` | 66.7% | ₹2,876 | 2.19% | ₹18,824 | 24,010 - 25,690 |

The EV-ranked condor wraps its profit zone tightly around the requested band
and earns 23 times as much inside it. The POP-ranked one buys its extra 27
points of probability by giving that reward away. Both are defined-risk and
both pass every filter. Switch to `ev` once you have seen this happen on your
own chain.

**Where the edge actually comes from.** Short premium makes money because
implied volatility prints above the volatility that later gets realised. That
is the variance risk premium, and `model.vrp` in `config.yaml` is the entire
edge. Set it wrong and every number downstream is wrong. See section 4.

---

## 1a. The largest move, which is not the expected move

Every scan now prints this without being asked, for the rest of today and for
the whole life of the expiry:

```
largest move, not final level  (375 min of session left, session sigma 0.71%, to expiry 3.41%)
                  rest of today                   to expiry
   chance        up     level      down        up     level      down
  average      +142    25,142      -141      +689    25,689      -670
      80%      +229    25,229      -227    +1,115    26,115    -1,068
      95%      +348    25,348      -343    +1,726    26,726    -1,614
```

`optionscan --range auto`, or **From the chain** in the UI, takes the band off
the fitted distribution instead of asking you to type one.

**Why this is a separate number.** The density answers where NIFTY *finishes*.
A short strike also cares whether it is *touched* on the way, and that is a
different statistic: the running maximum of the path, not its endpoint. A 90%
probability of profit says nothing about how often the position is under water
first.

For driftless Brownian motion the reflection principle maps every path that
crosses level `m` and ends below it onto its mirror image ending above, so
`P(max >= m) = 2 P(W_T >= m)`. From that:

| Quantity | Value |
|---|---|
| p-th percentile of the maximum | `sigma * Phi^-1((1+p)/2)` |
| mean maximum | `sigma * sqrt(2/pi)` ~ 0.798 sigma |
| mean high minus low | `sigma * sqrt(8/pi)` ~ 1.596 sigma |
| probability of touching `m` | `2 (1 - Phi(m/sigma))` |

The mean maximum being **below** one sigma is the part that catches people out.
A "1 sigma expected move" is a close-to-close figure; the typical largest
excursion inside the period is smaller than it, while the 95th percentile of
that same excursion is nearly **two** sigma. Three different questions, three
different numbers. `tests/test_momentum.py` pins each against both the constant
and a 40,000-path simulation, correcting the simulated maximum for discrete
monitoring with the Broadie-Glasserman-Kou term so the test measures the
formula and not the step size.

**Where sigma comes from, and why not VIX.** India VIX is a constant-maturity
variance swap rate built out of NIFTY option prices. The chain this scanner
already holds is that same information at the actual expiry, one step closer to
the source, with no extra API call and no second instrument to subscribe to. So
`sigma_day = atm_vol / sqrt(252)` -- the rule of 16 -- using the ATM volatility
the smile fit already produced. Two corrections follow, both variance
arguments: `momentum.gap_share` removes the overnight gap, which a move
measured from today's open cannot contain, and `model.vrp` is the
implied-to-realised haircut. That is the **same** `vrp` the density uses, so
there is one volatility premium in this program rather than two that can drift
apart.

**India VIX and its range.** The page still shows India VIX at the top, from Dhan
and every 5 seconds, and a calculator for the range it implies for NIFTY:
`move = level x VIX/100 x sqrt(days/252)`, or `/365` for calendar days. The
textbook chance of ending inside is 68%. From December 2021 to December 2026 NIFTY
did so on 77% of days, 75% of the time over 5 trading days and 76% over 21, because
VIX usually promises more movement than comes. The range
is for reference: no trade is ranked by it.

**What it does not do.** It predicts size, never direction, and it assumes no
trend and constant volatility. On policy days, results days and gap opens, real
momentum goes past these bands. Range percentiles are not reported, only the
mean range; see the `shortcut:` note at the top of `optionscan/momentum.py`.

## 1b. Your target, the chance of it, and the scanner's own target

In Direction mode the scanner asks where you expect the index or stock to be at
expiry (`--target 25600` on the command line). It then shows the chance of
finishing there, the chance of touching it on the way, its own target with an
8-in-10 range, and every parameter behind them. The suggestions keep only trades that
make money at your level, ranked by how much they make there per rupee of margin.

**The weights come from a test, not from opinion.** Daily data from 2009 to 2026, 5
indices and 50 stocks, looking 21 sessions ahead, weights fitted only on the past
and scored on years they had not seen:

| Built from | Skill on unseen years |
|---|---|
| Option volatility plus the long-run upward drift | **+2.3%** indices, +1% stocks |
| ...plus 13 parameters at their best-fit weights | **-5.9%**, worse |
| ...plus the same parameters shrunk hard | about -0.1%, harmless |

No single one was reliable. The previous 20-day move had no effect at all (t = 0.1) and
US interest rates had the most (t = -1.8, where 2 is the usual bar). So the chain
and the drift carry the number and the rest nudge it. Raising `outlook.weights` in
`config.yaml` makes it feel more responsive and makes it less accurate.

The engine itself, against what then happened:

| | finish +0.5 sd | touch +0.5 sd | finish -1 sd | 8-in-10 range held |
|---|---|---|---|---|
| NIFTY | 38% said, 39% happened | 67%, 65% | 12%, 12% | 80% |
| BANKNIFTY | 35%, 40% | 65%, 64% | 13%, 12% | 80% |
| SENSEX | 38%, 41% | 67%, 66% | 12%, 12% | 82% |
| 20 stocks | 34%, 36% | 64%, 64% | 14%, 12% | 80% |

What that does not cover:

- India VIX stood in for the option chain, scaled by each asset's own volatility,
  because old chains were not available. The live number also uses the real skew.
- The drift was measured on the same years. If Indian equities stop rising, upside
  chances will read a few points too high.
- News, FII/DII and option support/resistance could not be tested. Each gets no
  more weight than the strongest tested parameter.
- News is scored by counting words in headlines. It gets roughly 1 in 10 wrong.
- FII/DII is their index-futures position from NSE's daily file, not cash-market
  buying, which NSE only serves to a browser.

Prices come from Yahoo Finance, headlines from Google News and positions from NSE's
public archive, at most once an hour. They are told which symbol you are looking at
and nothing else; your Dhan credentials go only to Dhan. If one is down, its
parameter reads "no data" and the scan carries on.

---

## 2. How it works

| Step | What happens | Why it is done this way |
|---|---|---|
| Forward and discount | Regress `C - P` on strike across near-ATM strikes. Slope gives the discount factor, intercept gives the forward. | No risk-free rate is ever assumed. Both come out of the chain. |
| Implied vols | Invert Black-76 on the out-of-the-money side. Drop any strike whose bid-ask cannot pin the vol to within `max_iv_uncertainty`. | Vega collapses in the wings, so a cheap option's spread can be worth several vol points. Those quotes carry no information. |
| Smile | A curve of total variance against log-moneyness, as smooth as the quotes' own uncertainty allows and smooth enough that no strike gets a negative probability, continued linearly into the wings. | The odds are this curve's second derivative, so drawing it through every quote turns half a tick of noise into a spike of probability. On simulated chains that misplaced 17% of the distribution, 46% at worst; this misplaces 1%, 4% at worst. |
| Distribution | Breeden-Litzenberger: `q(K) = (1/DF) d2C/dK2`. | The chain already contains the market's full distribution. Delta is not a probability. |
| Real world | Shrink vol by the variance risk premium, keep the skew shape, leave the forward alone. | No equity drift is credited, so long-delta trades get no free flattery. |
| Structures | Config-driven leg templates, strikes enumerated from the live chain. | Adding a structure is a `config.yaml` edit, not a code change. |
| Hedge check | Net call quantity and net put quantity must both be ≥ 0. | A formal bounded-loss test on the payoff slope, not a whitelist of strategy names. |
| Costs | STT, exchange, stamp, SEBI, GST, brokerage, and exercise STT. | See section 3. |

Everything is stated in expiry-date rupees. Premium changes hands today and the
payoff lands at expiry; the two are put on a common date before being added.

## 3. Costs, including the one most tools miss

Rates verified 19 Dec 2026 and held in `config.yaml`, with the circular
references in comments. Re-check them; they move.

- STT **0.15%** of premium on every sale. This rose from 0.10% on 1 April 2026
  (Finance Act 2026, NSE/FATAX/73524). On far-OTM credit spreads it is a real
  share of the credit.
- NSE transaction charge ₹3,553 per crore of premium, each side (NSE/FA/73061).
- Stamp duty 0.003% on buys, SEBI ₹10/crore, GST 18% on brokerage + exchange +
  SEBI only.
- **Exercise STT: 0.15% of intrinsic value on a long leg that finishes in the
  money**, paid by the buyer. This is charged where the index settles, so it
  sits inside the payoff curve, not as a flat deduction.

That last one matters specifically to you. Holding a hedged spread to expiry is
the whole point of not using a stop, and that is exactly when it is charged. It
also means a "defined risk" spread is slightly worse than width-minus-credit in
a deep move, because the charge grows with how far in the money your long wing
finishes. You can see it as the downward slope on the loss side of the chart.

## 4. Calibrate the variance risk premium before trading this

`model.vrp: 0.12` is a placeholder. It is the one assumption the whole ranking
rests on. Measure it from your own data:

1. Take NIFTY ATM implied vol at the start of each expiry cycle over several
   years. India VIX is a usable proxy.
2. Compute the volatility that actually realised over that cycle from your
   1-minute NIFTY history (close-to-close, annualised).
3. `vrp = 1 - mean(realised / implied)`.

Do this per expiry tenor; weeklies and monthlies differ. Re-measure yearly.

Two warnings. The variance risk premium is **not constant** — it collapses and
inverts in a crisis, which is exactly when a short condor is already losing. And
it is a long-run average: a positive expected value tells you nothing about any
single trade. Size by `cvar5`, not by POP.

## 5. Credentials, and how to stop typing them daily

**Dhan access tokens last 24 hours.** The 30-day tokens that older guides
describe were withdrawn to meet exchange and SEBI rules. A daily refresh cannot
be avoided, but it can be made fully hands-off — no browser, no typing.

Setup, once:

1. Log in at `web.dhan.co` → Profile → **DhanHQ Trading APIs**.
2. **Enable TOTP** on the account. When the QR code is shown, copy the **base32
   secret string** behind it, not just the scan. You need that raw secret.
   Scan it into your authenticator app as well, so you keep normal access.
3. Subscribe to the **Data API** if you have not. The trading API is free, but
   the option chain is a Data API and carries a fee (about ₹499 + taxes per 30
   days, auto-debited from the trading ledger). Confirm the current price in
   your account — this scanner cannot run without it.
4. Whitelist the **static IP** of the machine that will run this. Dhan allows an
   IP change only once every seven days, so point it at your Hetzner box, not
   your laptop.

**Easiest route: paste the daily token.** Press **Dhan** in the top bar, enter
your client id and today's access token from web.dhan.co, press **Use these**.
Dhan requires both on every request.

**A new token every 24 hours, by itself.** While the program is open it replaces the
token when under 30 minutes remain:

- With only a pasted token it asks Dhan to renew it. Dhan allows that only while the
  old token is alive, so the computer has to be awake at that moment, and the old
  token stops working in any other program that uses it.
- With your PIN and TOTP secret it logs in afresh, which also works after the old
  token has died, for example when the computer slept through the night.

Closing the program forgets everything, so either way you enter them once per start.
A login Dhan refuses is tried twice at most, then not again until you re-enter the
details: repeated wrong PINs lock the account.

**Credentials are never written to your computer.** They live in the running
process and nowhere else; closing the program forgets them. A pasted token used
to be saved to `~/.optionscan/.env`, where it took priority over everything else
and kept being sent after Dhan had expired it. **Forget** clears
everything held and deletes `~/.optionscan/.env` and `~/.dhan/token.json` if an
older version left them behind.

When Dhan refuses a login, the scanner drops that token, offers the credentials
panel straight from the error, and shows Dhan's own reply. Read it: an expired
token, a wrong client id and a missing Data API subscription all come back as a
refusal, and only the first is fixed by a new token.

Values are never sent back to the page; the panel only ever reports which fields
are held. Entering a new client id also drops any token derived from the
previous one.

Three things protect that pane, and all three matter because this app has no
login. It refuses any credentials request unless the server is bound to
localhost. It requires a per-process token that is embedded in the page, so a
website you happen to have open in another tab cannot drive the endpoint: a
browser will send cross-origin POSTs to `127.0.0.1` quite happily, and the
same-origin policy is what stops a foreign page reading the token. And the PIN,
secret and token fields are cleared from the page as soon as a save succeeds.

`optionscan-setup` still writes `~/.optionscan/.env` for an unattended or
scheduled run on a server, where there is no one to paste a token into a browser.
It is the one path that touches the disk, it is opt-in, and the UI never uses it.
On Windows the 0600 mode it applies is a no-op — NTFS inheritance applies
instead, so the file is readable by anything running as you. Prefer the paste.

Or set these by hand and never touch them again:

```bash
export DHAN_CLIENT_ID=1000000001        # numeric client id
export DHAN_PIN=1234                    # your Dhan PIN
export DHAN_TOTP_SECRET=JBSWY3DP...     # the base32 secret from step 2
```

`optionscan/auth.py` generates the TOTP code locally with `pyotp`, calls
`POST auth.dhan.co/app/generateAccessToken`, and holds the token **in memory**
for the life of the process.

`DHAN_ACCESS_TOKEN`, which the paste box sets, is used first, until it is about to
run out.

**You do not need an API Key or a Redirect URL for this.** The API key is for
Dhan's browser OAuth flow, which this software does not use. If you generate one
anyway, the Redirect URL must be a complete URL with a scheme, no spaces and no
trailing slash. For this app that is `http://127.0.0.1:8000/dhan/callback`.
Leave Postback URL blank; it is for live order updates and Dhan ignores it when
it points at localhost.

**The security trade-off, stated plainly.** Client id + PIN + TOTP secret on one
machine is full account access, and it collapses your two factors into one.
Anyone who reads that machine can trade your account. Mitigate it: a dedicated
server you alone reach, the IP whitelist from step 4, file mode 0600, never in a
git repo, and a key rotation if the box is ever exposed. If you are not willing
to accept that, use the pasted-token route and accept the daily paste.

## 6. Proof

```bash
pytest tests/ -q        # 54 tests
```

The suite asserts, among others:

- Put-call parity to 1e-9; implied vol round-trips to 1e-6.
- Calibration recovers the forward to under 1 index point and the smile to
  0.005 vol points on a chain built from a known smile.
- The density integrates to 1 and its mean equals the forward exactly.
- The density reprices every quoted strike to under 0.5 index points.
- POP matches a 4,000,000-path Monte Carlo to 2e-3.
- Every generated candidate passes the bounded-loss test; naked shorts and
  short strangles are rejected.
- **Expected value is zero for ~50,000 structures under the risk-neutral
  measure**, and turns positive only when the variance risk premium is applied.
  Measured worst case 0.37% of margin against a ~2.2% edge.

Two bugs the suite caught, both of which would have corrupted the ranking
rather than crashing anything, and both of which have regression tests:

- **Date misalignment.** Premium received today was added to payoff received at
  expiry. Bias of `(1/DF - 1)` × premium, about 0.5% of premium, roughly 3% of
  margin. It scales with premium size, so it does not cancel in a ranking: it
  silently rewarded whichever structure traded the most premium.
- **Grid truncation.** The density grid was sized from the ATM vol, but index
  skew puts the put wing near 28% against an ATM 13%, so ±8 ATM sigma was under
  4 wing sigma. The left tail was clipped and renormalised away, under-pricing
  low strikes by over 11 index points and producing EV errors up to 25% of
  margin.

## 7. Known limits

- Hold-to-expiry only. No early exit, no gamma-scalping, no adjustment logic.
- Margin is estimated as the bought legs' premium, plus 2% of contract value for
  every short lot (3.5% on stocks), plus SPAN: the worst of NSE's 16 one-day price
  and volatility scenarios. On 88 hedged trades Dhan priced on 22 Dec 2026 the typical
  miss was 0.4% on spreads, condors and butterflies and 2.6% on backspreads, which can
  still be 10-20% out on a volatile or low-priced stock. Two extras are left out: the
  expiry-day margin on indices, and the delivery margin on stock options that are in
  the money near expiry (15% on the one case seen). Check the number in Dhan before sizing.
- Prices are only as good as the chain. A trade that would make money for free under
  the chain's own odds contains a price that is stale, and is dropped and counted. The
  page also says when the market is closed or when prices disagree with each other.
- NSE's holidays are listed in `optionscan/momentum.py` to the end of 2027. NSE
  publishes the next year every December. Special sessions such as Muhurat trading
  count as closed.
- `market.lot_size` is a config value. Verify it against the Dhan instrument
  master before going live; it has changed before.
- One expiry per run.
- The scanner ranks. It does not place orders, size positions, or manage them.
- The web UI is single-user and has no login. Keep it on localhost.
- The largest-move table assumes the local clock is IST, which is the same
  assumption `cli.year_fraction` already makes about expiry settlement at 15:30.
  Run it on a machine set to IST or the session minutes will be wrong.
- `momentum.gap_share` is a second thing to calibrate, alongside `model.vrp`.
  0.70 is a reasonable NIFTY starting point, not a measurement of your data.
