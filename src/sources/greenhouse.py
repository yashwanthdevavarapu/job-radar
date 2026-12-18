"""Greenhouse job boards (the HFT firms, and much of elite tech).

The public board API needs no key, no cookie and no token, and it differs
from Eightfold in three ways that shape this adapter:

  1. ONE request returns the entire board. There is no pagination and no
     page cap - verified against Databricks, where `meta.total` is 751 and
     all 751 come back in a single response. We still compare the two and
     warn on a mismatch, so if Greenhouse ever starts truncating we find
     out from a log line instead of from jobs silently going missing.

  2. `?content=true` would hand us every description in that same request,
     but it costs roughly ten times the bytes - Point72 is 1.4 MB with it
     and 143 KB without. Polling every five minutes, that is 2 GB a day to
     re-read descriptions we already judged. So we take the cheap listing
     and pull one description per genuinely new job, which is exactly the
     fetch/enrich split BaseSource was written for.

  3. There is NO location facet. Eightfold takes `location=India` server
     side; here the whole global board arrives and the filtering is ours
     to do. That matters more than it sounds: Point72 posts 199 jobs of
     which 42 are in India, so without this filter we would store and
     enrich 157 jobs that the verdict engine is only going to reject on
     location anyway.

Location strings are freeform, which is why the token list below was built
by reading all 194 distinct values across eleven boards rather than
guessed. Two details came out of that:

  - Multi-city postings are common and genuinely India-eligible. Squarepoint
    advertises "London, Montreal, Bangalore" for one requisition, and
    Bangalore is a real option on it, so a substring match is right here.

  - "india" must match as a word, not a substring, or Indianapolis and
    Indiana quietly become Indian cities.

Descriptions arrive as HTML that has been escaped a second time - the
literal characters `&lt;p&gt;` rather than `<p>`. Unescaping has to happen
before the tags are stripped, or every tag survives into the text the
experience parser reads.
"""

from __future__ import annotations

import logging
import re
from html import unescape
from typing import Any, Dict, List, Optional

from src.http import get_json
from src.models import CompanyConfig, Job
from src.sources.base import BaseSource

logger = logging.getLogger(__name__)

API = "https://boards-api.greenhouse.io/v1/boards"

# Every way the eleven boards we watch spell an Indian location, taken from
# the 194 distinct strings they actually publish. Cities first, then states,
# because plenty of postings name only one or the other.
INDIA_TOKENS = (
    "india",
    "bangalore", "bengaluru", "hyderabad", "gurugram", "gurgaon",
    "mumbai", "pune", "chennai", "noida", "delhi", "kolkata",
    "ahmedabad", "jaipur", "kochi", "mysuru", "mysore", "coimbatore",
    "thiruvananthapuram", "visakhapatnam", "vizag", "indore", "nagpur",
    "chandigarh", "bhubaneswar", "gandhinagar", "gift city",
    "karnataka", "telangana", "maharashtra", "tamil nadu", "haryana",
    "uttar pradesh", "gujarat", "kerala", "west bengal", "rajasthan",
    "andhra pradesh", "madhya pradesh", "punjab", "odisha",
)

# A named set spares every config repeating forty tokens. Anything else in
# `filters.location` is matched as a single token, so a one-city company
# can still just say "location: Mumbai".
_LOCATION_SETS: Dict[str, tuple] = {"india": INDIA_TOKENS}


