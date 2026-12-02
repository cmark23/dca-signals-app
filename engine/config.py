"""Settings schema, defaults and migrations.

Every engine release can add options: `migrate()` upgrades old settings files and
fills in defaults for anything missing, so a user's settings never need re-entering.
"""
from __future__ import annotations

import copy

SCHEMA_VERSION = 2

ASSET_TYPES = ["stock", "etf", "index", "crypto", "commodity", "fx"]

# Which stock-score components make sense for which asset type
COMPONENTS_BY_TYPE = {
    "stock": ["trend", "momentum", "rel_strength", "revisions", "earnings_drift", "insider", "macd"],
    "etf": ["trend", "momentum", "rel_strength", "macd"],
    "index": ["trend", "momentum", "rel_strength", "macd"],
    "crypto": ["trend", "momentum", "rel_strength", "macd"],
    "commodity": ["trend", "momentum", "rel_strength", "macd"],
    "fx": ["trend", "momentum", "macd"],
}

DEFAULT_BENCHMARK = {"stock": "QQQ", "etf": "URTH", "index": "URTH", "crypto": "BTC-USD",
                     "commodity": "URTH", "fx": None}

ASSET_DEFAULTS = {
    "symbol": "", "name": "", "type": "stock", "broker": "scalable",
    "mode": "buy",              # buy | watch
    "amount": 50,               # € per month at Normal speed
    "plan_set_amount": None,    # what is currently set in the broker's savings plan
    "benchmark": None,          # None -> DEFAULT_BENCHMARK[type]
    "pe_high": None,
    "trim": True,               # False = never trim this asset (e.g. intentional overweight)
    "alerts": {"above": None, "below": None},
}

DEFAULTS = {
    "schema_version": SCHEMA_VERSION,
    "currency": "EUR",
    "base_amount": 50,
    "assets": [],
    "brokers": {
        "scalable": {"name": "Scalable Capital", "execution_day": 1, "lead_days": 3},
        "traderepublic": {"name": "Trade Republic", "execution_day": 2, "lead_days": 3},
        "ing": {"name": "ING", "execution_day": 1, "lead_days": 4},
    },
    "speeds": {"Pause": 0, "Slow": 0.5, "Normal": 1, "Fast": 2},
    "market": {
        "weights": {"vix_term": 0.4, "breadth": 0.35, "credit": 0.25},
        "fast_threshold": 0.35, "slow_threshold": -0.3,
        "vix_panic": 1.0, "vix_elevated": 0.95, "vix_complacent": 0.85,
        "breadth_universe": "sp500", "breadth_washout": 20, "breadth_weak": 35, "breadth_hot": 80,
        "credit_widening_pp": 0.75, "credit_high_level": 5.0, "credit_tight_level": 3.0,
        "proxy_falling_pct": 0.025, "proxy_stress_dd": 0.06,
    },
    "stock": {
        "weights": {"trend": 0.25, "momentum": 0.2, "rel_strength": 0.15, "revisions": 0.2,
                    "earnings_drift": 0.1, "insider": 0.1, "macd": 0.0},
        "strong_threshold": 0.4, "weak_threshold": -0.4, "min_coverage": 0.5,
        "momentum_scale": 0.25, "rs_scale": 0.15, "revision_scale": 0.05, "revision_period": "+1y",
        "drift_window_days": 75, "insider_lookback_days": 90,
    },
    "trim": {"ladder": [
        {"extension": 0.4, "label": "Trim 1", "pct": 10},
        {"extension": 0.6, "label": "Trim 2", "pct": 15},
        {"extension": 0.8, "label": "Trim 3", "pct": 20},
    ]},
    "hysteresis": {"confirm_days": 2},
    "news": {
        "lookback_days": 5, "block_days": 3,
        "negative_keywords": ["downgrade", "downgraded", "cut to", "lawsuit", "sued", "probe", "investigation",
                              "recall", "recalls", "cuts guidance", "lowers guidance", "guidance cut", "misses",
                              "miss", "fraud", "antitrust", "ban", "export restriction", "export restrictions",
                              "resigns", "steps down", "delay", "delayed", "plunge", "plunges", "tumbles",
                              "short seller", "layoffs", "explosion", "crash"],
        "positive_keywords": ["upgrade", "upgraded", "beats", "raises guidance", "record revenue", "contract",
                              "partnership", "approval", "approved", "buyback", "price target raised", "wins"],
    },
    "notifications": {
        "summary_day": 28,
        "notify_on_change": False,       # info pushes on every state change (off: only actions)
        "notify_actions": True,
        "reminder_days_before_due": 1,
        "token_expires": None,
        "problem_after_runs": 3,
    },
    "performance": {
        "benchmark": {"symbol": "^NDX", "name": "Nasdaq-100"},
        "track_plan_from": "2027-01-01",  # first savings-plan run to confirm via To do
    },
    "isin_map": {},
}


def deep_merge(defaults: dict, user: dict) -> dict:
    """Add keys from defaults that are missing in user (recursively). Never overwrites."""
    for k, v in defaults.items():
        if k not in user:
            user[k] = copy.deepcopy(v)
        elif isinstance(v, dict) and isinstance(user[k], dict) and k not in ("isin_map", "weights_override"):
            deep_merge(v, user[k])
    return user


def asset_benchmark(a: dict):
    return a.get("benchmark") or DEFAULT_BENCHMARK.get(a.get("type", "stock"))


def migrate(cfg: dict) -> tuple[dict, list[str]]:
    """Upgrade settings in place. Returns (settings, list of human-readable changes)."""
    notes = []
    v = cfg.get("schema_version", 1)
    if v < 2:
        base = cfg.get("base_amount", 50)
        bench = cfg.get("benchmark", "QQQ")
        assets = []
        for t in cfg.pop("tickers", []):
            assets.append({**copy.deepcopy(ASSET_DEFAULTS), "symbol": t["symbol"], "name": t.get("name") or t["symbol"],
                           "amount": base, "plan_set_amount": base, "benchmark": bench, "pe_high": t.get("pe_high")})
        cfg["assets"] = assets
        cfg.pop("benchmark", None)
        if "notifications" in cfg:
            cfg["notifications"]["notify_on_change"] = False
        cfg["schema_version"] = 2
        notes.append("Settings upgraded to v2: per-asset type, broker and amount; action-only notifications.")
    deep_merge(DEFAULTS, cfg)
    for a in cfg["assets"]:
        deep_merge(ASSET_DEFAULTS, a)
        a["symbol"] = a["symbol"].strip().upper()
        if a["type"] not in ASSET_TYPES:
            a["type"] = "stock"
        if a.get("plan_set_amount") is None and a["mode"] == "buy":
            a["plan_set_amount"] = a["amount"]
    return cfg, notes
