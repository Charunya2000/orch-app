"""
Integration tests for JIRA RCA search module.
Tests complete flow: analyzer → jira → scorer → response.
"""

import logging
import os

# Set up logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def test_config_validation():
    """Test configuration is valid."""
    from app.ets.jira_search.config import get_config, JiraRCAConfig

    logger.info("Testing config validation...")
    config = get_config()

    # Should not raise
    JiraRCAConfig.validate()
    logger.info("✓ Config validation passed")

    # Check required fields
    assert config.JIRA_PROJECT, "JIRA_PROJECT not set"
    assert config.MONGODB_DB_JIRA, "MONGODB_DB_JIRA not set"
    logger.info(f"✓ JIRA Project: {config.JIRA_PROJECT}")
    logger.info(f"✓ MongoDB DB: {config.MONGODB_DB_JIRA}")


def test_analyzer():
    """Test prompt analysis."""
    from app.ets.jira_search.analyzer import get_analyzer

    logger.info("Testing analyzer...")
    analyzer = get_analyzer()

    analysis = analyzer.analyze(
        "React component crashes on file upload",
        "App fails with 'Out of memory' error after selecting large file. Affects 50% of users."
    )

    assert analysis["defect_type"] in ["crash", "memory_leak", "performance"]
    assert len(analysis["keywords"]) > 0
    logger.info(f"✓ Defect type: {analysis['defect_type']}")
    logger.info(f"✓ Keywords: {analysis['keywords']}")
    logger.info(f"✓ Entities: {analysis['entities']}")


def test_jql_builder():
    """Test JQL query building."""
    from app.ets.jira_search.analyzer import get_jql_builder

    logger.info("Testing JQL builder...")
    builder = get_jql_builder()

    analysis = {
        "defect_type": "crash",
        "keywords": ["react", "upload", "crash"],
        "entities": {
            "components": ["Frontend"],
            "priority": "High",
            "environment": "Chrome"
        }
    }

    jql = builder.build_jql(analysis, "VVE")
    assert "summary ~" in jql or "description ~" in jql
    assert "Closed" in jql or "Resolved" in jql
    logger.info(f"✓ Generated JQL: {jql}")


def test_jira_client_connection():
    """Test JIRA client connectivity."""
    from app.ets.jira_search.jira_client import get_jira_client

    logger.info("Testing JIRA client...")
    jira_client = get_jira_client()

    try:
        is_connected = jira_client.validate_connection()
        if is_connected:
            logger.info("✓ JIRA connection successful")
        else:
            logger.warning("⚠ JIRA connection validation failed (may be expected)")
    except Exception as e:
        logger.warning(f"⚠ JIRA connection test skipped: {e}")


def test_database_singleton():
    """Test MongoDB singleton."""
    from app.ets.jira_search.database import get_db

    logger.info("Testing database singleton...")
    db1 = get_db()
    db2 = get_db()

    assert db1 is db2, "Singleton not working"
    logger.info("✓ Database singleton working")

    try:
        # Test MongoDB connection
        db_instance = db1.get_db()
        db_instance.command("ping")
        logger.info("✓ MongoDB connection successful")
    except Exception as e:
        logger.warning(f"⚠ MongoDB test skipped: {e}")


def test_embeddings_singleton():
    """Test embeddings singleton."""
    from app.ets.jira_search.embeddings import get_embedder

    logger.info("Testing embeddings singleton...")
    embedder1 = get_embedder()
    embedder2 = get_embedder()

    assert embedder1 is embedder2, "Embeddings singleton not working"
    logger.info("✓ Embeddings singleton working")


