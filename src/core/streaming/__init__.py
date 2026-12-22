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
from . import netflix
from .base import Chart, Entry, Get, Source, digital_release, identify
from .download import http_get

logger = get_logger(__name__)

# In the order the page shows them.
SOURCES: Tuple[Source, ...] = (netflix.SOURCE,)

# Stop asking Radarr after this many failed searches in a row: each one can
# take the whole Radarr timeout.
MAX_SEARCH_FAILURES = 3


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
            raise answer
        return answer


class _Lookup:
    """Radarr's movie lookup: one search per title, and it knows when to stop."""

    def __init__(self, radarr_service: Any):
        self._radarr = radarr_service
        self._answers: Dict[str, List[Dict[str, Any]]] = {}
        self._failures = 0

    def __call__(self, title: str) -> List[Dict[str, Any]]:
        """Search for a title, twice if need be; raises LookupFailed."""
        for _ in range(2):
            if title in self._answers:
                break
            if self.gave_up:
                raise LookupFailed("Radarr does not answer title searches")
            try:
                found = self._radarr.search_movie(title) or []
            except Exception as e:
                self._failures += 1
                logger.warning(f"Radarr could not look up '{title}': {e}")
            else:
                self._failures = 0
                self._answers[title] = [f for f in found if isinstance(f, dict)]
        if title not in self._answers:
            raise LookupFailed(f"Radarr could not look up '{title}'")
        return self._answers[title]

    @property
    def gave_up(self) -> bool:
        return self._failures >= MAX_SEARCH_FAILURES

    @property
    def problem(self) -> Optional[str]:
        """Why Radarr's answers so far cannot be trusted, if they cannot.

        Every title on these lists finds something in a working Radarr, and
        some of it has a digital release date. Without this check a Radarr
        whose film database is down would look like a week with nothing new.
        """
        films = [film for found in self._answers.values() for film in found]
        if not self._answers:
            return None
        if not films:
            return "Radarr found no film for any title"
        if not any(digital_release(film) for film in films):
            return "Radarr gave no digital release date for any film"
        return None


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
        self._today = today
        self._pages = _Pages(get or http_get)
        self._lookup = _Lookup(radarr_service)

    def read(self, year: int, week: int, *, latest: bool) -> List[RegionFetch]:
        """Read the lists for one ISO week. Never raises.

        Args:
            year: ISO year
            week: ISO week number
            latest: Whether this is the last finished week. Sources without
                back issues are only read for that one; for any other week
                they are left out of the result.

        Returns:
            One RegionFetch per source read, in page order: ok with its new
            films (perhaps none), no_data when it has no list for the week,
            or error
        """
        sunday = date.fromisocalendar(year, week, 7)
        fetches = [
            self._fetch(source, sunday)
            for source in self.sources
            if latest or source.has_history
        ]
        problem = self._lookup.problem
        if problem:
            for fetch in fetches:
                if fetch.status == STATUS_OK and fetch.listed:
                    _fail(fetch, LookupFailed(problem))
        return fetches

    def _fetch(self, source: Source, sunday: date) -> RegionFetch:
        fetch = RegionFetch(region=source.code, status=STATUS_ERROR, name=source.name)
        try:
            chart = source.read(self._pages, sunday, self._today)
            if chart is not None:
                fetch.weekend_start = chart.start.isoformat() if chart.start else None
                fetch.weekend_end = chart.end.isoformat()
            if chart is None or not _covers(source, chart, sunday):
                logger.info(f"{source.name} has no list for the week to {sunday}")
                fetch.status = STATUS_NO_DATA
                return fetch
            fetch.listed = len(chart.entries)
            fetch.movies = self._films(source, chart)
            fetch.status = STATUS_OK
        except Exception as e:
            _fail(fetch, e)
        return fetch

    def _films(self, source: Source, chart: Chart) -> List[BoxOfficeMovie]:
        """The list's new films; one failed search only costs its own film."""
        movies: List[BoxOfficeMovie] = []
        seen: Set[str] = set()
        failures = 0
        for entry in chart.entries:
            place = f"{source.name} #{entry.rank} '{entry.titles[0]}'"
            try:
                results = self._lookup(entry.titles[0])
            except LookupFailed:
                failures += 1
                logger.warning(f"{place} left out: Radarr could not look it up")
                continue
            film, why = identify(entry, chart.end, results)
            if film is None or film["imdbId"] in seen:
                logger.info(f"{place} left out: {why or 'listed twice'}")
                continue
            seen.add(film["imdbId"])
            movies.append(
                BoxOfficeMovie(
                    rank=entry.rank,
                    title=entry.titles[0],
                    imdb_id=film["imdbId"],
                    region=source.code,
                    audience=_audience(source, entry),
                )
            )
        if failures and (self._lookup.gave_up or failures == len(chart.entries)):
            raise LookupFailed("Radarr does not answer title searches")
        return movies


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
