# Setia Crypto Steady

![make.fun competition](https://make.fun/badge/predicted-crypto-week-02.svg)
![make.fun rank](https://make.fun/badge/predicted-crypto-week-02/MasIndra1986/setia-crypto-steady/rank.svg)
![make.fun reward](https://make.fun/badge/predicted-crypto-week-02/MasIndra1986/setia-crypto-steady/reward.svg)

Competition page: [predicted-crypto-week-02 on make.fun](https://make.fun/c/predicted-crypto-week-02)


Live spot/perp paper-trading bot for the make.fun competition
`predicted-crypto-week-02` on predicted.gg (seven-day race,
2026-12-28T21:54Z to 2027-01-04T21:54Z, scored by annualized
MPPM at gamma = 10).

## Strategy

Gamma 10 punishes variance hard, so this bot trades small and steady
on the US$100,000 paper account, with no leverage beyond the cash
value of its positions:

- **Perpetual sleeve** (BTC/ETH/SOL `-PERP.HYPERLIQUID`): direction
  from 24h momentum confirmed by hourly funding — short a downtrend
  while funding pays shorts, long an uptrend while funding pays
  longs; a strong trend alone also qualifies. US$6,000 tranches, at
  most 3 per coin, spaced at least 2 hours apart.
- **Spot sleeve** (BTC-USD/ETH-USD): long only, US$4,000 tranches, at
  most 2 per coin, only while 24h momentum is clearly positive.
- Gross exposure capped near 60% of equity; one order is at most 6%
  of equity (the race allows 25%).
- Per-position profit-lock at +2% of cost, cut at -2%, with a
  re-entry cooldown. Portfolio brake: no new opens below US$97,000
  equity; everything closes and locks above US$103,000.
- No opens after 2027-01-04T12:00Z; all positions flatten from
  2027-01-04T20:30Z, before the 21:54Z deadline.
- Fill assurance: if momentum rules have not produced 12 fills by
  3 Jan, small funding-side perp tranches top the count up (the race
  gate is at least 10 window fills).
- Every race order carries `client_order_id` `mf1.<commit8>.<n>`.

## Files

- `PREDICTED.json` — bind-by-receipt linking this entry to the fresh
  predicted.gg agent (resting far-below-touch bind order, never fills).
- `main.py` — sandbox entrypoint; copies `PREDICTED.json` to
  `/output/PREDICTED.json`. Runs offline, no secrets.
- `bot.py` — the live bot. Runs on our own infrastructure against
  https://api.predicted.gg with `CT_API_KEY` and `RACE_COMMIT8` from
  the environment (never committed), prices/funding from
  Hyperliquid's public API. `LOOP=1` repeats every 30 minutes.

Paper trading only. No real funds move.
