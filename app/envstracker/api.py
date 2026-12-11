
from fastapi import APIRouter, Query, HTTPException
from fastapi.responses import JSONResponse
from typing import Optional, List, Dict, Any
from datetime import datetime, date
from pydantic import BaseModel, Field
import logging

from app.envstracker.utils import MongoDBUtils

# Configure logging
logger = logging.getLogger(__name__)

envtracker_router = APIRouter()

# MongoDB connection (lazy initialization)
_mongo_instance = None

def get_mongo():
    """Get MongoDB instance (lazy initialization)"""
    global _mongo_instance
    if _mongo_instance is None:
        _mongo_instance = MongoDBUtils(db_name="testenvtracker")
    return _mongo_instance


# ============================================================================
# Response Models (Pydantic Schemas)
# ============================================================================

class MetadataResponse(BaseModel):
    """Metadata for filters and dropdowns"""
    regions: List[str] = Field(description="Available regions", example=["MA", "CO", "NW"])
    environments: List[str] = Field(description="Available environments", example=["PROD", "TST", "POC"])
    sources: List[str] = Field(description="Data sources", example=["VVE Releases 2026", "MCE Future Upgrade Tracker"])
    statuses: List[str] = Field(description="Release statuses", example=["SCHEDULED", "Pending"])
    date_range: Dict[str, str] = Field(description="Min and max dates", example={"min": "2025-05-07", "max": "2026-12-17"})
    total_records: int = Field(description="Total records across all sources", example=295)


class ReleaseRecord(BaseModel):
    """Individual release record"""
    source: str = Field(description="Data source identifier")
    region: Optional[str] = Field(None, description="Region code")
    environment: Optional[str] = Field(None, description="Environment name")
    release_period: Optional[str] = Field(None, description="Release period/season")
    release_date: Optional[str] = Field(None, description="Release date (YYYY-MM-DD)")
    release_start_date: Optional[str] = Field(None, description="Release start date")
    release_end_date: Optional[str] = Field(None, description="Release end date")
    is_range: Optional[bool] = Field(None, description="Whether release spans multiple dates")
    version: Optional[str] = Field(None, description="Version number")
    status: Optional[str] = Field(None, description="Release status")
    scope: Optional[str] = Field(None, description="Release scope details")
    refresh_details: Optional[str] = Field(None, description="Refresh details")
    refresh_period: Optional[str] = Field(None, description="Refresh period")
    comments: Optional[str] = Field(None, description="Additional comments")
    sit_demo_date: Optional[str] = Field(None, description="SIT demo date")
    pi_planning: Optional[str] = Field(None, description="PI planning info")
    to_sit_date: Optional[str] = Field(None, description="To SIT date")
    created_at: Optional[str] = Field(None, description="Record creation timestamp")
    updated_at: Optional[str] = Field(None, description="Record update timestamp")

    class Config:
        json_schema_extra = {
            "example": {
                "source": "VVE Releases 2026 - 1512814059",
                "release_date": "2026-01-15",
                "version": "VVE GR 5.1",
                "status": "SCHEDULED",
                "scope": "Documentation/Images - HI...",
                "created_at": "2026-01-12T00:28:45"
            }
        }


class ReleasesResponse(BaseModel):
    """Response model for releases endpoint"""
    success: bool = Field(True, description="Request success status")
    data: List[Dict[str, Any]] = Field(description="List of release records")
    total: int = Field(description="Total matching records")
    limit: int = Field(description="Max records returned")
    skip: int = Field(description="Records skipped")
    returned: int = Field(description="Actual records returned")

    class Config:
        json_schema_extra = {
            "example": {
                "success": True,
                "data": [{"source": "VVE", "release_date": "2026-01-15"}],
                "total": 13,
                "limit": 100,
                "skip": 0,
                "returned": 13
            }
        }


class TimelineResponse(BaseModel):
    """Timeline data for grid view"""
    success: bool = Field(True, description="Request success status")
    months: List[str] = Field(description="List of months in timeline", example=["2026-01", "2026-02"])
    applications: List[str] = Field(description="List of applications/systems", example=["MCE/EPIC", "Video Visits"])
    data: List[Dict[str, Any]] = Field(description="Timeline data points")
    total_records: int = Field(description="Total records in timeline")


