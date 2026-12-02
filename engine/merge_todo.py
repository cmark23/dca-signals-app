"""Merge two todo.json versions: union by id; a user's done/dismissed status always wins."""
import json
import sys

ours = json.load(open(sys.argv[1]))
theirs = json.load(open(sys.argv[2]))
by_id = {t["id"]: t for t in ours}
for t in theirs:
    o = by_id.get(t["id"])
    if o is None:
        by_id[t["id"]] = t
    elif t.get("status") in ("done", "dismissed"):
        o.update({k: t[k] for k in ("status", "updated", "resolution") if k in t})
print(json.dumps(list(by_id.values()), ensure_ascii=False, indent=2))
