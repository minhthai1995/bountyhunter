from __future__ import annotations

from .models import Bounty, BountyStatus, Score


def _normalize_payout(payout_usd: float, min_p: float, max_p: float) -> float:
    if payout_usd <= 0:
        return 0.0
    if payout_usd < min_p:
        return 0.1
    if payout_usd >= max_p:
        return 1.0
    # Log-ish curve: a $5000 bounty isn't 100x better than $50
    import math
    return min(1.0, math.log10(payout_usd / min_p + 1) / math.log10(max_p / min_p + 1))


def _skill_match(bounty: Bounty, user_skills: set[str]) -> tuple[float, list[str]]:
    if not user_skills:
        return 0.5, ["No user skills configured"]
    text = f"{bounty.title} {bounty.description}".lower()
    matched: list[str] = []
    for s in user_skills:
        if s in text or s in bounty.skills:
            matched.append(s)
    if not matched:
        return 0.2, ["No skill match"]
    score = min(1.0, 0.5 + 0.15 * len(matched))
    return score, [f"matched skills: {', '.join(matched)}"]


def _effort_estimate(bounty: Bounty) -> tuple[float, list[str]]:
    """Lower effort = higher score. Heuristic from description length / complexity keywords."""
    text = f"{bounty.title} {bounty.description}".lower()
    length = len(bounty.description)
    reasons: list[str] = []
    score = 0.7
    if length < 200:
        score += 0.1
        reasons.append("short description (low effort)")
    if length > 3000:
        score -= 0.3
        reasons.append("very long description (high effort)")
    for kw in ("typo", "docs", "documentation", "readme", "test", "small", "minor"):
        if kw in text:
            score += 0.05
            reasons.append(f"keyword '{kw}'")
            break
    for kw in ("refactor", "rewrite", "migrate", "architecture", "design", "research", "audit"):
        if kw in text:
            score -= 0.15
            reasons.append(f"keyword '{kw}' (high effort)")
            break
    return max(0.0, min(1.0, score)), reasons


def _competition(bounty: Bounty) -> tuple[float, list[str]]:
    """Estimate competition. Fewer comments + recent = less competition (higher score)."""
    comments = bounty.raw.get("comments", 0) or 0
    if comments >= 30:
        return 0.2, [f"{comments} comments (crowded)"]
    if comments >= 10:
        return 0.5, [f"{comments} comments"]
    if comments == 0:
        return 0.9, ["no comments yet"]
    return 0.75, [f"{comments} comments"]


def _deadline_urgency(bounty: Bounty) -> tuple[float, list[str]]:
    if not bounty.deadline:
        return 0.7, []
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    delta = (bounty.deadline - now).total_seconds() / 86400  # days
    if delta < 0:
        return 0.0, ["expired"]
    if delta < 1:
        return 0.3, ["<24h - very risky"]
    if delta < 7:
        return 0.95, [f"{delta:.1f}d - perfect window"]
    return 0.7, [f"{delta:.1f}d"]


def score_bounty(bounty: Bounty, cfg: dict) -> Score:
    user_cfg = cfg.get("user", {})
    filter_cfg = cfg.get("filter", {})
    min_p = float(user_cfg.get("min_payout_usd", 50))
    max_p = float(user_cfg.get("max_payout_usd", 5000))
    user_skills = {s.lower() for s in user_cfg.get("skills", [])}

    reasons: list[str] = []

    # Hard filters first
    if bounty.payout_usd < min_p:
        return Score(
            bounty_id=bounty.id, total=0.0,
            payout_score=0, skill_score=0, effort_score=0,
            competition_score=0, deadline_score=0,
            reasons=[f"payout ${bounty.payout_usd:.0f} < min ${min_p:.0f}"],
        )
    if bounty.status not in (BountyStatus.OPEN, BountyStatus.UNKNOWN):
        return Score(
            bounty_id=bounty.id, total=0.0,
            payout_score=0, skill_score=0, effort_score=0,
            competition_score=0, deadline_score=0,
            reasons=[f"status: {bounty.status.value}"],
        )

    text = f"{bounty.title} {bounty.description}".lower()
    for kw in filter_cfg.get("exclude_keywords", []):
        if kw.lower() in text:
            return Score(
                bounty_id=bounty.id, total=0.0,
                payout_score=0, skill_score=0, effort_score=0,
                competition_score=0, deadline_score=0,
                reasons=[f"excluded keyword '{kw}'"],
            )

    # Soft scoring
    payout_s = _normalize_payout(bounty.payout_usd, min_p, max_p)
    skill_s, sr = _skill_match(bounty, user_skills)
    effort_s, er = _effort_estimate(bounty)
    comp_s, cr = _competition(bounty)
    dl_s, dr = _deadline_urgency(bounty)

    reasons.extend(sr + er + cr + dr)

    # Weighted: skill match is critical (cant do it if you cant do it)
    total = (
        0.30 * payout_s
        + 0.30 * skill_s
        + 0.20 * effort_s
        + 0.15 * comp_s
        + 0.05 * dl_s
    )

    return Score(
        bounty_id=bounty.id, total=round(total, 3),
        payout_score=round(payout_s, 3),
        skill_score=round(skill_s, 3),
        effort_score=round(effort_s, 3),
        competition_score=round(comp_s, 3),
        deadline_score=round(dl_s, 3),
        reasons=reasons,
    )
