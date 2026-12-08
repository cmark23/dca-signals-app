"""Discover: a screen for under-the-radar quality growth stocks ("hidden gems").

Pipeline (live data from Yahoo via yfinance, run on GitHub Actions):
  1. candidate pool  - custom Yahoo screens (US + Europe small/mid caps with real revenue growth and
                       positive returns on equity) plus a few predefined Yahoo screens
  2. price pass      - 1y prices for all candidates: 12-1 momentum, distance to the 200-day average,
                       relative strength vs the regional index
  3. deep pass       - top candidates only: fundamentals, analyst EPS revisions, insider buying
  4. score           - weighted components in [-1, +1]; the top N go to <data>/discover.json

Never raises into the caller; failures end up in discover.json["errors"].
"""
import math
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

DEFAULTS = {
    "enabled": True,
    "regions": ["us", "europe"],     # "us", "europe"
    "min_cap_eur_m": 300,            # market cap window (millions, quote currency ~ EUR/USD)
    "max_cap_eur_m": 15000,
    "count": 15,                     # how many ideas to keep
    "deep": 90,                      # how many candidates get the full fundamental check
    "weights": {"growth": 0.2, "quality": 0.15, "value": 0.15, "revisions": 0.15,
                "insiders": 0.1, "momentum": 0.15, "coverage": 0.1},
}
EUROPE = ["de", "fr", "nl", "be", "it", "es", "ch", "at", "se", "dk", "no", "fi", "gb", "ie", "pt"]
LABELS = {"growth": "Growth", "quality": "Quality", "value": "Valuation", "revisions": "EPS revisions",
          "insiders": "Insider buying", "momentum": "Momentum", "coverage": "Under the radar"}


def clip(x, lo=-1.0, hi=1.0):
    return max(lo, min(hi, x))


def num(v):
    try:
        v = float(v)
        return None if math.isnan(v) or math.isinf(v) else v
    except Exception:
        return None


def cfg_of(settings):
    c = {**DEFAULTS, **((settings or {}).get("discover") or {})}
    c["weights"] = {**DEFAULTS["weights"], **(c.get("weights") or {})}
    return c


# ------------------------------------------------------------------ 1. candidate pool
def screen_candidates(c, log, errors):
    import yfinance as yf
    from yfinance import EquityQuery as Q
    lo, hi = c["min_cap_eur_m"] * 1e6, c["max_cap_eur_m"] * 1e6
    pool = {}

    def add(quotes, src):
        for q in quotes or []:
            s = q.get("symbol")
            if not s or q.get("quoteType", "EQUITY") != "EQUITY":
                continue
            cap = num(q.get("marketCap"))
            if cap is None or cap < lo or cap > hi * 1.5:
                continue
            if s not in pool:
                pool[s] = {**q, "_src": [src]}
            elif src not in pool[s]["_src"]:
                pool[s]["_src"].append(src)

    def run_query(name, query, sort, size=250):
        try:
            r = yf.screen(query, size=size, sortField=sort, sortAsc=False)
            add(r.get("quotes"), name)
            log(f"discover: screen {name}: {len(r.get('quotes') or [])} hits")
        except Exception as e:
            errors.append(f"screen {name}: {str(e)[:120]}")

    base = [Q("btwn", ["intradaymarketcap", lo, hi]),
            Q("gt", ["totalrevenues1yrgrowth.lasttwelvemonths", 10]),
            Q("gt", ["returnonequity.lasttwelvemonths", 8])]
    if "us" in c["regions"]:
        run_query("us_growth", Q("and", base + [Q("eq", ["region", "us"]), Q("gt", ["intradayprice", 3]),
                                              Q("gt", ["avgdailyvol3m", 150000])]),
                  "totalrevenues1yrgrowth.lasttwelvemonths")
        run_query("us_eps", Q("and", base + [Q("eq", ["region", "us"]), Q("gt", ["intradayprice", 3]),
                                           Q("gt", ["epsgrowth.lasttwelvemonths", 15]),
                                           Q("gt", ["avgdailyvol3m", 150000])]),
                  "epsgrowth.lasttwelvemonths")
    if "europe" in c["regions"]:
        run_query("eu_growth", Q("and", base + [Q("is-in", ["region"] + EUROPE),
                                              Q("gt", ["avgdailyvol3m", 10000])]),
                  "totalrevenues1yrgrowth.lasttwelvemonths")
    for name in ("undervalued_growth_stocks", "growth_technology_stocks", "aggressive_small_caps"):
        try:
            r = yf.screen(name, count=100)
            add(r.get("quotes"), name)
        except Exception as e:
            errors.append(f"screen {name}: {str(e)[:120]}")
    return pool


