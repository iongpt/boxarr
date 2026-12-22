"""The weekly page's per-region view of a merged multi-region week.

A week built from several box office regions is stored as one deduplicated
list: each film keeps a row per region it charted in (``regions``) and its
top-level rank, grosses and ``region`` come from its best (lead) appearance.
The weekly page shows that combined list, or one region's chart from the same
file (``?region=XX``), with a line naming each region and a banner for any
region that did not come through this run.

None of that is shown for a legacy week (no ``regions`` key) or a week of one
region that came through: :func:`build_region_view` returns None, and the page
renders exactly as before multi-region.

A week built with streaming hits on also holds the streaming services' lists,
as charts of their own (``src.core.region_charts.is_streaming``). They share one
tab (``?region=streaming``) and at most one banner. A list's own number is only
ever shown next to that list's name, and never as dollars. With one box office
region the cinema cards then stay as they are without lists, apart from an
"Also:" line.

Every code and name here is server data from the stored file - which a user
can hand-edit - so the template escapes all of it, and a ``?region`` value is
only ever used after it matched one of the file's own codes.
"""

import math
from datetime import date, datetime, timedelta
from typing import (
    Any,
    Callable,
    Collection,
    Dict,
    List,
    Optional,
    Sequence,
    Set,
    Tuple,
)

from ...core.boxoffice import BOX_OFFICE_REGIONS, area_code_hint
from ...core.region_charts import (
    FAILED_AT_RADARR,
    chart_order,
    is_streaming,
    lead_row,
    region_order,
)
from ...core.scheduler import scheduler_timezone
from ...core.streaming import SOURCES
from ...utils.config import settings

STATUS_OK = "ok"

# The ?region= value that selects the US & Canada chart, whose code is "".
DOMESTIC_PARAM = "domestic"

# Short tag of the US & Canada chart on a rank badge.
DOMESTIC_TAG = "DOM"

# The ?region= value of the one tab that holds every streaming list.
STREAMING_PARAM = "streaming"

# No list counts this many views or minutes in a week: a stored number from
# here up is broken, and is not shown.
_MAX_AUDIENCE = 10**12

_REGION_NAMES = dict(BOX_OFFICE_REGIONS)
_SOURCE_NAMES = {source.code: source.name for source in SOURCES}


def region_name(code: str) -> str:
    """Display name of a region: "US & Canada", a catalogue name, or the code.

    The one name a region goes by on every page and in every message: the
    weekly page's line, tabs and banners, and - through
    :func:`named_region_status` - the toasts after an update.
    """
    if code == "":
        return "US & Canada"
    return _REGION_NAMES.get(code, code)


def named_region_status(statuses: Any) -> Any:
    """A run's region status entries for an API answer, each with its name.

    A region's stored entry carries only the area code; an answer adds
    ``name`` (:func:`region_name`) to it, so a page words its messages with
    the names the weekly page uses. A streaming list's entry has its own.
    Anything that is not a readable entry is passed through as it is, and the
    stored entries are never changed.
    """
    if not isinstance(statuses, list):
        return statuses
    return [
        (
            {**entry, "name": entry.get("name") or region_name(entry["region"])}
            if isinstance(entry, dict) and isinstance(entry.get("region"), str)
            else entry
        )
        for entry in statuses
    ]


def join_names(names: Sequence[str]) -> str:
    """Join names for a sentence: "Netflix, Prime Video and Apple TV"."""
    if len(names) < 2:
        return "".join(names)
    return f"{', '.join(names[:-1])} and {names[-1]}"


def region_tag(code: str) -> str:
    """Short tag of a region for a rank badge: "DOM" or the area code."""
    return code or DOMESTIC_TAG


def region_param(code: str) -> str:
    """The ?region= value that selects a region."""
    return code or DOMESTIC_PARAM


def stored_rank(value: object) -> Optional[int]:
    """A stored rank, or None when it is missing or not a whole number."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def stored_gross(value: object) -> Optional[float]:
    """A stored gross, or None when it is missing or not a finite number."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        amount = float(value)
        if math.isfinite(amount):
            return amount
    return None


