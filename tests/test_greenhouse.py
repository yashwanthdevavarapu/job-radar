"""Greenhouse adapter: the whole-board fetch, the India filter, and the
double-escaped descriptions. No network."""

import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from unittest import mock

from src.matching.experience import parse_experience
from src.models import CompanyConfig
from src.profile import load_profile
from src.sources.greenhouse import GreenhouseSource, _to_text

PASSED, FAILED = [], []


def check(name, cond):
    (PASSED if cond else FAILED).append(name)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")


def config(**kw):
    base = dict(
        name="NKSecurities", adapter="greenhouse", base_url="",
        filters={"location": "India"},
        extra={"board": "nksecuritiesresearch"},
    )
    base.update(kw)
    return CompanyConfig(**base)


def listing(locations, total=None):
    """A board listing shaped like the real no-content response."""
    jobs = [
        {"id": 4811652100 + i,
         "internal_job_id": 4443488100 + i,
         "title": f"Software Developer {i}",
         "location": {"name": loc},
         "absolute_url": f"https://job-boards.eu.greenhouse.io/x/jobs/{4811652100 + i}",
         "requisition_id": str(80 + i),
         "first_published": "2026-03-16T07:47:58-04:00",
         "updated_at": "2026-10-27T01:38:49-04:00"}
        for i, loc in enumerate(locations)
    ]
    return {"jobs": jobs, "meta": {"total": total if total is not None else len(jobs)}}


# --- the whole board arrives in one request -------------------------------

def test_one_request_for_the_whole_board():
    calls = []

    def fake(url, params, headers=None, **kw):
        calls.append(url)
        return listing(["Mumbai, India"] * 40)

    with mock.patch("src.sources.greenhouse.get_json", fake):
        jobs = GreenhouseSource(config()).fetch()
    check("exactly one request", len(calls) == 1)
    check("no page or offset parameter is sent", params_free(calls[0]))
    check("every job on the board is returned", len(jobs) == 40)


def params_free(url):
    return "?" not in url and "start" not in url


def test_a_truncated_board_is_reported_not_swallowed():
    """If Greenhouse ever starts paginating, we want a warning, not silence."""
    with mock.patch("src.sources.greenhouse.get_json",
                    lambda *a, **k: listing(["Mumbai, India"] * 10, total=751)):
        with mock.patch("src.sources.greenhouse.logger") as log:
            jobs = GreenhouseSource(config()).fetch()
    check("the 10 we did get are still returned", len(jobs) == 10)
    check("the mismatch is logged as a warning", log.warning.called)


# --- the India filter -----------------------------------------------------

def test_india_filter_against_real_location_strings():
    src = GreenhouseSource(config())
    keep = [
        "Mumbai, India", "India", "Gurugram, Haryana, India", "Bengaluru, India",
        "Gurgaon", "GIFT City", "Gift City", "Gandhinagar", "Bangalore",
        "Hyderabad", "Chennai", "New Delhi", "Noida, Uttar Pradesh, India",
        "Gurugram/Gandhinagar/Singapore", "Sydney or Mumbai",
        "Mumbai, Hong Kong or London",
    ]
    drop = ["New York, United States", "London", "Singapore", "Remote",
            "Multiple Locations", "Hong Kong, Hong Kong"]
    check("real India strings all kept", all(src._in_scope(x) for x in keep))
    check("non-India strings all dropped", not any(src._in_scope(x) for x in drop))


def test_indiana_is_not_india():
    """A bare substring match would make Indianapolis an Indian city."""
    src = GreenhouseSource(config())
    check("Indianapolis excluded", not src._in_scope("Indianapolis, Indiana, United States"))
    check("Indiana excluded", not src._in_scope("Indiana, US"))
    check("but India itself still matches", src._in_scope("Pune, India"))


def test_multi_city_posting_with_an_indian_office_is_kept():
    """Squarepoint advertises one requisition across several offices, and
    Bangalore is genuinely one of the choices on it."""
    src = GreenhouseSource(config())
    check("multi-city including Bangalore kept",
          src._in_scope("London, Montreal, Warsaw, Hong Kong, Singapore, Madrid, Bangalore"))
    check("the same shape without an Indian office dropped",
          not src._in_scope("London, Montreal, Warsaw, Hong Kong, Singapore, Madrid"))


def test_filter_drops_out_of_scope_jobs_from_fetch():
    with mock.patch("src.sources.greenhouse.get_json",
                    lambda *a, **k: listing(
                        ["Mumbai, India", "New York, United States",
                         "Bangalore", "Indianapolis, Indiana, United States"])):
        jobs = GreenhouseSource(config()).fetch()
    check("only the Indian rows survive", len(jobs) == 2)
    check("and they are the right two",
          sorted(j.location for j in jobs) == ["Bangalore", "Mumbai, India"])


def test_a_plain_city_name_works_as_a_filter():
    """`location: India` is a named set; anything else is one literal token."""
    src = GreenhouseSource(config(filters={"location": "Mumbai"}))
    check("the named city matches", src._in_scope("Mumbai, India"))
    check("other Indian cities do not", not src._in_scope("Bengaluru, India"))


