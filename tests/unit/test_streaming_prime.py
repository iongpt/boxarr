"""Tests for reading Amazon's weekly Top 10 of Prime Original films.

The pages are cut from Amazon's own, as published for five weeks of 2026, and
the lookups are a real Radarr's answers (7.1.2, December 2026).
"""

import json
import time
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from src.core.region_charts import STATUS_ERROR, STATUS_OK
from src.core.streaming import SOURCES, StreamingLists, prime
from src.core.streaming.base import Entry, LayoutChanged, identify

FIXTURES = Path(__file__).parent.parent / "fixtures" / "streaming"
LOOKUP = json.loads((FIXTURES / "radarr_lookup_prime.json").read_text(encoding="utf-8"))
TODAY = date(2026, 12, 22)
NEWEST = date(2026, 12, 13)
HEADING = "Top 10 Prime Original films (English & non-English) worldwide: "

# Each saved week, by its last day: the five films read, and those of them that
# were new.
WEEKS = {
    "2026-05-31": (
        [
            ("Tom Clancy's Jack Ryan: Ghost War",),
            ("System",),
            ("Crime 101",),
            ("No Place to Be Single", "Non è un Paese per Single"),
            ("A Working Man",),
        ],
        {1: "tt34378301", 2: "tt36201830", 3: "tt32430579", 4: "tt34906817"},
    ),
    "2026-08-16": (
        [
            ("Masters of the Universe",),
            ("Project Hail Mary",),
            ("The Devil's Mouth",),
            ("The Sheep Detectives",),
            ("Beast Race", "Corrida dos Bichos"),
        ],
        {1: "tt0427340", 3: "tt36958312", 4: "tt32565993", 5: "tt32358025"},
    ),
    "2026-09-20": (
        [
            ("Drawn Together", "Enfrentados: Marfil"),
            ("The Runner",),
            ("You+Me – Against the World", "Toi+Moi - Seuls contre tous"),
            ("The Last Sunrise",),
            ("Project Hail Mary",),
        ],
        {1: "tt36073210", 2: "tt34564059", 3: "tt43617372", 4: "tt37654096"},
    ),
    "2026-11-22": (
        [
            ("Madden",),
            ("The Mongoose",),
            ("Perfect Liars", "Perfectos Mentirosos"),
            ("Drive - The Pretenders",),
            ("Apocalypse Z: New World", "Apocalipsis Z: Nuevo Mundo"),
        ],
        {
            1: "tt24818230",
            2: "tt13611778",
            3: "tt18351090",
            4: "tt37180686",
            5: "tt37522541",
        },
    ),
    "2026-12-13": (
        [
            ("The Man with the Bag",),
            ("Clashing Through the Snow",),
            ("Red One",),
            ("Nayyi Navelli",),
            ("The Beast",),
        ],
        {1: "tt16995302", 2: "tt39316936", 4: "tt40855841", 5: "tt29256561"},
    ),
}


def saved(name):
    return (FIXTURES / f"prime_{name}").read_text(encoding="utf-8")


JSON = saved("2026-12-13.json")
PAGE = saved("2026-12-13.html")
BODY = json.loads(JSON)["articleBody"]


def as_json(body):
    return json.dumps({"articleBody": body})


class FakeRadarr:
    def search_movie(self, term):
        return LOOKUP[term]


class Site:
    """Amazon's site: an answer per form of the page, or the error it gives."""

    def __init__(self, as_json=None, page=None):
        missing = httpx.ConnectError("no route")
        self.answers = {
            prime.JSON_URL: as_json or missing,
            prime.PAGE_URL: page or missing,
        }
        self.asked = []

    def __call__(self, url):
        self.asked.append(url)
        answer = self.answers[url]
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture(autouse=True)
def pauses(monkeypatch):
    """The seconds the reader waited, without waiting."""
    seconds = []
    monkeypatch.setattr(prime, "time", SimpleNamespace(sleep=seconds.append))
    return seconds


def fetch(site, sunday=NEWEST, today=TODAY):
    lists = StreamingLists(FakeRadarr(), today, sources=[prime.SOURCE], get=site)
    return lists.read(*sunday.isocalendar()[:2], latest=True)[0]


