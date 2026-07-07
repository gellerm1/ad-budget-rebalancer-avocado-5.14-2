# Cross-DSP Budget Rebalancer

Programmatic advertising budget rebalancer for **Google DV360 (DBM)** and **Amazon DSP**.

## Goal
Rebalance ad campaign budgets across 2 DSPs by reallocating from worse-performing to better-performing line items, where performance = on pace to spend budget in full by end of campaign flight.

## Model
- **Campaign** has 1+ **Line Items**
- Campaign has total budget, distributed to line items
- `sum(line_item.budget) <= campaign.budget`
- Line items can live on different DSPs but belong to same logical campaign (cross-DSP grouping via `campaign_id`)
- System does NOT create campaigns or line items, only reallocates budgets
- Handles external mutations: fresh fetch every run detects newly added line items

## Requirements Implemented
- [x] Normalizes data model across DV360 and Amazon DSP
- [x] Runs daily at 6pm including weekends/holidays (APScheduler CronTrigger)
- [x] On-demand via API (`POST /rebalance`) or function call (`run_rebalance_job()`)
- [x] Performance = pacing: even hourly spend from start to end
- [x] Reallocates from worse to better performing across DSPs and within campaign
- [x] Handles external line item adds (fresh fetch, simulated detection)
- [x] Equal performance => even split
- [x] Outputs 2 tables: before/after log and errors/warnings

## Project Structure
```
budget_rebalancer/
├── config.json.example      # Example credentials & settings
├── config.json              # Your local config (gitignored)
├── requirements.txt
├── src/
│   ├── models.py            # Normalized Campaign, LineItem, logs
│   ├── pacing.py            # Pacing calculation: expected, ratio, score
│   ├── dsp/
│   │   ├── base.py          # Abstract adapter
│   │   ├── dv360.py         # DV360 implementation (mock + real skeleton)
│   │   └── amazon.py        # Amazon DSP implementation
│   ├── rebalancer.py        # Core algorithm
│   ├── reporting.py         # 2-table output (rich)
│   ├── scheduler.py         # APScheduler + FastAPI + function API
│   ├── api.py               # FastAPI re-export
│   └── main.py              # CLI entrypoint
└── tests/
    ├── test_pacing.py
    └── test_rebalancer.py
```

## Installation
```bash
pip install -r requirements.txt
cp config.json.example config.json
# Edit config.json with your advertiser_id, oauth paths, etc.
```

## Usage

### CLI
```bash
# Dry run (no DSP updates)
python -m src.main --dry-run --verbose

# Rebalance single campaign
python -m src.main --campaign-id CAMP-001 --export

# Run scheduler daemon (6pm daily, weekends/holidays included)
python -m src.main --schedule

# Start API server
python -m src.main --api
# Then: curl -X POST http://localhost:8000/rebalance
```

### Function Call (on-demand per requirements)
```python
import asyncio
from src.scheduler import run_rebalance_job

# Full rebalance
result = asyncio.run(run_rebalance_job(dry_run=False, export=True))

# Single campaign
result = asyncio.run(run_rebalance_job(campaign_id="CAMP-001"))
print(f"Reallocated ${result.total_budget_reallocated}")
```

### API
```bash
uvicorn src.scheduler:app --reload --port 8000

# ✅ Correct usage (always include Content-Type header)
curl -X POST http://localhost:8000/rebalance \
  -H "Content-Type: application/json" \
  -d '{"dry_run": false}'

# With query params (zsh: quote URL to avoid ? globbing)
curl -X POST "http://localhost:8000/rebalance?dry_run=true"

# Simple POST without body (now supported, no 422)
curl -X POST http://localhost:8000/rebalance

# GET variant (also works)
curl "http://localhost:8000/rebalance?dry_run=true"

# Single campaign
curl -X POST "http://localhost:8000/rebalance/CAMP-001?dry_run=true"

# List campaigns
curl http://localhost:8000/campaigns
```

