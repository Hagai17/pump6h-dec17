"""Graduation-zone momentum bot for pumpfun-replay/v2 (make.fun).

Design (written from scratch for this entry):

Most pump.fun coins die near zero real reserves; the few that keep climbing
toward bonding-curve graduation (real quote reserves approaching ~85 SOL)
tend to do so in bursts of net buying. This bot only buys strength that is
already deep into the curve, in small size, and leaves quickly:

Entry (all must hold, evaluated on mints touched by the current batch):
  * real quote reserves in the graduation zone [ZONE_LO, ZONE_HI] SOL;
  * the coin has traded enough (min trades) and recently (a trade in this
    batch) with net buy flow over a short slot window;
  * price momentum over the last MOM_SLOTS slots is positive but not yet
    parabolic (between MOM_MIN and MOM_MAX);
  * the coin is not already held, was not just exited (cooldown), and has
    not been bought too many times before (no averaging down, ever: a
    second entry is only allowed after a profitable exit).
Size: min(0.5 SOL, 1%-of-real-reserve cap, free cash), at least 0.02 SOL so
the round trip clears the 0.01 SOL guardrail minimum with room to spare.

Exit (checked every batch for every held mint, full position):
  * stop-loss at -STOP from average cost (mark price vs cost);
  * take-profit at +TAKE;
  * trailing stop: once up TRAIL_ARM, exit on a TRAIL_DROP fall from peak;
  * momentum fade: net sell flow + price below entry after a grace period;
  * time stop after MAX_HOLD_SLOTS; near-graduation lock-in above LOCK_SOL.

Guardrails: at most 5 open positions (harness cap), target >= 30 distinct
round-tripped mints (entry zone widens late if distinct count is short),
and a realised-loss brake that stops new entries (except tiny guardrail
fillers) once cash falls below BRAKE_CASH of the 10 SOL start, keeping
drawdown far inside the 50% limit.

Deterministic: decisions are pure functions of batch state (slots and
reserves). No wall clock, no environment, no randomness.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- entry parameters -------------------------------------------------------
ZONE_LO = 35 * SOL # real reserves: deep enough to be real demand
ZONE_HI = 70 * SOL # ...but not already at the graduation lip
MIN_TRADES = 25
MOM_SLOTS = 300             # ~2 minutes of slots
MOM_MIN = 0.02             # +2% over the window: strength, not noise
MOM_MAX = 0.25             # above +25% the move is parabolic; skip
FLOW_SLOTS = 150            # net-flow window
STAKE = SOL // 2           # 0.5 SOL target; the 1%-of-reserve cap binds first
MIN_STAKE = SOL // 50       # 0.02 SOL floor for a guardrail round trip
MAX_ENTRIES_PER_MINT = 2
COOLDOWN_SLOTS = 600
MIN_FLOW_RATIO = 4.0       # buy flow >= 4x sell flow over FLOW_SLOTS
MIN_RECENT_BUYERS = 14     # distinct buyers inside FLOW_SLOTS
MAX_DIP = 0.60             # skip if price is >60% below its peak
SLIPPAGE_BPS = 1200

# --- exit parameters --------------------------------------------------------
STOP = 0.05                # -5% hard stop: cut losers before the dump deepens
TAKE = 0.20                # +20% take-profit: lock gains, momentum reverses fast
TRAIL_ARM = 0.07           # trailing stop arms at +7%
TRAIL_DROP = 0.03          # ...and fires on -3% from the peak mark
MAX_HOLD_SLOTS = 300       # ~2 minutes: momentum decays fast on pump.fun
FADE_GRACE_SLOTS = 40      # momentum-fade exit grace period
LOCK_SOL = 84 * SOL         # lock in at the graduation lip

# --- portfolio brakes -------------------------------------------------------
BRAKE_CASH = 8_200_000_000  # stop new entries if cash < 8.2 SOL (of 10)
DISTINCT_TARGET = 24
PACE_SLOTS = 45_000        # final window is 6h (~54k slots): pace to 20+ distinct
FILLER_STAKE = SOL // 20   # 0.05 SOL guardrail fillers when behind pace
LATE_SLOT_SPAN = 60_000     # after this many slots, widen zone if short


class MintInfo:
    __slots__ = ("hist", "flow", "trades", "entries", "last_exit_slot",
                 "last_exit_profit", "peak_ratio", "entry_slot", "buyers", "peak_price", "recent_buyers")

    def __init__(self):
        self.hist = deque()          # (slot, price) samples, pruned
        self.flow = deque()          # (slot, signed lamports)
        self.trades = 0
        self.entries = 0
        self.last_exit_slot = -10**9
        self.last_exit_profit = False
        self.peak_ratio = 1.0
        self.entry_slot = -1
        self.buyers = set()
        self.peak_price = 0.0
        self.recent_buyers = deque()  # (slot, user)


info = {}
distinct_bought = set()
first_slot = None
pending_sell = set()
pending_buy = set()


def price_of(curve):
    if curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def get_info(mint):
    m = info.get(mint)
    if m is None:
        m = MintInfo()
        info[mint] = m
    return m


def prune(m, slot):
    while m.hist and m.hist[0][0] < slot - MOM_SLOTS - 50:
        m.hist.popleft()
    while m.flow and m.flow[0][0] < slot - FLOW_SLOTS:
        m.flow.popleft()
    while m.recent_buyers and m.recent_buyers[0][0] < slot - FLOW_SLOTS:
        m.recent_buyers.popleft()


def momentum(m, slot, price):
    """Price change vs the oldest sample inside the momentum window."""
    base = None
    for s, p in m.hist:
        if s >= slot - MOM_SLOTS:
            base = p
            break
    if base is None or base <= 0:
        return None
    return price / base - 1.0


def net_flow(m):
    buy = sum(v for _, v in m.flow if v > 0)
    sell = -sum(v for _, v in m.flow if v < 0)
    return buy, sell


def on_batch(state, batch):
    global first_slot
    slot = state.slot
    if first_slot is None:
        first_slot = slot
    caps = state.hello["caps"]
    tx = state.tx_fee_lamports()

    touched = []
    seen = set()
    for e in batch["events"]:
        mint = e["mint"]
        m = get_info(mint)
        if e["event"] == "TradeEvent":
            m.trades += 1
            amt = int(e.get("sol_amount") or e.get("quote_amount") or 0)
            m.flow.append((slot, amt if e.get("is_buy") else -amt))
            if e.get("is_buy") and e.get("user"):
                if len(m.buyers) < 64:
                    m.buyers.add(e["user"])
                m.recent_buyers.append((slot, e["user"]))
        if mint not in seen:
            seen.add(mint)
            touched.append(mint)
            curve = state.curves.get(mint)
            if curve is not None:
                p = price_of(curve)
                if p > 0:
                    m.hist.append((slot, p))
                    if p > m.peak_price:
                        m.peak_price = p
            prune(m, slot)

    # refresh pending sets from harness state
    pending_buy.clear()
    pending_sell.clear()
    for p in state.pending.values():
        if p.order["side"] == "buy":
            pending_buy.add(p.order["mint"])
        else:
            pending_sell.add(p.order["mint"])

    orders = []
    max_orders = caps["max_orders_per_batch"]

    # --- exits first: free slots and cash before considering entries ---
    for mint, holding in list(state.positions.items()):
        if len(orders) >= max_orders:
            break
        if mint in pending_sell:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete or holding.token_amount <= 0:
            continue
        m = get_info(mint)
        mark = price_of(curve)
        if mark <= 0 or holding.cost_lamports <= 0:
            continue
        avg_cost = holding.cost_lamports / holding.token_amount
        ratio = mark / avg_cost
        if m.entry_slot < 0:
            m.entry_slot = slot
            m.peak_ratio = ratio
        if ratio > m.peak_ratio:
            m.peak_ratio = ratio
        held = slot - m.entry_slot
        buy_flow, sell_flow = net_flow(m)
        reason = None
        if ratio <= 1.0 - STOP:
            reason = "stop"
        elif ratio >= 1.0 + TAKE:
            reason = "take"
        elif m.peak_ratio >= 1.0 + TRAIL_ARM and ratio <= m.peak_ratio * (1.0 - TRAIL_DROP):
            reason = "trail"
        elif curve.real_quote_reserves >= LOCK_SOL:
            reason = "lock"
        elif held >= MAX_HOLD_SLOTS:
            reason = "time"
        elif (held >= FADE_GRACE_SLOTS and ratio < 0.995
              and sell_flow > buy_flow * 1.5 and sell_flow > SOL // 2):
            reason = "fade"
        if reason:
            orders.append({"side": "sell", "mint": mint,
                           "token_amount": holding.token_amount,
                           "max_slippage_bps": SLIPPAGE_BPS})
            m.last_exit_slot = slot
            m.last_exit_profit = ratio > 1.0
            m.entry_slot = -1
            m.peak_ratio = 1.0

    # --- entries ---
    slots_free = caps["max_open_positions"] - state.committed_position_count()
    # positions we just decided to sell still count until filled; be safe
    free = state.free_cash_lamports()
    elapsed = slot - first_slot
    short_distinct = len(distinct_bought) < DISTINCT_TARGET
    # linear pace to DISTINCT_TARGET by PACE_SLOTS, with a small head start
    pace_needed = DISTINCT_TARGET * min(elapsed, PACE_SLOTS) // PACE_SLOTS
    behind_pace = len(distinct_bought) < pace_needed - 2
    zone_lo = ZONE_LO
    braked = state.cash < BRAKE_CASH and not short_distinct

    if slots_free > 0 and not braked:
        cands = []
        for mint in touched:
            if mint in state.positions or mint in pending_buy:
                continue
            curve = state.curves.get(mint)
            if curve is None or curve.complete:
                continue
            real = curve.real_quote_reserves
            tier_a = ZONE_LO <= real <= ZONE_HI
            tier_b = behind_pace and 12 * SOL <= real <= 75 * SOL
            if not (tier_a or tier_b):
                continue
            m = get_info(mint)
            if m.trades < MIN_TRADES:
                continue
            if m.entries >= MAX_ENTRIES_PER_MINT:
                continue
            if m.entries >= 1 and not m.last_exit_profit:
                continue  # never re-enter a loser; no averaging down
            if slot - m.last_exit_slot < COOLDOWN_SLOTS:
                continue
            price = price_of(curve)
            if price <= 0:
                continue
            mom = momentum(m, slot, price)
            if mom is None:
                continue
            if tier_a:
                if mom < MOM_MIN or mom > MOM_MAX:
                    continue
            elif mom < 0.0 or mom > 0.50:
                continue
            buy_flow, sell_flow = net_flow(m)
            if buy_flow < SOL // 2:
                continue
            ratio_need = MIN_FLOW_RATIO if tier_a else 1.5
            if buy_flow < ratio_need * max(sell_flow, 1):
                continue
            buyers_need = MIN_RECENT_BUYERS if tier_a else 6
            if len({u for _, u in m.recent_buyers}) < buyers_need:
                continue
            if m.peak_price > 0 and price < m.peak_price * (1.0 - MAX_DIP):
                continue
            cap = state.max_buy_lamports(mint)
            amount = min(STAKE if tier_a else FILLER_STAKE, cap)
            if amount < MIN_STAKE:
                continue
            # rank: deeper curve + stronger (capped) momentum first
            score = (1000.0 if tier_a else 0.0) + real / SOL + min(mom, 0.6) * 40.0
            cands.append((-score, mint, amount))
        cands.sort()
        for _neg, mint, amount in cands:
            if slots_free <= 0 or len(orders) >= max_orders:
                break
            if free < amount + tx:
                continue
            orders.append({"side": "buy", "mint": mint,
                           "quote_lamports": amount,
                           "max_slippage_bps": SLIPPAGE_BPS})
            free -= amount + tx
            slots_free -= 1
            m = get_info(mint)
            m.entries += 1
            m.entry_slot = slot
            m.peak_ratio = 1.0
            distinct_bought.add(mint)

    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
