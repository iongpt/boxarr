"""Web UI routes."""

import html
import json
import math
from datetime import date, datetime
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple, Union

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from ... import __version__
from ...core.boxoffice import BOX_OFFICE_REGIONS, area_code_hint
from ...core.ignore_list import IgnoreList
from ...core.languages import (
    RADARR_LANGUAGES,
    REGION_DEFAULT_LANGUAGES,
    merge_language_options,
    suggested_languages,
)
from ...core.models import MovieStatus
from ...core.region_charts import chart_order, is_streaming, region_order
from ...core.streaming import SOURCES, Source
from ...utils.config import (
    DOMESTIC_REGION,
    MAX_BOX_OFFICE_REGIONS,
    MIN_GROSS_MAX,
    box_office_regions_set_by_env,
    configured_box_office_regions,
    format_min_gross,
    settings,
    streaming_hits_set_by_env,
)
from ...utils.logger import get_logger
from ..auth.manage import banner_for, security_view
from ..auth.runtime import AuthRuntime
from .weekly_regions import (
    best_list_audience,
    build_region_view,
    join_names,
    lead_region_tag,
    lists_read_again,
    region_movies,
    region_name,
    stored_gross,
    stored_rank,
)

logger = get_logger(__name__)
router = APIRouter(tags=["web"])

# Template directory
templates = Jinja2Templates(directory="src/web/templates")


# Helper function for URL generation in templates
def url_for(request: Request, path: str) -> str:
    """Generate URL with proper base path handling."""
    root_path = str(request.scope.get("root_path", ""))
    if not path.startswith("/"):
        path = "/" + path
    return root_path + path


# Register the helper as a Jinja2 global
templates.env.globals["url_for"] = url_for


def get_template_context(request: Request, **kwargs) -> dict:
    """Get base template context with common values."""
    # Handle both string and enum values for theme
    theme_value = settings.boxarr_ui_theme
    if hasattr(theme_value, "value"):
        theme_str = getattr(theme_value, "value")
    else:
        theme_str = str(theme_value)

    context = {
        "request": request,
        "version": __version__,
        "theme": theme_str,
        # Instance-wide "hide ignored movies" preference. Injected here so every
        # page (weekly, overview, setup) reads the same value from one place.
        "hide_ignored": settings.boxarr_ui_hide_ignored,
        # Footer copyright year, read per request so it rolls over on 1 January.
        "current_year": _today().year,
    }
    context.update(_auth_context(request))
    context.update(kwargs)
    return context


def _auth_context(request: Request) -> dict:
    """What the pages show about sign-in: the method in effect, who this
    request is (``open``, ``session``, ``apikey`` or ``anonymous``) and, for
    a session, the username. The logout control shows for a session only.

    ``auth_banner`` is the banner base.html and setup.html show (A5, S3):
    ``unset`` until a choice is saved, ``ignored`` while auth.json's none
    overrides credential variables (named in ``auth_ignored_variables``).
    It is read from the running state, which a save changes at once."""
    scope = getattr(request, "scope", None)
    auth = (scope.get("boxarr.auth") if isinstance(scope, dict) else None) or {}
    principal = auth.get("kind")
    runtime = _auth_runtime(request)
    return {
        "auth_method": auth.get("mode"),
        "auth_principal": principal,
        "auth_username": auth.get("username") if principal == "session" else None,
        "auth_banner": banner_for(runtime.state) if runtime else None,
        "auth_ignored_variables": (
            list(runtime.state.ignored_variables) if runtime else []
        ),
        "auth_file": str(runtime.paths.auth_file) if runtime else "",
    }


def _auth_runtime(request: Request) -> Optional[AuthRuntime]:
    """The app's AuthRuntime, or None for a page built without the app."""
    scope = getattr(request, "scope", None)
    app = scope.get("app") if isinstance(scope, dict) else None
    runtime = getattr(getattr(app, "state", None), "auth_runtime", None)
    return runtime if isinstance(runtime, AuthRuntime) else None


def _security_context(request: Request) -> Optional[dict]:
    """What Settings → Security shows (manage.security_view), or None for
    a page built without the app."""
    runtime = _auth_runtime(request)
    return security_view(runtime, request.scope) if runtime else None


class WeekInfo(BaseModel):
    """Week information model."""

    year: int
    week: int
    filename: str
    date_range: str
    movie_count: int
    matched_count: int = 0
    has_data: bool
    timestamp_str: str = ""


class WidgetData(BaseModel):
    """Widget data model."""

    current_week: int
    current_year: int
    movies: List[dict]


@router.get("/", response_class=HTMLResponse)
async def home_page(request: Request):
    """Serve the home page (overview or setup)."""
    # Check if Radarr is configured
    if not settings.is_configured:
        base = request.scope.get("root_path", "")
        return RedirectResponse(url=f"{base}/setup")

    # Redirect to overview as the main landing page
    base = request.scope.get("root_path", "")
    return RedirectResponse(url=f"{base}/overview")


@router.get("/settings", response_class=HTMLResponse)
async def settings_redirect(request: Request):
    """Compatibility route: redirect /settings → /setup.

    Some users type /settings by habit; provide a friendly redirect.
    Honors the app's root_path for reverse proxy setups.
    """
    base = request.scope.get("root_path", "")
    return RedirectResponse(url=f"{base}/setup")


# Shown for a film whose stored rank is missing, as before.
_NO_BEST_RANK = 999

# Orders the streaming lists a film was on in different weeks. Every box
# office region gets the same position, so between cinema weeks only the rank
# counts.
_LIST_ORDER = region_order([source.code for source in SOURCES])


def _is_list_film(movie: dict) -> bool:
    """Whether a stored film was only on streaming lists that week.

    Its own region is its lead chart, and a cinema chart always leads.
    """
    region = movie.get("region")
    return isinstance(region, str) and is_streaming(region)


