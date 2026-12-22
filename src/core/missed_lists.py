"""Give earlier weeks the streaming lists they missed.

Services publish a few days after their week ends. A list that was late, or
could not be read or looked up in full, leaves its week with the list before
it, with part of it, or with none. A source with back issues still has it, so
the next weekly run puts it where it belongs.

The stored week is changed, not built again: Box Office Mojo is not asked, and
its cinema films and its other lists stay as they are, whatever the settings
are by now. Only films no list showed before are offered to auto-add, so a
film the user removed from Radarr meanwhile does not come back.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Dict, List, Set, Tuple

from ..utils.logger import get_logger
from .auto_add import auto_add_missing_movies
from .json_generator import WeeklyDataGenerator, replace_streaming_list
from .matcher import MovieMatcher
from .region_charts import (
    STATUS_OK,
    is_streaming,
    name_as_stored,
    region_rows,
    row_codes,
    stored_streaming_lists,
)
from .streaming import StreamingLists
from .streaming.base import Source
from .week_builder import WeekBuildResult, read_stored_week

logger = get_logger(__name__)

# How far back a run looks. A source that changed its page can fail until
# Boxarr is updated.
MAX_WEEKS_BACK = 4

_Weeks = Dict[Tuple[int, int], Dict[str, Any]]


@dataclass(frozen=True)
class MissedList:
    """A list one stored week should have: the one that ends on ``end``."""

    year: int
    week: int
    source: Source
    end: date


def _weeks_before(build: WeekBuildResult, generator: WeeklyDataGenerator) -> _Weeks:
    """The stored weeks a run looks at, newest first."""
    monday = date.fromisocalendar(build.year, build.week, 1)
    weeks: _Weeks = {}
    for back in range(1, MAX_WEEKS_BACK + 1):
        year, week = (monday - timedelta(weeks=back)).isocalendar()[:2]
        weeks[year, week] = (
            read_stored_week(generator.weekly_data_path(year, week)) or {}
        )
    return weeks


def find_missed_lists(
    build: WeekBuildResult, streaming: StreamingLists, weeks: _Weeks
) -> List[MissedList]:
    """Say which lists the weeks before a build miss, newest week first.

    Each week's list ends one week before the next one's. Counting back from
    the list this run read, rather than from each week's own Sunday, keeps
    every list on one page for someone whose run always comes before the new
    list is out, and who is one list behind all along.

    Args:
        build: The build of the last finished week
        streaming: The lists it was built with
        weeks: The stored weeks before it

    Returns:
        The missed lists that can be read again. A week without a stored file,
        or whose file never held the source's list, misses none.
    """
    now = {fetch.region: fetch for fetch in build.fetches}
    missed: List[MissedList] = []
    for back, ((year, week), data) in enumerate(weeks.items(), 1):
        stored = stored_streaming_lists(data)
        for source in streaming.sources:
            this, old = now.get(source.code), stored.get(source.code)
            if not source.has_history or old is None:
                continue
            if this is None or not this.weekend_end:
                continue  # could not be read, so neither can that week's
            end = date.fromisoformat(this.weekend_end) - timedelta(weeks=back)
            if old.weekend_end:
                # A Regenerate can have given the week a newer list since.
                end = max(end, date.fromisoformat(old.weekend_end))
            if (
                old.status != STATUS_OK
                or old.unchecked
                or old.weekend_end != end.isoformat()
            ):
                missed.append(MissedList(year, week, source, end))
    return missed


def _on_lists(build: WeekBuildResult, weeks: _Weeks) -> Set[str]:
    """IMDb ids of the films that were on any list of these weeks."""
    charted = [r.box_office_movie for r in build.match_results]
    ids = {
        movie.imdb_id
        for movie in charted
        if any(map(is_streaming, row_codes(region_rows(movie))))
    }
    for data in weeks.values():
        for fetch in stored_streaming_lists(data).values():
            ids |= {movie.imdb_id for movie in fetch.movies}
    return {imdb_id for imdb_id in ids if imdb_id}


def fill_missed_lists(
    build: WeekBuildResult,
    streaming: StreamingLists,
    *,
    radarr_service: Any,
    matcher: MovieMatcher,
    auto_add: bool,
) -> None:
    """Put the lists the weeks before a build missed into those weeks.

    Films added to Radarr are appended to ``build.added_movies``, which also
    counts them towards the run's auto-add limit. A list that fails is only
    logged, and tried again by the next run: this run's own week is written.
    The stored weeks have to be refreshed from Radarr afterwards, to show the
    films added here as added.

    Args:
        build: The run's build, of the last finished week
        streaming: The lists it was built with
        radarr_service: The run's Radarr service
        matcher: Matches the lists' films with the library
        auto_add: Whether to add the films no list showed before
    """
    try:
        generator = WeeklyDataGenerator(radarr_service)
        weeks = _weeks_before(build, generator)
        offered = _on_lists(build, weeks)
        missed_lists = find_missed_lists(build, streaming, weeks)
    except Exception as e:
        logger.warning(f"Could not look for missed streaming lists: {e}")
        return
    for missed in missed_lists:
        name = f"{missed.source.name} list to {missed.end}"
        week = f"{missed.year}W{missed.week:02d}"
        data = weeks[missed.year, missed.week]
        try:
            fetch = streaming.read_ended(missed.source, missed.end)
            if fetch.status != STATUS_OK:
                logger.warning(f"{week} still misses the {name}")
                continue
            name_as_stored(fetch, stored_streaming_lists(data)[fetch.region])
            results = matcher.match_batch(fetch.movies, build.radarr_movies)
            new = [r for r in results if r.box_office_movie.imdb_id not in offered]
            if auto_add and new:
                # Before the week is written: if writing fails, the next run
                # comes back to a film that is in Radarr by then.
                build.added_movies += auto_add_missing_movies(
                    new,
                    radarr_service,
                    missed.year,
                    regions=data["regions"],
                    radarr_movies=build.radarr_movies,
                    already_added=len(build.added_movies),
                )
            offered |= {r.box_office_movie.imdb_id for r in new}
            entries = generator.build_weekly_data(
                results, missed.year, missed.week, regions=data["regions"]
            )["movies"]
            replace_streaming_list(data, fetch.to_status(), entries)
            generator.write_weekly_data(data)
            logger.info(f"{week} now has the {name}, which it missed")
        except Exception as e:
            logger.warning(f"Could not give {week} the {name}: {e}")
