"""
Google Display & Video 360 (DV360) Adapter
Formerly DoubleClick Bid Manager (DBM)

Real implementation would use:
  google-api-python-client + google-auth
  API: https://displayvideo.googleapis.com/v3

This implementation includes:
- Mock mode for testing without credentials
- Real mode skeleton with httpx calls
- Full error handling and normalization
"""

from __future__ import annotations
import asyncio
import random
import json
import os
from datetime import datetime, timezone, timedelta
from typing import List, Dict, Any

from .base import DSPAdapter
from ..models import (
    Campaign, LineItem, DSPType, CampaignStatus, LineItemStatus,
    ErrorLogEntry, ErrorLevel
)


class DV360Adapter(DSPAdapter):
    dsp_type = DSPType.DV360

    def __init__(self, config: Dict[str, Any]):
        super().__init__(config)
        self.partner_id = config.get("partner_id")
        self.api_version = config.get("api_version", "v3")
        self.mock_mode = config.get("mock_mode", True)  # default mock for demo
        # In-memory mock store to simulate external mutations
        self._mock_campaigns: Dict[str, Campaign] = {}
        self._mock_line_items: Dict[str, List[LineItem]] = {}
        self._init_mock_data()

    def _init_mock_data(self):
        """Create realistic mock data for testing"""
        now = datetime.now(timezone.utc)
        # Campaign 1: Cross-DSP campaign (exists in both DSPs)
        c1 = Campaign(
            id="CAMP-001",
            name="Holiday_Promo_Q4_2026",
            dsp=DSPType.DV360,
            advertiser_id=self.advertiser_id or "123456789",
            budget=100000.0,
            spent=35000.0,
            start_datetime=now - timedelta(days=10),
            end_datetime=now + timedelta(days=20),
            status=CampaignStatus.ACTIVE,
        )
        li1 = LineItem(
            id="DV360-LI-101",
            name="DV360_Display_Prospecting",
            campaign_id="CAMP-001",
            dsp=DSPType.DV360,
            advertiser_id=self.advertiser_id or "123456789",
            budget=40000.0,
            spent=22000.0,
            start_datetime=c1.start_datetime,
            end_datetime=c1.end_datetime,
            status=LineItemStatus.ACTIVE,
            raw={"insertionOrderId": "IO-101", "lineItemType": "DISPLAY"}
        )
        li2 = LineItem(
            id="DV360-LI-102",
            name="DV360_Video_Retargeting",
            campaign_id="CAMP-001",
            dsp=DSPType.DV360,
            advertiser_id=self.advertiser_id or "123456789",
            budget=30000.0,
            spent=8000.0,  # underpacing
            start_datetime=c1.start_datetime,
            end_datetime=c1.end_datetime,
            status=LineItemStatus.ACTIVE,
            raw={"insertionOrderId": "IO-101", "lineItemType": "VIDEO"}
        )
        # Campaign 2: DV360 only
        c2 = Campaign(
            id="CAMP-002",
            name="Evergreen_Brand_Awareness",
            dsp=DSPType.DV360,
            advertiser_id=self.advertiser_id or "123456789",
            budget=50000.0,
            spent=15000.0,
            start_datetime=now - timedelta(days=5),
            end_datetime=now + timedelta(days=25),
            status=CampaignStatus.ACTIVE,
        )
        li3 = LineItem(
            id="DV360-LI-201",
            name="DV360_YT_InStream",
            campaign_id="CAMP-002",
            dsp=DSPType.DV360,
            advertiser_id=self.advertiser_id or "123456789",
            budget=25000.0,
            spent=12000.0,
            start_datetime=c2.start_datetime,
            end_datetime=c2.end_datetime,
            status=LineItemStatus.ACTIVE,
        )
        li4 = LineItem(
            id="DV360-LI-202",
            name="DV360_Display_Premium",
            campaign_id="CAMP-002",
            dsp=DSPType.DV360,
            advertiser_id=self.advertiser_id or "123456789",
            budget=25000.0,
            spent=3000.0,  # very underpacing
            start_datetime=c2.start_datetime,
            end_datetime=c2.end_datetime,
            status=LineItemStatus.ACTIVE,
        )

        self._mock_campaigns = {c1.id: c1, c2.id: c2}
        self._mock_line_items = {
            c1.id: [li1, li2],
            c2.id: [li3, li4],
        }

    async def authenticate(self) -> bool:
        if self.mock_mode:
            await asyncio.sleep(0.1)
            self.authenticated = True
            return True

        # Real implementation skeleton:
        # credentials_path = self.config.get("credentials_path")
        # if not credentials_path or not os.path.exists(credentials_path):
        #     self._log(ErrorLogEntry(..., level=ERROR, code="AUTH_MISSING_FILE"...))
        #     return False
        # try:
        #   from google.oauth2.credentials import Credentials
        #   from googleapiclient.discovery import build
        #   ...
        # except Exception as e:
        #   log error
        try:
            cred_path = self.config.get("credentials_path")
            if cred_path and not os.path.exists(cred_path):
                self._log(ErrorLogEntry(
                    dsp=self.dsp_type,
                    campaign_id="*",
                    level=ErrorLevel.WARNING,
                    code="AUTH_FILE_NOT_FOUND",
                    message=f"Credentials file not found at {cred_path}, falling back to mock",
                    action_taken="Using mock_mode=True"
                ))
                self.mock_mode = True
            self.authenticated = True
            return True
        except Exception as e:
            self._log(ErrorLogEntry(
                dsp=self.dsp_type,
                campaign_id="*",
                level=ErrorLevel.ERROR,
                code="AUTH_FAILED",
                message=str(e),
                action_taken="Authentication failed, no API calls will succeed"
            ))
            return False

    async def list_campaigns(self) -> List[Campaign]:
        if not self.authenticated:
            await self.authenticate()

        if self.mock_mode:
            await asyncio.sleep(0.2)
            # Simulate external process adding a line item 10% of time
            if random.random() < 0.1:
                await self._simulate_external_line_item_add()
            return list(self._mock_campaigns.values())

        # Real API call would be:
        # GET https://displayvideo.googleapis.com/v3/advertisers/{advertiserId}/campaigns
        # + pagination, filtering by status ACTIVE
        raise NotImplementedError("Real DV360 API not implemented - set mock_mode=True")

    async def list_line_items(self, campaign_id: str) -> List[LineItem]:
        if not self.authenticated:
            await self.authenticate()

        if self.mock_mode:
            await asyncio.sleep(0.15)
            # Fresh fetch - always re-read to catch external adds
            items = self._mock_line_items.get(campaign_id, [])
            # Simulate spend drift
            for li in items:
                drift = random.uniform(-0.02, 0.05) * li.budget
                li.spent = max(0, min(li.budget, li.spent + drift))
            return items.copy()

        raise NotImplementedError

    async def get_line_item_spend(self, line_item_id: str) -> float:
        for items in self._mock_line_items.values():
            for li in items:
                if li.id == line_item_id:
                    return li.spent
        return 0.0

    async def update_line_item_budget(self, line_item_id: str, new_budget: float) -> bool:
        if not self.authenticated:
            await self.authenticate()

        if self.mock_mode:
            await asyncio.sleep(0.1)
            # Simulate API failure 5% of time
            if random.random() < 0.05:
                self._log(ErrorLogEntry(
                    dsp=self.dsp_type,
                    campaign_id="*",
                    line_item_id=line_item_id,
                    level=ErrorLevel.ERROR,
                    code="DV360_BUDGET_UPDATE_FAILED",
                    message=f"Simulated API failure updating line item {line_item_id} to {new_budget}",
                    action_taken="Retry will be attempted next run; budget unchanged"
                ))
                return False

            # Simulate budget update constraints
            if new_budget < 50:
                self._log(ErrorLogEntry(
                    dsp=self.dsp_type,
                    campaign_id="*",
                    line_item_id=line_item_id,
                    level=ErrorLevel.WARNING,
                    code="DV360_MIN_BUDGET_VIOLATION",
                    message=f"Requested budget {new_budget} below DV360 minimum $50",
                    action_taken=f"Clamped to $50 minimum"
                ))
                new_budget = 50.0

            # Find and update
            for camp_id, items in self._mock_line_items.items():
                for li in items:
                    if li.id == line_item_id:
                        old = li.budget
                        li.budget = round(new_budget, 2)
                        # In real API: PATCH https://displayvideo.googleapis.com/v3/advertisers/{adv}/lineItems/{id}
                        # body: {"budget": {"budgetAmount": new_budget*1e6, "budgetUnit": "CURRENCY"}}
                        return True

            self._log(ErrorLogEntry(
                dsp=self.dsp_type,
                campaign_id="*",
                line_item_id=line_item_id,
                level=ErrorLevel.ERROR,
                code="DV360_LINE_ITEM_NOT_FOUND",
                message=f"Line item {line_item_id} not found",
                action_taken="Skipped"
            ))
            return False

        # Real implementation
        # try:
        #   service = build('displayvideo', 'v3', credentials=creds)
        #   service.advertisers().lineItems().patch(...)
        # except GoogleAPICallError as e:
        #   log error
        #   return False
        return False

    async def _simulate_external_line_item_add(self):
        """Simulate another person/process adding a line item"""
        camp_id = random.choice(list(self._mock_campaigns.keys()))
        camp = self._mock_campaigns[camp_id]
        new_id = f"DV360-LI-{random.randint(900,999)}"
        if any(li.id == new_id for li in self._mock_line_items.get(camp_id, [])):
            return
        new_li = LineItem(
            id=new_id,
            name=f"DV360_Auto_Added_{new_id}",
            campaign_id=camp_id,
            dsp=DSPType.DV360,
            advertiser_id=self.advertiser_id or "123456789",
            budget=5000.0,
            spent=100.0,
            start_datetime=camp.start_datetime,
            end_datetime=camp.end_datetime,
            status=LineItemStatus.ACTIVE,
            raw={"auto_added": True}
        )
        self._mock_line_items[camp_id].append(new_li)
        self._log(ErrorLogEntry(
            dsp=self.dsp_type,
            campaign_id=camp_id,
            line_item_id=new_id,
            level=ErrorLevel.INFO,
            code="EXTERNAL_LINE_ITEM_DETECTED",
            message=f"Detected new line item {new_id} added externally to campaign {camp_id}",
            action_taken="Will include in next rebalance calculation"
        ))
