"""
Amazon DSP Adapter

Real implementation would use:
  Amazon Advertising API: https://advertising-api.amazon.com/dsp/
  OAuth2 flow, profile handling

Mock mode included for demo.
"""

from __future__ import annotations
import asyncio
import random
from datetime import datetime, timezone, timedelta
from typing import List, Dict, Any

from .base import DSPAdapter
from ..models import (
    Campaign, LineItem, DSPType, CampaignStatus, LineItemStatus,
    ErrorLogEntry, ErrorLevel
)


class AmazonDSPAdapter(DSPAdapter):
    dsp_type = DSPType.AMAZON

    def __init__(self, config: Dict[str, Any]):
        super().__init__(config)
        self.profile_id = config.get("profile_id")
        self.region = config.get("region", "NA")
        self.api_endpoint = config.get("api_endpoint", "https://advertising-api.amazon.com")
        self.mock_mode = config.get("mock_mode", True)
        self._mock_campaigns: Dict[str, Campaign] = {}
        self._mock_line_items: Dict[str, List[LineItem]] = {}
        self._init_mock_data()

    def _init_mock_data(self):
        now = datetime.now(timezone.utc)
        # Campaign 1: Cross-DSP shared logical campaign CAMP-001
        # In Amazon, campaign ID might be different but we map to same logical ID for cross-DSP rebalance
        c1 = Campaign(
            id="CAMP-001",  # same logical ID as DV360 for cross-DSP
            name="Holiday_Promo_Q4_2026",
            dsp=DSPType.AMAZON,
            advertiser_id=self.advertiser_id or "AMZ-ADV-001",
            budget=100000.0,  # same total, but line items from both DSPs share it
            spent=28000.0,
            start_datetime=now - timedelta(days=10),
            end_datetime=now + timedelta(days=20),
            status=CampaignStatus.ACTIVE,
            raw={"amazonOrderId": "AMZ-ORDER-001"}
        )
        li_amz1 = LineItem(
            id="AMZ-LI-301",
            name="Amazon_Display_Prime_Audience",
            campaign_id="CAMP-001",
            dsp=DSPType.AMAZON,
            advertiser_id=self.advertiser_id or "AMZ-ADV-001",
            budget=30000.0,
            spent=18000.0,  # good pacing
            start_datetime=c1.start_datetime,
            end_datetime=c1.end_datetime,
            status=LineItemStatus.ACTIVE,
            raw={"orderId": "AMZ-ORDER-001", "lineItemType": "STANDARD_DISPLAY"}
        )
        # Campaign 3: Amazon only
        c3 = Campaign(
            id="CAMP-003",
            name="Amazon_BackToSchool_2026",
            dsp=DSPType.AMAZON,
            advertiser_id=self.advertiser_id or "AMZ-ADV-001",
            budget=75000.0,
            spent=20000.0,
            start_datetime=now - timedelta(days=8),
            end_datetime=now + timedelta(days=22),
            status=CampaignStatus.ACTIVE,
        )
        li_amz2 = LineItem(
            id="AMZ-LI-401",
            name="Amazon_StreamingTV_Retarget",
            campaign_id="CAMP-003",
            dsp=DSPType.AMAZON,
            advertiser_id=self.advertiser_id or "AMZ-ADV-001",
            budget=40000.0,
            spent=16000.0,
            start_datetime=c3.start_datetime,
            end_datetime=c3.end_datetime,
            status=LineItemStatus.ACTIVE,
        )
        li_amz3 = LineItem(
            id="AMZ-LI-402",
            name="Amazon_Audio_Podcast",
            campaign_id="CAMP-003",
            dsp=DSPType.AMAZON,
            advertiser_id=self.advertiser_id or "AMZ-ADV-001",
            budget=35000.0,
            spent=4000.0,  # underpacing badly
            start_datetime=c3.start_datetime,
            end_datetime=c3.end_datetime,
            status=LineItemStatus.ACTIVE,
        )

        self._mock_campaigns = {c1.id: c1, c3.id: c3}
        self._mock_line_items = {
            c1.id: [li_amz1],
            c3.id: [li_amz2, li_amz3],
        }

    async def authenticate(self) -> bool:
        if self.mock_mode:
            await asyncio.sleep(0.1)
            self.authenticated = True
            return True

        # Real flow:
        # 1. Load refresh token from credentials_path
        # 2. Exchange for access token via https://api.amazon.com/auth/o2/token
        # 3. Set Authorization header + Amazon-Advertising-API-ClientId + profile
        # 4. Handle token expiry
        try:
            # placeholder
            self.authenticated = True
            return True
        except Exception as e:
            self._log(ErrorLogEntry(
                dsp=self.dsp_type,
                campaign_id="*",
                level=ErrorLevel.ERROR,
                code="AMZ_AUTH_FAILED",
                message=str(e),
                action_taken="Authentication failed"
            ))
            return False

    async def list_campaigns(self) -> List[Campaign]:
        if not self.authenticated:
            await self.authenticate()

        if self.mock_mode:
            await asyncio.sleep(0.2)
            if random.random() < 0.08:
                await self._simulate_external_line_item_add()
            return list(self._mock_campaigns.values())

        # Real: GET /dsp/orders?advertiserId={id}
        # Amazon DSP uses "Orders" as campaign equivalent
        raise NotImplementedError

    async def list_line_items(self, campaign_id: str) -> List[LineItem]:
        if not self.authenticated:
            await self.authenticate()

        if self.mock_mode:
            await asyncio.sleep(0.15)
            items = self._mock_line_items.get(campaign_id, [])
            for li in items:
                drift = random.uniform(-0.03, 0.04) * li.budget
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
            await asyncio.sleep(0.12)
            # Amazon has stricter validation
            if random.random() < 0.04:
                self._log(ErrorLogEntry(
                    dsp=self.dsp_type,
                    campaign_id="*",
                    line_item_id=line_item_id,
                    level=ErrorLevel.ERROR,
                    code="AMZ_THROTTLED",
                    message=f"Amazon DSP throttled request for {line_item_id}",
                    action_taken="Will retry next cycle, budget unchanged"
                ))
                return False

            if new_budget < 100:
                self._log(ErrorLogEntry(
                    dsp=self.dsp_type,
                    campaign_id="*",
                    line_item_id=line_item_id,
                    level=ErrorLevel.WARNING,
                    code="AMZ_MIN_BUDGET",
                    message=f"Budget {new_budget} below Amazon minimum $100",
                    action_taken="Clamped to $100"
                ))
                new_budget = 100.0

            for camp_id, items in self._mock_line_items.items():
                for li in items:
                    if li.id == line_item_id:
                        li.budget = round(new_budget, 2)
                        return True

            self._log(ErrorLogEntry(
                dsp=self.dsp_type,
                campaign_id="*",
                line_item_id=line_item_id,
                level=ErrorLevel.ERROR,
                code="AMZ_LINE_ITEM_NOT_FOUND",
                message=f"Line item {line_item_id} not found in Amazon DSP",
                action_taken="Skipped"
            ))
            return False

        # Real: PUT /dsp/lineItems/{id} with budget cap
        return False

    async def _simulate_external_line_item_add(self):
        camp_id = random.choice(list(self._mock_campaigns.keys()))
        camp = self._mock_campaigns[camp_id]
        new_id = f"AMZ-LI-{random.randint(900,999)}"
        if any(li.id == new_id for li in self._mock_line_items.get(camp_id, [])):
            return
        new_li = LineItem(
            id=new_id,
            name=f"Amazon_Auto_Added_{new_id}",
            campaign_id=camp_id,
            dsp=DSPType.AMAZON,
            advertiser_id=self.advertiser_id or "AMZ-ADV-001",
            budget=6000.0,
            spent=150.0,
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
            message=f"Detected new Amazon line item {new_id} externally added",
            action_taken="Including in rebalance"
        ))
