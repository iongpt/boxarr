"""Radarr API client for movie management."""

import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from inspect import signature
from typing import Any, Dict, List, Optional, Tuple, Union, cast

import httpx

from ..utils.config import settings
from ..utils.logger import get_logger
from .exceptions import (
    RadarrAuthenticationError,
    RadarrConnectionError,
    RadarrError,
    RadarrNotFoundError,
)
from .models import MovieStatus

logger = get_logger(__name__)


@dataclass
class QualityProfile:
    """Represents a Radarr quality profile - supports all versions."""

    id: int
    name: str
    upgradeAllowed: bool = False
    cutoff: int = 0
    items: List[Dict] = field(default_factory=list)
    # Additional fields for newer Radarr versions (v3+)
    minFormatScore: int = 0
    cutoffFormatScore: int = 0
    minUpgradeFormatScore: int = 0  # Added for v4+
    formatItems: List[Dict] = field(default_factory=list)
    language: Optional[Dict] = None


@dataclass
class RadarrMovie:
    """Represents a movie in Radarr."""

    id: int
    title: str
    tmdbId: int
    imdbId: Optional[str] = None
    year: Optional[int] = None
    status: Optional[MovieStatus] = None
    overview: Optional[str] = None
    hasFile: bool = False
    monitored: bool = True
    isAvailable: bool = False
    qualityProfileId: Optional[int] = None
    rootFolderPath: Optional[str] = None
    movieFile: Optional[Dict] = None
    images: List[Dict] = field(default_factory=list)
    genres: List[str] = field(default_factory=list)
    runtime: Optional[int] = None
    original_language: Optional[str] = None
    _raw_data: Optional[Dict] = field(default=None, repr=False)

    @property
    def poster_url(self) -> Optional[str]:
        """Get poster URL if available."""
        for image in self.images:
            if image.get("coverType") == "poster":
                url = image.get("remoteUrl")
                return url if isinstance(url, str) else None
        return None

    @property
    def file_quality(self) -> Optional[str]:
        """Get file quality if movie has file."""
        if self.movieFile:
            quality = self.movieFile.get("quality", {})
            quality_obj = quality.get("quality", {})
            if isinstance(quality_obj, dict):
                name = quality_obj.get("name")
                return name if isinstance(name, str) else None
        return None

    @property
    def file_size_gb(self) -> Optional[float]:
        """Get file size in GB if movie has file."""
        if self.movieFile:
            size_bytes = self.movieFile.get("size", 0)
            if isinstance(size_bytes, (int, float)) and size_bytes > 0:
                return round(size_bytes / (1024**3), 2)
        return None


# Each holds one Radarr's data at a time, with the (url, api_key) it came from
# as "source": it is served only to that Radarr (#137). After the URL or key
# changes in /setup, the previous Radarr's library or quality profiles - whose
# ids the new one does not know - are never handed out as the new one's.
_movies_cache: Dict[str, Any] = {"ts": 0.0, "data": [], "source": None}
_profiles_cache: Dict[str, Any] = {"ts": 0.0, "data": [], "source": None}

# Longest wait for a TCP connection to Radarr. The read timeout stays at
# radarr_timeout, which large libraries need for /api/v3/movie (#62), but an
# unreachable host fails within this many seconds (#138).
RADARR_CONNECT_TIMEOUT = 10.0


class LibraryDownloadPending(RadarrError):
    """Another caller's library download did not finish within the wait given."""


class _LibraryDownload:
    """One download of the Radarr library, shared by every caller waiting on it."""

    def __init__(self, number: int, source: Tuple[str, str], generation: int):
        self.number = number
        self.source = source
        self.generation = generation
        self.started = time.time()
        self.began = time.monotonic()
        self.done = threading.Event()
        self.movies: Optional[List[RadarrMovie]] = None
        self.error: Optional[BaseException] = None


# Each Radarr's library is downloaded by one thread at a time (#138): routes
# run in the threadpool, and without this every cache miss arriving together
# would fetch the whole /api/v3/movie list - or wait out a hung Radarr - on its
# own. Downloads are keyed by (url, api_key), so a hung Radarr never holds up
# a request to another one (the URL the user just fixed in /setup).
# The lock guards the values below and the cache; it is never held while
# Radarr is being asked.
_library_lock = threading.Lock()
_library_downloads: Dict[Tuple[str, str], _LibraryDownload] = {}
_library_downloads_started = 0
# The number of the download the cache holds: a download of another Radarr
# that finishes after a newer one is not stored over it.
_library_cached_number = 0
# Bumped when the cache is invalidated, so a download that began before (and
# so may predate an added movie) is not stored over the invalidation.
_library_generation = 0


