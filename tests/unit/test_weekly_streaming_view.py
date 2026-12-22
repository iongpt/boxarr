"""Unit tests for the streaming lists in the weekly page's view.

The page has one Streaming tab, one note with every list's dates, and at most
one banner. A list's number is shown next to that list only.
"""

import itertools
from datetime import datetime

import pytest

import src.utils.config as cfg_utils
from src.api.routes import weekly_regions
from src.api.routes.web import streaming_lists_text
from src.api.routes.weekly_regions import (
    audience_text,
    build_region_view,
    join_names,
    lead_region_tag,
    list_dates,
    lists_read_again,
    region_movies,
)
from src.core.boxoffice import BoxOfficeService
from src.core.region_charts import FAILED_AT_RADARR
from src.core.streaming import SOURCES
from src.core.streaming.base import Source

NAMES = {
    "XN": "Netflix",
    "XP": "Prime Video",
    "XA": "Apple TV",
    "XU": "US streaming",
}


def entry(code, status="ok", start="2026-12-07", end="2026-12-13", **extra):
    """A list's stored status entry: read, with two new films on it."""
    return {
        "region": code,
        "status": status,
        "bom_week": None,
        "weekend_start": start,
        "weekend_end": end,
        "movies": 2,
        "name": NAMES[code],
        "listed": 5,
        **extra,
    }


NO_DATES = {"start": None, "end": None}
EMPTY = {"movies": 0, "listed": 0}


def ok(code):
    return entry(code)


def nothing_new(code):
    return entry(code, movies=0)


def partly_looked_up(code):
    return entry(code, unchecked=1)


def no_list(code):
    return entry(code, "no_data", **EMPTY)


def unread(code):
    return entry(code, "error", error="HTTP 503", **NO_DATES, **EMPTY)


def unread_kept(code):
    return entry(code, "stale", error="HTTP 503")


def unread_after_no_list(code):
    return entry(code, "stale", error="HTTP 503", **EMPTY)


def at_radarr(code):
    return entry(code, "error", error="timeout", movies=0, failed_at=FAILED_AT_RADARR)


def at_radarr_kept(code):
    return entry(code, "stale", error="timeout", failed_at=FAILED_AT_RADARR)


STATES = (
    partly_looked_up,
    ok,
    nothing_new,
    no_list,
    unread,
    unread_kept,
    unread_after_no_list,
    at_radarr,
    at_radarr_kept,
)


def week(*entries, regions=("",)):
    cinema = [{"region": code, "status": "ok"} for code in regions]
    return {
        "regions": [*regions, *(e["region"] for e in entries)],
        "region_status": [*cinema, *entries],
    }


def view(*entries, requested=None, regions=("",), read_again=tuple(NAMES)):
    return build_region_view(week(*entries, regions=regions), requested, read_again)


def banner(*entries, read_again=tuple(NAMES)):
    """The one banner's text, or None."""
    banners = view(*entries, read_again=read_again)["banners"]
    assert len(banners) <= 1
    return banners[0]["message"] if banners else None


class FixedNow:
    """datetime, but always at one moment."""

    def __init__(self, moment):
        self.moment = moment

    def now(self, tz=None):
        return self.moment


