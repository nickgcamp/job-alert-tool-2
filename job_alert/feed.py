"""Write new matches to a JSON feed file that other tools can read (e.g. to add them to a CRM).

The file keeps a rolling window of recent matches, newest first:

    {
      "updated_at": "2026-11-30T17:20:05+00:00",
      "jobs": [
        {"key": "...", "title": "...", "company": "...", "location": "...", "remote": false,
         "salary": "$70,000 - $90,000" | null, "posted_at": "2026-11-30T..." | null,
         "url": "...", "fit": 8, "source": "workday", "found_at": "2026-11-30T17:20:05+00:00"}
      ]
    }

A reader should treat "key" (or title + company) as the id and skip ones it already has.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from job_alert.models import Job

_MONEY = r"\$\s?\d{1,3}(?:,\d{3})+(?:\.\d{2})?|\$\s?\d{2,3}(?:\.\d)?\s?[kK]"
_RANGE = re.compile(rf"({_MONEY})\s*(?:-|–|—|to)\s*({_MONEY})")
_HOURLY = re.compile(r"\$\s?\d{2,3}(?:\.\d{2})?\s*(?:-|–|—|to)\s*\$?\s?\d{2,3}(?:\.\d{2})?\s*(?:/|per)\s*h(?:ou)?r", re.I)


def find_salary(text: str | None) -> str | None:
    """First pay range written in the posting, like '$70,000 - $90,000', or None."""
    if not text:
        return None
    m = _RANGE.search(text)
    if m:
        return f"{m.group(1).replace(' ', '')} - {m.group(2).replace(' ', '')}"
    m = _HOURLY.search(text)
    return re.sub(r"\s+", " ", m.group(0)) if m else None


def keys_in(path: str | Path) -> set[str]:
    try:
        return {e.get("key") for e in json.loads(Path(path).read_text()).get("jobs", [])}
    except (FileNotFoundError, ValueError):
        return set()


def _entry(job: Job, now: str) -> dict:
    return {
        "key": job.key,
        "title": job.title,
        "company": job.company,
        "location": job.location,
        "remote": job.remote,
        "salary": job.salary or find_salary(job.description),
        "posted_at": job.posted_at.isoformat() if job.posted_at else None,
        "url": job.url,
        "fit": job.fit,
        "source": job.source,
        "found_at": now,
    }


def update_feed(path: str | Path, jobs: list[Job], keep_days: int = 14, now: datetime | None = None) -> int:
    """Add jobs to the feed file (skipping keys already in it), drop entries older than
    keep_days, and save. Returns how many were added."""
    path = Path(path)
    now_dt = now or datetime.now(timezone.utc)
    now_s = now_dt.isoformat(timespec="seconds")
    try:
        existing = json.loads(path.read_text()).get("jobs", [])
    except (FileNotFoundError, ValueError):
        existing = []
    cutoff = now_dt - timedelta(days=keep_days)
    kept = [e for e in existing if _parse(e.get("found_at")) >= cutoff]
    have = {e.get("key") for e in kept}
    added = [_entry(j, now_s) for j in jobs if j.key not in have]
    entries = sorted(added + kept, key=lambda e: (e.get("found_at") or "", e.get("fit") or 0), reverse=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"updated_at": now_s, "jobs": entries}, indent=1) + "\n")
    return len(added)


def _parse(value: str | None) -> datetime:
    try:
        dt = datetime.fromisoformat(value or "")
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
