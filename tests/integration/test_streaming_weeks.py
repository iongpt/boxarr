"""Streaming lists through the app: the setting, Regenerate and old weeks.

Box Office Mojo and Radarr are faked, and Netflix's file is a cut-down copy.
With the setting off a stored week is what v2.4.1 stored, compared with a week
that release built from the same charts.
"""

import json
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest
import pytz
import yaml
from fastapi.testclient import TestClient

import src.core.boxoffice as core_boxoffice
import src.core.radarr as core_radarr
import src.core.region_charts as region_charts
import src.core.streaming as streaming
import src.utils.config as cfg_utils
from src.api.app import create_app
from src.core.boxoffice import BoxOfficeMovie
from src.core.exceptions import BoxOfficeError
from src.core.library_sync import refresh_weekly_data_from_radarr
from src.core.models import MovieStatus
from src.core.radarr import QualityProfile, RadarrMovie

DATA = Path(__file__).parent / "data"
FIXTURES = Path(__file__).parent.parent / "fixtures" / "streaming"
NETFLIX = (FIXTURES / "netflix_weeks.tsv").read_text(encoding="utf-8")
LOOKUP = json.loads((FIXTURES / "radarr_lookup.json").read_text(encoding="utf-8"))
RealBoxOfficeService = core_boxoffice.BoxOfficeService


def bom(rank, title, gross=None, imdb=None):
    return BoxOfficeMovie(
        rank=rank, title=title, weekend_gross=gross, total_gross=gross, imdb_id=imdb
    )


class FakeBoxOffice:
    charts = {}
    get_weekend_dates = RealBoxOfficeService.get_weekend_dates

    def __init__(self, *_, **__):
        pass

    def fetch_weekend_box_office(self, year, week, limit=10, region=None):
        chart = FakeBoxOffice.charts[region]
        if isinstance(chart, Exception):
            raise chart
        return [replace(movie) for movie in chart]


class FakeRadarr:
    library = []
    lookups = {}

    def __init__(self, *_, **__):
        pass

    def get_all_movies(self, ignore_cache=False):
        return list(FakeRadarr.library)

    def get_quality_profiles(self):
        return [QualityProfile(id=1, name="HD-1080p")]

    def get_root_folder_paths(self):
        return ["/movies"]

    def search_movie(self, term):
        return FakeRadarr.lookups.get(term, [])

    def add_movie(self, tmdb_id, *_, **__):
        found = next(
            film
            for films in FakeRadarr.lookups.values()
            for film in films
            if film["tmdbId"] == tmdb_id
        )
        movie = RadarrMovie(
            id=500 + len(FakeRadarr.library),
            title=found["title"],
            tmdbId=tmdb_id,
            imdbId=found["imdbId"],
            year=2026,
            status=MovieStatus.IN_CINEMAS,
        )
        FakeRadarr.library.append(movie)
        return movie


@pytest.fixture
def app(tmp_path, monkeypatch):
    """app(regions, ...) returns a client on a fresh data directory."""

    def _make(regions="", api_key="test-key", timezone="Etc/UTC", **features):
        config = {
            "radarr": {"url": "http://localhost:7878", "api_key": api_key},
            "boxarr": {
                "scheduler": {"enabled": False, "timezone": timezone},
                "features": {
                    "auto_add": False,
                    "box_office_region": regions,
                    **features,
                },
            },
        }
        (tmp_path / "local.yaml").write_text(yaml.safe_dump(config))
        monkeypatch.setattr(cfg_utils, "_settings", None)
        return TestClient(create_app())

    for field in cfg_utils.Settings.model_fields:
        monkeypatch.delenv(field.upper(), raising=False)
    monkeypatch.delenv("TZ", raising=False)
    monkeypatch.setenv("BOXARR_DATA_DIRECTORY", str(tmp_path))
    monkeypatch.setattr(core_boxoffice, "BoxOfficeService", FakeBoxOffice)
    monkeypatch.setattr(core_radarr, "RadarrService", FakeRadarr)
    monkeypatch.setattr(region_charts, "_sleep", lambda seconds: None)
    FakeBoxOffice.charts = {"": [bom(1, "Swapped", 1e6, "tt29552248")]}
    FakeRadarr.library = []
    FakeRadarr.lookups = LOOKUP
    return _make


