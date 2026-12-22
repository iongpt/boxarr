"""Apple TV's "Top 10 Movies" in the US: an order without numbers."""

import json
from datetime import date
from typing import Any, Dict, List

from .base import Chart, Entry, Get, LayoutChanged, Source, fold

URL = "https://tv.apple.com/us/channel/apple-tv/tvs.sbd.4000"
# Apple gives no numbers to tell a hit by, so only its top places count as one.
PLACES = 5

# Every country's page has a list with this id, and the page of the US exists
# in Spanish too. The heading is in the page's language.
_COUNTRY = "us"
_LIST_ID = "uts.col.ChartsMovies.tvs.sbd.4000"
_HEADING = fold("Top 10 Movies")
# The data Apple's own script builds the page from.
_DATA = 'id="serialized-server-data"'


def _items(page: str) -> Any:
    """What the US film list holds, not yet checked."""
    # Not one pattern: on a broken page that would search on from every script.
    _, _, data = page.partition(_DATA)
    data = data.partition(">")[2].partition("</script>")[0]
    for part in json.loads(data)["data"]:
        if part["intent"].get("storefront") != _COUNTRY:
            continue
        for shelf in part["data"]["shelves"]:
            if shelf["id"] == _LIST_ID and fold(shelf["header"]["title"]) == _HEADING:
                return shelf["items"]
    raise LayoutChanged("Apple TV's page has no US film list")


def _titles(page: str) -> List[str]:
    """The whole list's titles, in the order of the places Apple gives them."""
    items: List[Dict[str, Any]] = _items(page)
    # Apple has written places both as numbers and as text.
    by_place = {str(item["ordinal"]): item for item in items}
    # With a place missing or given twice, one of these does not exist.
    films = [by_place[str(place)] for place in range(1, len(items) + 1)]
    if len(films) < PLACES or not all(
        film["type"] == "Movie" and film["title"].strip() for film in films
    ):
        raise LayoutChanged("Apple TV's page has no complete film list")
    return [film["title"] for film in films]


def read(get: Get, sunday: date, today: date) -> Chart:
    page = get(URL)
    try:
        titles = _titles(page)
    except (AttributeError, KeyError, TypeError, ValueError) as e:
        raise LayoutChanged("Apple TV's page has another structure") from e
    return Chart(
        end=today,
        entries=[
            Entry(rank=rank, titles=(title,))
            for rank, title in enumerate(titles[:PLACES], 1)
        ],
    )


SOURCE = Source(code="XA", name="Apple TV", read=read)
