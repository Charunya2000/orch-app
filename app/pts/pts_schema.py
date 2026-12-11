"""
Generic Performance Testing Analysis Schema
Flexible data models for any application's performance analysis
"""
from pydantic import BaseModel, Field
from typing import List, Dict, Any, Optional, Union
from datetime import datetime
from enum import Enum
from uuid import UUID
import uuid


class DataSourceType(str, Enum):
    """Generic data source types"""
    LOAD_RUNNER = "loadrunner"
    DYNATRACE = "dynatrace" 
    AZURE_INSIGHTS = "azure_insights"
    MAPPING_SHEET = "mapping_sheet"
    TEST_INFO = "test_info"
    CUSTOM = "custom"


class AnalysisStatus(str, Enum):
    """Analysis status enum"""
    INITIATED = "initiated"
    DATA_LOADING = "data_loading"
    ANALYZING = "analyzing"
    GENERATING_INSIGHTS = "generating_insights"
    COMPLETED = "completed"
    ERROR = "error"


class SeverityLevel(str, Enum):
    """Severity levels"""
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    INFO = "info"


class PTSAnalysisRequest(BaseModel):
    """Generic request for performance analysis"""
    application_name: str = Field(..., description="Name of the application (e.g., VVE, API-X)")
    test_name: str = Field(..., description="Name of the specific test")
    test_date: Optional[str] = Field(None, description="Test execution date (YYYY-MM-DD)")
    description: Optional[str] = Field(None, description="Test description")
    data_path: Optional[str] = Field(None, description="Path to test data files")
    test_identifier: Optional[str] = Field(None, description="Test identifier (e.g., test_1, test_2) for multi-file analysis")


class PTSAnalysisResponse(BaseModel):
    """Response for analysis initiation"""
    success: bool
    message: str
    session_id: str
    application_name: str
    test_name: str
    status: AnalysisStatus
    error: Optional[str] = None


class PTSRawData(BaseModel):
    """Container for raw performance data"""
    source_type: DataSourceType
    source_file: str
    data: Dict[str, Any]
    timestamp: datetime = Field(default_factory=datetime.now)
    metadata: Optional[Dict[str, Any]] = None


class PTSThreshold(BaseModel):
    """Generic performance threshold"""
    metric_name: str
    threshold_value: Union[float, str]
    operator: str = Field(default="<=", description="Comparison operator")
    unit: Optional[str] = None
    category: Optional[str] = None


class PTSMetric(BaseModel):
    """Generic performance metric"""
    name: str
    value: Union[float, int, str]
    unit: Optional[str] = None
    category: Optional[str] = None
    source: Optional[str] = None
    timestamp: Optional[datetime] = None
    metadata: Optional[Dict[str, Any]] = None


class PTSInsight(BaseModel):
    """Generated performance insight"""
    category: str
    severity: SeverityLevel
    title: str
    description: str
    affected_components: List[str] = []
    metrics: Dict[str, Any] = {}
    recommendations: List[str] = []
    evidence: Optional[Dict[str, Any]] = None


class PTSBottleneck(BaseModel):
    """Identified performance bottleneck"""
    component: str
    description: str
    severity: SeverityLevel
    root_cause: str
    impact: str
    recommendations: List[str] = []
    supporting_data: Optional[Dict[str, Any]] = None


class PTSRecommendation(BaseModel):
    """Performance improvement recommendation"""
    category: str
    priority: SeverityLevel
    title: str
    description: str
    implementation_effort: str = Field(default="medium", description="low, medium, high")
    expected_impact: str = Field(default="medium", description="low, medium, high")
    steps: List[str] = []


class PTSExecutiveSummary(BaseModel):
    """Executive summary of analysis as markdown string"""
    summary: str = Field(..., description="Complete executive summary in markdown format")
    sla_status: str = Field(..., description="SLA compliance status: MET/NOT_MET/PARTIAL")
    run_id: str = Field(..., description="Unique run identifier for this analysis")


class PTSWorkflowState(BaseModel):
    """Complete workflow state for performance analysis"""
    # Session info
    session_id: str
    application_name: str
    test_name: str
    test_date: Optional[str] = None
    description: Optional[str] = None
    
    # Status
    status: AnalysisStatus = AnalysisStatus.INITIATED
    created_at: datetime = Field(default_factory=datetime.now)
    updated_at: Optional[datetime] = None
    test_identifier: Optional[str] = None
    
    # Data
    raw_data: List[PTSRawData] = []
    thresholds: List[PTSThreshold] = []
    metrics: List[PTSMetric] = []
    
    # Results (legacy format for backward compatibility)
    insights: List[PTSInsight] = []
    bottlenecks: List[PTSBottleneck] = []
    recommendations: List[PTSRecommendation] = []
    executive_summary: Optional[PTSExecutiveSummary] = None
    
    # New unified markdown results
    comprehensive_insights: Optional[str] = None
    unified_bottlenecks: Optional[str] = None
    unified_recommendations: Optional[str] = None
    executive_summary_md: Optional[str] = None
    sla_status: Optional[str] = None
    run_id: Optional[str] = None
    report_url: Optional[str] = None  # URL to PDF report in blob storage
    
    # Metadata
    data_sources: List[DataSourceType] = []
    processing_log: List[str] = []
    error_message: Optional[str] = None


class PTSSessionInfo(BaseModel):
    """Session information"""
    session_id: str
    application_name: str
    test_name: str
    test_date: Optional[str] = None
    status: AnalysisStatus
    created_at: datetime
    updated_at: Optional[datetime] = None
    progress_percentage: int = 0


class PTSApplicationSummary(BaseModel):
    """Summary for an application's tests"""
    application_name: str
    total_tests: int
    latest_test_date: Optional[str] = None
    test_periods: List[str] = []  # e.g., ["2024-09", "2024-10"]
    active_sessions: int = 0


class PTSTestHistory(BaseModel):
    """Test history for MongoDB storage"""
    _id: Optional[str] = None
    session_id: str
    application_name: str
    test_name: str
    test_date: Optional[str] = None
    status: str
    insights_count: int
    recommendations_count: int
    executive_summary: Optional[Dict[str, Any]] = None
    created_at: datetime
    completed_at: Optional[datetime] = None


class PTSAnalysisResult(BaseModel):
    """Simplified analysis result for API output"""
    session_id: str
    application_name: str
    test_name: str
    test_date: Optional[str] = None
    status: str
    run_id: str = Field(..., description="Unique run identifier")
    sla: str = Field(..., description="SLA compliance status: MET/NOT_MET/PARTIAL")
    
    # Unified detailed outputs as markdown strings
    insights: str = Field(..., description="Comprehensive insights in markdown format")
    executive_summary: str = Field(..., description="Executive summary in markdown format") 
    bottlenecks: str = Field(..., description="Unified bottleneck analysis in markdown format")
    recommendations: str = Field(..., description="Unified recommendations in markdown format")
    
    # Timestamps
    created_at: datetime
    updated_at: datetime