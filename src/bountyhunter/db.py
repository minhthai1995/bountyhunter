import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Iterator

from .models import Bounty, Draft, Score


SCHEMA = """
CREATE TABLE IF NOT EXISTS bounties (
    id TEXT PRIMARY KEY,
    platform TEXT NOT NULL,
    native_id TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT,
    payout_usd REAL NOT NULL,
    currency TEXT,
    url TEXT NOT NULL,
    repo_url TEXT,
    issue_url TEXT,
    skills TEXT,
    posted_at TEXT,
    deadline TEXT,
    status TEXT,
    raw TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_bounties_platform ON bounties(platform);
CREATE INDEX IF NOT EXISTS idx_bounties_status ON bounties(status);
CREATE INDEX IF NOT EXISTS idx_bounties_payout ON bounties(payout_usd);

CREATE TABLE IF NOT EXISTS scores (
    bounty_id TEXT PRIMARY KEY,
    total REAL NOT NULL,
    payout_score REAL,
    skill_score REAL,
    effort_score REAL,
    competition_score REAL,
    deadline_score REAL,
    reasons TEXT,
    scored_at TEXT NOT NULL,
    FOREIGN KEY(bounty_id) REFERENCES bounties(id)
);

CREATE TABLE IF NOT EXISTS drafts (
    bounty_id TEXT PRIMARY KEY,
    summary TEXT,
    approach TEXT,
    code_changes TEXT,
    estimated_hours REAL,
    confidence REAL,
    blockers TEXT,
    tokens_used INTEGER,
    cost_usd REAL,
    created_at TEXT NOT NULL,
    FOREIGN KEY(bounty_id) REFERENCES bounties(id)
);

CREATE TABLE IF NOT EXISTS submissions (
    bounty_id TEXT PRIMARY KEY,
    submitted_at TEXT,
    pr_url TEXT,
    status TEXT,
    payout_received_usd REAL,
    notes TEXT
);
"""


class DB:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as cx:
            cx.executescript(SCHEMA)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        cx = sqlite3.connect(self.path)
        cx.row_factory = sqlite3.Row
        try:
            yield cx
            cx.commit()
        finally:
            cx.close()

    def upsert_bounty(self, b: Bounty) -> bool:
        """Returns True if newly inserted, False if updated."""
        now = datetime.utcnow().isoformat()
        with self.connect() as cx:
            existing = cx.execute("SELECT id FROM bounties WHERE id = ?", (b.id,)).fetchone()
            if existing:
                cx.execute(
                    """UPDATE bounties SET
                        title=?, description=?, payout_usd=?, currency=?, url=?,
                        repo_url=?, issue_url=?, skills=?, posted_at=?, deadline=?,
                        status=?, raw=?, last_seen_at=?
                       WHERE id=?""",
                    (
                        b.title, b.description, b.payout_usd, b.currency, b.url,
                        b.repo_url, b.issue_url, json.dumps(b.skills),
                        b.posted_at.isoformat() if b.posted_at else None,
                        b.deadline.isoformat() if b.deadline else None,
                        b.status.value, json.dumps(b.raw), now, b.id,
                    ),
                )
                return False
            cx.execute(
                """INSERT INTO bounties
                   (id, platform, native_id, title, description, payout_usd, currency, url,
                    repo_url, issue_url, skills, posted_at, deadline, status, raw,
                    first_seen_at, last_seen_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    b.id, b.platform.value, b.native_id, b.title, b.description,
                    b.payout_usd, b.currency, b.url, b.repo_url, b.issue_url,
                    json.dumps(b.skills),
                    b.posted_at.isoformat() if b.posted_at else None,
                    b.deadline.isoformat() if b.deadline else None,
                    b.status.value, json.dumps(b.raw), now, now,
                ),
            )
            return True

    def save_score(self, s: Score) -> None:
        with self.connect() as cx:
            cx.execute(
                """INSERT OR REPLACE INTO scores
                   (bounty_id, total, payout_score, skill_score, effort_score,
                    competition_score, deadline_score, reasons, scored_at)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (
                    s.bounty_id, s.total, s.payout_score, s.skill_score,
                    s.effort_score, s.competition_score, s.deadline_score,
                    json.dumps(s.reasons), datetime.utcnow().isoformat(),
                ),
            )

    def save_draft(self, d: Draft) -> None:
        with self.connect() as cx:
            cx.execute(
                """INSERT OR REPLACE INTO drafts
                   (bounty_id, summary, approach, code_changes, estimated_hours,
                    confidence, blockers, tokens_used, cost_usd, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (
                    d.bounty_id, d.summary, d.approach, d.code_changes,
                    d.estimated_hours, d.confidence, json.dumps(d.blockers),
                    d.tokens_used, d.cost_usd, d.created_at.isoformat(),
                ),
            )

    def top_unsubmitted(self, limit: int = 20) -> list[dict]:
        with self.connect() as cx:
            rows = cx.execute(
                """SELECT b.*, s.total AS score, d.summary AS draft_summary
                   FROM bounties b
                   LEFT JOIN scores s ON s.bounty_id = b.id
                   LEFT JOIN submissions sub ON sub.bounty_id = b.id
                   LEFT JOIN drafts d ON d.bounty_id = b.id
                   WHERE sub.bounty_id IS NULL AND b.status = 'open'
                   ORDER BY s.total DESC NULLS LAST, b.payout_usd DESC
                   LIMIT ?""",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def needs_drafting(self, min_score: float = 0.6, limit: int = 5) -> list[dict]:
        with self.connect() as cx:
            rows = cx.execute(
                """SELECT b.*, s.total AS score
                   FROM bounties b
                   JOIN scores s ON s.bounty_id = b.id
                   LEFT JOIN drafts d ON d.bounty_id = b.id
                   WHERE d.bounty_id IS NULL AND s.total >= ? AND b.status = 'open'
                   ORDER BY s.total DESC, b.payout_usd DESC
                   LIMIT ?""",
                (min_score, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def stats(self) -> dict:
        with self.connect() as cx:
            row = cx.execute(
                """SELECT
                    COUNT(*) AS total,
                    SUM(CASE WHEN status='open' THEN 1 ELSE 0 END) AS open,
                    SUM(payout_usd) AS total_payout_usd,
                    AVG(payout_usd) AS avg_payout_usd
                   FROM bounties"""
            ).fetchone()
            drafts = cx.execute("SELECT COUNT(*) AS c FROM drafts").fetchone()
            subs = cx.execute("SELECT COUNT(*) AS c FROM submissions").fetchone()
            return {
                "total_bounties": row["total"],
                "open_bounties": row["open"],
                "total_payout_usd": row["total_payout_usd"] or 0,
                "avg_payout_usd": row["avg_payout_usd"] or 0,
                "drafts_made": drafts["c"],
                "submissions": subs["c"],
            }
