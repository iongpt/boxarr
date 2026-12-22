"""The streaming lists as charts of a stored week.

A week is built from faked box office charts, a Radarr that answers from a
dict, and two sources: "Netflix", which has back issues, and "Apple TV", which
only ever has its list of today. The scheduler tests run whole updates, for
what one run makes up for the week before.
"""

import asyncio
import json
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

import src.core.region_charts as region_charts
import src.core.scheduler as scheduler_core
import src.utils.config as cfg_utils
from src.core.boxoffice import BoxOfficeMovie, BoxOfficeService
from src.core.exceptions import BoxOfficeError, RadarrConnectionError, RadarrError
from src.core.json_generator import (
    WeeklyDataGenerator,
    collapse_by_tmdb_id,
    replace_streaming_list,
)
from src.core.library_sync import refresh_weekly_data_from_radarr
from src.core.matcher import MatchResult
from src.core.radarr import QualityProfile, RadarrMovie
from src.core.region_charts import (
    STREAMING_CODES,
    RegionFetch,
    chart_order,
    collapse_match_results,
    is_streaming,
    lead_row,
    merge_region_charts,
    region_order,
)
from src.core.scheduler import BoxarrScheduler
from src.core.streaming import SOURCES, StreamingLists, download, netflix
from src.core.streaming.base import Chart, Entry, LayoutChanged, Source
from src.core.week_builder import WeekBuildError, build_week

FIXTURES = Path(__file__).parent.parent / "fixtures" / "streaming"

# ISO week 50 of 2026 ends on this Sunday.
W50 = date(2026, 12, 13)
WEDNESDAY = date(2026, 12, 16)
WEEK = timedelta(days=7)


def bom(rank, title, imdb=None, gross=1_000_000.0):
    return BoxOfficeMovie(rank=rank, title=title, weekend_gross=gross, imdb_id=imdb)


def film(title, number, **extra):
    """A film as Radarr's lookup gives it, out digitally for a week."""
    return {
        "title": title,
        "originalTitle": title,
        "year": 2026,
        "imdbId": f"tt{number}",
        "tmdbId": number,
        "runtime": 100,
        "digitalRelease": "2026-12-01T00:00:00Z",
        "genres": ["Drama"],
        **extra,
    }


class Mojo:
    """Box office charts by region; an exception as a chart is raised."""

    get_weekend_dates = BoxOfficeService.get_weekend_dates

    def __init__(self):
        self.charts = {"": [bom(1, "Zero A.D.", "tt900")]}
        self.weeks = []

    def fetch_weekend_box_office(self, year, week, limit=10, region=None):
        self.weeks.append(week)
        chart = self.charts[region]
        if isinstance(chart, Exception):
            raise chart
        return [replace(movie) for movie in chart]


class Radarr:
    """Looks films up in ``films``, and holds a library films can be added to."""

    def __init__(self, *films):
        self.films = list(films)
        self.library = []
        self.searched = []
        self.added = []
        self.unanswered = set()  # titles whose search fails

    def get_all_movies(self, ignore_cache=False):
        return list(self.library)

    def get_quality_profiles(self):
        return [QualityProfile(id=1, name="HD-1080p")]

    def get_root_folder_paths(self):
        return ["/movies"]

    def search_movie(self, term):
        self.searched.append(term)
        if term in self.unanswered:
            raise RadarrError("Radarr API error: 503")
        if term.startswith("imdb:"):
            return [f for f in self.films if f["imdbId"] == term[5:]]
        return [f for f in self.films if term in (f["title"], f.get("also"))]

    def add_movie(self, tmdb_id, *_, **__):
        found = next(f for f in self.films if f["tmdbId"] == tmdb_id)
        self.added.append(found["title"])
        movie = RadarrMovie(
            id=len(self.library) + 1,
            title=found["title"],
            tmdbId=tmdb_id,
            imdbId=found["imdbId"],
            year=2026,
        )
        self.library.append(movie)
        return movie


class Service:
    """A made-up source: its lists by the Sunday they end on, or a failure."""

    def __init__(self, code, name, **extra):
        self.lists = {}
        self.error = None
        self.reads = []
        self.source = Source(code=code, name=name, read=self._read, **extra)

    def _read(self, get, sunday, today):
        self.reads.append(sunday)
        if self.error:
            raise self.error
        # Without back issues there is only the newest list, whatever the week.
        ends = [end for end in self.lists if end <= sunday]
        if not self.source.has_history:
            ends = list(self.lists)
        if not ends:
            return None
        end = max(ends)
        entries = [
            Entry(rank, (title,), audience=views)
            for rank, (title, views) in enumerate(self.lists[end], 1)
        ]
        return Chart(end=end, start=end - timedelta(days=6), entries=entries)


class World:
    def __init__(self, tmp_path):
        self.tmp_path = tmp_path
        self.mojo = Mojo()
        self.radarr = Radarr(
            film("Zero A.D.", 900, digitalRelease="2026-12-20T00:00:00Z"),
            film("Bad Day", 1),
            film("Holidaze", 2),
            film("Matchbox", 3),
        )
        self.netflix = Service("XN", "Netflix", unit="views", has_history=True)
        self.netflix.lists = {W50: [("Bad Day", 23_500_000), ("Holidaze", 11_500_000)]}
        self.apple = Service("XA", "Apple TV")
        self.apple.lists = {W50: [("Matchbox", None)]}

    def lists(self, today=WEDNESDAY):
        return StreamingLists(
            self.radarr, today, sources=[self.netflix.source, self.apple.source]
        )

    def build(self, week=50, today=WEDNESDAY, regions=("",), **kwargs):
        kwargs.setdefault("streaming", self.lists(today))
        kwargs.setdefault("radarr_service", self.radarr)
        return build_week(
            2026,
            week,
            regions=list(regions),
            limit=10,
            boxoffice_service=self.mojo,
            **kwargs,
        )

    def path(self, week=50):
        return self.tmp_path / "weekly_pages" / f"2026W{week:02d}.json"

    def stored(self, week=50):
        return json.loads(self.path(week).read_text())

    def status(self, code, week=50):
        return next(
            s for s in self.stored(week)["region_status"] if s["region"] == code
        )

    def titles(self, code, week=50):
        """The films a stored chart holds, by its own rank."""
        rows = [
            (row["rank"], row["title"])
            for movie in self.stored(week)["movies"]
            for row in movie["regions"]
            if row["code"] == code
        ]
        return [title for _, title in sorted(rows)]


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.delenv("RADARR_API_KEY", raising=False)
    monkeypatch.setenv("BOXARR_DATA_DIRECTORY", str(tmp_path))
    monkeypatch.setattr(cfg_utils, "_settings", None)
    settings = cfg_utils.get_settings()
    settings.radarr_api_key = "test-key"
    settings.boxarr_features_streaming_hits = True
    monkeypatch.setattr(region_charts, "_sleep", lambda seconds: None)
    return World(tmp_path)


