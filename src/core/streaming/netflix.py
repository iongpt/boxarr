"""Netflix's weekly Top 10 as a file: views worldwide, with back issues."""

import csv
import io
import re
from datetime import date, timedelta
from typing import Dict, List, Optional, Tuple

from .base import Chart, Entry, Get, LayoutChanged, Source

URL = "https://www.netflix.com/tudum/top10/data/all-weeks-global.tsv"
# A film needs this many views in the week.
MIN_VIEWS = 10_000_000
# Lists before this one give hours watched only.
FIRST_WEEK_WITH_VIEWS = date(2023, 6, 18)
# The file's two film lists, ten places each, every week since it began.
FILM_LISTS = ("Films (English)", "Films (Non-English)")
PLACES = [str(place) for place in range(1, 11)]
# Views are hours watched divided by running time; the printed, rounded
# figures have never been more than 8% apart.
VIEWS_TOLERANCE = 0.2

_COLUMNS = {
    "week",
    "category",
    "weekly_rank",
    "show_title",
    "weekly_hours_viewed",
    "runtime",
    "weekly_views",
}
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_NUMBER = re.compile(r"[0-9]+")
_DECIMAL = re.compile(r"[0-9]+(\.[0-9]+)?")


def _film(row: Dict[str, str]) -> Tuple[str, int, int]:
    """One film row's title, views and running time in minutes."""
    title, views, hours, length = (
        row["show_title"] or "",
        row["weekly_views"] or "",
        row["weekly_hours_viewed"] or "",
        row["runtime"] or "",
    )
    if not (
        title.strip()
        and _NUMBER.fullmatch(views)
        and _NUMBER.fullmatch(hours)
        and _DECIMAL.fullmatch(length)
        and float(length)
    ):
        raise LayoutChanged("Netflix's file has an unreadable film")
    worked_out = int(hours) / float(length)
    if abs(worked_out - int(views)) > VIEWS_TOLERANCE * int(views):
        raise LayoutChanged("Netflix's file counts views in another way")
    # Netflix gives hours: 1.7167 is 103 minutes.
    return title, int(views), round(float(length) * 60)


def _films(rows: List[Dict[str, str]]) -> List[Tuple[str, int, int]]:
    """One week's twenty films, both lists in one order by views."""
    films = [row for row in rows if (row["category"] or "").startswith("Films")]
    for name in FILM_LISTS:
        places = [row["weekly_rank"] for row in films if row["category"] == name]
        if places != PLACES:
            raise LayoutChanged("Netflix's file has no complete film list")
    if len(films) != len(FILM_LISTS) * len(PLACES):
        raise LayoutChanged("Netflix's file has other film lists")
    return sorted(map(_film, films), key=lambda film: -film[1])


def read(get: Get, sunday: date, today: date) -> Optional[Chart]:
    text = io.StringIO(get(URL))
    # The file has no quoting, so a quote is part of its title.
    rows = list(csv.DictReader(text, delimiter="\t", quoting=csv.QUOTE_NONE))
    if not rows or not _COLUMNS <= set(rows[0]):
        raise LayoutChanged("Netflix's file has other columns")
    if not all(_DAY.fullmatch(row["week"] or "") for row in rows):
        raise LayoutChanged("Netflix's file has other dates")
    if sunday < FIRST_WEEK_WITH_VIEWS:
        return None
    # The week itself, or the newest list when that is not out yet.
    newest = max(row["week"] for row in rows)
    week = min(newest, sunday.isoformat())
    end = date.fromisoformat(week)
    if end.weekday() != 6:
        raise LayoutChanged("Netflix's weeks no longer end on a Sunday")
    # A week missing from the middle of the file fails here.
    films = _films([row for row in rows if row["week"] == week])
    entries = [
        Entry(rank=rank, titles=(title,), runtime=runtime, audience=views)
        for rank, (title, views, runtime) in enumerate(films, 1)
        if views >= MIN_VIEWS
    ]
    return Chart(end=end, start=end - timedelta(days=6), entries=entries)


SOURCE = Source(
    code="XN",
    name="Netflix",
    read=read,
    unit="views",
    has_history=True,
)
