"""Company & financials profiles for the asset detail page -> <data>/profiles.json

Per tracked asset (Yahoo Finance via yfinance):
  stocks  - business summary, key figures, 4y annual + 8q quarterly revenue / net income / operating margin,
            free cash flow, balance sheet, share-count change, analysts (ratings, targets, surprises),
            ownership & insiders, short interest, next earnings date, industry peer medians, quick read
  ETFs    - description, costs, size, top holdings, sector split
  indices - description
Refreshed weekly and on manual runs (see signals.run_profiles). Never raises.
"""
import math
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

PEER_FIELDS = {  # key -> (yahoo info field, higher_is_better)
    "rev_growth": ("revenueGrowth", True), "eps_growth": ("earningsGrowth", True),
    "gross_margin": ("grossMargins", True), "op_margin": ("operatingMargins", True),
    "net_margin": ("profitMargins", True), "roe": ("returnOnEquity", True),
    "fwd_pe": ("forwardPE", False), "ev_sales": ("enterpriseToRevenue", False),
    "peg": ("trailingPegRatio", False), "div_yield": ("dividendYield", True),
}


def num(v, nd=None):
    try:
        v = float(v)
        if math.isnan(v) or math.isinf(v):
            return None
        return round(v, nd) if nd is not None else v
    except Exception:
        return None


def pct_to_frac(v):
    """Yahoo's dividendYield is given in percent (0.33 = 0.33 %)"""
    return None if v is None else round(v / 100, 5)


def safe(f, default=None):
    try:
        r = f()
        return default if r is None else r
    except Exception:
        return default


def _row(df, *names):
    """first matching row of a yfinance statement as {date: value}, oldest first"""
    if df is None or getattr(df, "empty", True):
        return {}
    for n in names:
        if n in df.index:
            s = df.loc[n].dropna()
            return {c.strftime("%Y-%m-%d"): float(v) for c, v in sorted(s.items())}
    return {}


def series(t, quarterly):
    inc = safe(lambda: t.quarterly_income_stmt if quarterly else t.income_stmt)
    cf = safe(lambda: t.quarterly_cashflow if quarterly else t.cashflow)
    rev = _row(inc, "Total Revenue", "Operating Revenue")
    ni = _row(inc, "Net Income", "Net Income Common Stockholders")
    op = _row(inc, "Operating Income", "Total Operating Income As Reported")
    fcf = _row(cf, "Free Cash Flow")
    dates = sorted(rev)[-(8 if quarterly else 4):]
    out = []
    for d in dates:
        r = rev.get(d)
        out.append({"date": d, "revenue": r, "net_income": ni.get(d), "fcf": fcf.get(d),
                    "op_margin": (op[d] / r) if r and op.get(d) is not None else None})
    return out


def share_change(t):
    bs = safe(lambda: t.balance_sheet)
    sh = _row(bs, "Ordinary Shares Number", "Share Issued")
    ds = sorted(sh)
    if len(ds) >= 2 and sh[ds[0]]:
        yrs = max(1.0, (datetime.fromisoformat(ds[-1]) - datetime.fromisoformat(ds[0])).days / 365.25)
        return (sh[ds[-1]] / sh[ds[0]]) ** (1 / yrs) - 1
    return None


def analysts(t, price):
    out = {}
    rec = safe(lambda: t.recommendations)
    if rec is not None and len(rec):
        r = rec.iloc[0]
        out["ratings"] = {k: int(r.get(k, 0) or 0) for k in ("strongBuy", "buy", "hold", "sell", "strongSell")}
    tg = safe(lambda: t.analyst_price_targets, {}) or {}
    if tg.get("mean"):
        out["target"] = {k: num(tg.get(k), 2) for k in ("low", "mean", "median", "high")}
        if price:
            out["target"]["upside"] = num(tg["mean"] / price - 1, 4)
    eh = safe(lambda: t.earnings_history)
    if eh is not None and len(eh):
        rows = []
        for idx, r in eh.sort_index().tail(4).iterrows():
            rows.append({"quarter": idx.strftime("%Y-%m-%d") if hasattr(idx, "strftime") else str(idx),
                         "actual": num(r.get("epsActual"), 3), "estimate": num(r.get("epsEstimate"), 3),
                         "surprise": num(r.get("surprisePercent"), 4)})
        out["surprises"] = rows
    return out