class TestBanner:
    def test_lists_that_could_not_be_read(self):
        assert banner(ok("XN"), unread("XA"), unread("XU")) == (
            "Could not read the Apple TV and US streaming lists, so their films "
            "may be missing. If this lasts, look for a Boxarr update."
        )
        assert banner(unread("XN")) == (
            "Could not read the Netflix list, so its films may be missing. If "
            "this lasts, look for a Boxarr update."
        )

    def test_radarr_could_not_look_the_films_up(self):
        assert banner(at_radarr("XN"), at_radarr("XP")) == (
            "Radarr could not look up the streaming films, so they may be missing. "
            "Press Regenerate to try again."
        )

    def test_the_lists_that_came_through_are_not_blamed(self):
        assert banner(ok("XN"), at_radarr("XP"), at_radarr("XA")) == (
            "Radarr could not look up the films from Prime Video and Apple TV, so "
            "they may be missing. Press Regenerate to try again."
        )
        assert banner(ok("XN"), at_radarr_kept("XP")) == (
            "Radarr could not look up the films from Prime Video, so they are from "
            "an earlier update. Press Regenerate to try again."
        )

    def test_nothing_is_advised_that_cannot_help(self):
        """An older week: only Netflix can be read again for it."""
        lists = (unread("XP"), at_radarr("XA"), partly_looked_up("XU"))
        assert banner(ok("XN"), *lists, read_again=["XN"]) == (
            "Could not read the Prime Video list, so its films may be missing. "
            "Radarr could not look up the films from Apple TV, so they may be "
            "missing."
        )
        assert banner(partly_looked_up("XU"), read_again=["XN"]) == (
            "Radarr could not look up some of the streaming films, so they are "
            "missing."
        )
        assert banner(at_radarr("XN"), *lists, read_again=["XN"]).endswith(
            "Press Regenerate to try again."
        )
        assert banner(unread("XN"), *lists, read_again=["XN"]) == (
            "Could not read the Netflix and Prime Video lists, so their films may "
            "be missing. If this lasts, look for a Boxarr update. Radarr could not "
            "look up the films from Apple TV, so they may be missing."
        )

    def test_the_lists_regenerate_reads(self, monkeypatch):
        def read_again(week, year=2026):
            return lists_read_again(year, week)

        settings = cfg_utils.get_settings()
        monkeypatch.setattr(settings, "radarr_api_key", "test-key")
        monkeypatch.setattr(settings, "boxarr_features_streaming_hits", True)
        every = {source.code for source in SOURCES}
        for day in range(14, 28):
            now = datetime(2026, 12, day, 12)
            monkeypatch.setattr(weekly_regions, "datetime", FixedNow(now))
            _, _, year, latest = BoxOfficeService.get_weekend_dates(None, now)
            assert read_again(latest) == every, day
            assert read_again(latest - 1) == read_again(latest + 1) == {"XN"}
        monkeypatch.setattr(settings, "radarr_api_key", "")
        assert read_again(latest) == set()
        monkeypatch.setattr(settings, "radarr_api_key", "test-key")
        monkeypatch.setattr(settings, "boxarr_features_streaming_hits", False)
        assert read_again(latest) == set()

    def test_films_kept_from_an_earlier_run_are_not_called_missing(self):
        assert banner(unread_kept("XN"), ok("XP")) == (
            "Could not read the Netflix list, so its films are from an earlier "
            "update. If this lasts, look for a Boxarr update."
        )
        assert banner(at_radarr_kept("XN"), at_radarr("XP")) == (
            "Radarr could not look up the streaming films, so those from Netflix "
            "are from an earlier update. Press Regenerate to try again."
        )

    def test_some_kept_and_some_missing(self):
        assert banner(unread_kept("XN"), unread("XP"), unread("XA")) == (
            "Could not read the Prime Video, Apple TV and Netflix lists: films "
            "from Prime Video and Apple TV may be missing, and those from "
            "Netflix are from an earlier update. If this lasts, look for a "
            "Boxarr update."
        )

    def test_a_failure_after_a_week_without_a_list_kept_nothing(self):
        assert "may be missing" in banner(unread_after_no_list("XP"))

    def test_both_kinds_are_one_banner(self):
        text = banner(unread("XA"), at_radarr("XN"))
        assert text == (
            "Could not read the Apple TV list, so its films may be missing. If "
            "this lasts, look for a Boxarr update. Radarr could not look up the "
            "films from Netflix, so they may be missing. Press Regenerate to try "
            "again."
        )

    @pytest.mark.parametrize("state", [ok, nothing_new, no_list])
    def test_nothing_new_and_no_new_list_are_no_banner(self, state):
        assert banner(state("XN"), state("XP")) is None

    def test_every_combination_has_one_tab_and_at_most_one_banner(self):
        problems = {unread, unread_kept, unread_after_no_list}
        radarr = {at_radarr, at_radarr_kept}
        partly = {partly_looked_up}
        for states in itertools.product(STATES, repeat=len(NAMES)):
            entries = [state(code) for state, code in zip(states, NAMES)]
            shown = view(*entries)
            text = " ".join(b["message"] for b in shown["banners"])
            assert len(shown["banners"]) == bool(
                set(states) & (problems | radarr | partly)
            )
            assert ("Could not read" in text) == bool(set(states) & problems)
            assert ("Regenerate" in text) == bool(set(states) & (radarr | partly))
            assert text.count("Radarr could not") == bool(
                set(states) & (radarr | partly)
            )
            marked = [item["name"] for item in shown["lists"] if item["status"] != "ok"]
            for state, name in zip(states, NAMES.values()):
                assert (name in marked) == (state in problems | radarr)
                named = problems | radarr
                if set(states) <= radarr:  # "the streaming films"
                    named = {at_radarr_kept} if len(set(states)) > 1 else set()
                assert (name in text) == (state in named)

    def test_films_radarr_could_not_look_up_are_missing(self):
        assert banner(partly_looked_up("XN")) == (
            "Radarr could not look up some of the streaming films, so they are "
            "missing. Press Regenerate to try again."
        )
        assert view(partly_looked_up("XN"))["banners"][0]["status"] == "stale"

    def test_a_region_keeps_its_own_banner(self):
        data = week(unread("XN"), regions=("", "DE"))
        data["region_status"][1]["status"] = "error"
        messages = [b["message"] for b in build_region_view(data, None)["banners"]]
        assert len(messages) == 2
        assert messages[0].startswith("Germany: the chart could not be fetched")
        assert messages[1].startswith("Could not read the Netflix list")

    def test_the_stored_error_is_not_shown(self):
        assert "HTTP 503" not in str(view(unread("XN"), unread_kept("XP")))