def _cached_library(source: Tuple[str, str], ttl: float) -> Optional[List[RadarrMovie]]:
    """Return the cached library of ``source`` while it is fresh, else None."""
    cache = _movies_cache
    if (
        cache["data"]
        and cache.get("source") == source
        and (time.time() - cache["ts"]) < ttl
    ):
        return cast(List[RadarrMovie], cache["data"])
    return None


def _claim_library_download(
    source: Tuple[str, str],
    ignore_cache: bool,
    ttl: float,
    wait: Optional[float] = None,
) -> Union[List[RadarrMovie], _LibraryDownload]:
    """Return the library, or the download the caller is to run to get it.

    The library is the cached one while fresh, unless ``ignore_cache``, or the
    result of a download of the same Radarr already under way - its failure
    included, so a hung Radarr is waited out once, not once per caller in turn.
    A caller that bypasses the cache takes that failure too (Radarr failed
    after it asked), but only the movies of a download that began after it
    asked; no caller takes the movies of a download that began before the
    cache was last invalidated. A download of another Radarr is neither waited
    for nor taken, and a library cached from another Radarr is not served
    (#137).

    With ``wait``, a download under way is waited for until ``wait`` seconds
    after it began, then LibraryDownloadPending is raised: a status poll then
    answers at once instead of holding a worker thread while Radarr hangs.
    """
    global _library_downloads_started
    with _library_lock:
        asked_after = _library_downloads_started
    while True:
        with _library_lock:
            # A fresh cache is served at once, even while a bypass downloads.
            cached = None if ignore_cache else _cached_library(source, ttl)
            if cached is not None:
                return cached
            download = _library_downloads.get(source)
            if download is None:
                _library_downloads_started += 1
                download = _LibraryDownload(
                    _library_downloads_started, source, _library_generation
                )
                _library_downloads[source] = download
                return download
            # Not the movies of a download that predates an invalidation (an
            # add): they are not cached, and nor are they handed out.
            shares_movies = download.generation == _library_generation and (
                not ignore_cache or download.number > asked_after
            )
        timeout = None
        if wait is not None:
            timeout = max(0.0, download.began + wait - time.monotonic())
        if not download.done.wait(timeout):
            raise LibraryDownloadPending(
                "Radarr has not sent its library yet; another request is "
                "still waiting for it"
            )
        if download.error is not None:
            raise download.error
        if shares_movies:
            return download.movies or []


def _finish_library_download(download: _LibraryDownload) -> None:
    """Cache what ``download`` fetched, and hand it to everyone waiting."""
    global _library_cached_number
    with _library_lock:
        if (
            download.movies is not None
            and download.generation == _library_generation
            and download.number > _library_cached_number
        ):
            _movies_cache["data"] = download.movies
            _movies_cache["ts"] = download.started
            _movies_cache["source"] = download.source
            _library_cached_number = download.number
        if _library_downloads.get(download.source) is download:
            del _library_downloads[download.source]
    download.done.set()


def _invalidate_library_cache() -> None:
    """Forget the cached library; a download already under way is not stored."""
    global _library_generation
    with _library_lock:
        _library_generation += 1
        _movies_cache["ts"] = 0.0
        _movies_cache["data"] = []


# Language vocabulary is cached per instance, keyed by (url, api_key): the
# connection test builds throwaway services against arbitrary URLs, and a
# keyless cache would let that poison the list served for the configured one.
_languages_cache: Dict[str, Dict[str, Any]] = {}


def get_all_movies_with_optional_cache_bypass(
    radarr_service: Any, ignore_cache: bool = False
) -> List[RadarrMovie]:
    """Fetch movies while tolerating test doubles without ``ignore_cache`` support."""
    get_all_movies = radarr_service.get_all_movies

    if not ignore_cache:
        return cast(List[RadarrMovie], get_all_movies())

    try:
        if "ignore_cache" in signature(get_all_movies).parameters:
            return cast(List[RadarrMovie], get_all_movies(ignore_cache=True))
    except (TypeError, ValueError):
        pass

    return cast(List[RadarrMovie], get_all_movies())


