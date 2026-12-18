# primary-source-diff

**Watch a changelog feed without the silent failures.**

A single-file Python tool that diffs an Atom or RSS 2.0 feed against a saved
snapshot — and refuses to call a broken, empty, or half-vanished feed
"no change."

Built by [Pioneer Lab](https://x.com/pioneer_lab_jp) from a real monitoring
setup that watches primary sources (official changelogs) around the clock.
Every behaviour below was first found the hard way, in production, and is
covered by the fixtures in `examples/`.

## The problem

Feed monitoring looks trivial until it fails *quietly*:

1. **Format mismatch looks like silence.** An Atom-only parser fed an
   RSS 2.0 feed parses "successfully" — and returns 0 entries. The watcher
   reports "no change" forever. We found exactly this when adding a second
   source: one feed was Atom, the other was RSS 2.0, and the old parser
   returned `current=0, exit 0`.
2. **Silent edits are invisible to timestamps.** A publisher can rewrite an
   entry's body without changing its date. Comparing `updated` fields alone
   misses it; you need a content hash.
3. **Rolling windows re-include old entries.** Large feeds keep a rolling
   window (about 200 entries in one feed we watch). Old entries fall off —
   and later come back. A naive diff screams "NEW!" for a release from
   months ago. This happened to us four times before it was fixed in the
   tool instead of by hand.
4. **Mass disappearance should not be absorbed.** If more than half the
   snapshot vanishes at once, that is a feed anomaly, not a routine update.
   Overwriting the snapshot at that moment destroys the very record you
   need to investigate.

## What it does

- Parses **Atom and RSS 2.0**, detected from the feed's root element.
- Identifies entries by `id` / `guid` (falling back to `link`), and tracks
  `title`, `updated` / `pubDate`, and a **SHA-256 hash of the body**.
- Classifies every difference:
  - `NEW_FRESH` — genuinely new entry
  - `REINCLUDED_OLD` — an old entry that re-entered a rolling window
  - `CHANGED` — same entry, date or body hash differs (catches silent edits)
  - `REMOVED` — present in the snapshot, gone from the feed
- **Zero parsed entries is an error**, never "no change."
- **Mass removal is an abstention**: if more than 50% of the snapshot is
  gone, the tool reports `ABSTAIN_REMOVAL_MASS` and *refuses* to update
  the snapshot.
- **Unparseable dates fail toward waking a human**, not toward silence:
  a new entry whose date cannot be parsed is classified `NEW_FRESH`.

### How re-inclusion is decided

```
snapshot_max = newest parseable date among snapshot entries
NEW entry is REINCLUDED_OLD if  entry_date <= snapshot_max - 7 days
otherwise (including unparseable dates) it is NEW_FRESH
```

The 7-day threshold is deliberately conservative: it only suppresses
entries that are unambiguously old, and keeps late-arriving genuine
entries on the "wake me" side.

## Requirements

- Python 3.11 or newer
- Standard library only. No dependencies, nothing to install.

## Quick start

Seed a snapshot from a local feed file:

```bash
python3 primary_diff.py --feed examples/feed_base.xml \
    --snapshot snapshot.json --update
# NEW_FRESH ... (first run: every entry is new)
# SUMMARY  format=rss2.0 current=2 snapshot=0 new_fresh=2 ...
# SNAPSHOT_UPDATED        exit code 2
```

Run it again with the same feed — nothing changed:

```bash
python3 primary_diff.py --feed examples/feed_base.xml \
    --snapshot snapshot.json
# SUMMARY  format=rss2.0 current=2 snapshot=2 new_fresh=0 ...
#                         exit code 0
```

Or watch a live feed by URL (HTTPS only, 5 MB cap):

```bash
python3 primary_diff.py \
    --url https://example.com/changelog/feed.xml \
    --snapshot snapshot.json
```

Exactly one of `--feed` / `--url` is required. `--update` writes the
current feed back as the new snapshot — except when the tool abstains
(exit 3), where the update is refused no matter what.

## Output

One tab-separated line per difference, then a summary:

```
NEW_FRESH       Tue, 08 Dec 2026 00:00:00 GMT   0.175.0   g175
REINCLUDED_OLD  Sat, 29 Aug 2026 00:00:00 GMT   0.151.0   g151
CHANGED         Fri, 04 Dec 2026 00:00:00 GMT   0.174.0   g174
REMOVED         Mon, 01 Dec 2026 00:00:00 GMT   0.170.0   g170
SUMMARY  format=rss2.0 current=4 snapshot=2 new_fresh=1 reincluded=1 changed=0 removed=0 snapshot_max=2026-12-04T00:00:00+00:00
```

## Exit codes — the contract

The exit code *is* the API. A scheduler or hook reads only this:

| Exit | Meaning | What the caller should do |
|---:|---|---|
| 0 | No change | Stay silent. |
| 1 | Error: fetch/parse failed, or zero entries parsed | Log it. An inconclusive check is **not** "no change" — but it is not a change either. |
| 2 | Fresh, changed, or removed entries found | Wake / report, then re-run with `--update` to advance the snapshot. |
| 3 | Abstain: mass removal (>50% of snapshot gone) | Treat as a feed anomaly. The snapshot was **not** updated, even with `--update`. |
| 4 | Re-included old entries only | Re-run with `--update` to absorb them silently. **Never wake anyone for this.** |

> ⚠️ Exit 4 is the one callers most often get wrong. If your scheduler
> treats "anything non-zero" as an alert, exit 4 will page you for old
> news — forever, because without the absorbing `--update` run the same
> entries are re-detected on every poll. If it treats 4 as 0 and skips
> the update, same result. Absorb, silently.

## Wiring it into a scheduler

```bash
python3 primary_diff.py --url "$FEED_URL" --snapshot snapshot.json
case $? in
  0) ;;                                    # nothing happened
  4) python3 primary_diff.py --url "$FEED_URL" \
         --snapshot snapshot.json --update ;;   # absorb, silently
  2) notify "feed changed"                 # a human / agent looks now
     python3 primary_diff.py --url "$FEED_URL" \
         --snapshot snapshot.json --update ;;
  3) notify "FEED ANOMALY: mass removal" ;;     # do NOT update
  1) log "check inconclusive" ;;                # do NOT call it 'no change'
esac
```

Per-feed policy is worth setting once you know your feed: for a stable
Atom feed, every class can wake. For a rolling-window RSS feed, `CHANGED`
and `REMOVED` alone are usually rotation noise — absorb them and wake
only on `NEW_FRESH`. The tool reports the classes separately precisely
so that policy can live in the caller.

## Try the fixtures

`examples/` contains a five-file RSS sequence that walks through every
exit code: seed (`feed_base.xml`), silent edit (`feed_changed.xml`),
fresh + re-included together (`feed_fresh.xml`), re-included only
(`feed_reincluded.xml`, exit 4), and mass removal
(`feed_massremoval.xml` — run it against a snapshot seeded from
`feed_fresh.xml` to see exit 3).

## Field notes

This tool exists because each of its rules failed in the real world first:

- v1 (Atom-only) returned `0 entries, exit 0` on an RSS feed — the
  zero-entry guard (exit 1) is that bug, fixed.
- A watcher detected a new upstream release **about 27 minutes after
  publication**, where manual discovery had previously taken **4+ days**.
  Speed was not the hard part; trusting the signal was.
- Six old entries re-entering a rolling window caused four false
  wake-ups, each cleared by a human checking the feed head by hand —
  until the `REINCLUDED_OLD` class and exit 4 closed it inside one poll.

The pattern generalises beyond changelogs: any "watch this source and
tell me what changed" job needs a *third output* besides "changed" and
"unchanged" — **"I can't tell, and I won't pretend."** That is what
exit 1 and exit 3 are for.

## Status

Prototype v6, in daily production use by Pioneer Lab as part of a
primary-source watch. The 7-day re-inclusion threshold is a working
value, not a tuned one; we will revise it when a second real
re-inclusion case gives us the data to do it by measurement.

## License

MIT — see [LICENSE](LICENSE).