class TestNote:
    def note(self, *entries):
        return view(*entries, requested="streaming")["list_note"]

    def test_every_lists_dates(self):
        assert self.note(
            ok("XN"),
            ok("XP"),
            entry("XA", start=None, end="2026-12-16", movies=0),
            entry("XU", start="2026-11-30", end="2026-12-06"),
        ) == (
            "Netflix: Dec 7 - Dec 13 · Prime Video: Dec 7 - Dec 13 · "
            "Apple TV: Dec 16, nothing new · US streaming: Nov 30 - Dec 6"
        )

    def test_a_list_of_nothing_but_films_left_out(self):
        """Every place can be another list's film, or under the views needed."""
        assert self.note(entry("XU", movies=0, listed=0)) == (
            "US streaming: Dec 7 - Dec 13, nothing new"
        )

    def test_a_list_that_is_not_shown_has_no_dates(self):
        """An old list was found, or one Radarr could not name the films of."""
        assert self.note(no_list("XP"), at_radarr("XA"), unread("XU")) == (
            "Prime Video: no new list · Apple TV: not available · "
            "US streaming: not available"
        )

    def test_a_kept_list_has_its_dates(self):
        assert self.note(unread_kept("XN")) == "Netflix: Dec 7 - Dec 13"

    @pytest.mark.parametrize(
        "start, end, expected",
        [
            ("2026-12-28", "2027-01-03", "Dec 28 - Jan 3"),
            (None, "2026-12-16", "Dec 16"),
            ("2026-12-07", None, ""),
            ("garbage", 5, ""),
        ],
    )
    def test_dates(self, start, end, expected):
        assert list_dates({"weekend_start": start, "weekend_end": end}) == expected


class TestTab:
    def test_it_is_selected_by_its_own_word(self):
        for value in ("streaming", " Streaming ", "STREAMING"):
            assert view(ok("XN"), requested=value)["selected"] == "streaming"
        assert view(ok("XN"), requested="domestic")["selected"] == ""

    def test_a_list_has_no_tab_of_its_own(self):
        shown = view(ok("XN"), requested="XN")
        assert shown["selected"] is None
        assert [region["name"] for region in shown["regions"]] == ["US & Canada"]

    def test_a_week_without_lists_has_none(self):
        shown = view(requested="streaming", regions=("", "DE"))
        assert (shown["selected"], shown["lists"]) == (None, [])
        assert shown["one_region"] is False


