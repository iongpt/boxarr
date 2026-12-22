"""Tests for reading Apple TV's "Top 10 Movies".

The pages are cut from Apple's own, down to its two charts: US ones of 16 April,
19 October and 22 December 2026, and the German one of 22 December. The lookups
are a real Radarr's answers (7.1.2, December 2026).
"""

import json
import time
from datetime import date
from pathlib import Path

import pytest

from src.core.region_charts import STATUS_ERROR, STATUS_OK
from src.core.streaming import SOURCES, StreamingLists, apple, netflix
from src.core.streaming.base import LayoutChanged

FIXTURES = Path(__file__).parent.parent / "fixtures" / "streaming"
APRIL, OCTOBER, DECEMBER, GERMAN = [
    (FIXTURES / f"apple_{name}.html").read_text(encoding="utf-8")
    for name in ("20260416", "20261019", "20261222", "20261222_de")
]
LOOKUP = json.loads((FIXTURES / "radarr_lookup_apple.json").read_text(encoding="utf-8"))
TODAY = date(2026, 10, 19)


class FakeRadarr:
    def search_movie(self, term):
        return LOOKUP[term]


def read(page):
    return apple.read(lambda url: page, date(2026, 10, 18), TODAY)


def titles(page):
    return [entry.titles[0] for entry in read(page).entries]


def with_items(change, page=OCTOBER):
    """The page after ``change`` was applied to the film list's items."""
    start, end = page.index('{"data":['), page.index("</script>")
    data = json.loads(page[start:end])
    shelf = data["data"][1]["data"]["shelves"][1]
    assert shelf["id"].startswith("uts.col.ChartsMovies.")
    shelf["items"] = change(shelf["items"])
    return page[:start] + json.dumps(data) + page[end:]


def with_item(place, **changes):
    """The page after one item of the film list was changed."""

    def change(items):
        items[place - 1].update(changes)
        return items

    return with_items(change)


class TestAppleTVPage:
    def test_reads_the_top_five_as_of_today(self):
        chart = read(OCTOBER)
        assert (chart.start, chart.end) == (None, TODAY)
        assert [(e.rank, e.titles) for e in chart.entries] == [
            (1, ("Tenzing",)),
            (2, ("It\u2019s the Great Pumpkin, Charlie Brown",)),
            (3, ("Matchbox The Movie",)),
            (4, ("The Last First: Winter K2",)),
            (5, ("Mayday",)),
        ]

    def test_asks_for_the_us_page(self):
        urls = []
        apple.read(lambda url: urls.append(url) or OCTOBER, TODAY, TODAY)
        assert urls == ["https://tv.apple.com/us/channel/apple-tv/tvs.sbd.4000"]

    def test_places_may_be_numbers_or_text(self):
        assert '"ordinal": 1}' in APRIL and '"ordinal": "1"}' in OCTOBER
        assert titles(APRIL)[:2] == ["Outcome", "F1 The Movie"]

    def test_apples_places_count_and_not_the_order_on_the_page(self):
        """As text, place 10 would come before place 2."""
        page = with_items(lambda items: items[::-1])
        assert page != OCTOBER
        assert titles(page) == titles(OCTOBER)

    def test_the_heading_may_have_another_kind_of_space(self):
        """Apple's British page has one already."""
        page = OCTOBER.replace("Top 10 Movies", "Top\u00a010 Movies")
        assert page != OCTOBER
        assert titles(page) == titles(OCTOBER)

    def test_another_countrys_page_fails(self):
        with pytest.raises(LayoutChanged, match="no US film list"):
            read(GERMAN)
        # In a country that speaks English only the storefront differs.
        with pytest.raises(LayoutChanged, match="no US film list"):
            read(GERMAN.replace("Top 10: Filme", "Top 10 Movies"))

    def test_the_us_page_in_another_language_fails(self):
        with pytest.raises(LayoutChanged, match="no US film list"):
            read(GERMAN.replace('"storefront": "de"', '"storefront": "us"'))

    @pytest.mark.parametrize(
        "old, new",
        [
            ('id="serialized-server-data"', 'id="server-data"'),
            ('{"data":[', '{"pages":['),
            ('"storefront": "us"', '"country": "us"'),
            ('"shelves"', '"rows"'),
            ("uts.col.ChartsMovies.tvs", "uts.col.NewMovies.tvs"),
            ('"Top 10 Movies"', '"Top 10 Movies for Kids"'),
            ('"items"', '"lockups"'),
            ('"ordinal"', '"rank"'),
            ('"type"', '"kind"'),
            ('"title": "Tenzing"', '"name": "Tenzing"'),
            ("]}}\n]}", "]}}\n"),
        ],
    )
    def test_a_changed_page_fails(self, old, new):
        assert old in OCTOBER
        with pytest.raises(LayoutChanged):
            read(OCTOBER.replace(old, new))

    def test_a_broken_page_takes_no_time(self):
        """Many opened scripts took minutes, and no other update can run then."""
        opened = '<script id="serialized-server-data">' * 100_000
        started = time.perf_counter()
        with pytest.raises((LayoutChanged, ValueError)):
            read(opened)
        assert time.perf_counter() - started < 5

    def test_tv_shows_in_place_of_the_films_fail(self):
        page = (
            OCTOBER.replace("ChartsMovies", "ChartsOther")
            .replace("ChartsShows", "ChartsMovies")
            .replace("Top 10 TV Shows", "Top 10 Movies")
        )
        with pytest.raises(LayoutChanged, match="no complete film list"):
            read(page)

    @pytest.mark.parametrize(
        "place, changes",
        [
            (1, {"type": "Show"}),
            (10, {"type": "Show"}),
            (3, {"type": None}),
            (3, {"title": ""}),
            (3, {"title": " "}),
            (3, {"title": None}),
            (3, {"ordinal": "4"}),
            (3, {"ordinal": None}),
            (3, {"ordinal": "11"}),
            (10, {"ordinal": "1"}),
            (1, {"ordinal": "0"}),
        ],
    )
    def test_one_wrong_item_fails_the_list(self, place, changes):
        with pytest.raises(LayoutChanged):
            read(with_item(place, **changes))

    @pytest.mark.parametrize("missing", [0, 4, 8])
    def test_a_missing_item_fails(self, missing):
        with pytest.raises(LayoutChanged):
            read(with_items(lambda items: items[:missing] + items[missing + 1 :]))

    @pytest.mark.parametrize("count, fine", [(0, False), (4, False), (5, True)])
    def test_a_list_needs_five_films(self, count, fine):
        page = with_items(lambda items: items[:count])
        if fine:
            assert titles(page) == titles(OCTOBER)
        else:
            with pytest.raises(LayoutChanged, match="no complete film list"):
                read(page)

    @pytest.mark.parametrize(
        "page",
        [
            "",
            "<!DOCTYPE html><html><title>Service Unavailable</title></html>",
            OCTOBER[: OCTOBER.index("Mayday")],
            with_items(lambda items: None),
            with_items(lambda items: [None] * 10),
        ],
    )
    def test_no_list_at_all_fails(self, page):
        with pytest.raises(LayoutChanged):
            read(page)