def test_no_filter_means_no_filter():
    src = GreenhouseSource(config(filters={}))
    check("everything passes when no location is configured",
          src._in_scope("Reykjavik") and src._in_scope(""))


def test_a_missing_board_slug_fails_loudly():
    try:
        GreenhouseSource(config(extra={}))
    except ValueError as exc:
        check("the error names the missing key", "board" in str(exc))
    else:
        check("the error names the missing key", False)


# --- descriptions ---------------------------------------------------------

ESCAPED = (
    "&lt;p&gt;NK Securities Research is a leading financial firm.&lt;/p&gt;\n"
    "&lt;h4&gt;Role Overview&lt;/h4&gt;\n"
    "&lt;p&gt;We&amp;rsquo;re looking for engineers who can take AI work "
    "beyond experiments.&lt;/p&gt;\n"
    "&lt;ul&gt;&lt;li&gt;Experience deploying AI systems in production "
    "(1&amp;ndash;5 years is typical)&lt;/li&gt;&lt;/ul&gt;"
)


def test_escaped_markup_is_unescaped_before_it_is_stripped():
    """The content field is HTML escaped a second time. Strip first and every
    tag survives into the text the experience parser reads."""
    out = _to_text(ESCAPED)
    check("no tags left behind", "<" not in out and "&lt;" not in out)
    check("the prose survives", "leading financial firm" in out)
    check("entities inside the markup resolve", "We’re looking" in out)


def test_the_experience_line_survives_the_flattening():
    out = _to_text(ESCAPED)
    exp = parse_experience(out)
    check("the en-dash range parses", exp.min_years == 1 and exp.max_years == 5)


def test_plain_html_still_flattens():
    """Defensive: a board that ever returns real markup must not break."""
    out = _to_text("<p>Hello</p><ul><li>2+ years required</li></ul>")
    check("plain markup flattens too", "<" not in out and "2+ years" in out)


def test_empty_description_is_not_a_crash():
    check("empty in, empty out", _to_text("") == "" and _to_text(None or "") == "")


# --- enrich ---------------------------------------------------------------

def one_job(**over):
    with mock.patch("src.sources.greenhouse.get_json",
                    lambda *a, **k: listing(["Gurugram, Haryana, India"])):
        return GreenhouseSource(config(**over)).fetch()[0]


def test_enrich_fills_the_description():
    src = GreenhouseSource(config())
    job = one_job()
    detail = {"content": ESCAPED + "&lt;p&gt;" + ("padding. " * 40) + "&lt;/p&gt;",
              "departments": [{"name": "2. Core Engineering"}]}
    with mock.patch("src.sources.greenhouse.get_json", lambda *a, **k: detail):
        src.enrich(job)
    check("description is set", len(job.description) > 200)
    check("detail_fetched is flagged", job.detail_fetched)
    check("the department's display number is stripped",
          job.department == "Core Engineering")


def test_enrich_requests_the_job_by_id():
    src = GreenhouseSource(config())
    job = one_job()
    seen = {}

    def fake(url, params, headers=None, **kw):
        seen["url"] = url
        return {"content": "x" * 500}

    with mock.patch("src.sources.greenhouse.get_json", fake):
        src.enrich(job)
    check("the detail URL ends in the job id", seen["url"].endswith(f"/jobs/{job.job_id}"))


def test_enrich_survives_a_bad_response():
    src = GreenhouseSource(config())
    job = one_job()

    def boom(*a, **k):
        raise RuntimeError("502")

    with mock.patch("src.sources.greenhouse.get_json", boom):
        src.enrich(job)
    check("a failed enrich leaves the job intact, undescribed",
          job.description == "" and not job.detail_fetched)


def test_fetch_details_false_skips_the_request():
    src = GreenhouseSource(config(fetch_details=False))
    job = one_job(fetch_details=False)
    calls = []
    with mock.patch("src.sources.greenhouse.get_json",
                    lambda *a, **k: calls.append(1) or {"content": "x" * 500}):
        src.enrich(job)
    check("no detail request is made", not calls)


def test_a_thin_description_is_not_accepted():
    """Better no description - which reads as UNKNOWN - than a teaser the
    experience parser would read as fact."""
    src = GreenhouseSource(config())
    job = one_job()
    with mock.patch("src.sources.greenhouse.get_json",
                    lambda *a, **k: {"content": "&lt;p&gt;Apply now&lt;/p&gt;"}):
        src.enrich(job)
    check("a 9-character JD is rejected", not job.detail_fetched)


# --- the job record -------------------------------------------------------

def test_job_fields_come_from_the_listing():
    job = one_job()
    check("job_id is the board's post id", job.job_id == "4811652100")
    check("apply_url is the board's own link",
          job.apply_url.startswith("https://job-boards.eu.greenhouse.io/"))
    check("posted_date is the date part of first_published",
          job.posted_date == "2026-03-16")
    check("country is read off the location", job.country == "India")
    check("source is tagged", job.source == "greenhouse")
    check("the key is stable", job.key == "nksecurities:4811652100")


