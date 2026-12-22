"""Pytest configuration file for Boxarr tests."""

import sys
from pathlib import Path

import pytest

# Add src directory to Python path
project_root = Path(__file__).parent.parent
src_path = project_root / "src"
sys.path.insert(0, str(project_root))
sys.path.insert(0, str(src_path))


@pytest.fixture(autouse=True)
def _forget_streaming_pages():
    """No test sees a page another one downloaded (src.core.streaming.download).

    Only once a test has loaded that module: some tests check what importing
    Boxarr does.
    """
    yield
    download = sys.modules.get("src.core.streaming.download")
    if download is not None:
        download._recent.clear()
