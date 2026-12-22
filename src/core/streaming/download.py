"""Fetch one published page: under Boxarr's own name, with hard limits."""

import time
import zlib
from typing import Dict, Iterator, Tuple

import httpx

from ...version import __version__

# A page gets this long in total once its site answers, however slowly it
# trickles in.
MAX_SECONDS = 30.0
# And this long without a single byte.
STALL_SECONDS = 10.0
# Unpacked. The largest page read today is under 2 MB.
MAX_BYTES = 20_000_000
MAX_REDIRECTS = 3
# A page this recent is not downloaded again: filling many past weeks from the
# dashboard is one request, and so one run, per week.
KEEP_SECONDS = 600.0

_PIECE_BYTES = 65_536

# URL -> (when it was downloaded, text): one page per source.
_recent: Dict[str, Tuple[float, str]] = {}


class DownloadFailed(Exception):
    """A page could not be read within Boxarr's limits."""


def recent_get(url: str) -> str:
    """Return a page's text, downloaded now or in the last KEEP_SECONDS.

    Raises:
        As http_get; a failed download is not remembered
    """
    now = time.monotonic()
    page = _recent.get(url)
    if page is None or now - page[0] > KEEP_SECONDS:
        page = _recent[url] = (now, http_get(url))
    return page[1]


def forget(url: str) -> None:
    """Download a page again next time: what was kept of it is no use."""
    _recent.pop(url, None)


def http_get(url: str) -> str:
    """Return a page's text.

    Raises:
        httpx.HTTPError: When the site cannot be reached or answers an error
        DownloadFailed: When the page is too slow, too large, incomplete or
            packed in a way Boxarr did not ask for, or when the site sends
            Boxarr around too often or away from https
        UnicodeDecodeError: When the page is not in the encoding it names
    """
    deadline = time.monotonic() + MAX_SECONDS
    # What is read here decides what is added to Radarr, so redirects are
    # followed by hand: none may leave https.
    with httpx.Client(
        headers={"User-Agent": f"Boxarr/{__version__}", "Accept-Encoding": "gzip"},
        timeout=STALL_SECONDS,
        follow_redirects=False,
    ) as client:
        request = client.build_request("GET", url)
        for _ in range(MAX_REDIRECTS + 1):
            response = client.send(request, stream=True)
            try:
                if response.next_request is None:
                    response.raise_for_status()
                    return _text(response, deadline)
                if request.url.scheme == "https" != response.next_request.url.scheme:
                    raise DownloadFailed(f"{url} leads away from https")
                request = response.next_request
            finally:
                response.close()
            _in_time(url, deadline)
    raise DownloadFailed(f"{url} redirects more than {MAX_REDIRECTS} times")


def _in_time(url: object, deadline: float) -> None:
    if time.monotonic() > deadline:
        raise DownloadFailed(f"{url} took over {MAX_SECONDS:.0f} seconds")


def _text(response: httpx.Response, deadline: float) -> str:
    body = bytearray()
    for piece in _unpacked(response):
        body += piece
        if len(body) > MAX_BYTES:
            raise DownloadFailed(f"{response.url} is over {MAX_BYTES:,} bytes")
        _in_time(response.url, deadline)
    try:
        text = body.decode(response.charset_encoding or "utf-8")
    except LookupError:  # a charset Python does not know
        text = body.decode("utf-8")
    return text.lstrip("\ufeff")


def _unpacked(response: httpx.Response) -> Iterator[bytes]:
    """Yield the body in small pieces, so that no answer unpacks all at once.

    Each piece comes as it arrives: asking for pieces of a given size would
    wait for a slow page to fill one, out of reach of the deadline.
    """
    packed = response.headers.get("Content-Encoding", "identity").strip().lower()
    if packed == "identity":
        yield from response.iter_raw()
        return
    if packed != "gzip":
        raise DownloadFailed(f"{response.url} is packed as {packed!r}")
    unpacker = zlib.decompressobj(16 + zlib.MAX_WBITS)
    for piece in response.iter_raw():
        while piece:
            yield unpacker.decompress(piece, _PIECE_BYTES)
            piece = unpacker.unconsumed_tail
    yield unpacker.flush()
    if not unpacker.eof:
        raise DownloadFailed(f"{response.url} ended early")
