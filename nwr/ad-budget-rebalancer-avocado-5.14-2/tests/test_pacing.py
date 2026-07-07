"""
Tests for pacing logic
"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))

from datetime import datetime, timezone, timedelta
from src.models import LineItem, DSPType, LineItemStatus
from src.pacing import calculate_pacing, project_full_delivery


def test_pacing_on_track():
    now = datetime.now(timezone.utc)
    start = now - timedelta(days=10)
    end = now + timedelta(days=20)
    # 10 days elapsed of 30 total = 33.3% expected
    # budget 30000, expected = 10000, spent 10000 => on pace
    li = LineItem(
        id="test-1",
        name="test",
        campaign_id="CAMP-001",
        dsp=DSPType.DV360,
        advertiser_id="123",
        budget=30000,
        spent=10000,
        start_datetime=start,
        end_datetime=end,
        status=LineItemStatus.ACTIVE
    )
    exp, ratio, score, ideal = calculate_pacing(li, now)
    assert abs(exp - 10000) < 100  # allow small drift
    assert abs(ratio - 1.0) < 0.05
    assert abs(score - 1.0) < 0.05
    print(f"PASS on_track: exp={exp:.2f} ratio={ratio:.2f} score={score:.2f}")


def test_pacing_behind():
    now = datetime.now(timezone.utc)
    start = now - timedelta(days=10)
    end = now + timedelta(days=20)
    li = LineItem(
        id="test-2",
        name="test behind",
        campaign_id="CAMP-001",
        dsp=DSPType.DV360,
        advertiser_id="123",
        budget=30000,
        spent=3000,  # way behind
        start_datetime=start,
        end_datetime=end,
        status=LineItemStatus.ACTIVE
    )
    exp, ratio, score, ideal = calculate_pacing(li, now)
    assert ratio < 0.5
    assert score < 0.6
    print(f"PASS behind: exp={exp:.2f} ratio={ratio:.2f} score={score:.2f}")


def test_pacing_ahead():
    now = datetime.now(timezone.utc)
    start = now - timedelta(days=10)
    end = now + timedelta(days=20)
    li = LineItem(
        id="test-3",
        name="test ahead",
        campaign_id="CAMP-001",
        dsp=DSPType.AMAZON,
        advertiser_id="123",
        budget=30000,
        spent=15000,  # ahead
        start_datetime=start,
        end_datetime=end,
        status=LineItemStatus.ACTIVE
    )
    exp, ratio, score, ideal = calculate_pacing(li, now)
    assert ratio > 1.0
    assert score > 1.0  # bonus for overpacing
    print(f"PASS ahead: exp={exp:.2f} ratio={ratio:.2f} score={score:.2f}")


def test_project_delivery():
    now = datetime.now(timezone.utc)
    start = now - timedelta(days=10)
    end = now + timedelta(days=20)
    li = LineItem(
        id="test-4",
        name="test proj",
        campaign_id="CAMP-001",
        dsp=DSPType.DV360,
        advertiser_id="123",
        budget=30000,
        spent=10000,
        start_datetime=start,
        end_datetime=end,
        status=LineItemStatus.ACTIVE
    )
    proj = project_full_delivery(li, now)
    # 10k in 10 days = 1k/day, 20 days remaining => 20k more => 30k total
    assert abs(proj - 30000) < 500
    print(f"PASS projection: {proj:.2f}")


if __name__ == "__main__":
    test_pacing_on_track()
    test_pacing_behind()
    test_pacing_ahead()
    test_project_delivery()
    print("All pacing tests passed!")
