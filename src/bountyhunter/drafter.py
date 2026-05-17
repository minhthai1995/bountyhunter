from __future__ import annotations

import json
import logging
import re
from pathlib import Path

import httpx
from anthropic import Anthropic

from .models import Bounty, Draft

log = logging.getLogger(__name__)

# Opus 4.7 pricing (per 1M tokens) - update if API changes
PRICE_INPUT_PER_M = 15.0
PRICE_OUTPUT_PER_M = 75.0
PRICE_CACHE_WRITE_PER_M = 18.75
PRICE_CACHE_READ_PER_M = 1.50


SYSTEM_PROMPT = """You are an expert software engineer evaluating open-source bounty issues to decide if they are worth pursuing for cash payout.

For each bounty, produce a JSON object with these keys:
- summary: 2-3 sentence plain-English description of what needs to be built/fixed
- approach: bullet-pointed step-by-step technical approach to solve it
- code_changes: actual code or pseudo-code for the key parts of the solution. Include file paths if known.
- estimated_hours: realistic hours for an experienced developer (be honest, not optimistic)
- confidence: float 0-1 — your confidence the solution above will be accepted by maintainers
- blockers: list of concerns that could block submission (unclear requirements, prior PRs already attempting this, deep domain knowledge needed, etc.)

Be ruthlessly honest. If a bounty is poorly specified, says "blockers". If solution requires deep context you don't have, lower confidence. Never invent file paths or APIs that may not exist.

Output ONLY valid JSON. No markdown fences, no commentary."""


def fetch_issue_context(issue_url: str, github_token: str | None = None) -> str:
    """Fetch GitHub issue + a few comments for richer context. Best-effort; returns empty on fail."""
    m = re.match(r"https://github\.com/([^/]+)/([^/]+)/issues/(\d+)", issue_url)
    if not m:
        return ""
    owner, repo, num = m.groups()
    headers = {"Accept": "application/vnd.github+json"}
    if github_token:
        headers["Authorization"] = f"Bearer {github_token}"
    try:
        with httpx.Client(headers=headers, timeout=20.0) as cx:
            issue = cx.get(f"https://api.github.com/repos/{owner}/{repo}/issues/{num}").json()
            comments = cx.get(
                f"https://api.github.com/repos/{owner}/{repo}/issues/{num}/comments",
                params={"per_page": 10},
            ).json()
    except Exception as e:
        log.warning(f"Failed to fetch context for {issue_url}: {e}")
        return ""

    parts = [f"# Issue: {issue.get('title', '')}\n\n{issue.get('body') or ''}"]
    for c in comments if isinstance(comments, list) else []:
        author = c.get("user", {}).get("login", "?")
        body = (c.get("body") or "")[:1500]
        parts.append(f"\n--- Comment by @{author} ---\n{body}")
    return "\n".join(parts)[:20000]


def fetch_repo_readme(repo_url: str, github_token: str | None = None) -> str:
    m = re.match(r"https://github\.com/([^/]+)/([^/]+)", repo_url)
    if not m:
        return ""
    owner, repo = m.groups()
    headers = {"Accept": "application/vnd.github.raw"}
    if github_token:
        headers["Authorization"] = f"Bearer {github_token}"
    try:
        with httpx.Client(headers=headers, timeout=20.0) as cx:
            r = cx.get(f"https://api.github.com/repos/{owner}/{repo}/readme")
            if r.status_code == 200:
                return r.text[:8000]
    except Exception as e:
        log.warning(f"Failed to fetch README {repo_url}: {e}")
    return ""