def ownership(t, info):
    out = {"insiders_pct": num(info.get("heldPercentInsiders"), 4),
           "institutions_pct": num(info.get("heldPercentInstitutions"), 4),
           "short_pct_float": num(info.get("shortPercentOfFloat"), 4),
           "short_ratio_days": num(info.get("shortRatio"), 2)}
    ip = safe(lambda: t.insider_purchases)
    if ip is not None and len(ip):
        col0 = ip.columns[0]
        rows = {str(x).lower(): i for i, x in enumerate(ip[col0])}

        def get(label, col):
            i = rows.get(label)
            return num(ip.iloc[i][col]) if i is not None and col in ip.columns else None
        out["insider_6m"] = {"buys": get("purchases", "Trans"), "sells": get("sales", "Trans"),
                             "net_pct": get("% net shares purchased (sold)", "Shares")}
    return out


def next_earnings(t):
    cal = safe(lambda: t.calendar, {}) or {}
    d = cal.get("Earnings Date")
    if isinstance(d, list) and d:
        d = d[0]
    return d.isoformat() if hasattr(d, "isoformat") else None


def peers(yf, info, self_sym, n=10):
    """median of PEER_FIELDS over the industry's largest companies (Yahoo industry page)"""
    key = info.get("industryKey")
    if not key:
        return None
    top = safe(lambda: yf.Industry(key).top_companies)
    if top is None or not len(top):
        return None
    me = (info.get("longName") or info.get("shortName") or "").lower().split(" ")[0]
    names = top["name"] if "name" in top.columns else {}
    syms = [s for s in list(top.index)[: n + 4] if s.upper() != self_sym.upper()
            and not (me and str(names.get(s, "")).lower().split(" ")[0] == me)][:n]

    def get(s):
        return safe(lambda: yf.Ticker(s).info, {}) or {}
    with ThreadPoolExecutor(max_workers=5) as ex:
        infos = list(ex.map(get, syms))
    med = {}
    for k, (f, _) in PEER_FIELDS.items():
        vals = [num(i.get(f)) for i in infos if num(i.get(f)) is not None]
        if k == "div_yield":
            vals = [pct_to_frac(v) for v in vals]
        if k == "fwd_pe":
            vals = [v for v in vals if 0 < v < 400]
        if len(vals) >= 3:
            med[k] = round(statistics.median(vals), 4)
    return {"industry": info.get("industry"), "n": len([i for i in infos if i]), "symbols": syms, "median": med}


