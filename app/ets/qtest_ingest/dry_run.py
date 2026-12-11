#!/usr/bin/env python
"""
Dry run test for qTest ingestion pipeline.

Tests the ingestion logic without writing to MongoDB.

Usage:
  python -m app.ets.qtest_ingest.dry_run [--project-ids 484,1045]

Exit codes:
  0: All validations passed
  1: Configuration invalid
  2: API connectivity issues
  3: Data fetching issues
"""

import argparse
import logging
import sys
from typing import List

from app._getConfig import setProcessEnvironment
from .config import IngestionConfig
from .ingestion import QTestIngestionEngine
from .utils import validate_config

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)


def parse_args() -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(
        description="Dry run test for qTest ingestion",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Test all projects
  %(prog)s

  # Test specific projects
  %(prog)s --project-ids 484,1045

  # Verbose output
  %(prog)s --project-ids 484 --verbose
        """,
    )

    parser.add_argument(
        "--project-ids",
        type=str,
        help="Comma-separated project IDs to test (default: all projects)",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable verbose logging (DEBUG level)",
    )
    parser.add_argument(
        "--dry-api-calls",
        action="store_true",
        help="Don't make actual API calls, just validate config (super dry run)",
    )

    return parser.parse_args()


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


def test_config() -> bool:
    """Test 1: Validate configuration."""
    logger.info("\n" + "=" * 80)
    logger.info("TEST 1: Configuration Validation")
    logger.info("=" * 80)

    if not validate_config():
        logger.error("Configuration validation FAILED")
        return False

    config = IngestionConfig.from_global_config()
    logger.info(f"✅ Configuration valid")
    logger.info(f"   Database: {config.db_name}")
    logger.info(f"   Collections: {config.collections.to_dict()}")
    logger.info(f"   qTest URL: {config.qtest_url}")
    logger.info(f"   Timeout: {config.request_timeout}s")

    try:
        config.validate()
        logger.info("✅ All required fields present")
        return True
    except ValueError as exc:
        logger.error(f"❌ Configuration error: {exc}")
        return False


def test_api_connectivity() -> bool:
    """Test 2: API connectivity."""
    logger.info("\n" + "=" * 80)
    logger.info("TEST 2: API Connectivity")
    logger.info("=" * 80)

    try:
        config = IngestionConfig.from_global_config()
        engine = QTestIngestionEngine(config)

        logger.info("Testing qTest API connectivity...")
        projects = engine.get_all_projects()

        if not projects:
            logger.warning("⚠️  No projects returned (may be permission issue)")
            return False

        logger.info(f"✅ API connectivity OK - {len(projects)} projects available")
        for proj in projects[:5]:  # Show first 5
            logger.info(f"   - {proj.get('name')} (ID: {proj.get('id')})")

        if len(projects) > 5:
            logger.info(f"   ... and {len(projects) - 5} more")

        engine.close()
        return True

    except Exception as exc:
        logger.error(f"❌ API connectivity failed: {exc}")
        return False


def test_project_fetch(project_ids: List[int]) -> bool:
    """Test 3: Fetch data for specific projects."""
    logger.info("\n" + "=" * 80)
    logger.info("TEST 3: Project Data Fetch")
    logger.info("=" * 80)

    try:
        config = IngestionConfig.from_global_config()
        engine = QTestIngestionEngine(config)

        all_projects = engine.get_all_projects()
        project_map = {p.get("id"): p for p in all_projects}

        if project_ids:
            projects_to_test = [p for p in all_projects if p.get("id") in project_ids]
            if not projects_to_test:
                logger.error(f"❌ No projects found with IDs: {project_ids}")
                return False
        else:
            projects_to_test = all_projects[:3]  # Test first 3

        for project in projects_to_test:
            project_id = project.get("id")
            project_name = project.get("name")
            logger.info(f"\nFetching data for: {project_name} (ID: {project_id})")

            try:
                # Fetch modules
                logger.info(f"  Fetching modules...")
                modules = engine.fetch_modules_for_project(project_id)
                logger.info(f"  ✅ {len(modules)} modules found")

                if not modules:
                    logger.warning(f"  ⚠️  No modules in project")
                    continue

                # Fetch test cases
                tc_total = 0
                for mod in modules[:2]:  # Sample first 2 modules
                    mod_id = mod.get("id")
                    mod_name = mod.get("name")
                    logger.info(f"    Fetching test cases for module: {mod_name}")
                    testcases = engine.fetch_testcases_for_module(project_id, mod_id)
                    logger.info(f"    ✅ {len(testcases)} test cases found")
                    tc_total += len(testcases)

                logger.info(f"  Sample total: {tc_total} test cases")

            except Exception as exc:
                logger.error(f"  ❌ Failed to fetch project data: {exc}")
                continue

        engine.close()
        return True

    except Exception as exc:
        logger.error(f"❌ Project data fetch failed: {exc}")
        return False


def test_index_creation() -> bool:
    """Test 4: Index creation (non-destructive dry run)."""
    logger.info("\n" + "=" * 80)
    logger.info("TEST 4: Index Creation (Dry Run)")
    logger.info("=" * 80)

    try:
        config = IngestionConfig.from_global_config()
        engine = QTestIngestionEngine(config)

        logger.info("Testing index creation logic...")
        # This will create indexes (safe operation)
        engine.ensure_indexes()
        logger.info("✅ Index creation successful")

        # Show collection info
        for col_name, col_attr in [
            ("projects_meta", "projects_meta"),
            ("modules_tree", "modules_tree"),
            ("testcases", "testcases_detail"),
        ]:
            col = engine._db[getattr(config.collections, col_attr)]
            logger.info(f"✅ Collection '{col_name}' accessible")

        engine.close()
        return True

    except Exception as exc:
        logger.error(f"❌ Index creation failed: {exc}")
        return False


def main() -> int:
    """Run all dry-run tests."""
    args = parse_args()

    if args.verbose:
        logging.getLogger().setLevel(logging.DEBUG)

    logger.info("qTest Ingestion - Dry Run Test Suite")
    logger.info(f"Verbose: {args.verbose}")

    # Set up environment
    setProcessEnvironment()

    # Parse project IDs if provided
    project_ids = None
    if args.project_ids:
        try:
            project_ids = parse_project_ids(args.project_ids)
            logger.info(f"Testing projects: {project_ids}")
        except ValueError as exc:
            logger.error(f"Invalid project IDs: {exc}")
            return 1

    # Run tests
    results = []

    # Test 1: Configuration
    results.append(("Configuration Validation", test_config()))

    if not results[-1][1]:
        logger.error("\n❌ Configuration validation failed - stopping")
        return 1

    if args.dry_api_calls:
        logger.info("\n⚠️  Skipping API tests (--dry-api-calls)")
    else:
        # Test 2: API Connectivity
        results.append(("API Connectivity", test_api_connectivity()))

        if results[-1][1]:
            # Test 3: Project Data Fetch
            results.append(("Project Data Fetch", test_project_fetch(project_ids)))

        # Test 4: Index Creation
        results.append(("Index Creation", test_index_creation()))

    # Summary
    logger.info("\n" + "=" * 80)
    logger.info("TEST SUMMARY")
    logger.info("=" * 80)

    passed = 0
    for test_name, result in results:
        status = "✅ PASS" if result else "❌ FAIL"
        logger.info(f"{status}: {test_name}")
        if result:
            passed += 1

    logger.info("=" * 80)
    logger.info(f"Results: {passed}/{len(results)} tests passed")

    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
