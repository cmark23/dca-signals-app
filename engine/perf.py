"""Portfolio performance from a transaction log.

Transactions (data/transactions.json) are EUR cash amounts:
  {"id", "date", "symbol", "isin", "name", "broker", "kind": buy|sell|dividend|fee,
   "shares", "amount" (EUR, positive; buys incl. fees), "fees", "source", "base_amount"}

Outputs current positions, XIRR and value history, plus two "what if" shadows:
  * benchmark  - the same cash flows invested in the Nasdaq-100 (EUR)
  * plain DCA  - signal-adjusted plan buys replaced by their base amount
"""
from __future__ import annotations

import math
from collections import defaultdict

import numpy as np
import pandas as pd


def xirr(flows):
    """flows: list of (Timestamp, amount); negative = money in, positive = money out/value."""
    flows = [(pd.Timestamp(d), float(a)) for d, a in flows if a]
    if len(flows) < 2 or all(a >= 0 for _, a in flows) or all(a <= 0 for _, a in flows):
        return None
    t0 = min(d for d, _ in flows)
    span = max((d - t0).days for d, _ in flows)
    if span < 30:
        return None   # annualising a few days is meaningless

    def npv(r):
        return sum(a / (1 + r) ** ((d - t0).days / 365.25) for d, a in flows)

    lo, hi = -0.99, 10.0
    flo, fhi = npv(lo), npv(hi)
    if math.isnan(flo) or math.isnan(fhi) or flo * fhi > 0:
        return None
    mid = 0.0
    for _ in range(200):
        mid = (lo + hi) / 2
        fm = npv(mid)
        if abs(fm) < 1e-6:
            break
        if flo * fm < 0:
            hi, fhi = mid, fm
        else:
            lo, flo = mid, fm
    return mid


def _r(x, nd=2):
    if x is None:
        return None
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) or math.isinf(f) else round(f, nd)


def normalize(transactions):
    """Clean rows; express all share counts in today's (post-split) units and drop split rows.

    Yahoo prices are split-adjusted. Broker exports usually already report pre-split buys in
    post-split units, so split rows are informational unless marked {"apply": true}; then a
    pre-split purchase of 1 share before a 3:1 split counts as 3 shares.
    Split rows: {"kind": "split", "ratio": new shares per old share, "apply": bool}.
    """
    out, splits = [], defaultdict(list)
    for t in transactions:
        if t.get("status") == "pending":
            continue
        kind = (t.get("kind") or "buy").lower()
        date = pd.Timestamp(t["date"]).normalize()
        if kind == "split":
            r = float(t.get("ratio") or 0)
            if r > 0 and t.get("symbol") and t.get("apply") is True:
                splits[t["symbol"]].append((date, r))
            continue
        out.append({**t, "kind": kind, "date": date,
                    "shares": float(t.get("shares") or 0), "amount": float(t.get("amount") or 0),
                    "fees": float(t.get("fees") or 0), "broker": t.get("broker") or "unknown"})
    for t in out:
        for d, r in splits.get(t["symbol"], []):
            if t["date"] < d:
                t["shares"] *= r
    return sorted(out, key=lambda x: x["date"])