class TestChartOrder:
    ORDER = region_order(["", "DE", "XN", "XP"])

    def test_the_reserved_codes(self):
        assert STREAMING_CODES == {"XN", "XP", "XA", "XU", "XD"}
        assert all(is_streaming(code) for code in STREAMING_CODES)
        # Membership, not the first letter: Kosovo and Mojo's own X codes stay.
        assert not any(is_streaming(code) for code in ("XK", "XX", "DE", "", None))
        assert {source.code for source in SOURCES} <= STREAMING_CODES

    def test_cinema_first_then_each_list_on_its_own(self):
        rows = [(1, "XP"), (2, "XN"), (9, "DE"), (1, "XN"), (1, "DE"), (2, ""), (1, "")]
        rows.sort(key=lambda row: chart_order(*row, self.ORDER))
        assert rows == [
            (1, ""),
            (1, "DE"),
            (2, ""),
            (9, "DE"),
            (1, "XN"),
            (2, "XN"),
            (1, "XP"),
        ]

    def test_cinema_charts_sort_as_they_always_did(self):
        rows = [(r, c) for r in (1, 2, None, 3) for c in ("DE", "", "ZZ")]
        assert sorted(rows, key=lambda row: chart_order(*row, self.ORDER)) == sorted(
            rows,
            key=lambda row: (row[0] or 10**9, self.ORDER.get(row[1], len(self.ORDER))),
        )

    def test_a_cinema_row_always_leads(self):
        rows = [{"code": "XN", "rank": 1}, {"code": "DE", "rank": 10}]
        assert lead_row(rows, self.ORDER)["code"] == "DE"


class TestMerging:
    REGIONS = ["", "XN", "XP"]

    def merge(self, **charts):
        fetches = [
            RegionFetch(region="" if code == "US" else code, status="ok", movies=rows)
            for code, rows in charts.items()
        ]
        return merge_region_charts(fetches, self.REGIONS)

    def row(self, rank, title, imdb, views=None):
        audience = {"count": views, "unit": "views"} if views else None
        return replace(bom(rank, title, imdb, None), audience=audience)

    def test_one_film_on_three_charts(self):
        [movie] = self.merge(
            US=[bom(5, "The Beast", "tt1", 900_000.0)],
            XN=[self.row(1, "The Beast", "tt1", 12_000_000)],
            XP=[self.row(3, "Beast, The", " TT1 ")],
        )
        assert (movie.rank, movie.region, movie.weekend_gross) == (5, "", 900_000.0)
        assert movie.audience is None
        assert [(r["code"], r["rank"], r["weekend_gross"]) for r in movie.regions] == [
            ("", 5, 900_000.0),
            ("XN", 1, None),
            ("XP", 3, None),
        ]
        assert ["audience" in row for row in movie.regions] == [False, True, False]
        assert movie.regions[1]["audience"] == {"count": 12_000_000, "unit": "views"}

    @pytest.mark.parametrize("cinema_id", [None, "tt2"])
    def test_a_title_alone_never_joins_a_streaming_film(self, cinema_id):
        merged = self.merge(
            US=[bom(1, "The Beast", cinema_id)], XN=[self.row(1, "The Beast", "tt1")]
        )
        assert [(m.region, m.imdb_id) for m in merged] == [
            ("", cinema_id),
            ("XN", "tt1"),
        ]

    def matched(self, movie, library_id):
        library = RadarrMovie(id=7, title="The Beast", tmdbId=1, imdbId=library_id)
        return MatchResult(movie, library, 1.0, "exact")

    @pytest.mark.parametrize("library_id, films", [("tt1", 1), (None, 2)])
    def test_joining_by_the_radarr_movie_needs_its_imdb_id(self, library_id, films):
        cinema = replace(bom(4, "Die Bestie"), region="")
        streaming = replace(self.row(1, "The Beast", "tt1", 5), region="XN")
        results = collapse_match_results(
            [self.matched(cinema, library_id), self.matched(streaming, library_id)],
            self.REGIONS,
        )
        assert len(results) == films
        if films == 1:
            movie = results[0].box_office_movie
            assert (movie.region, movie.imdb_id) == ("", "tt1")
            assert movie.regions[1]["audience"] == {"count": 5, "unit": "views"}

    def test_a_cinema_film_joins_as_without_a_list(self):
        """Being on a list too must not keep two cinema rows apart."""
        cinema = replace(bom(1, "The Beast", "tt1"), region="")
        listed = replace(self.row(1, "The Beast", "tt1", 5), region="XN")
        foreign = replace(bom(1, "Die Bestie"), region="DE")
        regions = ["", "DE", "XN"]
        merged = merge_region_charts(
            [
                RegionFetch("", "ok", [cinema]),
                RegionFetch("DE", "ok", [foreign]),
                RegionFetch("XN", "ok", [listed]),
            ],
            regions,
        )
        assert len(merged) == 2
        [film] = collapse_match_results(
            [self.matched(movie, None) for movie in merged], regions
        )
        codes = [row["code"] for row in film.box_office_movie.regions]
        assert codes == ["", "DE", "XN"]

    @pytest.mark.parametrize("tmdb_film_id, films", [("tt1", 1), (None, 2)])
    def test_joining_by_the_tmdb_film_needs_its_imdb_id(self, tmdb_film_id, films):
        def entry(code, rank, bom_imdb_id, **row):
            return {
                "title": "The Beast",
                "rank": rank,
                "region": code,
                "regions": [{"code": code, "rank": rank, "title": "x", **row}],
                "bom_imdb_id": bom_imdb_id,
                "imdb_id": tmdb_film_id,
                "tmdb_id": 1,
            }

        audience = {"count": 5, "unit": "views"}
        entries = collapse_by_tmdb_id(
            [entry("", 4, None), entry("XN", 1, "tt1", audience=audience)],
            self.REGIONS,
        )
        assert len(entries) == films
        if films == 1:
            assert (entries[0]["region"], entries[0]["bom_imdb_id"]) == ("", "tt1")
            assert entries[0]["regions"][1]["audience"] == audience