class TestAppleTVFilms:
    def read(self, page, today):
        lists = StreamingLists(
            FakeRadarr(), today, sources=[apple.SOURCE], get=lambda url: page
        )
        year, week, _ = today.isocalendar()
        return lists.read(year, week, latest=True)[0]

    def test_new_films_are_named(self):
        fetch = self.read(OCTOBER, date(2026, 10, 19))
        assert fetch.status == STATUS_OK
        assert [(m.rank, m.title, m.imdb_id) for m in fetch.movies] == [
            (1, "Tenzing", "tt6262770"),
            (3, "Matchbox The Movie", "tt28498219"),
            (4, "The Last First: Winter K2", "tt39150288"),
            (5, "Mayday", "tt28014327"),
        ]
        assert {m.region for m in fetch.movies} == {"XA"}
        # Apple gives an order only.
        assert all(m.audience is None for m in fetch.movies)

    def test_only_the_new_film_among_old_ones(self):
        fetch = self.read(APRIL, date(2026, 4, 16))
        assert [(m.title, m.imdb_id) for m in fetch.movies] == [
            ("Outcome", "tt23724682")
        ]

    def test_old_films_and_specials_are_nothing_new(self):
        """The Fraggle Rock special came out 19 days before, but runs 35 minutes."""
        fetch = self.read(DECEMBER, date(2026, 12, 22))
        assert "Fraggle Rock: A Holiday Gift" in titles(DECEMBER)
        assert (fetch.status, fetch.movies, fetch.listed) == (STATUS_OK, [], 5)
        assert fetch.error is None
        assert (fetch.weekend_start, fetch.weekend_end) == (None, "2026-12-22")

    def test_a_page_it_cannot_read_is_an_error(self):
        fetch = self.read(GERMAN, date(2026, 12, 22))
        assert (fetch.status, fetch.movies) == (STATUS_ERROR, [])
        assert fetch.error == "Apple TV's page has no US film list"
        assert fetch.failed_at is None

    def test_the_source(self):
        source = apple.SOURCE
        assert (source.code, source.name, source.unit) == ("XA", "Apple TV", None)
        assert not source.has_history
        assert SOURCES.index(netflix.SOURCE) < SOURCES.index(source)
