"""The streaming services' own published film lists, as charts of a week.

Each source is one module that reads one list and refuses a page it does not
fully recognize; :func:`~.base.identify` alone decides which films of a list
are new. Adding or dropping a source is its module plus its line in SOURCES.
"""

from datetime import date
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple, Union

from ...utils.logger import get_logger
from ..boxoffice import BoxOfficeMovie
from ..region_charts import (
    FAILED_AT_RADARR,
    STATUS_ERROR,
    STATUS_NO_DATA,
    STATUS_OK,
    RegionFetch,
)
from . import apple, netflix, nielsen, prime
from .base import Chart, Entry, Get, Source, digital_release, identify
from .download import forget, recent_get

logger = get_logger(__name__)

# In the order the page shows them.
SOURCES: Tuple[Source, ...] = (
    netflix.SOURCE,
    prime.SOURCE,
    apple.SOURCE,
    nielsen.SOURCE,
)

# Stop asking Radarr after this many failed searches in a row, or in one run:
# each can take the whole Radarr timeout.
MAX_FAILURES_IN_A_ROW = 3
MAX_FAILURES = 6
# Answers without a single digital release date are a fault from this many
# titles on. A shorter list can be one film too new to have a date yet.
MIN_TITLES_FOR_DATES = 3
# A list this much older than the week is no late one: its page has stopped,
# or shows new lists in another place.
MAX_SILENT_DAYS = 35


class NoNewList(Exception):
    """A source still has the list it had weeks ago."""


class LookupFailed(Exception):
    """The list was read, but Radarr could not say which films it names."""


class _Pages:
    """Downloads each page once, and remembers a page that failed."""

    def __init__(self, get: Get):
        self._get = get
        self._answers: Dict[str, Union[str, Exception]] = {}

    def __call__(self, url: str) -> str:
        if url not in self._answers:
            try:
                self._answers[url] = self._get(url)
            except Exception as e:
                self._answers[url] = e
        answer = self._answers[url]
        if isinstance(answer, Exception):
            # Without the traceback, which would grow with every raise.
            raise answer.with_traceback(None)
        return answer


class _Lookup:
    """Radarr's movie lookup: one search per title, and it knows when to stop."""

    def __init__(self, radarr_service: Any):
        self._radarr = radarr_service
        # A title's results, or None when Radarr could not look it up.
        self._answers: Dict[str, Optional[List[Dict[str, Any]]]] = {}
        self._failures = 0
        self._in_a_row = 0

    @property
    def gave_up(self) -> bool:
        return self._in_a_row >= MAX_FAILURES_IN_A_ROW or self._failures >= MAX_FAILURES

    def __call__(self, title: str) -> Optional[List[Dict[str, Any]]]:
        """Return a title's results; None when Radarr could not look it up."""
        if title not in self._answers:
            self._answers[title] = self._search(title)
        return self._answers[title]

    def _search(self, title: str) -> Optional[List[Dict[str, Any]]]:
        for _ in range(2):
            if self.gave_up:
                return None
            try:
                found = self._radarr.search_movie(title) or []
            except Exception as e:
                self._failures += 1
                self._in_a_row += 1
                logger.warning(f"Radarr could not look up '{title}': {e}")
            else:
                self._in_a_row = 0
                return [film for film in found if isinstance(film, dict)]
        return None


def _check(answers: Sequence[Optional[List[Dict[str, Any]]]]) -> None:
    """Refuse a list's lookups when they are not a working Radarr's.

    Every title on these lists finds something, and in any few of them some of
    it has a digital release date. Without this check, a Radarr whose film
    database is down would look like a week with nothing new.

    Raises:
        LookupFailed: When no title could be looked up, none found a film, or
            none of MIN_TITLES_FOR_DATES found one with a digital release date
    """
    found = [films for films in answers if films is not None]
    if answers and not found:
        raise LookupFailed("Radarr does not answer title searches")
    if found and not any(found):
        raise LookupFailed("Radarr finds no film for any title")
    if len(found) >= MIN_TITLES_FOR_DATES and not any(
        digital_release(film) for films in found for film in films
    ):
        raise LookupFailed("Radarr found no film with a digital release date")