def _appearance_best_gross(movie: dict) -> Optional[float]:
    """A stored film's best weekend gross in one week, across its regions.

    A film of a multi-region week has a row per region it charted in; its
    top-level gross is only its lead region's. Legacy entries have no rows.
    """
    rows = movie.get("regions")
    grosses = [stored_gross(movie.get("weekend_gross"))]
    if isinstance(rows, list):
        grosses += [
            stored_gross(row.get("weekend_gross"))
            for row in rows
            if isinstance(row, dict)
        ]
    known = [gross for gross in grosses if gross is not None]
    return max(known) if known else None


async def aggregate_all_movies() -> List[dict]:
    """Aggregate all movies from all weekly JSON files, handling duplicates.

    Each film is listed once, with every week it appeared in (once per week,
    however many regions it charted in or entries it has there), its best
    rank, and as its best weekend gross the gross of the appearance that
    reached that rank first - as before multi-region. Only within that one
    appearance is the gross the highest across its regions. A missing or
    broken rank counts as _NO_BEST_RANK and a missing or broken gross as 0,
    so neither breaks the comparison or the sort.

    A week on a streaming list never replaces a week in cinemas as a film's
    best: a place on the list says nothing about the box office. Films only
    found on such lists follow all the others, newest week first, with their
    list's own number as ``best_audience`` ("23.5M views") when it has one.
    """
    weekly_pages_dir = Path(settings.boxarr_data_directory) / "weekly_pages"
    if not weekly_pages_dir.exists():
        return []

    # Dictionary to store unique movies with their appearance weeks
    movies_by_key: Dict[str, dict] = {}

    # Process all JSON files
    for json_file in sorted(weekly_pages_dir.glob("*.json")):
        if json_file.name == "current.json":
            continue

        try:
            with open(json_file) as f:
                metadata = json.load(f)

            year = metadata.get("year")
            week = metadata.get("week")
            week_str = f"{year}W{week:02d}"

            for movie in metadata.get("movies", []):
                if not isinstance(movie, dict):
                    continue
                # Use TMDB ID as primary key, fallback to title+year
                if movie.get("tmdb_id"):
                    key = f"tmdb_{movie['tmdb_id']}"
                else:
                    key = f"{movie.get('title', 'unknown')}_{movie.get('year', 0)}"

                rank = stored_rank(movie.get("rank"))
                if rank is None:
                    rank = _NO_BEST_RANK
                on_list = _is_list_film(movie)
                place = chart_order(
                    rank, movie["region"] if on_list else "", _LIST_ORDER
                )
                entry = movies_by_key.get(key)
                if entry is None:
                    # New movie entry
                    entry = dict(movie)
                    entry["weeks"] = []
                    movies_by_key[key] = entry
                    better = True
                else:
                    # Only a strictly better rank moves "best": on a tie the
                    # earlier week keeps it, as before multi-region.
                    better = place < entry["best_place"]

                # One week counts once, even if the film has two entries in it.
                if week_str not in entry["weeks"]:
                    entry["weeks"].append(week_str)
                if better:
                    # Rank and gross come from the same appearance: never a
                    # gross from another week, even a higher one.
                    entry["best_rank"] = rank
                    entry["best_place"] = place
                    entry["only_on_lists"] = on_list
                    gross = None if on_list else _appearance_best_gross(movie)
                    entry["best_weekend_gross"] = 0 if gross is None else gross
                    entry["best_audience"] = (
                        best_list_audience(movie) if on_list else ""
                    )
                    # The region of that rank, for its badge ("#2 FR"); None
                    # for a rank from a week of one region.
                    entry["best_rank_region_tag"] = (
                        lead_region_tag(metadata, movie)
                        if rank != _NO_BEST_RANK
                        else None
                    )

        except Exception as e:
            logger.warning(f"Error reading {json_file}: {e}")
            continue

    movies_list = [m for m in movies_by_key.values() if not m["only_on_lists"]]
    list_movies = [m for m in movies_by_key.values() if m["only_on_lists"]]

    # Sort by best weekend gross (highest first)
    movies_list.sort(key=lambda x: x["best_weekend_gross"], reverse=True)

    # The lists' numbers do not compare with a gross, nor with each other.
    list_movies.sort(key=lambda x: x["best_place"])
    list_movies.sort(key=lambda x: max(x["weeks"]), reverse=True)

    return movies_list + list_movies


