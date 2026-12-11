#!/usr/bin/env python3
"""
MCP Server for Environment Tracker - Data-Driven Release Planning
Loads data from MongoDB and provides tools for querying releases, events, and schedules.
Also provides tools that call existing APIs for context extraction.
"""

import sys
import os
import json
import logging
from datetime import datetime, timedelta
from typing import Union, List, Dict, Any, Optional
from mcp.server.fastmcp import FastMCP
import httpx
import asyncio

# Setup logging for debugging
logging.basicConfig(
    level=logging.DEBUG,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Suppress verbose pymongo heartbeat logs
logging.getLogger('pymongo').setLevel(logging.WARNING)
logging.getLogger('pymongo.topology').setLevel(logging.WARNING)
logging.getLogger('pymongo.connection').setLevel(logging.WARNING)

# Add workspace root to Python path for imports
workspace_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if workspace_root not in sys.path:
    sys.path.insert(0, workspace_root)

# Import MongoDB utilities from same package
from app.envstracker.utils import MongoDBUtils

# Initialize MCP
mcp = FastMCP("EnvTrackerTools")

# MongoDB instance
mongo = None

def get_mongo() -> MongoDBUtils:
    """Get or initialize MongoDB connection"""
    global mongo
    if mongo is None:
        mongo = MongoDBUtils(db_name="testenvtracker")
    return mongo

def get_all_events() -> List[Dict[str, Any]]:
    """Get all events from all collections, properly flattening nested structures"""
    mongo_conn = get_mongo()
    all_events = []

    # Collections to query - Updated to new 5-app architecture
    collections = [
        "epic_v1",      # KPHC (Kaiser Permanente Health Connect / Epic)
        "epic_s1",      # KPCC (Epic Southern California)
        "kpcc_s1",      # Claims Release Calendar
        "kpmc_s1",      # KPMC
        "dtmobile_s1",  # KP.Org (web and mobile)
        "membership_s1" # Legacy Membership
    ]

    for collection_name in collections:
        try:
            collection = mongo_conn.db[collection_name]
            documents = collection.find({})
            for doc in documents:
                # Remove MongoDB ID from response
                doc.pop("_id", None)
                
                # Add source identifier and append
                doc["source"] = collection_name
                all_events.append(doc)
        except Exception as e:
            print(f"Warning: Could not read {collection_name}: {e}")

    return all_events

def normalize_event(event: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize event from any collection format"""
    return {
        "source": event.get("source", "unknown"),
        "name": event.get("name") or event.get("task_name") or "",
        "market": event.get("market") or event.get("region"),
        "application": event.get("application"),
        "start_date": event.get("start") or event.get("release_start_date") or event.get("date") or event.get("release_date"),
        "end_date": event.get("end") or event.get("release_end_date") or event.get("finish"),
        "is_milestone": event.get("milestone") or event.get("is_milestone", False),
        "is_range": event.get("range") or event.get("is_range", False),
        "status": event.get("status", "Scheduled"),
        "version": event.get("version") or event.get("release"),
        "environment": event.get("environment") or event.get("environment_instance"),
        "details": {
            "scope": event.get("scope"),
            "comments": event.get("comments"),
            "notes": event.get("notes"),
            "sprints": event.get("sprints"),
            "databases": event.get("databases"),
            "release_period": event.get("release_period"),
            "sit_demo_date": event.get("sit_demo_date"),
            "to_sit_date": event.get("to_sit_date"),
            "pi_planning": event.get("pi_planning"),
        }
    }

def parse_date(date_str: Optional[str]) -> Optional[datetime]:
    """Parse date string to datetime"""
    if not date_str:
        return None
    try:
        return datetime.strptime(str(date_str), "%Y-%m-%d")
    except:
        return None

# ============================================================================
# MCP Tools
# ============================================================================

@mcp.tool()
def search_releases(
    market: Optional[str] = None,
    application: Optional[str] = None,
    source: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    milestone_only: bool = False,
    limit: int = 20
) -> str:
    """
    Search for releases with filters. If exact match returns few results,
    automatically relaxes filters to provide broader context.

    Args:
        market: Filter by market (MA, CO, GA, HI, NCAL, NW, SCAL, WA)
        application: Filter by application (PROD, HCQT, TST/POC, etc.)
        source: Filter by source (vve_releases, mce_planning, epic_upgrades, etc.)
        start_date: Filter from date (YYYY-MM-DD)
        end_date: Filter to date (YYYY-MM-DD)
        milestone_only: Only return milestones if True
        limit: Maximum results to return

    Returns:
        str: JSON formatted search results with context
    """
    events = get_all_events()
    filtered = []
    start_dt = parse_date(start_date)
    end_dt = parse_date(end_date)

    for event in events:
        norm_event = normalize_event(event)

        if market and norm_event.get("market") != market:
            continue
        if application and norm_event.get("application") != application:
            continue
        if source and norm_event.get("source") != source:
            continue
        if milestone_only and not norm_event.get("is_milestone"):
            continue

        if start_dt or end_dt:
            event_start = parse_date(norm_event.get("start_date"))
            event_end = parse_date(norm_event.get("end_date"))

            if start_dt and event_start and event_start < start_dt:
                continue
            if end_dt and event_end and event_end > end_dt:
                continue
            if end_dt and event_start and event_start > end_dt:
                continue

        filtered.append(norm_event)

    filtered.sort(key=lambda x: x.get("start_date") or "")

    # If results are empty and we had specific filters, try broader search
    context_note = None
    if len(filtered) == 0 and (market or application or source):
        context_note = "No exact matches found. Showing broader context:"
        # Relax filters progressively to provide context
        if market or application or source:
            # First, try removing date constraints
            for event in events:
                norm_event = normalize_event(event)
                if market and norm_event.get("market") != market:
                    continue
                if application and norm_event.get("application") != application:
                    continue
                if source and norm_event.get("source") != source:
                    continue
                filtered.append(norm_event)
        
        # If still nothing, show market-level context
        if len(filtered) == 0 and market:
            context_note = f"No data for market '{market}' with those criteria. Showing all activity in {market} market:"
            for event in events:
                norm_event = normalize_event(event)
                if norm_event.get("market") == market:
                    filtered.append(norm_event)
        
        # If still nothing, show source-level context
        if len(filtered) == 0 and source:
            context_note = f"No data in '{source}'. Showing summary of all available sources:"
            source_summary = {}
            for event in events:
                src = event.get("source", "unknown")
                if src not in source_summary:
                    source_summary[src] = 0
                source_summary[src] += 1
            return json.dumps({
                "count": 0,
                "limit": limit,
                "results": [],
                "context": context_note,
                "available_sources": source_summary,
                "filters": {
                    "market": market,
                    "application": application,
                    "source": source,
                    "start_date": start_date,
                    "end_date": end_date,
                    "milestone_only": milestone_only
                }
            }, indent=2)

    filtered.sort(key=lambda x: x.get("start_date") or "")

    return json.dumps({
        "count": len(filtered),
        "limit": limit,
        "results": filtered[:limit],
        "context": context_note,
        "filters": {
            "market": market,
            "application": application,
            "source": source,
            "start_date": start_date,
            "end_date": end_date,
            "milestone_only": milestone_only
        }
    }, indent=2)

@mcp.tool()
def get_upcoming_events(
    days_ahead: int = 7,
    markets: Optional[str] = None,
    limit: int = 15
) -> str:
    """
    Get upcoming events in the next N days.

    Args:
        days_ahead: Number of days to look ahead (default 7)
        markets: Comma-separated markets to filter (e.g., "MA,CO,GA")
        limit: Maximum results to return

    Returns:
        str: JSON formatted upcoming events
    """
    events = get_all_events()
    today = datetime.now().date()
    target_date = today + timedelta(days=days_ahead)

    market_list = [m.strip() for m in markets.split(",")] if markets else None

    upcoming = []
    for event in events:
        norm_event = normalize_event(event)
        event_start = parse_date(norm_event.get("start_date"))
        if not event_start:
            continue

        event_date = event_start.date()
        if event_date < today or event_date > target_date:
            continue

        if market_list and norm_event.get("market") not in market_list:
            continue

        upcoming.append(norm_event)

    upcoming.sort(key=lambda x: x.get("start_date") or "")

    return json.dumps({
        "query": f"Next {days_ahead} days",
        "period": f"{today} to {target_date}",
        "count": len(upcoming),
        "results": upcoming[:limit]
    }, indent=2)

@mcp.tool()
def get_market_timeline(
    market: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    limit: int = 50
) -> str:
    """
    Get all releases for a specific market in a date range.

    Args:
        market: Market code (MA, CO, GA, HI, NCAL, NW, SCAL, WA)
        start_date: Start date (YYYY-MM-DD)
        end_date: End date (YYYY-MM-DD)
        limit: Maximum results

    Returns:
        str: JSON formatted market timeline
    """
    events = get_all_events()
    start_dt = parse_date(start_date)
    end_dt = parse_date(end_date)

    timeline = []
    for event in events:
        norm_event = normalize_event(event)
        if norm_event.get("market") != market:
            continue

        event_start = parse_date(norm_event.get("start_date"))
        event_end = parse_date(norm_event.get("end_date"))

        if start_dt and event_start and event_start < start_dt:
            continue
        if end_dt and event_end and event_end > end_dt:
            continue

        timeline.append(norm_event)

    timeline.sort(key=lambda x: x.get("start_date") or "")

    return json.dumps({
        "market": market,
        "period": f"{start_date or 'any'} to {end_date or 'any'}",
        "count": len(timeline),
        "results": timeline[:limit]
    }, indent=2)

@mcp.tool()
def get_release_by_version(version: str) -> str:
    """
    Get detailed information for a specific release version.

    Args:
        version: Version code (e.g., "VVE GR 5.3", "7.8", "vFeb26")

    Returns:
        str: JSON formatted release details
    """
    events = get_all_events()
    results = []

    for event in events:
        norm_event = normalize_event(event)
        if norm_event.get("version") == version:
            results.append(norm_event)

    results.sort(key=lambda x: x.get("start_date") or "")

    return json.dumps({
        "version": version,
        "count": len(results),
        "results": results
    }, indent=2)

@mcp.tool()
def get_environment_status(
    environment: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None
) -> str:
    """
    Check environment availability and maintenance windows.

    Args:
        environment: Environment name (e.g., "HREG1TST", "HCOTCO2")
        start_date: Check from date (YYYY-MM-DD)
        end_date: Check to date (YYYY-MM-DD)

    Returns:
        str: JSON formatted environment status
    """
    events = get_all_events()
    start_dt = parse_date(start_date)
    end_dt = parse_date(end_date)

    maintenances = []
    for event in events:
        norm_event = normalize_event(event)
        if environment not in str(norm_event.get("environment", "")):
            continue

        event_start = parse_date(norm_event.get("start_date"))
        event_end = parse_date(norm_event.get("end_date"))

        if start_dt and event_start and event_start < start_dt:
            continue
        if end_dt and event_end and event_end > end_dt:
            continue

        maintenances.append(norm_event)

    maintenances.sort(key=lambda x: x.get("start_date") or "")

    return json.dumps({
        "environment": environment,
        "period": f"{start_date or 'any'} to {end_date or 'any'}",
        "maintenance_windows": maintenances,
        "available": len(maintenances) == 0
    }, indent=2)

@mcp.tool()
def search_by_keyword(keyword: str, source: Optional[str] = None, limit: int = 20) -> str:
    """
    Free-text search across event names, scopes, and comments.
    If no exact matches found, provides broader context.

    Args:
        keyword: Search term (e.g., "UAT", "regression", "deployment")
        source: Optional source filter
        limit: Maximum results

    Returns:
        str: JSON formatted search results with context if empty
    """
    events = get_all_events()
    keyword_lower = keyword.lower()

    logger.debug(f"Searching for keyword: '{keyword}' in {len(events)} events")

    results = []
    for event in events:
        norm_event = normalize_event(event)
        if source and norm_event.get("source") != source:
            continue

        searchable = [
            norm_event.get("name", ""),
            norm_event.get("application", ""),
            norm_event.get("environment", ""),
            str(norm_event.get("details", {}).get("scope", "")),
            str(norm_event.get("details", {}).get("comments", "")),
            str(norm_event.get("details", {}).get("notes", ""))
        ]

        if any(keyword_lower in str(field).lower() for field in searchable):
            results.append(norm_event)

    logger.debug(f"Keyword search found {len(results)} results")
    results.sort(key=lambda x: x.get("start_date") or "")
    
    # If no results, provide context
    if len(results) == 0:
        logger.info(f"No matches for '{keyword}'. Showing context.")
        source_summary = {}
        for event in events:
            src = event.get("source", "unknown")
            source_summary[src] = source_summary.get(src, 0) + 1
        
        return json.dumps({
            "keyword": keyword,
            "source_filter": source,
            "count": 0,
            "results": [],
            "context": f"No matches for '{keyword}'. Total events in system: {len(events)}",
            "available_sources": source_summary
        }, indent=2)

    return json.dumps({
        "keyword": keyword,
        "source_filter": source,
        "count": len(results),
        "results": results[:limit]
    }, indent=2)

@mcp.tool()
def get_milestones(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    market: Optional[str] = None,
    limit: int = 30
) -> str:
    """
    Get all milestones in a date range.

    Args:
        start_date: Start date (YYYY-MM-DD)
        end_date: End date (YYYY-MM-DD)
        market: Optional market filter
        limit: Maximum results

    Returns:
        str: JSON formatted milestones
    """
    events = get_all_events()
    start_dt = parse_date(start_date)
    end_dt = parse_date(end_date)

    milestones = []
    for event in events:
        norm_event = normalize_event(event)
        if not norm_event.get("is_milestone"):
            continue

        if market and norm_event.get("market") != market:
            continue

        event_start = parse_date(norm_event.get("start_date"))

        if start_dt and event_start and event_start < start_dt:
            continue
        if end_dt and event_start and event_start > end_dt:
            continue

        milestones.append(norm_event)

    milestones.sort(key=lambda x: x.get("start_date") or "")

    return json.dumps({
        "type": "milestones",
        "period": f"{start_date or 'any'} to {end_date or 'any'}",
        "market_filter": market,
        "count": len(milestones),
        "results": milestones[:limit]
    }, indent=2)

@mcp.tool()
def compare_markets(
    markets: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None
) -> str:
    """
    Compare release timelines across multiple markets.

    Args:
        markets: Comma-separated market codes (e.g., "MA,CO,GA")
        start_date: Start date (YYYY-MM-DD)
        end_date: End date (YYYY-MM-DD)

    Returns:
        str: JSON formatted comparison
    """
    events = get_all_events()
    market_list = [m.strip() for m in markets.split(",")]

    start_dt = parse_date(start_date)
    end_dt = parse_date(end_date)

    comparison = {m: [] for m in market_list}

    for event in events:
        norm_event = normalize_event(event)
        market = norm_event.get("market")
        if market not in market_list:
            continue

        event_start = parse_date(norm_event.get("start_date"))

        if start_dt and event_start and event_start < start_dt:
            continue
        if end_dt and event_start and event_start > end_dt:
            continue

        comparison[market].append(norm_event)

    for market in comparison:
        comparison[market].sort(key=lambda x: x.get("start_date") or "")

    return json.dumps({
        "comparison": "market timelines",
        "markets": market_list,
        "period": f"{start_date or 'any'} to {end_date or 'any'}",
        "data": comparison
    }, indent=2)

@mcp.tool()
def get_application_releases(
    application: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    limit: int = 25
) -> str:
    """
    Get all releases for a specific application.

    Args:
        application: Application code (PROD, HCQT, TST/POC, CM, etc.)
        start_date: Start date (YYYY-MM-DD)
        end_date: End date (YYYY-MM-DD)
        limit: Maximum results

    Returns:
        str: JSON formatted application releases
    """
    events = get_all_events()

    start_dt = parse_date(start_date)
    end_dt = parse_date(end_date)

    releases = []
    for event in events:
        norm_event = normalize_event(event)
        if norm_event.get("application") != application:
            continue

        event_start = parse_date(norm_event.get("start_date"))
        event_end = parse_date(norm_event.get("end_date"))

        if start_dt and event_start and event_start < start_dt:
            continue
        if end_dt and event_end and event_end > end_dt:
            continue

        releases.append(norm_event)

    releases.sort(key=lambda x: x.get("start_date") or "")

    return json.dumps({
        "application": application,
        "period": f"{start_date or 'any'} to {end_date or 'any'}",
        "count": len(releases),
        "results": releases[:limit]
    }, indent=2)

# ============================================================================
# API-Calling Tools for Context Extraction
# ============================================================================

def call_api_sync(endpoint: str) -> Dict[str, Any]:
    """
    Synchronously call FastAPI endpoint to fetch data.
    """
    try:
        url = f"http://0.0.0.0:8080/api/envtracker/{endpoint}"
        response = httpx.get(url, timeout=15)
        if response.status_code == 200:
            return response.json()
        else:
            return {"error": f"API returned {response.status_code}"}
    except Exception as e:
        logger.error(f"Error calling API {endpoint}: {str(e)}")
        return {"error": str(e)}

@mcp.tool()
def get_epic_data() -> str:
    """
    Fetch EPIC upgrade data from the API.
    Use when user asks about EPIC, Epic, or EPIC upgrades.
    """
    data = call_api_sync("epic")
    return json.dumps({
        "source": "EPIC",
        "data": data,
        "count": len(data) if isinstance(data, list) else 0
    }, indent=2)

@mcp.tool()
def get_dtmobile_data() -> str:
    """
    Fetch DT Mobile release data from the API.
    Use when user asks about DT Mobile, DTMobile, Mobile, or DT releases.
    """
    data = call_api_sync("dtmobile")
    return json.dumps({
        "source": "DT Mobile",
        "data": data,
        "count": len(data) if isinstance(data, list) else 0
    }, indent=2)

@mcp.tool()
def get_kphc_data() -> str:
    """
    Fetch KPHC (Kaiser Permanente Health Connect / Epic) release data from the API.
    Use when user asks about KPHC, Epic Health Connect, Epic, or KPHC releases.
    """
    data = call_api_sync("epic")
    return json.dumps({
        "source": "KPHC (Epic Health Connect)",
        "data": data,
        "count": len(data) if isinstance(data, list) else 0
    }, indent=2)

@mcp.tool()
def get_kpcc_data() -> str:
    """
    Fetch KPCC release data from the API.
    Use when user asks about KPCC or KPCC releases.
    """
    data = call_api_sync("kpcc")
    return json.dumps({
        "source": "KPCC",
        "data": data,
        "count": len(data) if isinstance(data, list) else 0
    }, indent=2)

@mcp.tool()
def get_kpmc_data() -> str:
    """
    Fetch KPMC release data from the API.
    Use when user asks about KPMC or KPMC releases.
    """
    data = call_api_sync("kpmc")
    return json.dumps({
        "source": "KPMC",
        "data": data,
        "count": len(data) if isinstance(data, list) else 0
    }, indent=2)

@mcp.tool()
def get_claims_data() -> str:
    """
    Fetch Claims Release Calendar data from the API.
    Use when user asks about claims, claims releases, or claims calendar.
    """
    data = call_api_sync("kpcc")
    return json.dumps({
        "source": "Claims Release Calendar",
        "data": data,
        "count": len(data) if isinstance(data, list) else 0
    }, indent=2, default=str)

@mcp.tool()
def get_kporg_data() -> str:
    """
    Fetch KP.Org (web and mobile) release data from the API.
    Use when user asks about KP.Org, DTMobile, mobile releases, or web releases.
    """
    data = call_api_sync("dtmobile")
    return json.dumps({
        "source": "KP.Org (Web & Mobile)",
        "data": data,
        "count": len(data) if isinstance(data, list) else 0
    }, indent=2)

@mcp.tool()
def get_membership_data() -> str:
    """
    Fetch Legacy Membership system data from the API.
    Use when user asks about Membership, Legacy Membership, or membership system releases.
    """
    data = call_api_sync("membership")
    return json.dumps({
        "source": "Legacy Membership",
        "data": data,
        "count": len(data) if isinstance(data, list) else 0
    }, indent=2)

@mcp.tool()
def get_all_systems_data() -> str:
    """
    Fetch data from all systems (KPHC, KPCC, KPMC, KP.Org, Legacy Membership).
    Use when user asks for a general analysis, comparison, or wants to see all activity.
    """
    systems = {
        "KPHC": "epic",
        "KPCC": "kpcc",
        "KPMC": "kpmc",
        "KP.Org": "dtmobile",
        "Legacy_Membership": "membership"
    }
    all_data = {}
    
    for display_name, endpoint in systems.items():
        all_data[display_name] = call_api_sync(endpoint)
    
    return json.dumps({
        "source": "All Systems",
        "systems": all_data,
        "description": "Aggregated data from all 5 release tracking systems"
    }, indent=2)

# ============================================================================
# Entry Point
# ============================================================================


if __name__ == "__main__":
    mcp.run(transport="stdio")
