"""Shared auto-add logic for adding unmatched movies to Radarr."""

from typing import Any, Iterable, List, Optional, Sequence, Set, Tuple

import httpx

from ..utils.config import (
    configured_box_office_regions,
    format_min_gross,
    settings,
)
from ..utils.logger import get_logger
from .boxoffice import BoxOfficeMovie, region_label
from .exceptions import RadarrError, RadarrNotFoundError
from .ignore_list import IgnoreList
from .languages import is_known_language, normalize_language
from .matcher import MatchResult
from .radarr import RadarrService
from .region_charts import (
    best_weekend_gross,
    chart_order,
    imdb_ids_conflict,
    is_streaming,
    region_order,
    region_rows,
)
from .root_folder_manager import RootFolderManager
from .tmdb_pick import resolve_tmdb_pick

logger = get_logger(__name__)

# Radarr failures in a row after which an auto-add pass stops. The limit
# counts only the films added (#139), so while Radarr cannot answer - its
# TMDB lookup down, every request waiting out radarr_timeout - nothing else
# would end the pass, and it runs under the weekly write lock.
MAX_RADARR_FAILURES_IN_A_ROW = 3


def _radarr_unavailable(error: BaseException) -> bool:
    """
    Tell whether an auto-add failure means Radarr is not answering at all.

    A refused connection, a timeout, a rejected API key or a 5xx is Radarr
    (or the TMDB lookup behind it) being unavailable: the next film would
    fail the same way. A 4xx, such as 400 "This movie has already been
    added", or a film Radarr cannot find, is an answer about that one film.
    Anything that is not a Radarr or HTTP error is about the film as well.

    Args:
        error: The exception one film's lookup or add raised

    Returns:
        True when the failure says nothing about the film itself
    """
    if isinstance(error, RadarrNotFoundError):
        return False
    cause = error.__cause__ if isinstance(error, RadarrError) else error
    if isinstance(cause, httpx.HTTPStatusError):
        status = cause.response.status_code
        return status >= 500 or status in (408, 429)
    return isinstance(error, (RadarrError, httpx.HTTPError))


def _language_allowed(original_language: Optional[str], config: Any) -> bool:
    """
    Decide whether a movie's original language passes the language filter.

    Both sides are compared through :func:`normalize_language`, so alias
    spellings (``Mandarin`` -> Radarr's ``Chinese``) and casing differences
    still match. Whitelist mode stays fail-closed: a movie with no reported
    language is skipped, while blacklist mode lets it through.

    Args:
        original_language: Radarr's ``originalLanguage.name`` for the movie
        config: Settings object carrying the language filter options

    Returns:
        True when the movie may be added, False when it must be skipped
    """
    if not config.boxarr_features_auto_add_language_filter_enabled:
        return True

    movie_language = normalize_language(original_language or "")

    if config.boxarr_features_auto_add_language_filter_mode == "whitelist":
        whitelist = config.boxarr_features_auto_add_language_whitelist
        if not whitelist:
            return True
        allowed = {normalize_language(name) for name in whitelist}
        return bool(movie_language) and movie_language in allowed

    blacklist = config.boxarr_features_auto_add_language_blacklist
    if not blacklist or not movie_language:
        return True
    return movie_language not in {normalize_language(name) for name in blacklist}


def _gross_allowed(weekend_gross: Optional[float], config: Any) -> bool:
    """
    Decide whether a movie's weekend gross passes the minimum-gross filter.

    The threshold is compared against the *weekend* gross - the figure the
    chart is ranked by - in US dollars, which is what Box Office Mojo reports
    for every regional chart.

    An unknown gross fails **open**: ``weekend_gross`` is None essentially only
    when the chart could not be parsed at all (the fallback parser builds
    movies with no financials), so failing closed would silently switch every
    auto-add off at exactly the moment scraping is already degraded.

    Args:
        weekend_gross: Weekend gross in USD, or None when it is unknown
        config: Settings object carrying the minimum-gross options

    Returns:
        True when the movie may be added, False when it must be skipped
    """
    if not config.boxarr_features_auto_add_min_gross_enabled:
        return True

    threshold = config.boxarr_features_auto_add_min_gross or 0
    if threshold <= 0:
        return True

    if weekend_gross is None:
        return True

    return bool(weekend_gross >= threshold)


