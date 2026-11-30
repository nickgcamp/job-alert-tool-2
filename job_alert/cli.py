"""Command line entry point.

    python -m job_alert run                 # normal run (first run seeds silently)
    python -m job_alert run --dry-run       # print matches, send nothing, save nothing
    python -m job_alert run --no-seed       # alert on everything that matches, even on run one
    python -m job_alert run --feed feed/jobs.json   # also add fresh good-fit matches to a JSON feed
    python -m job_alert check [companies.csv]       # try each board once and print what it returns
    python -m job_alert detect URL [URL..]  # careers URL -> companies.csv row
"""

from __future__ import annotations

import argparse
import logging

from job_alert import detect as detect_mod
from job_alert.config import load_companies, load_settings
from job_alert.pipeline import run
from job_alert.store import SeenStore


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="job_alert", description="Alert on new job postings within the hour.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="fetch boards, alert on new matches")
    p_run.add_argument("--config", default="config.yaml")
    p_run.add_argument("--companies", default="companies.csv")
    p_run.add_argument("--db", default="data/seen_jobs.db", help="SQLite file (ignored when DATABASE_URL is set)")
    p_run.add_argument("--dry-run", action="store_true", help="print matches only; don't send or save")
    seed = p_run.add_mutually_exclusive_group()
    seed.add_argument("--seed", dest="seed", action="store_true", default=None, help="store current jobs, no alerts")
    seed.add_argument("--no-seed", dest="seed", action="store_false", help="alert even if the database is empty")
    p_run.add_argument("--feed", default=None, help="JSON feed file to add fresh good-fit matches to")
    p_run.add_argument("--max-age-hours", type=int, default=None, help="override filters.max_age_hours for this run")
    p_run.add_argument("-v", "--verbose", action="store_true")

    p_check = sub.add_parser("check", help="try each board once and print counts and matches")
    p_check.add_argument("companies", nargs="?", default="companies.csv")
    p_check.add_argument("--config", default="config.yaml")

    p_detect = sub.add_parser("detect", help="turn careers-page URLs into companies.csv rows")
    p_detect.add_argument("urls", nargs="+")

    args = parser.parse_args(argv)

    if args.cmd == "detect":
        return detect_mod.main(args.urls)

    logging.basicConfig(level=logging.DEBUG if getattr(args, "verbose", False) else logging.INFO, format="%(levelname)s %(message)s")
    settings = load_settings(args.config)
    if args.cmd == "check":
        return check(load_companies(args.companies), settings)
    if args.max_age_hours:
        settings.filters.max_age_hours = args.max_age_hours
    companies = load_companies(args.companies)
    store = SeenStore(args.db)
    try:
        s = run(companies, settings, store, dry_run=args.dry_run, seed=args.seed, feed_path=args.feed)
    finally:
        store.close()
    logging.info(
        "Done: %d fetched, %d new, %d matched, %d alerted, %d added to feed, %d boards failed%s",
        s.fetched, s.new, s.matched, s.alerted, s.feed_added, s.failed_companies, " (seed run)" if s.seeded else "",
    )
    # Fail the scheduled job only if every board failed, so you notice a real outage.
    enabled = sum(c.enabled for c in companies)
    return 1 if enabled and s.failed_companies == enabled else 0


def check(companies, settings) -> int:
    """Fetch each board once and print how many jobs it returned and which ones match."""
    from job_alert import filters
    from job_alert.fetchers import fetch_company, make_session
    from job_alert.fit import fit_score

    from job_alert.pipeline import fetch_workday_serially

    session = make_session()
    others = [c for c in companies if c.ats != "workday"]
    results = [(c, _try(fetch_company, c, session, settings)) for c in others]
    results += fetch_workday_serially([c for c in companies if c.ats == "workday"], settings)
    failed = 0
    for c, jobs in results:
        if isinstance(jobs, Exception):
            failed += 1
            print(f"FAIL {c.name:24} {c.ats:10} {str(jobs)[:160]}")
            continue
        for j in jobs:
            j.fit = fit_score(j, settings.fit, settings.filters.locations)
        title_hits = [j for j in jobs if filters.title_ok(j, settings.filters) and filters.location_ok(j, settings.filters)]
        print(f"OK   {c.name:24} {c.ats:10} {len(jobs):4} jobs, {len(title_hits):3} title+place matches")
        for j in title_hits[:8]:
            print(f"       [{j.fit}] {j.title} | {j.location}{' (remote)' if j.remote else ''} | {j.posted_at:%Y-%m-%d}" if j.posted_at
                  else f"       [{j.fit}] {j.title} | {j.location}")
    print(f"{len(companies) - failed} of {len(companies)} boards answered")
    return 0


def _try(fn, *args):
    try:
        return fn(*args)
    except Exception as exc:
        return exc
