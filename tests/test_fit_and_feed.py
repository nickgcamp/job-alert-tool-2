import json
from datetime import datetime, timedelta, timezone

import pytest

from job_alert import feed, filters
from job_alert.fit import fit_score
from job_alert.models import Job

NOW = datetime(2026, 11, 30, 18, 0, tzinfo=timezone.utc)


def job(title, location="Minneapolis, MN", i="1"):
    return Job(source="test", company="Acme", external_id=i, title=title, location=location,
               url=f"https://example.com/{i}", posted_at=NOW)


@pytest.mark.parametrize(
    "title,location,expected",
    [
        ("Senior Financial Analyst", "Minneapolis, MN", 9),
        ("FP&A Analyst", "Remote", 8),
        ("Business Intelligence Analyst", "Eden Prairie, MN", 9),
        ("Data Analyst", "Remote", 7),
        ("Senior Analyst, Analytics & Insights", "Minneapolis, MN", 8),
        ("Business Analyst", "Remote", 6),
        ("FP&A Manager", "Remote", 7),
        ("Lead Business Analyst", "Austin, TX", 5),
    ],
)
def test_fit_scores(settings, title, location, expected):
    assert fit_score(job(title, location), settings.fit, settings.filters.locations) == expected


@pytest.mark.parametrize(
    "title",
    ["Pricing Analyst", "BI Analyst II", "Data Analyst (SQL)", "Business Analyst", "Reporting Analyst",
     "Decision Support Analyst", "Sr. Analyst, Reporting & Data Management", "Senior Analyst, Analytics & Insights",
     "Financial Analyst - Pricing"],
)
def test_wider_target_titles_match(settings, title):
    assert filters.title_ok(job(title), settings.filters)


@pytest.mark.parametrize(
    "title",
    ["Data Engineer", "Senior Data Scientist", "Staff Accountant", "Tax Analyst", "IT Security Analyst",
     "Financial Analyst Development Program (2027)", "Marketing Operations Analyst", "Director, Business Intelligence",
     "Credit Analyst", "Mechanical Analyst"],
)
def test_wider_rejects(settings, title):
    assert not filters.title_ok(job(title), settings.filters)


@pytest.mark.parametrize(
    "text,expected",
    [
        ("The pay range is $72,000 - $95,000 per year.", "$72,000 - $95,000"),
        ("Base salary: $80,000.00 to $100,000.00", "$80,000.00 - $100,000.00"),
        ("Pay: $85K–$110K", "$85K - $110K"),
        ("Hourly: $30.00 - $38.00 per hour", "$30.00 - $38.00 per hour"),
        ("Competitive pay and benefits", None),
    ],
)
def test_find_salary(text, expected):
    assert feed.find_salary(text) == expected


def test_feed_rolls_and_dedupes(tmp_path):
    path = tmp_path / "jobs.json"
    a, b = job("Financial Analyst", i="a"), job("Data Analyst", i="b")
    a.fit, b.fit = 8, 7
    assert feed.update_feed(path, [a], now=NOW - timedelta(days=1)) == 1
    assert feed.update_feed(path, [a, b], now=NOW) == 1  # a is already in the feed
    data = json.loads(path.read_text())
    assert [j["title"] for j in data["jobs"]] == ["Data Analyst", "Financial Analyst"]  # newest first
    assert data["updated_at"].startswith("2026-11-30")
    assert feed.keys_in(path) == {a.key, b.key}

    assert feed.update_feed(path, [], now=NOW + timedelta(days=20)) == 0
    assert json.loads(path.read_text())["jobs"] == []  # both fell out of the 14-day window