def quick_read(k, sh_chg, peer, own=None):
    """automatic strengths / watch points from the key figures"""
    good, watch = [], []
    pm = (peer or {}).get("median", {})
    g, eg = k.get("rev_growth"), k.get("eps_growth")
    if g is not None:
        if g >= 0.2:
            good.append(f"Revenue growing {g * 100:.0f}% a year")
        elif g < -0.02:
            watch.append(f"Revenue shrinking ({g * 100:.0f}%)")
    if k.get("op_margin") is not None:
        if k["op_margin"] >= 0.25:
            good.append(f"High operating margin ({k['op_margin'] * 100:.0f}%)")
        elif k["op_margin"] < 0:
            watch.append("Operating loss")
    if k.get("net_cash") is not None and k.get("market_cap"):
        if k["net_cash"] > 0:
            good.append("Net cash on the balance sheet")
        elif -k["net_cash"] > 0.3 * k["market_cap"]:
            watch.append("High net debt")
    if k.get("fcf") is not None:
        if k["fcf"] < 0:
            watch.append("Burning cash (negative free cash flow)")
        elif k.get("revenue") and k["fcf"] / k["revenue"] > 0.2:
            good.append("Strong free cash flow")
    if sh_chg is not None:
        if sh_chg > 0.02:
            watch.append(f"Share count up {sh_chg * 100:.1f}%/yr (dilution)")
        elif sh_chg < -0.01:
            good.append(f"Buying back shares ({sh_chg * 100:.1f}%/yr)")
    pe, peg = k.get("fwd_pe"), k.get("peg")
    if pe is not None and pm.get("fwd_pe") and pe > 0:
        if pe > 1.6 * pm["fwd_pe"]:
            watch.append(f"Valuation high vs. peers (fwd P/E {pe:.0f} vs {pm['fwd_pe']:.0f})")
        elif pe < 0.75 * pm["fwd_pe"]:
            good.append(f"Cheaper than peers (fwd P/E {pe:.0f} vs {pm['fwd_pe']:.0f})")
    elif pe is not None and pe > 60:
        watch.append(f"High valuation (fwd P/E {pe:.0f})")
    if peg is not None and 0 < peg < 1.2:
        good.append(f"Growth at a fair price (PEG {peg:.1f})")
    if eg is not None and g is not None and g > 0.1 and eg < 0:
        watch.append("Earnings falling despite revenue growth")
    own = own or {}
    sp = own.get("short_pct_float")
    if sp is not None and sp >= 0.10:
        watch.append(f"High short interest ({sp * 100:.0f}% of float)")
    ins = own.get("insider_6m") or {}
    b, sl = ins.get("buys") or 0, ins.get("sells") or 0
    if b >= 2 and b > sl:
        good.append(f"Insiders buying ({b:.0f} purchases in 6 m)")
    return good[:3], watch[:4]


def stock_profile(yf, sym, info, with_peers):
    t = yf.Ticker(sym)
    price = num(info.get("currentPrice") or info.get("regularMarketPrice"))
    cash, debt = num(info.get("totalCash")), num(info.get("totalDebt"))
    k = {
        "market_cap": num(info.get("marketCap")), "revenue": num(info.get("totalRevenue")),
        "rev_growth": num(info.get("revenueGrowth"), 4), "eps_growth": num(info.get("earningsGrowth"), 4),
        "gross_margin": num(info.get("grossMargins"), 4), "op_margin": num(info.get("operatingMargins"), 4),
        "net_margin": num(info.get("profitMargins"), 4), "roe": num(info.get("returnOnEquity"), 4),
        "fcf": num(info.get("freeCashflow")), "net_cash": (cash - debt) if cash is not None and debt is not None else None,
        "debt_equity": num(info.get("debtToEquity"), 1), "fwd_pe": num(info.get("forwardPE"), 2),
        "peg": num(info.get("trailingPegRatio") or info.get("pegRatio"), 2),
        "ev_sales": num(info.get("enterpriseToRevenue"), 2), "div_yield": num(info.get("dividendYield"), 4),
        "beta": num(info.get("beta"), 2),
    }
    k["div_yield"] = pct_to_frac(k["div_yield"])
    q = safe(lambda: series(t, True), [])
    a = safe(lambda: series(t, False), [])
    q_fcf = [x["fcf"] for x in q[-4:] if x.get("fcf") is not None]
    if len(q_fcf) == 4:
        k["fcf"] = sum(q_fcf)
    elif a and a[-1].get("fcf") is not None:
        k["fcf"] = a[-1]["fcf"]
    sh = share_change(t)
    k["share_change"] = num(sh, 4)
    peer = safe(lambda: peers(yf, info, sym)) if with_peers else None
    own = safe(lambda: ownership(t, info), {})
    good, watch = quick_read(k, sh, peer, own)
    return {
        "kind": "stock", "name": info.get("longName") or info.get("shortName") or sym,
        "summary": info.get("longBusinessSummary") or "", "sector": info.get("sector"), "industry": info.get("industry"),
        "country": info.get("country"), "employees": info.get("fullTimeEmployees"), "website": info.get("website"),
        "currency": info.get("financialCurrency") or info.get("currency"), "price_currency": info.get("currency"),
        "price": price, "next_earnings": next_earnings(t), "key": k, "peers": peer,
        "annual": a, "quarterly": q,
        "analysts": safe(lambda: analysts(t, price), {}), "ownership": own,
        "strengths": good, "watch": watch,
    }


