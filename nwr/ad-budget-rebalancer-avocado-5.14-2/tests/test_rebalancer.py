"""
Tests for rebalancer core algorithm
"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))

import asyncio
from datetime import datetime, timezone, timedelta
from src.models import Campaign, LineItem, DSPType, CampaignStatus, LineItemStatus
from src.dsp.dv360 import DV360Adapter
from src.dsp.amazon import AmazonDSPAdapter
from src.rebalancer import BudgetRebalancer


async def test_equal_performance_split():
    """If performance same, split evenly"""
    import random
    # Disable drift for deterministic test
    orig_uniform = random.uniform
    random.uniform = lambda a, b: 0

    config = {
        "rebalancer": {
            "dry_run": True,
            "enable_cross_dsp_rebalance": True,
            "min_line_item_budget": 50.0,
            "min_budget_pct": 0.05,
            "max_budget_shift_pct": 1.0,  # allow full shift for test
            "smoothing_alpha": 1.0,  # no smoothing for test
            "epsilon_equal_performance": 0.02
        }
    }

    dv360 = DV360Adapter({"advertiser_id": "123", "mock_mode": True})
    amz = AmazonDSPAdapter({"advertiser_id": "AMZ", "mock_mode": True})
    await dv360.authenticate()
    await amz.authenticate()

    # Override mock data to create equal performance scenario
    now = datetime.now(timezone.utc)
    start = now - timedelta(days=10)
    end = now + timedelta(days=20)
    campaign_budget = 60000.0

    # Both line items have identical pacing
    li1 = LineItem(
        id="TEST-LI-1",
        name="Equal LI 1",
        campaign_id="TEST-CAMP-EQUAL",
        dsp=DSPType.DV360,
        advertiser_id="123",
        budget=40000,
        spent=10000,  # 33% elapsed, spent 25% of budget? Let's make exactly on pace
        start_datetime=start,
        end_datetime=end,
        status=LineItemStatus.ACTIVE
    )
    li2 = LineItem(
        id="TEST-LI-2",
        name="Equal LI 2",
        campaign_id="TEST-CAMP-EQUAL",
        dsp=DSPType.AMAZON,
        advertiser_id="AMZ",
        budget=20000,
        spent=5000,  # same ratio as li1 => same pacing
        start_datetime=start,
        end_datetime=end,
        status=LineItemStatus.ACTIVE
    )

    # Manually inject
    from src.models import Campaign
    camp = Campaign(
        id="TEST-CAMP-EQUAL",
        name="Equal Test",
        dsp=DSPType.DV360,
        advertiser_id="123",
        budget=campaign_budget,
        spent=15000,
        start_datetime=start,
        end_datetime=end,
        status=CampaignStatus.ACTIVE,
        line_items=[li1, li2]
    )

    dv360._mock_campaigns = {camp.id: camp}
    dv360._mock_line_items = {camp.id: [li1]}
    amz._mock_campaigns = {camp.id: camp}
    amz._mock_line_items = {camp.id: [li2]}

    # Need to make spent match expected exactly for equal scores
    # 10 days /30 days = 0.333 expected ratio
    # For li1: expected = 40000*0.333=13333, spent=10000 => ratio 0.75
    # For li2: expected = 20000*0.333=6666, spent=5000 => ratio 0.75 => equal!
    # So they should split evenly: 30000 each

    rebalancer = BudgetRebalancer(
        adapters={DSPType.DV360: dv360, DSPType.AMAZON: amz},
        config=config,
        dry_run=True
    )

    result = await rebalancer.rebalance_all(campaign_filter="TEST-CAMP-EQUAL")
    random.uniform = orig_uniform
    assert result.campaigns_processed == 1
    logs = {l.line_item_id: l for l in result.logs}
    # Both should be ~30000 after even split
    assert abs(logs["TEST-LI-1"].after_budget - 30000) < 1.0, f"Got {logs['TEST-LI-1'].after_budget}"
    assert abs(logs["TEST-LI-2"].after_budget - 30000) < 1.0, f"Got {logs['TEST-LI-2'].after_budget}"
    print(f"PASS equal performance split: LI1 {logs['TEST-LI-1'].after_budget}, LI2 {logs['TEST-LI-2'].after_budget}")


async def test_better_performer_gets_more():
    import random
    orig_uniform = random.uniform
    random.uniform = lambda a, b: 0

    config = {
        "rebalancer": {
            "dry_run": True,
            "enable_cross_dsp_rebalance": True,
            "min_line_item_budget": 50.0,
            "min_budget_pct": 0.05,
            "max_budget_shift_pct": 1.0,
            "smoothing_alpha": 1.0,
            "epsilon_equal_performance": 0.01
        }
    }
    dv360 = DV360Adapter({"advertiser_id": "123", "mock_mode": True})
    amz = AmazonDSPAdapter({"advertiser_id": "AMZ", "mock_mode": True})
    await dv360.authenticate()
    await amz.authenticate()

    now = datetime.now(timezone.utc)
    start = now - timedelta(days=10)
    end = now + timedelta(days=20)

    li_good = LineItem(
        id="GOOD-LI",
        name="Good Performer",
        campaign_id="TEST-CAMP-PERF",
        dsp=DSPType.DV360,
        advertiser_id="123",
        budget=30000,
        spent=15000,  # ahead of pace => good
        start_datetime=start,
        end_datetime=end,
        status=LineItemStatus.ACTIVE
    )
    li_bad = LineItem(
        id="BAD-LI",
        name="Bad Performer",
        campaign_id="TEST-CAMP-PERF",
        dsp=DSPType.AMAZON,
        advertiser_id="AMZ",
        budget=30000,
        spent=3000,  # behind => bad
        start_datetime=start,
        end_datetime=end,
        status=LineItemStatus.ACTIVE
    )

    from src.models import Campaign
    camp = Campaign(
        id="TEST-CAMP-PERF",
        name="Perf Test",
        dsp=DSPType.DV360,
        advertiser_id="123",
        budget=60000,
        spent=18000,
        start_datetime=start,
        end_datetime=end,
        status=CampaignStatus.ACTIVE,
        line_items=[li_good, li_bad]
    )

    dv360._mock_campaigns = {camp.id: camp}
    dv360._mock_line_items = {camp.id: [li_good]}
    amz._mock_campaigns = {camp.id: camp}
    amz._mock_line_items = {camp.id: [li_bad]}

    rebalancer = BudgetRebalancer(
        adapters={DSPType.DV360: dv360, DSPType.AMAZON: amz},
        config=config,
        dry_run=True
    )

    result = await rebalancer.rebalance_all(campaign_filter="TEST-CAMP-PERF")
    random.uniform = orig_uniform
    logs = {l.line_item_id: l for l in result.logs}
    good_after = logs["GOOD-LI"].after_budget
    bad_after = logs["BAD-LI"].after_budget

    assert good_after > bad_after, f"Good performer should get more: good={good_after}, bad={bad_after}"
    assert abs((good_after + bad_after) - 60000) < 1.0, "Sum must equal campaign budget"
    print(f"PASS better performer gets more: GOOD {good_after:.2f} > BAD {bad_after:.2f}")


async def test_external_line_item_handling():
    """Ensure fresh fetch picks up externally added line items"""
    import random
    orig_uniform = random.uniform
    orig_random = random.random
    random.uniform = lambda a, b: 0
    random.random = lambda: 1.0  # disable external add simulation

    config = {
        "rebalancer": {
            "dry_run": True,
            "enable_cross_dsp_rebalance": True,
            "min_line_item_budget": 50.0,
            "min_budget_pct": 0.01,
            "max_budget_shift_pct": 1.0,
            "smoothing_alpha": 1.0,
            "epsilon_equal_performance": 0.02
        }
    }
    dv360 = DV360Adapter({"advertiser_id": "123", "mock_mode": True})
    await dv360.authenticate()

    # Simulate external add by directly injecting
    now = datetime.now(timezone.utc)
    camp_id = "CAMP-001"
    original_count = len(dv360._mock_line_items[camp_id])
    # Manually add
    from src.models import LineItem, LineItemStatus
    new_li = LineItem(
        id="EXTERNAL-LI-999",
        name="Externally Added",
        campaign_id=camp_id,
        dsp=DSPType.DV360,
        advertiser_id="123",
        budget=5000,
        spent=0,
        start_datetime=now - timedelta(days=1),
        end_datetime=now + timedelta(days=10),
        status=LineItemStatus.ACTIVE
    )
    dv360._mock_line_items[camp_id].append(new_li)
    assert len(dv360._mock_line_items[camp_id]) == original_count + 1

    rebalancer = BudgetRebalancer(
        adapters={DSPType.DV360: dv360},
        config=config,
        dry_run=True
    )
    result = await rebalancer.rebalance_all(campaign_filter=camp_id)
    random.uniform = orig_uniform
    random.random = orig_random
    # Should include external LI in logs
    li_ids = [l.line_item_id for l in result.logs]
    assert "EXTERNAL-LI-999" in li_ids, f"External LI not found in {li_ids}"
    print(f"PASS external LI handling: found {li_ids}")


if __name__ == "__main__":
    asyncio.run(test_equal_performance_split())
    asyncio.run(test_better_performer_gets_more())
    asyncio.run(test_external_line_item_handling())
    print("All rebalancer tests passed!")