class GreenhouseSource(BaseSource):
    def __init__(self, config: CompanyConfig):
        super().__init__(config)
        self.board = str(config.extra.get("board") or "").strip()
        if not self.board:
            raise ValueError(
                f"{config.name}: greenhouse adapter needs a 'board' slug "
                f"(the name in boards-api.greenhouse.io/v1/boards/<board>/jobs)"
            )
        self.listing = f"{API}/{self.board}/jobs"
        self._tokens = self._location_tokens()

    def _location_tokens(self) -> List[re.Pattern]:
        raw = self.config.filters.get("location")
        if not raw:
            return []
        values = raw if isinstance(raw, list) else [raw]
        tokens: List[str] = []
        for value in values:
            tokens.extend(_LOCATION_SETS.get(str(value).strip().lower(), (str(value),)))
        # Word boundaries, so "india" does not swallow Indianapolis.
        return [re.compile(rf"\b{re.escape(t.lower())}\b") for t in tokens]

    def _headers(self) -> Dict[str, str]:
        return {"Accept": "application/json"}

    def _in_scope(self, location: str) -> bool:
        if not self._tokens:
            return True
        low = location.lower()
        return any(p.search(low) for p in self._tokens)

    def fetch(self) -> List[Job]:
        data = get_json(self.listing, None, self._headers())
        listed = (data or {}).get("jobs") or []

        total = ((data or {}).get("meta") or {}).get("total")
        if total is not None and int(total) != len(listed):
            # Greenhouse has never paginated for us. If that changes this is
            # the only warning we would get before jobs started disappearing.
            logger.warning(
                "%s: board reports %s jobs but returned %d - the API may have "
                "started paginating", self.name, total, len(listed),
            )

        jobs: List[Job] = []
        seen: set = set()
        for item in listed:
            job = self._to_job(item)
            if job and job.job_id not in seen:
                seen.add(job.job_id)
                jobs.append(job)
        return jobs

    def _to_job(self, item: Dict[str, Any]) -> Optional[Job]:
        title = str(item.get("title") or "").strip()
        job_id = str(item.get("id") or "").strip()
        if not title or not job_id:
            return None

        location = str((item.get("location") or {}).get("name") or "").strip()
        if not self._in_scope(location):
            return None

        url = str(item.get("absolute_url") or f"{self.listing}/{job_id}")

        return Job(
            company=self.name,
            job_id=job_id,
            title=title,
            apply_url=url,
            job_url=url,
            location=location,
            city=location.split(",")[0].strip(),
            country=_country_of(location),
            posted_date=_date_of(item.get("first_published")),
            # The cheap listing carries no description at all, so a job with
            # no enrich() behind it would be judged on nothing. That is why
            # fetch_details defaults to true for this adapter.
            description="",
            source="greenhouse",
            external_ref=job_id,
        )

    def enrich(self, job: Job) -> Job:
        """Load one job's description. Called only for jobs we have not seen."""
        if not self.config.fetch_details or not job.external_ref:
            return job
        try:
            data = get_json(
                f"{self.listing}/{job.external_ref}", None, self._headers()
            )
        except Exception as exc:
            logger.warning(
                "%s: could not load JD for %s (%s): %s",
                self.name, job.title, job.job_id, exc,
            )
            return job

        full = _to_text(str((data or {}).get("content") or ""))
        if len(full) < 200:
            logger.debug("%s: no usable JD for %s", self.name, job.job_id)
            return job

        job.description = full
        job.detail_fetched = True
        departments = [
            str(d.get("name") or "").strip()
            for d in ((data or {}).get("departments") or [])
        ]
        if departments:
            # Boards often number these ("2. Core Engineering"); the prefix is
            # display ordering, not part of the name.
            job.department = re.sub(r"^\s*\d+[.)]\s*", "", departments[0])
        return job


def _to_text(text: str) -> str:
    """Flatten a Greenhouse description to plain text.

    The content field is HTML that has been escaped again on the way out, so
    it arrives as `&lt;p&gt;Text&lt;/p&gt;`. Unescaping first turns that back
    into real markup; stripping it then leaves clean text, and a second
    unescape resolves the entities that were inside the markup (&rsquo; and
    friends). Running it in the other order leaves every tag in place.
    """
    if not text:
        return ""
    if "&lt;" in text and "<" not in text:
        text = unescape(text)
    text = re.sub(r"(?i)<\s*br\s*/?\s*>", "\n", text)
    text = re.sub(r"(?i)</\s*(p|div|li|h[1-6]|tr)\s*>", "\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = unescape(text)
    text = text.replace("\xa0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n\s*\n+", "\n\n", text)
    return text.strip()


def _date_of(stamp: Any) -> str:
    """first_published is ISO-8601 with an offset; we only want the date."""
    if not stamp:
        return ""
    return str(stamp)[:10]


def _country_of(location: str) -> str:
    return location.rsplit(",", 1)[-1].strip() if "," in location else ""
