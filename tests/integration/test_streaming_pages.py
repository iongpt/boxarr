"""The pages of weeks that hold streaming lists, and the setting's checkbox.

The weeks are merged and written by the code that builds them, from invented
charts: cinema films, films on a service's list, and films on both.
"""

import asyncio
import json
from datetime import date

import pytest
import yaml
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

import src.api.routes.config as cfg_routes
import src.main as main
import src.utils.config as cfg_utils
from src.api.app import create_app
from src.api.routes.web import streaming_lists_text
from src.core.boxoffice import BoxOfficeMovie
from src.core.json_generator import WeeklyDataGenerator
from src.core.matcher import MatchResult
from src.core.region_charts import FAILED_AT_RADARR, RegionFetch, merge_region_charts
from src.core.streaming import SOURCES
from tests.js_sandbox import dom_tree, needs_node, run_driver, static_script

NAMES = {"XN": "Netflix", "XP": "Prime Video", "XA": "Apple TV", "XU": "US streaming"}


def bom(rank, title, number, gross=None, audience=None):
    return BoxOfficeMovie(
        rank=rank,
        title=title,
        weekend_gross=gross,
        total_gross=gross,
        imdb_id=f"tt{number}",
        audience=audience,
    )


def chart(code, *movies, status="ok", end="2026-12-13", listed=5, **extra):
    """One chart of a week, a region's or a streaming list's."""
    if code in NAMES:
        extra = {"name": NAMES[code], "listed": listed, **extra}
    start = date.fromisoformat(end).toordinal() - (6 if code in NAMES else 2)
    dates = {"weekend_start": date.fromordinal(start).isoformat(), "weekend_end": end}
    rows = [
        BoxOfficeMovie(**{**movie.__dict__, "region": code, "regions": None})
        for movie in movies
    ]
    return RegionFetch(region=code, status=status, movies=rows, **{**dates, **extra})


def views(count):
    return {"count": count, "unit": "views"}


def minutes(count, *services):
    return {"count": count, "unit": "minutes", "services": list(services)}


CINEMA = chart(
    "",
    bom(1, "Zero A.D.: The Birth of Christ", 1, 14_436_128),
    bom(5, "The Beast", 2, 900_000),
)
GERMANY = chart("DE", bom(1, "The Beast", 2, 1_200_000), bom(2, "Heimat", 9, 300_000))
NETFLIX = chart(
    "XN",
    bom(1, "Bad Day", 3, audience=views(23_500_000)),
    bom(3, "In a Holidaze", 4, audience=views(11_500_000)),
)
PRIME = chart(
    "XP",
    bom(1, "The Man with the Bag", 5),
    bom(2, "Clashing Through the Snow", 6),
    bom(5, "The Beast", 2),
)
APPLE = chart("XA", end="2026-12-16", weekend_start=None)
NIELSEN = chart(
    "XU",
    bom(1, "The Man with the Bag", 5, audience=minutes(1_150_000_000, "Prime Video")),
    bom(4, "Tenzing", 7, audience=minutes(161_000_000, "Apple TV")),
    end="2026-12-06",
)
LISTS = (NETFLIX, PRIME, APPLE, NIELSEN)


@pytest.fixture
def site(tmp_path, monkeypatch):
    """A data directory: write weeks into it, then GET pages."""
    for field in cfg_utils.Settings.model_fields:
        monkeypatch.delenv(field.upper(), raising=False)
    monkeypatch.setenv("BOXARR_DATA_DIRECTORY", str(tmp_path))

    class Site:
        path = tmp_path

        def configure(self, **features):
            config = {
                "radarr": {"url": "http://localhost:7878", "api_key": "test-key"},
                "boxarr": {"scheduler": {"enabled": False}, "features": features},
            }
            (tmp_path / "local.yaml").write_text(yaml.safe_dump(config))
            monkeypatch.setattr(cfg_utils, "_settings", None)

        def write(self, week, *charts, change=None):
            regions = [fetch.region for fetch in charts]
            data = WeeklyDataGenerator().build_weekly_data(
                [
                    MatchResult(box_office_movie=movie)
                    for movie in merge_region_charts(charts, regions)
                ],
                2026,
                week,
                regions=regions,
                region_status=[fetch.to_status() for fetch in charts],
            )
            data["generated_at"] = "2026-12-16T10:00:00"
            if change:
                change(data)
            text = json.dumps(data)
            (tmp_path / "weekly_pages" / f"2026W{week}.json").write_text(text)

        def get(self, url):
            response = TestClient(create_app()).get(url)
            assert response.status_code == 200, response.text
            return response

        def soup(self, url):
            return BeautifulSoup(self.get(url).text, "html.parser")

    site = Site()
    site.configure()
    return site


