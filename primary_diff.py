#!/usr/bin/env python3
"""Primary-source feed diff detector v6 (prototype 006).

v5 adds FRESH vs REINCLUDED classification for NEW entries, motivated by
the real 2026-12-08 Codex event: six August entries re-entered the RSS
rolling window and v4 reported them as NEW, although the feed head was
already 0.174.0 (2026-12-04). A human had to check the head by hand.

Rule (fixed before testing):
  snapshot_max = newest parseable date among snapshot entries
  NEW entry is REINCLUDED_OLD if its date <= snapshot_max - 7 days
  NEW entry is NEW_FRESH otherwise, including when its date (or the
  snapshot's dates) cannot be parsed -- unparseable fails toward
  waking a human, never toward silence.
REINCLUDED_OLD alone produces exit 4 (absorb silently): the hook
must run --update and stay silent. v5 returned exit 0 here, which the
existing hook treats as "nothing happened" and never absorbs, so the
same re-included set would be re-detected on every poll forever.

v4 behaviour preserved: CHANGED / REMOVED detection, mass-removal
ABSTAIN (removed > 50% of snapshot -> exit 3, update refused),
zero-entry parse is ERROR exit 1.
Exit: 0 = no change, 2 = fresh/changed/removed,
1 = error, 3 = abstain (mass removal), 4 = reincluded-old only
(absorb into snapshot, do not wake).
"""
import argparse, hashlib, json, sys, urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime

ATOM = "{http://www.w3.org/2005/Atom}"
CONTENT = "{http://purl.org/rss/1.0/modules/content/}encoded"
MAX_BYTES = 5_000_000
REINCLUDED_AGE = timedelta(days=7)

def sha(text):
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()

def parse_atom(root):
    entries = {}
    for e in root.findall(f"{ATOM}entry"):
        eid = (e.findtext(f"{ATOM}id") or "").strip()
        if not eid:
            continue
        c = e.find(f"{ATOM}content")
        entries[eid] = {"title": (e.findtext(f"{ATOM}title") or "").strip(),
                        "updated": (e.findtext(f"{ATOM}updated") or "").strip(),
                        "sha256": sha(c.text if c is not None and c.text else "")}
    return entries

def parse_rss(root):
    entries = {}
    channel = root.find("channel")
    if channel is None:
        return entries
    for item in channel.findall("item"):
        g = item.find("guid")
        eid = (g.text or "").strip() if g is not None and g.text else (item.findtext("link") or "").strip()
        if not eid:
            continue
        entries[eid] = {"title": (item.findtext("title") or "").strip(),
                        "updated": (item.findtext("pubDate") or "").strip(),
                        "sha256": sha(item.findtext(CONTENT) or item.findtext("description") or "")}
    return entries

def parse_feed_bytes(data):
    root = ET.fromstring(data)
    if root.tag == f"{ATOM}feed":
        return parse_atom(root), "atom"
    if root.tag == "rss":
        return parse_rss(root), "rss2.0"
    raise ValueError(f"unsupported feed root: {root.tag}")

def fetch(url, timeout):
    if not (url.startswith("https://") or url.startswith("http://127.0.0.1") or url.startswith("http://localhost")):
        raise ValueError("only https:// (or local test http) URLs are allowed")
    req = urllib.request.Request(url, headers={"User-Agent": "pioneer-lab-primary-diff/6"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("feed too large")
    if not data:
        raise ValueError("empty response body")
    return data

def to_dt(s):
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        try:
            dt = parsedate_to_datetime(s)
        except Exception:
            return None
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--feed"); ap.add_argument("--url")
    ap.add_argument("--snapshot", required=True)
    ap.add_argument("--update", action="store_true")
    ap.add_argument("--timeout", type=float, default=15.0)
    args = ap.parse_args()
    if bool(args.feed) == bool(args.url):
        print("ERROR exactly one of --feed / --url is required"); return 1
    try:
        current, fmt = parse_feed_bytes(fetch(args.url, args.timeout) if args.url else open(args.feed, "rb").read())
    except Exception as ex:
        print(f"ERROR fetch/parse feed: {ex}"); return 1
    if not current:
        print(f"ERROR zero entries parsed (format={fmt})"); return 1
    try:
        with open(args.snapshot, encoding="utf-8") as f:
            snap = json.load(f).get("entries", {})
    except FileNotFoundError:
        snap = {}
    except Exception as ex:
        print(f"ERROR read snapshot: {ex}"); return 1

    snap_dates = [d for d in (to_dt(v.get("updated")) for v in snap.values()) if d]
    snap_max = max(snap_dates) if snap_dates else None

    fresh, reincluded = [], []
    for eid in current:
        if eid in snap:
            continue
        dt = to_dt(current[eid]["updated"])
        if snap_max is not None and dt is not None and dt <= snap_max - REINCLUDED_AGE:
            reincluded.append(eid)
        else:
            fresh.append(eid)
    changed = [e for e in current if e in snap and (current[e]["updated"] != snap[e].get("updated") or current[e]["sha256"] != snap[e].get("sha256"))]
    removed = [e for e in snap if e not in current]

    for eid in sorted(fresh): print(f"NEW_FRESH\t{current[eid]['updated']}\t{current[eid]['title']}\t{eid}")
    for eid in sorted(reincluded): print(f"REINCLUDED_OLD\t{current[eid]['updated']}\t{current[eid]['title']}\t{eid}")
    for eid in sorted(changed): print(f"CHANGED\t{current[eid]['updated']}\t{current[eid]['title']}\t{eid}")
    for eid in sorted(removed): print(f"REMOVED\t{snap[eid].get('updated','')}\t{snap[eid].get('title','')}\t{eid}")
    print(f"SUMMARY\tformat={fmt} current={len(current)} snapshot={len(snap)} new_fresh={len(fresh)} reincluded={len(reincluded)} changed={len(changed)} removed={len(removed)} snapshot_max={snap_max.isoformat() if snap_max else 'none'}")
    if snap and len(removed) > len(snap) / 2:
        print(f"ABSTAIN_REMOVAL_MASS\tremoved={len(removed)}/{len(snap)} (>50%); snapshot update refused")
        return 3
    if args.update:
        with open(args.snapshot, "w", encoding="utf-8") as f:
            json.dump({"entries": current}, f, ensure_ascii=False, indent=1, sort_keys=True)
        print("SNAPSHOT_UPDATED")
    if fresh or changed or removed:
        return 2
    return 4 if reincluded else 0

if __name__ == "__main__":
    sys.exit(main())
