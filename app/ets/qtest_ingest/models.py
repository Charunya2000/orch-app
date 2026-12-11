"""
Data models for qTest ingestion pipeline.

Defines Pydantic models for type safety and validation.
"""

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from uuid import uuid4


@dataclass
class TestStep:
    """Single test step within a test case."""
    id: Optional[int]
    description: str
    order: Optional[int]
    expected: str
    plain_value_text: str


@dataclass
class TestCaseProperties:
    """Extracted properties from a test case."""
    status: str = ""
    tc_type: str = ""
    priority: str = ""
    automation: str = ""
    automation_content: str = ""
    automation_date: str = ""
    functionality: str = ""
    market: str = ""
    shared: str = ""


@dataclass
class ProjectMetadata:
    """Project metadata and sync information."""
    id: str = field(default_factory=lambda: str(uuid4()))
    project_id: int = 0
    name: str = ""
    description: str = ""
    test_case_count: int = 0
    module_count: int = 0
    source_type: str = "qtest"
    app: str = "SmartNotes"
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    last_sync_date: Optional[datetime] = None
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary with ISO formatted dates."""
        data = asdict(self)
        data["createdAt"] = self.created_at.isoformat()
        data["updatedAt"] = self.updated_at.isoformat()
        if self.last_sync_date:
            data["lastSyncDate"] = self.last_sync_date.isoformat()
        # Snake case to camelCase conversion
        data["projectId"] = data.pop("project_id")
        data["testCaseCount"] = data.pop("test_case_count")
        data["moduleCount"] = data.pop("module_count")
        data["sourceType"] = data.pop("source_type")
        del data["created_at"], data["updated_at"], data["last_sync_date"]
        return data


@dataclass
class ModuleNode:
    """Module/folder node in the test case hierarchy."""
    id: str = field(default_factory=lambda: str(uuid4()))
    qtest_module_id: int = 0
    name: str = ""
    order: Optional[int] = None
    pid: Optional[int] = None
    created_date: Optional[str] = None
    last_modified_date: Optional[str] = None
    parent_id: Optional[int] = None
    description: str = ""
    level: int = 1
    project_id: int = 0
    project_name: str = ""
    source_type: str = "qtest-module"
    app: str = "SmartNotes"
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary with ISO formatted dates."""
        data = asdict(self)
        data["createdAt"] = self.created_at.isoformat()
        data["updatedAt"] = self.updated_at.isoformat()
        # Snake case to camelCase conversion
        data["qtestModuleId"] = data.pop("qtest_module_id")
        data["lastModifiedDate"] = data.pop("last_modified_date")
        data["parentId"] = data.pop("parent_id")
        data["projectId"] = data.pop("project_id")
        data["projectName"] = data.pop("project_name")
        data["sourceType"] = data.pop("source_type")
        del data["created_at"], data["updated_at"]
        return data


@dataclass
class TestCase:
    """Complete test case with details and steps."""
    id: str = field(default_factory=lambda: str(uuid4()))
    qtest_id: int = 0
    name: str = ""
    order: Optional[int] = None
    pid: Optional[int] = None
    created_date: Optional[str] = None
    last_modified_date: Optional[str] = None
    description: str = ""
    precondition: str = ""
    parent_id: Optional[int] = None
    module_id: Optional[int] = None
    module_name: str = ""
    project_id: int = 0
    project_name: str = ""
    source_type: str = "qtest-testcase"
    status: str = ""
    tc_type: str = ""
    priority: str = ""
    automation: str = ""
    automation_content: str = ""
    automation_date: str = ""
    functionality: str = ""
    market: str = ""
    shared: str = ""
    test_steps: List[Dict[str, Any]] = field(default_factory=list)
    app: str = "SmartNotes"
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary with ISO formatted dates."""
        data = asdict(self)
        data["createdAt"] = self.created_at.isoformat()
        data["updatedAt"] = self.updated_at.isoformat()
        # Snake case to camelCase conversion
        data["qtestId"] = data.pop("qtest_id")
        data["lastModifiedDate"] = data.pop("last_modified_date")
        data["parentId"] = data.pop("parent_id")
        data["moduleId"] = data.pop("module_id")
        data["moduleName"] = data.pop("module_name")
        data["projectId"] = data.pop("project_id")
        data["projectName"] = data.pop("project_name")
        data["sourceType"] = data.pop("source_type")
        data["tcType"] = data.pop("tc_type")
        data["automationContent"] = data.pop("automation_content")
        data["automationDate"] = data.pop("automation_date")
        data["testSteps"] = data.pop("test_steps")
        del data["created_at"], data["updated_at"]
        return data


@dataclass
class SyncResult:
    """Result of a project sync operation."""
    success: bool
    project_name: str
    project_id: Optional[int] = None
    test_case_count: int = 0
    module_count: int = 0
    tc_added: int = 0
    tc_updated: int = 0
    modules_added: int = 0
    modules_updated: int = 0
    sync_type: str = "full"  # 'full' or 'incremental'
    duration_seconds: float = 0.0
    error: str = ""
    partial: bool = False
    warnings: List[str] = field(default_factory=list)
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary."""
        return asdict(self)
    
    def __str__(self) -> str:
        if not self.success:
            return f"❌ {self.project_name}: {self.error}"
        
        if self.sync_type == "full":
            return (
                f"✅ {self.project_name} (full): "
                f"{self.test_case_count} test cases, {self.module_count} modules "
                f"({self.duration_seconds:.1f}s)"
            )
        else:
            return (
                f"✅ {self.project_name} (incr): "
                f"+{self.tc_added}/{self.tc_updated} test cases, "
                f"+{self.modules_added}/{self.modules_updated} modules "
                f"({self.duration_seconds:.1f}s)"
            )