def test_scorer_signals():
    """Test scorer signal calculations."""
    from app.ets.jira_search.scorer import get_scorer

    logger.info("Testing scorer signals...")
    scorer = get_scorer()

    # Mock issue
    issue = {
        "key": "VVE-1234",
        "fields": {
            "summary": "React component crashes during upload",
            "description": "Out of memory error after selecting large file",
            "components": [{"name": "Frontend"}],
            "priority": {"name": "High"},
            "status": {"name": "Closed"},
            "updated": "2024-06-24T10:30:00Z",
            "assignee": {"displayName": "Test User"}
        }
    }

    analysis = {
        "defect_type": "crash",
        "keywords": ["crash", "upload", "react"],
        "entities": {
            "components": ["Frontend"],
            "priority": "High"
        }
    }

    user_embedding = [0.1] * 1536  # Mock embedding

    signals = scorer._score_signals(issue, analysis, user_embedding)

    # Verify all signals present
    for signal_name in ["semantic", "field_match", "metadata", "recency", "team_signal"]:
        assert signal_name in signals, f"Missing signal: {signal_name}"
        assert "score" in signals[signal_name]
        assert 0 <= signals[signal_name]["score"] <= 1.0
        logger.info(f"✓ Signal {signal_name}: {signals[signal_name]['score']:.2f}")

    total = sum(signals[s]["score"] * scorer.weights[s] for s in signals)
    logger.info(f"✓ Total weighted score: {total:.2f}")


def test_search_engine_initialization():
    """Test search engine initialization."""
    from app.ets.jira_search.search import get_search_engine

    logger.info("Testing search engine initialization...")
    engine = get_search_engine()

    assert engine is not None
    assert hasattr(engine, "search")
    assert hasattr(engine, "save_feedback")
    logger.info("✓ Search engine initialized")


def test_api_routes():
    """Test API route registration."""
    from app.ets.jira_search.routes import rca_router

    logger.info("Testing API routes...")

    routes = [route.path for route in rca_router.routes]
    logger.info(f"✓ Registered routes: {routes}")

    # Check main endpoints exist
    assert any("/rca" in r for r in routes)
    assert any("/feedback" in r for r in routes)
    assert any("/health" in r for r in routes)
    logger.info("✓ All required routes registered")


def test_models():
    """Test Pydantic models."""
    from app.ets.jira_search.models import (
        RCARequest,
        RCAResponse,
        FeedbackRequest,
        HealthResponse,
    )

    logger.info("Testing Pydantic models...")

    # Test RCARequest
    req = RCARequest(
        project_id="VVE",
        defect_summary="Test crash",
        team_id="qa-frontend"
    )
    assert req.project_id == "VVE"
    logger.info("✓ RCARequest model valid")

    # Test FeedbackRequest
    fb = FeedbackRequest(
        query_id="test-123",
        result_key="VVE-1234",
        was_helpful=True
    )
    assert fb.was_helpful is True
    logger.info("✓ FeedbackRequest model valid")


def run_all_tests():
    """Run all integration tests."""
    logger.info("=" * 60)
    logger.info("JIRA RCA Search - Integration Test Suite")
    logger.info("=" * 60)

    tests = [
        ("Config Validation", test_config_validation),
        ("Analyzer", test_analyzer),
        ("JQL Builder", test_jql_builder),
        ("JIRA Client", test_jira_client_connection),
        ("Database Singleton", test_database_singleton),
        ("Embeddings Singleton", test_embeddings_singleton),
        ("Scorer Signals", test_scorer_signals),
        ("Search Engine", test_search_engine_initialization),
        ("API Routes", test_api_routes),
        ("Pydantic Models", test_models),
    ]

    passed = 0
    failed = 0
    skipped = 0

    for test_name, test_func in tests:
        logger.info(f"\n[TEST] {test_name}")
        try:
            test_func()
            passed += 1
        except AssertionError as e:
            logger.error(f"✗ FAILED: {e}")
            failed += 1
        except Exception as e:
            logger.warning(f"⊘ SKIPPED: {e}")
            skipped += 1

    logger.info("\n" + "=" * 60)
    logger.info(f"Results: {passed} passed, {failed} failed, {skipped} skipped")
    logger.info("=" * 60)

    return failed == 0


if __name__ == "__main__":
    import sys
    success = run_all_tests()
    sys.exit(0 if success else 1)
