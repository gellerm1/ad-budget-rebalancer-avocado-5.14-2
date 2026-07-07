"""
Reporting module - outputs 2 tables per requirement:

Table 1: Before/After state log highlighting budget changes
Table 2: Errors/Warnings from DSP systems

Uses rich for pretty terminal tables, also supports CSV/JSON export
"""

from __future__ import annotations
from typing import List
from datetime import datetime
from rich.console import Console
from rich.table import Table
from rich.panel import Panel
from rich import box
from rich.text import Text

from .models import RebalanceResult, RebalanceLogEntry, ErrorLogEntry, ErrorLevel


console = Console(width=180)


def print_rebalance_report(result: RebalanceResult):
    """Print both required tables"""

    # Header
    console.print(Panel(
        f"[bold cyan]Budget Rebalancer Run[/]\n"
        f"Run ID: {result.run_id}\n"
        f"Timestamp: {result.timestamp.strftime('%Y-%m-%d %H:%M:%S %Z')}\n"
        f"Campaigns: {result.campaigns_processed} | Line Items: {result.line_items_processed}\n"
        f"Total Reallocated: ${result.total_budget_reallocated:,.2f}\n"
        f"Mode: {'[yellow]DRY RUN[/]' if result.dry_run else '[green]LIVE[/]'}",
        title="Rebalance Summary",
        box=box.ROUNDED,
        border_style="cyan"
    ))

    # Table 1: Before/After
    table1 = Table(
        title="Table 1: Budget Reallocation Log (Before → After)",
        box=box.HEAVY_HEAD,
        show_lines=True,
        header_style="bold magenta",
        title_style="bold white on blue"
    )
    table1.add_column("Campaign", style="dim", width=18)
    table1.add_column("DSP", width=7)
    table1.add_column("Line Item", width=28)
    table1.add_column("Before $", justify="right", style="cyan")
    table1.add_column("After $", justify="right", style="green")
    table1.add_column("Delta $", justify="right")
    table1.add_column("Spent $", justify="right")
    table1.add_column("Exp $", justify="right", style="dim")
    table1.add_column("Pace Ratio", justify="right")
    table1.add_column("Score", justify="right")
    table1.add_column("Action", width=18)

    # Sort logs by campaign then delta magnitude
    sorted_logs = sorted(result.logs, key=lambda x: (x.campaign_id, -abs(x.delta)))

    for log in sorted_logs:
        delta_style = "green" if log.delta > 0 else "red" if log.delta < 0 else "dim"
        delta_str = f"{log.delta:+,.2f}"
        # Highlight significant changes
        if abs(log.delta) > log.before_budget * 0.3:
            delta_str = f"[bold]{delta_str}[/]"

        pacing_style = "green" if 0.9 <= log.pacing_ratio <= 1.1 else "yellow" if log.pacing_ratio >= 0.7 else "red"

        action_style = "green" if "INCREASE" in log.action else "red" if "DECREASE" in log.action else "dim"

        dsp_str = log.dsp.value if hasattr(log.dsp, 'value') else str(log.dsp)
        dsp_color = "blue" if dsp_str == "DV360" else "orange3"

        table1.add_row(
            f"{log.campaign_id}\n[dim]{log.campaign_name[:18]}[/]",
            f"[{dsp_color}]{dsp_str}[/]",
            f"{log.line_item_id}\n[dim]{log.line_item_name[:26]}[/]",
            f"${log.before_budget:,.2f}",
            f"${log.after_budget:,.2f}",
            f"[{delta_style}]{delta_str}[/]",
            f"${log.spent:,.2f}",
            f"${log.expected_spend:,.2f}",
            f"[{pacing_style}]{log.pacing_ratio:.2f}[/]",
            f"{log.pacing_score:.2f}",
            f"[{action_style}]{log.action}[/]"
        )

    console.print(table1)
    console.print(f"[dim]Total rows: {len(sorted_logs)} | Total reallocated (abs delta sum /2): ${result.total_budget_reallocated:,.2f}[/]\n")

    # Table 2: Errors/Warnings
    table2 = Table(
        title="Table 2: Errors & Warnings Log",
        box=box.HEAVY_HEAD,
        show_lines=False,
        header_style="bold yellow",
        title_style="bold white on red"
    )
    table2.add_column("Time", width=12, style="dim")
    table2.add_column("DSP", width=7)
    table2.add_column("Campaign", width=12)
    table2.add_column("Line Item", width=14)
    table2.add_column("Level", width=8)
    table2.add_column("Code", width=26)
    table2.add_column("Message", width=45)
    table2.add_column("Action Taken", width=35)

    if not result.errors:
        table2.add_row("-", "-", "-", "-", "INFO", "NO_ERRORS", "No errors or warnings - all DSP updates succeeded", "None required")
    else:
        # Sort by level severity then timestamp
        level_order = {ErrorLevel.ERROR: 0, ErrorLevel.WARNING: 1, ErrorLevel.INFO: 2}
        sorted_errors = sorted(result.errors, key=lambda e: (level_order.get(e.level, 99), e.timestamp))

        for err in sorted_errors:
            level_style = "red bold" if err.level == ErrorLevel.ERROR else "yellow" if err.level == ErrorLevel.WARNING else "cyan"
            dsp_val = err.dsp.value if hasattr(err.dsp, 'value') else str(err.dsp)
            dsp_color = "blue" if dsp_val == "DV360" else "orange3" if dsp_val == "AMAZON" else "dim"

            table2.add_row(
                err.timestamp.strftime("%H:%M:%S"),
                f"[{dsp_color}]{dsp_val}[/]",
                err.campaign_id[:12],
                (err.line_item_id or "-")[:14],
                f"[{level_style}]{err.level.value}[/]",
                err.code,
                err.message[:45],
                err.action_taken[:35]
            )

    console.print(table2)

    # Summary footer
    error_count = sum(1 for e in result.errors if e.level == ErrorLevel.ERROR)
    warn_count = sum(1 for e in result.errors if e.level == ErrorLevel.WARNING)
    info_count = sum(1 for e in result.errors if e.level == ErrorLevel.INFO)
    console.print(Panel(
        f"Errors: [red]{error_count}[/] | Warnings: [yellow]{warn_count}[/] | Info: [cyan]{info_count}[/] | "
        f"Success Rate: {(1 - error_count/max(1,len(result.logs)))*100:.1f}%",
        title="Health Check",
        border_style="yellow" if error_count>0 else "green"
    ))


