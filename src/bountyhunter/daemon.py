from __future__ import annotations

import logging
import time
from pathlib import Path

from .config import env, load_config
from .db import DB
from .drafter import Drafter
from .models import Bounty
from .scorer import score_bounty
from .scrapers import AlgoraScraper, GitHubScraper

log = logging.getLogger(__name__)


class Pipeline:
    def __init__(self, cfg: dict, db_path: str, drafts_dir: str):
        self.cfg = cfg
        self.db = DB(db_path)
        self.drafts_dir = Path(drafts_dir)
        self.drafts_dir.mkdir(parents=True, exist_ok=True)

        self.scrapers = []
        if cfg.get("scrapers", {}).get("github", {}).get("enabled", True):
            queries = cfg.get("scrapers", {}).get("github", {}).get("search_queries")
            self.scrapers.append(GitHubScraper(token=env("GITHUB_TOKEN"), queries=queries))
        if cfg.get("scrapers", {}).get("algora", {}).get("enabled", False):
            self.scrapers.append(AlgoraScraper())

        api_key = env("ANTHROPIC_API_KEY")
        if api_key:
            self.drafter = Drafter(
                api_key=api_key,
                model=cfg.get("drafter", {}).get("model", "claude-opus-4-7"),
                github_token=env("GITHUB_TOKEN"),
            )
        else:
            log.warning("ANTHROPIC_API_KEY not set; drafting disabled")
            self.drafter = None

    def scrape(self) -> tuple[int, int]:
        """Returns (new_count, total_seen)."""
        new = 0
        total = 0
        for scraper in self.scrapers:
            log.info(f"Scraping {scraper.name}…")
            try:
                for bounty in scraper.fetch():
                    total += 1
                    if self.db.upsert_bounty(bounty):
                        new += 1
                        log.info(f"  + {bounty.platform.value} ${bounty.payout_usd:.0f} — {bounty.title[:80]}")
            except Exception as e:
                log.exception(f"Scraper {scraper.name} failed: {e}")
        return new, total

    def score(self) -> int:
        """Score all bounties that haven't been scored yet."""
        scored = 0
        with self.db.connect() as cx:
            rows = cx.execute(
                """SELECT b.* FROM bounties b
                   LEFT JOIN scores s ON s.bounty_id = b.id
                   WHERE s.bounty_id IS NULL AND b.status = 'open'"""
            ).fetchall()
        for row in rows:
            import json as _json
            bounty = Bounty(
                id=row["id"], platform=row["platform"], native_id=row["native_id"],
                title=row["title"], description=row["description"] or "",
                payout_usd=row["payout_usd"], currency=row["currency"] or "USD",
                url=row["url"], repo_url=row["repo_url"], issue_url=row["issue_url"],
                skills=_json.loads(row["skills"] or "[]"),
                status=row["status"] or "open",
                raw=_json.loads(row["raw"] or "{}"),
            )
            s = score_bounty(bounty, self.cfg)
            self.db.save_score(s)
            scored += 1
        return scored

    def draft(self) -> int:
        if not self.drafter:
            return 0
        max_drafts = int(self.cfg.get("drafter", {}).get("max_drafts_per_run", 3))
        budget = float(self.cfg.get("drafter", {}).get("draft_budget_usd", 2.0))
        spent = 0.0
        made = 0
        for row in self.db.needs_drafting(min_score=0.55, limit=max_drafts):
            if spent >= budget:
                log.info(f"Draft budget ${budget} reached; stopping")
                break
            import json as _json
            bounty = Bounty(
                id=row["id"], platform=row["platform"], native_id=row["native_id"],
                title=row["title"], description=row["description"] or "",
                payout_usd=row["payout_usd"], currency=row["currency"] or "USD",
                url=row["url"], repo_url=row["repo_url"], issue_url=row["issue_url"],
                skills=_json.loads(row["skills"] or "[]"),
                status=row["status"] or "open",
                raw=_json.loads(row["raw"] or "{}"),
            )
            try:
                draft = self.drafter.draft(bounty)
                self.db.save_draft(draft)
                self.drafter.write_package(bounty, draft, self.drafts_dir)
                spent += draft.cost_usd
                made += 1
                log.info(f"Drafted {bounty.id} | conf {draft.confidence:.0%} | cost ${draft.cost_usd:.3f}")
            except Exception as e:
                log.exception(f"Draft failed for {bounty.id}: {e}")
        return made

    def run_once(self) -> dict:
        new, total = self.scrape()
        scored = self.score()
        drafted = self.draft()
        return {"new": new, "seen": total, "scored": scored, "drafted": drafted}

    def loop(self, interval_seconds: int = 600) -> None:
        log.info(f"Starting daemon loop (every {interval_seconds}s). Ctrl+C to stop.")
        while True:
            try:
                stats = self.run_once()
                log.info(f"Cycle done: {stats}")
            except KeyboardInterrupt:
                log.info("Interrupted; exiting.")
                return
            except Exception as e:
                log.exception(f"Cycle error: {e}")
            time.sleep(interval_seconds)
