"""Offline tests. Run with: python -m unittest -v"""
import json
import tempfile
import unittest
from pathlib import Path

import yaml

from offlist import run as runner
from offlist import sources
from offlist.filters import office_title, LocationMatcher, RoleMatcher, extract_pay, html_to_text, min_years, tools_mentioned

CFG = Path(__file__).resolve().parent.parent / "config"
ROLES = RoleMatcher(yaml.safe_load((CFG / "roles.yaml").read_text()))
PLACES = LocationMatcher(yaml.safe_load((CFG / "locations.yaml").read_text()))


class TestTitles(unittest.TestCase):
    def test_hidden_roles_match(self):
        cases = {
            "Sales Operations Analyst": "revops",
            "Revenue Operations Associate": "revops",
            "Salesforce Administrator": "systems",
            "Business Systems Analyst": "systems",
            "Implementation Specialist, Restaurant Systems": "implementation",
            "Customer Success Associate": "success",
            "Technical Support Representative": "success",
            "Operations Analyst": "analyst",
            "Management Trainee": "programs",
            "Leadership Development Program Associate": "programs",
        }
        for title, fam in cases.items():
            self.assertEqual(ROLES.family(title), fam, title)

    def test_senior_and_unrelated_dropped(self):
        for title in ["Senior Sales Operations Analyst", "Sr. Business Analyst",
                      "Sales Operations Manager", "Software Engineer", "Data Analyst II",
                      "Implementation Lead", "Customer Success Intern", "Marketing Manager",
                      "Product Owner, Agile - Sales Enablement / Salesforce",
                      "Barista", "Outside Sales Representative Trainee - Atlanta, GA",
                      "Sales Rotational Development Associate", "Account Executive",
                      "Business Development Representative", "Inside Sales Specialist"]:
            self.assertIsNone(ROLES.family(title), title)

    def test_sales_ops_survives_sales_filter(self):
        self.assertEqual(ROLES.family("Sales Operations Analyst"), "revops")
        self.assertEqual(ROLES.family("Sales Support Specialist"), "revops")
        self.assertEqual(ROLES.family("Sales Enablement Coordinator"), "revops")

    def test_leadership_is_not_lead(self):
        self.assertEqual(ROLES.family("Leadership Development Program"), "programs")


class TestPlaces(unittest.TestCase):
    def test_regions(self):
        self.assertEqual(PLACES.region("Kennesaw, GA"), "atl")
        self.assertEqual(PLACES.region("Alpharetta, Georgia"), "atl")
        self.assertEqual(PLACES.region("Augusta, GA"), "aug")
        self.assertEqual(PLACES.region("Savannah, GA"), "ga")
        self.assertEqual(PLACES.region("Remote - United States"), "remote")
        self.assertEqual(PLACES.region("Anywhere", remote_flag=True), "remote")

    def test_out_of_area(self):
        self.assertIsNone(PLACES.region("Chicago, IL"))
        self.assertIsNone(PLACES.region("Remote - Canada", remote_flag=True))
        self.assertIsNone(PLACES.region("London, United Kingdom"))


