#!/usr/bin/env python3
"""Refresh the homepage intro strip from the garage database.

Reads the machine types and brands you work on from garage.machine_model and
rewrites the list between the <!-- topics:start --> and <!-- topics:end -->
markers in index.html. Run it on the PC that hosts Postgres whenever you add
new machine models, then commit and push (or pass --push).

Connection: uses the claude_reader login (read-only) by default. The password
comes from your pgpass file (%APPDATA%\\postgresql\\pgpass.conf on Windows), so
nothing secret lives in this repo. Override with the PG* environment variables
(PGHOST, PGPORT, PGDATABASE, PGUSER) if needed.

Usage
-----
    python scripts/export_topics.py            # update index.html only
    python scripts/export_topics.py --dry-run  # print what would be shown
    python scripts/export_topics.py --push     # update, commit and push
"""

from __future__ import annotations

import argparse
import html
import os
import re
import subprocess
import sys
from pathlib import Path

import pandas as pd
import psycopg2

ROOT = Path(__file__).resolve().parent.parent
INDEX = ROOT / "index.html"

# Topics that have videos but aren't repair-job models in the database.
EXTRA_TOPICS = ["Snowblowers", "1986 Chevy C20"]

# YouTube playlist for each topic (keys: machine_type from the database, or an
# EXTRA_TOPICS label). A topic without a playlist is shown as plain text.
PLAYLISTS = {
    "Push Mower": "PLWXirdRQj5sMFpJiPWC8SiTjgT6qN_IT_",
    "Riding Mower": "PLWXirdRQj5sN0i1sOlIY8tGVj0HDbcQku",
    "Weedwacker": "PLWXirdRQj5sO-JISRx75sn7mOw7kHNaW8",
    "Trimmer Mower": "PLWXirdRQj5sO-JISRx75sn7mOw7kHNaW8",  # shares the Weedwacker playlist
    "Chainsaw": "PLWXirdRQj5sNZ9SNpn3THM46Sxabn0AZ1",
    "Generator": "PLWXirdRQj5sNgi8bfpwoOZgEszRb3HTWa",
    "Leaf Blower": "PLWXirdRQj5sPGp9B2Drtz2iPmss2fz0NR",
    "Tiller": "PLWXirdRQj5sPKNw-f-JCwSZR92emfkrUD",
    "Snowblowers": "PLZ3Bb8D2y6R4",
    "1986 Chevy C20": "PLWXirdRQj5sM3mCGOHRXgPK_8gKLD73BT",
}

QUERY = """
    select machine_type, make, count(*) as n_models
    from garage.machine_model
    group by machine_type, make
"""

START = "<!-- topics:start -->"
END = "<!-- topics:end -->"


def connect():
    return psycopg2.connect(
        host=os.environ.get("PGHOST", "localhost"),
        port=os.environ.get("PGPORT", "5432"),
        dbname=os.environ.get("PGDATABASE", "1264bra"),
        user=os.environ.get("PGUSER", "claude_reader"),
    )


def plural(machine_type: str) -> str:
    """'Push Mower' -> 'Push mowers'."""
    words = machine_type.strip().split()
    text = " ".join([words[0]] + [w.lower() for w in words[1:]])
    return text if text.endswith("s") else text + "s"


def load() -> pd.DataFrame:
    with connect() as conn:
        conn.set_session(readonly=True)
        with conn.cursor() as cur:
            cur.execute(QUERY)
            rows = cur.fetchall()
    df_models = pd.DataFrame(rows, columns=["machine_type", "make", "n_models"])
    df_models["make"] = df_models["make"].fillna("").str.strip()
    df_models["machine_type"] = df_models["machine_type"].str.strip()
    return df_models


def build(df_models: pd.DataFrame) -> tuple[list[tuple[str, str | None]], list[str]]:
    df_types = (
        df_models.groupby("machine_type", as_index=False)["n_models"].sum()
        .sort_values(["n_models", "machine_type"], ascending=[False, True])
    )
    df_types = df_types[~df_types["machine_type"].str.lower().isin(["", "other"])]
    types = [(plural(t), PLAYLISTS.get(t)) for t in df_types["machine_type"]]
    labels = {label for label, _ in types}
    types += [(x, PLAYLISTS.get(x)) for x in EXTRA_TOPICS if x not in labels]
    brands = sorted({m for m in df_models["make"] if m}, key=str.lower)
    return types, brands


def topic_html(label: str, playlist: str | None) -> str:
    text = html.escape(label)
    if not playlist:
        return f"<span>{text}</span>"
    url = "https://www.youtube.com/playlist?list=" + html.escape(playlist)
    return f'<span><a href="{url}" target="_blank" rel="noopener">{text}</a></span>'


def render(types: list[tuple[str, str | None]], brands: list[str]) -> str:
    pad = " " * 10
    spans = "".join(topic_html(label, pl) for label, pl in types)
    brand_spans = "".join(f"<span>{html.escape(b)}</span>" for b in brands)
    return (
        f"{START}\n"
        f'{pad}<div class="topics">{spans}</div>\n'
        f'{pad}<div class="topics brands"><em>Brands:</em>{brand_spans}</div>\n'
        f"{pad}{END}"
    )


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--push", action="store_true", help="commit and push index.html")
    args = ap.parse_args()

    types, brands = build(load())
    print("Types: ", ", ".join(f"{t} ({pl or 'no playlist'})" for t, pl in types))
    print("Brands:", ", ".join(brands))
    if args.dry_run:
        return 0

    page = INDEX.read_text(encoding="utf-8")
    pattern = re.compile(re.escape(START) + r".*?" + re.escape(END), re.S)
    if not pattern.search(page):
        print("Markers not found in index.html", file=sys.stderr)
        return 1
    new_page = pattern.sub(lambda _: render(types, brands), page, count=1)
    if new_page == page:
        print("index.html already up to date.")
        return 0
    INDEX.write_text(new_page, encoding="utf-8")
    print("Updated index.html")

    if args.push:
        git = ["git", "-C", str(ROOT)]
        subprocess.run(git + ["pull", "--ff-only"], check=True)
        subprocess.run(git + ["add", "index.html"], check=True)
        subprocess.run(git + ["commit", "-m", "Refresh intro topics from garage database"], check=True)
        subprocess.run(git + ["push"], check=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
