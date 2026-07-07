"""
Scheduler and API layer

- Scheduler: runs daily at 6pm including weekends/holidays per requirements
- API: on-demand rebalance via FastAPI

Requirements:
- End of business day ~6pm including weekends and holidays OR on demand via API/function call
"""

from __future__ import annotations
import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Optional

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from .models import DSPType, RebalanceResult
from .dsp.dv360 import DV360Adapter
from .dsp.amazon import AmazonDSPAdapter
from .rebalancer import BudgetRebalancer
from .reporting import print_rebalance_report, export_csv, export_json


def load_config(config_path: str = "config.json") -> Dict:
    path = Path(config_path)
    if not path.exists():
        # fallback to example
        path = Path("config.json.example")
    if not path.exists():
        # default mock config
        return {
            "dv360": {"advertiser_id": "123456789", "mock_mode": True},
            "amazon_dsp": {"advertiser_id": "AMZ-ADV-001", "mock_mode": True},
            "rebalancer": {
                "dry_run": False,
                "enable_cross_dsp_rebalance": True,
                "min_line_item_budget": 50.0,
                "min_budget_pct": 0.05,
                "max_budget_shift_pct": 0.5,
                "smoothing_alpha": 0.7,
                "epsilon_equal_performance": 0.02
            },
            "scheduling": {
                "daily_run_time": "18:00",
                "timezone": "America/New_York",
                "run_on_weekends": True,
                "run_on_holidays": True
            }
        }
    with open(path) as f:
        return json.load(f)


async def create_rebalancer(config: Dict | None = None, dry_run: bool = False) -> BudgetRebalancer:
    config = config or load_config()
    dv360_cfg = config.get("dv360", {})
    amz_cfg = config.get("amazon_dsp", {})

    # Ensure mock_mode True if no real credentials (for demo)
    dv360_cfg.setdefault("mock_mode", True)
    amz_cfg.setdefault("mock_mode", True)

    dv360_adapter = DV360Adapter(dv360_cfg)
    amz_adapter = AmazonDSPAdapter(amz_cfg)

    await dv360_adapter.authenticate()
    await amz_adapter.authenticate()

    adapters = {
        DSPType.DV360: dv360_adapter,
        DSPType.AMAZON: amz_adapter
    }

    rebalancer = BudgetRebalancer(adapters=adapters, config=config, dry_run=dry_run)
    return rebalancer


async def run_rebalance_job(campaign_id: Optional[str] = None, dry_run: bool = False, export: bool = False) -> RebalanceResult:
    """Function callable on-demand per requirements"""
    config = load_config()
    rebalancer = await create_rebalancer(config, dry_run=dry_run)
    if campaign_id:
        result = await rebalancer.rebalance_single_campaign(campaign_id)
    else:
        result = await rebalancer.rebalance_all()

    print_rebalance_report(result)

    if export:
        export_csv(result)
        export_json(result)

    return result


def start_scheduler():
    """Start APScheduler to run daily at 6pm including weekends/holidays"""
    config = load_config()
    sched_cfg = config.get("scheduling", {})
    if not sched_cfg.get("enabled", True):
        print("Scheduler disabled in config")
        return None

    time_str = sched_cfg.get("daily_run_time", "18:00")
    hour, minute = map(int, time_str.split(":"))
    tz = sched_cfg.get("timezone", "America/New_York")

    scheduler = AsyncIOScheduler(timezone=tz)

    # CronTrigger with no day_of_week filter => runs every day including weekends/holidays
    # Requirement: including weekends and holidays, so we do NOT skip
    trigger = CronTrigger(hour=hour, minute=minute, timezone=tz)

    scheduler.add_job(
        run_rebalance_job,
        trigger=trigger,
        id="daily_rebalance",
        name="Daily 6PM Budget Rebalance",
        replace_existing=True,
        kwargs={"dry_run": False, "export": True}
    )

    scheduler.start()
    print(f"Scheduler started: daily rebalance at {time_str} {tz} (including weekends/holidays)")
    return scheduler


# --- FastAPI App for on-demand ---

