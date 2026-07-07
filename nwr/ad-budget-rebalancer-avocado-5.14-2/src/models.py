"""
Normalized data models across DSPs.
Unifies Google DV360 (DBM) and Amazon DSP into a single abstraction.

Key concepts:
- Advertiser owns Campaigns
- Campaign has total budget and flight dates
- Campaign contains 1+ LineItems
- Sum(LineItem.budget) <= Campaign.budget
- LineItem can live on either DSP but belongs to logical campaign
"""

from __future__ import annotations
from datetime import datetime, timezone
from enum import Enum
from typing import List, Optional, Dict, Any
from pydantic import BaseModel, Field, field_validator, model_validator
import uuid


class DSPType(str, Enum):
    DV360 = "DV360"
    AMAZON = "AMAZON"


class CampaignStatus(str, Enum):
    DRAFT = "DRAFT"
    ACTIVE = "ACTIVE"
    PAUSED = "PAUSED"
    COMPLETED = "COMPLETED"
    ARCHIVED = "ARCHIVED"


class LineItemStatus(str, Enum):
    DRAFT = "DRAFT"
    ACTIVE = "ACTIVE"
    PAUSED = "PAUSED"
    COMPLETED = "COMPLETED"


class ErrorLevel(str, Enum):
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"


class LineItem(BaseModel):
    """Normalized Line Item across DSPs"""
    id: str = Field(description="Line item ID (native DSP ID)")
    name: str
    campaign_id: str = Field(description="Parent campaign ID (logical)")
    dsp: DSPType
    advertiser_id: str

    # Budget
    budget: float = Field(ge=0, description="Allocated budget for this line item")
    spent: float = Field(ge=0, default=0.0, description="Amount spent to date")
    remaining_budget: float = Field(default=0.0)

    # Flight
    start_datetime: datetime
    end_datetime: datetime

    status: LineItemStatus = LineItemStatus.ACTIVE

    # DSP-specific raw payload for debugging / passthrough
    raw: Dict[str, Any] = Field(default_factory=dict)

    # Pacing fields computed at runtime
    pacing_score: Optional[float] = None
    expected_spend: Optional[float] = None
    pacing_ratio: Optional[float] = None

    @field_validator("end_datetime")
    @classmethod
    def validate_dates(cls, v, info):
        start = info.data.get("start_datetime")
        if start and v <= start:
            raise ValueError("end_datetime must be after start_datetime")
        return v

    @model_validator(mode="after")
    def compute_remaining(self):
        self.remaining_budget = max(0.0, self.budget - self.spent)
        return self

    @property
    def is_active(self) -> bool:
        now = datetime.now(timezone.utc)
        return (
            self.status == LineItemStatus.ACTIVE
            and self.start_datetime <= now <= self.end_datetime
        )


class Campaign(BaseModel):
    """Normalized Campaign across DSPs"""
    id: str = Field(description="Logical campaign ID (may map to multiple DSP campaigns)")
    name: str
    dsp: DSPType = Field(description="Primary DSP, but line items can be cross-DSP if grouping")
    advertiser_id: str

    budget: float = Field(ge=0, description="Total campaign budget")
    spent: float = Field(ge=0, default=0.0)

    start_datetime: datetime
    end_datetime: datetime

    status: CampaignStatus = CampaignStatus.ACTIVE

    line_items: List[LineItem] = Field(default_factory=list)

    raw: Dict[str, Any] = Field(default_factory=dict)

    @field_validator("end_datetime")
    @classmethod
    def validate_dates(cls, v, info):
        start = info.data.get("start_datetime")
        if start and v <= start:
            raise ValueError("end_datetime must be after start_datetime")
        return v

    @property
    def total_line_item_budget(self) -> float:
        return sum(li.budget for li in self.line_items)

    @property
    def is_overallocated(self) -> bool:
        return self.total_line_item_budget > self.budget + 1e-6

    @property
    def remaining_budget(self) -> float:
        return max(0.0, self.budget - self.spent)

    def validate_budget(self) -> bool:
        """Ensure sum(line_items) <= campaign budget"""
        return not self.is_overallocated


class RebalanceLogEntry(BaseModel):
    """Single row in before/after table"""
    campaign_id: str
    campaign_name: str
    dsp: DSPType
    line_item_id: str
    line_item_name: str
    before_budget: float
    after_budget: float
    delta: float
    spent: float
    expected_spend: float
    pacing_score: float
    pacing_ratio: float
    status: str
    action: str = ""


class ErrorLogEntry(BaseModel):
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    dsp: DSPType | str
    campaign_id: str
    line_item_id: Optional[str] = None
    level: ErrorLevel
    code: str
    message: str
    action_taken: str = ""
    correlation_id: str = Field(default_factory=lambda: str(uuid.uuid4())[:8])


class RebalanceResult(BaseModel):
    run_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    campaigns_processed: int = 0
    line_items_processed: int = 0
    total_budget_reallocated: float = 0.0
    logs: List[RebalanceLogEntry] = Field(default_factory=list)
    errors: List[ErrorLogEntry] = Field(default_factory=list)
    dry_run: bool = False

    def add_error(self, entry: ErrorLogEntry):
        self.errors.append(entry)

    def add_log(self, entry: RebalanceLogEntry):
        self.logs.append(entry)


class DSPCredentials(BaseModel):
    advertiser_id: str
    user_id: str
    auth_type: str = "oauth2"
    credentials_path: Optional[str] = None
    api_version: Optional[str] = None
    extra: Dict[str, Any] = Field(default_factory=dict)
