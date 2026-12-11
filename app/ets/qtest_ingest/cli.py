"""
Command-line interface for qTest ingestion pipeline.

Run with:
  python -m app.ets.qtest_ingest.cli [options]
"""

import argparse
import logging
import sys
from typing import List, Optional

from app._getConfig import setProcessEnvironment

from .config import IngestionConfig
from .ingestion import QTestIngestionEngine


def setup_logging(level: str) -> None:
    """Configure logging."""
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )


def parse_project_ids(raw: str) -> List[int]:
    """Parse comma-separated project IDs."""
    out: List[int] = []
    for token in raw.split(","):
        token = token.strip()
        if not token:
            continue
        try:
            out.append(int(token))
        except ValueError:
            raise ValueError(f"Invalid project ID: {token}")
    return out


def parse_args() -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(
        description="qTest ingestion pipeline",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Sync all projects (full import + incremental)
  %(prog)s

  # Sync specific projects with full import
  %(prog)s --project-ids 484,1045 --full

  # Use custom database for testing
  %(prog)s --db-name qtest_projects_dev

  # Increase logging and parallelism
  %(prog)s --log-level DEBUG --full-import-concurrency 5
        """,
    )

    parser.add_argument(
        "--project-ids",
        type=str,
        help="Comma-separated qTest project IDs (default: all projects)",
    )
    parser.add_argument(
        "--db-name",
        type=str,
        default="qtest_projects_v2",
        help="MongoDB database name (default: qtest_projects_v2)",
    )
    parser.add_argument(
        "--full",
        action="store_true",
        help="Force full import for selected projects",
    )
    parser.add_argument(
        "--full-import-concurrency",
        type=int,
        default=3,
        help="Parallel workers for full import (default: 3)",
    )
    parser.add_argument(
        "--log-level",
        type=str,
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        default="INFO",
        help="Logging level (default: INFO)",
    )
    parser.add_argument(
        "--legacy-collections",
        action="store_true",
        help="Use legacy collection names (projects, modules, testcases)",
    )

    return parser.parse_args()


def main() -> int:
    """Main entry point."""
    args = parse_args()
    setup_logging(args.log_level)

    logger = logging.getLogger(__name__)

    try:
        # Load environment (sets up Azure keyvault access)
        setProcessEnvironment()

        # Parse project IDs if provided
        project_ids: Optional[List[int]] = None
        if args.project_ids:
            project_ids = parse_project_ids(args.project_ids)

        # Create ingestion config from global config
        config = IngestionConfig.from_global_config(
            db_name=args.db_name,
            use_legacy_collections=args.legacy_collections,
        )
        config.full_import_concurrency = args.full_import_concurrency
        
        if args.legacy_collections:
            logger.info("Using legacy collection names")
        else:
            logger.info(f"Using production collection names: {config.collections.to_dict()}")

        logger.info(f"Database: {config.db_name}")
        logger.info(f"Collections: {config.collections.to_dict()}")

        # Run ingestion
        engine = QTestIngestionEngine(config)
        try:
            summary = engine.run(
                project_ids=project_ids,
                force_full=args.full,
                full_import_concurrency=args.full_import_concurrency,
            )

            # Print summary
            logger.info("\n" + "=" * 80)
            logger.info("INGESTION SUMMARY")
            logger.info("=" * 80)

            if summary["full_import_results"]:
                logger.info("\nFull Imports:")
                for result in summary["full_import_results"]:
                    if result["success"]:
                        logger.info(
                            f"  ✅ {result['project_name']}: "
                            f"{result['test_case_count']} test cases, "
                            f"{result['module_count']} modules ({result['duration_seconds']:.1f}s)"
                        )
                    else:
                        logger.error(
                            f"  ❌ {result['project_name']}: {result['error']}"
                        )

            if summary["incremental_results"]:
                logger.info("\nIncremental Syncs:")
                for result in summary["incremental_results"]:
                    if result["success"]:
                        logger.info(
                            f"  ✅ {result['project_name']}: "
                            f"+{result['tc_added']}/{result['tc_updated']} test cases, "
                            f"+{result['modules_added']}/{result['modules_updated']} modules "
                            f"({result['duration_seconds']:.1f}s)"
                        )
                    else:
                        logger.error(
                            f"  ❌ {result['project_name']}: {result['error']}"
                        )

            logger.info("\nDatabase Counts:")
            logger.info(f"  Projects: {summary['db_counts']['projects']}")
            logger.info(f"  Modules: {summary['db_counts']['modules']}")
            logger.info(f"  Test Cases: {summary['db_counts']['testcases']}")
            logger.info(
                f"  Total Duration: {summary['total_duration_seconds']:.1f}s"
            )
            logger.info("=" * 80 + "\n")

            return 0

        finally:
            engine.close()

    except KeyboardInterrupt:
        logger.warning("Ingestion interrupted by user")
        return 130
    except Exception as exc:
        logger.exception(f"Ingestion failed: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