# ------------------------------------------------------------------ 2. price pass
def price_pass(pool, log, errors):
    import yfinance as yf
    import pandas as pd
    syms = list(pool)
    closes = {}
    for i in range(0, len(syms), 100):
        chunk = syms[i:i + 100]
        try:
            df = yf.download(chunk + (["^GSPC", "^STOXX"] if i == 0 else []), period="14mo", interval="1d",
                             auto_adjust=True, progress=False, threads=True)
            cl = df["Close"] if isinstance(df.columns, pd.MultiIndex) else df[["Close"]].rename(columns={"Close": chunk[0]})
            for s in cl.columns:
                ser = cl[s].dropna()
                if len(ser) > 60:
                    closes[s] = ser
        except Exception as e:
            errors.append(f"prices: {str(e)[:120]}")
    bench = {"us": closes.get("^GSPC"), "eu": closes.get("^STOXX")}
    out = {}
    for s, q in pool.items():
        c = closes.get(s)
        if c is None:
            continue
        p = float(c.iloc[-1])
        m = {"price": p}
        if len(c) >= 252:
            m["mom12_1"] = float(c.iloc[-22] / c.iloc[-252] - 1)
        elif len(c) >= 130:
            m["mom12_1"] = float(c.iloc[-22] / c.iloc[0] - 1)
        if len(c) >= 200:
            m["above200"] = p / float(c.iloc[-200:].mean()) - 1
        b = bench["us"] if region_of(s) in ("US", "CA") else bench["eu"]
        if b is not None and len(c) >= 127 and len(b) >= 127:
            m["rs6m"] = float(c.iloc[-1] / c.iloc[-127] - 1) - float(b.iloc[-1] / b.iloc[-127] - 1)
        m["dd52"] = p / float(c.iloc[-252:].max()) - 1
        out[s] = m
    log(f"discover: prices for {len(out)}/{len(pool)} candidates")
    return out


def momentum_score(m):
    parts = []
    if m.get("mom12_1") is not None:
        x = m["mom12_1"]
        parts.append(clip(x / 0.8) if x < 1.5 else 0.3)         # very extended = less upside left
    if m.get("above200") is not None:
        a = m["above200"]
        parts.append(-0.6 if a < -0.1 else clip(a / 0.4) if a < 0.7 else 0.0)
    if m.get("rs6m") is not None:
        parts.append(clip(m["rs6m"] / 0.5))
    return sum(parts) / len(parts) if parts else None


# ------------------------------------------------------------------ 3. deep pass
def deep_one(sym):
    import yfinance as yf
    t = yf.Ticker(sym)
    d = {"info": {}, "rev": None, "ins": None}
    for attempt in range(2):
        try:
            d["info"] = t.info or {}
            break
        except Exception:
            time.sleep(1.5)
    try:
        r = t.eps_revisions
        if r is not None and len(r):
            up = down = 0.0
            for per in ("0y", "+1y"):
                if per in r.index:
                    up += num(r.loc[per].get("upLast30days")) or 0
                    down += num(r.loc[per].get("downLast30days")) or 0
            d["rev"] = (up, down)
    except Exception:
        pass
    try:
        ip = t.insider_purchases
        if ip is not None and len(ip):
            col0 = ip.columns[0]
            rows = {str(x).lower(): i for i, x in enumerate(ip[col0])}
            def get(label, col):
                i = rows.get(label)
                return num(ip.iloc[i][col]) if i is not None and col in ip.columns else None
            d["ins"] = {"buys": get("purchases", "Trans"), "sells": get("sales", "Trans"),
                        "net_pct": get("% net shares purchased (sold)", "Shares")}
    except Exception:
        pass
    return sym, d