class TestSavedPages:
    @pytest.mark.parametrize("end", WEEKS)
    def test_reads_the_top_five(self, end):
        site = Site(page=saved(f"{end}.html"))
        chart = prime.read(site, NEWEST, TODAY)
        assert chart.end == date.fromisoformat(end)
        assert chart.start == chart.end - timedelta(days=6)
        assert chart.entries == [
            Entry(rank=place, titles=titles)
            for place, titles in enumerate(WEEKS[end][0], 1)
        ]

    def test_both_forms_of_the_page_say_the_same(self):
        site = Site(as_json=JSON, page=PAGE)
        chart = prime.read(site, NEWEST, TODAY)
        assert site.asked == [prime.JSON_URL]
        assert chart == prime.read(Site(page=PAGE), NEWEST, TODAY)

    @pytest.mark.parametrize("end", WEEKS)
    def test_names_the_new_films(self, end):
        sunday = date.fromisoformat(end)
        found = fetch(Site(page=saved(f"{end}.html")), sunday)
        assert (found.status, found.listed) == (STATUS_OK, 5)
        assert {m.rank: m.imdb_id for m in found.movies} == WEEKS[end][1]

    def test_an_order_without_numbers(self):
        found = fetch(Site(as_json=JSON))
        assert [m.title for m in found.movies] == [
            "The Man with the Bag",
            "Clashing Through the Snow",
            "Nayyi Navelli",
            "The Beast",
        ]
        for movie in found.movies:
            assert movie.region == "XP"
            assert movie.audience is None and movie.weekend_gross is None

    def test_a_title_spelled_half_in_spanish(self):
        """Amazon's own spelling for the week to 1 November 2026."""
        titles = prime._titles(
            "Apocalipsis Z: New World / Apocalipsis Z: Nuevo Mundo"
            " (International Original – Spain)"
        )
        film, _ = identify(Entry(3, titles), date(2026, 11, 1), LOOKUP[titles[0]])
        assert film["imdbId"] == "tt37522541"

    def test_the_page_only_has_the_newest_week(self):
        assert prime.SOURCE in SOURCES
        assert not prime.SOURCE.has_history


class TestWeek:
    @pytest.mark.parametrize(
        "week, today, end",
        [
            ("December 28-January 3", date(2027, 1, 6), date(2027, 1, 3)),
            ("December 21-27", date(2026, 12, 30), date(2026, 12, 27)),
            ("December 21-27", date(2027, 1, 2), date(2026, 12, 27)),
            ("June 29-July 5", date(2026, 7, 8), date(2026, 7, 5)),
            ("December 7–13", date(2026, 12, 13), date(2026, 12, 13)),
        ],
    )
    def test_the_year_is_the_last_one_that_fits(self, week, today, end):
        body = BODY.replace("worldwide: December 7-13", f"worldwide: {week}")
        chart = prime.read(Site(as_json(body)), today, today)
        assert (chart.start, chart.end) == (end - timedelta(days=6), end)

    def test_a_week_over_new_year_is_shown_with_its_dates(self):
        body = BODY.replace("December 7-13", "December 28-January 3")
        found = fetch(Site(as_json(body)), date(2027, 1, 3), date(2027, 1, 6))
        assert found.status == STATUS_OK
        assert (found.weekend_start, found.weekend_end) == ("2026-12-28", "2027-01-03")

    @pytest.mark.parametrize(
        "week",
        [
            "December 7-12",
            "December 8-14",
            "December 6-13",
            "November 30-December 13",
            "December 14-7",
            "February 23-30",
            "Decembre 7-13",
            "7-13 December",
            "December",
            "last week",
            # Later than today, so a year ago: then it did not end on a Sunday.
            "December 21-27",
        ],
    )
    def test_anything_but_a_week_to_sunday_fails(self, week):
        body = BODY.replace("worldwide: December 7-13", f"worldwide: {week}")
        with pytest.raises(LayoutChanged):
            prime._chart(prime._json_sections(as_json(body)), TODAY)


class TestTitles:
    @pytest.mark.parametrize(
        "item, titles",
        [
            ("Red One", ("Red One",)),
            ("The Beast (International Original – UK)", ("The Beast",)),
            ("System (International Original–India)", ("System",)),
            ("Over Your Dead Body (ex-U.S.)", ("Over Your Dead Body",)),
            ("Masterplan (International Original - France, Italy)", ("Masterplan",)),
            (
                "Beast Race / Corrida dos Bichos(Brazil)",
                ("Beast Race", "Corrida dos Bichos"),
            ),
            ("Face/Off", ("Face/Off",)),
            # Such a note says which film it is, so it is not dropped.
            ("Road House (2024)", ("Road House (2024)",)),
            ("Mercy (Part 2)", ("Mercy (Part 2)",)),
        ],
    )
    def test_titles(self, item, titles):
        assert prime._titles(item) == titles

    @pytest.mark.parametrize(
        "item", ["", "(Spain)", "Beast Race][3", "<i>Fury</i>", "Fury https://a.b/c"]
    )
    def test_a_title_that_cannot_be_read_fails(self, item):
        with pytest.raises(LayoutChanged):
            prime._titles(item)


class TestSecondTry:
    @pytest.mark.parametrize(
        "answer",
        [
            None,
            "",
            "<!DOCTYPE html><html><body>Sorry</body></html>",
            "[]",
            "{}",
            JSON[:3000],
            as_json(BODY.replace("Top 10 Prime Original films", "Most watched")),
        ],
    )
    def test_the_page_is_read_when_the_json_fails(self, pauses, answer):
        site = Site(answer, PAGE)
        found = fetch(site)
        assert found.status == STATUS_OK
        assert len(found.movies) == 4
        assert site.asked == [prime.JSON_URL, prime.PAGE_URL]
        # The pause the site's robots.txt asks for.
        assert pauses == [10.0]

    def test_no_second_request_when_the_json_works(self, pauses):
        site = Site(JSON, PAGE)
        assert fetch(site).status == STATUS_OK
        assert (site.asked, pauses) == ([prime.JSON_URL], [])

    def test_fails_when_neither_can_be_had(self):
        site = Site()
        found = fetch(site)
        assert (found.status, found.movies) == (STATUS_ERROR, [])
        assert found.error == "no route"
        assert found.failed_at is None
        assert len(site.asked) == 2


