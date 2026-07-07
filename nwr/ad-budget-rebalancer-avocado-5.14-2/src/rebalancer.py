"""
Core rebalancer logic

Requirements re-stated:
- Normalize across 2 DSPs
- At 6pm daily or on-demand, reallocate budget from worse to better performing
- Performance = on pace to spend budget in full by end of campaign
- Assume even hourly pacing
- Do not create new campaigns or line items, only reallocate
- Expect external line item adds at any time -> always fresh fetch
- If performance same between 2 line items and no other better, split evenly

Algorithm:
1. Group line items by logical campaign_id (cross-DSP enabled if config allows)
2. For each campaign group:
   a. Compute pacing for each line item
   b. Determine if all pacing_scores equal within epsilon -> even split
   c. Else, compute target weights proportional to pacing_score
   d. Apply smoothing and constraints (min budget, max shift)
   e. Normalize to ensure sum(line_items) <= campaign_budget
   f. Execute updates via DSP adapters
3. Log before/after and errors
"""

from __future__ import annotations
import asyncio
import math
from datetime import datetime, timezone
from typing import List, Dict, Tuple, Optional
from collections import defaultdict

from .models import Campaign, LineItem, DSPType, RebalanceResult, RebalanceLogEntry, ErrorLogEntry, ErrorLevel
from .pacing import calculate_pacing, calculate_campaign_pacing
from .dsp.base import DSPAdapter