class TestBuildingAWeek:
    def test_the_stored_week(self, world):
        world.mojo.charts = {
            "": [bom(1, "Zero A.D.", "tt900"), bom(2, "Holidaze", "tt2", 5000.0)],
            "DE": [bom(1, "Zero A.D.", "tt900")],
        }
        result = world.build(regions=["", "DE"])
        stored = world.stored()
        assert stored["data_version"] == 2
        assert stored["regions"] == result.regions == ["", "DE", "XN", "XA"]
        assert [s["region"] for s in stored["region_status"]] == ["", "DE", "XN", "XA"]
        assert world.status("XN") == {
            "region": "XN",
            "status": "ok",
            "bom_week": None,
            "weekend_start": "2026-12-07",
            "weekend_end": "2026-12-13",
            "movies": 2,
            "name": "Netflix",
            "listed": 2,
        }
        assert "name" not in world.status("")
        assert [
            (m["title"], m["region"], m["rank"], m["bom_imdb_id"])
            for m in stored["movies"]
        ] == [
            ("Zero A.D.", "", 1, "tt900"),
            ("Holidaze", "", 2, "tt2"),
            ("Bad Day", "XN", 1, "tt1"),
            ("Matchbox", "XA", 1, "tt3"),
        ]
        rows = {m["title"]: m["regions"] for m in stored["movies"]}
        assert rows["Bad Day"][0]["audience"] == {"count": 23_500_000, "unit": "views"}
        assert "audience" not in rows["Matchbox"][0]
        assert all(
            row["weekend_gross"] is None
            for film_rows in rows.values()
            for row in film_rows
            if is_streaming(row["code"])
        )
        assert (result.partial, result.errors) == (False, [])
        assert result.message == "Updated week 2026W50"

    def test_netflix_own_file(self, world):
        text = (FIXTURES / "netflix_weeks.tsv").read_text(encoding="utf-8")
        answers = json.loads(
            (FIXTURES / "radarr_lookup.json").read_text(encoding="utf-8")
        )
        world.radarr.search_movie = lambda term: answers.get(term, [])
        lists = StreamingLists(
            world.radarr, WEDNESDAY, sources=[netflix.SOURCE], get=lambda url: text
        )
        world.build(streaming=lists)
        assert world.titles("XN") == ["Bad Day", "In a Holidaze"]
        by_title = {m["title"]: m for m in world.stored()["movies"]}
        assert by_title["In a Holidaze"]["tmdb_id"] == 1588626
        assert by_title["In a Holidaze"]["rank"] == 3

    def test_no_box_office_chart_no_lists(self, world):
        """Same error, and no other site is contacted."""
        world.mojo.charts = {"": BoxOfficeError("timeout"), "DE": BoxOfficeError("503")}
        errors = []
        for streaming in (None, world.lists()):
            with pytest.raises(WeekBuildError) as caught:
                world.build(regions=["", "DE"], streaming=streaming)
            errors.append((str(caught.value), caught.value.region_status))
        assert errors[0] == errors[1]
        assert world.netflix.reads == world.apple.reads == []
        assert world.radarr.searched == []
        assert not world.path().exists()

    def test_a_kept_legacy_week_reads_no_list(self, world):
        world.path().parent.mkdir(parents=True)
        world.path().write_text('{"year": 2026, "week": 50, "movies": []}')
        world.mojo.charts["DE"] = BoxOfficeError("503")
        result = world.build(regions=["", "DE"])
        assert result.written is False
        assert result.message == "Kept the existing data for 2026W50; DE failed"
        assert world.netflix.reads == []

    def test_a_radarr_that_is_down_is_found_out_first(self, world):
        def down(ignore_cache=False):
            raise RadarrConnectionError("Cannot connect to Radarr")

        world.radarr.get_all_movies = down
        with pytest.raises(RadarrConnectionError):
            world.build()
        assert world.netflix.reads == []

    @pytest.mark.parametrize(
        "today, latest",
        [
            (date(2026, 12, 13), 49),  # Sunday: the weekend is not over
            (date(2026, 12, 14), 50),
            (date(2026, 12, 20), 50),
            (date(2026, 12, 21), 51),
        ],
    )
    def test_the_last_finished_week_is_the_schedulers(self, world, today, latest):
        for week in (49, 50, 51):
            world.build(week=week, today=today)
        assert world.apple.reads == [date.fromisocalendar(2026, latest, 7)]
        assert len(world.netflix.reads) == 3

    def test_an_older_week_has_only_the_lists_with_back_issues(self, world):
        world.netflix.lists[W50 - 5 * WEEK] = [("Holidaze", 12_000_000)]
        world.build(week=45)
        assert world.stored(45)["regions"] == ["", "XN"]

    def test_a_failed_list_leaves_the_week(self, world):
        world.netflix.error = LayoutChanged("other columns")
        result = world.build()
        assert result.written and result.partial
        assert result.errors == ["Netflix: other columns"]
        assert result.message == "Updated week 2026W50; Netflix failed"
        assert world.status("XN")["error"] == "other columns"
        assert world.titles("XA") == ["Matchbox"]

    def test_a_service_without_a_list_is_no_news(self, world):
        world.netflix.lists = {W50 - 3 * WEEK: [("Bad Day", 12_000_000)]}
        result = world.build()
        assert world.status("XN")["status"] == "no_data"
        assert result.message == "Updated week 2026W50"