def export_csv(result: RebalanceResult, prefix: str = "rebalance"):
    """Export both tables to CSV"""
    import csv
    from pathlib import Path
    ts = result.timestamp.strftime("%Y%m%d_%H%M%S")

    # Table 1
    with open(f"{prefix}_budget_log_{ts}.csv", "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["campaign_id","campaign_name","dsp","line_item_id","line_item_name","before_budget","after_budget","delta","spent","expected_spend","pacing_ratio","pacing_score","status","action"])
        for log in result.logs:
            writer.writerow([
                log.campaign_id, log.campaign_name, log.dsp, log.line_item_id, log.line_item_name,
                log.before_budget, log.after_budget, log.delta, log.spent, log.expected_spend,
                log.pacing_ratio, log.pacing_score, log.status, log.action
            ])

    # Table 2
    with open(f"{prefix}_errors_{ts}.csv", "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["timestamp","dsp","campaign_id","line_item_id","level","code","message","action_taken","correlation_id"])
        for err in result.errors:
            writer.writerow([
                err.timestamp.isoformat(), err.dsp, err.campaign_id, err.line_item_id or "",
                err.level.value, err.code, err.message, err.action_taken, err.correlation_id
            ])

    console.print(f"[green]Exported CSVs with prefix {prefix}_{ts}[/]")


def export_json(result: RebalanceResult, filepath: str | None = None):
    import json
    from pathlib import Path
    ts = result.timestamp.strftime("%Y%m%d_%H%M%S")
    path = filepath or f"rebalance_result_{ts}.json"
    with open(path, "w") as f:
        json.dump(result.model_dump(mode="json"), f, indent=2, default=str)
    console.print(f"[green]Exported JSON to {path}[/]")