def _row_value(
    row: Dict[str, Any],
    movie: Dict[str, Any],
    key: str,
    usable: Callable[[object], Optional[Any]],
) -> Any:
    """A region row's rank or gross, as a region tab shows it.

    A null stays null: the region printed none, and the film's own value
    is another region's. A value the page cannot show - a hand-edited file
    - falls back to the film's own, or to None when that is unusable too.
    """
    value = row.get(key)
    if value is None or usable(value) is not None:
        return value
    own = movie.get(key)
    return own if usable(own) is not None else None


def _file_regions(metadata: Dict[str, Any]) -> List[str]:
    """The stored week's region codes, in configured order, each once."""
    regions = metadata.get("regions")
    if not isinstance(regions, list):
        return []
    codes: List[str] = []
    for code in regions:
        if isinstance(code, str) and code not in codes:
            codes.append(code)
    return codes


def lead_region_tag(metadata: Dict[str, Any], movie: Dict[str, Any]) -> Optional[str]:
    """The tag of the region a stored film's rank and gross are from.

    Only a week of several regions has one ("DOM", "FR"): the film's own
    ``region``, its lead appearance. A week of one region, a legacy week and
    a film without a readable region have None, so what shows them stays as
    it was before multi-region. A film found only on streaming lists has its
    list's name, whatever the regions.
    """
    region = movie.get("region")
    if not isinstance(region, str):
        return None
    if is_streaming(region):
        return list_names(metadata).get(region) or _list_name(region)
    regions = [code for code in _file_regions(metadata) if not is_streaming(code)]
    return region_tag(region) if len(regions) > 1 else None


def _list_name(code: str, entry: Optional[Dict[str, Any]] = None) -> str:
    """A streaming list's name: the file's, else Boxarr's own, else its code."""
    name = entry.get("name") if entry else None
    if isinstance(name, str) and name:
        return name
    return _SOURCE_NAMES.get(code, code)


def list_names(metadata: Dict[str, Any]) -> Dict[str, str]:
    """The names of a stored week's streaming lists by code, in page order.

    They are the file's own, so a list keeps its name once Boxarr no longer
    reads it.
    """
    entries = _entries_by_region(metadata)
    return {
        code: _list_name(code, entries.get(code))
        for code in _file_regions(metadata)
        if is_streaming(code)
    }