def _best_weekend_gross(movie: BoxOfficeMovie) -> Optional[float]:
    """
    Return the weekend gross the minimum-gross gate compares.

    A film merged across regions is judged by its best weekend: the
    highest weekend gross in any region it charted in, so a film that took
    $11.0M domestic is not dropped for its $60.8K in Romania. Without
    region rows (or with no gross in any of them) the film's own figure is
    used, None included.
    """
    return best_weekend_gross(movie.regions or [], movie.weekend_gross)


def _chart_position(movie: BoxOfficeMovie) -> str:
    """Describe a film's lead chart position for logs, e.g. 'rank #2 DE'."""
    return f"rank #{movie.rank} {region_label(movie.region)}"


def _warn_on_unmatchable_language_whitelist(
    config: Any, radarr_service: Any = None
) -> None:
    """
    Warn when the language whitelist cannot match anything Radarr reports.

    Whitelist mode is fail-closed, so a whitelist made up entirely of names
    Radarr never uses silently blocks every auto-add. Logging the offending
    entries at WARNING level makes that state diagnosable.

    The bundled snapshot is not the whole vocabulary: the setup picker also
    offers whatever the user's own (possibly newer) Radarr reports, and those
    names match perfectly well. Checking the snapshot alone would therefore
    assert - very loudly, and wrongly - that a working filter can never match,
    so the instance's own list is consulted first. It is fetched only once the
    whitelist is actually in play, and any failure just leaves the snapshot as
    the vocabulary: a diagnostic must never break or slow down an auto-add.
    """
    if not config.boxarr_features_auto_add_language_filter_enabled:
        return
    if config.boxarr_features_auto_add_language_filter_mode != "whitelist":
        return

    whitelist = config.boxarr_features_auto_add_language_whitelist
    if not whitelist:
        return

    live_languages: Iterable[str] = []
    if radarr_service is not None:
        try:
            live_languages = radarr_service.get_languages() or []
        except Exception as e:  # pragma: no cover - defensive, never fatal
            logger.debug(f"Could not read Radarr's language list: {e}")

    live = {normalize_language(name) for name in live_languages if name}
    unrecognized = [
        name
        for name in whitelist
        if not is_known_language(name) and normalize_language(name) not in live
    ]
    if len(unrecognized) == len(whitelist):
        logger.warning(
            f"Language whitelist {unrecognized} matches no language name known "
            f"to Radarr - no movie can pass the language filter. Use the names "
            f"Radarr reports (e.g. 'English', 'Chinese', 'Norwegian')."
        )