def text(tag):
    return " ".join(tag.get_text(" ", strip=True).replace(" ,", ",").split())


def cards(soup):
    """(badge, title, the lines below it) of each card, in page order."""
    return [
        (
            text(card.find(class_="rank-badge")),
            text(card.find(class_="movie-title")),
            [text(line) for line in card.select(".movie-meta > span")],
        )
        for card in soup.find_all("div", class_="movie-card")
    ]


def banners(soup):
    return [text(banner).lstrip("⚠️ ") for banner in soup.select(".region-banner")]


def tabs(soup):
    return [text(tab) for tab in soup.select(".region-tab")]


class TestWeekPage:
    def test_all(self, site):
        site.write(50, CINEMA, *LISTS)
        soup = site.soup("/2026W50")
        assert cards(soup) == [
            ("#1", "Zero A.D.: The Birth of Christ", ["Weekend: $14,436,128"]),
            ("#5", "The Beast", ["Weekend: $900,000", "Also: #5 Prime Video"]),
            ("#1 Netflix", "Bad Day", ["23.5M views"]),
            ("#3 Netflix", "In a Holidaze", ["11.5M views"]),
            (
                "#1 Prime Video",
                "The Man with the Bag",
                ["Also: #1 US streaming, 1.15B minutes"],
            ),
            ("#2 Prime Video", "Clashing Through the Snow", []),
            ("#4 US streaming", "Tenzing", ["161M minutes on Apple TV"]),
        ]
        assert text(soup.find(id="regionLine")) == (
            "Charts: US & Canada · Netflix · Prime Video · Apple TV · US streaming"
        )
        assert tabs(soup) == ["All", "US & Canada", "Streaming"]
        assert banners(soup) == []

    def test_the_streaming_tab(self, site):
        site.write(50, CINEMA, *LISTS)
        soup = site.soup("/2026W50?region=streaming")
        assert cards(soup) == [
            ("#1 Netflix", "Bad Day", ["23.5M views"]),
            ("#3 Netflix", "In a Holidaze", ["11.5M views"]),
            (
                "#1 Prime Video",
                "The Man with the Bag",
                ["Also: #1 US streaming, 1.15B minutes"],
            ),
            ("#2 Prime Video", "Clashing Through the Snow", []),
            ("#5 Prime Video", "The Beast", ["Also: #5 US & Canada"]),
            ("#4 US streaming", "Tenzing", ["161M minutes on Apple TV"]),
        ]
        assert text(soup.find(class_="region-chart-note")) == (
            "New films on the streaming lists. Netflix: Dec 7 - Dec 13 · "
            "Prime Video: Dec 7 - Dec 13 · Apple TV: Dec 16, nothing new · "
            "US streaming: Nov 30 - Dec 6. Not every film on a list is shown, so places skip."
        )
        (active,) = soup.select(".region-tab.active")
        assert (text(active), active["href"]) == (
            "Streaming",
            "/2026W50?region=streaming",
        )
        assert text(soup.find(id="summaryTotal")) == "6"

    def test_a_region_tab(self, site):
        site.write(50, CINEMA, *LISTS)
        assert cards(site.soup("/2026W50?region=domestic")) == [
            ("#1", "Zero A.D.: The Birth of Christ", ["Weekend: $14,436,128"]),
            ("#5", "The Beast", ["Weekend: $900,000", "Also: #5 Prime Video"]),
        ]

    @pytest.mark.parametrize("charts", [(CINEMA,), (CINEMA, GERMANY)])
    @pytest.mark.parametrize("query", ["", "?region=domestic"])
    def test_a_cinema_card_only_gains_its_also_line(self, site, charts, query):
        def cinema_cards():
            """By title: a card without its Also line, and what that names."""
            found = {}
            for card in site.soup(f"/2026W50{query}").select(".movie-card"):
                also = card.find(class_="region-also")
                line = text(also.extract()) if also else ""
                if not any(name in text(card) for name in NAMES.values()):
                    title = text(card.find(class_="movie-title"))
                    others = line.replace("Also: ", "").split(" · ")
                    found[title] = "".join(str(card).split()), set(others) - {""}
            return found

        site.write(50, *charts)
        before = cinema_cards()
        site.write(50, *charts, NETFLIX, PRIME)
        after = cinema_cards()
        assert before
        for title, (html, others) in before.items():
            gained = {"#5 Prime Video"} if title == "The Beast" else set()
            assert after.pop(title) == (html, others | gained)
        assert after == {}

    def test_several_regions_keep_their_tags(self, site):
        site.write(50, CINEMA, GERMANY, NETFLIX)
        soup = site.soup("/2026W50")
        assert [card[0] for card in cards(soup)] == [
            "#1 DOM",
            "#1 DE",
            "#2 DE",
            "#1 Netflix",
            "#3 Netflix",
        ]
        assert cards(soup)[1][2] == ["Weekend (DE): $1,200,000", "Also: #5 DOM"]
        assert tabs(soup) == ["All", "US & Canada", "Germany", "Streaming"]

    def test_the_tab_is_kept_from_week_to_week(self, site):
        site.write(49, CINEMA)
        site.write(50, CINEMA, NETFLIX)
        soup = site.soup("/2026W50?region=streaming")
        hrefs = [a["href"] for a in soup.select("a.nav-btn")]
        assert "/2026W49?region=streaming" in hrefs
        # That week has no lists: it shows its one chart, as ever.
        before = site.soup("/2026W49?region=streaming")
        assert [card[0] for card in cards(before)] == ["#1", "#5"]
        assert tabs(before) == []

    def test_lists_without_new_films(self, site):
        site.write(50, CINEMA, chart("XN"))
        soup = site.soup("/2026W50?region=streaming")
        assert cards(soup) == []
        assert text(soup.find(class_="region-empty")) == (
            "No streaming films to show this week."
        )

    def test_one_banner_for_a_page_and_for_radarr(self, site):
        """And a region's own, which is no streaming matter."""
        site.write(
            50,
            CINEMA,
            chart("DE", status="error", error="boom"),
            chart("XN", status="error", error="boom", failed_at=FAILED_AT_RADARR),
            chart("XP", status="no_data", listed=0),
            chart("XA", status="error", error="boom", listed=0),
            chart("XU", *NIELSEN.movies, status="stale", error="boom"),
        )
        for query in ("", "?region=streaming", "?region=domestic"):
            soup = site.soup(f"/2026W50{query}")
            german, streaming = banners(soup)
            assert german.startswith("Germany: the chart could not be fetched")
            assert streaming == (
                "Could not read the Apple TV and US streaming lists: films from "
                "Apple TV may be missing, and those from US streaming are from an "
                "earlier update. Radarr could not look up the films from Netflix, "
                "so they may be missing."
            )
            assert text(soup.find(id="regionLine")) == (
                "Charts: US & Canada · Germany ⚠️ · Netflix ⚠️ · Prime Video · "
                "Apple TV ⚠️ · US streaming ⚠️"
            )
            assert "boom" not in str(soup)

    def test_regenerate_is_only_advised_when_it_reads_the_list(self, site):
        failed = {"status": "error", "error": "boom", "failed_at": FAILED_AT_RADARR}
        site.write(50, CINEMA, chart("XN", **failed), chart("XP"))
        said = (
            "Radarr could not look up the films from Netflix, so they may be missing."
        )
        for on, advice in ((True, " Press Regenerate to try again."), (False, "")):
            site.configure(streaming_hits=on)
            assert banners(site.soup("/2026W50")) == [said + advice]