def countdown(body):
    """The film list numbered 10 to 1."""
    head, rest = body.split(HEADING)
    films, rest = rest.split("\n\n---", 1)
    for place in range(1, 11):
        films = films.replace(f"\n{place}. ", f"\n#{11 - place}. ")
    return head + HEADING + films.replace("\n#", "\n") + "\n\n---" + rest


def without_films(body):
    """The page without its list of all films; the other three remain."""
    before, rest = body.split(f"## {HEADING}")
    return before + rest.split("---", 1)[1]


class TestChangedPage:
    """A list that is not surely the one meant must fail, in both forms."""

    @pytest.mark.parametrize(
        "old, new",
        [
            ("films (English & non-English) worldwide", "films in the U.S."),
            ("non-English) worldwide", "non-English) in India"),
            ("films (English & non-English)", "movies and shows (all languages)"),
            ("films (English & non-English)", "series (English & non-English)"),
            ("Original films (English & non-English)", "Original films (English)"),
            ("non-English) worldwide: December 7-13", "non-English) worldwide"),
            ("Top 10 Prime Original series", "Top 10 Prime Original films"),
            ("Prime Original films (English", "Filme von Prime (Englisch"),
        ],
    )
    def test_another_heading(self, old, new):
        assert old in BODY
        site = Site(
            as_json(BODY.replace(old, new)),
            PAGE.replace(old.replace("&", "&amp;"), new.replace("&", "&amp;")),
        )
        found = fetch(site)
        assert (found.status, found.movies) == (STATUS_ERROR, [])
        assert found.error == "Amazon's page has no worldwide film list"
        assert len(site.asked) == 2

    def test_the_other_lists_are_never_read(self):
        body = without_films(BODY)
        assert "Top 10 non-English Prime Original films: December 7-13" in body
        with pytest.raises(LayoutChanged, match="no worldwide film list"):
            prime._chart(prime._json_sections(as_json(body)), TODAY)

    @pytest.mark.parametrize(
        "change",
        [
            countdown,
            lambda body: body.replace("\n3. [*Red One*]", "\n[*Red One*]"),
            lambda body: body.replace("\n10. [*The Love", "\n11. [*The Love"),
            lambda body: body.replace("\n1. [*The Man", "\n- [*The Man"),
            lambda body: body[: body.index("\n5. [*The Beast*]")],
            lambda body: body[: body.index("\n10. [*The Love")],
            # Two lists under one heading.
            lambda body: body.replace("## Top 10 Prime Original series", "Series"),
            lambda body: body.replace("](https:", "][https:"),
            lambda body: body.replace("[*The Beast*]", "[**]"),
        ],
    )
    def test_another_list_in_the_json(self, change):
        body = change(BODY)
        assert body != BODY
        with pytest.raises(LayoutChanged):
            prime._chart(prime._json_sections(as_json(body)), TODAY)

    @pytest.mark.parametrize(
        "old, new",
        [
            ('<ol class="orderedList">', '<ol class="orderedList" reversed>'),
            ('<ol class="orderedList">', '<ol class="orderedList" start="6">'),
            ("<li>", '<li value="10">'),
            ("<ol ", "<ul "),
            ("<li>", "<li></li><li>"),
            ("<li>", "<li><ul><li>One</li></ul>"),
            ("</li>", ""),
            ("The Beast", ""),
            # One film fewer, or a list cut off.
            ("<li>", "<p>"),
            ("Red One</span></span></a></li>", "<!--"),
        ],
    )
    def test_another_list_on_the_page(self, old, new):
        assert old in PAGE
        with pytest.raises(LayoutChanged):
            prime._chart(prime._page_sections(PAGE.replace(old, new, 1)), TODAY)

    @pytest.mark.parametrize("tags", ["<li>", "<ol><li>"])
    def test_a_broken_page_takes_no_time(self, tags):
        """Lists in lists took minutes, and no other update can run meanwhile."""
        page = PAGE.replace("<li>", tags * 20_000, 1)
        started = time.perf_counter()
        with pytest.raises((LayoutChanged, RecursionError)):
            prime._chart(prime._page_sections(page), TODAY)
        assert time.perf_counter() - started < 5

    def test_broken_links_take_no_time(self):
        started = time.perf_counter()
        with pytest.raises(LayoutChanged):
            prime._chart(prime._json_sections(as_json("[" * 100_000)), TODAY)
        assert time.perf_counter() - started < 5

    @pytest.mark.parametrize("page", ["", "<html></html>", "Request blocked", JSON])
    def test_something_else_than_the_page(self, page):
        with pytest.raises(LayoutChanged):
            prime._chart(prime._page_sections(page), TODAY)