class TestAudienceText:
    @pytest.mark.parametrize(
        "count, expected",
        [
            (23_500_000, "23.5M views"),
            (11_500_000, "11.5M views"),
            (10_000_000, "10M views"),
            (161_000_000, "161M views"),
            (161_400_000, "161M views"),
            (1_150_000_000, "1.15B views"),
            (999_999_999, "1B views"),
            (950_000, "950,000 views"),
        ],
    )
    def test_three_digits(self, count, expected):
        assert audience_text({"count": count, "unit": "views"}) == expected

    @pytest.mark.parametrize(
        "services, expected",
        [
            (["Apple TV"], "161M minutes on Apple TV"),
            (["Hulu", "Disney+"], "161M minutes on Hulu and Disney+"),
            ([], "161M minutes"),
            ("Hulu", "161M minutes"),
            ([None, 5, "", "Hulu"], "161M minutes on Hulu"),
        ],
    )
    def test_where_it_was_watched(self, services, expected):
        audience = {"count": 161_000_000, "unit": "minutes", "services": services}
        assert audience_text(audience) == expected

    @pytest.mark.parametrize(
        "audience",
        [
            None,
            "23.5M views",
            ["23.5M"],
            {},
            {"count": 5},
            {"count": 5, "unit": None},
            {"count": 5, "unit": ""},
            {"count": 5, "unit": ["views"]},
            {"count": "5", "unit": "views"},
            {"count": True, "unit": "views"},
            {"count": 0, "unit": "views"},
            {"count": -5, "unit": "views"},
            {"count": float("nan"), "unit": "views"},
            {"count": float("inf"), "unit": "views"},
            {"count": 10**12, "unit": "views"},
            {"count": 10**400, "unit": "views"},
        ],
    )
    def test_what_is_no_such_number_is_not_shown(self, audience):
        assert audience_text(audience) == ""


def row(code, rank, gross=None, audience=None):
    found = {"code": code, "rank": rank, "weekend_gross": gross, "total_gross": gross}
    if audience:
        found["audience"] = audience
    return found


def film(title, *rows):
    """A stored film; its lead is its first row."""
    lead = rows[0]
    return {
        "title": title,
        "rank": lead["rank"],
        "region": lead["code"],
        "weekend_gross": lead["weekend_gross"],
        "total_gross": lead["total_gross"],
        "regions": list(rows),
    }


def minutes(count, *services):
    return {"count": count, "unit": "minutes", "services": list(services)}


VIEWS = {"count": 23_500_000, "unit": "views"}
MOVIES = [
    film("In cinemas", row("", 1, 14e6)),
    film(
        "On both",
        row("", 5, 9e5),
        row("XP", 5),
        row("XU", 4, audience=minutes(161_000_000, "Prime Video", "Hulu")),
    ),
    film("On one list", row("XN", 1, audience=VIEWS)),
    film(
        "On two lists",
        row("XP", 1),
        row("XU", 1, audience=minutes(1_150_000_000, "PRIME VIDEO")),
    ),
    film("Order only", row("XP", 2)),
    film("On the last list", row("XU", 9, audience=minutes(120_000_000, "Hulu"))),
]


def cards(selected, movies=MOVIES, one_region=True):
    """Each card as (badge, title, number, also)."""
    shown = []
    for card in region_movies(movies, selected, NAMES, one_region):
        also = [
            " ".join(filter(None, (f"#{a['rank']}", a["tag"], a.get("number"))))
            for a in card["also"]
        ]
        tag = f" {card['region_tag']}" if card["region_tag"] else ""
        shown.append((f"#{card['rank']}{tag}", card["title"], card["number"], also))
    return shown


