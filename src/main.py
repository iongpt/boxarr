#!/usr/bin/env python3
"""Main entry point for Boxarr application."""

import argparse
import asyncio
import signal
import sys
import threading
from pathlib import Path
from typing import Optional

import uvicorn

from src.utils.logger import apply_log_level, parse_log_level, setup_logging

# Setup logging first, before any other imports that might use logging
setup_logging()

from src.api.app import create_app_with_scheduler  # noqa: E402
from src.api.auth.cli import auth_reset_command, hash_password_command  # noqa: E402
from src.core.radarr import RadarrService  # noqa: E402
from src.core.region_charts import is_streaming  # noqa: E402
from src.core.scheduler import BoxarrScheduler  # noqa: E402
from src.utils.config import settings, use_config_file  # noqa: E402
from src.utils.logger import get_logger  # noqa: E402

logger = get_logger(__name__)


class _ArgumentParser(argparse.ArgumentParser):
    """argparse, except that some flags answer only to their full spelling.

    argparse accepts any unambiguous prefix of a flag. ``--auth-reset``
    changes auth.json, so ``--a`` must stay the error it always was, and
    ``--hash-password`` must not make ``--h`` ambiguous with ``--help``.
    """

    exact_only = frozenset({"--hash-password", "--auth-reset"})

    def _get_option_tuples(self, option_string):
        # Only prefix matches come through here; an exact spelling is looked
        # up before. Each tuple starts with the matching action.
        return [
            option
            for option in super()._get_option_tuples(option_string)
            if not self.exact_only.intersection(
                getattr(option[0], "option_strings", ())
            )
        ]


def server_config(app) -> uvicorn.Config:
    """Return the uvicorn configuration Boxarr serves ``app`` with.

    ``proxy_headers=False``: the app runs uvicorn's proxy-header middleware
    itself, with the same FORWARDED_ALLOW_IPS list, behind a recorder of the
    socket peer that uvicorn's would hide (#151, src/api/client_address.py).
    """
    return uvicorn.Config(
        app=app,
        host=settings.boxarr_host,
        port=settings.boxarr_port,
        log_level=settings.log_level.lower(),
        access_log=True,
        proxy_headers=False,
    )


class BoxarrApplication:
    """Main application class."""

    def __init__(self):
        """Initialize application."""
        self.scheduler = None
        self.app = None
        self._shutdown_event = asyncio.Event()
        self.radarr_check: Optional[threading.Thread] = None

    @staticmethod
    def _check_radarr_connection() -> None:
        """Log whether Radarr answers (runs on a thread of its own)."""
        try:
            with RadarrService() as radarr:
                if not radarr.test_connection():
                    logger.warning("Failed to connect to Radarr - check configuration")
                else:
                    logger.info(
                        f"Successfully connected to Radarr at {settings.radarr_url}"
                    )
        except Exception as e:
            logger.warning(f"Radarr connection failed: {e}")
            logger.info("Please check configuration via web UI")

    async def startup(self):
        """Application startup."""
        logger.info("Starting Boxarr application")

        # Check if configured
        if not settings.is_configured:
            logger.info("No configuration found - starting in setup mode")
            logger.info("Please visit http://localhost:8888 to configure Boxarr")
            # Don't exit - allow API to start so user can configure via web UI
        else:
            # Test Radarr connection only if configured. In the background: a
            # Radarr that hangs must not keep the port closed, and the container
            # unreachable, for radarr_timeout (#138).
            self.radarr_check = threading.Thread(
                target=self._check_radarr_connection,
                name="radarr-startup-check",
                daemon=True,
            )
            self.radarr_check.start()

        # Scheduler will be initialized in app creation
        if settings.is_configured and settings.boxarr_scheduler_enabled:
            logger.info("Scheduler will be started with the application")

        logger.info("Boxarr startup complete")

    async def shutdown(self):
        """Application shutdown."""
        logger.info("Shutting down Boxarr")

        # Scheduler cleanup is handled by FastAPI shutdown event
        self._shutdown_event.set()
        logger.info("Boxarr shutdown complete")

    def handle_signal(self, sig):
        """Handle shutdown signals."""
        logger.info(f"Received signal {sig}")
        asyncio.create_task(self.shutdown())

    async def run_api(self):
        """Run FastAPI application."""
        self.app = create_app_with_scheduler()

        server = uvicorn.Server(server_config(self.app))

        # Start server in background
        asyncio.create_task(server.serve())

        # Wait for shutdown
        await self._shutdown_event.wait()

        # Stop server
        await server.shutdown()

    async def run_cli(self):
        """Run in CLI mode (no API)."""
        logger.info("Running in CLI mode")

        # Initialize scheduler for CLI mode; the run builds its own clients
        self.scheduler = BoxarrScheduler()

        # Run immediate update
        logger.info("Performing box office update...")

        try:
            results = await self.scheduler.update_box_office()
            if results.get("success") is False:
                # A stored legacy (pre-multi-region) week was kept: a region failed.
                logger.error(f"Update failed: {results.get('message')}")
                sys.exit(1)

            print("\n" + "=" * 50)
            print("BOX OFFICE UPDATE RESULTS")
            print("=" * 50)
            print(f"Total movies: {results['total_count']}")
            print(f"Matched: {results['matched_count']}")
            print(f"Unmatched: {results['unmatched_count']}")
            # The run's streaming lists by code: none with the setting off.
            lists = {
                entry["region"]: entry.get("name") or entry["region"]
                for entry in results.get("region_status") or []
                if is_streaming(entry["region"])
            }

            def place(movie):
                """A film's rank, naming the streaming list it is from."""
                name = lists.get(movie["region"])
                return f"#{movie['rank']}" + (f" ({name})" if name else "")

            if results.get("partial"):
                kind = "Charts" if lists else "Regions"
                print(f"{kind} with errors: " + "; ".join(results.get("errors", [])))

            if results["status_breakdown"]:
                print("\nStatus Breakdown:")
                for status, count in results["status_breakdown"].items():
                    print(f"  {status}: {count}")

            if results["matched_movies"]:
                print("\nMatched Movies:")
                for movie in results["matched_movies"]:
                    print(
                        f"  {place(movie)} {movie['title']} -> {movie['radarr_title']}"
                    )
                    print(
                        f"     Status: {movie['status']}, Has File: {movie['has_file']}"
                    )

            if results["unmatched_movies"]:
                print("\nUnmatched Movies:")
                for movie in results["unmatched_movies"]:
                    print(f"  {place(movie)} {movie['title']}")

            print("=" * 50 + "\n")

        except Exception as e:
            logger.error(f"Update failed: {e}")
            sys.exit(1)

    async def main(self, mode="api"):
        """
        Main application entry point.

        Args:
            mode: Run mode ("api" or "cli")
        """
        # CLI mode requires configuration
        if mode == "cli" and not settings.is_configured:
            logger.error(
                "CLI mode requires configuration. Please run in API mode first to configure."
            )
            sys.exit(1)

        # Setup signal handlers
        loop = asyncio.get_event_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(
                sig, lambda s=sig: self.handle_signal(s)  # type: ignore
            )

        try:
            await self.startup()

            if mode == "api":
                await self.run_api()
            else:
                await self.run_cli()

        except Exception as e:
            logger.error(f"Application error: {e}")
            raise
        finally:
            await self.shutdown()


