"""Tests for reading the streaming services' lists and naming their films.

The Netflix rows are cut from its own file and the lookups are a real Radarr's
answers (7.1.2, December 2026), so the film rule is tested on what it meets:
old films that share a title with new ones, specials, and films without an
IMDb id or a digital release date.
"""

import gzip
import json
import threading
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest

from src.core.exceptions import RadarrConnectionError
from src.core.region_charts import (
    FAILED_AT_RADARR,
    STATUS_ERROR,
    STATUS_NO_DATA,
    STATUS_OK,
)
from src.core.streaming import SOURCES, StreamingLists, download, netflix
from src.core.streaming.base import (
    NEW_FOR_DAYS,
    Chart,
    Entry,
    LayoutChanged,
    Source,
    fold,
    identify,
)
from src.version import __version__

FIXTURES = Path(__file__).parent.parent / "fixtures" / "streaming"
NETFLIX = (FIXTURES / "netflix_weeks.tsv").read_text(encoding="utf-8")
LOOKUP = json.loads((FIXTURES / "radarr_lookup.json").read_text(encoding="utf-8"))
TODAY = date(2026, 12, 16)
ABC = "ABCDEFGHIJKLMNOPQRST"


class FakeRadarr:
    """Answers title searches from a dict; an exception in it is raised."""

    def __init__(self, answers=LOOKUP):
        self.answers = answers
        self.searches = []

    def search_movie(self, term):
        self.searches.append(term)
        answer = self.answers.get(term, [])
        if isinstance(answer, Exception):
            raise answer
        return answer


def film(title="Night Train", imdb="tt1", digital="2026-12-01", **extra):
    return {
        "title": title,
        "originalTitle": title,
        "year": 2026,
        "imdbId": imdb,
        "runtime": 100,
        "digitalRelease": f"{digital}T00:00:00Z",
        **extra,
    }


def source(code="XT", chart=None, **extra):
    """A source whose list is fixed; an exception as the list is raised."""

    def read(get, sunday, today):
        if isinstance(chart, Exception):
            raise chart
        return chart(sunday, today) if callable(chart) else chart

    return Source(code=code, name=f"Service {code}", read=read, **extra)


def weekly(*titles, end=date(2026, 12, 13)):
    return Chart(
        end=end,
        start=end - timedelta(days=6),
        entries=[Entry(rank=i, titles=(t,)) for i, t in enumerate(titles, 1)],
    )


def netflix_lists(radarr, text=NETFLIX):
    return StreamingLists(radarr, TODAY, sources=[netflix.SOURCE], get=lambda url: text)