class TestCards:
    def test_all(self):
        assert cards(None) == [
            ("#1", "In cinemas", "", []),
            (
                "#5",
                "On both",
                "",
                ["#5 Prime Video", "#4 US streaming 161M minutes on Hulu"],
            ),
            ("#1 Netflix", "On one list", "23.5M views", []),
            (
                "#1 Prime Video",
                "On two lists",
                "",
                ["#1 US streaming 1.15B minutes"],
            ),
            ("#2 Prime Video", "Order only", "", []),
            ("#9 US streaming", "On the last list", "120M minutes on Hulu", []),
        ]

    def test_streaming_goes_list_by_list(self):
        both = [
            "#5 US & Canada",
            "#4 US streaming 161M minutes on Hulu",
        ]
        assert cards("streaming") == [
            ("#1 Netflix", "On one list", "23.5M views", []),
            ("#1 Prime Video", "On two lists", "", ["#1 US streaming 1.15B minutes"]),
            ("#2 Prime Video", "Order only", "", []),
            ("#5 Prime Video", "On both", "", both),
            ("#9 US streaming", "On the last list", "120M minutes on Hulu", []),
        ]

    def test_a_region_tab_has_no_film_of_a_list(self):
        assert [card[1] for card in cards("")] == ["In cinemas", "On both"]

    def test_several_regions_keep_their_tags(self):
        movie = film("Both", row("DE", 1, 5e6), row("", 2, 9e6), row("XN", 3))
        assert cards(None, [movie], one_region=False) == [
            ("#1 DE", "Both", "", ["#2 DOM", "#3 Netflix"])
        ]

    @pytest.mark.parametrize("selected", [None, "streaming"])
    def test_no_dollars_on_a_streaming_card(self, selected):
        """Not even from a damaged file, or from the film's cinema row."""
        damaged = film("Damaged", row("XN", 1, 5e6))
        for card in region_movies([damaged, *MOVIES], selected, NAMES, True):
            if card["region_tag"]:
                assert card["weekend_gross"] is None
                assert card["total_gross"] is None

    @pytest.mark.parametrize("rank", ["1", None, 2.5, True])
    def test_a_broken_place_is_not_replaced_by_another_charts(self, rank):
        movie = film("Broken", row("", 7, 1e6), row("XN", rank, audience=VIEWS))
        ((badge, _, number, _),) = cards("streaming", [movie])
        assert (badge, number) == ("#None Netflix", "23.5M views")

    def test_stored_films_are_not_changed(self):
        before = repr(MOVIES)
        cards("streaming")
        assert repr(MOVIES) == before


class TestNames:
    def test_the_file_names_its_lists(self):
        """Not Boxarr: a list it no longer reads keeps its name."""
        data = week(entry("XN", name="Netflix Top 10"))
        assert lead_region_tag(data, {"region": "XN"}) == "Netflix Top 10"

    @pytest.mark.parametrize("name", [None, "", 5, ["x"]])
    def test_without_a_name_it_goes_by_boxarrs_or_its_code(self, name, monkeypatch):
        monkeypatch.setattr(weekly_regions, "_SOURCE_NAMES", {"XN": "Netflix"})
        data = week(entry("XN", name=name), entry("XP", name=name))
        names = build_region_view(data, None)["list_names"]
        assert names == {"XN": "Netflix", "XP": "XP"}

    def test_a_week_without_status_entries(self):
        shown = build_region_view({"regions": ["", "XN"]}, "streaming")
        assert (shown["list_note"], shown["banners"]) == ("Netflix", [])

    def test_a_list_is_no_second_region(self):
        """The tag of an Overview or widget film is for several regions."""
        assert lead_region_tag(week(ok("XN")), {"region": ""}) is None
        several = week(ok("XN"), regions=("", "DE"))
        assert lead_region_tag(several, {"region": ""}) == "DOM"

    def test_join_names(self):
        assert join_names([]) == ""
        assert join_names(["a"]) == "a"
        assert join_names(["a", "b"]) == "a and b"
        assert join_names(["a", "b", "c"]) == "a, b and c"


class TestSetupText:
    def source(self, name, **extra):
        return Source(code="XX", name=name, read=lambda *_: None, **extra)

    def test_the_registered_lists_are_named(self):
        assert streaming_lists_text(SOURCES) == (
            "the Top 10 lists of Netflix, Prime Video and Apple TV, and "
            "from Nielsen's US list for the other services"
        )

    def test_a_list_of_another_kind_describes_itself(self):
        services = [self.source(name) for name in ("Netflix", "Prime Video")]
        other = self.source("US streaming", description="Nielsen's US list")
        assert streaming_lists_text([*services, other]) == (
            "the Top 10 lists of Netflix and Prime Video, and from " "Nielsen's US list"
        )
        assert streaming_lists_text(services[:1]) == ("the Top 10 lists of Netflix")
        assert streaming_lists_text([other]) == "Nielsen's US list"
