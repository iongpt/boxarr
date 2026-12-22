"""Netflix's weekly Top 10 as a file: views worldwide, with back issues."""

import csv
import io
import re
from datetime import date, timedelta
from typing import Dict, List, Optional

from .base import Chart, Entry, Get, LayoutChanged, Source

URL = "https://www.netflix.com/tudum/top10/data/all-weeks-global.tsv"
# A film needs this many views in the week.
MIN_VIEWS = 10_000_000
# Lists before this one give hours watched only.
FIRST_WEEK_WITH_VIEWS = date(2023, 6, 18)
# Ten English and ten other films, every week since the file began.
FILMS_PER_WEEK = 20

_COLUMNS = {"week", "category", "show_title", "runtime", "weekly_views"}
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_NUMBER = re.compile(r"[0-9]+")


def _films(rows: List[Dict[str, str]], end: str) -> List[Dict[str, str]]:
    films = [
        row
        for row in rows
        if row["week"] == end and (row["category"] or "").startswith("Films")
    ]
    if len(films) != FILMS_PER_WEEK or not all(
        row["show_title"] and _NUMBER.fullmatch(row["weekly_views"] or "")
        for row in films
    ):
        raise LayoutChanged("Netflix's file has no complete film list")
    return films


def read(get: Get, sunday: date, today: date) -> Optional[Chart]:
    rows = list(csv.DictReader(io.StringIO(get(URL)), delimiter="\t"))
    if not rows or not _COLUMNS <= set(rows[0]):
        raise LayoutChanged("Netflix's file has other columns")
    if not all(_DAY.fullmatch(row["week"] or "") for row in rows):
        raise LayoutChanged("Netflix's file has other dates")
    weeks = {row["week"] for row in rows if row["week"] <= sunday.isoformat()}
    end = date.fromisoformat(max(weeks)) if weeks else date.min
    if end < FIRST_WEEK_WITH_VIEWS:
        return None
    if end.weekday() != 6:
        raise LayoutChanged("Netflix's weeks no longer end on a Sunday")

    # One order for both of Netflix's film lists, English and other.
    films = sorted(
        _films(rows, end.isoformat()), key=lambda row: -int(row["weekly_views"])
    )
    entries = [
        Entry(
            rank=rank,
            titles=(row["show_title"],),
            # Netflix gives hours: 1.7167 is 103 minutes.
            runtime=round(float(row["runtime"]) * 60) if row["runtime"] else None,
            audience=int(row["weekly_views"]),
        )
        for rank, row in enumerate(films, 1)
        if int(row["weekly_views"]) >= MIN_VIEWS
    ]
    return Chart(end=end, start=end - timedelta(days=6), entries=entries)


SOURCE = Source(
    code="XN",
    name="Netflix",
    read=read,
    unit="views",
    has_history=True,
)