@pytest.fixture(autouse=True)
def downloads(monkeypatch):
    """The pages asked for; for every test here, so that none goes online."""
    calls = []

    def http_get(url):
        calls.append(url)
        return NETFLIX

    monkeypatch.setattr(streaming.download, "http_get", http_get)
    return calls


def update(client, week=50):
    response = client.post(
        "/api/scheduler/update-week", json={"year": 2026, "week": week}
    )
    assert response.status_code == 200, response.text
    return response.json()


def stored(tmp_path, week=50):
    return json.loads((tmp_path / "weekly_pages" / f"2026W{week}.json").read_text())


def build_v2_4_1_scenario(client):
    """Three regions, built twice; the second time one is down.

    The films join by IMDb id, by title, by Radarr movie and by TMDB film, and
    auto-add works through them with a minimum gross.
    """
    names = {
        "Moana": (102, "tt2"),
        "Vaiana": (102, "tt2"),
        "Beast": (103, "tt3"),
        "Heimat": (104, "tt4"),
        "Wicker": (105, "tt5"),
    }
    FakeRadarr.lookups = {
        name: [
            {"tmdbId": tmdb, "imdbId": imdb, "title": name, "year": 2026, "genres": []}
        ]
        for name, (tmdb, imdb) in names.items()
    }
    FakeRadarr.library = [
        RadarrMovie(id=11, title="The Odyssey", tmdbId=101, imdbId="tt1", year=2026)
    ]
    FakeBoxOffice.charts = {
        "": [
            bom(1, "The Odyssey", 9e7, "tt1"),
            bom(2, "Moana", 1e7),
            bom(3, "Beast", 4e5, "tt3"),
        ],
        "DE": [
            bom(1, "The Odyssey (OV)", 5e6),
            bom(2, "Vaiana", 4e6),
            bom(3, "Heimat", 3e6, "tt4"),
        ],
        "GB": [bom(1, "Beast", 6e5, "tt3"), bom(2, "Wicker", 1e5)],
    }
    update(client)
    FakeBoxOffice.charts["GB"] = BoxOfficeError("HTTP 503")
    return update(client)


class TestSettingOff:
    def test_a_stored_week_is_the_same_as_before(self, app, tmp_path):
        client = app(
            ["domestic", "DE", "GB"],
            auto_add=True,
            auto_add_options={
                "limit": 2,
                "min_gross_enabled": True,
                "min_gross": 500_000,
            },
        )
        build_v2_4_1_scenario(client)
        week = stored(tmp_path)
        assert week.pop("generated_at")
        assert week["region_status"][2].pop("carried_from")
        expected = (DATA / "three_region_week_v2_4_1.json").read_text()
        assert json.dumps(week, indent=2) + "\n" == expected

    def test_no_list_is_read(self, app, downloads):
        body = update(app())
        assert [s["region"] for s in body["region_status"]] == [""]
        assert downloads == []

    def test_it_is_off_unless_turned_on(self, app, monkeypatch):
        app()
        assert cfg_utils.get_settings().boxarr_features_streaming_hits is False
        app(streaming_hits=True)
        assert cfg_utils.get_settings().boxarr_features_streaming_hits is True
        monkeypatch.setenv("BOXARR_FEATURES_STREAMING_HITS", "false")
        app(streaming_hits=True)
        assert cfg_utils.get_settings().boxarr_features_streaming_hits is False


