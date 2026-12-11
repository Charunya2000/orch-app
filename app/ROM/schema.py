from pydantic import BaseModel, Field
from typing import List, Optional, Dict, Any
from uuid import UUID
from datetime import datetime
from enum import Enum


class ProcessingStatus(str, Enum):
    """Status enum for ROM processing stages"""
    INITIATED = "initiated"
    INPUT_PROCESSED = "input_processed"
    SIMILAR_ROM_FOUND = "similar_rom_found"
    DETAILS_EXTRACTED = "details_extracted"
    USER_REVIEW_PENDING = "user_review_pending"
    USER_APPROVED = "user_approved"
    GENERATING_ROM = "generating_rom"
    DETAILED_ROM_GENERATED = "detailed_rom_generated"
    DETAILED_ROM_REVIEW_PENDING = "detailed_rom_review_pending"
    DETAILED_ROM_APPROVED = "detailed_rom_approved"
    FINAL_SUMMARY_GENERATED = "final_summary_generated"
    COMPLETED = "completed"
    ERROR = "error"


class InitialResponse(BaseModel):
    """Response model for initial ROM processing request"""
    message: str
    project_id: UUID
    status: ProcessingStatus = ProcessingStatus.INITIATED
    session_id: str


class ROMInputData(BaseModel):
    """Input data structure for ROM processing"""
    project_id: UUID
    project_title: str
    project_description: str
    confidence_level: int = Field(default=10, ge=1, le=100, description="Confidence level % — accepted values: 10, 25, 50, 75")
    constraints: Optional[str] = None
    additional: Optional[str] = None
    in_scope: Optional[str] = None
    out_scope: Optional[str] = None
    risks: Optional[str] = None
    markets: Optional[str] = None
    files_content: Optional[str] = None
    selected_project_ids: Optional[List[str]] = None
    selected_project_titles: Optional[List[str]] = None


class ProcessedInput(BaseModel):
    """Structured representation of processed input"""
    project_id: UUID
    project_title: str
    project_description: str
    confidence_level: int
    constraints: Optional[str] = None
    additional_info: Optional[str] = None
    in_scope: Optional[str] = None
    out_scope: Optional[str] = None
    risks: Optional[str] = None
    markets: List[str] = Field(default_factory=list)
    files_content: Optional[str] = None
    consolidated_text: str


class SimilarROM(BaseModel):
    """Similar ROM data from AI Search"""
    project_id: str
    title: str
    description: str
    domain: Optional[str] = None
    business_unit: Optional[str] = None
    project_category: Optional[str] = None
    priority: Optional[str] = None
    overall_summary: Optional[str] = None
    scope_in_scope: List[str] = Field(default_factory=list)
    scope_out_of_scope: List[str] = Field(default_factory=list)
    assumptions: List[str] = Field(default_factory=list)
    issues_and_risks: List[str] = Field(default_factory=list)
    application_teams: List[str] = Field(default_factory=list)
    it_teams: List[str] = Field(default_factory=list)
    vendor_names: List[str] = Field(default_factory=list)
    markets: List[str] = Field(default_factory=list)
    deployment_model: Optional[str] = None
    confidence_level: Optional[str] = None
    score: float = 0.0


class ExtractedDetails(BaseModel):
    """Extracted and structured ROM details"""
    overview: str
    overview_details: Dict[str, str] = Field(default_factory=dict)
    scope: Dict[str, List[str]] = Field(default_factory=dict)
    assumptions: List[str] = Field(default_factory=list)
    issues_and_risks: List[str] = Field(default_factory=list)
    vendors: List[str] = Field(default_factory=list)
    markets: List[str] = Field(default_factory=list)
    it_teams: List[str] = Field(default_factory=list)
    application_teams: List[str] = Field(default_factory=list)
    deployment_model: Optional[str] = None
    confidence_level: str


class DetailedROMItem(BaseModel):
    """Individual detailed ROM line item"""
    s_no: str
    application_team: str
    high_level_rom_k: str
    estimating_assumptions: str


class DetailedROM(BaseModel):
    """Collection of detailed ROM items"""
    items: List[DetailedROMItem] = Field(default_factory=list)
    total_cost: str = "TBD"


class SummaryROM(BaseModel):
    """Final summary ROM"""
    name: str
    rom_confidence_level: str
    executive_summary: str
    estimate_lineage: Optional[str] = None  # Business-focused explanation of cost estimation rationale


class UserFeedback(BaseModel):
    """User feedback model"""
    approved: bool
    feedback: Optional[str] = None
    changes: Optional[Dict[str, Any]] = None
    timestamp: datetime = Field(default_factory=datetime.now)
    review_type: Optional[str] = Field(default="general", description="Type of review: 'details' or 'detailed_rom'")
    
    def validate_feedback(self) -> bool:
        """Validate feedback structure"""
        if not self.approved and not self.feedback:
            return False
        return True


class WorkflowState(BaseModel):
    """Complete workflow state"""
    # Core identifiers
    project_id: UUID
    session_id: str
    status: ProcessingStatus = ProcessingStatus.INITIATED
    
    # Input data
    input_data: Optional[ROMInputData] = None
    processed_input: Optional[ProcessedInput] = None
    
    # Processing results
    similar_rom: Optional[SimilarROM] = None
    similar_roms_list: List[SimilarROM] = Field(default_factory=list)
    similar_roms_content: List[str] = Field(default_factory=list, description="Full text content from similar ROMs (semantic search results)")
    extracted_details: Optional[ExtractedDetails] = None
    
    # User interaction
    user_feedback: Optional[UserFeedback] = None
    review_iteration: int = 0
    max_review_iterations: int = Field(default=3, description="Maximum number of review iterations")
    review_timeout_hours: int = Field(default=24, description="Hours to wait for review before auto-approval")
    
    # ROM generation
    detailed_rom: Optional[DetailedROM] = None
    summary_rom: Optional[SummaryROM] = None
    
    # System fields
    created_at: datetime = Field(default_factory=datetime.now)
    updated_at: datetime = Field(default_factory=datetime.now)
    # Fatal error — set only when status == ProcessingStatus.ERROR
    error_message: Optional[str] = None
    # Non-fatal warning — set for partial failures (e.g. LLM extraction fallback)
    # Does NOT change success flag; surfaced as advisory to the UI
    warning_message: Optional[str] = None

    class Config:
        arbitrary_types_allowed = True


class GraphConfig(BaseModel):
    """Configuration for the ROM processing graph"""
    thread_id: str
    configurable: Dict[str, Any] = Field(default_factory=dict)


# Response models for API endpoints
class ProcessResponse(BaseModel):
    """Response for processing requests"""
    success: bool
    message: str
    data: Optional[Dict[str, Any]] = None
    session_id: Optional[str] = None
    status: Optional[ProcessingStatus] = None


class ReviewRequest(BaseModel):
    """Request for user review"""
    session_id: str
    feedback: UserFeedback


class StatusResponse(BaseModel):
    """Status check response"""
    session_id: str
    status: ProcessingStatus
    current_step: str
    data: Optional[Dict[str, Any]] = None
    error: Optional[str] = None


# Step-specific response models for API endpoints
class ProcessInputResponse(BaseModel):
    """Response model for process_input step"""
    success: bool
    message: str
    session_id: str
    project_id: str
    status: ProcessingStatus
    processed_input: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