def cli():
    """Command-line interface."""
    parser = _ArgumentParser(description="Boxarr - Box Office Tracking for Radarr")
    parser.add_argument(
        "--mode",
        choices=["api", "cli", "update"],
        default="api",
        help="Run mode (default: api)",
    )
    parser.add_argument("--config", type=Path, help="Path to configuration file")

    def log_level_name(value: str) -> str:
        level = parse_log_level(value)
        if level is None:
            raise argparse.ArgumentTypeError(
                f"invalid level {value!r} "
                "(use DEBUG, INFO, WARNING, ERROR or CRITICAL)"
            )
        return level

    parser.add_argument(
        "--log-level",
        type=log_level_name,
        default=None,
        metavar="LEVEL",
        help="Override log level: DEBUG, INFO, WARNING (or WARN), ERROR, "
        "CRITICAL, in any case",
    )

    # Authentication tools: they run instead of the server, and before the
    # settings are read, so they work even when local.yaml is broken (#151).
    auth_tools = parser.add_mutually_exclusive_group()
    auth_tools.add_argument(
        "--hash-password",
        action="store_true",
        help="Read a password twice (not echoed), print its hash for "
        "BOXARR_AUTH_PASSWORD_HASH and exit",
    )
    auth_tools.add_argument(
        "--auth-reset",
        action="store_true",
        help="Turn authentication off and clear its username, password, API "
        "key and settings in auth.json, sign out every session and exit; "
        "restart Boxarr to apply it",
    )

    args = parser.parse_args()

    if args.hash_password:
        sys.exit(hash_password_command())
    if args.auth_reset:
        sys.exit(auth_reset_command())

    # Read the file over the settings file. Every load reads it, so it still
    # applies after a save reloads the settings, and a data directory it names
    # is the one whose local.yaml is read (see load_settings).
    if args.config and args.config.exists():
        use_config_file(args.config)

    if args.log_level:
        settings.log_level = args.log_level

    # The import-time setup could only read the environment. Apply the level
    # and format the settings resolved (--log-level, then BOXARR_LOG_LEVEL or
    # LOG_LEVEL, then local.yaml) to the handlers already in place.
    apply_log_level(settings.log_level, settings.log_format)

    # Map update mode to cli
    mode = "cli" if args.mode == "update" else args.mode

    # Run application
    app = BoxarrApplication()

    try:
        asyncio.run(app.main(mode))
    except KeyboardInterrupt:
        logger.info("Interrupted by user")
    except Exception as e:
        logger.error(f"Fatal error: {e}")
        sys.exit(1)


if __name__ == "__main__":
    cli()
