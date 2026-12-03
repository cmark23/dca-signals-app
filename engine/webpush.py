"""Built-in Web Push (no ntfy app needed).

The dashboard creates a VAPID key pair in the browser and stores it, together with one
subscription per device, in <data>/push.json of the user's PRIVATE data repo:

  {"vapid": {"public": "<b64url raw P-256 point>", "private": "<b64url raw d>", "subject": "https://..."},
   "subscriptions": [{"endpoint": "...", "keys": {"p256dh": "...", "auth": "..."}, "device": "Phone", "added": "2026-12-03"}]}

send_all() pushes to every device and drops subscriptions the push service reports as gone (404/410).
CLI (used by the failure step):  python webpush.py --data-dir data --title T --message M [--url U]
"""
import argparse
import json
import os
import sys
from pathlib import Path


def _log(*a):
    print("[webpush]", *a, flush=True)


def load(data_dir):
    p = Path(data_dir) / "push.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def send_all(data_dir, title, message, url="", tag="dca", priority=3):
    """Returns number of devices reached. Never raises."""
    cfg = load(data_dir)
    if not cfg or not cfg.get("subscriptions") or not (cfg.get("vapid") or {}).get("private"):
        return 0
    try:
        from pywebpush import webpush, WebPushException
    except Exception as e:  # pragma: no cover
        _log("pywebpush not installed:", e)
        return 0
    v = cfg["vapid"]
    sub_claim = v.get("subject") or "https://cmark23.github.io"
    if sub_claim.startswith("https://"):          # VAPID wants a bare origin (no path) or mailto:
        sub_claim = "https://" + sub_claim[8:].split("/")[0]
    payload = json.dumps({"title": title, "body": message, "url": url, "tag": tag,
                          "urgent": priority >= 4}, ensure_ascii=False)
    keep, sent = [], 0
    for sub in cfg["subscriptions"]:
        info = {"endpoint": sub.get("endpoint"), "keys": sub.get("keys") or {}}
        try:
            webpush(info, payload, vapid_private_key=v["private"],
                    vapid_claims={"sub": sub_claim},
                    ttl=24 * 3600, headers={"Urgency": "high" if priority >= 4 else "normal"}, timeout=20)
            sent += 1
            keep.append(sub)
        except WebPushException as e:
            code = getattr(getattr(e, "response", None), "status_code", None)
            if code in (404, 410):
                _log(f"removing expired device '{sub.get('device', '?')}' ({code})")
                continue
            _log(f"device '{sub.get('device', '?')}' failed: {code} {str(e)[:120]}")
            keep.append(sub)
        except Exception as e:
            _log(f"device '{sub.get('device', '?')}' failed: {str(e)[:160]}")
            keep.append(sub)
    if len(keep) != len(cfg["subscriptions"]):
        cfg["subscriptions"] = keep
        try:
            (Path(data_dir) / "push.json").write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        except Exception as e:
            _log("could not save push.json:", e)
    _log(f"sent to {sent}/{len(keep)} device(s)")
    return sent


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default="data")
    ap.add_argument("--title", required=True)
    ap.add_argument("--message", required=True)
    ap.add_argument("--url", default=os.environ.get("RUN_URL", ""))
    a = ap.parse_args()
    send_all(a.data_dir, a.title, a.message, a.url, tag="dca-fail", priority=4)
    sys.exit(0)