@router.get("/overview", response_class=HTMLResponse)
async def movie_overview_page(request: Request):
    """Serve the movie overview page consolidating all movies from all weeks."""
    # Check if configured - if not, redirect to setup
    if not settings.is_configured:
        base = request.scope.get("root_path", "")
        return RedirectResponse(url=f"{base}/setup")

    # Get query parameters for filtering
    page = int(request.query_params.get("page", 1))
    per_page = int(request.query_params.get("per_page", 50))
    status_filter = request.query_params.get("status", "all")
    year_filter_str = request.query_params.get("year", None)
    search_query = request.query_params.get("search", "").strip().lower()

    # Validate per_page
    if per_page not in [20, 50, 100, 200]:
        per_page = 50

    # Aggregate movies from all weeks
    all_movies = await aggregate_all_movies()

    # Avoid synchronous full Radarr fetch here; hydrate via AJAX on the client

    # Load ignore list (needed for filtering and stats)
    ignore_list = IgnoreList()
    ignored_tmdb_ids_set = ignore_list.get_ignored_tmdb_ids()

    # Apply filters
    filtered_movies = all_movies

    # "Hide ignored movies" drops them from every view except the Ignored one,
    # which stays unfiltered on purpose: it is the only place to un-ignore.
    hiding_here = settings.boxarr_ui_hide_ignored and status_filter != "ignored"
    if hiding_here:
        filtered_movies = [
            m for m in filtered_movies if m.get("tmdb_id") not in ignored_tmdb_ids_set
        ]

    # Status filter — ignored movies are excluded from all other status views
    if status_filter == "downloaded":
        filtered_movies = [
            m
            for m in filtered_movies
            if m.get("status") == "Downloaded"
            and m.get("tmdb_id") not in ignored_tmdb_ids_set
        ]
    elif status_filter == "missing":
        filtered_movies = [
            m
            for m in filtered_movies
            if m.get("status") == "Missing"
            and m.get("tmdb_id") not in ignored_tmdb_ids_set
        ]
    elif status_filter == "not_in_radarr":
        filtered_movies = [
            m
            for m in filtered_movies
            if not m.get("radarr_id") and m.get("tmdb_id") not in ignored_tmdb_ids_set
        ]
    elif status_filter == "ignored":
        filtered_movies = [
            m for m in filtered_movies if m.get("tmdb_id") in ignored_tmdb_ids_set
        ]

    # Year filter
    if year_filter_str and year_filter_str.isdigit():
        year_filter = int(year_filter_str)
        filtered_movies = [m for m in filtered_movies if m.get("year") == year_filter]
    else:
        year_filter = None

    # Search filter
    if search_query:
        filtered_movies = [
            m for m in filtered_movies if search_query in (m.get("title") or "").lower()
        ]

    # Get unique years for filter buttons
    all_years = sorted(
        list(set(m.get("year") for m in all_movies if m.get("year"))), reverse=True
    )

    # Calculate pagination
    total_movies = len(filtered_movies)
    total_pages = max(1, (total_movies + per_page - 1) // per_page)
    page = max(1, min(page, total_pages))

    start_idx = (page - 1) * per_page
    end_idx = start_idx + per_page
    paginated_movies = filtered_movies[start_idx:end_idx]

    # Avoid per-request full-library status refresh; client will update via AJAX

    # Count statistics — ignored movies are excluded from all other buckets.
    # "Total" counts them too unless they are hidden on this view, in which
    # case it has to match what the grid shows; on the Ignored tab nothing is
    # hidden, so the real total belongs there. The Ignored card always keeps
    # the real count so the un-ignore escape hatch stays labelled correctly.
    stats = {
        "total": (
            sum(1 for m in all_movies if m.get("tmdb_id") not in ignored_tmdb_ids_set)
            if hiding_here
            else len(all_movies)
        ),
        "in_radarr": sum(
            1
            for m in all_movies
            if m.get("radarr_id") and m.get("tmdb_id") not in ignored_tmdb_ids_set
        ),
        "downloaded": sum(
            1
            for m in all_movies
            if m.get("status") == "Downloaded"
            and m.get("tmdb_id") not in ignored_tmdb_ids_set
        ),
        "missing": sum(
            1
            for m in all_movies
            if m.get("status") == "Missing"
            and m.get("tmdb_id") not in ignored_tmdb_ids_set
        ),
        "not_in_radarr": sum(
            1
            for m in all_movies
            if not m.get("radarr_id") and m.get("tmdb_id") not in ignored_tmdb_ids_set
        ),
        "ignored": sum(
            1 for m in all_movies if m.get("tmdb_id") in ignored_tmdb_ids_set
        ),
    }

    # Get recent weeks for quick navigation
    recent_weeks = await get_available_weeks()
    recent_weeks = recent_weeks[:5]  # Show last 5 weeks

    return templates.TemplateResponse(
        request,
        "overview.html",
        get_template_context(
            request,
            movies=paginated_movies,
            total_movies=total_movies,
            stats=stats,
            recent_weeks=recent_weeks,
            # Pagination
            current_page=page,
            total_pages=total_pages,
            per_page=per_page,
            # Filters
            status_filter=status_filter,
            year_filter=year_filter,
            available_years=all_years,
            search_query=search_query,
            # Features
            auto_add=settings.boxarr_features_auto_add,
            quality_upgrade=settings.boxarr_features_quality_upgrade,
            # Ignore list — a set so the per-card membership tests in the
            # template stay O(1) instead of scanning a list per movie
            ignored_tmdb_ids=ignored_tmdb_ids_set,
        ),
    )


@router.get("/dashboard", response_class=HTMLResponse)
@router.get("/weeks", response_class=HTMLResponse)
async def dashboard_page(request: Request):
    """Serve the weekly view page (legacy dashboard)."""
    # Check if configured - if not, redirect to setup
    if not settings.is_configured:
        base = request.scope.get("root_path", "")
        return RedirectResponse(url=f"{base}/setup")

    # Get query parameters for pagination and filtering
    page = int(request.query_params.get("page", 1))
    per_page = int(request.query_params.get("per_page", 10))
    year_filter_str = request.query_params.get("year", None)

    # Validate per_page
    if per_page not in [10, 20, 50, 100]:
        per_page = 10

    # Get all available weeks
    all_weeks = await get_available_weeks()

    # Apply year filter if specified
    year_filter: Optional[int] = None
    if year_filter_str and year_filter_str.isdigit():
        year_filter = int(year_filter_str)
        weeks = [w for w in all_weeks if w.year == year_filter]
    else:
        weeks = all_weeks

    # Get unique years for filter buttons
    available_years = sorted(list(set(w.year for w in all_weeks)), reverse=True)

    # Calculate pagination
    total_weeks = len(weeks)
    total_pages = (total_weeks + per_page - 1) // per_page  # Ceiling division
    page = max(1, min(page, total_pages))  # Ensure page is within bounds

    start_idx = (page - 1) * per_page
    end_idx = start_idx + per_page
    paginated_weeks = weeks[start_idx:end_idx]

    # For backward compatibility, keep these but empty
    recent_weeks = paginated_weeks
    older_weeks: List[WeekInfo] = []

    # Calculate next scheduled update
    next_update = "Not scheduled"
    if settings.boxarr_scheduler_enabled:
        # Parse cron to get next run time (simplified display)
        import re

        cron_match = re.match(
            r"(\d+) (\d+) \* \* (\d+)", settings.boxarr_scheduler_cron
        )
        if cron_match:
            hour = int(cron_match.group(2))
            apscheduler_day = int(cron_match.group(3))

            # Convert APScheduler day to day name
            # APScheduler: Monday=0, Tuesday=1, ..., Saturday=5, Sunday=6
            apscheduler_days = {
                0: "Monday",
                1: "Tuesday",
                2: "Wednesday",
                3: "Thursday",
                4: "Friday",
                5: "Saturday",
                6: "Sunday",
            }
            day_name = apscheduler_days.get(apscheduler_day, "Unknown")
            next_update = f"{day_name} at {hour}:00"

    # Check if any auto-add filters are active
    auto_add_filters_active = settings.boxarr_features_auto_add and (
        settings.boxarr_features_auto_add_limit < 10
        or settings.boxarr_features_auto_add_genre_filter_enabled
        or settings.boxarr_features_auto_add_rating_filter_enabled
        or settings.boxarr_features_auto_add_language_filter_enabled
        or settings.boxarr_features_auto_add_ignore_rereleases
        # Guarded exactly like the description below: enabled with a 0
        # threshold filters nothing, so it must not claim a filter is active.
        or (
            settings.boxarr_features_auto_add_min_gross_enabled
            and settings.boxarr_features_auto_add_min_gross > 0
        )
    )

    # Build filter description
    filter_descriptions = []
    if (
        settings.boxarr_features_auto_add
        and settings.boxarr_features_auto_add_limit < 10
    ):
        filter_descriptions.append(
            f"At most {settings.boxarr_features_auto_add_limit} added per run"
        )
    if settings.boxarr_features_auto_add_genre_filter_enabled:
        mode = settings.boxarr_features_auto_add_genre_filter_mode
        if mode == "whitelist" and settings.boxarr_features_auto_add_genre_whitelist:
            filter_descriptions.append(
                f"Genre whitelist ({len(settings.boxarr_features_auto_add_genre_whitelist)} genres)"
            )
        elif mode == "blacklist" and settings.boxarr_features_auto_add_genre_blacklist:
            filter_descriptions.append(
                f"Genre blacklist ({len(settings.boxarr_features_auto_add_genre_blacklist)} genres)"
            )
    if (
        settings.boxarr_features_auto_add_rating_filter_enabled
        and settings.boxarr_features_auto_add_rating_whitelist
    ):
        filter_descriptions.append(
            f"Rating filter ({len(settings.boxarr_features_auto_add_rating_whitelist)} ratings)"
        )
    if settings.boxarr_features_auto_add_language_filter_enabled:
        lang_mode = settings.boxarr_features_auto_add_language_filter_mode
        if (
            lang_mode == "whitelist"
            and settings.boxarr_features_auto_add_language_whitelist
        ):
            filter_descriptions.append(
                f"Language whitelist ({len(settings.boxarr_features_auto_add_language_whitelist)} languages)"
            )
        elif (
            lang_mode == "blacklist"
            and settings.boxarr_features_auto_add_language_blacklist
        ):
            filter_descriptions.append(
                f"Language blacklist ({len(settings.boxarr_features_auto_add_language_blacklist)} languages)"
            )
    if settings.boxarr_features_auto_add_ignore_rereleases:
        filter_descriptions.append("Ignore re-releases")
    if (
        settings.boxarr_features_auto_add_min_gross_enabled
        and settings.boxarr_features_auto_add_min_gross > 0
    ):
        filter_descriptions.append(
            "Min weekend gross $"
            f"{format_min_gross(settings.boxarr_features_auto_add_min_gross)}"
        )

    return templates.TemplateResponse(
        request,
        "dashboard.html",
        get_template_context(
            request,
            weeks=weeks,
            recent_weeks=recent_weeks,
            older_weeks=older_weeks,
            total_weeks=total_weeks,
            radarr_configured=bool(settings.radarr_api_key),
            scheduler_enabled=settings.boxarr_scheduler_enabled,
            auto_add=settings.boxarr_features_auto_add,
            quality_upgrade=settings.boxarr_features_quality_upgrade,
            streaming_hits=settings.boxarr_features_streaming_hits,
            next_update=next_update,
            auto_add_filters_active=auto_add_filters_active,
            filter_descriptions=filter_descriptions,
            # Pagination data
            current_page=page,
            total_pages=total_pages,
            per_page=per_page,
            paginated_weeks=paginated_weeks,
            available_years=available_years,
            year_filter=year_filter,
            total_all_weeks=len(all_weeks),
            # (year, number of ISO weeks) choices for the historical-update
            # pickers, newest first
            historical_years=_historical_years(_today()),
        ),
    )


def _min_gross_input_value(value: float) -> str:
    """Format the stored minimum-gross threshold for the setup input.

    Unlike ``format_min_gross`` this renders a bare number - the value of an
    ``<input type="number">``, which a grouping separator would make invalid.

    Never rendered through Jinja's ``int`` filter: that truncates a fractional
    threshold without telling anyone, and on a non-finite value it raises
    OverflowError - which ``do_int`` does not catch, so a single out-of-range
    number in local.yaml would 500 the only page able to fix it. Saves round
    the threshold to whole dollars, so a value written by Boxarr renders
    exactly; the guards below only cover hand-edited or legacy configs.
    """
    try:
        amount = float(value)
    except (TypeError, ValueError):
        return "0"

    if not math.isfinite(amount) or amount <= 0:
        return "0"

    amount = min(amount, MIN_GROSS_MAX)
    return f"{amount:.0f}" if amount.is_integer() else f"{amount}"


# More selected regions than this are summed up as "your N regions" in the
# language suggestion label; app.js applies the same rule in-session.
REGION_LABEL_MAX_NAMES = 3


def region_selection_label(names: List[str]) -> str:
    """Name a region selection for the language suggestion label.

    Args:
        names: Display names of the selected regions, in configured order

    Returns:
        The names joined by commas, or "your N regions" when there are more
        than REGION_LABEL_MAX_NAMES
    """
    if len(names) > REGION_LABEL_MAX_NAMES:
        return f"your {len(names)} regions"
    return ", ".join(names)


# Other names the setup page's region search finds a region by, matched by
# prefix (a catalogue name matches as a substring, an area code exactly):
# "uk" would otherwise find only Ukraine, "usa" nothing at all, and "dom"
# not the US & Canada chart that v2.1 called "Domestic".
REGION_SEARCH_ALIASES: Dict[str, Tuple[str, ...]] = {
    "": ("usa", "us", "united states", "america", "domestic"),
    "GB": ("uk", "britain", "great britain", "england"),
    "AE": ("uae", "emirates"),
    "CZ": ("czechia",),
    "KR": ("korea",),
    "NL": ("holland",),
    "TR": ("turkey",),
}


def streaming_lists_text(sources: Sequence[Source]) -> str:
    """Name the streaming lists for the setup page's "Include streaming hits".

    E.g. "the Top 10 lists of Netflix and Prime Video, and from Nielsen's US
    list for the other services". The sentence before it ends in "from".
    """
    services = [source.name for source in sources if source.description is None]
    parts = [f"the Top 10 lists of {join_names(services)}"] if services else []
    parts += [source.description for source in sources if source.description]
    return ", and from ".join(parts)


def _region_picker_rows(configured: List[str]) -> List[Dict[str, object]]:
    """Return the setup page's region checkboxes, in display order.

    The configured regions come first, checked and in configured order - the
    order a save posts back, so a hand-written list is never re-sorted. A
    configured code missing from the catalogue still gets a checked row
    ("ZZ (not in list)"), so saving the page keeps it instead of silently
    dropping it. Every other catalogue region follows in catalogue order.
    app.js never moves a row: a region checked later stays where it is and
    is appended to the selection order it posts.

    Each row has ``value`` (what the checkbox posts: the code, or "domestic"
    for the US & Canada chart, whose code is ""), ``code``, ``name`` (the
    name every page uses, see region_name), ``checked``, ``aliases``
    (REGION_SEARCH_ALIASES joined by "|") and ``hint``: for a code outside
    the catalogue that people use for one in it, that one ("GB" for "UK"),
    else None.
    """
    names = dict(BOX_OFFICE_REGIONS)

    def row(code: str, checked: bool) -> Dict[str, object]:
        listed = code in names
        return {
            "value": code or DOMESTIC_REGION,
            "code": code,
            "name": region_name(code) if listed else f"{code} (not in list)",
            "checked": checked,
            "aliases": "|".join(REGION_SEARCH_ALIASES.get(code, ())),
            "hint": None if listed else area_code_hint(code),
        }

    rows = [row(code, True) for code in configured]
    rows.extend(
        row(code, False) for code, _ in BOX_OFFICE_REGIONS if code not in configured
    )
    return rows


@router.get("/setup", response_class=HTMLResponse)
async def setup_page(request: Request):
    """Serve the setup page."""
    # Parse current cron for display
    cron = settings.boxarr_scheduler_cron
    import re

    cron_match = re.match(r"(\d+) (\d+) \* \* (\d+)", cron)

    # Extract current cron settings
    apscheduler_day = (
        int(cron_match.group(3)) if cron_match else 1
    )  # Default Tuesday (APScheduler format)
    current_time = int(cron_match.group(2)) if cron_match else 23

    # Convert APScheduler day numbering to HTML form values
    # APScheduler: Monday=0, Tuesday=1, ..., Saturday=5, Sunday=6
    # HTML form: Sunday=0, Monday=1, ..., Saturday=6
    apscheduler_to_html = {
        0: 1,  # Monday: 0 -> 1
        1: 2,  # Tuesday: 1 -> 2
        2: 3,  # Wednesday: 2 -> 3
        3: 4,  # Thursday: 3 -> 4
        4: 5,  # Friday: 4 -> 5
        5: 6,  # Saturday: 5 -> 6
        6: 0,  # Sunday: 6 -> 0
    }
    current_day = apscheduler_to_html.get(
        apscheduler_day, 2
    )  # Default to Tuesday if unknown

    # Language picker options. Radarr is not queried here so a slow or
    # unreachable instance cannot stall the setup page: the bundled vocabulary
    # renders immediately and the client merges the live list from
    # /api/config/languages (or the connection test) once it arrives.
    # Configured values are included so a hand-edited name still renders, and
    # the selections for the active mode are pinned first - the picker keeps
    # them at the top, and this makes it true before any JS runs.
    language_whitelist = settings.boxarr_features_auto_add_language_whitelist
    language_blacklist = settings.boxarr_features_auto_add_language_blacklist
    language_mode = settings.boxarr_features_auto_add_language_filter_mode
    all_languages = merge_language_options(
        RADARR_LANGUAGES, language_whitelist, language_blacklist
    )
    # Selections are matched case-insensitively: a hand-edited "norwegian" is
    # merged into the option spelled "Norwegian" and must still render ticked,
    # or the save would drop it.
    whitelist_keys = {name.casefold() for name in language_whitelist}
    blacklist_keys = {name.casefold() for name in language_blacklist}
    whitelist_selected = {n for n in all_languages if n.casefold() in whitelist_keys}
    blacklist_selected = {n for n in all_languages if n.casefold() in blacklist_keys}
    selected = (
        blacklist_selected if language_mode == "blacklist" else whitelist_selected
    )
    language_options = [n for n in all_languages if n in selected] + [
        n for n in all_languages if n not in selected
    ]
    box_office_regions = configured_box_office_regions(settings)
    box_office_region_rows = _region_picker_rows(box_office_regions)
    # The whole map, keyed by area code, so the chips can follow the region
    # picker in-session instead of being pinned to the persisted regions -
    # which during first-run setup are nobody's actual choice.
    language_region_suggestions = dict(REGION_DEFAULT_LANGUAGES)

    return templates.TemplateResponse(
        request,
        "setup.html",
        get_template_context(
            request,
            radarr_configured=bool(settings.radarr_api_key),
            is_configured=bool(settings.radarr_api_key),
            # Current settings for prefilling
            radarr_url=str(settings.radarr_url),
            radarr_api_key_set=bool(settings.radarr_api_key),  # never the key (#136)
            root_folder=str(settings.radarr_root_folder),
            quality_profile_default=settings.radarr_quality_profile_default,
            quality_profile_upgrade=settings.radarr_quality_profile_upgrade,
            # Minimum availability controls
            radarr_minimum_availability_enabled=settings.radarr_minimum_availability_enabled,
            radarr_minimum_availability=settings.radarr_minimum_availability.value,
            # Root folder mapping configuration
            root_folder_mapping_enabled=settings.radarr_root_folder_config.enabled,
            root_folder_mappings=[
                {
                    "genres": mapping.genres,
                    "root_folder": mapping.root_folder,
                    "priority": mapping.priority,
                }
                for mapping in settings.radarr_root_folder_config.mappings
            ],
            scheduler_enabled=settings.boxarr_scheduler_enabled,
            scheduler_cron=settings.boxarr_scheduler_cron,
            scheduler_day=current_day,
            scheduler_time=current_time,
            auto_add=settings.boxarr_features_auto_add,
            quality_upgrade=settings.boxarr_features_quality_upgrade,
            # Box office fetch limit
            box_office_limit=settings.boxarr_features_box_office_limit,
            # Box office regions: one checkbox per region, the configured ones
            # first and in configured order (see _region_picker_rows).
            box_office_region_rows=box_office_region_rows,
            box_office_region_count=len(box_office_regions),
            box_office_region_max=MAX_BOX_OFFICE_REGIONS,
            # The environment variable outranks local.yaml: a selection made
            # here would never apply, so the picker is shown disabled.
            box_office_region_env_locked=box_office_regions_set_by_env(settings),
            # Named like the checked rows ("ZZ (not in list)"), which is what
            # app.js reads when the picker changes.
            box_office_region_name=region_selection_label(
                [str(row["name"]) for row in box_office_region_rows if row["checked"]]
            ),
            # The streaming services' own lists, named as they are registered
            streaming_hits=settings.boxarr_features_streaming_hits,
            streaming_hits_env_locked=streaming_hits_set_by_env(settings),
            streaming_lists_text=streaming_lists_text(SOURCES),
            # Auto tagging
            auto_tag_enabled=settings.boxarr_features_auto_tag_enabled,
            auto_tag_text=settings.boxarr_features_auto_tag_text,
            # New auto-add advanced options
            auto_add_limit=settings.boxarr_features_auto_add_limit,
            genre_filter_enabled=settings.boxarr_features_auto_add_genre_filter_enabled,
            genre_filter_mode=settings.boxarr_features_auto_add_genre_filter_mode,
            genre_whitelist=settings.boxarr_features_auto_add_genre_whitelist,
            genre_blacklist=settings.boxarr_features_auto_add_genre_blacklist,
            rating_filter_enabled=settings.boxarr_features_auto_add_rating_filter_enabled,
            rating_whitelist=settings.boxarr_features_auto_add_rating_whitelist,
            ignore_rereleases=settings.boxarr_features_auto_add_ignore_rereleases,
            # Language filter settings
            language_filter_enabled=settings.boxarr_features_auto_add_language_filter_enabled,
            language_filter_mode=language_mode,
            # Sorted lists, not sets: the picker serializes these to JSON so the
            # client can seed its selection state from the configured values.
            language_whitelist=sorted(whitelist_selected),
            language_blacklist=sorted(blacklist_selected),
            language_options=language_options,
            language_suggested=suggested_languages(box_office_regions),
            language_region_suggestions=language_region_suggestions,
            # Minimum weekend gross filter (USD). The amount is formatted here
            # rather than in the template: rendering a float through Jinja's
            # `int` filter truncates a fraction silently and raises on a
            # non-finite legacy value, 500ing the only page that could fix it.
            min_gross_enabled=settings.boxarr_features_auto_add_min_gross_enabled,
            min_gross_display=_min_gross_input_value(
                settings.boxarr_features_auto_add_min_gross
            ),
            # The input's `max`, from the same constant the field is validated
            # against: without it a fat-fingered amount is HTML5-valid, sails
            # past form.checkValidity() and comes back as a bare 422 that takes
            # every other edit on the page down with it.
            min_gross_max=f"{MIN_GROSS_MAX:.0f}",
            # URL base for reverse proxy support
            url_base=settings.boxarr_url_base,
            # Settings → Security (#151): sign-in, the API key, sessions and
            # where this request came from. Never a hash, key or token.
            auth_security=_security_context(request),
        ),
    )


def _last_iso_week(year: int) -> int:
    """Return the last ISO week number of a year (52 or 53).

    Dec 28 is always in the last ISO week of its own year, whereas Dec 31 can
    fall in week 1 of the following year (e.g. 2018-12-31), which would wrongly
    report the last week as 1.
    """
    return date(year, 12, 28).isocalendar()[1]


def _today() -> date:
    """Return today's date (a seam so tests can pin the clock)."""
    return date.today()


def _historical_years(today: date) -> List[Tuple[int, int]]:
    """Return the dashboard's historical-update year choices, newest first.

    Each entry is ``(year, last ISO week)`` so the week pickers can offer
    exactly the weeks that year has: 52, or 53 in years such as 2020 and 2026
    (whose W53 weekend is January 1-3 of the next calendar year).

    The newest year is the smaller of the calendar year and the ISO year:
    - On January 1-3 of a year that starts on a Friday-Sunday (e.g. 2027)
      today is still in the previous ISO year's last week, so the new year has
      no week to offer yet.
    - On December 29-31 today can already be ISO week 1 of the next year, but
      /update-week rejects a year after the current calendar year (and that
      week's weekend has not happened yet).
    """
    newest = min(today.year, today.isocalendar()[0])
    return [(year, _last_iso_week(year)) for year in range(newest, 2019, -1)]


def _previous_week(year: int, week: int) -> Tuple[int, int]:
    """Compute the (year, week) immediately preceding the given ISO week."""
    prev_week_num = week - 1
    prev_year = year
    if prev_week_num < 1:
        prev_year = year - 1
        prev_week_num = _last_iso_week(prev_year)
    return prev_year, prev_week_num


def _next_week(year: int, week: int) -> Tuple[int, int]:
    """Compute the (year, week) immediately following the given ISO week."""
    next_week_num = week + 1
    next_year = year
    if next_week_num > _last_iso_week(year):
        next_year = year + 1
        next_week_num = 1
    return next_year, next_week_num


@router.get("/{year}W{week}", response_class=HTMLResponse)
async def serve_weekly_page(request: Request, year: int, week: int):
    """Serve a specific week's page using template with dynamic data."""
    from datetime import date, datetime, timedelta

    from ...core.radarr import RadarrService

    # Check for JSON data file
    json_file = (
        Path(settings.boxarr_data_directory)
        / "weekly_pages"
        / f"{year}W{week:02d}.json"
    )

    if not json_file.exists():
        raise HTTPException(status_code=404, detail="Week not found")

    # Load week data — a truncated/corrupt file degrades to a 404 instead of a 500
    try:
        with open(json_file) as f:
            metadata = json.load(f)
    except (json.JSONDecodeError, OSError) as exc:
        logger.error(f"Could not read weekly data for {year}W{week:02d}: {exc}")
        raise HTTPException(
            status_code=404, detail="Week data is unavailable or corrupted"
        )

    movies = metadata.get("movies", [])

    # A week of several regions (or one whose region failed) gets a header
    # line, banners, region tags and tabs; ?region=XX shows that region's
    # chart. So does a week with streaming lists, which share one more tab.
    # A legacy or plain one-region week is left exactly as it was.
    region_view = build_region_view(
        metadata,
        request.query_params.get("region"),
        lists_read_again(year, week),
    )
    if region_view is not None and isinstance(movies, list):
        movies = region_movies(
            movies,
            region_view["selected"],
            region_view["list_names"],
            region_view["one_region"],
        )

    # Avoid synchronous full Radarr fetch; client will refresh statuses via AJAX

    # Calculate counts (for future use/debugging)
    # matched_count = sum(1 for m in movies if m.get("radarr_id"))
    # downloaded_count = sum(1 for m in movies if m.get("status") == "Downloaded")
    # missing_count = sum(1 for m in movies if m.get("status") == "Missing")

    # Calculate week dates
    monday = date.fromisocalendar(year, week, 1)
    friday = monday + timedelta(days=4)
    sunday = monday + timedelta(days=6)

    # Determine prev/next weeks
    prev_week = None
    next_week = None

    # Check for previous week
    prev_year, prev_week_num = _previous_week(year, week)

    prev_json = (
        Path(settings.boxarr_data_directory)
        / "weekly_pages"
        / f"{prev_year}W{prev_week_num:02d}.json"
    )
    if prev_json.exists():
        prev_week = {"year": prev_year, "week": prev_week_num}

    # Check for next week
    next_year, next_week_num = _next_week(year, week)

    next_json = (
        Path(settings.boxarr_data_directory)
        / "weekly_pages"
        / f"{next_year}W{next_week_num:02d}.json"
    )
    if next_json.exists():
        next_week = {"year": next_year, "week": next_week_num}

    # Convert generated_at string to datetime if present
    generated_at = None
    if metadata.get("generated_at"):
        try:
            generated_at = datetime.fromisoformat(metadata.get("generated_at"))
        except (ValueError, TypeError):
            # If parsing fails, leave as None
            pass

    # Load ignore list
    ignore_list = IgnoreList()
    ignored_tmdb_ids = ignore_list.get_ignored_tmdb_ids()

    # Header counts. Ignored movies still render (hidden) so they can be
    # revealed client-side, but once they are hidden the summary has to count
    # only what is on screen — otherwise the page claims 10 movies above 8 cards.
    hide_ignored = settings.boxarr_ui_hide_ignored
    hidden_count = (
        sum(1 for m in movies if m.get("tmdb_id") in ignored_tmdb_ids)
        if hide_ignored
        else 0
    )
    counted = (
        [m for m in movies if m.get("tmdb_id") not in ignored_tmdb_ids]
        if hide_ignored
        else movies
    )
    summary = {
        "total": len(counted),
        "in_radarr": sum(1 for m in counted if m.get("radarr_id")),
        "downloaded": sum(1 for m in counted if m.get("has_file")),
        "missing": sum(1 for m in counted if not m.get("radarr_id")),
    }

    return templates.TemplateResponse(
        request,
        "weekly.html",
        get_template_context(
            request,
            week_data={
                "year": year,
                "week": week,
                "friday": friday,
                "sunday": sunday,
                "movies": movies,
                "generated_at": generated_at,
            },
            auto_add=settings.boxarr_features_auto_add,
            scheduler_enabled=settings.boxarr_scheduler_enabled,
            previous_week=f"{prev_year}W{prev_week_num:02d}" if prev_week else None,
            next_week=f"{next_year}W{next_week_num:02d}" if next_week else None,
            ignored_tmdb_ids=ignored_tmdb_ids,
            summary=summary,
            hidden_count=hidden_count,
            # None for a legacy or plain one-region week: no region elements.
            region_view=region_view,
        ),
    )


@router.get("/api/weeks")
async def get_weeks():
    """Get list of all available weeks with metadata."""
    return await get_available_weeks()


@router.delete("/api/weeks/{year}/W{week}/delete")
async def delete_week(year: int, week: int):
    """Delete a specific week's data files."""
    try:
        weekly_pages_dir = Path(settings.boxarr_data_directory) / "weekly_pages"
        html_file = weekly_pages_dir / f"{year}W{week:02d}.html"
        json_file = weekly_pages_dir / f"{year}W{week:02d}.json"

        deleted_files = []
        if html_file.exists():
            html_file.unlink()
            deleted_files.append("HTML")
        if json_file.exists():
            json_file.unlink()
            deleted_files.append("JSON")

        if deleted_files:
            logger.info(
                f"Deleted week {year}W{week:02d} files: {', '.join(deleted_files)}"
            )
            return {"success": True, "message": f"Deleted week {year}W{week:02d}"}
        else:
            return {"success": False, "message": "Week not found"}
    except Exception as e:
        logger.error(f"Error deleting week: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# The widgets are made to be embedded in other dashboards, so their GET
# responses stay readable from any origin. They carry nothing but the public
# chart. No other route sends a CORS header (#136).
WIDGET_CORS_HEADERS = {"Access-Control-Allow-Origin": "*"}


@router.get("/api/widget", response_class=HTMLResponse)
async def get_widget(request: Request):
    """Get embeddable widget HTML."""
    try:
        # Get current week data
        widget_data = await get_widget_data()

        # Build the base URL with correct scheme, host, and base path
        # request.base_url already includes the root_path from FastAPI
        full_url = str(request.base_url).rstrip("/") + "/"
        full_url_attr = html.escape(full_url, quote=True)

        # Simple widget HTML — escape all dynamic values to prevent stored XSS
        # from scraped movie titles persisted into weekly JSON.
        list_items = "".join(
            f"<li>{html.escape(str(m['title']))}{_widget_region_tag(m)}</li>"
            for m in widget_data.movies[:5]
        )
        widget_html = f"""
        <div class="boxarr-widget">
            <h3>Box Office Week {widget_data.current_week}, {widget_data.current_year}</h3>
            <ol>
                {list_items}
            </ol>
            <a href="{full_url_attr}">View Full List</a>
        </div>
        """
        return HTMLResponse(content=widget_html, headers=WIDGET_CORS_HEADERS)
    except Exception as e:
        logger.error(f"Error generating widget: {e}")
        return HTMLResponse(
            content="<div>Error loading widget</div>", headers=WIDGET_CORS_HEADERS
        )


def _widget_region_tag(movie: dict) -> str:
    """A widget item's region tag as HTML (" <small>FR</small>"), or ""."""
    tag = movie.get("region_tag")
    return f" <small>{html.escape(str(tag))}</small>" if tag else ""


@router.get("/api/widget/json", response_model=WidgetData)
async def get_widget_json(response: Response):
    """Get widget data as JSON."""
    response.headers.update(WIDGET_CORS_HEADERS)
    return await get_widget_data()


async def get_available_weeks() -> List[WeekInfo]:
    """Get all available weeks with metadata."""
    weekly_pages_dir = Path(settings.boxarr_data_directory) / "weekly_pages"
    if not weekly_pages_dir.exists():
        return []

    weeks = []
    for json_file in sorted(weekly_pages_dir.glob("*.json"), reverse=True):
        if json_file.name == "current.json":
            continue

        try:
            with open(json_file) as f:
                metadata = json.load(f)

            # Calculate date range
            from datetime import datetime, timedelta

            year = metadata["year"]
            week = metadata["week"]

            # Get first day of week (ISO Monday), matching serve_weekly_page
            # and the JSON generator so the overview and week pages agree.
            week_start = date.fromisocalendar(year, week, 1)
            week_end = week_start + timedelta(days=6)

            date_range = (
                f"{week_start.strftime('%b %d')} - {week_end.strftime('%b %d, %Y')}"
            )

            # Count matched movies
            movies = metadata.get("movies", [])
            matched_count = sum(1 for m in movies if m.get("radarr_id"))

            # Get timestamp
            timestamp_str = metadata.get("generated_at", "Unknown")
            if timestamp_str != "Unknown":
                try:
                    # Parse and format the timestamp
                    ts = datetime.fromisoformat(timestamp_str.replace("Z", "+00:00"))
                    timestamp_str = ts.strftime("%Y-%m-%d %H:%M")
                except (ValueError, AttributeError):
                    pass

            weeks.append(
                WeekInfo(
                    year=year,
                    week=week,
                    filename=f"{year}W{week:02d}.html",
                    date_range=date_range,
                    movie_count=len(movies),
                    matched_count=matched_count,
                    has_data=True,
                    timestamp_str=timestamp_str,
                )
            )
        except Exception as e:
            logger.warning(f"Error reading {json_file}: {e}")
            continue

    return weeks


async def get_widget_data() -> WidgetData:
    """Get current week widget data."""
    weekly_pages_dir = Path(settings.boxarr_data_directory) / "weekly_pages"

    # Find most recent week, skipping any unreadable/corrupt files
    json_files = sorted(weekly_pages_dir.glob("*.json"), reverse=True)
    for json_file in json_files:
        if json_file.name == "current.json":
            continue
        try:
            with open(json_file) as f:
                metadata = json.load(f)
            movies = []
            # A box office chart, as before: films only found on streaming
            # lists are left out, and take no place.
            charted = [
                m
                for m in metadata.get("movies", [])
                if not (isinstance(m, dict) and _is_list_film(m))
            ]
            for m in charted[:10]:
                item = {
                    "rank": m.get("rank"),
                    "title": m.get("title"),
                    "gross": m.get("weekend_gross"),
                    # The region of the rank and gross: the film's lead
                    # region ("" is US & Canada); None for a week stored
                    # before regions were recorded.
                    "region": m.get("region"),
                }
                # A week of several regions also tags each film with that
                # region ("DOM", "FR"), as the weekly page's rank badges do.
                tag = lead_region_tag(metadata, m)
                if tag is not None:
                    item["region_tag"] = tag
                movies.append(item)
            return WidgetData(
                current_week=metadata["week"],
                current_year=metadata["year"],
                movies=movies,
            )
        except (json.JSONDecodeError, OSError, KeyError) as exc:
            logger.warning(f"Skipping unreadable widget data file {json_file}: {exc}")
            continue

    return WidgetData(
        current_week=0,
        current_year=datetime.now().year,
        movies=[],
    )
