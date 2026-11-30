"""Temporary: check candidate boards and Workday result ordering."""
import sys, time, json
from collections import Counter
from job_alert.config import load_companies, load_settings
from job_alert.fetchers import make_session, fetch_company, workday
from job_alert import filters

settings = load_settings("config.yaml")
session = make_session()
# Workday ordering check
site = workday.parse_site("https://target.wd5.myworkdayjobs.com/targetcareers")
for term in ["analyst", ""]:
    for page in range(2):
        body = {"appliedFacets": {}, "limit": 20, "offset": page*20, "searchText": term}
        r = session.post(site.api, json=body, headers=workday._headers(site, **{"Content-Type": "application/json"}), timeout=30)
        p = r.json()
        print("TARGET", repr(term), "page", page, "total", p.get("total"), [j.get("postedOn") for j in p.get("jobPostings", [])])
        print("  facets:", [f.get("facetParameter") for f in p.get("facets", [])])
        time.sleep(3)
    body = {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": term, "sortBy": "postedOn"}