def score_deep(q, m, d):
    i = d.get("info") or {}
    comp, disp = {}, {}
    # growth
    rg, eg = num(i.get("revenueGrowth")), num(i.get("earningsGrowth"))
    g = [clip((x - 0.05) / d_) for x, d_ in ((rg, 0.45), (eg, 0.8)) if x is not None]
    if g:
        comp["growth"] = sum(g) / len(g)
        disp["growth"] = " · ".join(f"{lbl} {x * 100:+.0f}%" for lbl, x in (("revenue", rg), ("EPS", eg)) if x is not None)
    # quality
    roe, pm, de = num(i.get("returnOnEquity")), num(i.get("profitMargins")), num(i.get("debtToEquity"))
    qs = []
    if roe is not None:
        qs.append(clip((roe - 0.08) / 0.30))
    if pm is not None:
        qs.append(clip(pm / 0.25))
    if qs:
        if de is not None and de > 150:
            qs.append(-0.8)
        comp["quality"] = sum(qs) / len(qs)
        disp["quality"] = " · ".join(x for x in (f"ROE {roe * 100:.0f}%" if roe is not None else "",
                                                 f"margin {pm * 100:.0f}%" if pm is not None else "",
                                                 f"debt/equity {de / 100:.1f}" if de is not None else "") if x)
    # value
    fpe, peg = num(i.get("forwardPE")), num(i.get("trailingPegRatio") or i.get("pegRatio"))
    vs = []
    if fpe is not None:
        vs.append(-0.6 if fpe <= 0 else clip((25 - fpe) / 20))
    if peg is not None and peg > 0:
        vs.append(clip((2.0 - peg) / 1.5))
    if vs:
        comp["value"] = sum(vs) / len(vs)
        if is_cyclical(i):          # cheap on peak earnings is not cheap
            comp["value"] = min(comp["value"], 0.2)
        disp["value"] = " · ".join(x for x in (f"fwd P/E {fpe:.1f}" if fpe is not None else "",
                                               f"PEG {peg:.2f}" if peg is not None and peg > 0 else "") if x)
    # revisions
    if d.get("rev") and sum(d["rev"]) > 0:
        up, down = d["rev"]
        comp["revisions"] = clip((up - down) / max(3.0, up + down))
        disp["revisions"] = f"{up:.0f} up / {down:.0f} down (30 d)"
    # insiders
    ins = d.get("ins")
    if ins and (ins.get("buys") or ins.get("sells")):
        b, s_, net = ins.get("buys") or 0, ins.get("sells") or 0, ins.get("net_pct")
        sc = clip((b - s_) / max(4.0, b + s_))
        if net is not None:
            sc = clip(0.5 * sc + 0.5 * clip(net * 20))
        comp["insiders"] = sc
        disp["insiders"] = f"{b:.0f} buys / {s_:.0f} sells (6 m)" + (f" · net {net * 100:+.1f}% of shares" if net is not None else "")
    # momentum
    ms = momentum_score(m)
    if ms is not None:
        comp["momentum"] = ms
        disp["momentum"] = " · ".join(x for x in (f"12-1 m {m['mom12_1'] * 100:+.0f}%" if m.get("mom12_1") is not None else "",
                                                  f"{m['above200'] * 100:+.0f}% vs 200 d" if m.get("above200") is not None else "",
                                                  f"vs index {m['rs6m'] * 100:+.0f}% (6 m)" if m.get("rs6m") is not None else "") if x)
    # under-followed
    n = num(i.get("numberOfAnalystOpinions"))
    n = 0 if n is None else n
    cap = num(i.get("marketCap")) or num(q.get("marketCap")) or 0
    cov = 1.0 if n <= 3 else 0.6 if n <= 6 else 0.2 if n <= 10 else -0.2 if n <= 18 else -0.6
    cov = clip(cov + (0.2 if cap < 2e9 else 0) - (0.2 if cap > 8e9 else 0))
    comp["coverage"] = cov
    disp["coverage"] = f"{n:.0f} analyst{'s' if n != 1 else ''} · cap {cap / 1e9:.1f} bn"
    return comp, disp, i


