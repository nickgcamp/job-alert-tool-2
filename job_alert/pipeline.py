"""One run: fetch every board, keep new matches, score them, alert, remember them.

With a feed path, every fresh match with a good enough quick fit also goes into the
feed file (see feed.py), which de-duplicates on its own.
"""

from __future__ import annotations

import logging
import random
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass

from job_alert import feed as feed_mod
from job_alert import filters
from job_alert.config import Settings
from job_alert.fetchers import fetch_company, make_session, workday
from job_alert.fit import fit_score
from job_alert.models import Company, Job
from job_alert.notifier import notify
from job_alert.scorer import Scorer, load_resume
from job_alert.store import SeenStore

log = logging.getLogger(__name__)

WORKDAY_GIVE_UP_AFTER = 4


@dataclass
class RunSummary:
    fetched: int = 0
    new: int = 0
    matched: int = 0
    alerted: int = 0
    failed_companies: int = 0
    seeded: bool = False
    feed_added: int = 0


def fetch_workday_serially(companies: list[Company], settings: Settings) -> list[tuple[Company, list[Job] | Exception]]:
    """Workday answers "too many requests" (429) quickly and seems to count every company's
    site together per caller IP, and GitHub's shared runners often start out over the limit.
    So: one site at a time, spaced out (see workday.py), sites in a fresh random order each run
    so every site gets early turns, and stop for this run after a few refusals in a row.
    Postings stay up for days, so a site missed now is caught by a later run."""
    order = list(companies)
    random.shuffle(order)
    wd_session = make_session(retries=1, backoff=5.0)
    out: list[tuple[Company, list[Job] | Exception]] = []
    refused_in_a_row = 0
    for c in order:
        if refused_in_a_row >= WORKDAY_GIVE_UP_AFTER:
            out.append((c, RuntimeError("skipped this run: Workday is refusing requests (429)")))
            continue
        try:
            out.append((c, fetch_company(c, wd_session, settings)))
            refused_in_a_row = 0
        except Exception as exc:
            out.append((c, exc))
            refused_in_a_row = refused_in_a_row + 1 if "429" in str(exc) else 0
    return out


def fetch_all(companies: list[Company], settings: Settings, workers: int = 8) -> tuple[list[Job], int]:
    """Greenhouse, Lever and Ashby boards run in parallel; Workday sites run one at a time
    (they share a rate limit), alongside the others."""
    session = make_session()
    jobs: list[Job] = []
    failed = 0
    enabled = [c for c in companies if c.enabled]
    parallel = [c for c in enabled if c.ats != "workday"]
    serial = [c for c in enabled if c.ats == "workday"]

    def fetch_serial() -> list[tuple[Company, list[Job] | Exception]]:
        return fetch_workday_serially(serial, settings)

    def record(company: Company, result) -> None:
        nonlocal failed
        if isinstance(result, Exception):  # one broken board shouldn't sink the run
            failed += 1
            log.error("%s (%s): %s", company.name, company.ats, result)
        else:
            log.info("%-28s %-10s %4d jobs", company.name, company.ats, len(result))
            jobs.extend(result)

    with ThreadPoolExecutor(max_workers=workers + 1) as pool:
        serial_future = pool.submit(fetch_serial)
        futures = {pool.submit(fetch_company, c, session, settings): c for c in parallel}
        for fut in as_completed(futures):
            try:
                record(futures[fut], fut.result())
            except Exception as exc:
                record(futures[fut], exc)
        for company, result in serial_future.result():
            record(company, result)
    return jobs, failed


def run(
    companies: list[Company],
    settings: Settings,
    store: SeenStore,
    *,
    dry_run: bool = False,
    seed: bool | None = None,
    feed_path: str | None = None,
) -> RunSummary:
    summary = RunSummary()
    jobs, summary.failed_companies = fetch_all(companies, settings)
    summary.fetched = len(jobs)
    for job in jobs:
        job.fit = fit_score(job, settings.fit, settings.filters.locations)

    if feed_path:
        summary.feed_added = write_feed(jobs, settings, feed_path, dry_run=dry_run)

    new_jobs = store.unseen(jobs)
    summary.new = len(new_jobs)

    # First run: remember everything that's already posted without alerting, so you
    # only hear about jobs that appear from now on.
    auto_seed = seed is None
    if auto_seed:
        seed = store.count() == 0
    if seed:
        summary.seeded = True
        if not dry_run:
            store.mark_seen(new_jobs)
        log.info("Seed run: stored %d existing postings, no alerts sent.", len(new_jobs))
        return summary

    candidates = new_jobs
    matches = filters.apply_filters(candidates, settings.filters)
    summary.matched = len(matches)

    if matches and settings.scoring.enabled:
        resume = load_resume()
        if not resume:
            log.warning("Scoring is on but no resume found (set RESUME_TEXT or add resume.txt). Skipping scores.")
        else:
            scorer = Scorer(settings.scoring, resume)
            session = make_session()
            for job in matches:
                if job.source == "workday" and not job.description:
                    try:
                        workday.add_description(job, session)
                    except Exception as exc:
                        log.warning("No Workday description for %s: %s", job.key, exc)
                scorer.score(job)
            matches = [j for j in matches if j.score is None or j.score >= settings.scoring.min_score]

    matches.sort(key=lambda j: (j.score is not None, j.score or 0), reverse=True)
    notify(matches, dry_run=dry_run)
    summary.alerted = len(matches)

    if not dry_run:
        store.mark_seen(new_jobs, alerted={j.key for j in matches})
    return summary


def write_feed(jobs: list[Job], settings: Settings, path: str, dry_run: bool = False) -> int:
    """Every fresh match with fit >= feed.min_fit that isn't in the feed file yet."""
    picked = [j for j in filters.apply_filters(jobs, settings.filters) if (j.fit or 0) >= settings.feed.min_fit]
    picked = [j for j in picked if j.key not in feed_mod.keys_in(path)]
    seen: set[tuple[str, str, str]] = set()
    unique = []
    for j in sorted(picked, key=lambda j: j.fit or 0, reverse=True):
        k = (j.title.lower(), j.company.lower(), (j.location or "").lower())
        if k not in seen:  # Workday often lists one req once per search term
            seen.add(k)
            unique.append(j)
    session = make_session()
    for job in unique:
        if job.source == "workday" and not job.description:
            try:
                workday.add_description(job, session)
            except Exception as exc:
                log.warning("No Workday description for %s: %s", job.key, exc)
    # A real posting date from the description can show it's older than it looked.
    unique = filters.apply_filters(unique, settings.filters)
    for job in unique:
        log.info("Feed: [%s] %s - %s (%s)", job.fit, job.title, job.company, job.location)
    if dry_run:
        return len(unique)
    return feed_mod.update_feed(path, unique, keep_days=settings.feed.keep_days)