class TestText(unittest.TestCase):
    def test_years(self):
        self.assertEqual(min_years("Requires 3+ years of experience in SaaS"), 3)
        self.assertEqual(min_years("1-3 years of relevant experience"), 1)
        self.assertEqual(min_years("Two years of experience preferred"), 2)
        self.assertIsNone(min_years("Founded 25 years ago. Great team."))
        self.assertIsNone(min_years(""))
        self.assertEqual(min_years("0-3 years of relevant experience"), 0)

    def test_any_experience_ask_ranks_low(self):
        base = {"entry": True, "family": "analyst", "tools": [], "first_seen": "2026-11-22", "ats": "greenhouse"}
        none_asked = runner.fit_score(dict(base, min_years=0), 0)
        one_year = runner.fit_score(dict(base, min_years=1), 0)
        self.assertGreaterEqual(none_asked - one_year, 50)

    def test_pay(self):
        self.assertEqual(extract_pay("Pay: $60,000 - $72,000 per year."), "$60,000 - $72,000 per year")
        self.assertEqual(extract_pay("Starting at $55K a year"), "$55K a year")
        self.assertIsNone(extract_pay("Get a $5 coffee card"))
        self.assertEqual(extract_pay("$22.50 per hour"), "$22.50 per hour")

    def test_tools(self):
        self.assertEqual(tools_mentioned("Advanced SQL and Tableau; Excel"), ["SQL", "Tableau"])
        self.assertEqual(tools_mentioned("Experience with PostgreSQL and Power BI"), ["SQL", "Power BI"])
        self.assertEqual(tools_mentioned("Strong Excel skills"), [])

    def test_html(self):
        self.assertEqual(html_to_text("&lt;p&gt;Hi &amp;amp; bye&lt;/p&gt;"), "Hi & bye")


class TestLinks(unittest.TestCase):
    def test_detect(self):
        self.assertEqual(sources.detect_from_url("https://job-boards.greenhouse.io/salesloft"), ("greenhouse", "salesloft"))
        self.assertEqual(sources.detect_from_url("https://boards.greenhouse.io/salesloft/jobs/123"), ("greenhouse", "salesloft"))
        self.assertEqual(sources.detect_from_url("https://jobs.lever.co/calendly/abc"), ("lever", "calendly"))
        self.assertEqual(sources.detect_from_url("https://jobs.ashbyhq.com/ramp"), ("ashby", "ramp"))
        self.assertEqual(sources.detect_from_url("https://homedepot.wd5.myworkdayjobs.com/en-US/CareerDepot/job/x")[0], "workday")
        self.assertEqual(sources.parse_workday_url("https://homedepot.wd5.myworkdayjobs.com/en-US/CareerDepot/job/x"),
                         ("homedepot", "wd5", "CareerDepot"))
        self.assertEqual(sources.detect_from_url("https://example.com/careers"), (None, None))


class TestPipeline(unittest.TestCase):
    def test_dry_run_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            cos = [{"name": n} for n in ("Fixture GH", "Fixture Lever", "Fixture Ashby")]
            jobs, statuses = runner.run(fetch=runner._fixture_fetch, today="2026-11-21",
                                        companies=cos, out_dir=Path(tmp))
            titles = {j["title"] for j in jobs}
            self.assertEqual(titles, {"Sales Operations Analyst", "Implementation Specialist",
                                      "Business Systems Analyst", "Management Trainee",
                                      "Revenue Operations Associate"})
            by = {j["title"]: j for j in jobs}
            self.assertEqual(by["Implementation Specialist"]["min_years"], 3)
            self.assertEqual(by["Sales Operations Analyst"]["min_years"], 0)
            self.assertEqual(by["Business Systems Analyst"]["pay"], "$65,000 - $75,000")
            self.assertEqual(by["Revenue Operations Associate"]["region"], "remote")
            self.assertEqual(by["Management Trainee"]["region"], "aug")
            data = json.loads((Path(tmp) / "jobs.json").read_text())
            self.assertEqual(len(data["jobs"]), 5)
            # second run keeps the original first_seen date
            jobs2, _ = runner.run(fetch=runner._fixture_fetch, today="2026-11-25",
                                  companies=cos, out_dir=Path(tmp))
            self.assertTrue(all(j["first_seen"] == "2026-11-21" for j in jobs2))


