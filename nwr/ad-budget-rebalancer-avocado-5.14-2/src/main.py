#!/usr/bin/env python3
"""
Main entrypoint for Budget Rebalancer

Usage:
  python -m src.main --help
  python -m src.main --dry-run
  python -m src.main --campaign-id CAMP-001
  python -m src.main --schedule          # run scheduler daemon (6pm daily)
  python -m src.main --api               # run FastAPI server
  python -m src.main --export            # export CSV/JSON

Function call usage (on-demand per requirements):
  from src.scheduler import run_rebalance_job
  result = await run_rebalance_job(campaign_id="CAMP-001", dry_run=False)
"""

import argparse
import asyncio
import sys
from pathlib import Path

# Ensure src is in path
sys.path.insert(0, str(Path(__file__).parent.parent))

from src.scheduler import run_rebalance_job, start_scheduler, load_config
from src.reporting import console


async def main_async(args):
    if args.schedule:
        scheduler = start_scheduler()
        if not scheduler:
            console.print("[red]Failed to start scheduler[/]")
            return
        console.print("[green]Scheduler running. Press Ctrl+C to exit.[/]")
        try:
            # Keep alive
            while True:
                await asyncio.sleep(3600)
        except (KeyboardInterrupt, SystemExit):
            scheduler.shutdown()
            console.print("[yellow]Scheduler stopped[/]")
        return

    if args.api:
        import uvicorn
        console.print("[cyan]Starting FastAPI server on http://0.0.0.0:8000[/]")
        console.print("Endpoints:")
        console.print("  POST /rebalance - trigger full rebalance")
        console.print("  POST /rebalance/{campaign_id} - rebalance single campaign")
        console.print("  GET  /campaigns - list campaigns")
        console.print("  GET  /health")
        uvicorn.run("src.scheduler:app", host="0.0.0.0", port=8000, reload=True)
        return

    # Normal rebalance run
    result = await run_rebalance_job(
        campaign_id=args.campaign_id,
        dry_run=args.dry_run,
        export=args.export
    )

    if args.verbose:
        console.print(f"\n[dim]Config: {load_config()}[/]")

    # Exit code based on errors
    error_count = sum(1 for e in result.errors if e.level.value == "ERROR")
    sys.exit(1 if error_count > 0 and not args.dry_run and not args.ignore_errors else 0)


def main():
    parser = argparse.ArgumentParser(
        description="Cross-DSP Budget Rebalancer for DV360 and Amazon DSP",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  %(prog)s --dry-run                    # Simulate without updating DSPs
  %(prog)s --campaign-id CAMP-001       # Rebalance single campaign
  %(prog)s --export                     # Export CSV/JSON reports
  %(prog)s --schedule                   # Run as daemon, daily 6pm
  %(prog)s --api                        # Start REST API server
  %(prog)s --verbose --dry-run          # Verbose dry run

On-demand function call:
  from src.scheduler import run_rebalance_job
  await run_rebalance_job()

API on-demand (always include Content-Type header):
  curl -X POST http://localhost:8000/rebalance -H "Content-Type: application/json" -d '{"dry_run": false}'
  curl -X POST "http://localhost:8000/rebalance?dry_run=true"  # quote URL for zsh
  curl -X POST http://localhost:8000/rebalance                  # no body, now works (fixed 422)
  curl "http://localhost:8000/rebalance?dry_run=true"           # GET variant

Troubleshooting 422:
  If you get 422 Unprocessable Entity, you forgot -H "Content-Type: application/json"
  The API now auto-fallbacks, but best practice is to include the header.
        """
    )
    parser.add_argument("--campaign-id", type=str, help="Rebalance only specific campaign ID")
    parser.add_argument("--dry-run", action="store_true", help="Simulate without updating DSP budgets")
    parser.add_argument("--export", action="store_true", help="Export results to CSV and JSON")
    parser.add_argument("--schedule", action="store_true", help="Run scheduler daemon (daily 6pm including weekends/holidays)")
    parser.add_argument("--api", action="store_true", help="Start FastAPI server for on-demand rebalance")
    parser.add_argument("--verbose", action="store_true", help="Verbose output")
    parser.add_argument("--ignore-errors", action="store_true", help="Exit 0 even if errors occurred")
    parser.add_argument("--config", type=str, default="config.json", help="Path to config.json")

    args = parser.parse_args()

    try:
        asyncio.run(main_async(args))
    except KeyboardInterrupt:
        console.print("\n[yellow]Interrupted[/]")
        sys.exit(0)


if __name__ == "__main__":
    main()
