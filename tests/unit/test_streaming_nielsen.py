"""Tests for reading Nielsen's US Top 10 of streaming films.

The pages are Nielsen's own, cut down to the tab with the films (and, in the
newest one, its neighbour) and without their styling. The lookups are a real
Radarr's answers (7.1.2, December 2026).
"""

import json
from datetime import date
from pathlib import Path

import pytest

from src.core.region_charts import STATUS_ERROR, STATUS_NO_DATA, STATUS_OK
from src.core.streaming import SOURCES, StreamingLists, nielsen
from src.core.streaming.base import LayoutChanged

FIXTURES = Path(__file__).parent.parent / "fixtures" / "streaming"
LOOKUP = json.loads(
    (FIXTURES / "radarr_lookup_nielsen.json").read_text(encoding="utf-8")
)
TODAY = date(2026, 12, 22)


def page(week="2026-12-06"):
    return (FIXTURES / f"nielsen_{week}.html").read_text(encoding="utf-8")


def read(text):
    return nielsen.read(lambda url: text, date(2026, 12, 20), TODAY)


def changed(old, new, week="2026-12-06"):
    """The page with one thing different in it."""
    text = page(week)
    assert text.count(old) == 1
    return text.replace(old, new)


def row(rank):
    """One row of the newest film list, as it is on the page."""
    films = page().split('<table id="num4">')[1]
    return films.split("<tr>")[rank + 1].split("</tr>")[0]


class FakeRadarr:
    def __init__(self):
        self.searches = []

    def search_movie(self, term):
        self.searches.append(term)
        return LOOKUP[term]


class TestTheList:
    def test_reads_the_films_outside_netflix(self):
        chart = read(page())
        assert (chart.start, chart.end) == (date(2026, 11, 30), date(2026, 12, 6))
        assert [
            (e.rank, e.titles, e.audience, e.services, e.year) for e in chart.entries
        ] == [
            (1, ("The Man with the Bag",), 1_150_000_000, ("Prime Video",), None),
            (4, ("Home Alone",), 542_000_000, ("Disney+",), None),
            (6, ("Elf",), 396_000_000, ("HBO Max",), None),
            (
                7,
                ("Home Alone 2: Lost in New York",),
                347_000_000,
                ("Disney+",),
                None,
            ),
            (9, ("How the Grinch Stole Christmas",), 295_000_000, ("Peacock",), None),
        ]

    def test_only_a_film_on_netflix_alone_is_left_out(self):
        """One that is also on another service stays, even on a free one."""
        services = {e.titles[0]: e.services for e in read(page("2026-08-09")).entries}
        assert services["Minions"] == ("Netflix", "Peacock")
        assert "The Last House" not in services
        older = {e.titles[0]: e.services for e in read(page("2025-11-16")).entries}
        assert older["The Marksman"] == ("Netflix", "Pluto TV")

    def test_a_printed_year_is_not_part_of_the_title(self):
        entry = read(page("2025-11-16")).entries[-1]
        assert (entry.rank, entry.titles, entry.year) == (
            9,
            ("How the Grinch Stole Christmas",),
            2000,
        )

    def test_services_split_by_a_slash(self):
        text = page("2026-10-18")
        assert "HBO Max / Hulu / Peacock" in text
        services = {e.titles[0]: e.services for e in read(text).entries}
        assert services["Coraline"] == ("HBO Max", "Hulu", "Peacock")
        assert services["Matchbox: The Movie"] == ("Apple TV",)

    def test_a_week_over_new_year(self):
        chart = read(page("2026-01-04"))
        assert (chart.start, chart.end) == (date(2025, 12, 29), date(2026, 1, 4))

    def test_invisible_characters_are_not_part_of_the_title(self):
        """Nielsen printed 'Jumanji: Welcome to the Jungl\\u202ae' for two weeks."""
        chart = read(changed("The Man with the Bag", "The Man with the Ba\u202ag"))
        assert chart.entries[0].titles == ("The Man with the Bag",)


