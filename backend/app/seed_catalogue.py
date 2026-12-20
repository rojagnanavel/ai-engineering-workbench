"""Catalogue seed entrypoint: python -m app.seed_catalogue [--file PATH]

Run after migrations (the compose `migrate` service does both). Exit code 0 on
success, 1 if the file is invalid or the database is unreachable, so a deploy
stops instead of starting with a stale catalogue.
"""

import argparse
import asyncio
import logging
import sys
from pathlib import Path

from app.core.config import get_settings
from app.core.logging import configure_logging
from app.infrastructure.catalogue.file import CatalogueError, load_catalogue
from app.infrastructure.catalogue.seed import sync_catalogue
from app.infrastructure.persistence.database import create_engine, create_session_factory

logger = logging.getLogger("app.seed_catalogue")

DEFAULT_FILE = Path("catalogue/models.yaml")  # relative to backend/ (or /srv in the image)


async def run(path: Path) -> int:
    settings = get_settings()
    configure_logging(settings.log_level)
    try:
        # Validate the whole file before connecting: a typo fails fast, with no DB writes.
        catalogue = load_catalogue(path)
    except CatalogueError as exc:
        logger.error("catalogue_invalid", extra={"ctx": {"path": str(path), "error": str(exc)}})
        return 1

    engine = create_engine(settings)
    try:
        async with create_session_factory(engine)() as session, session.begin():
            report = await sync_catalogue(session, catalogue, settings)
    except CatalogueError as exc:
        logger.error("catalogue_seed_refused", extra={"ctx": {"error": str(exc)}})
        return 1
    except (OSError, TimeoutError) as exc:
        logger.error(
            "catalogue_seed_db_unreachable", extra={"ctx": {"error_type": type(exc).__name__}}
        )
        return 1
    finally:
        await engine.dispose()

    logger.info(
        "catalogue_seeded",
        extra={
            "ctx": {
                "app_env": settings.app_env.value,
                "inserted": report.inserted,
                "updated": report.updated,
                "unchanged": len(report.unchanged),
                "skipped": report.skipped,
            }
        },
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Load the model catalogue into the database.")
    parser.add_argument("--file", type=Path, default=DEFAULT_FILE)
    return asyncio.run(run(parser.parse_args().file))


if __name__ == "__main__":
    sys.exit(main())