EVIL = "<img src=x onerror=alert(1)>\"'&"


class TestStoredText:
    """Titles, names and services come from outside, or from a hand edit."""

    PAGES = (
        "/2026W50",
        "/2026W50?region=streaming",
        "/2026W50?region=domestic",
        "/overview",
        "/dashboard",
        "/api/widget",
    )

    def test_it_is_escaped(self, site):
        site.write(
            50,
            chart("", bom(1, EVIL, 1, 5e6)),
            chart("XN", bom(1, EVIL, 1), bom(2, EVIL, 2), name=EVIL),
            chart(
                "XU",
                bom(3, EVIL, 1, audience={"count": 5_000_000, "unit": EVIL}),
                bom(4, EVIL, 3, audience=minutes(5_000_000, EVIL)),
                name=EVIL + "2",
            ),
            chart("XP", name=EVIL + "3", status="error", error=EVIL, listed=0),
        )
        for page in self.PAGES:
            html = self.get(site, page)
            assert "<img src=x" not in html, page
            soup = BeautifulSoup(html, "html.parser")
            assert not soup.select("[onerror]"), page
        shown = site.soup("/2026W50?region=streaming")
        assert EVIL in cards(shown)[1][0]
        assert EVIL in shown.find(class_="region-banner").get_text()
        assert EVIL in shown.find(class_="region-chart-note").get_text()
        assert cards(shown)[2][2] == [f"5M minutes on {EVIL}"]

    @staticmethod
    def get(site, page):
        return site.get(page).text

    @pytest.mark.parametrize(
        "damage",
        [
            {"audience": "23.5M views"},
            {"audience": ["23.5M"]},
            {"audience": {"count": "many", "unit": "views"}},
            {"audience": {"count": 10**400, "unit": "views"}},
            {"audience": {"count": 5, "unit": {}, "services": 7}},
            {"rank": "first"},
            {"rank": None},
            {"rank": 10**400},
            {"weekend_gross": "a lot"},
            {"code": "XZ"},
            {"code": ["XN"]},
            {"code": None},
        ],
        ids=str,
    )
    def test_a_damaged_row_breaks_no_page(self, site, damage):
        def change(data):
            for movie in data["movies"][2:]:
                movie["regions"][0].update(damage)
                if "weekend_gross" in damage or "rank" in damage:
                    movie.update(damage)

        site.write(50, CINEMA, NETFLIX, change=change)
        for page in self.PAGES:
            html = self.get(site, page)
            assert "a lot" not in html
            if "streaming" not in page and page != "/dashboard":
                assert "Zero A.D." in html

    @pytest.mark.parametrize(
        "damage",
        [
            {"name": None},
            {"name": {"a": 1}},
            {"status": 5},
            {"status": "lost"},
            {"listed": "all", "movies": "none"},
            {"weekend_start": 5, "weekend_end": "soon"},
            {"region": "XD"},
            {"region": None},
        ],
        ids=str,
    )
    def test_a_damaged_status_breaks_no_page(self, site, damage):
        def change(data):
            data["region_status"][1].update(damage)

        site.write(50, CINEMA, NETFLIX, change=change)
        for page in self.PAGES:
            self.get(site, page)
        shown = site.soup("/2026W50?region=streaming")
        assert [card[0] for card in cards(shown)] == ["#1 Netflix", "#3 Netflix"]
        assert banners(shown) == []