class StreamingLists:
    """Reads the streaming lists for the weeks of one run.

    Make one per run and use it for every week the run builds: each page is
    then downloaded once, and each title looked up once.

    Args:
        radarr_service: The RadarrService whose lookup names the films
        today: The date where Boxarr runs
        sources: Replaces SOURCES (tests)
        get: Replaces the download (tests)
    """

    def __init__(
        self,
        radarr_service: Any,
        today: date,
        *,
        sources: Optional[Sequence[Source]] = None,
        get: Optional[Callable[[str], str]] = None,
    ):
        self.sources = tuple(SOURCES if sources is None else sources)
        self.today = today
        self._pages = _Pages(get or recent_get)
        self._lookup = _Lookup(radarr_service)

    def read(self, year: int, week: int, *, latest: bool) -> List[RegionFetch]:
        """Read the lists for one ISO week. A list that fails never raises.

        Args:
            year: ISO year
            week: ISO week number; the year has to have it
            latest: Whether this is the last finished week. Sources without
                back issues are only read for that one; for any other week
                they are left out of the result.

        Returns:
            One RegionFetch per source read, in page order: ok with its new
            films (perhaps none), no_data when it has no list for the week,
            or error
        """
        sunday = date.fromisocalendar(year, week, 7)
        return [
            self._fetch(source, sunday)
            for source in self.sources
            if latest or source.has_history
        ]

    def read_ended(self, source: Source, end: date) -> RegionFetch:
        """Read a source's list that ends on one day, from its back issues.

        Returns:
            As one entry of :meth:`read`; no_data when it only has older ones
        """
        fetch = self._fetch(source, end)
        if fetch.status == STATUS_OK and fetch.weekend_end != end.isoformat():
            fetch.status = STATUS_NO_DATA
        return fetch

    def _read_chart(self, source: Source, sunday: date) -> Optional[Chart]:
        asked: List[str] = []

        def get(url: str) -> str:
            asked.append(url)
            return self._pages(url)

        try:
            return source.read(get, sunday, self.today)
        except Exception:
            # The next run must not be given the same bad page.
            for url in asked:
                forget(url)
            raise

    def _fetch(self, source: Source, sunday: date) -> RegionFetch:
        fetch = RegionFetch(region=source.code, status=STATUS_ERROR, name=source.name)
        try:
            chart = self._read_chart(source, sunday)
            if chart is not None:
                fetch.weekend_start = chart.start.isoformat() if chart.start else None
                fetch.weekend_end = chart.end.isoformat()
                if (sunday - chart.end).days > MAX_SILENT_DAYS:
                    raise NoNewList(f"no new list since the one to {chart.end}")
            if chart is None or not _covers(source, chart, sunday):
                logger.info(f"{source.name} has no list for the week to {sunday}")
                fetch.status = STATUS_NO_DATA
                return fetch
            fetch.listed = len(chart.entries)
            answers = [self._lookup(entry.titles[0]) for entry in chart.entries]
            fetch.movies = _films(source, chart, answers)
            fetch.unnamed = [
                _row(source, entry)
                for entry, films in zip(chart.entries, answers)
                if films is None
            ]
            # One failed search costs its own film only, but not when that
            # leaves nothing to show: a full list must not look like no news.
            fetch.unchecked = len(fetch.unnamed)
            if fetch.unchecked and (self._lookup.gave_up or not fetch.movies):
                raise LookupFailed("Radarr does not answer title searches")
            fetch.status = STATUS_OK
        except Exception as e:
            _fail(fetch, e)
        return fetch


def _films(
    source: Source,
    chart: Chart,
    answers: Sequence[Optional[List[Dict[str, Any]]]],
) -> List[BoxOfficeMovie]:
    """Return a list's new films, given Radarr's answer for each place."""
    _check(answers)
    movies: List[BoxOfficeMovie] = []
    seen: Set[str] = set()
    for entry, results in zip(chart.entries, answers):
        place = f"{source.name} #{entry.rank} '{entry.titles[0]}'"
        if results is None:
            logger.warning(f"{place} left out: Radarr could not look it up")
            continue
        film, why = identify(entry, chart.end, results)
        if film is None or film["imdbId"] in seen:
            logger.info(f"{place} left out: {why or 'listed twice'}")
            continue
        seen.add(film["imdbId"])
        movies.append(_row(source, entry, film["imdbId"]))
    return movies


def _row(source: Source, entry: Entry, imdb_id: Optional[str] = None) -> BoxOfficeMovie:
    """One place of a list as a chart row."""
    return BoxOfficeMovie(
        rank=entry.rank,
        title=entry.titles[0],
        imdb_id=imdb_id,
        region=source.code,
        audience=_audience(source, entry),
    )


def _fail(fetch: RegionFetch, error: Exception) -> None:
    logger.warning(f"Could not read the {fetch.name} list: {error}")
    fetch.status = STATUS_ERROR
    fetch.movies = []
    fetch.error = str(error) or type(error).__name__
    fetch.exception = error
    if isinstance(error, LookupFailed):
        fetch.failed_at = FAILED_AT_RADARR


def _covers(source: Source, chart: Chart, sunday: date) -> bool:
    """Whether a list is recent enough for the week that ends on ``sunday``."""
    if chart.start is None:
        return True
    return 0 <= (sunday - chart.end).days <= source.max_age_days


def _audience(source: Source, entry: Entry) -> Optional[Dict[str, Any]]:
    if entry.audience is None or source.unit is None:
        return None
    audience: Dict[str, Any] = {"count": entry.audience, "unit": source.unit}
    if entry.services:
        audience["services"] = list(entry.services)
    return audience
