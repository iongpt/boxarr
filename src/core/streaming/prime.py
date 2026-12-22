"""Amazon's weekly Top 10 of Prime Original films: an order, no numbers."""

import json
import re
import time
from datetime import date, timedelta
from typing import List, Optional, Tuple

from bs4 import BeautifulSoup

from ...utils.logger import get_logger
from ..boxoffice import BoxOfficeService
from .base import Chart, Entry, Get, LayoutChanged, Source

logger = get_logger(__name__)

# One page in two forms: its text as Markdown in JSON, and the page itself.
_PAGE = "news/entertainment/prime-video-top-10-movies-shows"
JSON_URL = f"https://www.aboutamazon.com/json/{_PAGE}"
PAGE_URL = f"https://www.aboutamazon.com/{_PAGE}"
# The site's robots.txt asks for this long between two requests.
PAUSE_SECONDS = 10.0
# Every list so far had ten films. In a shorter one the places cannot be
# trusted: the page itself does not number them.
FILMS_LISTED = 10
# Amazon gives no numbers, so only the top of the list counts as a hit.
FILMS_READ = 5

# The page also ranks series, and the non-English films by themselves, and
# says so in this line only. It has to match to the word.
_HEADING = re.compile(
    r"top 10 prime original films \(english & non-english\) worldwide: (.+)",
    re.IGNORECASE,
)
_NUMBERED = re.compile(r"([0-9]+)\.\s+(.+)")
_LINK = re.compile(r"\[([^\[\]]*)\]\([^()]*\)")
_EMPHASIS = re.compile(r"[*_\\]")
# What is left of a link or a tag that was not understood.
_MARKUP = re.compile(r"[\[\]<>]|://")
# "(International Original - UK)", "(Spain)", "(ex-U.S.)". A note with a digit
# stays in the title: "(2024)" or "(Part 2)" says which film it is, and without
# it the title could name another one.
_NOTE = re.compile(r"\s*\([^()0-9]*\)$")

# A heading of the page, and the numbered lines below it.
_Section = Tuple[str, List[Tuple[int, str]]]


def _json_sections(text: str) -> List[_Section]:
    sections: List[_Section] = []
    for line in json.loads(text)["articleBody"].splitlines():
        line = _EMPHASIS.sub("", _LINK.sub(r"\1", line)).strip()
        numbered = _NUMBERED.fullmatch(line)
        if line.startswith("#"):
            sections.append((line.lstrip("#"), []))
        elif numbered and sections:
            sections[-1][1].append((int(numbered[1]), numbered[2]))
    return sections


def _page_sections(text: str) -> List[_Section]:
    sections: List[_Section] = []
    for tag in BeautifulSoup(text, "html.parser").find_all(re.compile("^(h[1-6]|ol)$")):
        if tag.name != "ol":
            sections.append((tag.get_text(), []))
        elif sections and not tag.find_parent("ol"):
            # A list that does not simply count up from 1 must not look like it,
            # nor one whose items hold other items: it has a place 0 instead.
            if (
                tag.has_attr("reversed")
                or tag.has_attr("start")
                or tag.select_one("li li")
                or tag.select_one("li[value]")
            ):
                sections[-1][1].append((0, ""))
                continue
            sections[-1][1].extend(
                (place, item.get_text())
                for place, item in enumerate(tag.find_all("li"), 1)
            )
    return sections


def _week_end(week: str, today: date) -> date:
    """The Sunday that ends "December 28-January 3": Amazon prints no year."""
    for year in (today.year, today.year - 1):
        days = BoxOfficeService._parse_weekend_range(f"{week}, {year}")
        if days and days[1] <= today:
            start, end = days
            if end.weekday() == 6 and end - start == timedelta(days=6):
                return end
            break
    raise LayoutChanged("Amazon's film list is not for a week, Monday to Sunday")


def _titles(item: str) -> Tuple[str, ...]:
    """The titles in "Beast Race / Corrida dos Bichos (Brazil)"."""
    plain = _NOTE.sub("", " ".join(item.split()))
    titles = tuple(title.strip() for title in plain.split(" / "))
    if not all(titles) or _MARKUP.search(plain):
        raise LayoutChanged("Amazon's film list has a title Boxarr cannot read")
    return titles


def _chart(sections: List[_Section], today: date) -> Chart:
    found = [
        (heading[1], items)
        for text, items in sections
        if (heading := _HEADING.fullmatch(" ".join(text.split())))
    ]
    if len(found) != 1:
        raise LayoutChanged("Amazon's page has no worldwide film list")
    week, items = found[0]
    if [place for place, _ in items] != list(range(1, FILMS_LISTED + 1)):
        raise LayoutChanged("Amazon's film list does not run from 1 to 10")
    end = _week_end(week, today)
    entries = [
        Entry(rank=place, titles=_titles(item)) for place, item in items[:FILMS_READ]
    ]
    return Chart(end=end, start=end - timedelta(days=6), entries=entries)


def read(get: Get, sunday: date, today: date) -> Optional[Chart]:
    try:
        return _chart(_json_sections(get(JSON_URL)), today)
    except Exception as e:
        logger.warning(f"Could not read Amazon's list as JSON, trying the page: {e}")
    time.sleep(PAUSE_SECONDS)
    return _chart(_page_sections(get(PAGE_URL)), today)


SOURCE = Source(code="XP", name="Prime Video", read=read)