class TestOverview:
    def test_streaming_films_come_last_newest_first(self, site):
        site.write(49, CINEMA, chart("XP", bom(1, "Last week", 11)))
        site.write(
            50,
            chart("", bom(9, "No gross known", 8), *CINEMA.movies),
            *LISTS,
        )
        assert cards(site.soup("/overview")) == [
            (
                "#1",
                "Zero A.D.: The Birth of Christ",
                ["Best: $14,436,128", "2 weeks in top 10"],
            ),
            ("#5", "The Beast", ["Best: $900,000", "2 weeks in top 10"]),
            ("#9", "No gross known", []),
            ("#1 Netflix", "Bad Day", ["Best: 23.5M views"]),
            ("#3 Netflix", "In a Holidaze", ["Best: 11.5M views"]),
            ("#1 Prime Video", "The Man with the Bag", []),
            ("#2 Prime Video", "Clashing Through the Snow", []),
            ("#4 US streaming", "Tenzing", ["Best: 161M minutes on Apple TV"]),
            ("#1 Prime Video", "Last week", []),
        ]

    @pytest.mark.parametrize("cinema_first", [True, False])
    def test_a_streaming_week_never_replaces_a_cinema_week(self, site, cinema_first):
        """However low its place in cinemas was, and in either order."""
        cinema = chart("", bom(9, "Goat", 1, 100_000))
        listed = chart("XN", bom(1, "Goat", 1, audience=views(50_000_000)))
        other = chart("", bom(1, "Other", 2, 5e6))
        weeks = [(cinema,), (other, listed)]
        for week, charts in zip((49, 50), weeks if cinema_first else weeks[::-1]):
            site.write(week, *charts)
        found = {card[1]: card for card in cards(site.soup("/overview"))}
        assert found["Goat"] == (
            "#9",
            "Goat",
            ["Best: $100,000", "2 weeks in top 10"],
        )

    def test_the_best_of_two_weeks_on_a_list(self, site):
        def goat(rank, count):
            return chart("XN", bom(rank, "Goat", 20, audience=views(count)))

        site.write(49, CINEMA, goat(4, 15_000_000))
        site.write(50, CINEMA, goat(2, 30_000_000))
        site.write(51, CINEMA, goat(2, 20_000_000))
        assert cards(site.soup("/overview"))[-1] == (
            "#2 Netflix",
            "Goat",
            ["Best: 30M views", "3 weeks in top 10"],
        )