class TestKeepingStoredLists:
    def test_a_failed_list_keeps_its_rows(self, world):
        world.netflix.lists[W50].append(("Zero A.D.", 10_500_000))  # not a new film
        world.build()
        before = world.stored()
        world.netflix.error = LayoutChanged("other columns")
        result = world.build()
        after = world.stored()
        assert [m["regions"] for m in after["movies"]] == [
            m["regions"] for m in before["movies"]
        ]
        assert world.status("XN") == {
            **before["region_status"][1],
            "status": "stale",
            "error": "other columns",
            "carried_from": before["generated_at"],
        }
        assert world.status("XN")["listed"] == 3
        assert result.partial
        assert "Netflix failed (kept its last chart)" in result.message

    def test_a_failed_lookup_is_radarrs_fault(self, world):
        world.build()

        def down(term):
            raise RadarrConnectionError("Cannot connect to Radarr")

        world.radarr.search_movie = down
        world.build()
        for code, name in (("XN", "Netflix"), ("XA", "Apple TV")):
            entry = world.status(code)
            assert (entry["status"], entry["failed_at"]) == ("stale", "radarr")
            assert entry["name"] == name
        assert world.titles("XN") == ["Bad Day", "Holidaze"]

    def test_a_list_kept_twice_keeps_the_day_it_was_read(self, world):
        world.build()
        read_at = world.stored()["generated_at"]
        world.netflix.error = LayoutChanged("other columns")
        world.build()
        world.build()
        assert world.status("XN")["carried_from"] == read_at
        world.netflix.error = None
        world.build()
        assert world.status("XN")["status"] == "ok"
        assert "carried_from" not in world.status("XN")

    def test_a_list_with_nothing_new_was_a_chart_too(self, world):
        world.netflix.lists = {W50: [("Zero A.D.", 10_500_000)]}
        world.build()
        world.netflix.error = LayoutChanged("other columns")
        assert world.build().message.endswith("Netflix failed (kept its last chart)")

    def test_a_film_radarr_could_not_look_up_again_stays(self, world):
        """The same list read twice, the second time with one failed search."""
        world.build()
        before = world.stored()
        world.radarr.unanswered = {"Holidaze"}
        world.build()
        assert world.titles("XN") == ["Bad Day", "Holidaze"]
        assert world.status("XN") == before["region_status"][1]
        # A newer list is shown all the same, and says what it lacks.
        world.netflix.lists = {
            W50 + WEEK: [("Matchbox", 23_500_000), ("Holidaze", 11_500_000)]
        }
        world.mojo.charts = {"": [bom(1, "Zero A.D.", "tt900")]}
        world.build(week=51, today=WEDNESDAY + WEEK)
        status = world.status("XN", week=51)
        assert (status["status"], status["movies"]) == ("ok", 1)
        assert (status["listed"], status["unchecked"]) == (2, 1)

    def test_only_the_place_not_looked_up_keeps_its_film(self, world):
        """Another title fails each time: neither run loses the other's film."""
        world.radarr.unanswered = {"Holidaze"}
        world.build()
        assert world.titles("XN") == ["Bad Day"]
        world.radarr.unanswered = {"Bad Day"}
        world.build()
        assert world.titles("XN") == ["Bad Day", "Holidaze"]
        assert "unchecked" not in world.status("XN")

    def test_a_film_listed_under_two_titles_is_kept_once(self, world):
        world.build()
        world.radarr.films[1]["also"] = "Bad Day (Extended)"
        world.radarr.films[1]["originalTitle"] = "Bad Day (Extended)"
        world.netflix.lists[W50] = [("Bad Day (Extended)", 9), ("Bad Day", 8)]
        world.radarr.unanswered = {"Bad Day"}
        world.build()
        assert world.titles("XN") == ["Bad Day (Extended)"]
        assert world.status("XN")["movies"] == 1

    def test_two_places_of_one_title_do_not_get_the_same_film(self, world):
        world.build()
        world.netflix.lists[W50] = [("Holidaze", 9), ("Bad Day", 8), ("Bad Day", 7)]
        world.radarr.unanswered = {"Bad Day"}
        world.build()
        assert world.titles("XN") == ["Holidaze", "Bad Day"]
        assert world.status("XN")["unchecked"] == 1

    def test_a_list_of_another_day_keeps_it_too(self, world):
        """Apple's list always ends today, and has no back issues."""
        world.netflix.lists = {}
        world.apple.lists = {W50 - timedelta(days=1): [("Matchbox", 5), ("Bad Day", 4)]}
        world.build()
        world.apple.lists = {W50: [("Bad Day", 7), ("Holidaze", 6), ("Matchbox", 5)]}
        world.radarr.unanswered = {"Matchbox"}
        world.build()
        assert world.titles("XA") == ["Bad Day", "Holidaze", "Matchbox"]

    def test_an_older_week_keeps_what_cannot_be_read_again(self, world):
        world.build()
        before = world.stored()
        world.apple.lists = {W50 + WEEK: [("Bad Day", None)]}
        result = world.build(today=WEDNESDAY + WEEK)
        after = world.stored()
        assert after["regions"] == ["", "XN", "XA"]
        assert after["region_status"] == before["region_status"]
        assert after["movies"] == before["movies"]
        assert (result.partial, result.errors) == (False, [])
        assert world.apple.reads == [W50]

    @pytest.mark.parametrize("status", ["error", "stale", "no_data"])
    def test_a_list_that_is_not_read_keeps_its_status(self, world, status):
        """An earlier run's failure is not this run's."""
        if status == "stale":
            world.build()
        if status == "no_data":
            world.apple.lists = {}
        else:
            world.apple.error = LayoutChanged("no list")
        world.build()
        before = world.status("XA")
        assert before["status"] == status
        result = world.build(today=WEDNESDAY + WEEK)
        before.pop("error", None)
        assert world.status("XA") == before
        assert world.titles("XA") == (["Matchbox"] if status == "stale" else [])
        assert (result.partial, result.errors) == (False, [])
        assert result.message == "Updated week 2026W50"

    @pytest.mark.parametrize(
        "now",
        [
            {W50 - WEEK: [("Matchbox", 99_000_000)]},  # accepted, but older
            {W50 - 2 * WEEK: [("Matchbox", 99_000_000)]},  # too old: no list
            {},
        ],
    )
    @pytest.mark.parametrize("was_stale", [False, True])
    def test_a_stored_list_never_gives_way_to_less(self, world, now, was_stale):
        world.build()
        if was_stale:
            world.netflix.error = LayoutChanged("other columns")
            world.build()
            world.netflix.error = None
        world.netflix.lists = now
        result = world.build()
        assert world.titles("XN") == ["Bad Day", "Holidaze"]
        entry = world.status("XN")
        assert (entry["status"], entry["weekend_end"]) == ("ok", "2026-12-13")
        assert "carried_from" not in entry
        assert result.partial is False

    def test_nor_to_a_list_of_the_week_after(self, world):
        """That one is no list for this week, although it is newer."""
        world.build()
        world.apple.lists = {W50 + WEEK: [("Bad Day", None)]}
        world.build()
        assert world.titles("XA") == ["Matchbox"]
        assert world.status("XA")["weekend_end"] == "2026-12-13"

    def test_a_newer_list_replaces_the_stored_one(self, world):
        world.netflix.lists = {W50 - WEEK: [("Matchbox", 99_000_000)]}
        world.build()
        assert world.titles("XN") == ["Matchbox"]
        world.netflix.lists[W50] = [("Bad Day", 23_500_000)]
        world.build()
        assert world.titles("XN") == ["Bad Day"]
        assert world.status("XN")["weekend_end"] == "2026-12-13"

    @pytest.mark.parametrize("pass_lists", [False, True])
    def test_without_radarr_nothing_is_read_and_all_is_kept(self, world, pass_lists):
        world.build()
        before = world.stored()
        streaming = world.lists() if pass_lists else None
        result = world.build(radarr_service=None, streaming=streaming)
        after = world.stored()
        assert after["regions"] == before["regions"]
        assert after["region_status"] == before["region_status"]
        assert [m["regions"] for m in after["movies"]] == [
            m["regions"] for m in before["movies"]
        ]
        assert result.partial is False
        assert len(world.netflix.reads) == 1

    @pytest.mark.parametrize("with_radarr", [True, False])
    def test_with_the_setting_off_the_lists_go(self, world, with_radarr):
        world.build()
        cfg_utils.get_settings().boxarr_features_streaming_hits = False
        radarr = world.radarr if with_radarr else None
        world.build(streaming=None, radarr_service=radarr)
        stored = world.stored()
        assert stored["regions"] == [""]
        assert [m["title"] for m in stored["movies"]] == ["Zero A.D."]

    def test_a_refresh_from_radarr_keeps_rows_and_order(self, world):
        world.build()
        before = world.stored()
        world.radarr.add_movie(1)
        refresh_weekly_data_from_radarr(world.radarr, world.tmp_path, True)
        after = world.stored()
        assert [(m["title"], m["regions"]) for m in after["movies"]] == [
            (m["title"], m["regions"]) for m in before["movies"]
        ]
        assert [m["radarr_title"] for m in after["movies"]] == [
            None,
            "Bad Day",
            None,
            None,
        ]
        assert after["region_status"] == before["region_status"]

    def test_a_refresh_joins_a_film_looked_up_later(self, world):
        """A week built without its lookups holds the film twice until then."""
        world.mojo.charts = {"": [bom(1, "Zero A.D.", "tt900"), bom(2, "Mal jour")]}
        world.build()
        stored = world.stored()
        assert [m["region"] for m in stored["movies"]] == ["", "", "XN", "XN", "XA"]
        stored["movies"][1].update(tmdb_id=1, imdb_id="tt1")
        world.path().write_text(json.dumps(stored))
        refresh_weekly_data_from_radarr(world.radarr, world.tmp_path, True)
        movies = world.stored()["movies"]
        assert [m["title"] for m in movies] == [
            "Zero A.D.",
            "Mal jour",
            "Holidaze",
            "Matchbox",
        ]
        assert movies[1]["regions"][1]["audience"]["count"] == 23_500_000