try:
    from fastapi import FastAPI, BackgroundTasks, HTTPException, Query, Body, Request
    from fastapi.responses import JSONResponse
    from pydantic import BaseModel

    app = FastAPI(
        title="Cross-DSP Budget Rebalancer",
        description="Rebalances ad campaign budgets across DV360 and Amazon DSP based on pacing",
        version="1.0.0"
    )

    class RebalanceRequest(BaseModel):
        campaign_id: Optional[str] = None
        dry_run: bool = False
        export: bool = False

    @app.get("/health")
    async def health():
        return {"status": "ok", "timestamp": datetime.now(timezone.utc).isoformat()}

    @app.get("/campaigns")
    async def list_campaigns():
        config = load_config()
        rebalancer = await create_rebalancer(config, dry_run=True)
        result = await rebalancer.rebalance_all()
        # Return campaign summary from logs
        campaigns = {}
        for log in result.logs:
            if log.campaign_id not in campaigns:
                campaigns[log.campaign_id] = {
                    "campaign_id": log.campaign_id,
                    "campaign_name": log.campaign_name,
                    "line_items": []
                }
            campaigns[log.campaign_id]["line_items"].append({
                "line_item_id": log.line_item_id,
                "dsp": log.dsp,
                "budget": log.before_budget,
                "spent": log.spent,
                "pacing_score": log.pacing_score
            })
        return campaigns

    # GET variant for simple curl without body (fixes 422 when no Content-Type)
    @app.get("/rebalance", response_model=dict)
    async def trigger_rebalance_get(
        campaign_id: Optional[str] = Query(None),
        dry_run: bool = Query(False),
        export: bool = Query(False),
    ):
        try:
            result = await run_rebalance_job(
                campaign_id=campaign_id,
                dry_run=dry_run,
                export=export
            )
            return {
                "run_id": result.run_id,
                "timestamp": result.timestamp.isoformat(),
                "campaigns_processed": result.campaigns_processed,
                "line_items_processed": result.line_items_processed,
                "total_reallocated": result.total_budget_reallocated,
                "dry_run": result.dry_run,
                "logs": [l.model_dump() for l in result.logs],
                "errors": [e.model_dump() for e in result.errors]
            }
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))

    @app.post("/rebalance", response_model=dict)
    async def trigger_rebalance(
        request: Request,
        background_tasks: BackgroundTasks,
        campaign_id: Optional[str] = Query(None),
        dry_run: bool = Query(False),
        export: bool = Query(False),
    ):
        """
        On-demand rebalance. Accepts JSON body OR query params.
        Fixes 422 when curl is called without Content-Type header.

        Correct curl usages:
          curl -X POST http://localhost:8000/rebalance
          curl -X POST "http://localhost:8000/rebalance?dry_run=true"
          curl -X POST -H "Content-Type: application/json" -d '{"dry_run":false}' http://localhost:8000/rebalance
          curl -X POST -H "Content-Type: application/json" -d '{"dry_run":true,"campaign_id":"CAMP-001"}' http://localhost:8000/rebalance
        """
        # Try to parse JSON body, but fallback gracefully if Content-Type missing or body invalid
        # This prevents 422 Unprocessable Entity when user does: curl -d '{"dry_run":false}' without -H
        req_data = {}
        try:
            # Only attempt JSON parse if content-length > 0
            if request.headers.get("content-length") and int(request.headers.get("content-length", 0)) > 0:
                try:
                    req_data = await request.json()
                except Exception:
                    # Body is not valid JSON (e.g., sent as form-urlencoded due to missing header)
                    # Try to read raw body and parse manually
                    raw = await request.body()
                    if raw:
                        import json as _json
                        try:
                            # raw may be b'{"dry_run":false}' even with wrong content-type
                            req_data = _json.loads(raw.decode())
                        except Exception:
                            # Fallback to query params
                            req_data = {}
        except Exception:
            req_data = {}

        # Build request object from parsed body, with query param fallback
        try:
            if req_data:
                req = RebalanceRequest(**req_data)
                # Allow query params to override if body didn't specify
                if req.campaign_id is None and campaign_id:
                    req.campaign_id = campaign_id
                if dry_run and not req.dry_run:
                    req.dry_run = dry_run
                if export and not req.export:
                    req.export = export
            else:
                req = RebalanceRequest(
                    campaign_id=campaign_id,
                    dry_run=dry_run,
                    export=export
                )
        except Exception as e:
            # If body validation fails, fallback to query params
            req = RebalanceRequest(
                campaign_id=campaign_id,
                dry_run=dry_run,
                export=export
            )

        try:
            result = await run_rebalance_job(
                campaign_id=req.campaign_id,
                dry_run=req.dry_run,
                export=req.export
            )
            return {
                "run_id": result.run_id,
                "timestamp": result.timestamp.isoformat(),
                "campaigns_processed": result.campaigns_processed,
                "line_items_processed": result.line_items_processed,
                "total_reallocated": result.total_budget_reallocated,
                "dry_run": result.dry_run,
                "logs": [l.model_dump() for l in result.logs],
                "errors": [e.model_dump() for e in result.errors]
            }
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))

    @app.post("/rebalance/{campaign_id}")
    async def rebalance_single(campaign_id: str, dry_run: bool = Query(False), export: bool = Query(False)):
        try:
            result = await run_rebalance_job(campaign_id=campaign_id, dry_run=dry_run, export=export)
            return {
                "run_id": result.run_id,
                "campaign_id": campaign_id,
                "total_reallocated": result.total_budget_reallocated,
                "dry_run": result.dry_run,
                "logs": [l.model_dump() for l in result.logs],
                "errors": [e.model_dump() for e in result.errors]
            }
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))

    # To run: uvicorn src.api:app --reload --port 8000
    # Or: from src.scheduler import app; uvicorn.run(app)

except ImportError:
    # FastAPI not installed, create dummy
    app = None
