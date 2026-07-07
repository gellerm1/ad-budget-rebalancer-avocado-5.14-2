"""
Abstract DSP Adapter - normalizes DV360 and Amazon DSP APIs
"""

from __future__ import annotations
from abc import ABC, abstractmethod
from typing import List, Dict, Any, Optional
from datetime import datetime

from ..models import Campaign, LineItem, DSPType, ErrorLogEntry


class DSPAdapter(ABC):
    """Base class for all DSP integrations"""

    dsp_type: DSPType

    def __init__(self, config: Dict[str, Any]):
        self.config = config
        self.advertiser_id = config.get("advertiser_id")
        self.authenticated = False
        self._error_log: List[ErrorLogEntry] = []

    @abstractmethod
    async def authenticate(self) -> bool:
        """Authenticate using config.json credentials (oauth, api key, etc.)"""
        pass

    @abstractmethod
    async def list_campaigns(self) -> List[Campaign]:
        """Fetch all campaigns for advertiser, normalized"""
        pass

    @abstractmethod
    async def list_line_items(self, campaign_id: str) -> List[LineItem]:
        """Fetch line items for a campaign, normalized"""
        pass

    @abstractmethod
    async def get_line_item_spend(self, line_item_id: str) -> float:
        """Get current spend for line item"""
        pass

    @abstractmethod
    async def update_line_item_budget(self, line_item_id: str, new_budget: float) -> bool:
        """Update line item budget. Returns success bool. Must log errors."""
        pass

    def get_errors(self) -> List[ErrorLogEntry]:
        return self._error_log

    def clear_errors(self):
        self._error_log = []

    # Helper to simulate fresh fetch (handles external line item adds)
    async def refresh_campaign(self, campaign_id: str) -> Campaign:
        """Re-fetch campaign + line items fresh - handles external mutations"""
        campaigns = await self.list_campaigns()
        for c in campaigns:
            if c.id == campaign_id:
                line_items = await self.list_line_items(campaign_id)
                c.line_items = line_items
                c.spent = sum(li.spent for li in line_items)
                return c
        raise ValueError(f"Campaign {campaign_id} not found in {self.dsp_type}")

    def _log(self, entry: ErrorLogEntry):
        self._error_log.append(entry)
