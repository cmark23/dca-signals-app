#!/usr/bin/env python3
"""Convert rentablo depot booking exports (Export CSV on a depot's "Buchungen" tab)
into data/transactions.json rows.

  python scripts/import_rentablo.py data/transactions.json scalable=scalable.csv ing@4250=ing_4250.csv ...
  (broker@account keeps several depots at one broker apart)

Existing rows are kept; duplicates (same date, ISIN, kind, amount, broker) are skipped.
Buys already confirmed in the dashboard's To do (source "plan"/"manual") are matched
(same broker and asset, date within 4 days, amount within 3 %) and updated with the
broker's exact shares/amount instead of being added twice. Pass --settings data/settings.json
so ISINs can be matched to dashboard symbols.
Future-dated bookings (planned savings-plan runs) are skipped.
"""
import csv
import datetime as dt
import hashlib
import json
import sys

KIND = {"kauf": "buy", "einbuchung": "buy", "verkauf": "sell", "ausbuchung": "sell",
        "dividende": "dividend", "ausschüttung": "dividend", "zinsen": "dividend",
        "split": "split", "reverse split": "split"}


def num(s):
    s = (s or "").strip().replace(".", "").replace(",", ".")
    return float(s) if s else 0.0


def convert(path, broker, today, account=None):
    rows = []
    for r in csv.DictReader(open(path, encoding="utf-8-sig")):
        tkind = r["Transaktion"].strip().lower()
        kind = KIND.get(tkind)
        if kind is None and tkind in ("n/a", "") and num(r["Betrag"]) < 0 and abs(num(r["Betrag"])) < 50:
            kind = "fee"            # small unlabeled debits (custody fee / tax)
        d = dt.datetime.strptime(r["Datum"].strip(), "%d.%m.%Y").date()
        if kind is None or d > today:
            continue
        fx = num(r.get("Wechselkurs")) or 1.0
        cur = (r.get("Währung") or "EUR").strip()
        base = {"date": d.isoformat(), "isin": r["ISIN"].strip() or None, "symbol": "", "name": r["Name"].strip(),
                "broker": broker, "account": account, "source": "rentablo"}
        if kind == "split":
            n = num(r["Anzahl"])
            if n > 0:
                rows.append({**base, "kind": "split", "ratio": (1 / n) if tkind.startswith("reverse") else n,
                             "shares": 0, "amount": 0, "fees": 0, "apply": False,
                             "note": "broker data is usually already split-adjusted; set apply=true only if not"})
            continue
        amount = abs(num(r["Betrag"]))
        if cur != "EUR" and fx:
            amount = amount / fx
        typ = (r.get("Typ") or "").strip().lower()
        base["asset_type"] = "etf" if typ in ("etf", "etc", "etp", "fonds") else "stock" if typ.startswith("aktie") else None
        rows.append({**base, "kind": kind, "shares": abs(num(r["Anzahl"])) if kind in ("buy", "sell") else 0,
                     "amount": round(amount, 4), "fees": round(abs(num(r.get("Kommission"))) + abs(num(r.get("Steuern"))), 4),
                     "note": (r.get("Kommentar") or "").strip() or None})
    return rows


def key(t):
    return "|".join([t["date"], t.get("isin") or t.get("symbol") or "", t["kind"], f"{t.get('amount', 0):.2f}",
                     t.get("broker") or "", t.get("account") or "", f"{t.get('shares', 0):.6f}"])


def match_existing(t, existing, isin_map):
    sym = isin_map.get(t.get("isin") or "", None)
    d = dt.date.fromisoformat(t["date"])
    for e in existing:
        if e.get("source") == "rentablo" or e.get("kind") != t["kind"] or e.get("broker") != t["broker"]:
            continue
        same_asset = (t.get("isin") and e.get("isin") == t["isin"]) or (sym and e.get("symbol") == sym)
        if not same_asset or abs((dt.date.fromisoformat(e["date"]) - d).days) > 4:
            continue
        if abs(float(e.get("amount") or 0) - t["amount"]) <= max(1.0, 0.03 * t["amount"]):
            return e
    return None


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--settings=")]
    sp = next((a.split("=", 1)[1] for a in sys.argv[1:] if a.startswith("--settings=")), None)
    S = json.load(open(sp)) if sp else {}
    isin_map = S.get("isin_map") or {}
    # brokers whose bookings come from another source (e.g. Prosperity app) are skipped here
    skip = {b for b, c in (S.get("brokers") or {}).items() if c.get("import_source", "rentablo") != "rentablo"}
    out = args[0]
    today = dt.date.today()
    try:
        existing = json.load(open(out))
    except FileNotFoundError:
        existing = []
    seen = {key(t) for t in existing}
    added = 0
    counts = {}
    batch = []
    merged = 0
    for arg in args[1:]:
        broker, path = arg.split("=", 1)
        broker, _, account = broker.partition("@")
        if broker in skip:
            print(f"skipping {broker}: bookings come from {S['brokers'][broker].get('import_source')}")
            continue
        n = 0
        for t in convert(path, broker, today, account or None):
            k = key(t)
            if k in seen:          # only rows already in the file count as duplicates
                continue
            m = match_existing(t, existing, isin_map) if t["kind"] in ("buy", "sell") else None
            if m is not None:      # confirmed in the dashboard: adopt the broker's exact figures
                m.update({"shares": t["shares"], "amount": t["amount"], "fees": t["fees"], "date": t["date"],
                          "isin": t.get("isin"), "account": t.get("account"), "rentablo_synced": True})
                seen.add(k)
                merged += 1
                continue
            t["id"] = "rb_" + hashlib.sha1((k + str(len(existing))).encode()).hexdigest()[:12]
            batch.append((k, t))
            n += 1
        for k, t in batch:
            seen.add(k)
            existing.append(t)
        batch.clear()
        counts[broker] = counts.get(broker, 0) + n
        added += n
    existing.sort(key=lambda t: (t["date"], t.get("broker") or "", t.get("isin") or ""))
    json.dump(existing, open(out, "w"), ensure_ascii=False, indent=1)
    print(f"added {added}, merged {merged} -> {len(existing)} total", counts)


if __name__ == "__main__":
    main()