def fund_profile(yf, sym, info):
    t = yf.Ticker(sym)
    fd = safe(lambda: t.funds_data)
    top = safe(lambda: fd.top_holdings)
    holdings = []
    if top is not None and len(top):
        for s, r in top.head(10).iterrows():
            holdings.append({"symbol": s, "name": str(r.get("Name") or s), "weight": num(r.get("Holding Percent"), 4)})
    sectors = safe(lambda: fd.sector_weightings, {}) or {}
    ov = safe(lambda: fd.fund_overview, {}) or {}
    ops = safe(lambda: fd.fund_operations)
    ter = num(info.get("netExpenseRatio") or info.get("annualReportExpenseRatio"))
    if ter is None and ops is not None and len(ops):
        ter = safe(lambda: num(ops.loc["Annual Report Expense Ratio"].iloc[0]))
    if ter is not None and ter > 0.05:      # given in percent
        ter = ter / 100
    desc = safe(lambda: fd.description, "") or info.get("longBusinessSummary") or ""
    return {
        "kind": "fund", "name": info.get("longName") or info.get("shortName") or sym, "summary": desc,
        "family": info.get("fundFamily") or ov.get("family"), "category": info.get("category") or ov.get("categoryName"),
        "currency": info.get("currency"), "size": num(info.get("totalAssets") or info.get("netAssets")),
        "ter": num(ter, 5), "yield": num(info.get("yield"), 4), "inception": info.get("fundInceptionDate"),
        "holdings": holdings, "sectors": {k: num(v, 4) for k, v in sectors.items() if num(v)},
        "strengths": [], "watch": [],
    }


def one(yf, a, with_peers):
    sym = a["symbol"]
    info = safe(lambda: yf.Ticker(sym).info, {}) or {}
    qt = (info.get("quoteType") or "").upper()
    if a.get("type") in ("etf", "fund") or qt in ("ETF", "MUTUALFUND"):
        p = fund_profile(yf, sym, info)
    elif a.get("type") == "index" or qt == "INDEX":
        p = {"kind": "index", "name": info.get("longName") or info.get("shortName") or sym,
             "summary": info.get("longBusinessSummary") or "", "strengths": [], "watch": []}
    elif qt in ("CRYPTOCURRENCY",) or a.get("type") == "crypto":
        p = {"kind": "crypto", "name": info.get("name") or info.get("shortName") or sym,
             "summary": info.get("description") or "", "key": {"market_cap": num(info.get("marketCap")),
             "supply": num(info.get("circulatingSupply"))}, "strengths": [], "watch": []}
    else:
        p = stock_profile(yf, sym, info, with_peers)
    p["symbol"] = sym
    p["updated"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    p["has_data"] = bool(info)
    return sym, p


def run(assets, log, prev=None, with_peers=True):
    import yfinance as yf
    t0 = time.time()
    prev = (prev or {}).get("assets", {})
    out = {}
    with ThreadPoolExecutor(max_workers=3) as ex:
        for sym, p in ex.map(lambda a: safe(lambda: one(yf, a, with_peers), (a["symbol"], None)), assets):
            if p and p.get("has_data"):
                out[sym] = p
            elif sym in prev:              # keep last good profile if Yahoo had a bad moment
                out[sym] = {**prev[sym], "stale": True}
            else:
                out[sym] = {"symbol": sym, "kind": "unknown", "has_data": False, "summary": "", "strengths": [], "watch": []}
    log(f"profiles: {sum(1 for p in out.values() if p.get('has_data'))}/{len(assets)} assets in {time.time() - t0:.0f} s")
    return {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "assets": out}


if __name__ == "__main__":       # smoke test: python company.py GOOGL SPCX EUNL.DE ^NDX
    import json
    import sys
    res = run([{"symbol": s} for s in sys.argv[1:]], print)
    for s, p in res["assets"].items():
        q = {k: v for k, v in p.items() if k != "summary"}
        print("PROFILE", s, json.dumps(q, default=str)[:6000])