def test_a_job_with_no_title_or_id_is_dropped():
    bad = {"jobs": [{"id": 1, "title": "", "location": {"name": "India"}},
                    {"id": "", "title": "Dev", "location": {"name": "India"}},
                    {"id": 3, "title": "Dev", "location": {"name": "India"}}],
           "meta": {"total": 3}}
    with mock.patch("src.sources.greenhouse.get_json", lambda *a, **k: bad):
        jobs = GreenhouseSource(config()).fetch()
    check("only the complete record survives", len(jobs) == 1)


# --- the want-list these companies inherit --------------------------------

def test_the_ai_titles_the_old_want_list_missed():
    p = load_profile()
    check("AI/ML Researcher is now wanted", p.wants_title("AI/ML Researcher"))
    check("AI Engineer still wanted", p.wants_title("AI Engineer"))
    check("Machine Learning Researcher still wanted",
          p.wants_title("Machine Learning Researcher"))
    check("an XML role is still not an ML role",
          not p.wants_title("XML Integration Specialist"))


def test_whitespace_in_a_title_cannot_hide_a_job():
    """WorldQuant posts "Data  Scientist" with two spaces. A substring match
    never saw it, and nothing in the logs would ever have said why."""
    p = load_profile()
    check("a double space is normalised away", p.wants_title("Data  Scientist"))
    check("so is a tab", p.wants_title("Software\tEngineer"))
    check("and leading and trailing space", p.wants_title("  Data Engineer  "))
    check("the avoid-list is normalised too",
          p.avoids_title("Technical  Support Engineer") == "technical support")


def test_the_profile_accepts_indian_cities_named_without_the_country():
    """The adapter filters to India, and then this gate used to throw some of
    it back: "Gurugram, Haryana, India" passed on the word India, but Tower
    Research writes a bare "Gurgaon" and its whole board was rejected as
    "outside your preferences"."""
    p = load_profile()
    for loc in ["Gurgaon", "Gurugram, Haryana, India", "New Delhi", "Mumbai",
                "GIFT City", "Gift City", "Gurugram/Gandhinagar/Singapore",
                "Sydney or Mumbai", "Bengaluru, KA, India",
                "London, Montreal, Bangalore", "Noida, Uttar Pradesh, India"]:
        check(f"{loc} is acceptable", p.location_ok(loc, ""))
    for loc in ["London", "New York, United States", "Singapore",
                "Hong Kong, Hong Kong", "Multiple Locations"]:
        check(f"{loc} is not", not p.location_ok(loc, ""))


def test_indianapolis_is_not_an_indian_city_here_either():
    """`countries: [India]` is a substring match, and "Indianapolis" contains
    it. The adapters catch this first, but this is the backstop."""
    p = load_profile()
    check("Indianapolis rejected", not p.location_ok("Indianapolis, Indiana, United States", ""))
    check("Indiana rejected", not p.location_ok("Indiana", "US"))
    check("India itself still accepted", p.location_ok("Pune, India", "India"))


def test_the_titles_the_trading_boards_exposed():
    """Each of these is a real engineering job that no term happened to spell
    until all 141 India roles were listed and read."""
    p = load_profile()
    for title in ["Observability Engineer", "SDLC Engineer",
                  "Cloud Computing Engineer", "HPC Operations Engineer",
                  "Platform as a Service Engineer", "Reliability Engineer II",
                  "Site Reliablity Engineer", "Desk Quant Analyst",
                  "Junior Quant Researcher", "Quantitative Trader"]:
        check(f"{title} is wanted", p.wants_title(title))
    for title in ["Travel Expense Administrator", "Talent Acquisition Analyst",
                  "Quantum Measurement Engineer", "Quantity Surveyor",
                  "University Recruiter"]:
        check(f"{title} is not", not p.wants_title(title))


for fn in [
    test_one_request_for_the_whole_board,
    test_a_truncated_board_is_reported_not_swallowed,
    test_india_filter_against_real_location_strings,
    test_indiana_is_not_india,
    test_multi_city_posting_with_an_indian_office_is_kept,
    test_filter_drops_out_of_scope_jobs_from_fetch,
    test_a_plain_city_name_works_as_a_filter,
    test_no_filter_means_no_filter,
    test_a_missing_board_slug_fails_loudly,
    test_escaped_markup_is_unescaped_before_it_is_stripped,
    test_the_experience_line_survives_the_flattening,
    test_plain_html_still_flattens,
    test_empty_description_is_not_a_crash,
    test_enrich_fills_the_description,
    test_enrich_requests_the_job_by_id,
    test_enrich_survives_a_bad_response,
    test_fetch_details_false_skips_the_request,
    test_a_thin_description_is_not_accepted,
    test_job_fields_come_from_the_listing,
    test_a_job_with_no_title_or_id_is_dropped,
    test_the_ai_titles_the_old_want_list_missed,
    test_whitespace_in_a_title_cannot_hide_a_job,
    test_the_profile_accepts_indian_cities_named_without_the_country,
    test_indianapolis_is_not_an_indian_city_here_either,
    test_the_titles_the_trading_boards_exposed,
]:
    print(f"\n{fn.__name__}")
    fn()

print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
sys.exit(1 if FAILED else 0)
