"""End-to-end run with the network faked out: seed first, then only new matches alert."""

import json
from datetime import datetime, timedelta, timezone

from job_alert import pipeline
from job_alert.models import Company, Job
from job_alert.store import SeenStore


def _job(i, title="Financial Analyst", location="Minneapolis, MN"):
    return Job(
        source="lever", company="Acme", external_id=str(i), title=title, location=location,
        url=f"https://jobs.lever.co/acme/{i}", posted_at=datetime.now(timezone.utc),
    )


def test_seed_then_alert_only_new(tmp_path, settings, monkeypatch, capsys):
    board = [_job(1), _job(2, title="Software Engineer")]
    monkeypatch.setattr(pipeline, "fetch_all", lambda companies, s: (list(board), 0))
    store = SeenStore(tmp_path / "seen.db", database_url="")
    companies = [Company("Acme", "lever", "acme")]

    first = pipeline.run(companies, settings, store)
    assert first.seeded and first.alerted == 0 and store.count() == 2

    board.extend([_job(3), _job(4, location="Paris, France")])
    second = pipeline.run(companies, settings, store)
    assert (second.new, second.matched, second.alerted) == (2, 1, 1)
    assert "https://jobs.lever.co/acme/3" in capsys.readouterr().out

    third = pipeline.run(companies, settings, store)
    assert third.new == 0 and third.alerted == 0
    store.close()


def test_dry_run_saves_nothing(tmp_path, settings, monkeypatch):
    monkeypatch.setattr(pipeline, "fetch_all", lambda companies, s: ([_job(1)], 0))
    store = SeenStore(tmp_path / "seen.db", database_url="")
    summary = pipeline.run([Company("Acme", "lever", "acme")], settings, store, dry_run=True, seed=False)
    assert summary.alerted == 1 and store.count() == 0
    store.close()


def test_board_that_failed_during_seed_alerts_only_fresh_jobs_later(tmp_path, settings, monkeypatch, capsys):
    """A board that was down on the seed run alerts on its fresh matches once it answers;
    the freshness filter keeps its old backlog out."""
    now = datetime.now(timezone.utc)
    acme = [_job(1)]
    beta_board = [
        Job(source="workday", company="Beta", external_id="B-new", title="Financial Analyst",
            location="Minneapolis, MN", url="https://beta.example/new", posted_at=now),
        Job(source="workday", company="Beta", external_id="B-old", title="Financial Analyst",
            location="Minneapolis, MN", url="https://beta.example/old", posted_at=now - timedelta(days=30)),
    ]
    results = {"beta_up": False}
    monkeypatch.setattr(
        pipeline, "fetch_all",
        lambda companies, s: (list(acme) + (list(beta_board) if results["beta_up"] else []), 0 if results["beta_up"] else 1),
    )
    store = SeenStore(tmp_path / "seen.db", database_url="")
    companies = [Company("Acme", "lever", "acme"), Company("Beta", "workday", "https://beta.wd1.myworkdayjobs.com/x")]

    assert pipeline.run(companies, settings, store).seeded  # Beta failed here

    results["beta_up"] = True
    second = pipeline.run(companies, settings, store)
    assert (second.new, second.matched, second.alerted) == (2, 1, 1)
    out = capsys.readouterr().out
    assert "beta.example/new" in out and "beta.example/old" not in out
    store.close()


def test_feed_gets_fresh_good_fit_matches_once(tmp_path, settings, monkeypatch):
    now = datetime.now(timezone.utc)
    board = [
        _job(1, title="Senior Financial Analyst"),
        _job(2, title="Data Analyst", location="Remote"),
        _job(3, title="Software Engineer"),
        Job(source="lever", company="Acme", external_id="4", title="FP&A Analyst", location="Minneapolis, MN",
            url="https://jobs.lever.co/acme/4", posted_at=now - timedelta(days=20)),
    ]
    board[1].remote = True
    monkeypatch.setattr(pipeline, "fetch_all", lambda companies, s: (list(board), 0))
    store = SeenStore(tmp_path / "seen.db", database_url="")
    feed_path = tmp_path / "feed" / "jobs.json"
    companies = [Company("Acme", "lever", "acme")]

    first = pipeline.run(companies, settings, store, feed_path=str(feed_path))
    assert first.seeded and first.feed_added == 2  # the feed fills even on a seed run
    data = json.loads(feed_path.read_text())
    titles = [j["title"] for j in data["jobs"]]
    assert set(titles) == {"Senior Financial Analyst", "Data Analyst"}
    assert data["jobs"][0]["fit"] >= 6 and data["jobs"][0]["url"].startswith("https://")

    second = pipeline.run(companies, settings, store, feed_path=str(feed_path))
    assert second.feed_added == 0
    assert len(json.loads(feed_path.read_text())["jobs"]) == 2
    store.close()