class TestAutoAdd:
    def test_a_second_run_adds_nothing(self, world):
        first = world.build(auto_add=True)
        assert first.added_movies == ["Zero A.D.", "Bad Day", "Holidaze", "Matchbox"]
        assert world.stored()["matched_movies"] == 4
        assert world.build(auto_add=True).added_movies == []
        assert len(world.radarr.added) == 4

    @pytest.mark.parametrize("in_library", [False, True])
    def test_a_film_on_three_charts_is_one_entry_added_once(self, world, in_library):
        """The cinema row has no IMDb id, but Radarr knows it by its other title."""
        world.mojo.charts = {"": [bom(3, "Mal jour")]}
        world.radarr.films[1]["also"] = "Mal jour"
        world.apple.lists = {W50: [("Bad Day", None)]}
        if in_library:
            world.radarr.add_movie(1)
            world.radarr.library[0].title = "Mal jour"
        world.build(auto_add=True)
        assert world.radarr.added.count("Bad Day") == 1
        [entry] = [m for m in world.stored()["movies"] if m["tmdb_id"] == 1]
        assert (entry["title"], entry["region"], entry["rank"]) == ("Mal jour", "", 3)
        assert [row["code"] for row in entry["regions"]] == ["", "XN", "XA"]
        assert entry["bom_imdb_id"] == "tt1"

    def test_the_minimum_gross_is_for_cinema_films(self, world):
        settings = cfg_utils.get_settings()
        settings.boxarr_features_auto_add_min_gross_enabled = True
        settings.boxarr_features_auto_add_min_gross = 50_000.0
        world.mojo.charts = {
            "": [
                bom(1, "Zero A.D.", "tt900", 49_000.0),  # cinema only
                bom(2, "Holidaze", "tt2", 100.0),  # and on Netflix
            ]
        }
        added = world.build(auto_add=True).added_movies
        assert added == ["Holidaze", "Bad Day", "Matchbox"]

    def test_the_other_filters_apply_to_streaming_films(self, world):
        settings = cfg_utils.get_settings()
        settings.boxarr_features_auto_add_genre_filter_enabled = True
        settings.boxarr_features_auto_add_genre_blacklist = ["Horror"]
        world.radarr.films[1]["genres"] = ["Horror"]
        assert "Bad Day" not in world.build(auto_add=True).added_movies

    def test_cinema_films_get_the_places_first(self, world):
        cfg_utils.get_settings().boxarr_features_auto_add_limit = 3
        world.mojo.charts = {"": [bom(8, "Zero A.D.", "tt900")]}
        # Netflix's second before Apple's first: they are lists of their own.
        assert world.build(auto_add=True).added_movies == [
            "Zero A.D.",
            "Bad Day",
            "Holidaze",
        ]

    def test_a_lookup_without_an_imdb_id_is_not_the_streaming_film(self, world):
        """The film is gone from Radarr's lookup; another of its title is left."""
        world.build()
        world.radarr.films[1] = film("Bad Day", 77, imdbId=None)
        world.netflix.error = LayoutChanged("other columns")  # keeps Bad Day's row
        world.build(auto_add=True)
        assert world.titles("XN") == ["Bad Day", "Holidaze"]
        assert "Bad Day" not in world.radarr.added

    def test_the_log_says_what_is_left(self, world, caplog):
        settings = cfg_utils.get_settings()
        settings.boxarr_features_auto_add_min_gross_enabled = True
        settings.boxarr_features_auto_add_min_gross = 50_000.0
        with caplog.at_level("INFO"):
            world.build(auto_add=True)
        assert "Auto-adding up to 10 of 4 unmatched movies" in caplog.text
        assert "minimum-gross filter not applied" not in caplog.text


