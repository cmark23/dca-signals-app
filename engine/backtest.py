#!/usr/bin/env python3
"""Backtest: would the DCA signals have beaten plain DCA?

Replays the market regime and the price-based asset score day by day over the last N years,
applies the same hysteresis and trim ladder as the live engine, and simulates the monthly
savings plan for each "buy" asset in settings.json.

Strategies (same assets, same dates, same prices in EUR):
  plain     - base amount every month
  signals   - amount x speed (Pause/Slow/Normal/Fast), trims executed
  no_trims  - amount x speed, trims never executed
Benchmark: the plain-DCA cash flows invested in the performance benchmark (Nasdaq-100).

Not replayable (no free history): EPS revisions, earnings drift, insider buying, news.
Those weights are dropped and the remaining price-based weights are rescaled.

  python engine/backtest.py --data-dir data [--years 10] [--demo]
Writes data/backtest.json.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ENGINE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(ENGINE_DIR))
import config as C       # noqa: E402
import perf as P         # noqa: E402
import signals as S      # noqa: E402

PRICE_COMPONENTS = ["trend", "momentum", "rel_strength", "macd"]
LEVELS = S.LEVELS


def r(x, nd=2):
    return None if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))) else round(float(x), nd)


# --------------------------------------------------------------------------- vectorised scores
def step_score(ratio, m):
    out = pd.Series(0.0, index=ratio.index)
    out[ratio <= m["vix_complacent"]] = -0.5
    out[ratio >= m["vix_elevated"]] = 0.5
    out[ratio >= m["vix_panic"]] = 1.0
    out[ratio.isna()] = np.nan
    return out


def breadth_series(closes: pd.DataFrame):
    c = closes.ffill()
    sma = c.rolling(200, min_periods=200).mean()
    ok = c.notna() & sma.notna()
    above = (c > sma) & ok
    n = ok.sum(axis=1)
    return (above.sum(axis=1) / n * 100).where(n >= 5)


def breadth_score(pct, m):
    out = pd.Series(0.0, index=pct.index)
    out[pct >= m["breadth_hot"]] = -0.5
    out[pct <= m["breadth_weak"]] = 0.5
    out[pct <= m["breadth_washout"]] = 1.0
    out[pct.isna()] = np.nan
    return out


def credit_proxy_score(hyg, ief, m):
    ratio = (hyg / ief).dropna()
    chg20 = ratio / ratio.shift(20) - 1
    dd = ratio / ratio.rolling(252, min_periods=126).max() - 1
    out = pd.Series(0.0, index=ratio.index)
    out[dd >= -0.005] = -0.3
    out[(dd <= -m.get("proxy_stress_dd", 0.06)) & (chg20 > 0)] = 1.0
    out[chg20 <= -m.get("proxy_falling_pct", 0.025)] = -1.0
    out[chg20.isna() | dd.isna()] = np.nan
    return out


def wavg(parts: dict, weights: dict):
    num = None
    den = None
    for k, s in parts.items():
        w = weights.get(k, 0)
        if not w:
            continue
        avail = s.notna().astype(float) * w
        v = s.fillna(0) * w
        num = v if num is None else num.add(v, fill_value=0)
        den = avail if den is None else den.add(avail, fill_value=0)
    total = sum(w for k, w in weights.items() if w and k in parts)
    score = num / den.replace(0, np.nan)
    coverage = den / total if total else den * 0
    return score, coverage


def asset_scores(c: pd.Series, bench: pd.Series | None, s, k=1.0):
    W = lambda n: int(round(n * k))  # noqa: E731
    sma200 = c.rolling(W(200)).mean()
    slope = sma200 / sma200.shift(W(21)) - 1
    above = c > sma200
    trend = pd.Series(np.where(above & (slope > 0), 1.0, np.where(above, 0.3, np.where(slope > 0, -0.3, -1.0))),
                      index=c.index).where(sma200.notna() & slope.notna())
    mom = np.tanh((c.shift(W(21)) / c.shift(W(252)) - 1) / s["momentum_scale"])
    comps = {"trend": trend, "momentum": mom}
    if bench is not None:
        b = bench.reindex(c.index).ffill(limit=5)
        rs = (c / c.shift(W(126))) - (b / b.shift(W(126)))
        comps["rel_strength"] = np.tanh(rs / s["rs_scale"])
    macd = c.ewm(span=12, adjust=False).mean() - c.ewm(span=26, adjust=False).mean()
    hist = macd - macd.ewm(span=9, adjust=False).mean()
    up = hist > hist.shift(1)
    comps["macd"] = pd.Series(np.where(hist > 0, np.where(up, 1.0, 0.3), np.where(up, -0.3, -1.0)),
                              index=c.index).where(hist.notna() & hist.shift(1).notna())
    extension = c / sma200 - 1
    return comps, extension


# --------------------------------------------------------------------------- simulation
def simulate(a, cfg, c_eur, comps, ext, mkt_regime, years_start, exec_day):
    s = cfg["stock"]
    weights = {kk: v for kk, v in s["weights"].items() if kk in PRICE_COMPONENTS}
    score, cov = wavg(comps, weights)
    score = score.where(cov >= s["min_coverage"])
    ladder = sorted(cfg["trim"]["ladder"], key=lambda x: x["extension"])
    speeds = cfg["speeds"]
    trims_on = a.get("trim", True) is not False
    confirm = cfg["hysteresis"]["confirm_days"]

    idx = c_eur.dropna().index
    idx = idx[idx >= years_start]
    if len(idx) < 30:
        return None
    reg = mkt_regime.reindex(idx).ffill().fillna("Normal")
    sc, ex = score.reindex(idx), ext.reindex(idx)

    # daily proposed state -> confirmed state with hysteresis (as in the live engine)
    confirmed, pending, pcount = None, None, 0
    states = []
    for d in idx:
        e = ex.loc[d]
        trim = None
        if trims_on and pd.notna(e):
            for step in ladder:
                if e >= step["extension"]:
                    trim = step
        if trim:
            prop = trim["label"]
        else:
            lvl = LEVELS.index(reg.loc[d])
            v = sc.loc[d]
            if pd.isna(v):
                lvl = min(lvl, 2)
            elif v >= s["strong_threshold"]:
                lvl += 1
            elif v <= s["weak_threshold"]:
                lvl -= 1
            prop = LEVELS[max(0, min(3, lvl))]
        if confirmed is None:
            confirmed = prop
        elif prop == confirmed:
            pending, pcount = None, 0
        else:
            pcount = pcount + 1 if prop == pending else 1
            pending = prop
            if pcount >= confirm:
                confirmed, pending, pcount = prop, None, 0
        states.append(confirmed)
    st = pd.Series(states, index=idx)

    # monthly execution dates: first trading day on/after the broker's execution day
    months = pd.period_range(idx[0], idx[-1], freq="M")
    exe = []
    for mth in months:
        target = pd.Timestamp(mth.year, mth.month, min(exec_day, 28))
        j = idx.searchsorted(target)
        if j < len(idx) and idx[j].month == mth.month:
            exe.append(idx[j])
    exe = pd.DatetimeIndex(exe)

    base = float(a.get("amount") or 50)
    px = c_eur.reindex(idx).ffill()
    res = {}
    for name in ("plain", "signals", "no_trims"):
        shares, cash_out, invested = 0.0, 0.0, 0.0
        flows, sh_series, cash_series = [], pd.Series(0.0, index=idx), pd.Series(0.0, index=idx)
        n_trims, speed_count = 0, {}
        labels = [x["label"] for x in ladder]
        top_level = -1                      # highest trim rung already sold in the current overheated phase
        exe_set = set(exe)
        for d in idx:
            state = st.loc[d]
            if str(state) in labels:
                lvl = labels.index(state)
                # trims: only when a higher rung of the ladder is reached
                if name == "signals" and lvl > top_level and shares > 0:
                    pct = ladder[lvl]["pct"] / 100
                    sold = shares * pct
                    shares -= sold
                    proceeds = sold * px.loc[d]
                    cash_out += proceeds          # kept as cash: stays inside the final value
                    n_trims += 1
                top_level = max(top_level, lvl)
            else:
                top_level = -1
            if d in exe_set:
                if name == "plain":
                    amt = base
                else:
                    amt = base * speeds.get(state, 0 if str(state).startswith("Trim") else 1)
                    if name == "no_trims" and str(state).startswith("Trim"):
                        amt = base * speeds.get("Normal", 1)   # never trims -> keep buying normally
                speed_count[state] = speed_count.get(state, 0) + 1
                if amt > 0:
                    shares += amt / px.loc[d]
                    invested += amt
                    flows.append((d, -amt))
            sh_series.loc[d] = shares
            cash_series.loc[d] = cash_out
        value = sh_series * px + cash_series
        final = float(value.iloc[-1])
        inv_series = pd.Series(0.0, index=idx)
        for d, f in flows:
            if f < 0:
                inv_series.loc[d] += -f
        inv_cum = inv_series.cumsum()
        gain = value - inv_cum
        peak = value.cummax()
        dd = float((value / peak - 1).min()) if len(value) else None
        x = P.xirr(flows + [(idx[-1], final)])
        res[name] = {"invested": r(invested), "final_value": r(final), "trim_cash": r(cash_out),
                     "profit": r(final - invested), "multiple": r(final / invested, 3) if invested else None,
                     "xirr": r(x, 4), "max_drawdown": r(dd, 4), "trims": n_trims,
                     "avg_cost": r(invested / shares, 4) if shares else None, "months": speed_count,
                     "_value": value, "_invested": inv_cum}
    return res, st, exe


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default="data")
    ap.add_argument("--years", type=float, default=10)
    ap.add_argument("--demo", action="store_true")
    a = ap.parse_args()
    data = Path(a.data_dir)
    cfg, _ = C.migrate(json.loads((data / "settings.json").read_text(encoding="utf-8")))
    m = cfg["market"]
    src = S.DemoData(periods=int(a.years * 260 + 400)) if a.demo else S.LiveData()
    assets = [x for x in cfg["assets"] if x["mode"] == "buy"]
    perf_b = cfg["performance"]["benchmark"]["symbol"]
    start_dl = (pd.Timestamp.today() - pd.Timedelta(days=int((a.years + 1.3) * 365))).strftime("%Y-%m-%d")
    syms = [x["symbol"] for x in assets]
    benches = sorted({C.asset_benchmark(x) for x in assets} - {None})
    cur = {sym: (S.safe(lambda: src.currency(sym)) or "USD") for sym in set(syms) | {perf_b}}
    fx_pairs = sorted({f"EUR{S.fx_currency(c)[0]}=X" for c in cur.values() if S.fx_currency(c)[0] != "EUR"})
    S.log(f"Backtest {a.years:g}y · downloading …")
    df = src.closes(syms + benches + [perf_b, "^VIX", "^VIX3M", "HYG", "IEF"] + S.SECTOR_ETFS + fx_pairs, start=start_dl)
    px = {c: df[c].dropna() for c in df.columns if df[c].notna().any()}
    fx = {p[3:6]: px[p] for p in fx_pairs if p in px}

    # ---- market regime history
    comp = {}
    if "^VIX" in px and "^VIX3M" in px:
        pair = pd.concat([px["^VIX"], px["^VIX3M"]], axis=1).dropna()
        comp["vix_term"] = step_score(pair.iloc[:, 0] / pair.iloc[:, 1], m)
    sect = pd.DataFrame({k: px[k] for k in S.SECTOR_ETFS if k in px})
    if not sect.empty:
        comp["breadth"] = breadth_score(breadth_series(sect), m)
    if "HYG" in px and "IEF" in px:
        comp["credit"] = credit_proxy_score(px["HYG"], px["IEF"], m)
    mscore, _ = wavg(comp, m["weights"])
    regime = pd.Series(np.where(mscore >= m["fast_threshold"], "Fast", np.where(mscore <= m["slow_threshold"], "Slow", "Normal")),
                       index=mscore.index).where(mscore.notna(), "Normal")

    years_start = pd.Timestamp.today().normalize() - pd.Timedelta(days=int(a.years * 365))
    out_assets, series = [], {}
    totals = {k: {"invested": 0.0, "final_value": 0.0} for k in ("plain", "signals", "no_trims")}
    flows_all = {k: [] for k in totals}
    for x in assets:
        sym = x["symbol"]
        if sym not in px:
            out_assets.append({"symbol": sym, "skipped": "no price history"})
            continue
        c_native = px[sym]
        k = 365 / 252 if x["type"] == "crypto" else 1.0
        comps, ext = asset_scores(c_native, px.get(C.asset_benchmark(x)), cfg["stock"], k)
        c_eur = S.to_eur(c_native, cur.get(sym), fx)
        exec_day = int(cfg["brokers"].get(x["broker"], {}).get("execution_day", 1))
        first_ok = c_native.index[min(len(c_native) - 1, int(260 * k))]   # need ~1y for 200-day + momentum
        res = simulate(x, cfg, c_eur, comps, ext, regime, max(years_start, first_ok), exec_day)
        if res is None:
            out_assets.append({"symbol": sym, "skipped": "history too short"})
            continue
        rr, st, exe = res
        start = exe[0] if len(exe) else st.index[0]
        row = {"symbol": sym, "name": x.get("name") or sym, "start": start.strftime("%Y-%m-%d"),
               "months_tested": len(exe), "trim_enabled": x.get("trim", True) is not False}
        for name, v in rr.items():
            row[name] = {kk: vv for kk, vv in v.items() if not kk.startswith("_")}
            totals[name]["invested"] += v["invested"] or 0
            totals[name]["final_value"] += v["final_value"] or 0
            series.setdefault(name, []).append(v["_value"])
            series.setdefault(name + "_inv", []).append(v["_invested"])
        out_assets.append(row)

    # ---- combined portfolio + benchmark with the plain-DCA cash flows
    combined = {}
    for name in ("plain", "signals", "no_trims"):
        if name in series:
            combined[name] = pd.concat(series[name], axis=1).ffill().fillna(0).sum(axis=1)
            combined[name + "_inv"] = pd.concat(series[name + "_inv"], axis=1).ffill().fillna(0).sum(axis=1)
    bench_res = None
    if "plain" in combined and perf_b in px:
        b = S.to_eur(px[perf_b], cur.get(perf_b), fx)
        inv = combined["plain_inv"]
        b = b.reindex(inv.index).ffill().bfill()
        units = (inv.diff().fillna(inv.iloc[0]) / b).cumsum()
        bval = units * b
        combined["benchmark"] = bval
        bflows = [(d, -float(v)) for d, v in inv.diff().fillna(inv.iloc[0]).items() if v > 0]
        bench_res = {"name": cfg["performance"]["benchmark"]["name"], "invested": r(inv.iloc[-1]),
                     "final_value": r(bval.iloc[-1]), "xirr": r(P.xirr(bflows + [(inv.index[-1], float(bval.iloc[-1]))]), 4),
                     "max_drawdown": r(float((bval / bval.cummax() - 1).min()), 4)}

    def summary(name):
        if name not in combined:
            return None
        v = combined[name]
        t = totals[name]
        return {"invested": r(t["invested"]), "final_value": r(t["final_value"]), "profit": r(t["final_value"] - t["invested"]),
                "multiple": r(t["final_value"] / t["invested"], 3) if t["invested"] else None,
                "max_drawdown": r(float((v / v.cummax() - 1).min()), 4)}

    # portfolio-level XIRR from the per-asset cash flows (reconstructed from invested series)
    def portfolio_xirr(name):
        if name not in combined:
            return None
        inv = combined[name + "_inv"]
        d_inv = inv.diff().fillna(inv.iloc[0])
        fl = [(d, -float(v)) for d, v in d_inv.items() if v > 0]
        # trim proceeds stay inside value as cash, so the final value covers them
        return r(P.xirr(fl + [(inv.index[-1], float(combined[name].iloc[-1]))]), 4)

    summ = {name: summary(name) for name in ("plain", "signals", "no_trims")}
    for name in summ:
        if summ[name]:
            summ[name]["xirr"] = portfolio_xirr(name)

    sel = None
    if combined:
        idx = combined[next(iter(k for k in combined if not k.endswith("_inv")))].index
        step = max(1, len(idx) // 400)
        sel = idx[::step].append(idx[-1:]).unique()
    chart = {"dates": [d.strftime("%Y-%m-%d") for d in sel]} if sel is not None else {}
    for k2 in ("plain", "signals", "no_trims", "benchmark", "plain_inv", "signals_inv"):
        if k2 in combined:
            chart[k2] = [r(v) for v in combined[k2].reindex(sel).ffill()]

    out = {"generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "demo": a.demo,
           "years": a.years, "engine_version": S.ENGINE_VERSION,
           "summary": summ, "benchmark": bench_res, "assets": out_assets, "chart": chart,
           "notes": ["Price and market signals only: EPS revisions, earnings drift, insider buying and news have no free history and are excluded (weights rescaled).",
                     "Breadth uses 11 sector ETFs instead of all S&P 500 members; credit uses the HYG/IEF proxy.",
                     "Trims are executed at the close of the day a trim level is confirmed; proceeds are kept as cash.",
                     "Each asset starts once ~1 year of history exists (needed for the 200-day average and momentum).",
                     "Past results do not predict future returns."]}
    (data / "backtest.json").write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    sp = summ.get("signals") or {}
    pl = summ.get("plain") or {}
    S.log(f"Backtest done: signals xirr {sp.get('xirr')} vs plain {pl.get('xirr')}")


if __name__ == "__main__":
    main()
