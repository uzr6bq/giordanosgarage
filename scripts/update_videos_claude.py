#!/usr/bin/env python3
"""Refresh videos_claude.json for the Giordano's Garage homepage.

Run by .github/workflows/update-videos-claude.yml once a day (and on demand).
Uses only the Python standard library.

Sources
-------
* Latest uploads: the channel's public RSS feed (no key needed). It lists the
  15 newest uploads, flags Shorts by their /shorts/ link, and includes views.
* Top performing: if the YOUTUBE_API_KEY environment variable is set, every
  upload on the channel is ranked by view count via the YouTube Data API v3.
  Without a key, the script keeps the "top" list already in
  videos_claude.json and only refreshes the view counts it can see in RSS.

Usage
-----
    python scripts/update_videos_claude.py            # writes videos_claude.json
    YOUTUBE_API_KEY=... python scripts/update_videos_claude.py
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

CHANNEL_ID = "UCTGMTM02Jh3hHY-_pd-fJWg"
CHANNEL_HANDLE = "@GiordanosGarage"
TOP_COUNT = 6          # how many "most watched" cards to show
RECENT_COUNT = 4       # how many "more recent uploads" cards to show
INCLUDE_SHORTS = False # Shorts are skipped for the featured/top slots

ROOT = Path(__file__).resolve().parent.parent
OUTPUT = ROOT / "videos_claude.json"

RSS_URL = f"https://www.youtube.com/feeds/videos.xml?channel_id={CHANNEL_ID}"
API = "https://www.googleapis.com/youtube/v3"
NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
    "media": "http://search.yahoo.com/mrss/",
}
UA = {"User-Agent": "giordanosgarage-site-updater/1.0"}


RETRY_WAITS = (15, 60, 180)  # seconds to wait before each new try
MAX_STALE_DAYS = 3           # an outage longer than this fails the run


class SourceUnavailable(Exception):
    """YouTube kept answering with a temporary error."""


def http_get(url: str) -> bytes:
    req = urllib.request.Request(url, headers=UA)
    for wait in (*RETRY_WAITS, None):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.read()
        except urllib.error.HTTPError as err:
            if err.code != 429 and err.code < 500:
                raise  # a real problem, such as a wrong channel ID or API key
            reason = f"HTTP {err.code}"
        except (urllib.error.URLError, TimeoutError, ConnectionError) as err:
            reason = str(err)
        if wait is None:
            raise SourceUnavailable(reason)
        print(f"YouTube unavailable ({reason}); trying again in {wait}s.", file=sys.stderr)
        time.sleep(wait)


def saved_list_is_fresh() -> bool:
    try:
        updated = json.loads(OUTPUT.read_text())["updated"]
        saved = datetime.strptime(updated, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (OSError, ValueError, KeyError):
        return False
    return datetime.now(timezone.utc) - saved < timedelta(days=MAX_STALE_DAYS)


def thumb(video_id: str) -> str:
    return f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"


# --------------------------------------------------------------------------- RSS
def fetch_rss() -> list[dict]:
    root = ET.fromstring(http_get(RSS_URL))
    videos = []
    for entry in root.findall("atom:entry", NS):
        vid = entry.findtext("yt:videoId", namespaces=NS)
        link = entry.find("atom:link", NS).get("href", "")
        stats = entry.find("media:group/media:community/media:statistics", NS)
        desc = entry.findtext("media:group/media:description", default="", namespaces=NS)
        videos.append(
            {
                "id": vid,
                "title": entry.findtext("atom:title", namespaces=NS),
                "published": entry.findtext("atom:published", namespaces=NS),
                "views": int(stats.get("views", 0)) if stats is not None else None,
                "description": desc.strip().split("\n")[0][:220],
                "thumbnail": thumb(vid),
                "is_short": "/shorts/" in link,
            }
        )
    return videos


# ---------------------------------------------------------------- Data API (opt)
def api_get(path: str, **params) -> dict:
    params["key"] = os.environ["YOUTUBE_API_KEY"]
    return json.loads(http_get(f"{API}/{path}?{urllib.parse.urlencode(params)}"))


def iso_duration_seconds(value: str) -> int:
    # e.g. PT1H2M3S
    total, num = 0, ""
    for ch in value.replace("PT", "").replace("P", ""):
        if ch.isdigit():
            num += ch
        else:
            total += int(num or 0) * {"H": 3600, "M": 60, "S": 1, "D": 86400}.get(ch, 0)
            num = ""
    return total


def is_short_url(video_id: str) -> bool | None:
    """A Short answers /shorts/<id> with 200; a regular video redirects."""

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    opener = urllib.request.build_opener(NoRedirect)
    req = urllib.request.Request(f"https://www.youtube.com/shorts/{video_id}", headers=UA, method="HEAD")
    try:
        with opener.open(req, timeout=15) as resp:
            return resp.status == 200
    except urllib.error.HTTPError as err:
        return False if 300 <= err.code < 400 else None
    except Exception:
        return None


def fetch_all_with_api() -> list[dict]:
    uploads = "UU" + CHANNEL_ID[2:]
    ids, token = [], None
    while True:
        params = {"part": "contentDetails", "playlistId": uploads, "maxResults": 50}
        if token:
            params["pageToken"] = token
        page = api_get("playlistItems", **params)
        ids += [it["contentDetails"]["videoId"] for it in page.get("items", [])]
        token = page.get("nextPageToken")
        if not token:
            break

    videos = []
    for i in range(0, len(ids), 50):
        batch = api_get("videos", part="snippet,statistics,contentDetails", id=",".join(ids[i : i + 50]))
        for it in batch.get("items", []):
            seconds = iso_duration_seconds(it["contentDetails"]["duration"])
            short = is_short_url(it["id"]) if seconds <= 180 else False
            if short is None:
                short = seconds <= 60
            videos.append(
                {
                    "id": it["id"],
                    "title": it["snippet"]["title"],
                    "published": it["snippet"]["publishedAt"],
                    "views": int(it["statistics"].get("viewCount", 0)),
                    "description": it["snippet"].get("description", "").strip().split("\n")[0][:220],
                    "thumbnail": thumb(it["id"]),
                    "is_short": short,
                }
            )
    return videos


# --------------------------------------------------------------------------- main
def main() -> int:
    previous = json.loads(OUTPUT.read_text()) if OUTPUT.exists() else {}

    rss = fetch_rss()
    keep = [v for v in rss if INCLUDE_SHORTS or not v["is_short"]]
    if not keep:
        print("RSS feed had no regular videos; leaving file unchanged.", file=sys.stderr)
        return 1
    rss_views = {v["id"]: v["views"] for v in rss if v["views"] is not None}

    latest, recent = keep[0], keep[1 : 1 + RECENT_COUNT]

    if os.environ.get("YOUTUBE_API_KEY"):
        everything = [v for v in fetch_all_with_api() if INCLUDE_SHORTS or not v["is_short"]]
        top = sorted(everything, key=lambda v: v["views"], reverse=True)
        source = "youtube-data-api"
    else:
        top = previous.get("top", [])
        for v in top:  # refresh any counts RSS knows about
            if v["id"] in rss_views:
                v["views"] = rss_views[v["id"]]
        top = sorted(top, key=lambda v: v.get("views") or 0, reverse=True)
        source = "rss-plus-saved-top-list"

    top = [v for v in top if v["id"] != latest["id"]][:TOP_COUNT]

    data = {
        "channel": {
            "id": CHANNEL_ID,
            "handle": CHANNEL_HANDLE,
            "url": f"https://www.youtube.com/{CHANNEL_HANDLE}",
            "subscribe_url": f"https://www.youtube.com/{CHANNEL_HANDLE}?sub_confirmation=1",
        },
        "latest": latest,
        "recent": recent,
        "top": top,
        "top_source": source,
        "updated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }

    # Only rewrite when content (not just the timestamp) changed, so the
    # workflow doesn't make an empty-ish commit every day.
    strip = lambda d: {k: v for k, v in d.items() if k != "updated"}
    if strip(previous) == strip(data):
        print("No changes.")
        return 0
    OUTPUT.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    print(f"Wrote {OUTPUT.name}: latest={latest['id']} top={[v['id'] for v in top]} ({source})")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SourceUnavailable as err:
        if not saved_list_is_fresh():
            sys.exit(f"YouTube unavailable ({err}) and the saved list is over {MAX_STALE_DAYS} days old.")
        # "::warning::" shows on the run page without failing it.
        print(f"::warning::YouTube unavailable ({err}); keeping the saved list until the next run.")