class TestDiscovery(unittest.TestCase):
    def test_feeds_and_other_family(self):
        fx = Path(__file__).parent / "fixtures"
        muse = sources.parse_muse(json.loads((fx / "muse.json").read_text()))
        adz = sources.parse_adzuna(json.loads((fx / "adzuna.json").read_text()))
        self.assertEqual(adz[0]["title"], "Junior Operations Coordinator")
        self.assertEqual(adz[0]["pay"], "$45,000")
        feeds = lambda: ([{"name": "The Muse (search)", "ats": "themuse", "ok": True,
                           "fetched": 3, "error": None, "feed": True}], muse + adz)
        with tempfile.TemporaryDirectory() as tmp:
            cos = [{"name": n} for n in ("Fixture GH", "Fixture Lever", "Fixture Ashby")]
            jobs, st = runner.run(fetch=runner._fixture_fetch, today="2026-11-22",
                                  companies=cos, out_dir=Path(tmp), feeds=feeds)
            by = {j["title"]: j for j in jobs}
            # odd title kept because the posting says it's for new grads
            self.assertEqual(by["Claims Processor"]["family"], "other")
            self.assertTrue(by["Claims Processor"]["entry"])
            self.assertNotIn("Barista", by)
            self.assertEqual(by["Junior Operations Coordinator"]["region"], "atl")
            # the feed copy of a job the company site already listed is dropped
            self.assertEqual(sum(1 for j in jobs if j["title"] == "Implementation Specialist"), 1)
            self.assertEqual(by["Implementation Specialist"]["ats"], "greenhouse")
            # best fits come first
            scores = [j["score"] for j in jobs]
            self.assertEqual(scores, sorted(scores, reverse=True))
            self.assertLess(by["Implementation Specialist"]["score"], by["Sales Operations Analyst"]["score"])
            disc = json.loads((Path(tmp) / "discovered.json").read_text())
            self.assertIn("Acme Freight Co", disc)
            self.assertEqual(disc["Acme Freight Co"]["slugs"][0], "acmefreight")
            self.assertEqual(st[-1]["matched"], 2)

    def test_other_skips_trade_jobs(self):
        from offlist.filters import office_title, entry_signal
        for t in ["Auto Body Repair Technician", "Logistics Associate - 2nd Shift",
                  "Warehouse Associate", "Brake and Tire Technician"]:
            self.assertFalse(office_title(t), t)
        for t in ["Fraud Specialist I", "Claims Processor", "Logistics Coordinator"]:
            self.assertTrue(office_title(t), t)
        self.assertFalse(entry_signal("Logistics Coordinator", "Paid training provided", strong_only=True))
        self.assertTrue(entry_signal("Logistics Coordinator", "Great for recent graduates", strong_only=True))

    def test_slug_guesses(self):
        self.assertEqual(sources.slug_guesses("Flock Safety, Inc."), ["flocksafety", "flock-safety", "flock"])
        self.assertEqual(sources.slug_guesses("The Home Depot"), ["homedepot", "home-depot"])

    def test_push_run_keeps_last_adzuna_jobs(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            row = {"id": "a1", "title": "Junior Data Analyst", "company": "Mindray", "family": "analyst",
                   "region": "atl", "location": "Atlanta", "remote": False, "url": "https://x/1",
                   "ats": "adzuna", "posted": None, "posted_text": None, "first_seen": "2026-11-20",
                   "min_years": None, "pay": None, "tools": [], "entry": True, "score": 0}
            bad = dict(row, id="a2", title="Associate Counsel", url="https://x/2")
            (d / "jobs.json").write_text(json.dumps({"jobs": [row, bad]}))
            runner.run(fetch=lambda e: ({"name": e["name"], "ok": True, "ats": "x"}, []),
                       today="2026-11-22", companies=[{"name": "Acme"}], out_dir=d, keep_adzuna=True)
            jobs = json.loads((d / "jobs.json").read_text())["jobs"]
            self.assertEqual([j["id"] for j in jobs], ["a1"])
            self.assertGreater(jobs[0]["score"], 0)
            company_site = runner.fit_score(dict(row, ats="greenhouse"), 0)
            self.assertLess(runner.fit_score(row, 0), company_site)

    def test_deployment_roles_show_anywhere_in_us(self):
        roles = RoleMatcher(runner.load_yaml("roles.yaml"))
        places = LocationMatcher(runner.load_yaml("locations.yaml"))
        self.assertEqual(roles.family("Deployment Strategist, New Grad"), "deployment")
        self.assertIsNone(roles.family("Lead Deployment Strategist"))
        base = {"description": "", "remote": False, "company": "X", "url": "u"}
        jobs = [dict(base, title="Deployment Strategist", location="New York, NY"),
                dict(base, title="Deployment Strategist", location="London, United Kingdom"),
                dict(base, title="Business Analyst", location="New York, NY"),
                dict(base, title="Deployment Strategist", location="Seoul, South Korea"),
                dict(base, title="Deployment Strategist - Japan Forward Deployed", location="Washington, D.C."),
                dict(base, title="Implementation Strategist", location="Hybrid Paris")]
        kept = runner.select(jobs, roles, places)
        self.assertEqual([(j["title"], j["region"]) for j in kept], [("Deployment Strategist", "elsewhere")])

    def test_one_company_crashing_does_not_stop_the_run(self):
        import http.client
        from unittest import mock
        with mock.patch.object(runner.sources, "FETCHERS", {"greenhouse": mock.Mock(side_effect=http.client.IncompleteRead(b""))}):
            status, jobs = runner.fetch_company({"name": "Acme", "greenhouse": "acme"}, {}, [])
        self.assertFalse(status["ok"])
        self.assertIn("IncompleteRead", status["error"])
        self.assertEqual(jobs, [])

    def test_feed_company_cleanup(self):
        self.assertEqual(runner.company_key("The Home Depot"), runner.company_key("Home Depot"))
        self.assertEqual(runner.company_key("Ferguson Enterprises, LLC."), "ferguson enterprises")
        self.assertFalse(runner.worth_watching("Atlanta GA"))
        self.assertFalse(runner.worth_watching("Robert Half"))
        self.assertTrue(runner.worth_watching("Mindray North America"))
        roles = RoleMatcher(runner.load_yaml("roles.yaml"))
        self.assertTrue(roles.is_excluded("Associate Counsel, Product and Marketing"))
        self.assertTrue(roles.is_excluded("Security Operations Analyst Fixed Term"))
        self.assertFalse(office_title("Fabrication Associate - Entry Level"))


if __name__ == "__main__":
    unittest.main()


class TestMoreSystems(unittest.TestCase):
    """iCIMS, SuccessFactors, Oracle and Jibe careers sites."""

    def test_detect_new_links(self):
        d = sources.detect_from_url
        self.assertEqual(d("https://careers-acme.icims.com/jobs/search?ss=1")[0], "icims")
        self.assertEqual(d("https://eeho.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_45001/requisitions")[0], "oracle")
        self.assertEqual(d("https://acme.jobs2web.com/search/?q=")[0], "successfactors")
        self.assertEqual(d("https://jobs.newellbrands.com/job/Atlanta-Procurement-Analyst-Geor/1413934300/")[0], "successfactors")
        self.assertEqual(d("https://www.acme.com/careers")[0], None)

    def test_icims(self):
        page = '''<div class="row"><div class="title">
          <a href="https://careers-acme.icims.com/jobs/1234/business-analyst/job?in_iframe=1" class="iCIMS_Anchor" title="1234 - Business Analyst">
          <span class="sr-only field-label">Title</span><h3>Business Analyst</h3></a></div>
          <div class="header left"><span class="sr-only field-label">Job Locations</span>
          <span>US-GA-Atlanta</span></div>
          <a href="https://careers-acme.icims.com/jobs/1234/business-analyst/job?mode=apply">Apply</a></div>
          <div class="row"><a href="https://careers-acme.icims.com/jobs/99/ops-coordinator/job?in_iframe=1" title="99 - Ops Coordinator">
          <h3>Ops Coordinator</h3></a><span class="field-label">Job Locations</span> <span>US-Remote</span></div>'''
        jobs = sources.parse_icims(page, "https://careers-acme.icims.com")
        self.assertEqual([j["title"] for j in jobs], ["Business Analyst", "Ops Coordinator"])
        self.assertEqual(jobs[0]["location"], "US-GA-Atlanta")
        self.assertEqual(jobs[0]["url"], "https://careers-acme.icims.com/jobs/1234/business-analyst/job")
        self.assertTrue(jobs[1]["remote"])

    def test_successfactors(self):
        page = '''<table><tr class="data-row"><td class="colTitle"><span class="jobTitle hidden-phone">
          <a href="/job/Atlanta-Procurement-Analyst-Geor/1413934300/" class="jobTitle-link">Procurement Analyst</a></span>
          <div class="visible-phone"><a href="/job/Atlanta-Procurement-Analyst-Geor/1413934300/" class="jobTitle-link">Procurement Analyst</a></div></td>
          <td class="colLocation"><span class="jobLocation">Atlanta, GA, US</span></td>
          <td class="colDate"><span class="jobDate">Nov 20, 2026</span></td></tr>
          <tr class="data-row"><td><a href="/job/Remote-Data-Analyst/1400000001/" class="jobTitle-link">Data Analyst</a>
          <span class="jobLocation">Remote, US</span></td></tr></table>'''
        jobs = sources.parse_successfactors(page, "https://jobs.newellbrands.com")
        self.assertEqual([j["title"] for j in jobs], ["Procurement Analyst", "Data Analyst"])
        self.assertEqual(jobs[0]["location"], "Atlanta, GA, US")
        self.assertEqual(jobs[0]["url"], "https://jobs.newellbrands.com/job/Atlanta-Procurement-Analyst-Geor/1413934300/")
        self.assertEqual(jobs[0]["posted_text"], "Nov 20, 2026")

    def test_page_structured_data(self):
        page = '''<html><script type="application/ld+json">{"@context":"https://schema.org","@type":"JobPosting",
          "title":"Analyst","datePosted":"2026-11-20","description":"&lt;p&gt;Entry level. No experience required.&lt;/p&gt;"}</script></html>'''
        ld = sources.job_posting_ld(page)
        self.assertEqual(ld["datePosted"], "2026-11-20")
        self.assertIn("No experience required", html_to_text(ld["description"]))

    def test_oracle(self):
        payload = {"items": [{"TotalJobsCount": 1, "requisitionList": [{
            "Id": "555", "Title": "Junior Analyst", "PrimaryLocation": "Atlanta, GA, United States",
            "PostedDate": "2026-11-21", "ShortDescriptionStr": "<p>Great role</p>", "WorkplaceType": "Hybrid"}]}]}
        host = "https://eeho.fa.us2.oraclecloud.com"
        jobs = sources.parse_oracle(payload, host, "CX_1")
        self.assertEqual(jobs[0]["title"], "Junior Analyst")
        self.assertEqual(jobs[0]["url"], host + "/hcmUI/CandidateExperience/en/sites/CX_1/job/555")
        self.assertEqual(jobs[0]["posted"], "2026-11-21")
        self.assertIn("Id=%22555%22,siteNumber=CX_1", jobs[0]["_detail"])

    def test_jibe(self):
        payload = {"totalCount": 1, "jobs": [{"data": {
            "title": "Operations Analyst", "full_location": "Atlanta, GA", "slug": "4321",
            "posted_date": "2026-11-22T00:00:00+0000", "description": "<b>No experience needed</b>"}}]}
        jobs = sources.parse_jibe(payload, "https://careers.acme.com")
        self.assertEqual(jobs[0]["url"], "https://careers.acme.com/jobs/4321")
        self.assertEqual(jobs[0]["posted"], "2026-11-22")
        self.assertEqual(jobs[0]["description"], "No experience needed")

    def test_config_keys_resolve(self):
        e = {"name": "Acme", "successfactors": "https://jobs.acme.com"}
        self.assertEqual(runner.resolve(e, {}), ("successfactors", "https://jobs.acme.com"))
        e = {"name": "Acme", "jibe": "https://careers.acme.com"}
        self.assertEqual(runner.resolve(e, {})[0], "jibe")