CYCLICAL = ("shipping", "oil & gas", "gold", "silver", "steel", "coal", "copper", "industrial metals",
            "aluminum", "agricultural", "uranium", "chemicals", "lumber", "marine")
SUFFIX = {"DE": "DE", "F": "DE", "PA": "FR", "AS": "NL", "BR": "BE", "MI": "IT", "MC": "ES", "SW": "CH", "VI": "AT",
          "ST": "SE", "CO": "DK", "OL": "NO", "HE": "FI", "L": "GB", "IR": "IE", "LS": "PT", "TO": "CA", "V": "CA"}


def is_cyclical(info):
    ind = f"{info.get('industry') or ''} {info.get('sector') or ''}".lower()
    return any(k in ind for k in CYCLICAL) or "energy" == (info.get("sector") or "").lower()


def region_of(sym):
    return "US" if "." not in sym else SUFFIX.get(sym.rsplit(".", 1)[1].upper(), sym.rsplit(".", 1)[1].upper())


def first_sentence(text, n=220):
    if not text:
        return ""
    s = text.split(". ")[0].strip()
    return (s[:n - 1] + "…") if len(s) > n else s + ("" if s.endswith(".") else ".")


# ------------------------------------------------------------------ main entry
def run(settings, exclude, log, engine_version=""):
    c = cfg_of(settings)
    errors = []
    t0 = time.time()
    pool = screen_candidates(c, log, errors)
    ex_sym = {s.upper() for s in exclude.get("symbols", [])}
    ex_names = {n for n in exclude.get("names", []) if n}
    def excluded(s, q):
        if s.upper() in ex_sym or s.split(".")[0].upper() in ex_sym:
            return True
        nm = (q.get("longName") or q.get("shortName") or "").lower().split(" ")[0]
        return bool(nm) and nm in ex_names
    pool = {s: q for s, q in pool.items() if not excluded(s, q)}
    prices = price_pass(pool, log, errors) if pool else {}

    # pre-rank: momentum + Yahoo's own growth/value hints, prefer names found by several screens
    pre = []
    for s, m in prices.items():
        q = pool[s]
        ms = momentum_score(m)
        if ms is None:
            continue
        hits = len(q["_src"])
        pe = num(q.get("forwardPE"))
        v = 0.0 if pe is None else (-0.5 if pe <= 0 else clip((28 - pe) / 15))
        pre.append((0.55 * ms + 0.25 * v + 0.2 * min(1, (hits - 1) / 2), s))
    pre.sort(reverse=True)
    deep_syms = [s for _, s in pre[: c["deep"]]]
    deep = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        for s, d in ex.map(deep_one, deep_syms):
            deep[s] = d
    log(f"discover: deep check of {len(deep)} candidates")

    items = []
    w = c["weights"]
    for s in deep_syms:
        q, m, d = pool[s], prices[s], deep[s]
        comp, disp, info = score_deep(q, m, d)
        wsum = sum(w[k] for k in comp)
        if wsum < 0.6 * sum(w.values()):
            continue
        score = sum(w[k] * v for k, v in comp.items()) / wsum
        ranked = sorted(comp.items(), key=lambda kv: -kv[1])
        items.append({
            "symbol": s,
            "name": info.get("longName") or q.get("longName") or q.get("shortName") or s,
            "exchange": q.get("fullExchangeName") or q.get("exchange") or "",
            "region": region_of(s),
            "currency": info.get("currency") or q.get("currency") or "",
            "price": round(m["price"], 4),
            "market_cap": num(info.get("marketCap")) or num(q.get("marketCap")),
            "sector": info.get("sector") or "", "industry": info.get("industry") or "",
            "analysts": num(info.get("numberOfAnalystOpinions")) or 0,
            "target_upside": (num(info.get("targetMeanPrice")) / m["price"] - 1) if num(info.get("targetMeanPrice")) else None,
            "score": round(score, 3),
            "coverage": round(wsum / sum(w.values()), 2),
            "components": {k: {"label": LABELS[k], "score": round(v, 2), "display": disp.get(k, "")} for k, v in comp.items()},
            "strengths": [LABELS[k] for k, v in ranked if v >= 0.4][:3],
            "risks": ([LABELS[k] for k, v in ranked[::-1] if v <= -0.3][:2]
                      + (["Cyclical – earnings may be near a peak"] if is_cyclical(info) else [])),
            "about": first_sentence(info.get("longBusinessSummary")),
            "found_by": q["_src"],
        })
    items.sort(key=lambda x: -x["score"])
    # variety: one listing per company, at most 2 ideas per industry
    seen_co, per_ind, picked = set(), {}, []
    for it in items:
        co = (it["name"] or "").lower().replace(",", "").split(" ")[0]
        ind = it["industry"] or it["symbol"]
        if co in seen_co or per_ind.get(ind, 0) >= 2:
            continue
        seen_co.add(co); per_ind[ind] = per_ind.get(ind, 0) + 1
        picked.append(it)
    items = picked
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "engine_version": engine_version,
        "criteria": {k: c[k] for k in ("regions", "min_cap_eur_m", "max_cap_eur_m", "count")},
        "pool": len(pool), "priced": len(prices), "deep": len(deep),
        "seconds": round(time.time() - t0),
        "items": items[: c["count"]],
        "errors": errors[:10],
    }