class AggregationResponse(BaseModel):
    """Aggregated data for charts"""
    success: bool = Field(True, description="Request success status")
    by_region: List[Dict[str, Any]] = Field(description="Releases grouped by region")
    by_month: List[Dict[str, Any]] = Field(description="Releases grouped by month")
    by_application: List[Dict[str, Any]] = Field(description="Releases grouped by application")
    by_status: List[Dict[str, Any]] = Field(description="Releases grouped by status")

    class Config:
        json_schema_extra = {
            "example": {
                "success": True,
                "by_region": [{"region": "MA", "count": 42}],
                "by_month": [{"month": "2026-01", "count": 15}],
                "by_application": [{"application": "MCE", "count": 282}],
                "by_status": [{"status": "Pending", "count": 12}]
            }
        }


class StatisticsResponse(BaseModel):
    """Database statistics"""
    success: bool = Field(True, description="Request success status")
    total_records: int = Field(description="Total records across all collections")
    total_size_bytes: int = Field(description="Total database size in bytes")
    total_size_mb: float = Field(description="Total database size in MB")
    collections: Dict[str, Any] = Field(description="Per-collection statistics")
    timestamp: str = Field(description="Statistics timestamp")


class HealthResponse(BaseModel):
    """Health check response"""
    status: str = Field(description="Service status", example="healthy")
    timestamp: str = Field(description="Check timestamp")
    database: str = Field(description="Database name", example="testenvtracker")
    mongodb: str = Field(description="MongoDB connection status", example="connected")


# ============================================================================
# Helper Functions
# ============================================================================

def build_filter_query(
    source: Optional[str] = None,
    region: Optional[str] = None,
    environment: Optional[str] = None,
    status: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    search: Optional[str] = None
) -> Dict[str, Any]:
    """
    Build MongoDB filter query from request parameters

    Returns:
        Dictionary with MongoDB query filters
    """
    query = {}

    # Exact match filters
    if source:
        query['source'] = {'$regex': source, '$options': 'i'}  # Case-insensitive

    if region:
        query['region'] = region

    if environment:
        query['environment'] = {'$regex': environment, '$options': 'i'}

    if status:
        query['status'] = status

    # Date range filters
    date_filters = []
    if date_from or date_to:
        # Check multiple date fields (different sources have different fields)
        for date_field in ['release_date', 'release_start_date']:
            date_query = {}
            if date_from:
                date_query['$gte'] = date_from
            if date_to:
                date_query['$lte'] = date_to

            if date_query:
                date_filters.append({date_field: date_query})

    if date_filters:
        query['$or'] = date_filters

    # Text search across multiple fields
    if search:
        query['$or'] = [
            {'scope': {'$regex': search, '$options': 'i'}},
            {'version': {'$regex': search, '$options': 'i'}},
            {'release_period': {'$regex': search, '$options': 'i'}},
            {'environment': {'$regex': search, '$options': 'i'}},
            {'comments': {'$regex': search, '$options': 'i'}}
        ]

    return query


def get_all_collections() -> List[str]:
    """Get list of all environment tracker collections"""
    return ['vve_v1', 'epic_v1', 'mce_s1', 'epic_s1', 'dtmobile_s1', 'fs_s1', 'kpmc_s1', 'vve_s1', 'kpcc_s1']


# ============================================================================
# API Endpoints
# ============================================================================

@envtracker_router.get("/health", response_model=HealthResponse, summary="Health check")
async def health_check():
    """Check API and database health"""
    try:
        mongo = get_mongo()
        is_healthy = get_mongo().health_check()
        return HealthResponse(
            status="healthy" if is_healthy else "unhealthy",
            timestamp=datetime.now().isoformat(),
            database="testenvtracker",
            mongodb="connected" if is_healthy else "disconnected"
        )
    except Exception as e:
        logger.error(f"Health check failed: {e}")
        raise HTTPException(status_code=503, detail=f"Service unhealthy: {str(e)}")