class RadarrService:
    """Service for interacting with Radarr API."""

    MAX_GET_ATTEMPTS = 3
    RETRY_BACKOFF_SECONDS = (2, 4)
    RETRYABLE_STATUS_CODES = frozenset({429, 502, 503, 504})

    def __init__(
        self,
        url: Optional[str] = None,
        api_key: Optional[str] = None,
        http_client: Optional[httpx.Client] = None,
        timeout: Optional[float] = None,
    ):
        """
        Initialize Radarr service.

        Args:
            url: Radarr URL (defaults to config)
            api_key: Radarr API key (defaults to config)
            http_client: Optional HTTP client for testing
            timeout: Seconds to wait for Radarr (defaults to radarr_timeout)
        """
        self.url = (url or str(settings.radarr_url)).rstrip("/")
        self.api_key = api_key or settings.radarr_api_key

        if not self.api_key:
            raise RadarrAuthenticationError("Radarr API key not provided")

        if timeout is None:
            timeout = getattr(settings, "radarr_timeout", 120.0)
        self.client = http_client or httpx.Client(
            base_url=self.url,
            headers={"X-Api-Key": self.api_key},
            timeout=httpx.Timeout(
                timeout, connect=min(RADARR_CONNECT_TIMEOUT, timeout)
            ),
            follow_redirects=True,
        )

        self._quality_profiles: Optional[List[QualityProfile]] = None

    def __enter__(self):
        """Context manager entry."""
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """Context manager exit."""
        self.close()

    def close(self) -> None:
        """Close HTTP client."""
        if self.client:
            self.client.close()

    def _send_with_retry(self, method: str, endpoint: str, **kwargs) -> httpx.Response:
        """Send an HTTP request, retrying transient upstream errors on GETs."""
        max_attempts = self.MAX_GET_ATTEMPTS if method.upper() == "GET" else 1
        response = None
        for attempt in range(1, max_attempts + 1):
            response = self.client.request(method, endpoint, **kwargs)
            if (
                response.status_code in self.RETRYABLE_STATUS_CODES
                and attempt < max_attempts
            ):
                delay = self.RETRY_BACKOFF_SECONDS[attempt - 1]
                logger.warning(
                    "Radarr %s %s returned HTTP %s (attempt %d/%d), retrying in %ds",
                    method,
                    endpoint,
                    response.status_code,
                    attempt,
                    max_attempts,
                    delay,
                )
                time.sleep(delay)
                continue
            break
        return response

    def _make_request(self, method: str, endpoint: str, **kwargs) -> httpx.Response:
        """
        Make HTTP request to Radarr API.

        Args:
            method: HTTP method
            endpoint: API endpoint
            **kwargs: Additional request arguments

        Returns:
            HTTP response

        Raises:
            RadarrError: On API errors
        """
        try:
            response = self._send_with_retry(method, endpoint, **kwargs)

            if response.status_code == 401:
                raise RadarrAuthenticationError("Invalid API key")
            elif response.status_code == 404:
                raise RadarrNotFoundError(f"Resource not found: {endpoint}")

            response.raise_for_status()
            return response

        except httpx.ConnectError as e:
            logger.error(f"Failed to connect to Radarr: {e}")
            raise RadarrConnectionError(
                f"Cannot connect to Radarr at {self.url}"
            ) from e
        except httpx.HTTPError as e:
            # Include response details when available to aid debugging
            try:
                resp = e.response  # type: ignore[attr-defined]
                body = None
                if resp is not None:
                    # Prefer JSON message when present
                    try:
                        j = resp.json()
                        # Radarr usually returns {"message": "..."} or {"errors": [...]}
                        if isinstance(j, dict):
                            if "message" in j:
                                body = str(j.get("message"))
                            elif "errors" in j and isinstance(j.get("errors"), list):
                                body = "; ".join(str(x) for x in j.get("errors")[:3])
                    except Exception:
                        # Fall back to raw text (trim to avoid log spam)
                        body = resp.text[:300]
                logger.error(
                    "Radarr API error: %s (status %s) %s",
                    e,
                    getattr(resp, "status_code", "unknown"),
                    f"- {body}" if body else "",
                )
            except Exception:
                logger.error(f"Radarr API error: {e}")
            raise RadarrError(f"Radarr API error: {e}") from e
        except RadarrError:
            # Re-raise intentionally thrown Radarr* errors
            raise
        except Exception as e:
            logger.error(f"Unexpected Radarr API error: {e}")
            raise RadarrError(f"Radarr API error: {e}") from e

    def test_connection(self) -> bool:
        """
        Test connection to Radarr.

        Returns:
            True if connection successful
        """
        try:
            response = self._make_request("GET", "/api/v3/system/status")
            return response.status_code == 200
        except RadarrError:
            return False
        except Exception:
            return False

    def get_all_movies(
        self, ignore_cache: bool = False, wait: Optional[float] = None
    ) -> List[RadarrMovie]:
        """
        Get all movies from Radarr.

        Args:
            ignore_cache: Fetch a library newer than this call
            wait: Wait for another caller's download of the library only until
                this many seconds after it began, then raise
                LibraryDownloadPending (default: until it finishes)

        Returns:
            List of RadarrMovie objects
        """
        # Simple in-memory TTL cache (shared across service instances)
        try:
            ttl = getattr(settings, "radarr_cache_ttl_seconds", 120)
        except Exception:
            ttl = 120

        claimed = _claim_library_download(
            (self.url, self.api_key), ignore_cache, ttl, wait
        )
        if not isinstance(claimed, _LibraryDownload):
            return claimed  # cached, or downloaded by another caller
        download = claimed

        try:
            response = self._make_request("GET", "/api/v3/movie")
            movies: List[RadarrMovie] = []

            for movie_data in response.json():
                movie = self._parse_movie(movie_data)
                movies.append(movie)
            download.movies = movies
        except BaseException as e:
            download.error = e
            raise
        finally:
            _finish_library_download(download)

        logger.info(f"Fetched {len(movies)} movies from Radarr")
        return movies

    # Tag management helpers
    def get_tags(self) -> List[Dict[str, Any]]:
        """Fetch all tags from Radarr."""
        response = self._make_request("GET", "/api/v3/tag")
        data = response.json()
        return data if isinstance(data, list) else []

    def get_tag_by_label(self, label: str) -> Optional[Dict[str, Any]]:
        """Find a tag by its label (case-insensitive)."""
        try:
            tags = self.get_tags()
            for tag in tags:
                if (
                    isinstance(tag, dict)
                    and tag.get("label", "").lower() == label.lower()
                ):
                    return tag
        except Exception:
            pass
        return None

    def create_tag(self, label: str) -> Optional[int]:
        """Create a new tag and return its ID."""
        response = self._make_request("POST", "/api/v3/tag", json={"label": label})
        tag = response.json()
        if isinstance(tag, dict):
            tag_id = tag.get("id")
            if isinstance(tag_id, int):
                return tag_id
            # Some Radarr versions may return string IDs; attempt to cast
            if isinstance(tag_id, (str, bytes)):
                try:
                    return int(str(tag_id))
                except Exception:
                    return None
        return None

    def ensure_tag(self, label: str) -> Optional[int]:
        """Ensure a tag with given label exists in Radarr and return its ID."""
        existing = self.get_tag_by_label(label)
        if existing and isinstance(existing, dict):
            ex_id = existing.get("id")
            if isinstance(ex_id, int):
                return ex_id
            if isinstance(ex_id, (str, bytes)):
                try:
                    return int(str(ex_id))
                except Exception:
                    return None
        try:
            return self.create_tag(label)
        except Exception as e:
            logger.warning(f"Failed to create tag '{label}': {e}")
            return None

    def get_movie(self, movie_id: int) -> RadarrMovie:
        """
        Get specific movie by ID.

        Args:
            movie_id: Radarr movie ID

        Returns:
            RadarrMovie object
        """
        response = self._make_request("GET", f"/api/v3/movie/{movie_id}")
        return self._parse_movie(response.json())

    def search_movie(self, term: str) -> List[Dict[str, Any]]:
        """
        Search for movies using Radarr's search.

        Args:
            term: Search term

        Returns:
            List of search results
        """
        response = self._make_request(
            "GET", "/api/v3/movie/lookup", params={"term": term}
        )
        result = response.json()
        return result if isinstance(result, list) else []

    def add_movie(
        self,
        tmdb_id: int,
        quality_profile_id: Optional[int] = None,
        root_folder: Optional[str] = None,
        monitored: bool = True,
        search_for_movie: Optional[bool] = None,
    ) -> RadarrMovie:
        """
        Add movie to Radarr.

        Args:
            tmdb_id: TMDB ID of movie
            quality_profile_id: Quality profile ID
            root_folder: Root folder path
            monitored: Whether to monitor movie
            search_for_movie: Whether to search for movie immediately

        Returns:
            Added movie
        """
        # Get movie info from TMDB lookup
        search_results = self.search_movie(f"tmdb:{tmdb_id}")
        if not search_results:
            raise RadarrNotFoundError(f"Movie with TMDB ID {tmdb_id} not found")

        movie_info = search_results[0]

        # Use defaults from config if not specified
        if quality_profile_id is None:
            profiles = self.get_quality_profiles()
            default_profile = next(
                (
                    p
                    for p in profiles
                    if p.name == settings.radarr_quality_profile_default
                ),
                profiles[0] if profiles else None,
            )
            quality_profile_id = default_profile.id if default_profile else 1

        if root_folder is None:
            root_folder = str(settings.radarr_root_folder)

        if search_for_movie is None:
            search_for_movie = settings.radarr_search_for_movie

        # Prepare movie data
        add_options: Dict[str, Any] = {
            "searchForMovie": search_for_movie,
            "monitor": settings.radarr_monitor_option.value,
        }

        movie_data: Dict[str, Any] = {
            **movie_info,
            "qualityProfileId": quality_profile_id,
            "rootFolderPath": root_folder,
            "monitored": monitored,
            "addOptions": add_options,
        }

        # Radarr expects minimumAvailability at the top level of the movie payload.
        # Only include it when the UI toggle is enabled and the value is supported
        # by the Radarr API (older values like preDb are not accepted by v3+).
        try:
            if getattr(settings, "radarr_minimum_availability_enabled", False):
                avail = getattr(settings, "radarr_minimum_availability", None)
                # Accept only supported values for v3+ API
                allowed = {"announced", "inCinemas", "released"}
                value = getattr(avail, "value", None) or str(avail or "").strip()
                if value in allowed:
                    movie_data["minimumAvailability"] = value
                else:
                    # Fallback to a safe default when encountering unsupported value
                    logger.warning(
                        "Unsupported minimumAvailability '%s'; defaulting to 'announced'",
                        value,
                    )
                    movie_data["minimumAvailability"] = "announced"
        except Exception:
            # Never let availability decoration break add flow
            pass

        # Apply auto-tagging if enabled
        try:
            if settings.boxarr_features_auto_tag_enabled:
                label = settings.boxarr_features_auto_tag_text
                if isinstance(label, str) and label.strip():
                    tag_id = self.ensure_tag(label.strip())
                    if tag_id is not None:
                        movie_data["tags"] = [tag_id]
            else:
                # Explicitly set empty tags to avoid any defaults
                movie_data["tags"] = []
        except Exception as e:
            logger.warning(f"Auto-tagging skipped due to error: {e}")

        response = self._make_request("POST", "/api/v3/movie", json=movie_data)
        added_movie = self._parse_movie(response.json())

        logger.info(f"Added movie to Radarr: {added_movie.title}")
        # Invalidate library cache so new movie is visible immediately
        try:
            _invalidate_library_cache()
        except Exception:
            pass
        return added_movie

    def update_movie(self, movie: RadarrMovie) -> RadarrMovie:
        """
        Update movie in Radarr.

        Args:
            movie: Movie to update

        Returns:
            Updated movie
        """
        # Use the raw data if available, otherwise construct minimal object
        if hasattr(movie, "_raw_data") and movie._raw_data:
            movie_dict = movie._raw_data.copy()
            # Update the changed fields
            movie_dict["qualityProfileId"] = movie.qualityProfileId
            movie_dict["monitored"] = movie.monitored
            movie_dict["rootFolderPath"] = movie.rootFolderPath
        else:
            # Fallback: Get the full movie data first
            current_movie = self.get_movie(movie.id)
            if hasattr(current_movie, "_raw_data") and current_movie._raw_data:
                movie_dict = current_movie._raw_data.copy()
                movie_dict["qualityProfileId"] = movie.qualityProfileId
            else:
                # Last resort: construct minimal object
                movie_dict = {
                    "id": movie.id,
                    "title": movie.title,
                    "tmdbId": movie.tmdbId,
                    "qualityProfileId": movie.qualityProfileId,
                    "monitored": movie.monitored,
                    "rootFolderPath": movie.rootFolderPath,
                }

        response = self._make_request(
            "PUT", f"/api/v3/movie/{movie.id}", json=movie_dict
        )

        updated_movie = self._parse_movie(response.json())
        logger.info(f"Updated movie in Radarr: {updated_movie.title}")
        return updated_movie

    def upgrade_movie_quality(
        self, movie_id: int, quality_profile_id: int
    ) -> RadarrMovie:
        """
        Upgrade movie quality profile.

        Args:
            movie_id: Movie ID
            quality_profile_id: New quality profile ID

        Returns:
            Updated movie
        """
        movie = self.get_movie(movie_id)
        movie.qualityProfileId = quality_profile_id
        return self.update_movie(movie)

    def delete_movie(self, movie_id: int, delete_files: bool = False) -> None:
        """
        Delete movie from Radarr.

        Args:
            movie_id: Movie ID to delete
            delete_files: Whether to delete files
        """
        params = {"deleteFiles": str(delete_files).lower()}
        self._make_request("DELETE", f"/api/v3/movie/{movie_id}", params=params)
        logger.info(f"Deleted movie {movie_id} from Radarr")

    def get_quality_profiles(self, ignore_cache: bool = False) -> List[QualityProfile]:
        """
        Get quality profiles from Radarr.

        Returns:
            List of QualityProfile objects
        """
        # Prefer global cache with TTL to reduce repeated fetches
        try:
            ttl = getattr(settings, "radarr_cache_ttl_seconds", 120)
        except Exception:
            ttl = 120

        now = __import__("time").time()
        source = (self.url, self.api_key)
        if (
            not ignore_cache
            and _profiles_cache["data"]
            and _profiles_cache.get("source") == source
            and (now - _profiles_cache["ts"]) < ttl
        ):
            return cast(List[QualityProfile], _profiles_cache["data"])

        response = self._make_request("GET", "/api/v3/qualityProfile")
        profiles: List[QualityProfile] = []
        for profile in response.json():
            # Only extract the fields we need, ignore extra fields from newer Radarr versions
            filtered_profile = {
                "id": profile.get("id"),
                "name": profile.get("name"),
                "upgradeAllowed": profile.get("upgradeAllowed", False),
                "cutoff": profile.get("cutoff", 0),
                "items": profile.get("items", []),
                "minFormatScore": profile.get("minFormatScore", 0),
                "cutoffFormatScore": profile.get("cutoffFormatScore", 0),
                "minUpgradeFormatScore": profile.get("minUpgradeFormatScore", 0),
                "formatItems": profile.get("formatItems", []),
                "language": profile.get("language"),
            }
            profiles.append(QualityProfile(**filtered_profile))

        _profiles_cache["data"] = profiles
        _profiles_cache["ts"] = now
        _profiles_cache["source"] = source
        self._quality_profiles = profiles
        return profiles

    def get_languages(self, ignore_cache: bool = False) -> List[str]:
        """
        Get the language names this Radarr instance can report for a movie.

        These are the only values the auto-add language filter can ever match,
        since it compares against ``originalLanguage.name``. The pseudo-entries
        Any/Original/Unknown (id <= 0) are release-tagging values and excluded.

        Returns:
            Sorted language names, or an empty list on any failure so callers
            fall back to the bundled vocabulary.
        """
        try:
            ttl = getattr(settings, "radarr_cache_ttl_seconds", 120)
        except Exception:
            ttl = 120

        cache_key = f"{self.url}|{self.api_key}"
        now = time.time()
        cached = _languages_cache.get(cache_key)
        if (
            not ignore_cache
            and cached
            and cached["data"]
            and (now - cached["ts"]) < ttl
        ):
            return cast(List[str], cached["data"])

        try:
            response = self._make_request("GET", "/api/v3/language")
            languages = sorted(
                {
                    str(item["name"]).strip()
                    for item in response.json()
                    if isinstance(item, dict)
                    and item.get("name")
                    and int(item.get("id", 0)) > 0
                },
                key=str.casefold,
            )
        except Exception as e:
            logger.warning(f"Could not fetch languages from Radarr: {e}")
            return []

        _languages_cache[cache_key] = {"ts": now, "data": languages}
        return languages

    def get_quality_profile_by_name(self, name: str) -> Optional[QualityProfile]:
        """
        Get quality profile by name.

        Args:
            name: Profile name

        Returns:
            QualityProfile or None if not found
        """
        profiles = self.get_quality_profiles()
        for profile in profiles:
            if profile.name.lower() == name.lower():
                return profile
        return None

    def search_movie_by_title(self, title: str) -> Optional[RadarrMovie]:
        """
        Search for movie in library by title.

        Args:
            title: Movie title to search

        Returns:
            First matching movie or None
        """
        movies = self.get_all_movies()
        title_lower = title.lower()

        # Exact match
        for movie in movies:
            if movie.title.lower() == title_lower:
                return movie

        # Partial match
        for movie in movies:
            if title_lower in movie.title.lower():
                return movie

        return None

    def _parse_movie(self, data: Dict[str, Any]) -> RadarrMovie:
        """
        Parse movie data into RadarrMovie object.

        Args:
            data: Raw movie data from API

        Returns:
            RadarrMovie object
        """
        return RadarrMovie(
            id=data["id"],
            title=data["title"],
            tmdbId=data.get("tmdbId", 0),
            imdbId=data.get("imdbId"),
            year=data.get("year"),
            status=MovieStatus(data["status"]) if "status" in data else None,
            overview=data.get("overview"),
            hasFile=data.get("hasFile", False),
            monitored=data.get("monitored", True),
            isAvailable=data.get("isAvailable", False),
            qualityProfileId=data.get("qualityProfileId"),
            rootFolderPath=data.get("rootFolderPath"),
            movieFile=data.get("movieFile"),
            images=data.get("images", []),
            genres=data.get("genres", []),
            runtime=data.get("runtime"),
            original_language=(
                data.get("originalLanguage", {}).get("name")
                if isinstance(data.get("originalLanguage"), dict)
                else None
            ),
            _raw_data=data,  # Store the complete raw data
        )

    def get_system_status(self) -> Dict[str, Any]:
        """
        Get Radarr system status.

        Returns:
            System status information
        """
        response = self._make_request("GET", "/api/v3/system/status")
        result = response.json()
        return result if isinstance(result, dict) else {}

    def get_root_folders(self) -> List[Dict[str, Any]]:
        """
        Get root folders configured in Radarr.
        Routes expect this method.

        Returns:
            List of root folder configurations

        Raises:
            RadarrError: If request fails
        """
        response = self._make_request("GET", "/api/v3/rootFolder")
        result = response.json()
        return result if isinstance(result, list) else []

    def get_root_folder_paths(self) -> List[str]:
        """
        Get just the paths of configured root folders.

        Returns:
            List of root folder paths

        Raises:
            RadarrError: If request fails
        """
        folders = self.get_root_folders()
        return [f["path"] for f in folders if "path" in f]

    def search_movie_tmdb(self, title: str) -> List[Dict[str, Any]]:
        """
        Search for a movie on TMDB via Radarr.
        Kept for compatibility: nothing in Boxarr calls it any more; picks go
        through src.core.tmdb_pick.

        Args:
            title: Movie title to search

        Returns:
            List of search results from TMDB

        Raises:
            RadarrError: If search fails
        """
        # Use existing search_movie method
        return self.search_movie(title)

    def update_movie_quality_profile(
        self, movie_id: int, profile_id: int
    ) -> RadarrMovie:
        """
        Update a movie's quality profile.
        Routes expect this method.

        Args:
            movie_id: Movie ID in Radarr
            profile_id: New quality profile ID

        Returns:
            Updated movie object

        Raises:
            RadarrError: If update fails
        """
        # Use existing upgrade_movie_quality method
        return self.upgrade_movie_quality(movie_id, profile_id)

    def trigger_movie_search(self, movie_id: int) -> bool:
        """
        Trigger a search for a specific movie in Radarr.

        Args:
            movie_id: Movie ID in Radarr

        Returns:
            True if command was successfully sent

        Raises:
            RadarrError: If command fails
        """
        try:
            # Send command to Radarr to search for the movie
            command_data = {"name": "MoviesSearch", "movieIds": [movie_id]}

            response = self._make_request("POST", "/api/v3/command", json=command_data)

            # Check if command was accepted
            result = response.json()
            return result.get("status") in ["queued", "started", "completed"]
        except Exception as e:
            logger.error(f"Failed to trigger search for movie {movie_id}: {e}")
            return False
