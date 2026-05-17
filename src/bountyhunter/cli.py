from __future__ import annotations

import json
import logging
from pathlib import Path

import typer
from rich.console import Console
from rich.logging import RichHandler
from rich.table import Table

from .config import env, load_config
from .daemon import Pipeline
from .db import DB

app = typer.Typer(no_args_is_help=True, add_completion=False, help="BountyHunter — find, score, draft, ship.")
console = Console()


def _setup_logging(level: str = "INFO") -> None:
    logging.basicConfig(
        level=level,
        format="%(message)s",
        datefmt="[%X]",
        handlers=[RichHandler(console=console, rich_tracebacks=True)],
    )


def _pipeline() -> Pipeline:
    cfg = load_config()
    db_path = env("BOUNTYHUNTER_DB", "./data/bounties.db")
    drafts_dir = env("BOUNTYHUNTER_OUT", "./data/drafts")
    return Pipeline(cfg, db_path, drafts_dir)


@app.command()
def scrape():
    """Run scrapers once and save new bounties to the DB."""
    _setup_logging(env("LOG_LEVEL", "INFO"))
    p = _pipeline()
    new, total = p.scrape()
    console.print(f"[green]✓[/green] Scraped {total} bounties, {new} new.")


@app.command()
def score():
    """Score unsored bounties."""
    _setup_logging(env("LOG_LEVEL", "INFO"))
    p = _pipeline()
    n = p.score()
    console.print(f"[green]✓[/green] Scored {n} bounties.")


@app.command()
def draft():
    """Draft solutions for the top-scoring unsubmitted bounties."""
    _setup_logging(env("LOG_LEVEL", "INFO"))
    p = _pipeline()
    n = p.draft()
    console.print(f"[green]✓[/green] Drafted {n} solutions. See {p.drafts_dir}/")


@app.command()
def run():
    """One full cycle: scrape → score → draft."""
    _setup_logging(env("LOG_LEVEL", "INFO"))
    p = _pipeline()
    stats = p.run_once()
    console.print(f"[green]✓[/green] {stats}")


@app.command()
def daemon(interval: int = typer.Option(600, help="Seconds between cycles")):
    """Run the pipeline continuously."""
    _setup_logging(env("LOG_LEVEL", "INFO"))
    p = _pipeline()
    p.loop(interval_seconds=interval)


@app.command()
def top(n: int = 20):
    """Show the top N unsubmitted bounties by score."""
    _setup_logging("WARNING")
    db_path = env("BOUNTYHUNTER_DB", "./data/bounties.db")
    db = DB(db_path)
    rows = db.top_unsubmitted(limit=n)
    if not rows:
        console.print("[yellow]No bounties yet. Run `bountyhunter scrape`.[/yellow]")
        return
    table = Table(title=f"Top {len(rows)} bounties", show_lines=False)
    table.add_column("Score", justify="right", style="cyan")
    table.add_column("$ Payout", justify="right", style="green")
    table.add_column("Platform")
    table.add_column("Title")
    table.add_column("URL", style="dim")
    for r in rows:
        score = f"{r['score']:.2f}" if r.get("score") is not None else "-"
        table.add_row(
            score,
            f"${r['payout_usd']:.0f}",
            r["platform"],
            r["title"][:70],
            r["url"],
        )
    console.print(table)


@app.command()
def stats():
    """Show DB stats."""
    db_path = env("BOUNTYHUNTER_DB", "./data/bounties.db")
    db = DB(db_path)
    s = db.stats()
    table = Table(title="BountyHunter stats", show_header=False)
    for k, v in s.items():
        if isinstance(v, float):
            v = f"{v:,.2f}"
        table.add_row(k.replace("_", " "), str(v))
    console.print(table)


@app.command()
def show(bounty_id: str):
    """Show a specific bounty with its draft."""
    db_path = env("BOUNTYHUNTER_DB", "./data/bounties.db")
    db = DB(db_path)
    with db.connect() as cx:
        b = cx.execute("SELECT * FROM bounties WHERE id = ?", (bounty_id,)).fetchone()
        if not b:
            console.print(f"[red]No bounty[/red] {bounty_id}")
            return
        s = cx.execute("SELECT * FROM scores WHERE bounty_id = ?", (bounty_id,)).fetchone()
        d = cx.execute("SELECT * FROM drafts WHERE bounty_id = ?", (bounty_id,)).fetchone()
    console.rule(f"[bold]{b['title']}[/bold]")
    console.print(f"💰 ${b['payout_usd']:.2f} | {b['platform']} | {b['url']}")
    if s:
        console.print(f"📊 score: {s['total']:.2f} (payout {s['payout_score']:.2f}, skill {s['skill_score']:.2f}, effort {s['effort_score']:.2f})")
        for r in json.loads(s["reasons"] or "[]"):
            console.print(f"   • {r}")
    if d:
        console.rule("[bold]Draft[/bold]")
        console.print(d["summary"])
        console.print("\n[bold]Approach:[/bold]")
        console.print(d["approach"])
        if d["code_changes"]:
            console.print("\n[bold]Code:[/bold]")
            console.print(d["code_changes"])
        console.print(f"\n[dim]Confidence: {d['confidence']:.0%} | Est. hours: {d['estimated_hours']} | Cost: ${d['cost_usd']:.3f}[/dim]")
    else:
        console.print("[yellow](no draft yet — run `bountyhunter draft`)[/yellow]")


@app.command()
def submitted(bounty_id: str, pr_url: str = typer.Option("", help="PR URL after you submit")):
    """Mark a bounty as submitted (so it stops appearing in queues)."""
    from datetime import datetime
    db_path = env("BOUNTYHUNTER_DB", "./data/bounties.db")
    db = DB(db_path)
    with db.connect() as cx:
        cx.execute(
            "INSERT OR REPLACE INTO submissions (bounty_id, submitted_at, pr_url, status) VALUES (?,?,?,?)",
            (bounty_id, datetime.utcnow().isoformat(), pr_url, "submitted"),
        )
    console.print(f"[green]✓[/green] {bounty_id} marked submitted.")


if __name__ == "__main__":
    app()