**Troubleshooting 422 Unprocessable Entity:**
If you see `422` with `model_attributes_type` error, you forgot `-H "Content-Type: application/json"` when using `-d`.
The API now auto-fallbacks to query params, but best practice is to always include the header:
```bash
# ❌ Wrong (causes 422 on strict FastAPI)
curl -X POST http://localhost:8000/rebalance -d '{"dry_run":false}'

# ✅ Correct
curl -X POST -H "Content-Type: application/json" -d '{"dry_run":false}' http://localhost:8000/rebalance
```


## Pacing Logic

```
total_hours = (end - start) / 3600
elapsed_hours = (now - start) / 3600
expected_spend_ratio = elapsed / total  (clamped 0..1)
expected_spend = budget * expected_spend_ratio
actual_spend_ratio = spent / budget
pacing_ratio = spent / expected_spend
  1.0 = perfectly on pace
  <1.0 = behind (under-delivering) => worse performer
  >1.0 = ahead (over-delivering) => better performer (with capped bonus)

pacing_score:
  if ratio >=1: 1.0 + min(0.5, (ratio-1)*0.3)  # 1.0..1.15
  else: ratio  # 0..1

ideal_score = 1 - abs(1 - ratio)  # distance to ideal, for reporting
```

## Rebalancing Algorithm

1. **Fresh fetch** all campaigns + line items from both DSPs (handles external adds)
2. **Group** by logical `campaign_id` (cross-DSP if enabled)
3. For each campaign:
   - Compute pacing for each active LI
   - If `max(score)-min(score) <= epsilon` => **even split** per requirement
   - Else weight = `score / sum(scores)`, target = `campaign_budget * weight`
   - Apply **smoothing**: `new = old*(1-alpha) + target*alpha` (alpha=0.7 default)
   - Apply **max shift** constraint: limit change to 50% per run to avoid volatility
   - Apply **min budget**: max(absolute $50, 5% of campaign) to keep LI alive
   - **Normalize** to ensure sum <= campaign budget
   - Execute via DSP adapter `update_line_item_budget`
4. Log before/after and collect errors

## Outputs

### Table 1: Budget Reallocation Log
Columns: Campaign, DSP, Line Item, Before $, After $, Delta $, Spent $, Exp $, Pace Ratio, Score, Action

Highlights budget changes, cross-DSP moves, pacing diagnostics.

### Table 2: Errors & Warnings
Columns: Time, DSP, Campaign, Line Item, Level, Code, Message, Action Taken

Captures DSP API failures, throttling, min budget violations, external LI detection, budget mismatches.

## Credentials

`config.json` structure:
```json
{
  "dv360": {
    "advertiser_id": "...",
    "partner_id": "...",
    "user_id": "...",
    "credentials_path": "./secrets/dv360_oauth.json",
    "mock_mode": true
  },
  "amazon_dsp": {
    "advertiser_id": "...",
    "profile_id": "...",
    "credentials_path": "./secrets/amazon_oauth.json",
    "mock_mode": true
  }
}
```
Set `mock_mode: false` and provide real OAuth files to hit live APIs. Real implementations are stubbed with comments showing required Google and Amazon SDK calls.

## Testing
```bash
pytest tests/ -v
python tests/test_pacing.py
python tests/test_rebalancer.py
```

## Scheduler Details
- Uses APScheduler `CronTrigger(hour=18, minute=0, timezone="America/New_York")`
- No `day_of_week` filter => runs **every day** including weekends/holidays per requirement
- Job calls `run_rebalance_job(export=True)` and logs results
- To run holidays-only exclusion, you'd add a holiday calendar check, but requirement says include holidays

## Future Enhancements
- Real DV360: `google-api-python-client`, service account auth, `displayvideo` v3
- Real Amazon: `advertising-api` OAuth2 refresh, `dsp/orders` and `dsp/lineItems`
- Persistence: store rebalance history in DB for audit
- Slack/email alerts on high error rate
- More sophisticated pacing: dayparting, weekday vs weekend curves