class TestAnotherPage:
    """Whatever Nielsen changes, the answer is a failure and never a wrong list."""

    @pytest.mark.parametrize(
        "old, new",
        [
            # Another list, or none.
            ('<table id="num4">', '<table id="num16">'),
            (">Movies<", ">Original<"),
            ('aria-controls="tab-3" role="tab"', 'aria-controls="tab-9" role="tab"'),
            # Dates.
            ('num4 = "Nov. 30 - Dec. 06, 2026"', 'num4 = ""'),
            ('num4 = "Nov. 30 - Dec. 06, 2026"', 'num4 = "Dec. 06, 2026"'),
            ('num4 = "Nov. 30 - Dec. 06, 2026"', 'num4 = "Nov. 29 - Dec. 05, 2026"'),
            ('num4 = "Nov. 30 - Dec. 06, 2026"', 'num4 = "Nov. 30 - Dec. 06, 2025"'),
            ('num4 = "Nov. 30 - Dec. 06, 2026"', 'num4 = "Nov. 23 - Dec. 06, 2026"'),
            ('num4 = "Nov. 30 - Dec. 06, 2026"', 'num4 = "Nov. 25 - Nov. 31, 2026"'),
            ('num4 = "Nov. 30 - Dec. 06, 2026"', 'num4 = "Nov. 30 - Dez. 06, 2026"'),
            ('chartdate_num4 = "', 'chartdate_num3 = "'),
            # Places.
            (row(10), row(9)),
            (f"<tr>{row(10)}</tr>", ""),
            (f"<tr>{row(2)}</tr>", ""),
            (f"<tr>{row(10)}</tr>", f"<tr>{row(10)}</tr><tr>{row(10)}</tr>"),
            ("<div>10</div></td><td><div><div>280", "<div>=9</div></td><td>280"),
            # Cells, of a Netflix film too.
            ("<td>The Man with the Bag</td>", "<td></td>"),
            ("<td>The Man with the Bag</td>", "<td>\u202a\xa0</td>"),
            ("<td>The Man with the Bag</td>", ""),
            ("<td>The Mosquito Bowl</td>", "<td> </td>"),
            ("1,150</div></div></td><td>Prime Video", "1,150</div></div></td><td>"),
            ("1,150</div></div></td><td>Prime Video", "1,150</td><td>Prime Video |"),
            ("The Mosquito Bowl</td>", "The Mosquito Bowl</td><td>10</td>"),
            ("1,150</div></div></td><td>Prime Video", "1,150</td><td>279</td><td>Hulu"),
            # Numbers.
            ("<div>1,150</div>", ""),
            ("<div>1,150</div>", "<div>1.15</div>"),
            ("<div>1,150</div>", "<div>1.150</div>"),
            ("<div>1,150</div>", "<div>1,15</div>"),
            ("<div>1,150</div>", "<div>1,150M</div>"),
            ("<div>1,150</div>", "<div>1,150,000,000</div>"),
            ("<div>280</div></div><div>280</div>", "<div>9</div></div>"),
            (
                "<div>280</div></div><div>280</div>",
                "<div>280</div></div><div>279</div>",
            ),
            # Rows moved and then numbered again: the minutes no longer fall.
            ("<div>860</div>", "<div>541</div>"),
        ],
    )
    def test_a_changed_page_fails(self, old, new):
        text = changed(old, new)
        with pytest.raises(LayoutChanged, match="^Nielsen's "):
            read(text)

    @pytest.mark.parametrize(
        "name",
        ["Program Name", "Rank", "Minutes (Millions)", "Streaming Provider(s)"],
    )
    def test_a_renamed_column_fails(self, name):
        before, films = page().split('<table id="num4">')
        assert name in films
        films = films.replace(name, "Hours (Millions)")
        with pytest.raises(LayoutChanged, match="other columns"):
            read(f'{before}<table id="num4">{films}')

    def test_the_series_in_place_of_the_films_fail(self):
        series = page().split('<table id="num3">')[1].split("</table>")[0]
        before, films = page().split('<table id="num4">')
        after = films.split("</table>")[1]
        with pytest.raises(LayoutChanged, match="other columns"):
            read(f'{before}<table id="num4">{series}</table>{after}')

    def test_the_date_of_another_list_is_not_taken(self):
        """Every list has its dates on the page; a missing one stays missing."""
        dates = 'var chartdate_num4 = "Nov. 30 - Dec. 06, 2026"; '
        with pytest.raises(LayoutChanged, match="no dates"):
            read(changed(dates, ""))
        elsewhere = changed(dates, "") + f"<script>{dates}</script>"
        with pytest.raises(LayoutChanged, match="no dates"):
            read(elsewhere)

    def test_a_page_cut_short_fails(self):
        text = page()
        end = text.index('";', text.index("chartdate_num4"))
        for length in [*range(0, end, 25), end]:
            with pytest.raises(LayoutChanged):
                read(text[:length])
        # The dates come after the whole table. Newer Pythons also read a script
        # that is not closed, older ones leave it out.
        closed = text.index("</script>", end) + len("</script>")
        assert read(text[:closed]) == read(text)
        for length in range(end + 1, closed):
            try:
                assert read(text[:length]) == read(text)
            except LayoutChanged:
                pass

    @pytest.mark.parametrize(
        "text",
        ["", "{}", "<!DOCTYPE html><html><title>Just a moment...</title></html>"],
    )
    def test_no_page_at_all_fails(self, text):
        with pytest.raises(LayoutChanged, match="no film list"):
            read(text)

    def test_the_failure_reaches_the_week(self):
        text = changed(">Movies<", ">Original<")
        lists = StreamingLists(
            FakeRadarr(), TODAY, sources=[nielsen.SOURCE], get=lambda url: text
        )
        fetch = lists.read(2026, 51, latest=True)[0]
        assert (fetch.status, fetch.movies) == (STATUS_ERROR, [])
        assert fetch.error == "Nielsen's page has no film list"