class TestFilmRule:
    @pytest.mark.parametrize(
        "week, old, new",
        [
            (50, "Dr. Seuss' The Grinch", ["Bad Day", "In a Holidaze"]),
            (41, "Ice Age", ["Animals", "Doing Life"]),
            # Radarr's Collision Course is 16 minutes longer than Netflix's.
            (45, None, ["Collision Course", "My Best Friend"]),
        ],
    )
    def test_old_films_on_the_list_are_left_out(self, week, old, new):
        radarr = FakeRadarr()
        fetch = netflix_lists(radarr).read(2026, week, latest=False)[0]
        assert fetch.status == STATUS_OK
        assert old is None or old in radarr.searches
        assert [m.title for m in fetch.movies] == new
        for movie in fetch.movies:
            (match,) = [
                f for f in LOOKUP[movie.title] if f.get("imdbId") == movie.imdb_id
            ]
            assert match["title"] == movie.title and match["year"] == 2026

    def test_a_promo_is_left_out(self):
        fetch = netflix_lists(FakeRadarr()).read(2026, 35, latest=False)[0]
        assert [m.title for m in fetch.movies] == [
            "The Whisper Man",
            "Facing El Chapo",
            "The Secret Woman",
        ]
        assert [m.rank for m in fetch.movies] == [2, 3, 4]

    def test_a_film_two_months_after_its_digital_release_is_still_new(self):
        fetch = netflix_lists(FakeRadarr()).read(2026, 21, latest=False)[0]
        assert fetch.movies[-1].title == "Goat"
        assert fetch.movies[-1].imdb_id == "tt27613895"

    @pytest.mark.parametrize(
        "title",
        ["The Creator", "Beast", "Cleaner", "Champions", "War of the Worlds", "Fury"],
    )
    def test_an_old_film_is_never_taken_for_a_new_one(self, title):
        entry = Entry(rank=1, titles=(title,))
        found, why = identify(entry, date(2026, 12, 13), LOOKUP[title])
        assert found is None
        assert why == "not a new film"

    def test_the_whole_title_has_to_match(self):
        """Radarr also finds Heart of the Beast and The Beast, both new."""
        entry = Entry(rank=5, titles=("The Beast",))
        found, _ = identify(entry, date(2026, 12, 13), LOOKUP["Beast"])
        assert found["imdbId"] == "tt29256561"

    @pytest.mark.parametrize("days, new", [(0, True), (90, True), (91, False)])
    def test_the_window_ends_with_the_list(self, days, new):
        end = date(2026, 12, 13)
        results = [film(digital=(end - timedelta(days=days)).isoformat())]
        found, _ = identify(Entry(1, ("Night Train",)), end, results)
        assert NEW_FOR_DAYS == 90
        assert (found is not None) is new

    def test_a_film_not_out_yet_is_left_out(self):
        results = [film(digital="2026-12-14")]
        assert identify(Entry(1, ("Night Train",)), date(2026, 12, 13), results) == (
            None,
            "not a new film",
        )

    @pytest.mark.parametrize(
        "changes",
        [
            {"imdbId": None},
            {"imdbId": ""},
            {"digitalRelease": None},
            {"digitalRelease": "soon"},
            {"runtime": 39},
        ],
    )
    def test_a_film_missing_what_the_rule_needs_is_left_out(self, changes):
        results = [{**film(), **changes}]
        found, why = identify(Entry(1, ("Night Train",)), date(2026, 12, 13), results)
        assert (found, why) == (None, "not a new film")

    @pytest.mark.parametrize(
        "key, found",
        [("imdbId", 0), ("digitalRelease", 0), ("year", 0), ("runtime", 1)],
    )
    def test_radarr_leaves_out_what_it_does_not_know(self, key, found):
        result = film()
        del result[key]
        picked, _ = identify(Entry(1, ("Night Train",)), date(2026, 12, 13), [result])
        assert (picked is result) is bool(found)

    def test_an_old_film_with_a_new_digital_date_is_still_old(self):
        """Nielsen listed the 1998 film for the week to 13 September 2026."""
        old = [f for f in LOOKUP["Practical Magic"] if f.get("year") == 1998]
        assert [f["digitalRelease"][:10] for f in old] == ["2026-08-01"]
        found, why = identify(
            Entry(8, ("Practical Magic",)), date(2026, 9, 13), LOOKUP["Practical Magic"]
        )
        assert (found, why) == (None, "not a new film")

    def test_a_film_dated_before_its_own_year_is_not_new(self):
        """Radarr dates a film of March 2027 to December 2025, by mistake."""
        future = LOOKUP["Hocus Pocus"][3]
        assert (future["year"], future["digitalRelease"][:4]) == (2027, "2025")
        found, why = identify(
            Entry(5, ("Hocus Pocus",)), date(2026, 1, 4), LOOKUP["Hocus Pocus"]
        )
        assert (found, why) == (None, "not a new film")

    @pytest.mark.parametrize(
        "year, new", [(2027, False), (2026, True), (2025, True), (2024, False)]
    )
    def test_the_films_year_and_its_digital_date(self, year, new):
        results = [film(year=year)]
        found, _ = identify(Entry(1, ("Night Train",)), date(2026, 12, 13), results)
        assert (found is not None) is new

    @pytest.mark.parametrize(
        "listed, known, taken",
        [(107, 163, False), (107, 128, False), (106, 122, True), (107, 0, True)],
    )
    def test_a_film_of_another_length_is_another_film(self, listed, known, taken):
        """The right film can be the one Radarr has no date for yet."""
        entry = Entry(1, ("Night Train",), runtime=listed)
        found, _ = identify(entry, date(2026, 12, 13), [film(runtime=known)])
        assert (found is not None) is taken

    @pytest.mark.parametrize("title", ["Avgrunden", "The Abyss"])
    def test_either_of_radarrs_titles_may_match(self, title):
        results = [film(title="The Abyss", originalTitle="Avgrunden")]
        assert identify(Entry(1, (title,)), date(2026, 12, 13), results)[0]

    @pytest.mark.parametrize("runtime", [0, None, 40])
    def test_an_unknown_length_does_not_count_against_a_film(self, runtime):
        results = [film(runtime=runtime)]
        found, _ = identify(Entry(1, ("Night Train",)), date(2026, 12, 13), results)
        assert found is results[0]

    def test_a_printed_year_has_to_match(self):
        results = [film()]
        end = date(2026, 12, 13)
        assert identify(Entry(1, ("Night Train",), year=2026), end, results)[0]
        assert not identify(Entry(1, ("Night Train",), year=2025), end, results)[0]

    def test_two_new_films_of_one_title(self):
        first, second = film(imdb="tt1", runtime=95), film(imdb="tt2", runtime=120)
        end = date(2026, 12, 13)

        def pick(runtime):
            entry = Entry(1, ("Night Train",), runtime=runtime)
            return identify(entry, end, [first, second])[0]

        assert pick(None) is None
        assert pick(118) is second
        assert pick(107) is None

    @pytest.mark.parametrize(
        "lengths, taken",
        [
            ((100, 118), "tt1"),
            ((95, 107), None),  # neither is close enough
            ((96, 107), "tt1"),
            ((106, 118), "tt1"),
            ((100, 103), None),  # both are
            ((118, None), None),
            ((118, 0), None),
        ],
    )
    def test_the_closer_length_decides_between_two_films(self, lengths, taken):
        """Each of these films alone could be the listed one of 101 minutes."""
        entry, end = Entry(1, ("Night Train",), runtime=101), date(2026, 12, 13)
        films = [
            film(imdb=f"tt{i}", runtime=runtime) for i, runtime in enumerate(lengths, 1)
        ]
        assert all(identify(entry, end, [one])[0] for one in films)
        found, why = identify(entry, end, films)
        assert (found and found["imdbId"]) == taken
        assert ("several new films" in why) is (taken is None)

    def test_one_film_found_twice_is_one_film(self):
        entry = Entry(1, ("Night Train",))
        found, _ = identify(entry, date(2026, 12, 13), [film(), film()])
        assert found["imdbId"] == "tt1"

    def test_any_printed_title_may_match(self):
        entry = Entry(3, ("Apocalipsis Z: New World", "Apocalipsis Z: Nuevo Mundo"))
        results = [
            film(
                title="Apocalypse Z: New World",
                originalTitle="Apocalipsis Z: Nuevo mundo",
            )
        ]
        assert identify(entry, date(2026, 12, 13), results)[0] is results[0]

    def test_a_radarr_in_another_language(self):
        results = [
            film(
                title="Nachtzug",
                originalTitle="Tren de noapte",
                alternateTitles=[None, {"title": "Night Train"}],
            )
        ]
        found, _ = identify(Entry(1, ("Night Train",)), date(2026, 12, 13), results)
        assert found is results[0]

    def test_a_title_match_beats_an_alternative_title(self):
        other = film(
            title="Rail", imdb="tt9", alternateTitles=[{"title": "Night Train"}]
        )
        found, _ = identify(
            Entry(1, ("Night Train",)), date(2026, 12, 13), [other, film()]
        )
        assert found["imdbId"] == "tt1"

    def test_a_title_of_punctuation_matches_nothing(self):
        results = [film(title="Night Train", originalTitle=None)]
        found, why = identify(Entry(1, ("?!",)), date(2026, 12, 13), results)
        assert (found, why) == (None, "no film of that title")

    @pytest.mark.parametrize(
        "first, second",
        [
            ("Dr. Seuss\u2019 The Grinch", "Dr Seuss' the Grinch"),
            ("Mike & Nick", "Mike and Nick"),
            ("Am\u00e9lie", "Amelie"),
            ("Zero A.D.: The Birth", "Zero A D The Birth"),
        ],
    )
    def test_fold(self, first, second):
        assert fold(first) == fold(second)


