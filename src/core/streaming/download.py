"""Fetch one published page: under Boxarr's own name, with hard limits."""

import time

import httpx

from ...version import __version__

# A page gets this long in total, however slowly it trickles in.
MAX_SECONDS = 30.0
# And this long without a single byte.
STALL_SECONDS = 10.0
# Unpacked. The largest page read today is under 2 MB.
MAX_BYTES = 20_000_000


class DownloadFailed(Exception):
    """A page was too slow or too large to read."""


def http_get(url: str) -> str:
    """Return a page's text.

    Raises:
        httpx.HTTPError: When the site cannot be reached or answers an error
        DownloadFailed: When the page is over MAX_SECONDS or MAX_BYTES
    """
    deadline = time.monotonic() + MAX_SECONDS
    body = bytearray()
    with httpx.Client(
        headers={"User-Agent": f"Boxarr/{__version__}"},
        timeout=STALL_SECONDS,
        follow_redirects=True,
    ) as client:
        with client.stream("GET", url) as response:
            response.raise_for_status()
            for chunk in response.iter_bytes():
                body += chunk
                if len(body) > MAX_BYTES:
                    raise DownloadFailed(f"{url} is over {MAX_BYTES:,} bytes")
                if time.monotonic() > deadline:
                    raise DownloadFailed(f"{url} took over {MAX_SECONDS:.0f} seconds")
            encoding = response.charset_encoding or "utf-8"
    try:
        return body.decode(encoding, errors="replace").lstrip("\ufeff")
    except LookupError:  # a charset Python does not know
        return body.decode("utf-8", errors="replace").lstrip("\ufeff")
