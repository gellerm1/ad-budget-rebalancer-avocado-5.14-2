"""
Pacing logic: performance = on pace to spend budget in full by end of campaign

Assumptions per requirements:
- Line items should pace evenly per hour from start to end
- Performance defined as being on pace
- Better performing = closer to ideal pacing, or higher spend velocity if underspending is the failure mode

We implement:
  total_hours = (end - start).total_seconds / 3600
  elapsed_hours = (now - start).total_seconds / 3600
  expected_spend_ratio = elapsed_hours / total_hours  (clamped 0..1)
  expected_spend = budget * expected_spend_ratio

  actual_spend_ratio = spent / budget

  pacing_ratio = actual / expected  (if expected>0 else 0)
    = 1.0 means perfectly on pace
    <1.0 means behind pace (underdelivering)
    >1.0 means ahead of pace (overdelivering)

  pacing_score: normalized performance metric where higher = better
    We want to reward being on pace, but also prefer spenders over non-spenders when both off pace.
    Logic:
      if pacing_ratio >=1: score = 1.0 + min(0.5, (pacing_ratio-1)*0.3)  # cap bonus for overpacing at 1.15
      else: score = pacing_ratio  # 0..1

    Alternative metric for "distance to ideal":
      ideal_score = 1 - abs(1 - pacing_ratio)  # 1 is best, 0 worst, negative if very off
      clamped to 0..1

    We expose both, but use pacing_ratio for weighting, with ideal_score as tie-breaker.

  Projected spend:
    projected = spent + (spent/elapsed)*remaining_hours if elapsed>0 else budget*0.5

Edge cases:
- Campaign not started: expected=0, pacing undefined -> score 0.5 neutral
- Campaign ended: expected=budget, pacing_ratio = spent/budget
- Zero budget: score 0
"""

from __future__ import annotations
from datetime import datetime, timezone
from typing import Tuple
import math

from .models import LineItem, Campaign


def calculate_pacing(line_item: LineItem, now: datetime | None = None) -> Tuple[float, float, float, float]:
    """
    Returns (expected_spend, pacing_ratio, pacing_score, ideal_score)
    """
    now = now or datetime.now(timezone.utc)
    # Ensure timezone aware
    if line_item.start_datetime.tzinfo is None:
        start = line_item.start_datetime.replace(tzinfo=timezone.utc)
    else:
        start = line_item.start_datetime
    if line_item.end_datetime.tzinfo is None:
        end = line_item.end_datetime.replace(tzinfo=timezone.utc)
    else:
        end = line_item.end_datetime
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    total_seconds = (end - start).total_seconds()
    total_hours = max(1.0, total_seconds / 3600.0)

    elapsed_seconds = (now - start).total_seconds()
    elapsed_hours = max(0.0, elapsed_seconds / 3600.0)

    # Clamp expected ratio 0..1
    expected_ratio = max(0.0, min(1.0, elapsed_hours / total_hours))
    expected_spend = line_item.budget * expected_ratio

    if line_item.budget <= 0:
        return 0.0, 0.0, 0.0, 0.0

    if expected_spend <= 1e-6:
        # Campaign hasn't really started, neutral score
        # If spent >0 early, that's good (ahead)
        if line_item.spent > 0:
            pacing_ratio = 1.5  # early spender bonus
        else:
            pacing_ratio = 0.5
        pacing_score = pacing_ratio
        ideal_score = 0.5
        return expected_spend, pacing_ratio, pacing_score, ideal_score

    pacing_ratio = line_item.spent / expected_spend if expected_spend > 0 else 0.0

    # Ideal score: 1 - distance from 1.0, clamped
    distance = abs(1.0 - pacing_ratio)
    ideal_score = max(0.0, 1.0 - distance)

    # Pacing score: higher is better, but cap overpacing bonus
    if pacing_ratio >= 1.0:
        # Overpacing gets slight bonus but not too much to avoid rewarding overspend
        bonus = min(0.5, (pacing_ratio - 1.0) * 0.3)
        pacing_score = 1.0 + bonus  # range 1.0..1.15
    else:
        pacing_score = pacing_ratio  # 0..1

    # Edge: if spent ==0 and expected>0, score 0
    # If spent > budget (overspend), treat as high score but log warning elsewhere
    if line_item.spent > line_item.budget:
        pacing_score = max(pacing_score, 1.2)

    return expected_spend, pacing_ratio, pacing_score, ideal_score


def calculate_campaign_pacing(campaign: Campaign, now: datetime | None = None) -> dict:
    """Aggregate pacing for campaign"""
    now = now or datetime.now(timezone.utc)
    total_expected = 0.0
    total_spent = 0.0
    total_budget = campaign.budget

    for li in campaign.line_items:
        exp, _, _, _ = calculate_pacing(li, now)
        total_expected += exp
        total_spent += li.spent

    if total_expected <= 0:
        ratio = 0.0
    else:
        ratio = total_spent / total_expected

    return {
        "total_budget": total_budget,
        "total_spent": total_spent,
        "total_expected": total_expected,
        "pacing_ratio": ratio,
        "remaining_budget": max(0, total_budget - total_spent),
        "is_on_pace": 0.9 <= ratio <= 1.1
    }


def project_full_delivery(line_item: LineItem, now: datetime | None = None) -> float:
    """Project final spend if current velocity continues"""
    now = now or datetime.now(timezone.utc)
    if line_item.start_datetime.tzinfo is None:
        start = line_item.start_datetime.replace(tzinfo=timezone.utc)
    else:
        start = line_item.start_datetime
    if line_item.end_datetime.tzinfo is None:
        end = line_item.end_datetime.replace(tzinfo=timezone.utc)
    else:
        end = line_item.end_datetime
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    elapsed_hours = max(1.0, (now - start).total_seconds() / 3600.0)
    total_hours = max(elapsed_hours, (end - start).total_seconds() / 3600.0)
    remaining_hours = max(0.0, total_hours - elapsed_hours)

    hourly_rate = line_item.spent / elapsed_hours if elapsed_hours > 0 else 0
    projected = line_item.spent + hourly_rate * remaining_hours
    return projected