class TestWidget:
    TWELVE = [bom(n, f"Film {n}", 100 + n, 1e6 - n) for n in range(1, 13)]

    @pytest.mark.parametrize("regions", [1, 2])
    def test_it_is_the_same_with_lists(self, site, regions):
        """A film of two cinema regions keeps its tag, and ten films stay ten."""
        cinema = (chart("", *self.TWELVE), GERMANY)[:regions]
        # On this list a film from the chart, and more that are not on it.
        listed = chart("XN", self.TWELVE[3], *NETFLIX.movies)

        def widget():
            return [site.get(f"/api/widget{path}").text for path in ("", "/json")]

        site.write(50, *cinema)
        before = widget()
        assert len(json.loads(before[1])["movies"]) == 10
        site.write(50, *cinema, listed, PRIME)
        assert widget() == before

    def test_a_short_chart_is_not_filled_up(self, site):
        site.write(50, CINEMA, *LISTS)
        movies = site.get("/api/widget/json").json()["movies"]
        assert [movie["title"] for movie in movies] == [
            "Zero A.D.: The Birth of Christ",
            "The Beast",
        ]


class TestWithoutLists:
    MARKS = ("Streaming", "Charts:", "streaming hits", "region=streaming")

    @pytest.mark.parametrize("charts", [(CINEMA,), (CINEMA, GERMANY)])
    @pytest.mark.parametrize("on", [False, True])
    def test_a_week_shows_nothing_of_them(self, site, charts, on):
        site.configure(streaming_hits=on)
        site.write(50, *charts)
        for query in ("", "?region=domestic", "?region=streaming"):
            html = site.get(f"/2026W50{query}").text
            assert not [mark for mark in self.MARKS if mark in html]

    def test_the_dashboard_names_region_errors(self, site):
        """In its summary of many weeks, where lists can now fail too."""
        site.write(50, CINEMA)
        assert "Updated With Region Errors (" in site.get("/dashboard").text
        site.configure(streaming_hits=True)
        assert "Updated With Errors (" in site.get("/dashboard").text


class TestCommandLine:
    """What `python -m src.main --mode update` prints after a run."""

    RESULTS = {
        "partial": True,
        "total_count": 2,
        "matched_count": 1,
        "unmatched_count": 1,
        "status_breakdown": {},
        "matched_movies": [
            {
                "rank": 1,
                "title": "Bad Day",
                "region": "XN",
                "radarr_title": "Bad Day",
                "status": "Missing",
                "has_file": False,
            }
        ],
        "unmatched_movies": [{"rank": 1, "title": "The Beast", "region": ""}],
        "added_movies": [],
    }

    @staticmethod
    def printed(monkeypatch, capsys, **results):
        class Scheduler:
            async def update_box_office(self):
                return {**TestCommandLine.RESULTS, **results}

        monkeypatch.setattr(main, "BoxarrScheduler", Scheduler)
        asyncio.run(main.BoxarrApplication().run_cli())
        return capsys.readouterr().out

    def test_a_place_on_a_list_names_the_list(self, monkeypatch, capsys):
        out = self.printed(
            monkeypatch,
            capsys,
            region_status=[CINEMA.to_status(), NETFLIX.to_status()],
            errors=["Prime Video failed"],
        )
        assert "  #1 (Netflix) Bad Day -> Bad Day\n" in out
        assert "  #1 The Beast\n" in out
        assert "Charts with errors: Prime Video failed\n" in out

    def test_without_lists_it_speaks_of_regions(self, monkeypatch, capsys):
        out = self.printed(
            monkeypatch,
            capsys,
            region_status=[CINEMA.to_status(), GERMANY.to_status()],
            errors=["DE failed"],
            matched_movies=[],
        )
        assert "Regions with errors: DE failed\n" in out