def _file_statuses(metadata: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The stored week's region status entries that can be read."""
    statuses = metadata.get("region_status")
    if not isinstance(statuses, list):
        return []
    return [
        entry
        for entry in statuses
        if isinstance(entry, dict) and isinstance(entry.get("region"), str)
    ]


def _entries_by_region(metadata: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """The stored week's region status entries by code, the first of each."""
    by_code: Dict[str, Dict[str, Any]] = {}
    for entry in _file_statuses(metadata):
        by_code.setdefault(entry["region"], entry)
    return by_code


def _status_of(entry: Optional[Dict[str, Any]]) -> str:
    status = entry.get("status") if entry else None
    return status if isinstance(status, str) and status else STATUS_OK


def has_region_view(metadata: Dict[str, Any]) -> bool:
    """Whether the weekly page shows the region elements for this week.

    Only a week of several regions, or one where a region's status is not
    ok, gets them; a legacy or a plain one-region week renders as before.
    """
    codes = _file_regions(metadata)
    if not codes:
        return False
    if len(codes) > 1:
        return True
    return any(_status_of(entry) != STATUS_OK for entry in _file_statuses(metadata))


def selected_region(requested: Optional[str], codes: List[str]) -> Optional[str]:
    """Resolve a ?region= value against the week's own region codes.

    Args:
        requested: The raw query value, or None
        codes: The week's region codes

    Returns:
        The matching code ("" for domestic), or None - the combined list -
        for a missing, empty or unknown value. The raw value itself is never
        returned, so it can never be echoed into the page.
    """
    token = (requested or "").strip()
    if not token:
        return None
    code = "" if token.lower() == DOMESTIC_PARAM else token.upper()
    return code if code in codes else None


def _parse_date(value: Any) -> Optional[date]:
    if not isinstance(value, str) or not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _parse_datetime(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def weekend_text(entry: Optional[Dict[str, Any]]) -> str:
    """Describe the Mojo weekend a region's chart covers, for a tooltip.

    E.g. "Weekend of Oct 29 - Nov 1, 2026 (Box Office Mojo 2026W44)".
    """
    if not entry:
        return ""
    start = _parse_date(entry.get("weekend_start"))
    end = _parse_date(entry.get("weekend_end"))
    if start and end:
        text = f"Weekend of {start.strftime('%b')} {start.day} - "
        text += f"{end.strftime('%b')} {end.day}, {end.year}"
    elif end:
        text = f"Weekend ending {end.strftime('%b')} {end.day}, {end.year}"
    else:
        text = ""
    bom_week = entry.get("bom_week")
    if isinstance(bom_week, str) and bom_week:
        mojo = f"Box Office Mojo {bom_week}"
        text = f"{text} ({mojo})" if text else mojo
    return text


def list_dates(entry: Dict[str, Any]) -> str:
    """The days a streaming list covers: "Dec 7 - Dec 13", or "Dec 16" for a
    list that is only ever "as it is today"."""
    days = [_parse_date(entry.get(key)) for key in ("weekend_start", "weekend_end")]
    if days[1] is None:
        return ""
    return " - ".join(f"{day.strftime('%b')} {day.day}" for day in days if day)


def _is_kept(entry: Dict[str, Any]) -> bool:
    """Whether a list that failed still has the last list read to show."""
    return _status_of(entry) == "stale" and bool(
        entry.get("listed") or entry.get("movies")
    )


def _list_failed(entry: Dict[str, Any]) -> bool:
    return _status_of(entry) in ("error", "stale")


def _list_note(entry: Dict[str, Any], name: str) -> str:
    """What the Streaming tab says of one list: "Apple TV: Dec 16, nothing new"."""
    if _status_of(entry) == "no_data":
        text = "no new list"
    elif _list_failed(entry) and not _is_kept(entry):
        text = "not available"
    else:
        text = list_dates(entry)
        if entry.get("movies") == 0:
            text = f"{text}, nothing new" if text else "nothing new"
    return f"{name}: {text}" if text else name


def _unread_lists_message(missing: List[str], kept: List[str], lasting: bool) -> str:
    """The banner's words on lists that could not be read.

    Args:
        missing: The names of those with nothing to show
        kept: The names of those that still show the last list read
        lasting: Whether Boxarr still tries to read them
    """
    names = missing + kept
    several = len(names) > 1
    text = f"Could not read the {join_names(names)} {'lists' if several else 'list'}"
    if missing and kept:
        text += (
            f": films from {join_names(missing)} may be missing, and those from "
            f"{join_names(kept)} are from an earlier update."
        )
    elif missing:
        text += f", so {'their' if several else 'its'} films may be missing."
    else:
        text += (
            f", so {'their' if several else 'its'} films are from an earlier update."
        )
    return f"{text} If this lasts, look for a Boxarr update." if lasting else text


def _not_looked_up_message(names: List[str], kept: List[str], every: bool) -> str:
    """The banner's words on lists whose films Radarr could not look up.

    Args:
        names: The names of those lists
        kept: The names of those of them that still show the last films
        every: Whether that is every list of the week
    """
    text = "Radarr could not look up " + (
        "the streaming films" if every else f"the films from {join_names(names)}"
    )
    if not kept:
        return f"{text}, so they may be missing."
    those = "they" if len(kept) == len(names) else f"those from {join_names(kept)}"
    return f"{text}, so {those} are from an earlier update."


def _streaming_banner(
    lists: Dict[str, Dict[str, Any]],
    names: Dict[str, str],
    read_again: Collection[str],
) -> Optional[Dict[str, str]]:
    """The one banner about a week's streaming lists; None when none failed.

    A list that failed because Radarr could not name its films is Radarr's
    problem, and says so; so is a list that came through without a film Radarr
    could not look up. A service without a new list has not failed.

    Args:
        lists: Each list's status entry by code, in page order
        names: The lists' names by code
        read_again: Codes of the lists Regenerate reads for this week. For
            the others the banner only says what is missing: nothing can
            bring it back
    """
    failed = {code: entry for code, entry in lists.items() if _list_failed(entry)}
    partly = [
        code
        for code, entry in lists.items()
        if _status_of(entry) == STATUS_OK and entry.get("unchecked")
    ]
    if not failed and not partly:
        return None

    at_radarr = [
        code
        for code, entry in failed.items()
        if entry.get("failed_at") == FAILED_AT_RADARR
    ]
    unread = [code for code in failed if code not in at_radarr]

    def _names(codes: List[str], kept: bool) -> List[str]:
        return [names[code] for code in codes if _is_kept(failed[code]) is kept]

    def _any_read_again(codes: List[str]) -> bool:
        return any(code in read_again for code in codes)

    messages = []
    if unread:
        messages.append(
            _unread_lists_message(
                _names(unread, False), _names(unread, True), _any_read_again(unread)
            )
        )
    if at_radarr:
        messages.append(
            _not_looked_up_message(
                [names[code] for code in at_radarr],
                _names(at_radarr, True),
                every=len(at_radarr) == len(lists),
            )
        )
    elif partly:
        messages.append(
            "Radarr could not look up some of the streaming films, so they are "
            "missing."
        )
    if _any_read_again(at_radarr or partly):
        messages.append("Press Regenerate to try again.")
    return {
        "code": STREAMING_PARAM,
        # Red only for a list with nothing to show.
        "status": "stale" if all(map(_is_kept, failed.values())) else "error",
        "message": " ".join(messages),
    }


def _short_number(count: int) -> str:
    """A count in three digits: 23.5M, 161M, 1.15B."""
    if count < 10**6:
        return f"{count:,}"
    count = round(count, 3 - len(str(count)))
    size, letter = (10**9, "B") if count >= 10**9 else (10**6, "M")
    return f"{count / size:g}{letter}"


def audience_text(audience: Any, named: Collection[str] = ()) -> str:
    """A streaming list's own number, e.g. "161M minutes on Apple TV".

    Args:
        audience: A row's stored ``audience``: {count, unit} and perhaps
            {services}, where the film was watched
        named: Lists the card names already; a service among them is not
            named again

    Returns:
        The text, or "" for a list that only gives an order and for a value
        that is no such number (a hand-edited file)
    """
    if not isinstance(audience, dict):
        return ""
    count, unit = audience.get("count"), audience.get("unit")
    if not isinstance(count, int) or isinstance(count, bool):
        return ""
    if not 0 < count < _MAX_AUDIENCE or not isinstance(unit, str) or not unit:
        return ""
    text = f"{_short_number(count)} {unit}"
    services = audience.get("services")
    known = {name.casefold() for name in named}
    where = [
        service
        for service in (services if isinstance(services, list) else [])
        if isinstance(service, str) and service and service.casefold() not in known
    ]
    return f"{text} on {join_names(where)}" if where else text


def best_list_audience(movie: Dict[str, Any]) -> str:
    """The number of the list a streaming film's own rank is from, or ""."""
    return next(
        (
            audience_text(row.get("audience"))
            for row in _movie_rows(movie)
            if _row_code(row) == movie.get("region")
        ),
        "",
    )


def _banner_message(entry: Dict[str, Any], name: str) -> str:
    """What the page says about a region whose status is not ok.

    One short sentence per status. The stored error text is never shown: it
    is in the log, and in the stored file for whoever needs it.
    """
    status = _status_of(entry)
    if status == "no_data":
        return f"{name}: Box Office Mojo has no chart for this weekend."
    if status == "stale":
        if entry.get("movies") == 0:
            # Carried over from an earlier answer without data.
            return (
                f"{name}: the last update could not fetch this chart, and Box "
                "Office Mojo had no chart for this weekend before."
            )
        fetched = _parse_datetime(entry.get("carried_from"))
        when = (
            f"the chart fetched on {fetched.strftime('%b')} {fetched.day}, "
            f"{fetched.year}"
            if fetched
            else "the chart fetched earlier"
        )
        return (
            f"{name}: the last update could not fetch this chart, so {when} is shown."
        )
    if status == "error":
        return (
            f"{name}: the chart could not be fetched; its movies are "
            f"missing from this week.{_unlisted_code_note(entry['region'])}"
        )
    return f"{name}: {status}."


def _unlisted_code_note(code: str) -> str:
    """A hint for a configured code that is not in Boxarr's region list.

    E.g. " UK is not in Boxarr's list of Box Office Mojo regions (did you
    mean GB?)." - the hint the stored error carries, which the banner does
    not show. Empty for a listed code. It does not say why the chart failed:
    that can be anything, a timeout too.
    """
    if code == "" or code in _REGION_NAMES:
        return ""
    hint = area_code_hint(code)
    suggestion = f" (did you mean {hint}?)" if hint else ""
    return f" {code} is not in Boxarr's list of Box Office Mojo regions{suggestion}."


def _row_code(row: Dict[str, Any]) -> str:
    """The chart a row is from; "" is US & Canada."""
    return row.get("code") or ""


def _movie_rows(movie: Dict[str, Any]) -> List[Dict[str, Any]]:
    """A stored film's per-region rows (its own fields when it has none)."""
    rows = movie.get("regions")
    if isinstance(rows, list):
        usable = [
            row
            for row in rows
            if isinstance(row, dict) and isinstance(row.get("code") or "", str)
        ]
        if usable:
            return usable
    region = movie.get("region")
    return [
        {
            "code": region if isinstance(region, str) else "",
            "rank": movie.get("rank"),
            "weekend_gross": movie.get("weekend_gross"),
            "total_gross": movie.get("total_gross"),
        }
    ]


def _also(
    rows: List[Dict[str, Any]], shown: str, names: Dict[str, str], one_region: bool
) -> List[Dict[str, Any]]:
    """The film's other appearances, for its "Also: #5 RO · #4 GB" line.

    A rank that is not a whole number - a hand-edited file - is shown as
    none, like a missing one. A streaming list's number goes with its rank:
    "#1 US streaming, 1.15B minutes".
    """
    named = [names.get(_row_code(row), "") for row in rows]
    also = []
    for row in rows:
        code = _row_code(row)
        if code == shown:
            continue
        item: Dict[str, Any] = {"rank": stored_rank(row.get("rank"))}
        if is_streaming(code):
            name = names.get(code) or _list_name(code)
            item.update(tag=name, name=name)
            item["number"] = audience_text(row.get("audience"), named)
        else:
            name = region_name(code)
            # A page of one region has no short tags to learn "DOM" from.
            item.update(tag=name if one_region else region_tag(code), name=name)
        also.append(item)
    return also


def _tab_row(
    rows: List[Dict[str, Any]], selected: str, order: Dict[str, int]
) -> Optional[Dict[str, Any]]:
    """The row a tab shows a film by, or None when the film is not on it.

    On the Streaming tab that is the row of the film's first list.
    """
    if selected != STREAMING_PARAM:
        return next((row for row in rows if _row_code(row) == selected), None)
    on_lists = [row for row in rows if is_streaming(_row_code(row))]
    return lead_row(on_lists, order) if on_lists else None


def region_movies(
    movies: List[Any],
    selected: Optional[str],
    names: Optional[Dict[str, str]] = None,
    one_region: bool = False,
) -> List[Dict[str, Any]]:
    """The cards of a multi-region week: the combined list or one tab's.

    Each card is a copy of the stored film with ``region_tag`` (the chart
    whose rank it shows), ``number`` (that streaming list's own number) and
    ``also`` (its other appearances) added.

    Args:
        movies: The stored films, in combined chart order
        selected: A region code to show that region's chart, STREAMING_PARAM
            for the streaming lists, or None for the combined list
        names: The week's streaming lists (see list_names)
        one_region: Whether the week has lists and only one box office region.
            Its cinema cards then have no tag

    Returns:
        For the combined list, every film in stored order. For one tab, only
        the films with a row for it, ranked and grossed from that row and in
        chart order: one region's by rank, the streaming lists one after
        another.
    """
    names = names or {}
    order = region_order(list(names))
    placed: List[Tuple[Tuple[int, int, int], Dict[str, Any]]] = []
    for movie in movies:
        if not isinstance(movie, dict):
            continue
        rows = _movie_rows(movie)
        card = dict(movie)
        if selected is None:
            lead = movie.get("region")
            shown = lead if isinstance(lead, str) else _row_code(rows[0])
            row = next((r for r in rows if _row_code(r) == shown), {})
        else:
            tab_row = _tab_row(rows, selected, order)
            if tab_row is None:
                continue
            row, shown = tab_row, _row_code(tab_row)
        if is_streaming(shown):
            # Rank and number are both this list's own; it has no gross.
            card["rank"] = stored_rank(row.get("rank", movie.get("rank")))
            card["weekend_gross"] = card["total_gross"] = None
            card["region_tag"] = names.get(shown) or _list_name(shown)
            card["number"] = audience_text(row.get("audience"))
        else:
            if selected is not None:
                card["rank"] = _row_value(row, movie, "rank", stored_rank)
                card["weekend_gross"] = _row_value(
                    row, movie, "weekend_gross", stored_gross
                )
                card["total_gross"] = _row_value(
                    row, movie, "total_gross", stored_gross
                )
            card["region_tag"] = None if one_region else region_tag(shown)
            card["number"] = ""
        card["also"] = _also(rows, shown, names, one_region)
        placed.append((chart_order(card.get("rank"), shown, order), card))

    if selected is not None:
        # Stable: films sharing a rank keep their combined order.
        placed.sort(key=lambda item: item[0])
    return [card for _, card in placed]


def lists_read_again(year: int, week: int) -> Set[str]:
    """The codes of the streaming lists Regenerate reads for a week.

    Most services only have their newest list, which is for the last finished
    week: the ISO week before this one.
    """
    if not settings.boxarr_features_streaming_hits or not settings.radarr_api_key:
        return set()
    today = datetime.now(scheduler_timezone()).date()
    latest = (year, week) == (today - timedelta(days=7)).isocalendar()[:2]
    return {source.code for source in SOURCES if latest or source.has_history}


def build_region_view(
    metadata: Dict[str, Any],
    requested: Optional[str],
    read_again: Collection[str] = (),
) -> Optional[Dict[str, Any]]:
    """Describe a week's regions for the weekly page.

    Args:
        metadata: The stored week
        requested: The raw ?region= value, or None
        read_again: See lists_read_again

    Returns:
        None when the page shows no region elements (see has_region_view).
        Otherwise a dict with ``regions`` (one entry per region for the
        header line and the tabs), ``lists`` (one per streaming list, for the
        header line), ``list_names`` (see the function), ``one_region``
        (whether there are lists and only one region), ``banners`` (one per
        region whose status is not ok, and at most one for the lists),
        ``selected`` (the shown region's code, STREAMING_PARAM, or None for
        the combined list), ``selected_param``/``selected_name`` for it, and
        ``list_note`` (each list's dates, for the Streaming tab).
    """
    if not has_region_view(metadata):
        return None

    names = list_names(metadata)
    codes = [code for code in _file_regions(metadata) if code not in names]
    by_code = _entries_by_region(metadata)
    lists = {code: by_code.get(code, {}) for code in names}
    if names and (requested or "").strip().lower() == STREAMING_PARAM:
        selected: Optional[str] = STREAMING_PARAM
        selected_name: Optional[str] = "Streaming"
    else:
        selected = selected_region(requested, codes)
        selected_name = None if selected is None else region_name(selected)

    regions = []
    for code in codes:
        entry = by_code.get(code)
        regions.append(
            {
                "code": code,
                "param": region_param(code),
                "name": region_name(code),
                "tag": region_tag(code),
                "status": _status_of(entry),
                "weekend": weekend_text(entry),
                "active": code == selected,
            }
        )

    banners = [
        {
            "code": entry["region"],
            "status": _status_of(entry),
            "message": _banner_message(entry, region_name(entry["region"])),
        }
        for entry in _file_statuses(metadata)
        if _status_of(entry) != STATUS_OK and not is_streaming(entry["region"])
    ]
    list_banner = _streaming_banner(lists, names, read_again)
    if list_banner:
        banners.append(list_banner)

    return {
        "regions": regions,
        "lists": [
            {
                "name": names[code],
                # Only a problem is marked: a service may skip a week.
                "status": _status_of(entry) if _list_failed(entry) else STATUS_OK,
                "weekend": list_dates(entry),
            }
            for code, entry in lists.items()
        ],
        "list_names": names,
        "one_region": bool(names) and len(codes) < 2,
        "banners": banners,
        "selected": selected,
        "selected_param": None if selected is None else region_param(selected),
        "selected_name": selected_name,
        "list_note": " · ".join(
            _list_note(entry, names[code]) for code, entry in lists.items()
        ),
    }