def demo(settings, engine_version=""):
    """Synthetic output for the demo dashboard (no network)."""
    import random
    rnd = random.Random(7)
    names = [("SMCI2", "Northfield Robotics"), ("GRDX", "GridEx Power Systems"), ("NUCL", "Halden Isotopes"),
             ("VRTO", "Vertoq Software"), ("MEDQ", "Medquant Diagnostics"), ("ORBX", "Orbix Space Components")]
    items = []
    for s, n in names:
        comp = {k: round(rnd.uniform(-0.3, 1), 2) for k in LABELS}
        sc = sum(DEFAULTS["weights"][k] * v for k, v in comp.items()) / sum(DEFAULTS["weights"].values())
        items.append({"symbol": s, "name": n, "exchange": "NASDAQ", "region": "US", "currency": "USD",
                      "price": round(rnd.uniform(8, 120), 2), "market_cap": rnd.uniform(4e8, 9e9),
                      "sector": rnd.choice(["Technology", "Industrials", "Healthcare"]), "industry": "Demo",
                      "analysts": rnd.randint(1, 12), "target_upside": rnd.uniform(-0.05, 0.5), "score": round(sc, 3),
                      "coverage": 1.0,
                      "components": {k: {"label": LABELS[k], "score": v, "display": "demo"} for k, v in comp.items()},
                      "strengths": [LABELS[k] for k, v in sorted(comp.items(), key=lambda kv: -kv[1]) if v >= 0.4][:3],
                      "risks": [], "about": "Demo company for the dashboard preview.", "found_by": ["demo"]})
    items.sort(key=lambda x: -x["score"])
    return {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "engine_version": engine_version,
            "criteria": {k: DEFAULTS[k] for k in ("regions", "min_cap_eur_m", "max_cap_eur_m", "count")},
            "pool": 0, "priced": 0, "deep": 0, "seconds": 0, "items": items, "errors": [], "demo": True}


if __name__ == "__main__":   # smoke test:  python discover.py
    import json
    import sys
    res = run({}, {"symbols": [], "names": set()}, lambda *a: print(*a, flush=True))
    print(json.dumps({k: v for k, v in res.items() if k != "items"}, indent=1))
    for it in res["items"]:
        print(f"{it['score']:+.2f} {it['symbol']:<10} {it['name'][:34]:<34} {it['region']} cap {(it['market_cap'] or 0) / 1e9:.1f}bn "
              + " ".join(f"{k[:3]}{v['score']:+.1f}" for k, v in it["components"].items()))
    sys.exit(0)