class TestTheWeek:
    def fetch(self, week, iso_week, radarr=None):
        lists = StreamingLists(
            radarr or FakeRadarr(),
            TODAY,
            sources=[nielsen.SOURCE],
            get=lambda url: page(week),
        )
        return lists.read(*iso_week, latest=True)[0]

    def test_names_the_new_films(self):
        """Among them one on Peacock, which no other source covers."""
        radarr = FakeRadarr()
        fetch = self.fetch("2026-08-09", (2026, 34), radarr)
        assert fetch.status == STATUS_OK
        assert len(radarr.searches) == fetch.listed == 7
        assert [
            (m.rank, m.title, m.imdb_id, m.audience["services"]) for m in fetch.movies
        ] == [
            (2, "The Super Mario Galaxy Movie", "tt28650488", ["Peacock"]),
            (3, "Masters of the Universe", "tt0427340", ["Prime Video"]),
            (4, "The Devil Wears Prada 2", "tt33612209", ["Disney+", "Hulu"]),
        ]
        assert fetch.movies[0].region == "XU"
        assert fetch.movies[0].audience == {
            "count": 565_000_000,
            "unit": "minutes",
            "services": ["Peacock"],
        }

    def test_leaves_out_the_old_ones(self):
        """The Marksman and the Grinch of 2000 among them."""
        fetch = self.fetch("2025-11-16", (2025, 47))
        assert [(m.title, m.imdb_id) for m in fetch.movies] == [
            ("Playdate", "tt31425731"),
            ("Freakier Friday", "tt31956415"),
            ("The Fantastic Four: First Steps", "tt10676052"),
        ]

    @pytest.mark.parametrize(
        "week, status",
        [(32, STATUS_OK), (34, STATUS_OK), (37, STATUS_OK), (38, STATUS_ERROR)],
    )
    def test_the_weeks_nielsen_skipped(self, week, status):
        """The list to August 9 stayed up until September 17, 2026: week 38."""
        fetch = self.fetch("2026-08-09", (2026, week))
        assert (fetch.status, fetch.weekend_end) == (status, "2026-08-09")
        assert bool(fetch.movies) is (status == STATUS_OK)

    def test_comes_last_and_only_for_the_newest_week(self):
        assert SOURCES[-1] is nielsen.SOURCE
        lists = StreamingLists(
            FakeRadarr(), TODAY, sources=[nielsen.SOURCE], get=lambda url: page()
        )
        assert lists.read(2026, 49, latest=False) == []
