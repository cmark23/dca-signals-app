"""To-do items: things that need the user to act.

Items live in data/todo.json. The engine proposes "wanted" items every run;
`sync` creates new ones, refreshes open ones, and marks open auto-items obsolete
once the reason disappears. The dashboard marks items done / dismissed.
"""
from __future__ import annotations

import datetime as dt
import hashlib

AUTO_RESOLVE = {"plan_change", "trim", "problem", "alert", "token"}
KEEP_CLOSED_DAYS = 120


def item_id(key):
    return "td_" + hashlib.sha1(key.encode()).hexdigest()[:10]


def sync(todo: list, wanted: list, today: dt.date):
    """Returns (todo, newly_created_items, reminders)."""
    by_key = {t["key"]: t for t in todo}
    wanted_keys = {w["key"] for w in wanted}
    created, reminders = [], []
    iso = today.isoformat()
    for w in wanted:
        cur = by_key.get(w["key"])
        if cur is None:
            item = {"id": item_id(w["key"]), "status": "open", "created": iso, "updated": iso, "reminded": None, **w}
            todo.append(item)
            created.append(item)
        elif cur["status"] == "open":
            for k in ("title", "detail", "due", "payload", "priority"):
                if k in w:
                    cur[k] = w[k]
            cur["updated"] = iso
        elif cur["status"] == "obsolete":       # reason came back
            cur.update({**w, "status": "open", "updated": iso})
            created.append(cur)
    for t in todo:
        if t["status"] == "open" and t["kind"] in AUTO_RESOLVE and t["key"] not in wanted_keys:
            t["status"] = "obsolete"
            t["updated"] = iso
    for t in todo:
        if t["status"] == "open" and t.get("due") and t not in created:
            days = (dt.date.fromisoformat(t["due"]) - today).days
            if days <= 1 and t.get("reminded") != iso:
                t["reminded"] = iso
                reminders.append(t)
    cutoff = (today - dt.timedelta(days=KEEP_CLOSED_DAYS)).isoformat()
    todo[:] = [t for t in todo if t["status"] == "open" or t.get("updated", iso) >= cutoff]
    return todo, created, reminders


def next_execution(day: int, today: dt.date) -> dt.date:
    """Next savings-plan execution date on `day` of the month (shifted off weekends)."""
    def on(y, m):
        d = dt.date(y, m, min(day, 28))
        while d.weekday() >= 5:
            d += dt.timedelta(days=1)
        return d
    d = on(today.year, today.month)
    if d < today:
        y, m = (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
        d = on(y, m)
    return d


def last_execution(day: int, today: dt.date) -> dt.date:
    d = next_execution(day, today)
    if d == today:
        return d
    y, m = (d.year - 1, 12) if d.month == 1 else (d.year, d.month - 1)
    prev = dt.date(y, m, min(day, 28))
    while prev.weekday() >= 5:
        prev += dt.timedelta(days=1)
    return prev
