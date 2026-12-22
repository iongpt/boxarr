"""What a streaming source is, and how its titles become films."""

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

# A film is new on streaming for this many days after its digital release.
NEW_FOR_DAYS = 90
# Anything shorter is a special, a trailer or a short.
MIN_RUNTIME_MINUTES = 40
# How far the running times of a source and of Radarr may be apart for one
# film: they can count another cut of it, by up to 16 minutes so far.
RUNTIME_LIMIT_MINUTES = 20
# How close they have to be to choose between two new films of one title.
RUNTIME_MATCH_MINUTES = 5

# Fetches a page as text.
Get = Callable[[str], str]


class LayoutChanged(Exception):
    """A source answered, but not in the form Boxarr knows."""


@dataclass(frozen=True)
class Entry:
    """One place of a source's list.

    ``titles`` holds every title the source prints for the film; the first is
    the one to search for. ``audience`` is the source's own number, in its
    ``unit``; ``services`` names where the film was watched, for a source that
    covers several services.
    """

    rank: int
    titles: Tuple[str, ...]
    year: Optional[int] = None
    runtime: Optional[int] = None
    audience: Optional[int] = None
    services: Tuple[str, ...] = ()


@dataclass(frozen=True)
class Chart:
    """A source's list: the places Boxarr reads, and the days it covers.

    ``start`` is None for a list that is only ever "as it is today".
    """

    end: date
    start: Optional[date] = None
    entries: List[Entry] = field(default_factory=list)


@dataclass(frozen=True)
class Source:
    """One published list.

    ``read(get, sunday, today)`` returns the list for the week that ends on
    ``sunday``, or the newest one before it, and None when the source has none
    that old. It raises LayoutChanged unless it recognizes the whole list: a
    partly understood page must fail, not show a shorter list.

    ``code`` is the list's code in a stored week, next to the box office
    regions' area codes. ISO 3166 leaves XA-XZ to its users, so no country
    has one.
    """

    code: str
    name: str
    read: Callable[[Get, date, date], Optional[Chart]]
    # What Entry.audience counts; None for a list that is only an order.
    unit: Optional[str] = None
    # The oldest list still worth showing, in days before the week's Sunday.
    max_age_days: int = 7
    # Whether lists of past weeks can be read too.
    has_history: bool = False
    # What the setup page calls the list. None for a service's own weekly
    # Top 10, which goes by the service's name.
    description: Optional[str] = None


def fold(text: Any) -> str:
    """A title for comparing whole titles: no case, accents or punctuation."""
    plain = "".join(
        char
        for char in unicodedata.normalize("NFKD", str(text or ""))
        if not unicodedata.combining(char) and unicodedata.category(char) != "Cf"
    ).lower()
    plain = re.sub(r"['\u2018\u2019]", "", plain).replace("&", " and ")
    return " ".join(re.sub(r"[^\w\s]", " ", plain).split())


def digital_release(film: Dict[str, Any]) -> Optional[date]:
    """The day Radarr says a film came out digitally, if it says one."""
    try:
        return date.fromisoformat(str(film.get("digitalRelease") or "")[:10])
    except ValueError:
        return None


def _is_new(film: Dict[str, Any], entry: Entry, end: date) -> bool:
    released = digital_release(film)
    year = film.get("year") or 0
    runtime = film.get("runtime") or 0  # 0: Radarr does not know it
    return bool(
        film.get("imdbId")
        and released is not None
        and 0 <= (end - released).days <= NEW_FOR_DAYS
        # Radarr can date an old film's latest digital release: Practical Magic
        # (1998) has one in August 2026. And it can date a film before its own
        # year by mistake: Hocus-pocus (2027) has December 2025.
        and 0 <= released.year - year <= 1
        and not 0 < runtime < MIN_RUNTIME_MINUTES
        and _runtimes_agree(runtime, entry.runtime, RUNTIME_LIMIT_MINUTES)
        and entry.year in (None, year)
    )


def _runtimes_agree(first: Optional[int], second: Optional[int], limit: int) -> bool:
    """Whether two running times fit one film; an unknown one always does."""
    return not first or not second or abs(first - second) <= limit


def identify(
    entry: Entry, end: date, results: Sequence[Dict[str, Any]]
) -> Tuple[Optional[Dict[str, Any]], str]:
    """Find the one new film a place on a list can be.

    The lists print a title and little else, and old films share titles with
    new ones. So the whole title has to match, and the film must have come out
    digitally in the NEW_FOR_DAYS before the list's last day, about as long as
    the source says. When that leaves two films, the closer running time
    decides, and without one neither is taken.

    Args:
        entry: The place
        end: The list's last day
        results: Radarr's lookup results for the entry's first title

    Returns:
        The film and "", or None and why there is none
    """
    wanted = {fold(title) for title in entry.titles} - {""}
    named = [
        film
        for film in results
        if wanted & {fold(film.get("title")), fold(film.get("originalTitle"))}
    ]
    if not named:
        # A Radarr set to another language gives that language's title; the
        # English one is then only among the alternative titles.
        named = [
            film
            for film in results
            if wanted
            & {
                fold(other.get("title"))
                for other in film.get("alternateTitles") or []
                if isinstance(other, dict)
            }
        ]
    if not named:
        return None, "no film of that title"

    new = {film["imdbId"]: film for film in named if _is_new(film, entry, end)}
    if len(new) > 1 and entry.runtime:
        new = {
            imdb_id: film
            for imdb_id, film in new.items()
            if film.get("runtime")
            and _runtimes_agree(film["runtime"], entry.runtime, RUNTIME_MATCH_MINUTES)
        }
        if not new:
            return None, "several new films of that title, none of that length"
    if len(new) == 1:
        return next(iter(new.values())), ""
    return None, "several new films of that title" if new else "not a new film"