class BudgetRebalancer:
    def __init__(
        self,
        adapters: Dict[DSPType, DSPAdapter],
        config: Dict,
        dry_run: bool = False,
    ):
        self.adapters = adapters
        self.config = config
        self.dry_run = dry_run or config.get("rebalancer", {}).get("dry_run", False)
        self.min_budget = config.get("rebalancer", {}).get("min_line_item_budget", 50.0)
        self.min_pct = config.get("rebalancer", {}).get("min_budget_pct", 0.05)
        self.max_shift_pct = config.get("rebalancer", {}).get("max_budget_shift_pct", 0.5)
        self.smoothing_alpha = config.get("rebalancer", {}).get("smoothing_alpha", 0.7)
        self.epsilon = config.get("rebalancer", {}).get("epsilon_equal_performance", 0.02)
        self.enable_cross_dsp = config.get("rebalancer", {}).get("enable_cross_dsp_rebalance", True)

    async def rebalance_all(self, campaign_filter: Optional[str] = None) -> RebalanceResult:
        result = RebalanceResult(dry_run=self.dry_run)
        now = datetime.now(timezone.utc)

        # Step 1: Fetch all campaigns and line items fresh from both DSPs
        all_campaigns_map: Dict[str, List[Campaign]] = defaultdict(list)
        all_line_items: Dict[str, List[LineItem]] = defaultdict(list)
        adapter_errors: List[ErrorLogEntry] = []

        for dsp_type, adapter in self.adapters.items():
            try:
                campaigns = await adapter.list_campaigns()
                for camp in campaigns:
                    if campaign_filter and camp.id != campaign_filter:
                        continue
                    # Fresh fetch line items
                    try:
                        line_items = await adapter.list_line_items(camp.id)
                        camp.line_items = line_items
                        camp.spent = sum(li.spent for li in line_items)
                    except Exception as e:
                        adapter_errors.append(ErrorLogEntry(
                            dsp=dsp_type,
                            campaign_id=camp.id,
                            level=ErrorLevel.ERROR,
                            code="FETCH_LINE_ITEMS_FAILED",
                            message=str(e),
                            action_taken="Skipped campaign"
                        ))
                        continue

                    all_campaigns_map[camp.id].append(camp)
                    all_line_items[camp.id].extend(line_items)

                # Collect adapter internal errors
                adapter_errors.extend(adapter.get_errors())
                adapter.clear_errors()

            except Exception as e:
                adapter_errors.append(ErrorLogEntry(
                    dsp=dsp_type,
                    campaign_id="*",
                    level=ErrorLevel.ERROR,
                    code="FETCH_CAMPAIGNS_FAILED",
                    message=str(e),
                    action_taken="DSP skipped"
                ))

        result.errors.extend(adapter_errors)

        # Step 2: Process each logical campaign group
        for logical_campaign_id, campaigns in all_campaigns_map.items():
            if not campaigns:
                continue

            # Determine canonical campaign budget and metadata
            # If cross-DSP, campaigns with same logical ID should share budget.
            # We take max budget as canonical to avoid under-allocation, or first if same.
            canonical = campaigns[0]
            # If multiple DSPs report different budgets for same logical campaign, warn and use max
            budgets = [c.budget for c in campaigns]
            if len(set(budgets)) > 1:
                result.add_error(ErrorLogEntry(
                    dsp="MULTI",
                    campaign_id=logical_campaign_id,
                    level=ErrorLevel.WARNING,
                    code="CROSS_DSP_BUDGET_MISMATCH",
                    message=f"Campaign {logical_campaign_id} has differing budgets across DSPs: {budgets}",
                    action_taken=f"Using max budget {max(budgets)} as canonical"
                ))
            canonical_budget = max(budgets)

            line_items = all_line_items[logical_campaign_id]
            if not line_items:
                result.add_error(ErrorLogEntry(
                    dsp=canonical.dsp,
                    campaign_id=logical_campaign_id,
                    level=ErrorLevel.WARNING,
                    code="NO_LINE_ITEMS",
                    message=f"No line items found for campaign {logical_campaign_id}",
                    action_taken="Skipped"
                ))
                continue

            # Filter only ACTIVE? Requirement says reallocate across line items of given campaign,
            # but if paused, should we include? Safer to include only ACTIVE, log others.
            active_lis = [li for li in line_items if li.status.value == "ACTIVE"]
            if len(active_lis) < 2:
                # Nothing to rebalance if only 1 active LI, but still log
                result.add_error(ErrorLogEntry(
                    dsp=canonical.dsp,
                    campaign_id=logical_campaign_id,
                    level=ErrorLevel.INFO,
                    code="SINGLE_LINE_ITEM",
                    message=f"Campaign {logical_campaign_id} has {len(active_lis)} active line items, no rebalance needed",
                    action_taken="Skipped rebalance, logged state"
                ))
                # Still create log entries for reporting
                for li in line_items:
                    exp, ratio, score, ideal = calculate_pacing(li, now)
                    result.add_log(RebalanceLogEntry(
                        campaign_id=logical_campaign_id,
                        campaign_name=canonical.name,
                        dsp=li.dsp,
                        line_item_id=li.id,
                        line_item_name=li.name,
                        before_budget=li.budget,
                        after_budget=li.budget,
                        delta=0.0,
                        spent=li.spent,
                        expected_spend=exp,
                        pacing_score=score,
                        pacing_ratio=ratio,
                        status=li.status.value,
                        action="NO_CHANGE_SINGLE_LI"
                    ))
                continue

            # Step 2a: Calculate pacing for each
            pacing_data = []
            for li in active_lis:
                exp, ratio, score, ideal = calculate_pacing(li, now)
                li.expected_spend = exp
                li.pacing_ratio = ratio
                li.pacing_score = score
                pacing_data.append((li, exp, ratio, score, ideal))

            # Step 2b: Check if all performance equal within epsilon
            scores = [pd[3] for pd in pacing_data]
            min_score = min(scores)
            max_score = max(scores)
            all_equal = (max_score - min_score) <= self.epsilon

            target_budgets: Dict[str, float] = {}

            if all_equal:
                # Requirement: If performance same between 2 line items and no other better, split evenly
                # Extend to N line items: split evenly
                even_budget = canonical_budget / len(active_lis)
                # Respect min budget constraints
                for li, _, _, _, _ in pacing_data:
                    target_budgets[li.id] = even_budget

                result.add_error(ErrorLogEntry(
                    dsp=canonical.dsp,
                    campaign_id=logical_campaign_id,
                    level=ErrorLevel.INFO,
                    code="EQUAL_PERFORMANCE_EVEN_SPLIT",
                    message=f"All {len(active_lis)} line items have equal pacing scores ({min_score:.3f}~{max_score:.3f}) within epsilon {self.epsilon}",
                    action_taken=f"Splitting budget evenly: ${even_budget:.2f} each"
                ))
            else:
                # Weighted allocation proportional to pacing_score
                # Higher score = better performer = more budget
                total_score = sum(scores)
                if total_score <= 0:
                    # Fallback to even split
                    even_budget = canonical_budget / len(active_lis)
                    for li, _, _, _, _ in pacing_data:
                        target_budgets[li.id] = even_budget
                else:
                    # Compute raw target
                    for li, exp, ratio, score, ideal in pacing_data:
                        weight = score / total_score
                        target = canonical_budget * weight
                        target_budgets[li.id] = target

            # Step 2c: Apply constraints and smoothing
            final_budgets = self._apply_constraints(
                pacing_data, target_budgets, canonical_budget, result, logical_campaign_id, canonical.dsp
            )

            # Step 2d: Ensure sum <= campaign_budget (normalize if needed)
            total_final = sum(final_budgets.values())
            if total_final > canonical_budget + 1e-6:
                # Scale down proportionally
                scale = canonical_budget / total_final
                for li_id in final_budgets:
                    final_budgets[li_id] = final_budgets[li_id] * scale
                result.add_error(ErrorLogEntry(
                    dsp=canonical.dsp,
                    campaign_id=logical_campaign_id,
                    level=ErrorLevel.WARNING,
                    code="BUDGET_OVERALLOCATION_CORRECTED",
                    message=f"Sum of final budgets {total_final:.2f} exceeded campaign budget {canonical_budget:.2f}",
                    action_taken=f"Scaled down by factor {scale:.4f}"
                ))

            # Step 2e: Execute updates and log
            total_reallocated = 0.0
            for li, exp, ratio, score, ideal in pacing_data:
                before = li.budget
                after = round(final_budgets[li.id], 2)
                delta = after - before
                total_reallocated += abs(delta)

                action = "INCREASE" if delta > 0 else "DECREASE" if delta < 0 else "NO_CHANGE"
                if abs(delta) < 1.0:
                    action = "NO_CHANGE_MIN_DELTA"

                log_entry = RebalanceLogEntry(
                    campaign_id=logical_campaign_id,
                    campaign_name=canonical.name,
                    dsp=li.dsp,
                    line_item_id=li.id,
                    line_item_name=li.name,
                    before_budget=before,
                    after_budget=after,
                    delta=delta,
                    spent=li.spent,
                    expected_spend=exp,
                    pacing_score=score,
                    pacing_ratio=ratio,
                    status=li.status.value,
                    action=action
                )
                result.add_log(log_entry)

                # Only update if meaningful change and not dry_run
                if not self.dry_run and abs(delta) >= 1.0:
                    adapter = self.adapters.get(li.dsp)
                    if not adapter:
                        result.add_error(ErrorLogEntry(
                            dsp=li.dsp,
                            campaign_id=logical_campaign_id,
                            line_item_id=li.id,
                            level=ErrorLevel.ERROR,
                            code="ADAPTER_NOT_FOUND",
                            message=f"No adapter for DSP {li.dsp}",
                            action_taken="Skipped update"
                        ))
                        continue
                    try:
                        success = await adapter.update_line_item_budget(li.id, after)
                        if not success:
                            # Errors already logged by adapter, collect them
                            result.errors.extend(adapter.get_errors())
                            adapter.clear_errors()
                            result.add_error(ErrorLogEntry(
                                dsp=li.dsp,
                                campaign_id=logical_campaign_id,
                                line_item_id=li.id,
                                level=ErrorLevel.WARNING,
                                code="BUDGET_UPDATE_FAILED",
                                message=f"Failed to update {li.id} from {before} to {after}",
                                action_taken="Will retry next run"
                            ))
                    except Exception as e:
                        result.add_error(ErrorLogEntry(
                            dsp=li.dsp,
                            campaign_id=logical_campaign_id,
                            line_item_id=li.id,
                            level=ErrorLevel.ERROR,
                            code="UPDATE_EXCEPTION",
                            message=str(e),
                            action_taken="Exception during update, skipped"
                        ))
                else:
                    if self.dry_run and abs(delta) >= 1.0:
                        result.add_error(ErrorLogEntry(
                            dsp=li.dsp,
                            campaign_id=logical_campaign_id,
                            line_item_id=li.id,
                            level=ErrorLevel.INFO,
                            code="DRY_RUN",
                            message=f"Would update {li.id} from {before} to {after} (delta {delta:+.2f})",
                            action_taken="No action due to dry_run"
                        ))

            # Also log inactive line items as NO_CHANGE
            inactive = [li for li in line_items if li not in active_lis]
            for li in inactive:
                exp, ratio, score, ideal = calculate_pacing(li, now)
                result.add_log(RebalanceLogEntry(
                    campaign_id=logical_campaign_id,
                    campaign_name=canonical.name,
                    dsp=li.dsp,
                    line_item_id=li.id,
                    line_item_name=li.name,
                    before_budget=li.budget,
                    after_budget=li.budget,
                    delta=0.0,
                    spent=li.spent,
                    expected_spend=exp,
                    pacing_score=score,
                    pacing_ratio=ratio,
                    status=li.status.value,
                    action="NO_CHANGE_INACTIVE"
                ))

            result.campaigns_processed += 1
            result.line_items_processed += len(line_items)
            result.total_budget_reallocated += total_reallocated / 2  # divide by 2 because moving from A to B counts twice in abs

        return result

    def _apply_constraints(
        self,
        pacing_data: List[Tuple[LineItem, float, float, float, float]],
        target_budgets: Dict[str, float],
        campaign_budget: float,
        result: RebalanceResult,
        campaign_id: str,
        dsp: DSPType
    ) -> Dict[str, float]:
        """Apply min budget, max shift, smoothing"""
        final = {}
        for li, exp, ratio, score, ideal in pacing_data:
            old = li.budget
            target = target_budgets[li.id]

            # Smoothing: avoid violent swings
            # new = old*(1-alpha) + target*alpha
            smoothed = old * (1 - self.smoothing_alpha) + target * self.smoothing_alpha

            # Max shift constraint: don't allow more than max_shift_pct change per run
            max_shift = old * self.max_shift_pct
            min_allowed = old - max_shift
            max_allowed = old + max_shift
            constrained = max(min_allowed, min(max_allowed, smoothed))

            # Min budget constraints
            min_by_pct = campaign_budget * self.min_pct
            min_absolute = self.min_budget
            min_required = max(min_by_pct, min_absolute)
            # Don't enforce min if campaign_budget is very small
            if campaign_budget < min_required * len(pacing_data):
                min_required = campaign_budget / len(pacing_data) * 0.1

            if constrained < min_required:
                result.add_error(ErrorLogEntry(
                    dsp=dsp,
                    campaign_id=campaign_id,
                    line_item_id=li.id,
                    level=ErrorLevel.WARNING,
                    code="MIN_BUDGET_ENFORCED",
                    message=f"Target {constrained:.2f} below min {min_required:.2f} for {li.id}",
                    action_taken=f"Clamped to {min_required:.2f}"
                ))
                constrained = min_required

            # Also ensure we don't exceed campaign budget per LI
            constrained = min(constrained, campaign_budget)

            final[li.id] = constrained

        # After individual constraints, we may have over/under allocation
        # Normalize to campaign_budget while respecting mins
        total = sum(final.values())
        if total == 0:
            return final

        # If under-allocated, distribute remainder to best performers
        if total < campaign_budget - 1e-6:
            remainder = campaign_budget - total
            # Sort by score descending, give remainder to best
            sorted_by_score = sorted(pacing_data, key=lambda x: x[3], reverse=True)
            # Give 60% to top, 30% to second, 10% to rest etc or simple proportional
            # Simple: give all to top performer if remainder small, else proportional to score
            best_li = sorted_by_score[0][0]
            final[best_li.id] += remainder
            result.add_error(ErrorLogEntry(
                dsp=dsp,
                campaign_id=campaign_id,
                level=ErrorLevel.INFO,
                code="REMAINDER_DISTRIBUTED",
                message=f"Under-allocation {remainder:.2f} distributed to best performer {best_li.id}",
                action_taken=f"Added remainder to {best_li.id}"
            ))

        return final

    async def rebalance_single_campaign(self, campaign_id: str) -> RebalanceResult:
        return await self.rebalance_all(campaign_filter=campaign_id)