def compute(transactions, prices_eur: dict, bench_eur: pd.Series | None, bench_name: str, today=None):
    """prices_eur: symbol -> daily EUR close Series (may be missing for some symbols)."""
    tx = normalize(transactions)
    today = pd.Timestamp(today or pd.Timestamp.today()).normalize()
    if not tx:
        return {"has_data": False, "benchmark_name": bench_name}

    # ---------------- positions (average-cost method), per symbol and per (symbol, broker)
    def empty():
        return {"shares": 0.0, "cost": 0.0, "realized": 0.0, "dividends": 0.0, "fees": 0.0,
                "bought": 0.0, "sold": 0.0, "flows": []}

    pos = defaultdict(empty)
    by_broker = defaultdict(empty)
    meta = {}
    for t in tx:
        sym = t["symbol"]
        meta.setdefault(sym, {"name": t.get("name") or sym, "isin": t.get("isin")})
        for p in (pos[sym], by_broker[(sym, t["broker"])]):
            if t["kind"] == "buy":
                p["shares"] += t["shares"]
                p["cost"] += t["amount"]
                p["bought"] += t["amount"]
                p["flows"].append((t["date"], -t["amount"]))
            elif t["kind"] == "sell":
                if p["shares"] > 1e-12:
                    avg = p["cost"] / p["shares"]
                    sold = min(t["shares"], p["shares"])
                    p["realized"] += t["amount"] - avg * sold
                    p["cost"] -= avg * sold
                    p["shares"] -= sold
                p["sold"] += t["amount"]
                p["flows"].append((t["date"], t["amount"]))
            elif t["kind"] == "dividend":
                p["dividends"] += t["amount"]
                p["flows"].append((t["date"], t["amount"]))
            elif t["kind"] == "fee":
                p["fees"] += t["amount"]
                p["flows"].append((t["date"], -t["amount"]))

    def last_price(sym):
        s = prices_eur.get(sym)
        if s is not None:
            s = s.dropna()
            s = s[s.index <= today]
            if len(s):
                return float(s.iloc[-1]), s.index[-1].strftime("%Y-%m-%d")
        # fall back to last transaction price
        for t in reversed(tx):
            if t["symbol"] == sym and t["shares"] > 0 and t["kind"] in ("buy", "sell"):
                return t["amount"] / t["shares"], None
        return None, None

    assets, flows_all = [], []
    tot = defaultdict(float)
    for sym, p in pos.items():
        price, price_date = last_price(sym)
        value = p["shares"] * price if price is not None and p["shares"] > 1e-9 else 0.0
        unreal = value - p["cost"]
        flows = p["flows"] + ([(today, value)] if value else [])
        flows_all += p["flows"]
        total_ret = unreal + p["realized"] + p["dividends"] - p["fees"]
        assets.append({
            "symbol": sym, "name": meta[sym]["name"], "isin": meta[sym]["isin"],
            "shares": _r(p["shares"], 6), "price_eur": _r(price, 4), "price_date": price_date,
            "value": _r(value), "cost_basis": _r(p["cost"]), "unrealized": _r(unreal),
            "unrealized_pct": _r(unreal / p["cost"], 4) if p["cost"] > 0 else None,
            "realized": _r(p["realized"]), "dividends": _r(p["dividends"]),
            "invested_net": _r(p["bought"] - p["sold"]), "total_return": _r(total_ret),
            "xirr": _r(xirr(flows), 4), "open": p["shares"] > 1e-9, "priced": prices_eur.get(sym) is not None,
            "brokers": sorted({b for (s, b) in by_broker if s == sym and by_broker[(s, b)]["shares"] > 1e-9}),
        })
        for k, v in (("value", value), ("cost", p["cost"]), ("unrealized", unreal), ("realized", p["realized"]),
                     ("dividends", p["dividends"]), ("fees", p["fees"]), ("bought", p["bought"]), ("sold", p["sold"])):
            tot[k] += v
    assets.sort(key=lambda a: -(a["value"] or 0))

    brokers = defaultdict(lambda: defaultdict(float))
    for (sym, b), p in by_broker.items():
        price, _ = last_price(sym)
        v = p["shares"] * price if price is not None and p["shares"] > 1e-9 else 0.0
        brokers[b]["value"] += v
        brokers[b]["cost"] += p["cost"]
        brokers[b]["realized"] += p["realized"]
        brokers[b]["dividends"] += p["dividends"]
    broker_list = [{"broker": b, "value": _r(d["value"]), "cost_basis": _r(d["cost"]),
                    "unrealized": _r(d["value"] - d["cost"]), "realized": _r(d["realized"]),
                    "dividends": _r(d["dividends"])} for b, d in brokers.items()]
    broker_list.sort(key=lambda x: -(x["value"] or 0))

    portfolio_xirr = xirr(flows_all + [(today, tot["value"])])

    # ---------------- daily history: value, net invested, shadows
    start = tx[0]["date"]
    idx = pd.bdate_range(start, today)
    value = pd.Series(0.0, index=idx)
    invested = pd.Series(0.0, index=idx)
    for sym in pos:
        s = prices_eur.get(sym)
        if s is None:
            continue
        px = s.reindex(idx.union(s.index)).sort_index().ffill().reindex(idx)
        d = pd.Series(0.0, index=idx)
        for t in tx:
            if t["symbol"] != sym or t["kind"] not in ("buy", "sell"):
                continue
            i = idx.searchsorted(t["date"])
            if i < len(idx):
                d.iloc[i] += t["shares"] if t["kind"] == "buy" else -t["shares"]
        value += (d.cumsum().clip(lower=0) * px).fillna(0)
    cash = pd.Series(0.0, index=idx)
    for t in tx:
        i = idx.searchsorted(t["date"])
        if i >= len(idx):
            continue
        if t["kind"] == "buy":
            cash.iloc[i] += t["amount"]
        elif t["kind"] == "sell":
            cash.iloc[i] -= t["amount"]
    invested = cash.cumsum()

    shadow = {}
    if bench_eur is not None and len(bench_eur.dropna()):
        b = bench_eur.reindex(idx.union(bench_eur.index)).sort_index().ffill().bfill().reindex(idx)
        units = (cash / b).cumsum()
        bval = units * b
        bflows = [(t["date"], -t["amount"] if t["kind"] == "buy" else t["amount"])
                  for t in tx if t["kind"] in ("buy", "sell")]
        shadow["benchmark"] = {"name": bench_name, "value": _r(bval.iloc[-1]),
                               "xirr": _r(xirr(bflows + [(today, float(bval.iloc[-1]))]), 4), "series": bval}

    plan_tx = [t for t in tx if t.get("source") == "plan" and t.get("base_amount") is not None]
    if plan_tx:
        # plain DCA: every plan buy replaced by its base amount at the same price
        extra_val = pd.Series(0.0, index=idx)
        extra_cash = 0.0
        pflows = []
        for t in tx:
            if t["kind"] not in ("buy", "sell"):
                continue
            amt = t["amount"]
            if t in plan_tx and t["shares"] > 0:
                base = float(t["base_amount"])
                ratio = base / amt if amt else 0
                diff_shares = t["shares"] * ratio - t["shares"]
                s = prices_eur.get(t["symbol"])
                if s is not None:
                    px = s.reindex(idx.union(s.index)).sort_index().ffill().reindex(idx)
                    i = idx.searchsorted(t["date"])
                    if i < len(idx):
                        dd = pd.Series(0.0, index=idx)
                        dd.iloc[i] = diff_shares
                        extra_val += (dd.cumsum() * px).fillna(0)
                extra_cash += base - amt
                amt = base
            pflows.append((t["date"], -amt if t["kind"] == "buy" else amt))
        pval = value + extra_val
        shadow["plain_dca"] = {"name": "Plain DCA (base amounts)", "value": _r(pval.iloc[-1]),
                               "invested_diff": _r(extra_cash),
                               "xirr": _r(xirr(pflows + [(today, float(pval.iloc[-1]))]), 4), "series": pval}

    step = 1 if len(idx) <= 400 else 5          # weekly points for long histories
    sel = idx[::step].append(idx[-1:]).unique()
    history = {"dates": [d.strftime("%Y-%m-%d") for d in sel],
               "value": [_r(v) for v in value.reindex(sel)],
               "invested": [_r(v) for v in invested.reindex(sel)]}
    for k, s in shadow.items():
        history[k] = [_r(v) for v in s.pop("series").reindex(sel)]

    return {
        "has_data": True, "as_of": today.strftime("%Y-%m-%d"), "benchmark_name": bench_name,
        "totals": {"value": _r(tot["value"]), "cost_basis": _r(tot["cost"]), "unrealized": _r(tot["unrealized"]),
                   "realized": _r(tot["realized"]), "dividends": _r(tot["dividends"]), "fees": _r(tot["fees"]),
                   "invested_net": _r(tot["bought"] - tot["sold"]),
                   "total_return": _r(tot["unrealized"] + tot["realized"] + tot["dividends"] - tot["fees"]),
                   "xirr": _r(portfolio_xirr, 4), "first_date": start.strftime("%Y-%m-%d"),
                   "n_transactions": len(tx)},
        "assets": assets, "brokers": broker_list, "shadows": shadow, "history": history,
        # rows marked statement_price=True (e.g. an insurer's own fund) are valued at their booking price on purpose
        "unpriced": sorted(s for s in pos if prices_eur.get(s) is None
                           and not any(t["symbol"] == s and t.get("statement_price") for t in tx)),
    }


def holdings(transactions):
    """symbol -> shares currently held (all brokers)."""
    h = defaultdict(float)
    for t in normalize(transactions):
        if t["kind"] == "buy":
            h[t["symbol"]] += t["shares"]
        elif t["kind"] == "sell":
            h[t["symbol"]] -= t["shares"]
    return {k: v for k, v in h.items() if v > 1e-9}
