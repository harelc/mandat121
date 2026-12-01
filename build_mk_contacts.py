#!/usr/bin/env python3
"""Official MK contact / social / live-presence snapshot.

Source: the Knesset's own MK-lobby app API (the same endpoint that powers
main.knesset.gov.il/apps/mklobby/main/mks-attendance):
    GET https://www.knesset.gov.il/WebSiteApi/knessetapi/MkLobby/GetMkLobbyData120?lang=he

Per MK it publishes, officially: office Email (@knesset.gov.il), Phone, Fax,
Facebook, Twitter/X, Instagram ("Instegram" in their payload), YouTube,
WebsiteUrl (often TikTok/Telegram), birth year — and `IsPresent`: whether
the MK is currently in the Knesset building. That last field is a live
signal and is deliberately NOT stored here: the UI queries the same
endpoint live (ensureLivePresence in index.html, ~3 min cache), so a
daily snapshot of it was stale before it was even committed and churned
~90 diff lines in this file every run while contact fields stood still.
This builder therefore keeps only the contact/social fields, and writes
the file only when they (or the roster) actually changed — `fetched_at`
then means "contact data as of", not "fetched at". There is no OData
presence entity (verified against $metadata 2026-11-10) and no presence
history in this API — do not fabricate a time series from it.

Output: data/k{N}_contacts.json keyed by surname-first name (our MK key),
plus `_meta`. Only official, Knesset-published channels are kept.
Stdlib only. No auth, no secrets.

The feed always returns the *current* roster, whichever Knesset that
is. data/mk_contacts.json (no number) is the frozen final-K25
snapshot and is never written by this builder again; any --knesset
other than the current era (read from KNS_KnessetDates at runtime)
is refused, so a past roster file can never be silently overwritten
with today's names.
"""
from era_registry import knesset_type
import argparse
import json
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

URL = "https://www.knesset.gov.il/WebSiteApi/knessetapi/MkLobby/GetMkLobbyData120?lang=he"
HEADERS = {"Accept": "application/json", "User-Agent": "Mozilla/5.0 mandat121-build"}


def fetch_json(url, timeout=60):
    """GET JSON with retries on transient failures; None after exhaustion
    instead of raising. Contacts are an auxiliary snapshot with a good
    copy already published, so a flaky Knesset endpoint must never kill
    the daily build — run 46617196070 died exactly that way: one
    MkLobby read-timeout in this builder blocked committees, protocols,
    plenum search, events and the R2 publish for the whole run. The
    caller keeps the previous file and the next hourly run retries."""
    req = urllib.request.Request(url, headers=HEADERS)
    for attempt, delay in enumerate((0, 3, 10, 30)):
        if delay:
            time.sleep(delay)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:  # noqa: BLE001 - transient upstream, retry then degrade
            print(f"  fetch attempt {attempt + 1} failed ({e}); "
                  f"{'retrying' if attempt < 3 else 'giving up'}", file=sys.stderr)
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--knesset", type=knesset_type, required=True)
    kn = ap.parse_args().knesset
    # The lobby feed serves ONLY the current Knesset's roster, whichever
    # era that is — so this builder may only ever write the current
    # era's file. Any other --knesset would silently stamp today's
    # roster with a wrong era's number (and for 25 would overwrite the
    # frozen final snapshot the UI derives its roster from). Current
    # era is read from the feed of record, not hardcoded.
    era = fetch_json(
        "https://knesset.gov.il/OdataV4/ParliamentInfo/KNS_KnessetDates"
        "?$filter=IsCurrent%20eq%20true&$select=KnessetNum")
    if era is None:
        # Cannot verify the era — write nothing (an unverified write is
        # what the refusal below guards against) but do not fail the
        # build over a transient OData blip; the previous file stands.
        print("::warning::KNS_KnessetDates unreachable — keeping previous "
              "contacts snapshot, not writing.", file=sys.stderr)
        return 0
    rows = era.get("value", [])
    current = rows[0]["KnessetNum"] if rows else None
    if current is None or kn != current:
        print(f"REFUSED: --knesset {kn}, but the MK-lobby feed serves the "
              f"current Knesset ({current}) only.", file=sys.stderr)
        return 1
    out_path = Path(f"data/k{kn}_contacts.json")
    data = fetch_json(URL)
    if data is None:
        print("::warning::MkLobby feed unreachable — keeping previous "
              "contacts snapshot, not writing.", file=sys.stderr)
        return 0
    out = {}
    for m in data.get("mks", []):
        key = " ".join(f"{m.get('Lastname') or ''} {m.get('Firstname') or ''}".split())
        if not key:
            continue
        out[key] = {
            "mk_id": m.get("MkId"),
            "knesset_profile": (f"https://main.knesset.gov.il/mk/apps/mk/mk-personal-details/{m.get('MkId')}"
                                if m.get("MkId") else ""),
            "email": (m.get("Email") or "").strip(),
            "phone": (m.get("Phone") or "").strip(),
            "fax": (m.get("Fax") or "").strip(),
            "facebook": (m.get("Facebook") or "").strip(),
            "twitter": (m.get("Twitter") or "").strip(),
            "instagram": (m.get("Instegram") or "").strip(),
            "youtube": (m.get("Youtube") or "").strip(),
            "website": (m.get("WebsiteUrl") or "").strip(),
            "birth_year": m.get("YearDate"),
        }
    if not out:
        # An empty/garbled payload must never overwrite a good snapshot.
        print("::warning::MkLobby feed returned no MKs — keeping previous "
              "contacts snapshot, not writing.", file=sys.stderr)
        return 0
    payload = {
        "_meta": {
            "source": URL,
            "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "note": "Contact/social fields as officially published in the "
                    "Knesset MK-lobby app. IsPresent is not stored: presence "
                    "is queried live by the UI from the same endpoint.",
            "mks": len(out),
        },
        "by_name": out,
    }
    # Write only on real change (ignoring the fetched_at stamp): on a
    # quiet day this run is one request and no diff for the data bot.
    if out_path.exists():
        try:
            prev = json.loads(out_path.read_text("utf-8"))
            prev.get("_meta", {}).pop("fetched_at", None)
            new_cmp = json.loads(json.dumps(payload))
            new_cmp["_meta"].pop("fetched_at", None)
            if prev == new_cmp:
                print(f"UNCHANGED {out_path} — {len(out)} MKs, contact data identical")
                return 0
        except Exception:
            pass
    out_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    print(f"DONE {out_path} — {len(out)} MKs, "
          f"twitter {sum(bool(v['twitter']) for v in out.values())}, "
          f"facebook {sum(bool(v['facebook']) for v in out.values())}, "
          f"instagram {sum(bool(v['instagram']) for v in out.values())}, "
          f"email {sum(bool(v['email']) for v in out.values())}")


if __name__ == "__main__":
    sys.exit(main())