def auto_add_missing_movies(  # noqa: C901
    match_results: List[MatchResult],
    radarr_service: RadarrService,
    top_year: int,
    *,
    regions: Optional[Sequence[str]] = None,
    radarr_movies: Optional[Sequence[Any]] = None,
    already_added: int = 0,
) -> List[str]:
    """
    Add unmatched movies to Radarr with filters and validation.

    The unmatched films of every region are considered in one pass, in
    chart order: lead rank, then the lead region's configured position
    (#1 domestic, #1 Romania, #2 domestic, ...). For one region that is
    simply the rank. Films found only on streaming lists come after all of
    those, and the minimum gross does not apply to a film on such a list.

    The auto-add limit is one cap for the whole run on the films actually
    added (#139): a film a filter drops, an ignored film, one on Radarr's
    exclusion list (unless ``boxarr_features_auto_add_skip_radarr_exclusions``
    is off), one not found on TMDB and one Radarr rejects do not use a slot,
    and the pass stops once the limit is reached. It also stops after
    ``MAX_RADARR_FAILURES_IN_A_ROW`` failures in a row that mean Radarr is
    not answering (a timeout, a refused connection, a 5xx). A film whose
    TMDB pick is already in the Radarr library is counted as present, and a
    pick with another IMDb id than Box Office Mojo's is another film: no add
    is attempted for either.

    Args:
        match_results: Match results from movie matching
        radarr_service: Radarr service instance
        top_year: Year used for re-release filtering
        regions: Configured area codes, in order; defaults to the setting
        radarr_movies: The Radarr library the results were matched against
        already_added: Films this run added before, in another week it built;
            they count towards the limit

    Returns:
        List of added movie titles
    """
    added_movies: List[str] = []
    unmatched = [r for r in match_results if not r.is_matched]

    if not unmatched:
        return []

    order = region_order(
        regions if regions is not None else configured_box_office_regions(settings)
    )

    def _chart_order(result: MatchResult) -> Tuple[int, int, int]:
        movie = result.box_office_movie
        return chart_order(movie.rank, movie.region, order)

    unmatched = sorted(unmatched, key=_chart_order)

    # The limit counts the films actually added; see the loop below.
    limit = settings.boxarr_features_auto_add_limit

    # Load ignore list for filtering
    ignore_list = IgnoreList()
    ignored_ids = ignore_list.get_ignored_tmdb_ids()

    logger.info(
        f"Auto-adding up to {max(limit - already_added, 0)} of {len(unmatched)} "
        "unmatched movies to Radarr"
    )

    # Get default quality profile
    profiles = radarr_service.get_quality_profiles()
    default_profile = next(
        (p for p in profiles if p.name == settings.radarr_quality_profile_default),
        profiles[0] if profiles else None,
    )

    if not default_profile:
        logger.error("No quality profiles found in Radarr")
        return []

    _warn_on_unmatchable_language_whitelist(settings, radarr_service)

    # TMDB films already tried in this run. Two regions' rows that could not
    # be merged (a localized title without an IMDb id) can look up the same
    # film; only the first is considered.
    seen_tmdb_ids: Set[Any] = set()

    # TMDB films already in Radarr. The matcher can leave such a film's entry
    # unmatched (a localized title, IMDb ids Mojo and TMDB disagree on);
    # adding it again only gets "already added" back.
    library_tmdb_ids = {
        movie.tmdbId for movie in radarr_movies or [] if getattr(movie, "tmdbId", None)
    }
    already_present = 0

    # Films in a row that Radarr failed on; see _radarr_unavailable.
    failures_in_a_row = 0

    for index, result in enumerate(unmatched):
        # A lookup that answers clears the count, but if this film's add
        # then fails too, the film still extends the run of failures.
        streak = failures_in_a_row
        if already_added + len(added_movies) >= limit:
            logger.info(
                f"Reached the auto-add limit of {limit} movies; "
                f"{len(unmatched) - index} more unmatched movies not considered"
            )
            break
        try:
            # Minimum weekend gross filter. _gross_allowed owns the whole
            # policy - disabled, a 0 threshold and an unknown gross all pass -
            # so the loop only logs. It runs before the TMDB lookup below, so a
            # movie under the threshold costs no Radarr request at all. A film
            # charting in several regions is judged by its best weekend. A
            # streaming list counts viewers, not dollars, so a film on one
            # passes whatever it took in cinemas.
            position = _chart_position(result.box_office_movie)
            weekend_gross = _best_weekend_gross(result.box_office_movie)
            on_streaming = any(
                is_streaming(row.get("code"))
                for row in region_rows(result.box_office_movie)
            )
            if not on_streaming and not _gross_allowed(weekend_gross, settings):
                logger.info(
                    f"Skipping '{result.box_office_movie.title}' ({position}) - "
                    f"weekend gross ${weekend_gross:,.0f} below minimum "
                    f"${format_min_gross(settings.boxarr_features_auto_add_min_gross)}"
                )
                continue
            if (
                weekend_gross is None
                and not on_streaming
                and settings.boxarr_features_auto_add_min_gross_enabled
                and settings.boxarr_features_auto_add_min_gross > 0
            ):
                # Scoped to this gate on purpose: six more gates below can
                # still drop the movie, so "adding anyway" would be denied by
                # the very next line of the log often enough to mislead.
                logger.info(
                    f"'{result.box_office_movie.title}' ({position}) - "
                    f"unknown weekend gross - minimum-gross filter not applied"
                )

            # Look the film up on TMDB (through Radarr) and pick the result
            # with Mojo's IMDb id.
            movie_info = resolve_tmdb_pick(radarr_service, result.box_office_movie)
            failures_in_a_row = 0

            if not movie_info:
                logger.warning(
                    f"Movie '{result.box_office_movie.title}' ({position}) not found "
                    "in TMDB"
                )
                continue

            # The lookup fell back to a film with another IMDb id (the
            # charted film is not on TMDB yet, or its imdb: lookup failed):
            # that is not the charted film. It uses no slot and is not
            # remembered, so the next run, or another region's row of that
            # film, tries again. This comes before the checks below: a
            # library film with another IMDb id is not the charted film being
            # already present. A streaming film's id came from this very
            # lookup, so a pick without any id is not that film either.
            if imdb_ids_conflict(
                result.box_office_movie.imdb_id, movie_info.get("imdbId")
            ) or (on_streaming and not movie_info.get("imdbId")):
                logger.warning(
                    f"Skipping '{result.box_office_movie.title}' ({position}) - "
                    f"TMDB has no film with its IMDb id "
                    f"{result.box_office_movie.imdb_id}; the lookup found "
                    f"'{movie_info.get('title')}' ({movie_info.get('year')}), "
                    f"which has IMDb id {movie_info.get('imdbId')}"
                )
                continue

            movie_tmdb_id = movie_info.get("tmdbId")
            if movie_tmdb_id and movie_tmdb_id in seen_tmdb_ids:
                logger.info(
                    f"Skipping '{result.box_office_movie.title}' ({position}) - "
                    f"TMDB film {movie_tmdb_id} was already considered in this run"
                )
                continue

            if movie_tmdb_id and movie_tmdb_id in library_tmdb_ids:
                seen_tmdb_ids.add(movie_tmdb_id)
                already_present += 1
                logger.info(
                    f"Skipping '{result.box_office_movie.title}' ({position}) - "
                    f"TMDB film {movie_tmdb_id} is already in Radarr"
                )
                continue

            if movie_tmdb_id:
                seen_tmdb_ids.add(movie_tmdb_id)

            # Skip movies on the ignore list
            if movie_tmdb_id and movie_tmdb_id in ignored_ids:
                logger.info(
                    f"Skipping '{result.box_office_movie.title}' ({position}) - "
                    f"movie is on the ignore list"
                )
                continue

            # Skip films on Radarr's exclusion list, as Radarr's own import
            # lists do (discussion #55): a film deleted with "Add exclusion"
            # ticked must not come back. POST /api/v3/movie does not check
            # the list, so Boxarr has to. The pick is the raw lookup result:
            # Radarr 5.9+ sets isExcluded in its term search
            # (GET /api/v3/movie/lookup, which also serves the "imdb:" and
            # "tmdb:" terms) and leaves it out when false. Its /lookup/imdb
            # and /lookup/tmdb endpoints never set it; Boxarr does not use
            # them. An older Radarr never sends the flag, so every film is
            # tried as before. Like the ignore list, this uses no slot.
            if (
                settings.boxarr_features_auto_add_skip_radarr_exclusions
                and movie_info.get("isExcluded") is True
            ):
                logger.info(
                    f"Skipping '{result.box_office_movie.title}' ({position}) - "
                    f"on Radarr's exclusion list"
                )
                continue

            # Optional: Ignore re-releases (older than top_year - 1)
            if settings.boxarr_features_auto_add_ignore_rereleases:
                try:
                    movie_year = movie_info.get("year")
                    if not movie_year:
                        rd = movie_info.get("releaseDate") or movie_info.get(
                            "inCinemas"
                        )
                        if isinstance(rd, str) and len(rd) >= 4:
                            movie_year = int(rd[:4])
                    if movie_year and int(movie_year) < (top_year - 1):
                        logger.info(
                            f"Skipping '{result.box_office_movie.title}' ({position}) - "
                            f"release year {movie_year} older than cutoff {(top_year - 1)}"
                        )
                        continue
                except Exception:
                    pass

            # Apply genre filter if enabled
            if settings.boxarr_features_auto_add_genre_filter_enabled:
                movie_genres = movie_info.get("genres", [])

                if settings.boxarr_features_auto_add_genre_filter_mode == "whitelist":
                    whitelist = settings.boxarr_features_auto_add_genre_whitelist
                    if whitelist and not any(
                        genre in whitelist for genre in movie_genres
                    ):
                        logger.info(
                            f"Skipping '{result.box_office_movie.title}' ({position}) - "
                            f"genres {movie_genres} not in whitelist {whitelist}"
                        )
                        continue
                else:  # blacklist mode
                    blacklist = settings.boxarr_features_auto_add_genre_blacklist
                    if blacklist and any(genre in blacklist for genre in movie_genres):
                        logger.info(
                            f"Skipping '{result.box_office_movie.title}' ({position}) - "
                            f"contains blacklisted genre(s) from {blacklist}"
                        )
                        continue

            # Apply rating filter if enabled
            if settings.boxarr_features_auto_add_rating_filter_enabled:
                movie_rating = movie_info.get("certification")
                rating_whitelist = settings.boxarr_features_auto_add_rating_whitelist

                if (
                    rating_whitelist
                    and movie_rating
                    and movie_rating not in rating_whitelist
                ):
                    logger.info(
                        f"Skipping '{result.box_office_movie.title}' ({position}) - "
                        f"rating '{movie_rating}' not in allowed ratings {rating_whitelist}"
                    )
                    continue

            # Apply language filter if enabled
            if settings.boxarr_features_auto_add_language_filter_enabled:
                original_language = (
                    movie_info.get("originalLanguage", {}).get("name")
                    if isinstance(movie_info.get("originalLanguage"), dict)
                    else None
                )
                if not _language_allowed(original_language, settings):
                    lang_mode = settings.boxarr_features_auto_add_language_filter_mode
                    if lang_mode == "whitelist":
                        whitelist = settings.boxarr_features_auto_add_language_whitelist
                        logger.info(
                            f"Skipping '{result.box_office_movie.title}' ({position}) - "
                            f"language '{original_language}' not in whitelist {whitelist}"
                        )
                    else:
                        logger.info(
                            f"Skipping '{result.box_office_movie.title}' ({position}) - "
                            f"language '{original_language}' blacklisted"
                        )
                    continue

            # Determine root folder based on genres
            root_folder_manager = RootFolderManager(radarr_service)
            movie_genres = movie_info.get("genres", [])
            root_folder = root_folder_manager.determine_root_folder(
                genres=movie_genres,
                movie_title=movie_info.get("title", "Unknown"),
            )

            # Add the movie with determined root folder
            added_movie = radarr_service.add_movie(
                movie_info["tmdbId"],
                default_profile.id,
                root_folder,
                True,  # monitored
                settings.radarr_search_for_movie,  # search for movie
            )
            logger.info(
                f"Auto-added movie to Radarr: {added_movie.title} ({position}) "
                f"with profile '{default_profile.name}' in folder '{root_folder}'"
            )
            added_movies.append(added_movie.title)

        except Exception as e:
            logger.warning(f"Failed to auto-add {result.box_office_movie.title}: {e}")
            if not _radarr_unavailable(e):
                continue
            failures_in_a_row = streak + 1
            if failures_in_a_row >= MAX_RADARR_FAILURES_IN_A_ROW:
                logger.error(
                    f"Stopped auto-adding: Radarr failed {failures_in_a_row} times "
                    f"in a row; {len(unmatched) - index - 1} more unmatched movies "
                    "not considered"
                )
                break

    if already_present:
        logger.info(
            f"{already_present} unmatched movie(s) were already in Radarr; "
            "none of them was added again"
        )
    return added_movies