@envtracker_router.get("/metadata", response_model=MetadataResponse, summary="Get metadata for filters")
async def get_metadata():
    """
    Get metadata for building filters, dropdowns, and UI elements.

    Returns:
    - Available regions, environments, statuses
    - Data sources
    - Date ranges
    - Total record counts

    **Use Case**: Load this first to populate filter dropdowns
    """
    try:
        mongo = get_mongo()
        collections = get_all_collections()

        # Aggregate distinct values across all collections
        all_regions = set()
        all_environments = set()
        all_sources = set()
        all_statuses = set()
        total_records = 0
        min_date = None
        max_date = None

        for collection in collections:
            if not get_mongo().collection_exists(collection):
                continue

            # Get distinct values
            regions = get_mongo().distinct(collection, 'region')
            all_regions.update([r for r in regions if r])

            environments = get_mongo().distinct(collection, 'environment')
            all_environments.update([e for e in environments if e])

            sources = get_mongo().distinct(collection, 'source')
            all_sources.update([s for s in sources if s])

            statuses = get_mongo().distinct(collection, 'status')
            all_statuses.update([s for s in statuses if s])

            # Count records
            total_records += get_mongo().count_documents(collection)

            # Get date ranges
            for date_field in ['release_date', 'release_start_date']:
                dates = get_mongo().distinct(collection, date_field)
                valid_dates = [d for d in dates if d and d != 'null']

                if valid_dates:
                    collection_min = min(valid_dates)
                    collection_max = max(valid_dates)

                    if min_date is None or collection_min < min_date:
                        min_date = collection_min
                    if max_date is None or collection_max > max_date:
                        max_date = collection_max

        return MetadataResponse(
            regions=sorted(list(all_regions)),
            environments=sorted(list(all_environments)),
            sources=sorted(list(all_sources)),
            statuses=sorted(list(all_statuses)),
            date_range={
                'min': min_date or '',
                'max': max_date or ''
            },
            total_records=total_records
        )

    except Exception as e:
        logger.error(f"Error fetching metadata: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@envtracker_router.get("/releases", summary="Get filtered releases")
async def get_releases(
    source: Optional[str] = Query(None, description="Filter by source (e.g., 'VVE', 'MCE')"),
    region: Optional[str] = Query(None, description="Filter by region (e.g., 'MA', 'CO')"),
    environment: Optional[str] = Query(None, description="Filter by environment (e.g., 'PROD', 'TST')"),
    status: Optional[str] = Query(None, description="Filter by status (e.g., 'Pending', 'SCHEDULED')"),
    date_from: Optional[str] = Query(None, description="Start date (YYYY-MM-DD)"),
    date_to: Optional[str] = Query(None, description="End date (YYYY-MM-DD)"),
    search: Optional[str] = Query(None, description="Search in scope, version, comments"),
    limit: int = Query(100, ge=1, le=1000, description="Max records to return"),
    skip: int = Query(0, ge=0, description="Number of records to skip (pagination)"),
    sort_by: str = Query("release_date", description="Field to sort by"),
    sort_order: int = Query(-1, ge=-1, le=1, description="Sort order: 1=asc, -1=desc")
):
    """
    Get releases with flexible filtering and pagination.

    **Use Cases**:
    - Timeline grid data
    - Filtered lists
    - Search results
    - Paginated tables

    **Examples**:
    - `/releases?region=MA&date_from=2026-01-01`
    - `/releases?source=VVE&status=Pending`
    - `/releases?search=Direct%20Join&limit=50`
    """
    try:
        # Build filter query
        filter_query = build_filter_query(
            source=source,
            region=region,
            environment=environment,
            status=status,
            date_from=date_from,
            date_to=date_to,
            search=search
        )

        # Query all collections
        all_results = []
        total_count = 0
        sort_failed = False

        for collection in get_all_collections():
            if not get_mongo().collection_exists(collection):
                continue

            # Count total matching records
            count = get_mongo().count_documents(collection, filter_query)
            total_count += count

            # Fetch records with sorting and pagination
            try:
                results = get_mongo().find_many(
                    collection,
                    filter_query=filter_query,
                    projection={'_id': 0},  # Exclude MongoDB _id
                    sort=[(sort_by, sort_order)],
                    limit=limit,
                    skip=skip
                )
            except Exception as sort_error:
                # If sorting fails (index issue), retry without sort
                if "index" in str(sort_error).lower():
                    logger.warning(f"Sorting by '{sort_by}' failed for {collection}, returning unsorted")
                    sort_failed = True
                    results = get_mongo().find_many(
                        collection,
                        filter_query=filter_query,
                        projection={'_id': 0},
                        limit=limit,
                        skip=skip
                    )
                else:
                    raise

            all_results.extend(results)

        # Apply global limit if needed
        if len(all_results) > limit:
            all_results = all_results[:limit]

        response = {
            'data': all_results,
            'total': total_count,
            'limit': limit,
            'skip': skip,
            'returned': len(all_results)
        }

        # Add warning if sorting failed
        if sort_failed:
            response['warning'] = f"Sorting by '{sort_by}' is not indexed. Results returned unsorted. Use '_id' for guaranteed sorting."

        return response

    except Exception as e:
        logger.error(f"Error fetching releases: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@envtracker_router.get("/releases/{collection}/{field}/{value}", summary="Get releases by specific field")
async def get_releases_by_field(
    collection: str,
    field: str,
    value: str,
    limit: int = Query(100, ge=1, le=1000)
):
    """
    Get releases filtered by a specific field value.

    **Use Case**: Quick lookup by exact field match

    **Examples**:
    - `/releases/vve_v1/status/Pending`
    - `/releases/epic_v1/region/MA`
    """
    try:
        collection_name = f"{collection}"

        if not get_mongo().collection_exists(collection_name):
            raise HTTPException(status_code=404, detail=f"Collection '{collection}' not found")

        results = get_mongo().find_many(
            collection_name,
            filter_query={field: value},
            projection={'_id': 0},
            limit=limit
        )

        return {
            'collection': collection,
            'field': field,
            'value': value,
            'data': results,
            'count': len(results)
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error fetching by field: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@envtracker_router.get("/timeline", response_model=TimelineResponse, summary="Get timeline grid data")
async def get_timeline(
    region: Optional[str] = Query(None, description="Filter by region"),
    date_from: Optional[str] = Query(None, description="Start date (YYYY-MM-DD)"),
    date_to: Optional[str] = Query(None, description="End date (YYYY-MM-DD)")
):
    """
    Get timeline data optimized for grid/Gantt view.

    Returns:
    - List of months in timeline
    - List of applications/systems
    - Data points with coordinates and metadata

    **Use Case**: Power the main timeline grid dashboard
    """
    try:
        # Build filter query
        filter_query = build_filter_query(
            region=region,
            date_from=date_from,
            date_to=date_to
        )

        # Get all releases
        all_releases = []
        for collection in get_all_collections():
            if get_mongo().collection_exists(collection):
                results = get_mongo().find_many(
                    collection,
                    filter_query=filter_query,
                    projection={'_id': 0}
                )
                all_releases.extend(results)

        # Extract unique months
        months_set = set()
        applications_set = set()

        for release in all_releases:
            # Extract month from various date fields
            for date_field in ['release_date', 'release_start_date']:
                date_val = release.get(date_field)
                if date_val and date_val != 'null':
                    try:
                        if isinstance(date_val, str) and len(date_val) >= 7:
                            month = date_val[:7]  # YYYY-MM
                            months_set.add(month)
                    except:
                        pass

            # Determine application/system
            source = release.get('source', '')
            if 'VVE' in source:
                applications_set.add('Video Visits (VVE)')
            elif 'MCE' in source or 'EPIC' in source:
                applications_set.add('MCE/EPIC')

        # Sort months chronologically
        months = sorted(list(months_set))
        applications = sorted(list(applications_set))

        return TimelineResponse(
            months=months,
            applications=applications,
            data=all_releases,
            total_records=len(all_releases)
        )

    except Exception as e:
        logger.error(f"Error fetching timeline: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@envtracker_router.get("/aggregated", response_model=AggregationResponse, summary="Get aggregated data")
async def get_aggregated_data(
    region: Optional[str] = Query(None, description="Filter by region"),
    date_from: Optional[str] = Query(None, description="Start date"),
    date_to: Optional[str] = Query(None, description="End date")
):
    """
    Get aggregated data for charts and visualizations.

    Returns:
    - Releases by region (bar chart)
    - Releases by month (line/area chart)
    - Releases by application (pie chart)
    - Releases by status (donut chart)

    **Use Case**: Power dashboard charts and KPIs
    """
    try:
        # Build base filter
        base_filter = build_filter_query(
            region=region,
            date_from=date_from,
            date_to=date_to
        )

        by_region = []
        by_month = []
        by_application = []
        by_status = []

        for collection in get_all_collections():
            if not get_mongo().collection_exists(collection):
                continue

            # Aggregate by region
            if 'region' in get_mongo().distinct(collection, 'region'):
                pipeline = [
                    {'$match': base_filter},
                    {'$group': {'_id': '$region', 'count': {'$sum': 1}}},
                    {'$sort': {'count': -1}}
                ]
                region_agg = get_mongo().aggregate(collection, pipeline)
                by_region.extend([
                    {'region': r['_id'], 'count': r['count']}
                    for r in region_agg if r['_id']
                ])

            # Aggregate by month
            pipeline = [
                {'$match': base_filter},
                {'$project': {
                    'month': {
                        '$cond': {
                            'if': {'$ne': ['$release_date', None]},
                            'then': {'$substr': ['$release_date', 0, 7]},
                            'else': {'$substr': ['$release_start_date', 0, 7]}
                        }
                    }
                }},
                {'$group': {'_id': '$month', 'count': {'$sum': 1}}},
                {'$sort': {'_id': 1}}
            ]
            month_agg = get_mongo().aggregate(collection, pipeline)
            by_month.extend([
                {'month': m['_id'], 'count': m['count']}
                for m in month_agg if m['_id']
            ])

            # Aggregate by application (source)
            pipeline = [
                {'$match': base_filter},
                {'$group': {'_id': '$source', 'count': {'$sum': 1}}},
                {'$sort': {'count': -1}}
            ]
            app_agg = get_mongo().aggregate(collection, pipeline)
            by_application.extend([
                {'application': a['_id'], 'count': a['count']}
                for a in app_agg if a['_id']
            ])

            # Aggregate by status
            pipeline = [
                {'$match': base_filter},
                {'$group': {'_id': '$status', 'count': {'$sum': 1}}},
                {'$sort': {'count': -1}}
            ]
            status_agg = get_mongo().aggregate(collection, pipeline)
            by_status.extend([
                {'status': s['_id'] or 'N/A', 'count': s['count']}
                for s in status_agg
            ])

        return AggregationResponse(
            by_region=by_region,
            by_month=by_month,
            by_application=by_application,
            by_status=by_status
        )

    except Exception as e:
        logger.error(f"Error in aggregation: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@envtracker_router.get("/details/{collection}/{identifier}", summary="Get detailed record")
async def get_release_details(
    collection: str,
    identifier: str
):
    """
    Get full details for a specific release.

    **Use Case**:
    - Tooltip expansion
    - Modal detail view
    - Drill-down from grid cell

    **Examples**:
    - `/details/vve_v1/VVE-1`
    - `/details/epic_v1/MA-PROD-Q1`
    """
    try:
        collection_name = f"{collection}"

        if not get_mongo().collection_exists(collection_name):
            raise HTTPException(status_code=404, detail=f"Collection '{collection}' not found")

        # Try to find by multiple possible identifier fields
        possible_filters = [
            {'release_id': identifier},
            {'version': identifier},
            {'environment': identifier}
        ]

        result = None
        for filter_query in possible_filters:
            result = get_mongo().find_one(collection_name, filter_query, projection={'_id': 0})
            if result:
                break

        if not result:
            raise HTTPException(status_code=404, detail=f"Record '{identifier}' not found")

        return result

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error fetching details: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@envtracker_router.get("/statistics", summary="Get database statistics")
async def get_statistics():
    """
    Get overall database and collection statistics.

    **Use Case**: Dashboard KPIs and monitoring
    """
    try:
        stats = {}
        total_records = 0
        total_size = 0

        for collection in get_all_collections():
            if get_mongo().collection_exists(collection):
                col_stats = get_mongo().get_collection_stats(collection)
                if col_stats:
                    stats[collection] = col_stats
                    total_records += col_stats.get('count', 0)
                    total_size += col_stats.get('size_bytes', 0)

        return {
            'total_records': total_records,
            'total_size_bytes': total_size,
            'total_size_mb': round(total_size / (1024 * 1024), 2),
            'collections': stats,
            'timestamp': datetime.now().isoformat()
        }

    except Exception as e:
        logger.error(f"Error fetching statistics: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@envtracker_router.get("/vve", summary="Get entire VVE collection")
async def get_vve_collection():
    """
    Extract entire VVE (Video Visits) collection.

    **Use Case**:
    - Export all VVE releases
    - Bulk data extraction
    - Integration with external systems
    - Complete dataset download

    **Returns**: All records from vve_s1 collection
    """
    try:
        collection_name = 'vve_s1'

        if not get_mongo().collection_exists(collection_name):
            logger.warning(f"Collection '{collection_name}' not found")
            return []

        results = get_mongo().find_many(
            collection_name,
            filter_query={},
            projection={'_id': 0},
            limit=10000
        )

        return results

    except Exception as e:
        logger.error(f"Error fetching VVE collection: {e}")
        return []


@envtracker_router.get("/epic", summary="Get entire EPIC collection")
async def get_epic_collection():
    """
    Extract entire EPIC collection.

    **Use Case**:
    - Export all EPIC releases
    - Bulk data extraction
    - Integration with external systems
    - Complete dataset download

    **Returns**: All records from epic_s1 collection
    """
    try:
        collection_name = 'epic_s1'

        if not get_mongo().collection_exists(collection_name):
            logger.warning(f"Collection '{collection_name}' not found")
            return []

        results = get_mongo().find_many(
            collection_name,
            filter_query={},
            projection={'_id': 0},
            limit=10000
        )

        return results

    except Exception as e:
        logger.error(f"Error fetching EPIC collection: {e}")
        return []


# ============================================================================
# New Collection Endpoints
# ============================================================================

@envtracker_router.get("/mce", summary="Get MCE collection")
async def get_mce_collection():
    """Get MCE data from mce_s1 MongoDB collection"""
    return await _get_collection_generic('mce_s1', 'MCE')

@envtracker_router.get("/epic-s1", summary="Get EPIC S1 collection")
async def get_epic_s1_collection():
    """Get EPIC data from epic_s1 MongoDB collection"""
    return await _get_collection_generic('epic_s1', 'EPIC')

@envtracker_router.get("/dtmobile", summary="Get DT Mobile collection")
async def get_dtmobile_collection():
    """Get DT Mobile data from dtmobile_s1 MongoDB collection"""
    return await _get_collection_generic('dtmobile_s1', 'DT Mobile')

@envtracker_router.get("/fs", summary="Get Foundation Systems collection")
async def get_fs_collection():
    """Get Foundation Systems data from fs_s1 MongoDB collection"""
    return await _get_collection_generic('fs_s1', 'Foundation Systems')

@envtracker_router.get("/kpmc", summary="Get KPMC collection")
async def get_kpmc_collection():
    """Get KPMC data from kpmc_s1 MongoDB collection"""
    return await _get_collection_generic('kpmc_s1', 'KPMC')

@envtracker_router.get("/vve-s1", summary="Get VVE S1 collection")
async def get_vve_s1_collection():
    """Get VVE data from vve_s1 MongoDB collection"""
    return await _get_collection_generic('vve_s1', 'VVE')

@envtracker_router.get("/kpcc", summary="Get KPCC collection")
async def get_kpcc_collection():
    """Get Claims Release Calendar data from kpcc_s1 MongoDB collection"""
    return await _get_collection_generic('kpcc_s1', 'KPCC')


async def _get_collection_generic(collection_name: str, display_name: str):
    """Generic function to fetch collection data"""
    try:
        if not get_mongo().collection_exists(collection_name):
            logger.warning(f"Collection '{collection_name}' not found")
            return []

        results = get_mongo().find_many(
            collection_name,
            filter_query={},
            projection={'_id': 0},
            limit=10000
        )

        return results

    except Exception as e:
        logger.error(f"Error fetching {display_name} collection: {e}")
        return []
