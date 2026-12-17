#!/usr/bin/env python3
"""
DCA Signal Engine  (cmark23/dca-signal-engine)
=============================================
Runs once per US trading day from the user's data repo via the composite action.

  python engine/signals.py --data-dir data            # live run
  python engine/signals.py --data-dir /tmp/x --demo   # synthetic data, no network, no push
  python engine/signals.py --data-dir data --dry-run  # live data, no push, nothing written but signals

Files in --data-dir: settings.json (user), transactions.json (user + engine),
todo.json (engine + dashboard), state.json / signals.json / portfolio.json (engine).

Environment: NTFY_TOPIC, NTFY_TOKEN, NTFY_SERVER, DASHBOARD_URL, SEND_SUMMARY.
This is a decision-support tool, not investment advice.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import re
import sys
import time
import traceback
from io import StringIO
from pathlib import Path

import numpy as np
import pandas as pd

ENGINE_DIR = Path(__file__).resolve().parent
ROOT = ENGINE_DIR.parent
sys.path.insert(0, str(ENGINE_DIR))
import config as C          # noqa: E402
import perf as P            # noqa: E402
import todo as T            # noqa: E402

ENGINE_VERSION = (ROOT / "VERSION").read_text().strip() if (ROOT / "VERSION").exists() else "dev"

LEVELS = ["Pause", "Slow", "Normal", "Fast"]
CHART_DAYS = 260          # ~1 year of daily data in the dashboard charts
HISTORY_DAYS = 250        # how many daily decisions to keep in state.json
SECTOR_ETFS = ["XLB", "XLC", "XLE", "XLF", "XLI", "XLK", "XLP", "XLRE", "XLU", "XLV", "XLY"]


# --------------------------------------------------------------------------- helpers
def log(*a):
    print(*a, file=sys.stderr, flush=True)


def num(x, nd=6):
    """JSON-safe rounded float or None."""
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    if math.isnan(f) or math.isinf(f):
        return None
    return round(f, nd)


def squash(x, scale):
    """Map any real number smoothly into [-1, 1]."""
    if x is None or scale in (None, 0):
        return None
    return math.tanh(x / scale)


def safe(fn, default=None):
    try:
        return fn()
    except Exception as e:  # data sources are flaky - never crash on one field
        log(f"  ! {getattr(fn, '__name__', 'fetch')}: {type(e).__name__}: {e}")
        return default


def rel_change(now, before):
    if now is None or before is None or before == 0:
        return None
    return (now - before) / abs(before)


def series_to_list(s: pd.Series, nd=4):
    return [num(v, nd) for v in s.tolist()]


# --------------------------------------------------------------------------- data sources
class LiveData:
    """Free data sources: Yahoo Finance (yfinance), Wikipedia, FRED."""

    def __init__(self):
        import requests
        import yfinance as yf

        self.yf = yf
        self.requests = requests
        self.headers = {"User-Agent": "Mozilla/5.0 (dca-signal-tool; personal use)"}

    def closes(self, symbols, period="2y", start=None):
        symbols = list(dict.fromkeys(symbols))
        kw = {"start": start} if start else {"period": period}
        df = self.yf.download(symbols, auto_adjust=True, progress=False, threads=True, group_by="column", **kw)
        if df is None or df.empty:
            return pd.DataFrame()
        if isinstance(df.columns, pd.MultiIndex):
            c = df["Close"]
        else:
            c = df[["Close"]].rename(columns={"Close": symbols[0]})
        if isinstance(c, pd.Series):
            c = c.to_frame(symbols[0])
        c.index = pd.to_datetime(c.index)
        if c.index.tz is not None:
            c.index = c.index.tz_localize(None)
        return c.sort_index()

    def currency(self, sym):
        return self.yf.Ticker(sym).fast_info["currency"]

    def resolve_isin(self, isin, exclude=()):
        """ISIN -> Yahoo symbol with recent price data, preferring Xetra/Frankfurt EUR listings."""
        quotes = self.yf.Search(isin, max_results=15).quotes or []
        cands = [q.get("symbol") for q in quotes if q.get("symbol") and q.get("quoteType") in
                 ("EQUITY", "ETF", "MUTUALFUND", "CRYPTOCURRENCY", "INDEX", None)]
        order = {".DE": 0, ".F": 1, ".MI": 2, ".AS": 2, ".PA": 2, ".L": 3, ".SW": 3}
        cands = sorted(dict.fromkeys(c for c in cands if c not in exclude),
                       key=lambda c: order.get("." + c.split(".")[-1] if "." in c else "", 1.5))
        for c in cands[:8]:
            try:
                h = self.yf.Ticker(c).history(period="1mo")
                if h is not None and len(h.dropna(how="all")) >= 3:
                    return c
            except Exception:
                continue
        return None

    def _sp500_symbols(self):
        r = self.requests.get("https://en.wikipedia.org/wiki/List_of_S%26P_500_companies",
                              headers=self.headers, timeout=30)
        r.raise_for_status()
        table = pd.read_html(StringIO(r.text))[0]
        return [s.replace(".", "-") for s in table["Symbol"].astype(str)]

    def breadth(self, universe):
        if universe == "sp500":
            try:
                syms = self._sp500_symbols()
                frames = []
                for i in range(0, len(syms), 100):   # chunked to stay polite with Yahoo
                    frames.append(self.closes(syms[i:i + 100], period="1y"))
                    time.sleep(2)
                pct = pct_above_200(pd.concat(frames, axis=1))
                if pct is not None:
                    return pct, "S&P 500 members"
            except Exception as e:
                log("  ! S&P 500 breadth failed, falling back to sector ETFs:", e)
        return pct_above_200(self.closes(SECTOR_ETFS, period="1y")), "11 sector ETFs"

    def hy_oas(self):
        last = None
        for attempt in range(3):           # FRED is often slow from cloud runners
            try:
                r = self.requests.get("https://fred.stlouisfed.org/graph/fredgraph.csv?id=BAMLH0A0HYM2",
                                      headers=self.headers, timeout=(10, 75))
                r.raise_for_status()
                break
            except Exception as e:
                last = e
                log(f"  ! FRED attempt {attempt + 1} failed: {type(e).__name__}")
                time.sleep(5 * (attempt + 1))
        else:
            raise last
        df = pd.read_csv(StringIO(r.text))
        s = pd.to_numeric(df[df.columns[-1]], errors="coerce")
        s.index = pd.to_datetime(df[df.columns[0]])
        return s.dropna()

    def fundamentals(self, sym, scfg):
        t = self.yf.Ticker(sym)
        period = scfg.get("revision_period", "+1y")
        out = {}

        info = safe(lambda: t.info, {}) or {}
        out["name"] = info.get("shortName")
        out["fwd_pe"] = num(info.get("forwardPE"), 2)

        def revisions():
            row = t.eps_trend.loc[period]
            cur = float(row["current"])
            return {"eps_now": cur,
                    "chg30": rel_change(cur, float(row["30daysAgo"])),
                    "chg90": rel_change(cur, float(row["90daysAgo"]))}
        out["revisions"] = safe(revisions)

        def revision_counts():
            row = t.eps_revisions.loc[period]
            return {"up30": int(row.get("upLast30days", 0) or 0),
                    "down30": int(row.get("downLast30days", 0) or 0)}
        out["revision_counts"] = safe(revision_counts)

        def earnings():
            ed = t.get_earnings_dates(limit=12)
            ed = ed[ed["Reported EPS"].notna()].sort_index(ascending=False)
            now = pd.Timestamp.now(tz=ed.index.tz)
            ed = ed[ed.index <= now]
            if ed.empty:
                return None
            row, when = ed.iloc[0], ed.index[0]
            surprise = row.get("Surprise(%)")
            if surprise is None or pd.isna(surprise):
                est, rep = row.get("EPS Estimate"), row.get("Reported EPS")
                surprise = rel_change(rep, est) * 100 if est else None
            return {"date": when.strftime("%Y-%m-%d"), "days": int((now - when).days),
                    "surprise_pct": num(surprise, 2)}
        out["earnings"] = safe(earnings)

        def insiders():
            it = t.insider_transactions
            if it is None or it.empty:
                return {"buyers": 0, "names": []}
            date_col = next((c for c in it.columns if "date" in c.lower()), None)
            text = (it.get("Text", "").astype(str) + " " + it.get("Transaction", "").astype(str)).str.lower()
            buys = it[text.str.contains("purchase") | text.str.contains(r"\bbuy\b")]
            if date_col:
                cutoff = pd.Timestamp.now() - pd.Timedelta(days=scfg.get("insider_lookback_days", 90))
                buys = buys[pd.to_datetime(buys[date_col]) >= cutoff]
            names = sorted(set(buys.get("Insider", pd.Series(dtype=str)).astype(str)))
            return {"buyers": len(names), "names": names[:5]}
        out["insider"] = safe(insiders)

        out["news"] = safe(lambda: normalize_news(t.news), []) or []
        return out


def normalize_news(items):
    """yfinance has shipped two news formats - accept both."""
    out = []
    for it in items or []:
        c = it.get("content", it) or {}
        title = c.get("title")
        if not title:
            continue
        ts = None
        if c.get("pubDate") or c.get("displayTime"):
            ts = pd.Timestamp(c.get("pubDate") or c.get("displayTime"))
        elif it.get("providerPublishTime"):
            ts = pd.Timestamp(it["providerPublishTime"], unit="s")
        if ts is not None:
            ts = ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")
        url = ((c.get("canonicalUrl") or {}).get("url") or (c.get("clickThroughUrl") or {}).get("url")
               or it.get("link"))
        pub = (c.get("provider") or {}).get("displayName") or it.get("publisher")
        out.append({"title": title, "url": url, "publisher": pub,
                    "time": ts.isoformat() if ts is not None else None})
    return out


class DemoData:
    """Deterministic synthetic data so the full pipeline can run offline."""

    PROFILES = {  # drift, vol, start price
        "GOOGL": (0.22, 0.28, 140), "NVDA": (0.40, 0.48, 90), "PLTR": (0.65, 0.60, 30),
        "TSLA": (-0.45, 0.58, 330), "SPCX": (0.10, 0.55, 100), "QQQ": (0.16, 0.20, 420),
        "^NDX": (0.16, 0.20, 18000), "HYG": (0.02, 0.06, 77), "IEF": (0.0, 0.07, 95),
        "BTC-USD": (0.5, 0.6, 40000), "URTH": (0.1, 0.15, 120), "EUNL.DE": (0.1, 0.14, 80),
    }

    def __init__(self, seed=11, periods=505):
        self.rng = np.random.default_rng(seed)
        self.idx = pd.bdate_range(end=pd.Timestamp.today().normalize() - pd.Timedelta(days=1), periods=periods)

    def currency(self, sym):
        return "EUR" if sym.endswith(".DE") else "USD"

    def resolve_isin(self, isin, exclude=()):
        return {"US02079K3059": "GOOGL", "US67066G1040": "NVDA"}.get(isin)

    def closes(self, symbols, period="2y", start=None):
        symbols = list(dict.fromkeys(symbols))
        n = len(self.idx)
        t = np.arange(n)
        out = {}
        for s in symbols:
            if s == "^VIX":
                out[s] = 15 + 3 * np.sin(t / 25) + np.where(t > n - 12, 9 * np.exp(-(n - 1 - t) / 6), 0)
            elif s == "^VIX3M":
                out[s] = 18 + 1.5 * np.sin(t / 40) + np.where(t > n - 12, 3, 0)
            elif s.endswith("=X"):
                out[s] = 1.08 + 0.03 * np.sin(t / 60)
            elif s == "NOPE":
                out[s] = np.full(n, np.nan)
            else:
                mu, vol, p0 = self.PROFILES.get(s, (0.1, 0.3, 100))
                rng = np.random.default_rng(sum(map(ord, s)) if s not in self.PROFILES else list(self.PROFILES).index(s) + 11)
                r = rng.normal(mu / 252, vol / math.sqrt(252), n)
                if s == "NVDA":
                    r[-30:] -= 0.004      # recent pullback
                if s == "TSLA":
                    r[-90:] -= 0.007      # downtrend
                path = p0 * np.exp(np.cumsum(r))
                if s == "SPCX":           # recently listed: short history
                    path[:-40] = np.nan
                if s in SECTOR_ETFS:
                    path = path * (1 + 0.15 * np.sin(t / 90 + len(s)))
                out[s] = path
        df = pd.DataFrame(out, index=self.idx)
        return df[df.index >= pd.Timestamp(start)] if start else df

    def breadth(self, universe):
        return 31.0, "demo"

    def hy_oas(self):
        idx = pd.bdate_range(end=self.idx[-1], periods=120)
        return pd.Series(3.1 + 0.4 * np.sin(np.arange(120) / 15), index=idx)

    def fundamentals(self, sym, scfg):
        now = pd.Timestamp.now(tz="UTC")
        demo = {
            "GOOGL": dict(fwd_pe=22.5, rev=(0.012, 0.045), cnt=(18, 3), earn=(34, 6.1), ins=0),
            "NVDA": dict(fwd_pe=31.0, rev=(0.020, 0.070), cnt=(25, 2), earn=(14, 4.2), ins=0),
            "PLTR": dict(fwd_pe=190.0, rev=(0.030, 0.110), cnt=(9, 1), earn=(29, 12.5), ins=0),
            "TSLA": dict(fwd_pe=145.0, rev=(-0.025, -0.090), cnt=(3, 17), earn=(41, -8.3), ins=0),
            "SPCX": dict(fwd_pe=None, rev=None, cnt=None, earn=None, ins=2),
        }.get(sym, dict(fwd_pe=None, rev=None, cnt=None, earn=None, ins=0))
        news = {
            "TSLA": [("Tesla recalls 120,000 vehicles over seat-belt warning", 1),
                     ("Analyst downgrade: Tesla cut to Underperform on margin pressure", 2)],
            "NVDA": [("Nvidia wins multi-billion data-center contract", 1),
                     ("Chip stocks slip as export restriction talk resurfaces", 4)],
            "PLTR": [("Palantir raises guidance after record revenue quarter", 6)],
            "GOOGL": [("Alphabet expands share buyback", 3)],
            "SPCX": [("SpaceX schedules next Starship test flight", 2)],
        }.get(sym, [])
        return {
            "name": None,
            "fwd_pe": demo["fwd_pe"],
            "revisions": None if demo["rev"] is None else {"eps_now": 1.0, "chg30": demo["rev"][0], "chg90": demo["rev"][1]},
            "revision_counts": None if demo["cnt"] is None else {"up30": demo["cnt"][0], "down30": demo["cnt"][1]},
            "earnings": None if demo["earn"] is None else {
                "date": (now - pd.Timedelta(days=demo["earn"][0])).strftime("%Y-%m-%d"),
                "days": demo["earn"][0], "surprise_pct": demo["earn"][1]},
            "insider": {"buyers": demo["ins"], "names": ["Demo Insider"] * demo["ins"]},
            "news": [{"title": t, "url": None, "publisher": "Demo Wire",
                      "time": (now - pd.Timedelta(days=d)).isoformat()} for t, d in news],
        }


def pct_above_200(c: pd.DataFrame):
    if c is None or c.empty:
        return None
    c = c.ffill()
    last = c.iloc[-1]
    sma = c.rolling(200, min_periods=200).mean().iloc[-1]
    ok = last.notna() & sma.notna()
    if ok.sum() < 5:
        return None
    return float((last[ok] > sma[ok]).mean() * 100)


# --------------------------------------------------------------------------- market scoring
def score_vix_term(ratio, m):
    if ratio is None:
        return None
    if ratio >= m["vix_panic"]:
        return 1.0          # backwardation = panic -> historically good time to add
    if ratio >= m["vix_elevated"]:
        return 0.5
    if ratio <= m["vix_complacent"]:
        return -0.5         # deep contango = complacency
    return 0.0


def score_breadth(pct, m):
    if pct is None:
        return None
    if pct <= m["breadth_washout"]:
        return 1.0
    if pct <= m["breadth_weak"]:
        return 0.5
    if pct >= m["breadth_hot"]:
        return -0.5
    return 0.0


def score_credit(level, chg, m):
    if level is None:
        return None
    if chg is not None and chg >= m["credit_widening_pp"]:
        return -1.0         # stress still building: don't catch the falling knife
    if level >= m["credit_high_level"] and (chg is None or chg <= 0):
        return 1.0          # stress high but easing: opportunity
    if level <= m["credit_tight_level"]:
        return -0.3         # very tight spreads = little margin of safety
    return 0.0


def score_credit_proxy(chg20, drawdown, m):
    """HYG/IEF ratio: falling = spreads widening."""
    if chg20 <= -m.get("proxy_falling_pct", 0.025):
        return -1.0
    if drawdown <= -m.get("proxy_stress_dd", 0.06) and chg20 > 0:
        return 1.0
    if drawdown >= -0.005:
        return -0.3
    return 0.0


def combine(parts: dict, weights: dict):
    """Weighted mean over the components that have data. Returns (score, coverage)."""
    total = sum(w for w in weights.values() if w and w > 0)
    avail = {k: v for k, v in parts.items() if v is not None and weights.get(k, 0) > 0}
    wsum = sum(weights[k] for k in avail)
    if total == 0 or wsum == 0:
        return None, 0.0
    return sum(weights[k] * avail[k] for k in avail) / wsum, wsum / total


def market_regime(src, cfg, px):
    m = cfg["market"]
    comp = {}

    vix, vix3 = px.get("^VIX"), px.get("^VIX3M")
    ratio = v = v3 = None
    if vix is not None and vix3 is not None:
        pair = pd.concat([vix, vix3], axis=1, sort=True).dropna()
        if not pair.empty:
            v, v3 = float(pair.iloc[-1, 0]), float(pair.iloc[-1, 1])
            ratio = v / v3
    comp["vix_term"] = {"label": "VIX term structure", "value": num(ratio, 3),
                        "display": f"{ratio:.2f}  (VIX {v:.1f} / VIX3M {v3:.1f})" if ratio else "n/a",
                        "hint": ">1.00 = panic (buy more) · <0.85 = complacent",
                        "score": score_vix_term(ratio, m)}

    pct, src_name = safe(lambda: src.breadth(m.get("breadth_universe", "sp500")), (None, None)) or (None, None)
    comp["breadth"] = {"label": "Breadth: % above 200-day", "value": num(pct, 1),
                       "display": f"{pct:.0f}%  ({src_name})" if pct is not None else "n/a",
                       "hint": f"<{m['breadth_washout']}% washed out · >{m['breadth_hot']}% overheated",
                       "score": score_breadth(pct, m)}

    oas = safe(src.hy_oas)
    level = chg = None
    if oas is not None and len(oas) > 21:
        level = float(oas.iloc[-1])
        chg = float(oas.iloc[-1] - oas.iloc[-21])
        comp["credit"] = {"label": "High-yield credit spread", "value": num(level, 2),
                          "display": f"{level:.2f}%  ({chg:+.2f} pp / 4 wks)",
                          "hint": "Widening fast = caution · high & easing = opportunity",
                          "score": score_credit(level, chg, m)}
    else:  # fallback: junk bonds vs Treasuries (HYG / IEF) from Yahoo
        hyg, ief = px.get("HYG"), px.get("IEF")
        sc = disp = None
        if hyg is not None and ief is not None:
            ratio = (hyg / ief).dropna()
            if len(ratio) > 252:
                chg20 = float(ratio.iloc[-1] / ratio.iloc[-21] - 1)
                dd = float(ratio.iloc[-1] / ratio.iloc[-252:].max() - 1)
                sc = score_credit_proxy(chg20, dd, m)
                disp = f"HYG/IEF {chg20:+.1%} / 4 wks, {dd:+.1%} vs 1-yr high (proxy, FRED unavailable)"
        comp["credit"] = {"label": "Credit stress (HYG/IEF proxy)", "value": None, "display": disp or "n/a",
                          "hint": "Falling fast = caution · well off highs & recovering = opportunity",
                          "score": sc}

    for k, c in comp.items():
        c["weight"] = m["weights"].get(k, 0)
        c["score"] = num(c["score"], 3)
    score, coverage = combine({k: c["score"] for k, c in comp.items()}, m["weights"])
    if score is None:
        regime = "Normal"
    elif score >= m["fast_threshold"]:
        regime = "Fast"
    elif score <= m["slow_threshold"]:
        regime = "Slow"
    else:
        regime = "Normal"
    mood = {"Fast": "Fear – accelerate", "Normal": "Neutral", "Slow": "Greed – slow down"}[regime]
    return {"score": num(score, 3), "coverage": num(coverage, 2), "regime": regime,
            "mood": mood, "components": comp}


# --------------------------------------------------------------------------- stock scoring
def price_metrics(c: pd.Series, bench: pd.Series | None, s, k: float = 1.0):
    """k scales the trading-day windows (365/252 for crypto)."""
    c = c.dropna()
    W = lambda n: int(round(n * k))  # noqa: E731
    out = {"n_days": int(len(c))}
    if len(c) < 2:
        return out, None
    sma50 = c.rolling(W(50)).mean()
    sma200 = c.rolling(W(200)).mean()
    macd = c.ewm(span=12, adjust=False).mean() - c.ewm(span=26, adjust=False).mean()
    sig = macd.ewm(span=9, adjust=False).mean()
    hist = macd - sig

    out["price"] = float(c.iloc[-1])
    out["chg1d"] = float(c.iloc[-1] / c.iloc[-2] - 1)
    out["sma50"] = num(sma50.iloc[-1], 2)
    out["sma200"] = num(sma200.iloc[-1], 2)

    # Trend: price vs 200-day and the 200-day's 1-month slope
    if len(c) >= W(200) + W(21):
        slope = float(sma200.iloc[-1] / sma200.iloc[-W(21) - 1] - 1)
        above = c.iloc[-1] > sma200.iloc[-1]
        out["trend"] = {"above200": bool(above), "slope": slope,
                        "score": 1.0 if above and slope > 0 else 0.3 if above else -0.3 if slope > 0 else -1.0}
        out["extension"] = float(c.iloc[-1] / sma200.iloc[-1] - 1)

    # 12-1 momentum: 12-month return skipping the latest month
    if len(c) >= W(252) + 1:
        mom = float(c.iloc[-W(21) - 1] / c.iloc[-W(252) - 1] - 1)
        out["momentum"] = {"value": mom, "score": squash(mom, s["momentum_scale"])}

    # 6-month relative strength vs benchmark (QQQ)
    if bench is not None:
        pair = pd.concat([c, bench.reindex(c.index).ffill(limit=5)], axis=1, sort=True).dropna()
        if len(pair) >= W(126) + 1:
            a, b = pair.iloc[:, 0], pair.iloc[:, 1]
            diff = float((a.iloc[-1] / a.iloc[-W(126) - 1]) - (b.iloc[-1] / b.iloc[-W(126) - 1]))
            out["rel_strength"] = {"value": diff, "score": squash(diff, s["rs_scale"])}

    # MACD (kept for reference, default weight 0)
    if len(c) >= 35:
        h, hp = float(hist.iloc[-1]), float(hist.iloc[-2])
        out["macd"] = {"hist": h, "score": (1.0 if h > hp else 0.3) if h > 0 else (-0.3 if h > hp else -1.0)}

    # weekly long history for the 5Y / 10Y chart ranges (keeps signals.json small)
    wk = pd.DataFrame({"close": c, "sma50": sma50, "sma200": sma200, "macd": macd, "signal": sig, "hist": hist}).resample("W-FRI").last().dropna(subset=["close"])
    chart_long = {"dates": [d.strftime("%Y-%m-%d") for d in wk.index], "close": series_to_list(wk["close"], 2),
                  "sma50": series_to_list(wk["sma50"], 2), "sma200": series_to_list(wk["sma200"], 2),
                  "macd": series_to_list(wk["macd"]), "signal": series_to_list(wk["signal"]), "hist": series_to_list(wk["hist"])}
    # monthly very-long history for the 20Y range
    mo = pd.DataFrame({"close": c, "sma50": sma50, "sma200": sma200, "macd": macd, "signal": sig, "hist": hist}).resample("ME").last().dropna(subset=["close"])
    chart_xlong = {"dates": [d.strftime("%Y-%m-%d") for d in mo.index], "close": series_to_list(mo["close"], 2),
                   "sma50": series_to_list(mo["sma50"], 2), "sma200": series_to_list(mo["sma200"], 2),
                   "macd": series_to_list(mo["macd"]), "signal": series_to_list(mo["signal"]), "hist": series_to_list(mo["hist"])}
    wk = wk[wk.index >= wk.index[-1] - pd.Timedelta(days=int(10.1 * 365))] if len(wk) else wk
    chart_long = {"dates": [d.strftime("%Y-%m-%d") for d in wk.index], "close": series_to_list(wk["close"], 2),
                  "sma50": series_to_list(wk["sma50"], 2), "sma200": series_to_list(wk["sma200"], 2),
                  "macd": series_to_list(wk["macd"]), "signal": series_to_list(wk["signal"]), "hist": series_to_list(wk["hist"])}
    tail = slice(-W(CHART_DAYS), None)
    chart = {"dates": [d.strftime("%Y-%m-%d") for d in c.index[tail]],
             "close": series_to_list(c.iloc[tail], 2), "sma50": series_to_list(sma50.iloc[tail], 2),
             "sma200": series_to_list(sma200.iloc[tail], 2), "macd": series_to_list(macd.iloc[tail]),
             "signal": series_to_list(sig.iloc[tail]), "hist": series_to_list(hist.iloc[tail]), "long": chart_long, "xlong": chart_xlong}
    return out, chart


def score_revisions(f, s):
    parts = []
    r = f.get("revisions")
    if r and r.get("chg90") is not None:
        parts.append(squash(r["chg90"], s["revision_scale"]))
    rc = f.get("revision_counts")
    if rc and (rc["up30"] + rc["down30"]) > 0:
        parts.append((rc["up30"] - rc["down30"]) / (rc["up30"] + rc["down30"]))
    return sum(parts) / len(parts) if parts else None


def score_drift(f, s):
    e = f.get("earnings")
    if not e or e.get("surprise_pct") is None:
        return None
    w = s["drift_window_days"]
    if e["days"] > w:
        return 0.0
    return squash(e["surprise_pct"], 10) * (1 - e["days"] / w)


def score_insider(f):
    i = f.get("insider")
    if i is None:
        return None
    return 1.0 if i["buyers"] >= 2 else 0.5 if i["buyers"] == 1 else 0.0


def classify_news(items, ncfg):
    neg = [k.lower() for k in ncfg["negative_keywords"]]
    pos = [k.lower() for k in ncfg["positive_keywords"]]
    now = pd.Timestamp.now(tz="UTC")
    out = []
    for it in items:
        t = pd.Timestamp(it["time"]) if it.get("time") else None
        age = (now - t).total_seconds() / 86400 if t is not None else None
        if age is not None and age > ncfg["lookback_days"]:
            continue
        title = it["title"].lower()
        hit = lambda kws: [k for k in kws if re.search(r"\b" + re.escape(k) + r"\b", title)]
        n, p = hit(neg), hit(pos)
        tone = "negative" if n and not p else "positive" if p and not n else "mixed" if n and p else "neutral"
        out.append({**it, "age_days": num(age, 1), "tone": tone, "major": bool(n or p), "keywords": n + p})
    return sorted(out, key=lambda x: x["age_days"] if x["age_days"] is not None else 99)


def trim_level(metrics, f, tick, cfg):
    ladder = sorted(cfg["trim"]["ladder"], key=lambda x: x["extension"])
    ext = metrics.get("extension")
    hit = None
    if ext is not None:
        for step in ladder:
            if ext >= step["extension"]:
                hit = step
    pe_high = tick.get("pe_high")
    if hit is None and pe_high and f.get("fwd_pe") and f["fwd_pe"] >= pe_high and ladder:
        hit = {**ladder[0], "reason": f"forward P/E {f['fwd_pe']:.0f} ≥ {pe_high}"}
    return hit


def decide(market, stock_score, coverage, neg_news, trim, s):
    reasons = []
    if trim:
        reasons.append(trim.get("reason") or f"{trim['extension']:.0%}+ above 200-day average")
        return trim["label"], reasons
    level = LEVELS.index(market["regime"])
    reasons.append(f"Market regime: {market['mood']}")
    if stock_score is None:
        if level > 2:
            level = 2
            reasons.append("Not enough data for this stock → capped at Normal")
        else:
            reasons.append("Not enough data for this stock → market regime only")
    elif stock_score >= s["strong_threshold"]:
        level += 1
        reasons.append(f"Strong stock score {stock_score:+.2f} → one step faster")
    elif stock_score <= s["weak_threshold"]:
        level -= 1
        reasons.append(f"Weak stock score {stock_score:+.2f} → one step slower")
    level = max(0, min(3, level))
    if neg_news and level > 2:
        level = 2
        reasons.append("Recent negative major news → capped at Normal")
    return LEVELS[level], reasons


# --------------------------------------------------------------------------- hysteresis
def apply_hysteresis(st, proposed, run_date, confirm_days, snapshot):
    hist = st.setdefault("history", [])
    prior_event = None
    if hist and hist[-1]["date"] == run_date:          # re-run on same day: roll back first
        last = hist.pop()
        prior_event = last.get("event")
        st.update(last["before"])
    before = {k: st.get(k) for k in ("confirmed", "pending", "pending_count", "since")}
    event, initialized = None, False
    if st.get("confirmed") is None:
        st.update(confirmed=proposed, pending=None, pending_count=0, since=run_date)
        initialized = True
    elif proposed == st["confirmed"]:
        st.update(pending=None, pending_count=0)
    else:
        if st.get("pending") == proposed:
            st["pending_count"] = st.get("pending_count", 0) + 1
        else:
            st.update(pending=proposed, pending_count=1)
        if st["pending_count"] >= confirm_days:
            event = {"from": st["confirmed"], "to": proposed}
            st.update(confirmed=proposed, pending=None, pending_count=0, since=run_date)
    hist.append({**snapshot, "date": run_date, "proposed": proposed, "confirmed": st["confirmed"],
                 "before": before, "event": event})
    st["history"] = hist[-HISTORY_DAYS:]
    already_sent = event is not None and event == prior_event
    return event, initialized, already_sent


# --------------------------------------------------------------------------- io + fx helpers
def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def save_json(path: Path, obj, pretty=False):
    txt = json.dumps(obj, ensure_ascii=False, indent=2 if pretty else None,
                     separators=None if pretty else (",", ":"))
    path.write_text(txt + ("\n" if pretty else ""), encoding="utf-8")


def fx_currency(cur):
    """Yahoo minor units -> (major currency, divisor)."""
    if cur in ("GBp", "GBX"):
        return "GBP", 100.0
    if cur == "ILA":
        return "ILS", 100.0
    if cur == "ZAc":
        return "ZAR", 100.0
    return cur, 1.0


def to_eur(series, cur, fx):
    if series is None:
        return None
    series = series.dropna()
    if series.empty:
        return None
    if not cur or cur == "EUR":
        return series
    major, div = fx_currency(cur)
    if major == "EUR":
        return series / div
    f = fx.get(major)
    if f is None or f.dropna().empty:
        return None
    f = f.dropna()
    f = f.reindex(series.index.union(f.index)).sort_index().ffill().bfill().reindex(series.index)
    return series / div / f


def changelog(n=5):
    path = ROOT / "CHANGELOG.md"
    if not path.exists():
        return []
    out, cur = [], None
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^##\s+(\S+)\s*(?:[-–]\s*(.*))?$", line)
        if m:
            cur = {"version": m.group(1), "date": (m.group(2) or "").strip(), "items": []}
            out.append(cur)
        elif cur and line.strip().startswith("- "):
            cur["items"].append(line.strip()[2:])
    return out[:n]


# --------------------------------------------------------------------------- notifications
DATA_DIR = None   # set in main(); used for built-in web push (push.json)


def notify(title, message, tags=None, priority=3, hash_=""):
    dash = os.environ.get("DASHBOARD_URL") or "https://cmark23.github.io/dca-signals-app/"
    url = dash.rstrip("/") + "/" + (f"#{hash_}" if hash_ else "")
    n_web = 0
    if DATA_DIR is not None:
        try:
            import webpush
            n_web = webpush.send_all(DATA_DIR, title, message, url, tag=hash_ or "dca", priority=priority)
        except Exception as e:
            log(f"web push failed: {e}")
    topic = os.environ.get("NTFY_TOPIC")
    if not topic:
        if not n_web:
            log("No notification channel (no app devices, no NTFY_TOPIC) - skipped:\n" + title + "\n" + message)
        return
    import requests
    payload = {"topic": topic, "title": title, "message": message, "tags": tags or [], "priority": priority}
    if dash:
        payload["click"] = url
        payload["actions"] = [{"action": "view", "label": "Open To do" if hash_ == "todo" else "Open dashboard",
                               "url": url, "clear": True}]
    headers = {}
    if os.environ.get("NTFY_TOKEN"):
        headers["Authorization"] = f"Bearer {os.environ['NTFY_TOKEN']}"
    server = (os.environ.get("NTFY_SERVER") or "https://ntfy.sh").rstrip("/")
    try:
        r = requests.post(server, json=payload, headers=headers, timeout=20)
        log(f"ntfy: {r.status_code}")
    except Exception as e:
        log(f"ntfy failed: {e}")


def money(x):
    return f"{x:,.0f} €" if x is not None else "–"


def summary_text(out):
    m = out["market"]
    lines = [f"Market: {m['mood']} (score {m['score']:+.2f})" if m["score"] is not None else "Market: n/a"]
    total = 0
    for s in out["assets"]:
        if s["mode"] != "buy":
            continue
        total += s["amount"]
        sc = f"{s['score']:+.2f}" if s["score"] is not None else "n/a"
        lines.append(f"{s['symbol']} ({s['broker_name']}): {s['state']} · {money(s['amount'])} · score {sc}")
    lines.append(f"Total next savings run: {money(total)}")
    return "\n".join(lines)


# --------------------------------------------------------------------------- to-do proposals
def wanted_items(cfg, assets_out, market, held, txs, px_eur_close, today, state, run_date, perf_res):
    items = []
    brokers = cfg["brokers"]
    track_from = dt.date.fromisoformat(cfg["performance"]["track_plan_from"])
    after = cfg["notifications"]["problem_after_runs"]

    for a in assets_out:
        sym, b = a["symbol"], a["broker"]
        bcfg = brokers.get(b, {"name": b, "execution_day": 1, "lead_days": 3})
        if a.get("error"):
            items.append({"key": f"problem:nodata:{sym}", "kind": "problem", "priority": 3,
                          "title": f"No price data for {sym}",
                          "detail": "Yahoo returned no prices. Check the symbol in Triggers (e.g. SAP.DE, BTC-USD, ^GSPC)."})
            continue
        # 1) savings-plan rate change, only inside the broker's lead window
        if a["mode"] == "buy":
            exe = T.next_execution(int(bcfg.get("execution_day", 1)), today)
            days = (exe - today).days
            target = round(a["amount"], 2)
            current = a.get("plan_set_amount")
            if days <= int(bcfg.get("lead_days", 3)) and current is not None and abs(target - float(current)) > 0.004:
                verb = "pause" if target == 0 else "start" if float(current) == 0 else "change"
                items.append({
                    "key": f"plan:{sym}:{exe.isoformat()}:{target}", "kind": "plan_change", "priority": 4,
                    "title": f"{bcfg['name']}: {verb} {sym} savings plan {money(float(current))} → {money(target)}",
                    "detail": f"Before the {exe:%d %b} execution. State: {a['state']}. " + "; ".join(a["reasons"]),
                    "due": (exe - dt.timedelta(days=1)).isoformat(),
                    "payload": {"symbol": sym, "broker": b, "from": current, "to": target, "execution": exe.isoformat()}})
        # 2) trim
        if str(a["state"]).startswith("Trim") and held.get(sym, 0) > 0 and a.get("trim"):
            pct = float(a["trim"].get("pct", 10))
            shares = held[sym] * pct / 100
            est = shares * a["price_eur"] if a.get("price_eur") else None
            items.append({
                "key": f"trim:{sym}:{a['state']}:{today:%Y-%m}", "kind": "trim", "priority": 4,
                "title": f"{a['state']}: sell ~{pct:.0f}% of {sym} (~{shares:.4g} sh{', ≈ ' + money(est) if est else ''})",
                "detail": "; ".join(a["reasons"]),
                "payload": {"symbol": sym, "pct": pct, "shares": shares, "est_value": est, "broker": b}})
        # 3) price alerts (in the asset's own currency)
        al = a.get("alerts") or {}
        if al.get("above") is not None and a.get("price") is not None and a["price"] >= float(al["above"]):
            items.append({"key": f"alert:{sym}:above:{al['above']}", "kind": "alert", "priority": 3,
                          "title": f"{sym} above {al['above']} {a.get('currency') or ''}".strip(),
                          "detail": f"Now {a['price']:.2f}."})
        if al.get("below") is not None and a.get("price") is not None and a["price"] <= float(al["below"]):
            items.append({"key": f"alert:{sym}:below:{al['below']}", "kind": "alert", "priority": 3,
                          "title": f"{sym} below {al['below']} {a.get('currency') or ''}".strip(),
                          "detail": f"Now {a['price']:.2f}."})
        # 4) missing signals
        for comp, n in (state.get(sym, {}).get("miss") or {}).items():
            if n >= after:
                items.append({"key": f"problem:{sym}:{comp}", "kind": "problem", "priority": 2,
                              "title": f"{sym}: '{comp}' signal missing for {n} runs",
                              "detail": "The data source stopped returning this field. The score uses the remaining signals."})

    for comp, n in (state.get("_market", {}).get("miss") or {}).items():
        if n >= after:
            items.append({"key": f"problem:market:{comp}", "kind": "problem", "priority": 2,
                          "title": f"Market signal '{comp}' missing for {n} runs",
                          "detail": "The market regime uses the remaining signals."})

    # 5) confirm executed savings-plan buys
    plan_done = {(t.get("broker"), t.get("date")) for t in txs if t.get("source") == "plan"}
    for b, bcfg in brokers.items():
        buy_assets = [a for a in assets_out if a["broker"] == b and a["mode"] == "buy"
                      and (a.get("plan_set_amount") or 0) > 0 and not a.get("error")]
        if not buy_assets:
            continue
        last = T.last_execution(int(bcfg.get("execution_day", 1)), today)
        if last < track_from or last >= today or (today - last).days > 40 or (b, last.isoformat()) in plan_done:
            continue
        rows = []
        for a in buy_assets:
            price = px_eur_close(a["symbol"], last)
            amt = float(a["plan_set_amount"])
            rows.append({"symbol": a["symbol"], "name": a["name"], "broker": b, "date": last.isoformat(),
                         "kind": "buy", "amount": amt, "fees": 0.0, "price_eur": price,
                         "shares": round(amt / price, 6) if price else None,
                         "base_amount": float(a.get("base_amount") or amt), "source": "plan"})
        items.append({"key": f"confirm:{b}:{last.isoformat()}", "kind": "confirm", "priority": 3,
                      "title": f"Confirm {bcfg['name']} savings plan of {last:%d %b} ({money(sum(r['amount'] for r in rows))})",
                      "detail": "Prices are estimates from that day's close. Adjust shares/amount to your broker statement if needed.",
                      "payload": {"broker": b, "date": last.isoformat(), "transactions": rows}})

    # 6) dashboard token expiry
    exp = cfg["notifications"].get("token_expires")
    if exp:
        try:
            d = dt.date.fromisoformat(str(exp)[:10])
            if (d - today).days <= 14:
                items.append({"key": f"token:{d.isoformat()}", "kind": "token", "priority": 4,
                              "title": f"Dashboard token expires {d:%d %b %Y}",
                              "detail": "Create a new fine-grained token (repo dca-signals; Contents + Actions read/write) "
                                        "and paste it in Connect on each device.", "due": d.isoformat()})
        except ValueError:
            pass

    # 7) unpriced holdings
    for sym in (perf_res or {}).get("unpriced", []):
        items.append({"key": f"problem:unpriced:{sym}", "kind": "problem", "priority": 2,
                      "title": f"No price for holding {sym}" + (" (valued at last trade price)" if len(sym) == 12 and sym[:2].isalpha() else ""),
                      "detail": "Add a Yahoo symbol for this ISIN under Triggers → ISIN mapping."})
    return items


def guess_type(name: str, isin: str | None):
    n = (name or "").lower()
    if any(k in n for k in ("etf", "ucits", "etc", "etp", "fonds", "index fund", "msci", "s&p 500", "core ")):
        return "etf"
    return "stock"


def build_universe(cfg, txs, held, perf_res):
    """Holdings + configured assets + a built-in list, for instant search in the dashboard."""
    out, seen = [], set()
    in_settings = {a["symbol"] for a in cfg["assets"]}
    by_sym = {}
    for t in txs:
        sym = t.get("symbol")
        if not sym:
            continue
        e = by_sym.setdefault(sym, {"symbol": sym, "name": t.get("name") or sym, "isin": t.get("isin"),
                                    "type": t.get("asset_type") or guess_type(t.get("name"), t.get("isin")),
                                    "brokers": {}, "source": "holding"})
        if e["name"] == sym and t.get("name"):
            e["name"] = t["name"]
        if t.get("isin") and not e.get("isin"):
            e["isin"] = t["isin"]
        if t.get("kind") in ("buy", "sell") and t.get("broker"):
            sign = 1 if t["kind"] == "buy" else -1
            e["brokers"][t["broker"]] = e["brokers"].get(t["broker"], 0) + sign * float(t.get("shares") or 0)
    for sym, e in by_sym.items():
        e["held_shares"] = round(held.get(sym, 0), 6)
        e["brokers"] = [b for b, sh in sorted(e["brokers"].items(), key=lambda x: -x[1]) if sh > 1e-9]
        e["in_settings"] = sym in in_settings
        out.append(e)
        seen.add(sym)
    for a in cfg["assets"]:
        if a["symbol"] not in seen:
            out.append({"symbol": a["symbol"], "name": a.get("name") or a["symbol"], "type": a["type"],
                        "brokers": [a["broker"]], "source": "asset", "in_settings": True})
            seen.add(a["symbol"])
    base = ENGINE_DIR / "universe_base.json"
    if base.exists():
        for e in json.loads(base.read_text(encoding="utf-8")):
            if e["symbol"] not in seen:
                out.append({**e, "in_settings": e["symbol"] in in_settings})
                seen.add(e["symbol"])
    return out


def count_missing(st: dict, comps: dict, run_date: str):
    """Track consecutive runs where a previously available component is missing."""
    if st.get("miss_date") == run_date:
        return
    st["miss_date"] = run_date
    seen, miss = st.setdefault("seen", {}), st.setdefault("miss", {})
    for k, score in comps.items():
        if score is not None:
            seen[k] = run_date
            miss.pop(k, None)
        elif k in seen:
            miss[k] = miss.get(k, 0) + 1


# --------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default=os.environ.get("DCA_DATA_DIR", "data"))
    ap.add_argument("--demo", action="store_true", help="synthetic data, no network, no push")
    ap.add_argument("--dry-run", action="store_true", help="no push, state not saved")
    ap.add_argument("--today", help="override date (testing)")
    args = ap.parse_args()
    quiet = args.demo or args.dry_run

    data = Path(args.data_dir).resolve()
    data.mkdir(parents=True, exist_ok=True)
    F = lambda n: data / n  # noqa: E731
    global DATA_DIR
    if not quiet:
        DATA_DIR = data

    # ---- test push requested from the app (data/run_request.json {"test_push": "<id>", "only": "test_push"})
    req = load_json(F("run_request.json"), {}) or {}
    if req.get("test_push") and not quiet:
        st = load_json(F("state.json"), {}) or {}
        fresh = st.get("test_push_id") != req["test_push"]
        if fresh:
            notify("DCA Signals: test notification ✅",
                   "Notifications work on this device. You'll get a push when an action is required.",
                   tags=["white_check_mark"], priority=3, hash_="connect")
            st["test_push_id"] = req["test_push"]
            save_json(F("state.json"), st)
        # skip the signal run only for the run that this test request triggered - a leftover
        # request file must never block later scheduled / "Run now" runs
        if req.get("only") == "test_push" and fresh and os.environ.get("GITHUB_EVENT_NAME", "push") == "push":
            log("Test push only - skipping the signal run.")
            return

    raw = load_json(F("settings.json"), None)
    fresh = raw is None
    if fresh:
        raw = {"schema_version": C.SCHEMA_VERSION, "assets": []}
    cfg, notes = C.migrate(raw)
    if fresh:
        notes.append("Created default settings (no assets yet – add them in the app).")
    if notes:
        log("\n".join(notes))
        if not args.dry_run:
            save_json(F("settings.json"), cfg, pretty=True)
    s, ncfg = cfg["stock"], cfg["news"]
    txs = load_json(F("transactions.json"), [])
    todo = load_json(F("todo.json"), [])
    state = load_json(F("state.json"), {})
    meta = state.setdefault("_meta", {})
    cur_cache = meta.setdefault("currency", {})
    isin_cache = meta.setdefault("isin", {})
    src = DemoData() if args.demo else LiveData()
    today = dt.date.fromisoformat(args.today) if args.today else dt.date.today()

    # ---- resolve ISIN-only transactions to Yahoo symbols
    tx_changed = False
    for t in txs:
        if not t.get("symbol") and t.get("isin"):
            isin = t["isin"]
            sym = cfg["isin_map"].get(isin) or isin_cache.get(isin)
            tried = meta.setdefault("isin_tried", {})
            if not sym and (today - dt.date.fromisoformat(tried.get(isin, "2000-01-01"))).days >= 7:
                bad = meta.setdefault("isin_bad", {}).get(isin, [])
                sym = safe(lambda: src.resolve_isin(isin, exclude=bad))
                tried[isin] = today.isoformat()
                if sym:
                    isin_cache[isin] = sym
            if sym:
                t["symbol"] = sym
                tx_changed = True
    # rows whose ISIN has no usable Yahoo listing are kept under the ISIN itself (valued at last trade price)
    txs_valid = [t if t.get("symbol") else {**t, "symbol": t["isin"]} for t in txs if t.get("symbol") or t.get("isin")]

    assets = cfg["assets"]
    syms = [a["symbol"] for a in assets]
    benches = sorted({C.asset_benchmark(a) for a in assets} - {None})
    perf_b = cfg["performance"]["benchmark"]["symbol"]
    tx_syms = sorted({t["symbol"] for t in txs_valid})
    for sym in set(syms) | set(tx_syms) | {perf_b}:
        if sym not in cur_cache:
            cur_cache[sym] = safe(lambda: src.currency(sym))
    fx_pairs = sorted({f"EUR{fx_currency(c)[0]}=X" for c in cur_cache.values()
                       if c and fx_currency(c)[0] != "EUR"})

    log(f"Engine {ENGINE_VERSION} · downloading prices …")
    px_df = src.closes(syms + benches + ["^VIX", "^VIX3M", "HYG", "IEF"] + fx_pairs, period="20y")
    if px_df.empty:
        raise SystemExit("No price data returned - aborting without touching state.")
    px = {c: px_df[c] for c in px_df.columns}
    fx = {p[3:6]: px[p] for p in fx_pairs if p in px}
    ref = px.get("^VIX")
    ref = ref if ref is not None and ref.notna().any() else px_df.dropna(how="all").iloc[:, 0]
    run_date = ref.dropna().index[-1].strftime("%Y-%m-%d")
    log(f"Market date {run_date}")

    log("Scoring market regime …")
    market = market_regime(src, cfg, px)
    count_missing(state.setdefault("_market", {"history": []}), {k: c["score"] for k, c in market["components"].items()}, run_date)

    # ---- performance
    perf_res = {"has_data": False, "benchmark_name": cfg["performance"]["benchmark"]["name"]}
    long_eur = {}
    if txs_valid:
        log("Computing performance …")
        first = min(pd.Timestamp(t["date"]) for t in txs_valid) - pd.Timedelta(days=10)
        long_df = src.closes(tx_syms + [perf_b] + fx_pairs, start=first.strftime("%Y-%m-%d"))
        lp = {c: long_df[c] for c in long_df.columns} if not long_df.empty else {}
        lfx = {p[3:6]: lp[p] for p in fx_pairs if p in lp}
        for sym in tx_syms:
            if sym in lp:
                e = to_eur(lp[sym], cur_cache.get(sym), lfx)
                if e is not None and not e.empty:
                    long_eur[sym] = e
        bench_eur = to_eur(lp.get(perf_b), cur_cache.get(perf_b), lfx) if perf_b in lp else None
        perf_res = safe(lambda: P.compute(txs_valid, long_eur, bench_eur, cfg["performance"]["benchmark"]["name"],
                                          today=run_date), perf_res) or perf_res
    held = P.holdings(txs_valid)

    # auto-resolved listings without prices: forget them so the next run tries another listing
    mapped = set(cfg["isin_map"].values())
    isins = {t.get("isin") for t in txs}
    for sym in (perf_res or {}).get("unpriced", []):
        if sym in mapped or sym in isins:
            continue
        for t in txs:
            if t.get("symbol") == sym and t.get("isin"):
                meta.setdefault("isin_bad", {}).setdefault(t["isin"], [])
                if sym not in meta["isin_bad"][t["isin"]]:
                    meta["isin_bad"][t["isin"]].append(sym)
                isin_cache.pop(t["isin"], None)
                t["symbol"] = ""
                tx_changed = True

    def px_eur_close(sym, day):
        ser = long_eur.get(sym)
        if ser is None and sym in px:
            ser = to_eur(px[sym], cur_cache.get(sym), fx)
        if ser is None:
            return None
        ser = ser.dropna()
        ser = ser[ser.index >= pd.Timestamp(day)]
        return round(float(ser.iloc[0]), 4) if len(ser) else None

    # ---- assets
    assets_out, events, initialized_any = [], [], False
    brokers = cfg["brokers"]
    for a in assets:
        sym, typ = a["symbol"], a["type"]
        log(f"Scoring {sym} ({typ}) …")
        allowed = C.COMPONENTS_BY_TYPE.get(typ, C.COMPONENTS_BY_TYPE["stock"])
        weights = {k: v for k, v in s["weights"].items() if k in allowed}
        series = px.get(sym)
        bsym = C.asset_benchmark(a)
        k = 365 / 252 if typ == "crypto" else 1.0
        has_data = series is not None and series.notna().sum() >= 2
        metrics, chart = price_metrics(series, px.get(bsym) if bsym else None, s, k) if has_data else ({"n_days": 0}, None)
        if typ == "stock":
            f = safe(lambda: src.fundamentals(sym, s), {}) or {}
        else:
            f = {"news": (safe(lambda: normalize_news(src.yf.Ticker(sym).news), []) if isinstance(src, LiveData) else [])}
        news = classify_news(f.get("news", []), ncfg)
        neg_recent = any(n["tone"] == "negative" and n["age_days"] is not None and n["age_days"] <= ncfg["block_days"]
                         for n in news)
        comp = {
            "trend": {"label": "Trend (200-day)", "score": metrics.get("trend", {}).get("score"),
                      "display": (("above" if metrics["trend"]["above200"] else "below") +
                                  f" 200-day, slope {metrics['trend']['slope']:+.1%}/mo") if "trend" in metrics else "n/a"},
            "momentum": {"label": "12-1 momentum", "score": metrics.get("momentum", {}).get("score"),
                         "display": f"{metrics['momentum']['value']:+.0%}" if "momentum" in metrics else "n/a"},
            "rel_strength": {"label": f"6-mo vs {bsym}", "score": metrics.get("rel_strength", {}).get("score"),
                             "display": f"{metrics['rel_strength']['value']:+.0%} pts" if "rel_strength" in metrics else "n/a"},
            "revisions": {"label": "EPS revisions", "score": score_revisions(f, s), "display": "n/a"},
            "earnings_drift": {"label": "Earnings surprise drift", "score": score_drift(f, s), "display": "n/a"},
            "insider": {"label": "Insider buying (90d)", "score": score_insider(f), "display": "n/a"},
            "macd": {"label": "MACD histogram", "score": metrics.get("macd", {}).get("score"),
                     "display": f"{metrics['macd']['hist']:+.3f}" if "macd" in metrics else "n/a"},
        }
        comp = {kk: v for kk, v in comp.items() if kk in allowed}
        r, rc = f.get("revisions"), f.get("revision_counts")
        if "revisions" in comp and (r or rc):
            bits = []
            if r and r.get("chg90") is not None:
                bits.append(f"EPS est. {r['chg90']:+.1%} / 90d")
            if rc:
                bits.append(f"{rc['up30']}↑ {rc['down30']}↓ (30d)")
            comp["revisions"]["display"] = " · ".join(bits)
        if "earnings_drift" in comp and f.get("earnings"):
            e = f["earnings"]
            comp["earnings_drift"]["display"] = f"{e['surprise_pct']:+.1f}% surprise, {e['days']}d ago" \
                if e.get("surprise_pct") is not None else f"reported {e['days']}d ago"
        if "insider" in comp and f.get("insider") is not None:
            comp["insider"]["display"] = f"{f['insider']['buyers']} buyer(s)"
        for kk, c in comp.items():
            c["weight"] = weights.get(kk, 0)
            c["score"] = num(c["score"], 3)

        st = state.setdefault(sym, {})
        if has_data:
            count_missing(st, {kk: c["score"] for kk, c in comp.items()}, run_date)
        score, coverage = combine({kk: c["score"] for kk, c in comp.items()}, weights)
        if coverage < s["min_coverage"]:
            score = None
        holds = held.get(sym, 0) > 0 or (not txs_valid and a["mode"] == "buy")
        trim = trim_level(metrics, f, a, cfg) if holds and a.get("trim", True) is not False else None
        proposed, reasons = decide(market, score, coverage, neg_recent, trim, s)
        if not has_data:
            reasons = ["No price data – check the symbol"]

        event = None
        if has_data:
            event, initialized, already = apply_hysteresis(
                st, proposed, run_date, cfg["hysteresis"]["confirm_days"],
                {"score": num(score, 3), "price": num(metrics.get("price"), 2)})
            initialized_any |= initialized
        confirmed = st.get("confirmed") or "Normal"
        speed = cfg["speeds"].get(confirmed, 0)
        amount = round(float(a["amount"]) * speed, 2) if a["mode"] == "buy" else 0.0
        if event and has_data and not already:
            events.append({"symbol": sym, **event, "amount": amount, "reasons": reasons})
        cur = cur_cache.get(sym)
        price_eur = None
        if has_data:
            pe = to_eur(series, cur, fx)
            price_eur = num(pe.iloc[-1], 4) if pe is not None and len(pe) else None
        bname = brokers.get(a["broker"], {}).get("name", a["broker"])
        assets_out.append({
            "symbol": sym, "name": a.get("name") or f.get("name") or sym, "type": typ, "mode": a["mode"],
            "broker": a["broker"], "broker_name": bname, "currency": cur, "benchmark": bsym,
            "price": num(metrics.get("price"), 4), "price_eur": price_eur, "chg1d": num(metrics.get("chg1d"), 4),
            "sma50": metrics.get("sma50"), "sma200": metrics.get("sma200"),
            "extension": num(metrics.get("extension"), 4), "fwd_pe": f.get("fwd_pe"),
            "n_days": metrics.get("n_days"), "error": None if has_data else "no_data",
            "score": num(score, 3), "coverage": num(coverage, 2), "components": comp,
            "proposed": proposed, "state": confirmed, "since": st.get("since"),
            "pending": st.get("pending"), "pending_count": st.get("pending_count", 0),
            "amount": amount, "base_amount": a["amount"], "plan_set_amount": a.get("plan_set_amount"),
            "held_shares": num(held.get(sym), 6), "alerts": a.get("alerts"),
            "trim": trim, "neg_news_block": neg_recent, "reasons": reasons,
            "news": news[:8], "chart": chart,
            "history": [{kk: h.get(kk) for kk in ("date", "score", "proposed", "confirmed", "price")}
                        for h in st.get("history", [])],
        })

    mh = state["_market"].setdefault("history", [])
    mh[:] = [h for h in mh if h["date"] != run_date] + [{"date": run_date, "score": market["score"],
                                                        "regime": market["regime"]}]
    mh[:] = mh[-HISTORY_DAYS:]
    market["history"] = mh

    # ---- searchable asset list for the dashboard's "Add asset" dialog
    safe(lambda: save_json(F("universe.json"), build_universe(cfg, txs_valid, held, perf_res)))

    # ---- to-do
    wanted = wanted_items(cfg, assets_out, market, held, txs_valid, px_eur_close, today, state, run_date, perf_res)
    todo, created, reminders = T.sync(todo, wanted, today)
    open_items = [t for t in todo if t["status"] == "open"]

    out = {"generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
           "engine_version": ENGINE_VERSION, "changelog": changelog(), "settings_notes": notes,
           "market_date": run_date, "demo": bool(args.demo), "currency": "EUR",
           "confirm_days": cfg["hysteresis"]["confirm_days"], "open_todos": len(open_items),
           "market": market, "assets": assets_out, "events_today": events}
    save_json(F("signals.json"), out)
    save_json(F("portfolio.json"), perf_res)
    if not args.dry_run:
        save_json(F("state.json"), state)
        save_json(F("todo.json"), todo, pretty=True)
        if tx_changed:
            save_json(F("transactions.json"), txs, pretty=True)
    log(f"Wrote signals ({F('signals.json').stat().st_size // 1024} KB), portfolio, todo ({len(open_items)} open)")

    # ---- notifications
    push = (lambda *a_, **k_: log("[push]", a_[0], "\n ", a_[1].replace("\n", "\n  "))) if quiet else notify
    nc = cfg["notifications"]
    if created and nc.get("notify_actions", True):
        urgent = any(t["kind"] in ("plan_change", "trim", "token") for t in created)
        push(f"Action required ({len(created)})", "\n".join("• " + t["title"] for t in created),
             tags=["bell"], priority=4 if urgent else 3, hash_="todo")
    if reminders and nc.get("notify_actions", True):
        push(f"Reminder: {len(reminders)} open action(s)", "\n".join("• " + t["title"] for t in reminders),
             tags=["hourglass"], priority=4, hash_="todo")
    if events and nc.get("notify_on_change"):
        lines = [f"{e['symbol']}: {e['from']} → {e['to']}  ({money(e['amount'])})" for e in events]
        push(f"DCA signal change ({len(events)})", "\n".join(lines), tags=["chart_with_upwards_trend"], priority=3)
    if today.day == nc.get("summary_day", 28) or os.environ.get("SEND_SUMMARY") == "1" or initialized_any:
        nxt = (today.replace(day=1) + dt.timedelta(days=32)).replace(day=1)
        push(f"DCA plan for {nxt:%d %b}", summary_text(out), tags=["calendar"], priority=2)

    run_discover(args, cfg, txs, F)
    run_profiles(args, cfg, F)


def run_profiles(args, cfg, F):
    """Company & financials for the asset pages -> profiles.json. Manual runs, weekly, or when an
    asset has no profile yet. PROFILES=0 disables. Never fails the run."""
    if os.environ.get("PROFILES") == "0" or args.dry_run or args.demo:
        return
    import company as CO
    prev = load_json(F("profiles.json"), None) or {}
    assets = [a for a in cfg.get("assets", []) if a.get("symbol")]
    have = prev.get("assets", {})
    try:
        age = (dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(prev["generated_at"])).days if prev else 99
    except Exception:
        age = 99
    missing = [a for a in assets if a["symbol"] not in have]
    event = os.environ.get("GITHUB_EVENT_NAME", "")
    if os.environ.get("PROFILES") == "1" or event in ("workflow_dispatch", "push") or age >= 7:
        todo = assets
    elif missing:
        todo = missing
    else:
        return
    log(f"Profiles: updating {len(todo)} asset(s) …")
    try:
        res = CO.run(todo, log, prev)
        merged = {s: p for s, p in have.items() if s in {a["symbol"] for a in assets}}
        merged.update(res["assets"])
        save_json(F("profiles.json"), {"generated_at": res["generated_at"] if todo is assets else prev.get("generated_at", res["generated_at"]),
                                       "assets": merged})
    except Exception as e:
        log(f"Profiles failed (signals unaffected): {e}")


def run_discover(args, cfg, txs, F):
    """Hidden-gem screen -> discover.json. Runs on manual runs ("Run now", app run requests) and
    otherwise at most weekly; DISCOVER=1 forces it, DISCOVER=0 disables. Never fails the run."""
    import discover as DSC
    dc = DSC.cfg_of(cfg)
    if not dc.get("enabled") or os.environ.get("DISCOVER") == "0" or args.dry_run:
        return
    prev = load_json(F("discover.json"), None)
    try:
        age = (dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(prev["generated_at"])).days if prev else 99
    except Exception:
        age = 99
    event = os.environ.get("GITHUB_EVENT_NAME", "")
    if not (os.environ.get("DISCOVER") == "1" or event in ("workflow_dispatch", "push") or age >= 7 or args.demo):
        log(f"Discover: last screen {age} d old - next weekly refresh later.")
        return
    if args.demo:
        save_json(F("discover.json"), DSC.demo(cfg, ENGINE_VERSION))
        return
    log("Discover: screening for hidden gems …")
    try:
        names = {(a.get("name") or "").lower().split(" ")[0] for a in cfg.get("assets", [])}
        names |= {(t.get("name") or "").lower().split(" ")[0] for t in txs or [] if isinstance(t, dict)}
        res = DSC.run(cfg, {"symbols": [a["symbol"] for a in cfg.get("assets", [])], "names": names - {""}},
                      log, ENGINE_VERSION)
        if not res["items"] and prev and prev.get("items"):
            prev["errors"] = (res["errors"] or ["no candidates this time"])[:5]
            prev["last_attempt"] = res["generated_at"]
            save_json(F("discover.json"), prev)
        else:
            save_json(F("discover.json"), res)
        log(f"Discover: {len(res['items'])} ideas from {res['pool']} candidates in {res['seconds']} s"
            + (f" · {len(res['errors'])} warnings" if res["errors"] else ""))
    except Exception as e:
        log(f"Discover failed (signals unaffected): {e}")


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        traceback.print_exc()
        sys.exit(1)