class TestRegenerate:
    def test_the_lists_are_read(self, app, tmp_path):
        FakeBoxOffice.charts["DE"] = []
        body = update(app(["domestic", "DE"], streaming_hits=True))
        assert [(s["region"], s["name"]) for s in body["region_status"]] == [
            ("", "US & Canada"),
            ("DE", "Germany"),
            ("XN", "Netflix"),
        ]
        assert body["movies_found"] == 3
        titles = [movie["title"] for movie in stored(tmp_path)["movies"]]
        assert titles == ["Swapped", "Bad Day", "In a Holidaze"]

    def test_the_answer_marks_a_list_that_was_not_asked_for(self, app, tmp_path):
        """Its status is an earlier run's. The stored week needs no mark."""
        update(app(streaming_hits=True))
        body = update(app(api_key="", streaming_hits=True))
        marks = [entry.get("unread") for entry in body["region_status"]]
        assert marks == [None, True]
        assert "unread" not in json.dumps(stored(tmp_path))

    def test_many_weeks_are_one_download(self, app, downloads, tmp_path):
        client = app(streaming_hits=True)
        for week in (50, 45, 41, 35):
            update(client, week)
        assert len(downloads) == 1
        assert [m["title"] for m in stored(tmp_path, 41)["movies"]] == [
            "Swapped",
            "Animals",
            "Doing Life",
        ]

    def test_without_a_radarr_key_the_lists_are_kept(self, app, downloads, tmp_path):
        update(app(streaming_hits=True))
        before = stored(tmp_path)
        body = update(app(api_key="", streaming_hits=True))
        after = stored(tmp_path)
        assert body["partial"] is False
        assert after["region_status"] == before["region_status"]
        assert [m["regions"] for m in after["movies"]] == [
            m["regions"] for m in before["movies"]
        ]
        assert len(downloads) == 1

    @pytest.mark.parametrize("zone", ["Pacific/Kiritimati", "Etc/GMT+12"])
    def test_today_is_the_schedulers(self, app, monkeypatch, zone):
        """These two zones never have the same date."""
        days = []

        class Lists(streaming.StreamingLists):
            def __init__(self, radarr_service, today):
                days.append(today)
                super().__init__(radarr_service, today, sources=[])

        monkeypatch.setattr(streaming, "StreamingLists", Lists)
        update(app(streaming_hits=True, timezone=zone))
        assert days == [datetime.now(pytz.timezone(zone)).date()]


class TestReservedCodes:
    MESSAGE = "reserved for a streaming list"

    def test_the_api_refuses_them(self, app):
        client = app()
        for region in ("XN", "xd"):
            for path in ("current", "history/2026/W44"):
                response = client.get(f"/api/boxoffice/{path}?region={region}")
                assert response.status_code == 400, response.text
                assert self.MESSAGE in response.json()["detail"]

    def test_a_week_is_never_built_from_them(self, app, tmp_path):
        """Not even from a settings file."""
        body = update(app(["domestic", "XN"]))
        assert [s["region"] for s in body["region_status"]] == [""]


PAGES = (
    "/2026W50",
    "/2026W50?region=XN",
    "/overview",
    "/dashboard",
    "/api/widget",
    "/api/widget/json",
)


class TestOldWeeks:
    @pytest.fixture(params=["legacy", "v2", "streaming"])
    def client(self, request, app, tmp_path):
        client = app(streaming_hits=True)
        pages = tmp_path / "weekly_pages"
        pages.mkdir()
        name = {
            "legacy": "one_region_week_v2_1_1.json",
            "v2": "three_region_week_v2_4_1.json",
        }.get(request.param)
        if name:
            week = json.loads((DATA / name).read_text())
            week.update(week=50, generated_at="2026-12-14T10:00:00")
            (pages / "2026W50.json").write_text(json.dumps(week))
        return client

    def test_every_page_loads(self, client, request):
        if "streaming" in request.node.name:
            update(client)
        for page in PAGES:
            response = client.get(page)
            assert response.status_code == 200, page

    def test_it_can_be_refreshed_and_built_again(self, client, tmp_path):
        radarr = FakeRadarr()
        counts = refresh_weekly_data_from_radarr(radarr, tmp_path, True)
        assert counts["weeks_scanned"] <= 1
        assert update(client)["success"] is True
        assert stored(tmp_path)["regions"] == ["", "XN"]
