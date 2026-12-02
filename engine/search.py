#!/usr/bin/env python3
"""Symbol search for the dashboard's "Add asset" dialog.

  python engine/search.py --data-dir data --query "Mirion" --request-id abc123

Writes data/search.json: {"query", "request_id", "at", "results": [...]}
"""
import argparse
import datetime as dt
import json
from pathlib import Path

TYPE = {"EQUITY": "stock", "ETF": "etf", "MUTUALFUND": "etf", "INDEX": "index",
        "CRYPTOCURRENCY": "crypto", "FUTURE": "commodity", "CURRENCY": "fx"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default="data")
    ap.add_argument("--query", required=True, help="one query, or several separated by ||")
    ap.add_argument("--validate", action="store_true", help="add last price/currency per listing (slower)")
    ap.add_argument("--request-id", default="")
    a = ap.parse_args()
    import yfinance as yf
    results, error = [], None
    for q_ in [x.strip() for x in a.query.split("||") if x.strip()]:
        try:
            quotes = yf.Search(q_, max_results=20, news_count=0).quotes or []
            for q in quotes:
                t = TYPE.get(q.get("quoteType"))
                if not t or not q.get("symbol"):
                    continue
                r = {"symbol": q["symbol"], "name": q.get("longname") or q.get("shortname") or q["symbol"],
                     "type": t, "exchange": q.get("exchDisp") or q.get("exchange"),
                     "sector": q.get("sectorDisp") or q.get("sector"), "query": q_}
                if a.validate:
                    try:
                        h = yf.Ticker(r["symbol"]).history(period="1mo")
                        h = h.dropna(how="all") if h is not None else None
                        r["days_with_data"] = 0 if h is None else int(len(h))
                        r["last"] = round(float(h["Close"].iloc[-1]), 4) if h is not None and len(h) else None
                        r["currency"] = yf.Ticker(r["symbol"]).fast_info.get("currency")
                    except Exception as e:
                        r["days_with_data"] = 0
                results.append(r)
        except Exception as e:  # report instead of failing the workflow
            error = f"{type(e).__name__}: {e}"
    out = {"query": a.query, "request_id": a.request_id,
           "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "results": results, "error": error}
    Path(a.data_dir).mkdir(parents=True, exist_ok=True)
    (Path(a.data_dir) / "search.json").write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    print(f"{len(results)} results for {a.query!r}")


if __name__ == "__main__":
    main()
