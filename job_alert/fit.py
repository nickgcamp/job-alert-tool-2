"""A quick 1-10 fit score from the title and location alone, no API key needed.

It's a rough first pass so the feed can be sorted and trimmed: target role families score
highest, the right seniority keeps the score, and a Twin Cities location adds a point.
The optional Claude scorer (scorer.py) is the deeper read when it's turned on.
"""

from __future__ import annotations

from job_alert.config import FitConfig
from job_alert.filters import matches_any
from job_alert.models import Job


def fit_score(job: Job, cfg: FitConfig, local_terms: list[str]) -> int:
    title = job.title or ""
    score = cfg.default
    for tier in cfg.tiers:  # first tier whose terms match wins
        if matches_any(title, tier.terms):
            score = tier.score
            break
    if matches_any(title, cfg.minus_one):
        score -= 1
    if local_terms and matches_any(job.location, local_terms):
        score += 1
    return max(1, min(10, score))
