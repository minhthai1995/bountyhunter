from datetime import datetime
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field


class Platform(str, Enum):
    ALGORA = "algora"
    GITHUB = "github"
    GITCOIN = "gitcoin"


class BountyStatus(str, Enum):
    OPEN = "open"
    CLAIMED = "claimed"
    CLOSED = "closed"
    UNKNOWN = "unknown"


class Bounty(BaseModel):
    id: str = Field(description="Stable cross-platform id: '{platform}:{native_id}'")
    platform: Platform
    native_id: str
    title: str
    description: str = ""
    payout_usd: float
    currency: str = "USD"
    url: str
    repo_url: Optional[str] = None
    issue_url: Optional[str] = None
    skills: list[str] = Field(default_factory=list)
    posted_at: Optional[datetime] = None
    deadline: Optional[datetime] = None
    status: BountyStatus = BountyStatus.UNKNOWN
    raw: dict = Field(default_factory=dict)


class Score(BaseModel):
    bounty_id: str
    total: float
    payout_score: float
    skill_score: float
    effort_score: float
    competition_score: float
    deadline_score: float
    reasons: list[str] = Field(default_factory=list)


class Draft(BaseModel):
    bounty_id: str
    summary: str
    approach: str
    code_changes: str = ""
    estimated_hours: float
    confidence: float
    blockers: list[str] = Field(default_factory=list)
    tokens_used: int = 0
    cost_usd: float = 0.0
    created_at: datetime = Field(default_factory=datetime.utcnow)