class Drafter:
    def __init__(self, api_key: str, model: str = "claude-opus-4-7", github_token: str | None = None):
        self.client = Anthropic(api_key=api_key)
        self.model = model
        self.github_token = github_token

    def draft(self, bounty: Bounty) -> Draft:
        context_parts = [f"# Bounty Title\n{bounty.title}\n"]
        context_parts.append(f"# Payout\n${bounty.payout_usd:.2f} USD\n")
        context_parts.append(f"# URL\n{bounty.url}\n")
        if bounty.repo_url:
            context_parts.append(f"# Repo\n{bounty.repo_url}\n")
            if readme := fetch_repo_readme(bounty.repo_url, self.github_token):
                context_parts.append(f"# Repo README (truncated)\n{readme}\n")
        if bounty.issue_url:
            if issue_ctx := fetch_issue_context(bounty.issue_url, self.github_token):
                context_parts.append(f"# Full Issue & Comments\n{issue_ctx}\n")
        else:
            context_parts.append(f"# Issue Body\n{bounty.description}\n")

        user_msg = "\n".join(context_parts)

        log.info(f"Drafting solution for {bounty.id} (${bounty.payout_usd})")

        resp = self.client.messages.create(
            model=self.model,
            max_tokens=4000,
            system=[
                {
                    "type": "text",
                    "text": SYSTEM_PROMPT,
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            messages=[{"role": "user", "content": user_msg}],
        )

        text = "".join(b.text for b in resp.content if hasattr(b, "text"))
        # Defensive: strip code fences if model added them
        text = re.sub(r"^```(?:json)?\s*", "", text.strip())
        text = re.sub(r"\s*```$", "", text)

        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            log.error(f"Bad JSON from model for {bounty.id}: {text[:500]}")
            data = {
                "summary": "PARSE_ERROR: model returned non-JSON",
                "approach": text[:2000],
                "code_changes": "",
                "estimated_hours": 99.0,
                "confidence": 0.0,
                "blockers": ["model output was not valid JSON"],
            }

        usage = resp.usage
        in_tok = getattr(usage, "input_tokens", 0)
        out_tok = getattr(usage, "output_tokens", 0)
        cache_write = getattr(usage, "cache_creation_input_tokens", 0)
        cache_read = getattr(usage, "cache_read_input_tokens", 0)
        cost = (
            (in_tok / 1_000_000) * PRICE_INPUT_PER_M
            + (out_tok / 1_000_000) * PRICE_OUTPUT_PER_M
            + (cache_write / 1_000_000) * PRICE_CACHE_WRITE_PER_M
            + (cache_read / 1_000_000) * PRICE_CACHE_READ_PER_M
        )

        return Draft(
            bounty_id=bounty.id,
            summary=str(data.get("summary", "")),
            approach=str(data.get("approach", "")),
            code_changes=str(data.get("code_changes", "")),
            estimated_hours=float(data.get("estimated_hours") or 0),
            confidence=float(data.get("confidence") or 0),
            blockers=list(data.get("blockers") or []),
            tokens_used=in_tok + out_tok,
            cost_usd=round(cost, 4),
        )

    def write_package(self, bounty: Bounty, draft: Draft, out_dir: Path) -> Path:
        """Write a ready-to-review draft package on disk."""
        safe_id = re.sub(r"[^a-zA-Z0-9_.-]", "_", bounty.id)
        d = out_dir / safe_id
        d.mkdir(parents=True, exist_ok=True)
        meta_path = d / "bounty.json"
        meta_path.write_text(bounty.model_dump_json(indent=2))
        draft_path = d / "draft.md"
        draft_path.write_text(self._render_md(bounty, draft))
        return d

    def _render_md(self, bounty: Bounty, draft: Draft) -> str:
        return f"""# {bounty.title}

**Platform**: {bounty.platform.value}
**Payout**: ${bounty.payout_usd:.2f} {bounty.currency}
**URL**: {bounty.url}
**Confidence**: {draft.confidence:.0%}
**Est. hours**: {draft.estimated_hours:.1f}
**Draft cost**: ${draft.cost_usd:.3f}

## Summary
{draft.summary}

## Approach
{draft.approach}

## Code / Implementation
```
{draft.code_changes}
```

## Blockers
{chr(10).join(f"- {b}" for b in draft.blockers) if draft.blockers else "(none flagged)"}

---

## Submit checklist
- [ ] Read the linked issue + all comments fully
- [ ] Verify nobody else has an open PR for this
- [ ] Fork repo, implement, run tests locally
- [ ] Open PR linking the bounty issue
- [ ] On Algora: claim via `/attempt` or platform UI
"""
