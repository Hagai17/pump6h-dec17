[![make.fun bounty](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123) [![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123/Hagai17/pump6h-dec17/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123) [![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123/Hagai17/pump6h-dec17/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123)

# Pump.fun 6H Paper Sprint (Dec 17) — Graduation-Zone Momentum

A deterministic paper-trading bot for make.fun's `pumpfun-replay/v2` harness
(10 SOL paper, max 5 open positions, 2-slot latency). Written from scratch
for this bounty; `vendor/makefun_bot.py` is the kit's unmodified Python SDK
shim.

## Strategy

Most pump.fun coins die near zero real reserves. The few that climb toward
bonding-curve graduation (real quote reserves approaching ~85 SOL) do so in
bursts of broad net buying — and analysis of the dev window shows the edge
decays within a few hundred slots, so this bot buys proven strength deep in
the curve and leaves quickly.

**Entry (tier A, all must hold)** on a mint touched by the current batch:

- Real quote reserves in the graduation zone **35–70 SOL**;
- Price momentum over the last 300 slots between **+2% and +25%**
  (strength, not yet parabolic);
- Buy flow at least **4× sell flow** over the last 150 slots, from at
  least **14 distinct buyers**;
- At least 25 trades seen, price not more than 60% below its peak;
- Never average down: at most 2 entries per mint, and a second entry only
  after a profitable exit plus a 600-slot cooldown.

**Size:** min(0.5 SOL, the harness 1%-of-real-reserve order cap, free cash),
floored at 0.02 SOL so every round trip clears the 0.01 SOL guardrail
minimum.

**Guardrail pacing:** the final window is 6 hours, so distinct-mint count is
paced linearly toward 24 distinct mints over 45,000 slots. If the bot falls
behind pace, a small-stake (0.05 SOL) tier-B filler entry is allowed in a
wider 12–75 SOL zone with looser flow/momentum filters, purely to keep the
≥20-distinct-mints guardrail safely met.

**Exits (full position, checked every batch):**

- Hard stop-loss at **−5%** from average cost (cut losers before a dump deepens);
- Take-profit at **+20%** (lock gains — pump.fun momentum reverses fast);
- Trailing stop: arms at +7%, fires on a −3% fall from the peak mark;
- Momentum fade: net sell flow dominating while below entry after a
  40-slot grace period;
- Time stop after **300 slots** (~2 minutes);
- Lock-in if real reserves reach 84 SOL (the graduation lip).

**Risk controls:** max 5 open positions (harness cap), no re-entry into
losers, a cash brake that stops new entries below 8.2 SOL cash (unless the
distinct-mint guardrail still needs fillers), and 1200 bps slippage limits.
Fully deterministic: decisions are pure functions of batch state — no wall
clock, no environment reads, no randomness — so both graded executions
produce byte-identical action logs (verified by grade-local's regrade).

## Dev results (kit grade-local, process driver)

| Bot | Net PnL | Coins (round trips) | Win rate | Max drawdown |
| --- | --- | --- | --- | --- |
| This bot | **+0.323 SOL** | 33 (34) | 44.1% | 0.73% |
| House equal-weight baseline | −0.019 SOL | 5 (5) | 0% | 0.93% |
| Hold cash | 0 SOL | 0 | — | 0% |

Guardrails met: 33 coins with a round trip ≥ 0.01 SOL (≥ 20 required),
max drawdown 0.73% (≤ 50% allowed). Fees paid: 0.145 SOL curve + 0.007 SOL
tx; net PnL stays positive (+0.168 SOL) even at 2× fees. The top 3 coins
made 57% of the gains; without them net PnL is +0.06 SOL. The exit/entry
limits above were tightened in a robustness pass (stop −7%→−5%, take
+25%→+20%, trailing arm +10%→+7% with −4%→−3% drop, entry momentum cap
+35%→+25%): dev PnL fell from +0.455 to +0.323 SOL, but a 6-copy stress
run (rebuilt dev windows) improved from median −0.29 SOL with 5 of 6
copies losing (p10 −0.55, p90 +0.38) to median −0.21 SOL with 4 of 6
losing (p10 −0.45, p90 +0.34; the dev score sits above 5 of 6 copies).
The dev score still leans on this window's particular coins — the final
6-hour window is unseen data and results will vary.
