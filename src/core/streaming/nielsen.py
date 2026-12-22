"""Nielsen's weekly US Top 10 of streaming films, across the services.

The one list here with films on Peacock, HBO Max, Paramount+ and Hulu. It
counts minutes on TV sets, comes out eleven days or more after its week ends,
and replaces the list before it.
"""

import re
import unicodedata
from datetime import date, timedelta
from typing import List, Optional, Tuple

from bs4 import BeautifulSoup, Tag

from .base import Chart, Entry, Get, LayoutChanged, Source

URL = "https://www.nielsen.com/data-center/top-ten/"
PLACES = 10
# In millions of minutes. In a year of lists the films had 126 to 1,540, so a
# number outside this is in another unit.
MIN_MINUTES, MAX_MINUTES = 10, 10_000

_COLUMNS = ["Program Name", "Rank", "Minutes (Millions)", "Streaming Provider(s)"]
_MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
# "Nov. 30 - Dec. 06, 2026": only the last day has a year.
_WEEK = re.compile(
    r'chartdate_num4 = "([A-Z][a-z]{2})[a-z]*\.? ([0-9]{1,2})'
    r' - ([A-Z][a-z]{2})[a-z]*\.? ([0-9]{1,2}), ([0-9]{4})"'
)
_NUMBER = re.compile(r"[0-9]{1,3}(?:,?[0-9]{3})*")
_WITH_YEAR = re.compile(r"(.+?) \(((?:19|20)[0-9]{2})\)")


def _text(tag: Tag) -> str:
    """A tag's text, without the invisible characters some titles have."""
    text = "".join(
        char for char in tag.get_text(" ") if unicodedata.category(char) != "Cf"
    )
    return " ".join(text.split())


def _tab(table: Tag) -> Optional[str]:
    """The name of the tab a table is under.

    The page has four streaming charts side by side, in almost the same
    columns. Only the tab says which one is the films.
    """
    panel = table.find_parent(attrs={"role": "tabpanel"})
    tabs = panel and panel.find_parent("section")
    if not panel or not tabs:
        return None
    tab = tabs.find("button", attrs={"aria-controls": panel.get("aria-labelledby")})
    return _text(tab) if isinstance(tab, Tag) else None


def _week(table: Tag) -> Tuple[date, date]:
    """The first and last day of a table's own week.

    Each chart on the page has its own dates, some of them years old. They
    are in the script right after the chart, under the chart's number.
    """
    script = table.parent and table.parent.find_next_sibling()
    dates = _WEEK.search(script.get_text()) if isinstance(script, Tag) else None
    if not dates:
        raise LayoutChanged("Nielsen's film list has no dates")
    first_month, first_day, month, day, year = dates.groups()
    try:
        end = date(int(year), _MONTHS.index(month) + 1, int(day))
    except ValueError:
        raise LayoutChanged("Nielsen's film list has impossible dates") from None
    start = end - timedelta(days=6)
    if end.weekday() != 6 or (first_month, int(first_day)) != (
        _MONTHS[start.month - 1],
        start.day,
    ):
        raise LayoutChanged("Nielsen's film list is not for Monday to Sunday")
    return start, end


def _entry(row: List[str]) -> Entry:
    title, rank, minutes, services = row
    # Short bars have their number twice, for wide and for narrow screens.
    numbers = set(minutes.split())
    number = numbers.pop()
    if numbers or not _NUMBER.fullmatch(number):
        raise LayoutChanged("Nielsen's film list has other numbers")
    millions = int(number.replace(",", ""))
    if not MIN_MINUTES <= millions <= MAX_MINUTES:
        raise LayoutChanged("Nielsen's film list has impossible numbers")
    named = tuple(name.strip() for name in re.split(r"[|/]", services))
    if not all(named):
        raise LayoutChanged("Nielsen's film list has an empty service")
    # Some titles that several films share are printed with their year.
    dated = _WITH_YEAR.fullmatch(title)
    return Entry(
        rank=int(rank),
        titles=(dated[1] if dated else title,),
        year=int(dated[2]) if dated else None,
        audience=millions * 1_000_000,
        services=named,
    )


def read(get: Get, sunday: date, today: date) -> Chart:
    table = BeautifulSoup(get(URL), "html.parser").find("table", id="num4")
    if not isinstance(table, Tag) or _tab(table) != "Movies":
        raise LayoutChanged("Nielsen's page has no film list")
    start, end = _week(table)
    rows = [
        [_text(cell) for cell in row.find_all(["th", "td"])]
        for row in table.find_all("tr")
    ]
    if rows[:1] != [_COLUMNS]:
        raise LayoutChanged("Nielsen's film list has other columns")
    rows = rows[1:]
    if not all(len(row) == len(_COLUMNS) and all(row) for row in rows):
        raise LayoutChanged("Nielsen's film list has an empty cell")
    if [row[1] for row in rows] != [str(rank) for rank in range(1, PLACES + 1)]:
        raise LayoutChanged("Nielsen's film list has other places")
    films = [_entry(row) for row in rows]
    minutes = [film.audience or 0 for film in films]
    if minutes != sorted(minutes, reverse=True):
        raise LayoutChanged("Nielsen's film list is not in order")
    # Netflix's own file has its films two weeks earlier. A free service such
    # as Pluto TV counts like any other: the films seen on one were years old,
    # and the film rule leaves those out whatever the service.
    entries = [film for film in films if set(film.services) != {"Netflix"}]
    return Chart(end=end, start=start, entries=entries)


SOURCE = Source(
    code="XU",
    name="US streaming",
    read=read,
    unit="minutes",
    # It took eleven days to publish from September 2026 on, but the newest
    # list was 25 to 32 days old in the nine months before.
    max_age_days=35,
    description="Nielsen's US list for the other services",
)