class TestCheckbox:
    def box(self, site):
        return site.soup("/setup").find("input", id="streamingHits")

    def test_it_is_off_unless_turned_on(self, site, monkeypatch):
        assert not self.box(site).has_attr("checked")
        site.configure(streaming_hits=True)
        assert self.box(site).has_attr("checked")

    def test_it_stands_under_the_region_picker(self, site):
        soup = site.soup("/setup")
        group = soup.find(id="boxOfficeRegionGroup").find_next_sibling()
        assert text(group.find("label")) == "Include streaming hits"
        assert text(group.find(class_="description")) == (
            f"Also list new films from {streaming_lists_text(SOURCES)}. Usually "
            "about three new films a week. With Auto-Add on, they are added like "
            "box office films, but the minimum gross does not apply to them."
        )

    @needs_node
    @pytest.mark.parametrize("checked", [True, False])
    def test_it_is_posted_either_way(self, site, checked):
        """An unticked box that is not posted could never turn it off."""
        site.configure(streaming_hits=checked)
        assert self.saved(site)["boxarr_features_streaming_hits"] is checked

    @staticmethod
    def saved(site):
        """What the setup page posts when it is saved as it was served."""
        form = site.soup("/setup").find("form", id="setupForm")
        (saved,) = run_driver(
            r"""
            const sb = createSandbox();
            data.scripts.forEach(path => sb.load(path));
            sb.mount(data.form);
            sb.run('initRegionPicker()');
            sb.setResponder(() => ({ status: 200, body: { success: true } }));
            sb.window.saveConfiguration();
            await sb.flush();
            return sb.record.fetches
                .filter(f => f.url.endsWith('/api/config/save'))
                .map(f => JSON.parse(f.body));
            """,
            {
                "form": dom_tree(form),
                "scripts": [static_script("update-result.js"), static_script("app.js")],
            },
        )
        return saved

    @needs_node
    def test_the_environment_variable_locks_it(self, site, monkeypatch):
        """Unticking it would say "saved" and change nothing."""
        assert site.soup("/setup").find(id="streamingHitsLocked") is None
        monkeypatch.setenv("BOXARR_FEATURES_STREAMING_HITS", "true")
        site.configure(streaming_hits=False)
        assert self.box(site).has_attr("checked")
        assert self.box(site).has_attr("disabled")
        assert text(site.soup("/setup").find(id="streamingHitsLocked")) == (
            "🔒 Set by BOXARR_FEATURES_STREAMING_HITS . Change it there and restart "
            "Boxarr."
        )
        assert "boxarr_features_streaming_hits" not in self.saved(site)

    @pytest.mark.parametrize("stored", [True, False])
    @pytest.mark.parametrize("posted", [True, False, None])
    def test_a_save_that_omits_it_keeps_it(self, site, monkeypatch, stored, posted):
        class Radarr:
            def __init__(self, *_, **__):
                pass

            def test_connection(self):
                return True

        monkeypatch.setattr(cfg_routes, "RadarrService", Radarr)
        site.configure(streaming_hits=stored)
        payload = {
            "radarr_url": "http://localhost:7878",
            "boxarr_scheduler_enabled": False,
        }
        if posted is not None:
            payload["boxarr_features_streaming_hits"] = posted
        answer = TestClient(create_app()).post("/api/config/save", json=payload)
        assert answer.json()["success"] is True
        saved = yaml.safe_load((site.path / "local.yaml").read_text())
        expected = stored if posted is None else posted
        assert saved["boxarr"]["features"]["streaming_hits"] is expected
        assert cfg_utils.get_settings().boxarr_features_streaming_hits is expected