class TestMissedList:
    """What a run makes up for the weeks before (see src.core.missed_lists)."""

    @pytest.fixture
    def run(self, world, monkeypatch):
        monkeypatch.setattr(
            scheduler_core,
            "StreamingLists",
            lambda radarr, today: StreamingLists(
                radarr, today, sources=[world.netflix.source, world.apple.source]
            ),
        )
        scheduler = BoxarrScheduler(
            boxoffice_service=world.mojo, radarr_service=world.radarr
        )

        def _run(today, *week):
            now = datetime.combine(today, datetime.min.time())
            scheduler._scheduler_now = lambda: now
            world.mojo.weeks = []
            return asyncio.run(scheduler.update_box_office(*week))

        cfg_utils.get_settings().boxarr_features_auto_add = True
        world.netflix.lists = {W50 - WEEK: [("Holidaze", 11_000_000)]}
        world.apple.lists = {}
        return _run

    def publish(self, world):
        """The lists of both weeks are out by the second run."""
        world.netflix.lists[W50] = [("Bad Day", 23_500_000)]
        world.netflix.lists[W50 + WEEK] = [("Matchbox", 15_000_000)]

    def test_a_late_list_is_read_on_the_next_run(self, world, run):
        assert run(WEDNESDAY)["added_movies"] == ["Zero A.D.", "Holidaze"]
        assert world.status("XN")["weekend_end"] == "2026-12-06"
        self.publish(world)

        results = run(WEDNESDAY + WEEK)

        assert world.titles("XN", 50) == ["Bad Day"]
        assert world.titles("XN", 51) == ["Matchbox"]
        assert results["added_movies"] == ["Matchbox", "Bad Day"]
        assert results["message"] == "Updated week 2026W51"
        [saved] = (world.tmp_path / "history").glob("2026W51_latest.json")
        assert json.loads(saved.read_text())["added_movies"] == ["Matchbox", "Bad Day"]
        # It is linked to the film just added.
        bad_day = next(m for m in world.stored(50)["movies"] if m["title"] == "Bad Day")
        assert bad_day["radarr_id"] and bad_day["tmdb_id"] == 1
        assert world.stored(50)["total_movies"] == 2
        assert world.stored(50)["matched_movies"] == 2
        # Nothing is missing any more.
        reads = len(world.netflix.reads)
        run(WEDNESDAY + WEEK)
        assert len(world.netflix.reads) == reads + 1

    def test_the_week_is_not_built_again(self, world, run):
        """Its cinema films and other lists stay, whatever is set by now."""
        settings = cfg_utils.get_settings()
        settings.boxarr_features_auto_add_limit = 2
        settings.boxarr_features_box_office_region = "domestic,DE"
        world.radarr.films += [film(f"Cinema {i}", 960 + i) for i in range(1, 6)]
        world.mojo.charts = {
            "": [bom(i, f"Cinema {i}", f"tt{960 + i}") for i in range(1, 6)],
            "DE": [bom(1, "Heimat", "tt970")],
        }
        world.apple.lists = {W50: [("Holidaze", None)]}
        run(WEDNESDAY)
        assert world.radarr.added == ["Cinema 1", "Cinema 2"]
        before = world.stored(50)
        # Since then: one of them deleted in Radarr, a region removed, a
        # smaller chart, and this week's own chart without any of the films.
        world.radarr.library = [
            m for m in world.radarr.library if m.title != "Cinema 1"
        ]
        settings.boxarr_features_box_office_region = "domestic"
        settings.boxarr_features_box_office_limit = 1
        settings.boxarr_features_auto_add_limit = 10
        world.mojo.charts = {"": [bom(1, "Zero A.D.", "tt900")]}
        world.apple.lists = {}
        self.publish(world)

        results = run(WEDNESDAY + WEEK)

        assert world.mojo.weeks == [51]
        assert results["added_movies"] == ["Zero A.D.", "Matchbox", "Bad Day"]
        after = world.stored(50)
        assert after["regions"] == before["regions"] == ["", "DE", "XN", "XA"]
        for code in ("", "DE", "XA"):
            assert world.titles(code) == [
                row["title"]
                for movie in sorted(
                    before["movies"],
                    key=lambda m: [
                        r["rank"] for r in m["regions"] if r["code"] == code
                    ],
                )
                for row in movie["regions"]
                if row["code"] == code
            ]
        assert [s for s in after["region_status"] if s["region"] != "XN"] == [
            s for s in before["region_status"] if s["region"] != "XN"
        ]
        assert after["generated_at"] == before["generated_at"]
        assert world.titles("XN") == ["Bad Day"]

    def test_a_film_seen_on_a_list_before_is_not_offered_again(self, world, run):
        """The user can have removed it from Radarr on purpose."""
        world.netflix.lists[W50] = [("Holidaze", 11_000_000), ("Bad Day", 10_500_000)]
        world.radarr.unanswered = {"Bad Day"}
        assert "Holidaze" in run(WEDNESDAY)["added_movies"]
        world.radarr.unanswered = set()
        world.radarr.library = []
        world.netflix.lists[W50 + WEEK] = [("Matchbox", 15_000_000)]
        added = run(WEDNESDAY + WEEK)["added_movies"]
        assert "Bad Day" in added
        assert "Holidaze" not in added
        assert world.titles("XN", 50) == ["Holidaze", "Bad Day"]

    def test_a_film_that_is_in_cinemas_too_keeps_its_place(self, world, run):
        world.mojo.charts = {
            "": [bom(1, "Zero A.D.", "tt900"), bom(2, "Bad Day", "tt1")]
        }
        run(WEDNESDAY)
        self.publish(world)
        run(WEDNESDAY + WEEK)
        assert [
            (m["title"], m["rank"], m["region"], [r["code"] for r in m["regions"]])
            for m in world.stored(50)["movies"]
        ] == [
            ("Zero A.D.", 1, "", [""]),
            ("Bad Day", 2, "", ["", "XN"]),
        ]

    @pytest.mark.parametrize("in_library", [False, True])
    def test_a_cinema_row_without_an_imdb_id_joins_the_same_film(
        self, world, run, in_library
    ):
        """As when a week is built: through Radarr or TMDB."""
        cfg_utils.get_settings().boxarr_features_auto_add = False
        if in_library:
            world.radarr.add_movie(1)
        world.mojo.charts = {"": [bom(1, "Zero A.D.", "tt900"), bom(2, "Bad Day")]}
        run(WEDNESDAY)
        self.publish(world)
        run(WEDNESDAY + WEEK)
        [bad_day] = [m for m in world.stored(50)["movies"] if m["title"] == "Bad Day"]
        assert [r["code"] for r in bad_day["regions"]] == ["", "XN"]
        assert (bad_day["region"], bad_day["bom_imdb_id"]) == ("", "tt1")
        assert world.stored(50)["total_movies"] == 2

    @pytest.mark.parametrize(
        "cinema_id, library_id, films",
        [(None, "tt1", 1), (None, None, 2), ("tt5", "tt1", 2)],
    )
    def test_a_radarr_link_alone_joins_only_a_sure_film(
        self, cinema_id, library_id, films
    ):
        def entry(code, bom_imdb_id):
            return {
                "title": "The Beast",
                "rank": 1,
                "region": code,
                "regions": [{"code": code, "rank": 1, "title": "The Beast"}],
                "bom_imdb_id": bom_imdb_id,
                "imdb_id": library_id,
                "radarr_id": 7,
            }

        data = {
            "regions": ["", "XN"],
            "region_status": [{"region": ""}, {"region": "XN", "status": "error"}],
            "movies": [entry("", cinema_id)],
        }
        replace_streaming_list(data, {"region": "XN"}, [entry("XN", "tt1")])
        assert data["total_movies"] == data["matched_movies"] == films
        assert data["region_status"] == [{"region": ""}, {"region": "XN"}]

    def test_a_cinema_film_left_out_there_is_offered(self, world, run):
        """This week's chart does not count as a list: its film was too small."""
        settings = cfg_utils.get_settings()
        settings.boxarr_features_auto_add_min_gross_enabled = True
        settings.boxarr_features_auto_add_min_gross = 50_000.0
        run(WEDNESDAY)
        self.publish(world)
        world.mojo.charts = {"": [bom(1, "Bad Day", "tt1", gross=9_000.0)]}
        world.netflix.lists[W50].append(("Holidaze", 11_000_000))
        assert run(WEDNESDAY + WEEK)["added_movies"] == ["Matchbox", "Bad Day"]

    @pytest.mark.parametrize("why", ["not in the file", "not looked up"])
    def test_a_list_that_cannot_be_had_leaves_the_week(self, world, run, why, caplog):
        run(WEDNESDAY)
        self.publish(world)
        if why == "not in the file":
            del world.netflix.lists[W50]
        else:
            world.radarr.unanswered = {"Bad Day"}
        before = world.stored(50)
        assert run(WEDNESDAY + WEEK)["success"] is True
        assert world.stored(50)["region_status"] == before["region_status"]
        assert world.titles("XN", 50) == ["Holidaze"]
        assert "2026W50 still misses the Netflix list to 2026-12-13" in caplog.text

    def test_a_film_named_before_stays_when_its_search_fails_now(self, world, run):
        self.publish(world)
        world.netflix.lists[W50].append(("Holidaze", 11_500_000))
        world.radarr.unanswered = {"Bad Day"}
        run(WEDNESDAY)
        world.radarr.unanswered = {"Holidaze"}
        run(WEDNESDAY + WEEK)
        assert world.titles("XN", 50) == ["Bad Day", "Holidaze"]
        assert "unchecked" not in world.status("XN", 50)

    def test_a_film_on_two_missed_lists_is_added_once(self, world, run):
        run(WEDNESDAY - WEEK)
        world.netflix.error = LayoutChanged("other columns")
        run(WEDNESDAY)
        run(WEDNESDAY + WEEK)
        world.netflix.error = None
        self.publish(world)
        world.netflix.lists[W50 + WEEK] = [("Bad Day", 15_000_000)]
        world.netflix.lists[W50 + 2 * WEEK] = [("Matchbox", 15_000_000)]
        run(WEDNESDAY + 2 * WEEK)
        assert world.titles("XN", 50) == world.titles("XN", 51) == ["Bad Day"]
        assert world.radarr.added.count("Bad Day") == 1

    @pytest.mark.parametrize("status", ["error", "stale"])
    def test_a_failed_list_is_read_on_the_next_run(self, world, run, status):
        self.publish(world)
        if status == "stale":
            run(WEDNESDAY)  # its rows are kept below, dated no week behind
        world.netflix.error = LayoutChanged("other columns")
        run(WEDNESDAY)
        assert world.status("XN")["status"] == status
        world.netflix.error = None
        run(WEDNESDAY + WEEK)
        assert world.status("XN", 50)["status"] == "ok"
        assert world.titles("XN", 50) == ["Bad Day"]
        assert world.radarr.added.count("Bad Day") == 1

    def test_a_film_that_was_not_looked_up_is_added_on_the_next_run(self, world, run):
        self.publish(world)
        world.netflix.lists[W50].append(("Holidaze", 11_500_000))
        world.radarr.unanswered = {"Bad Day"}
        assert "Bad Day" not in run(WEDNESDAY)["added_movies"]
        assert world.status("XN")["unchecked"] == 1
        world.radarr.unanswered = set()
        assert "Bad Day" in run(WEDNESDAY + WEEK)["added_movies"]
        assert "unchecked" not in world.status("XN", 50)

    def test_while_the_list_still_fails_nothing_changes(self, world, run):
        world.netflix.error = LayoutChanged("other columns")
        run(WEDNESDAY)
        before = world.path(50).read_bytes()
        run(WEDNESDAY + WEEK)
        assert world.path(50).read_bytes() == before

    @pytest.mark.parametrize("weeks_down, filled", [(1, 1), (3, 3), (6, 4)])
    def test_every_week_of_an_outage_is_made_up_for(
        self, world, run, weeks_down, filled
    ):
        """Up to four of them: Netflix's file still has the lists."""
        world.radarr.films += [film(f"Hit {i}", 700 + i) for i in range(weeks_down)]
        start = WEDNESDAY - weeks_down * WEEK
        run(start - WEEK)
        world.netflix.error = LayoutChanged("other columns")
        for back in range(weeks_down):
            run(start + back * WEEK)
        world.netflix.error = None
        sundays = [W50 - (weeks_down - back) * WEEK for back in range(weeks_down)]
        for back, sunday in enumerate(sundays):
            world.netflix.lists[sunday] = [(f"Hit {back}", 12_000_000)]
        world.netflix.lists[W50] = [("Matchbox", 15_000_000)]
        for radarr_film in world.radarr.films:
            radarr_film["digitalRelease"] = "2026-10-25T00:00:00Z"
        added = run(WEDNESDAY)["added_movies"]
        hits = [f"Hit {back}" for back in range(weeks_down)][-filled:]
        # The newest week comes first.
        assert added == ["Matchbox", *reversed(hits)]
        for back, sunday in enumerate(sundays):
            week = sunday.isocalendar()[1]
            found = weeks_down - back <= filled
            assert world.status("XN", week)["status"] == ("ok" if found else "error")
            assert world.titles("XN", week) == ([f"Hit {back}"] if found else [])

    @pytest.mark.parametrize("limit, added", [(1, 1), (2, 2)])
    def test_the_whole_run_shares_the_limit(self, world, run, limit, added):
        cfg_utils.get_settings().boxarr_features_auto_add = False
        run(WEDNESDAY)
        assert world.radarr.added == []
        self.publish(world)
        cfg_utils.get_settings().boxarr_features_auto_add = True
        cfg_utils.get_settings().boxarr_features_auto_add_limit = limit
        world.mojo.charts = {"": [bom(1, "Unknown to TMDB")]}
        results = run(WEDNESDAY + WEEK)
        assert results["added_movies"] == ["Matchbox", "Bad Day"][:added]
        assert len(world.radarr.added) == added
        assert world.titles("XN", 50) == ["Bad Day"]

    def test_with_auto_add_off_nothing_is_added(self, world, run):
        cfg_utils.get_settings().boxarr_features_auto_add = False
        run(WEDNESDAY)
        self.publish(world)
        run(WEDNESDAY + WEEK)
        assert world.radarr.added == []
        assert world.titles("XN", 50) == ["Bad Day"]

    MONDAY = WEDNESDAY - timedelta(days=2)

    def netflix_for(self, world, *weeks):
        """One film a week, Hit 0 on the list to 13 December."""
        world.radarr.films += [
            film(f"Hit {i}", 700 + i, digitalRelease="2026-11-10T00:00:00Z")
            for i in weeks
        ]
        world.netflix.lists.update(
            {W50 + i * WEEK: [(f"Hit {i}", 12_000_000)] for i in weeks}
        )

    def test_a_monday_run_is_one_list_behind_and_misses_none(self, world, run):
        self.netflix_for(world, -1, 0, 1, 2)
        lists = world.netflix.lists
        for week in range(4):
            # Each Monday, the newest list is that of the week before.
            sunday = W50 + week * WEEK
            world.netflix.lists = {e: rows for e, rows in lists.items() if e < sunday}
            world.netflix.reads = []
            run(self.MONDAY + week * WEEK)
            assert world.netflix.reads == [sunday]
            assert world.titles("XN", sunday.isocalendar()[1]) == [f"Hit {week - 1}"]

    def test_a_failure_on_a_monday_keeps_each_list_on_one_page(self, world, run):
        """By the next Monday two newer lists are out: one of them is that run's."""
        self.netflix_for(world, -1, 0, 1)
        lists = world.netflix.lists
        world.netflix.lists = {e: rows for e, rows in lists.items() if e < W50}
        run(self.MONDAY)
        world.netflix.error = OSError("no route")
        run(self.MONDAY + WEEK)
        world.netflix.error = None
        world.netflix.lists = lists
        added = run(self.MONDAY + 2 * WEEK)["added_movies"]
        assert [world.titles("XN", week) for week in (50, 51, 52)] == [
            ["Hit -1"],
            ["Hit 0"],
            ["Hit 1"],
        ]
        assert added == ["Hit 1", "Hit 0"]

    def test_a_week_with_a_newer_list_keeps_it(self, world, run):
        """Someone behind every week pressed Regenerate on the week before."""
        self.netflix_for(world, -1, 0, 1)
        lists = world.netflix.lists
        world.netflix.lists = {e: rows for e, rows in lists.items() if e < W50}
        run(self.MONDAY)
        world.netflix.lists = {e: rows for e, rows in lists.items() if e <= W50}
        world.build(today=self.MONDAY + WEEK)
        assert world.titles("XN", 50) == ["Hit 0"]
        run(self.MONDAY + WEEK)
        assert world.titles("XN", 50) == ["Hit 0"]

    def test_the_first_run_of_a_year_looks_at_the_last_week_of_the_old_one(
        self, world, run
    ):
        run(date(2026, 12, 30))  # builds 2026W52
        world.netflix.lists[date(2026, 12, 27)] = [("Bad Day", 23_500_000)]
        world.netflix.lists[date(2027, 1, 3)] = [("Matchbox", 15_000_000)]
        run(date(2027, 1, 6))
        assert world.mojo.weeks == [53]
        assert world.titles("XN", 52) == ["Bad Day"]
        assert world.titles("XN", 53) == ["Matchbox"]

    @pytest.mark.parametrize("before", ["none", "legacy", "without lists"])
    def test_a_week_without_the_list_is_left_alone(self, world, run, before):
        """Streaming hits were turned on after it was built."""
        if before == "legacy":
            world.path().parent.mkdir(parents=True)
            world.path().write_text('{"year": 2026, "week": 50, "movies": []}')
        elif before == "without lists":
            world.build(streaming=None)
        films = world.stored()["movies"] if before != "none" else []
        self.publish(world)
        run(WEDNESDAY + WEEK)
        assert world.path().exists() is (before != "none")
        if films:
            assert [m["title"] for m in world.stored()["movies"]] == ["Zero A.D."]
            assert world.stored()["regions"] == [""]

    def test_a_chosen_week_is_built_alone(self, world, run):
        run(WEDNESDAY)
        before = world.titles("XN", 50)
        self.publish(world)
        run(WEDNESDAY + WEEK, 2026, 51)
        assert world.titles("XN", 50) == before

    def test_with_the_setting_off_nothing_is_read(self, world, run):
        run(WEDNESDAY)
        self.publish(world)
        cfg_utils.get_settings().boxarr_features_streaming_hits = False
        reads = len(world.netflix.reads)
        results = run(WEDNESDAY + WEEK)
        assert len(world.netflix.reads) == reads
        assert [s["region"] for s in results["region_status"]] == [""]

    def test_a_failure_there_does_not_fail_the_run(
        self, world, run, caplog, monkeypatch
    ):
        """And a film it added to Radarr before is still named."""
        run(WEDNESDAY)
        self.publish(world)
        write = WeeklyDataGenerator.write_weekly_data

        def only_this_week(self, metadata):
            if metadata["week"] == 50:
                raise OSError("disk full")
            return write(self, metadata)

        monkeypatch.setattr(WeeklyDataGenerator, "write_weekly_data", only_this_week)
        results = run(WEDNESDAY + WEEK)
        assert (results["success"], results["partial"]) == (True, False)
        assert results["added_movies"] == ["Matchbox", "Bad Day"]
        assert world.titles("XN", 50) == ["Holidaze"]
        assert "Could not give 2026W50 the Netflix list" in caplog.text
        assert "disk full" in caplog.text