class TestNetflixFile:
    def read(self, sunday=date(2026, 12, 13), text=NETFLIX):
        return netflix.read(lambda url: text, sunday, TODAY)

    def test_reads_both_film_lists_in_one_order(self):
        chart = self.read()
        assert (chart.start, chart.end) == (date(2026, 12, 7), date(2026, 12, 13))
        assert [
            (e.rank, e.titles[0], e.audience, e.runtime) for e in chart.entries
        ] == [
            (1, "Bad Day", 23_500_000, 103),
            (2, "Dr. Seuss' The Grinch", 17_200_000, 86),
            (3, "In a Holidaze", 11_500_000, 107),
        ]

    def test_reads_an_older_week(self):
        assert self.read(date(2026, 5, 24)).entries[0].titles == ("The Crash",)

    def test_a_week_not_published_yet_gives_the_newest_list(self):
        assert self.read(date(2026, 12, 20)).end == date(2026, 12, 13)

    @pytest.mark.parametrize("sunday", [date(2023, 6, 11), date(2020, 1, 5)])
    def test_weeks_without_views_have_no_list(self, sunday):
        assert self.read(sunday) is None

    @pytest.mark.parametrize(
        "old, new",
        [
            ("weekly_views", "views"),
            ("Films (English)", "Movies (English)"),
            ("23500000", "23,500,000"),
            ("\t23500000\t", "\t\t"),
            ("2026-12-13", "2026-12-14"),
            ("2026-12-13", "12/13/2026"),
            ("2026-12-13\tFilms (English)\t1\tBad Day", "2026-12-13\tTV\t1\tBad Day"),
            ("1.7167", "1h 43m"),
        ],
    )
    def test_a_changed_file_fails(self, old, new):
        assert old in NETFLIX
        text = NETFLIX.replace(old, new)
        fetch = StreamingLists(
            FakeRadarr(), TODAY, sources=[netflix.SOURCE], get=lambda url: text
        ).read(2026, 51, latest=True)[0]
        assert fetch.status == STATUS_ERROR
        assert fetch.movies == []
        assert fetch.error
        assert fetch.failed_at is None

    def test_a_file_without_the_other_film_list_fails(self):
        """Ten more English rows do not make up for ten missing others."""
        lines = NETFLIX.splitlines(keepends=True)
        english = [x for x in lines if x.startswith("2026-12-13\tFilms (English)")]
        rest = [x for x in lines if not x.startswith("2026-12-13\tFilms (Non-")]
        with pytest.raises(LayoutChanged, match="no complete film list"):
            self.read(text="".join(rest + english))

    def test_a_third_film_list_fails(self):
        extra = "2026-12-13\tFilms (Hindi)\t1\tX\tN/A\t10\t1.0\t10\t1\n"
        with pytest.raises(LayoutChanged, match="other film lists"):
            self.read(text=NETFLIX + extra)

    @pytest.mark.parametrize(
        "change",
        [
            lambda views, hours: str(int(views) // 1000),
            lambda views, hours: hours,
        ],
        ids=["thousands", "hours"],
    )
    def test_views_counted_in_another_way_fail(self, change):
        lines = []
        for line in NETFLIX.splitlines():
            cells = line.split("\t")
            if cells[7].isdigit():
                cells[7] = change(cells[7], cells[5])
            lines.append("\t".join(cells))
        with pytest.raises(LayoutChanged, match="counts views in another way"):
            self.read(text="\n".join(lines))

    @pytest.mark.parametrize("sunday", [date(2026, 12, 6), date(2025, 6, 1)])
    def test_a_past_week_missing_from_the_file_fails(self, sunday):
        """Never the list of the week before it, nor "no list"."""
        with pytest.raises(LayoutChanged):
            self.read(sunday)

    def test_the_first_week_with_views(self):
        text = NETFLIX.replace("2026-12-13", "2023-06-18")
        assert self.read(date(2023, 6, 18), text).entries[0].titles == ("Bad Day",)

    @pytest.mark.parametrize("views, listed", [(10_000_000, 3), (9_999_999, 2)])
    def test_ten_million_views_are_enough(self, views, listed):
        text = NETFLIX.replace("\t11500000\t", f"\t{views}\t")
        text = text.replace("\t20500000\t1.7833", "\t17833000\t1.7833")
        assert len(self.read(text=text).entries) == listed

    @pytest.mark.parametrize("title", ['"Bad Day', '"Bad" Day', '"Bad Day"'])
    def test_quotes_belong_to_the_title(self, title):
        chart = self.read(text=NETFLIX.replace("Bad Day", title))
        assert chart.entries[0].titles == (title,)
        assert len(chart.entries) == 3

    def test_a_film_without_a_title_fails(self):
        with pytest.raises(LayoutChanged, match="unreadable film"):
            self.read(text=NETFLIX.replace("Bad Day", " "))

    @pytest.mark.parametrize("text", ["", "<!DOCTYPE html><html></html>", "week\n"])
    def test_something_else_than_the_file_fails(self, text):
        with pytest.raises(LayoutChanged):
            self.read(text=text)

    def test_a_short_last_line_fails(self):
        with pytest.raises(LayoutChanged):
            self.read(text=NETFLIX + "2026-12-13\tFilms (English)\t11\n")


class TestReadingTheLists:
    def test_a_streaming_row(self):
        fetch = netflix_lists(FakeRadarr()).read(2026, 50, latest=True)[0]
        first = fetch.movies[0]
        assert (first.rank, first.title, first.region) == (1, "Bad Day", "XN")
        assert first.audience == {"count": 23_500_000, "unit": "views"}
        # Views must never be able to show as dollars.
        assert first.weekend_gross is None and first.total_gross is None
        assert fetch.to_status() == {
            "region": "XN",
            "status": "ok",
            "bom_week": None,
            "weekend_start": "2026-12-07",
            "weekend_end": "2026-12-13",
            "movies": 2,
            "name": "Netflix",
            "listed": 3,
        }

    def test_the_number_keeps_its_services(self):
        entry = Entry(4, ("Night Train",), audience=161_000_000, services=("Hulu",))
        lists = StreamingLists(
            FakeRadarr({"Night Train": [film()]}),
            TODAY,
            sources=[
                source(chart=Chart(end=TODAY, entries=[entry]), unit="minutes"),
            ],
        )
        assert lists.read(2026, 50, latest=True)[0].movies[0].audience == {
            "count": 161_000_000,
            "unit": "minutes",
            "services": ["Hulu"],
        }

    def test_an_order_without_numbers(self):
        lists = StreamingLists(
            FakeRadarr({"Night Train": [film()]}),
            TODAY,
            sources=[source(chart=weekly("Night Train"))],
        )
        assert lists.read(2026, 50, latest=True)[0].movies[0].audience is None

    def test_a_film_listed_twice_keeps_its_best_place(self):
        radarr = FakeRadarr({"Night Train": [film()], "NIGHT TRAIN!": [film()]})
        lists = StreamingLists(
            radarr, TODAY, sources=[source(chart=weekly("Night Train", "NIGHT TRAIN!"))]
        )
        fetch = lists.read(2026, 50, latest=True)[0]
        assert [m.rank for m in fetch.movies] == [1]

    def test_nothing_new_is_not_a_failure(self):
        lists = StreamingLists(
            FakeRadarr({"Fury": LOOKUP["Fury"]}),
            TODAY,
            sources=[source(chart=weekly("Fury"))],
        )
        fetch = lists.read(2026, 50, latest=True)[0]
        assert (fetch.status, fetch.movies, fetch.listed) == (STATUS_OK, [], 1)

    @pytest.mark.parametrize(
        "age, max_age, status",
        [
            (0, 7, STATUS_OK),
            (7, 7, STATUS_OK),
            (14, 7, STATUS_NO_DATA),
            (14, 14, STATUS_OK),
            (21, 14, STATUS_NO_DATA),
            (35, 14, STATUS_NO_DATA),
            (35, 35, STATUS_OK),
            (42, 14, STATUS_ERROR),
            (-7, 7, STATUS_NO_DATA),
        ],
    )
    def test_an_old_list_is_no_list(self, age, max_age, status):
        radarr = FakeRadarr({"Night Train": [film()]})
        end = date(2026, 12, 13) - timedelta(days=age)
        chart = weekly("Night Train", end=end)
        lists = StreamingLists(
            radarr, TODAY, sources=[source(chart=chart, max_age_days=max_age)]
        )
        fetch = lists.read(2026, 50, latest=True)[0]
        assert fetch.status == status
        assert fetch.weekend_end == end.isoformat()
        assert bool(radarr.searches) is (status == STATUS_OK)
        # A page that stopped for good must not stay a quiet "no new list".
        assert ("no new list since" in (fetch.error or "")) is (age == 42)

    def test_a_list_as_it_is_today_is_never_old(self):
        chart = Chart(end=TODAY, entries=[Entry(1, ("Night Train",))])
        radarr = FakeRadarr({"Night Train": [film()]})
        lists = StreamingLists(radarr, TODAY, sources=[source(chart=chart)])
        fetch = lists.read(2026, 50, latest=True)[0]
        assert fetch.status == STATUS_OK
        assert (fetch.weekend_start, fetch.weekend_end) == (None, "2026-12-16")

    def test_only_sources_with_back_issues_are_read_for_an_older_week(self):
        radarr = FakeRadarr({"Night Train": [film()]})
        sources = [
            source("XA", chart=weekly("Night Train")),
            source("XB", chart=weekly("Night Train"), has_history=True),
        ]
        lists = StreamingLists(radarr, TODAY, sources=sources)
        assert [f.region for f in lists.read(2026, 50, latest=False)] == ["XB"]
        assert [f.region for f in lists.read(2026, 50, latest=True)] == ["XA", "XB"]

    def test_one_failed_source_leaves_the_others(self):
        radarr = FakeRadarr({"Night Train": [film()]})
        sources = [
            source("XA", chart=LayoutChanged("no list")),
            source("XB", chart=weekly("Night Train")),
        ]
        first, second = StreamingLists(radarr, TODAY, sources=sources).read(
            2026, 50, latest=True
        )
        assert (first.status, first.error, first.failed_at) == (
            STATUS_ERROR,
            "no list",
            None,
        )
        assert second.status == STATUS_OK

    def test_each_page_and_title_is_asked_for_once_per_run(self):
        calls = []

        def get(url):
            calls.append(url)
            return NETFLIX

        radarr = FakeRadarr()
        lists = StreamingLists(radarr, TODAY, sources=[netflix.SOURCE], get=get)
        for week in (50, 51, 45, 41):
            lists.read(2026, week, latest=False)
        assert calls == [netflix.URL]
        assert len(radarr.searches) == len(set(radarr.searches))

    def test_a_page_that_failed_is_not_asked_for_again(self):
        calls = []

        def get(url):
            calls.append(url)
            raise httpx.ConnectError("no route")

        lists = StreamingLists(FakeRadarr(), TODAY, sources=[netflix.SOURCE], get=get)
        for week in (50, 45):
            fetch = lists.read(2026, week, latest=False)[0]
            assert (fetch.status, fetch.error) == (STATUS_ERROR, "no route")
        assert len(calls) == 1

    def test_the_registry(self):
        codes = [s.code for s in SOURCES]
        assert len(codes) == len(set(codes))
        assert all(len(code) == 2 and code[0] == "X" for code in codes)


class TestRadarrFailing:
    DOWN = RadarrConnectionError("Cannot connect to Radarr")

    def read(self, answers, *titles):
        radarr = FakeRadarr(answers)
        lists = StreamingLists(radarr, TODAY, sources=[source(chart=weekly(*titles))])
        return radarr, lists.read(2026, 50, latest=True)[0]

    def test_one_failed_search_keeps_the_other_films(self):
        answers = {"One": self.DOWN, "Two": [film("Two")]}
        radarr, fetch = self.read(answers, "One", "Two")
        assert radarr.searches == ["One", "One", "Two"]
        assert fetch.status == STATUS_OK
        assert [m.title for m in fetch.movies] == ["Two"]
        assert fetch.unchecked == fetch.to_status()["unchecked"] == 1
        assert [(m.rank, m.title, m.imdb_id) for m in fetch.unnamed] == [
            (1, "One", None)
        ]

    def test_a_search_that_works_the_second_time(self):
        class Flaky(FakeRadarr):
            def search_movie(self, term):
                found = super().search_movie(term)
                if len(self.searches) == 1:
                    raise TestRadarrFailing.DOWN
                return found

        lists = StreamingLists(
            Flaky({"One": [film("One")]}), TODAY, sources=[source(chart=weekly("One"))]
        )
        assert len(lists.read(2026, 50, latest=True)[0].movies) == 1

    def test_a_failed_search_must_not_look_like_no_news(self):
        answers = {"One": self.DOWN, "Fury": LOOKUP["Fury"]}
        _, fetch = self.read(answers, "One", "Fury")
        assert (fetch.status, fetch.failed_at) == (STATUS_ERROR, FAILED_AT_RADARR)

    def test_one_bad_title_does_not_spoil_the_other_weeks(self):
        """Neighbouring weeks list the same films."""
        radarr = FakeRadarr(
            {"One": self.DOWN, "Two": [film("Two")], "Three": [film("Three")]}
        )
        by_week = {
            50: weekly("Two", "One"),
            49: weekly("One", "Three", end=date(2026, 12, 6)),
            48: weekly("Three", "One", end=date(2026, 11, 29)),
        }
        lists = StreamingLists(
            radarr,
            date(2026, 12, 16),
            sources=[
                source(
                    chart=lambda sunday, today: by_week[sunday.isocalendar()[1]],
                    has_history=True,
                    max_age_days=0,
                )
            ],
        )
        radarr.answers["Three"][0]["digitalRelease"] = "2026-11-20T00:00:00Z"
        for week in by_week:
            (fetch,) = lists.read(2026, week, latest=False)
            assert (fetch.status, len(fetch.movies)) == (STATUS_OK, 1), week
        assert radarr.searches == ["Two", "One", "One", "Three"]

    def test_failures_between_good_answers_do_not_stop_the_searches(self):
        answers = {t: [film(t, imdb=f"tt{t}")] for t in "BDF"}
        answers.update({t: self.DOWN for t in "AC"})
        radarr, fetch = self.read(answers, *"ABCDF")
        assert (fetch.status, fetch.unchecked) == (STATUS_OK, 2)
        assert [m.title for m in fetch.movies] == ["B", "D", "F"]

    def test_a_radarr_that_keeps_failing_is_given_up(self):
        """Every other search failing would otherwise take hours."""
        answers = {t: self.DOWN if i % 2 else [film(t)] for i, t in enumerate(ABC)}
        radarr, fetch = self.read(answers, *ABC)
        assert (fetch.status, fetch.failed_at) == (STATUS_ERROR, FAILED_AT_RADARR)
        assert sum(answers[t] is self.DOWN for t in radarr.searches) == 6

    @pytest.mark.parametrize("junk", [None, "text", 7, ["list"]])
    def test_junk_among_the_results(self, junk):
        _, fetch = self.read({"One": [junk, film("One")]}, "One")
        assert len(fetch.movies) == 1

    @pytest.mark.parametrize("titles", [("One",), ("One", "Two", "Three", "Four")])
    def test_no_search_working_is_a_failure(self, titles):
        radarr, fetch = self.read({t: self.DOWN for t in titles}, *titles)
        assert len(radarr.searches) <= 3
        assert fetch.status == STATUS_ERROR
        assert fetch.failed_at == FAILED_AT_RADARR
        assert fetch.to_status()["failed_at"] == "radarr"

    def test_a_radarr_that_goes_away_halfway_is_a_failure(self):
        titles = ("One", "Two", "Three", "Four")
        answers = {"One": [film("One")], **{t: self.DOWN for t in titles[1:]}}
        radarr, fetch = self.read(answers, *titles)
        assert len(radarr.searches) == 4
        assert (fetch.status, fetch.movies) == (STATUS_ERROR, [])

    def test_a_radarr_that_is_down_is_not_asked_by_the_next_source(self):
        radarr = FakeRadarr({t: self.DOWN for t in "ABCDEF"})
        sources = [source("XA", weekly(*"ABC")), source("XB", weekly(*"DEF"))]
        fetches = StreamingLists(radarr, TODAY, sources=sources).read(
            2026, 50, latest=True
        )
        assert [f.failed_at for f in fetches] == [FAILED_AT_RADARR] * 2
        assert len(radarr.searches) == 3

    @pytest.mark.parametrize(
        "answers",
        [
            {},
            {"One": None},
            {t: [film(t, digitalRelease=None)] for t in ("One", "Two", "Three")},
        ],
    )
    def test_answers_no_working_radarr_gives(self, answers):
        """An empty or undated answer to every title is a fault, not a quiet week."""
        _, fetch = self.read(answers, "One", "Two", "Three")
        assert (fetch.status, fetch.movies) == (STATUS_ERROR, [])
        assert fetch.failed_at == FAILED_AT_RADARR

    @pytest.mark.parametrize("titles", [("One",), ("One", "Two")])
    def test_a_short_list_can_be_all_too_new_for_a_date(self, titles):
        """A third of Netflix's weeks have one film with enough views."""
        answers = {t: [film(t, digitalRelease=None)] for t in titles}
        _, fetch = self.read(answers, *titles)
        assert (fetch.status, fetch.movies) == (STATUS_OK, [])

    def test_each_list_is_judged_by_its_own_answers(self):
        """A good first list does not vouch for a Radarr that broke since."""
        radarr = FakeRadarr({"One": [film("One")]})
        sources = [source("XA", weekly("One")), source("XB", weekly("Two", "Three"))]
        fetches = StreamingLists(radarr, TODAY, sources=sources).read(
            2026, 50, latest=True
        )
        assert [f.status for f in fetches] == [STATUS_OK, STATUS_ERROR]


PAGE = "\ufeffCaf\u00e9"
GZIP = {"Content-Encoding": "gzip"}
# path: status, headers, body
PAGES = {
    "/ok": (200, {}, PAGE.encode()),
    "/moved": (302, {"Location": "/ok"}, b""),
    "/loop": (302, {"Location": "/loop"}, b""),
    "/missing": (404, {}, b"Not found"),
    "/gzip": (200, GZIP, gzip.compress(PAGE.encode())),
    "/half": (200, GZIP, gzip.compress(PAGE.encode() * 1000)[:-20]),
    "/bomb": (200, GZIP, gzip.compress(b"0" * 5_000_000)),
    "/packed-twice": (200, {"Content-Encoding": "gzip, gzip"}, b"x"),
    "/brotli": (200, {"Content-Encoding": "br"}, b"x"),
    "/latin": (200, {"Content-Type": "text/plain; charset=latin-1"}, b"Caf\xe9"),
    "/odd": (200, {"Content-Type": "text/plain; charset=klingon"}, PAGE.encode()),
    "/broken": (200, {}, b"Caf\xe9"),
    "/big": (200, {}, b"x" * 1_000_000),
}


@pytest.fixture
def site():
    """A local web server for PAGES, /drip and /silent."""

    class Handler(BaseHTTPRequestHandler):
        seen = []

        def do_GET(self):
            Handler.seen.append(self.headers.get("User-Agent"))
            if self.path == "/silent":
                stop.wait(5)
                return
            status, headers, body = PAGES.get(self.path, (200, {}, b""))
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            try:
                self.wfile.write(body)
                while self.path == "/drip" and not stop.wait(0.05):
                    self.wfile.write(b".")
            except OSError:
                pass  # the client hung up, as it should

        def log_message(self, *args):
            pass

    stop = threading.Event()
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", Handler.seen
    stop.set()
    server.shutdown()
    server.server_close()


class TestDownload:
    @pytest.mark.parametrize("path", ["/ok", "/moved", "/gzip", "/latin", "/odd"])
    def test_reads_a_page_under_boxarrs_own_name(self, site, path):
        url, seen = site
        assert download.http_get(url + path) == "Caf\u00e9"
        assert set(seen) == {f"Boxarr/{__version__}"}

    def test_an_error_page_fails(self, site):
        with pytest.raises(httpx.HTTPStatusError):
            download.http_get(site[0] + "/missing")

    @pytest.mark.parametrize(
        "path, why",
        [
            ("/half", "ended early"),
            ("/packed-twice", "is packed as"),
            ("/brotli", "is packed as"),
            ("/loop", "redirects more than 3 times"),
        ],
    )
    def test_an_answer_boxarr_cannot_use_fails(self, site, path, why):
        with pytest.raises(download.DownloadFailed, match=why):
            download.http_get(site[0] + path)

    def test_text_in_another_encoding_fails(self, site):
        """Rather than give titles that match nothing."""
        with pytest.raises(UnicodeDecodeError):
            download.http_get(site[0] + "/broken")

    def test_a_redirect_away_from_https_fails(self, monkeypatch):
        asked = []

        def answer(request):
            asked.append(str(request.url))
            return httpx.Response(302, headers={"Location": "http://site.test/list"})

        client = httpx.Client
        monkeypatch.setattr(
            download.httpx,
            "Client",
            lambda **kwargs: client(transport=httpx.MockTransport(answer), **kwargs),
        )
        with pytest.raises(download.DownloadFailed, match="away from https"):
            download.http_get("https://site.test/list")
        assert asked == ["https://site.test/list"]

    def test_the_time_limits(self):
        assert (download.MAX_SECONDS, download.STALL_SECONDS) == (30, 10)

    def test_a_page_that_trickles_in_is_cut_off(self, site, monkeypatch):
        monkeypatch.setattr(download, "MAX_SECONDS", 0.3)
        with pytest.raises(download.DownloadFailed, match="took over"):
            download.http_get(site[0] + "/drip")

    def test_a_site_that_never_answers_is_cut_off(self, site, monkeypatch):
        monkeypatch.setattr(download, "STALL_SECONDS", 0.2)
        with pytest.raises(httpx.ReadTimeout):
            download.http_get(site[0] + "/silent")

    @pytest.mark.parametrize("path", ["/big", "/bomb"])
    def test_a_page_that_is_too_large_is_cut_off(self, site, monkeypatch, path):
        monkeypatch.setattr(download, "MAX_BYTES", 500_000)
        with pytest.raises(download.DownloadFailed, match="over 500,000 bytes"):
            download.http_get(site[0] + path)