class TestRecentDownloads:
    """Filling many past weeks is one StreamingLists per week."""

    @pytest.fixture
    def site(self, monkeypatch):
        calls = []

        def http_get(url):
            calls.append(url)
            return f"copy {len(calls)}"

        clock = {"now": 1000.0}
        monkeypatch.setattr(download, "http_get", http_get)
        monkeypatch.setattr(download.time, "monotonic", lambda: clock["now"])
        return calls, clock

    def test_a_recent_page_is_not_downloaded_again(self, site):
        calls, clock = site
        assert download.recent_get("a") == download.recent_get("a") == "copy 1"
        assert download.recent_get("b") == "copy 2"
        clock["now"] += download.KEEP_SECONDS + 1
        assert download.recent_get("a") == "copy 3"
        assert calls == ["a", "b", "a"]

    @pytest.mark.parametrize("attempt", [1, 2])
    def test_one_test_does_not_see_anothers_pages(self, site, attempt):
        assert download.recent_get("a") == "copy 1"

    def test_a_failed_download_is_tried_again(self, monkeypatch):
        answers = [OSError("no route"), "page"]

        def http_get(url):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        monkeypatch.setattr(download, "http_get", http_get)
        with pytest.raises(OSError):
            download.recent_get("a")
        assert download.recent_get("a") == "page"

    def read(self, world):
        lists = StreamingLists(world.radarr, WEDNESDAY, sources=[netflix.SOURCE])
        return lists.read(2026, 50, latest=True)[0]

    @pytest.fixture
    def netflix_site(self, monkeypatch):
        """Netflix's address, answering with ``pages`` one after the other."""
        calls, pages = [], []

        def http_get(url):
            calls.append(url)
            return pages.pop(0)

        monkeypatch.setattr(download, "http_get", http_get)
        return calls, pages

    def test_the_lists_use_it_unless_given_a_download(self, world, netflix_site):
        calls, pages = netflix_site
        pages.append((FIXTURES / "netflix_weeks.tsv").read_text())
        for _ in range(3):
            assert self.read(world).weekend_end == "2026-12-13"
        assert calls == [netflix.URL]

    def test_a_page_that_was_no_list_is_not_kept(self, world, netflix_site):
        """A bot check can answer once; pressing Regenerate has to help."""
        calls, pages = netflix_site
        pages += ["Are you a robot?", (FIXTURES / "netflix_weeks.tsv").read_text()]
        assert self.read(world).weekend_end is None
        assert self.read(world).weekend_end == "2026-12-13"
        assert calls == [netflix.URL] * 2
