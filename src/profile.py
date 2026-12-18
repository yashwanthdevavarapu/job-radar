"""The candidate profile - the single source of truth for every decision."""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Dict, List

import yaml

ROOT = Path(__file__).resolve().parent.parent


def _norm(title: str) -> str:
    """Lowercase, and collapse runs of whitespace to one space.

    Both role lists are substring matches, so a stray double space is enough
    to hide a job: WorldQuant posts "Data  Scientist" with two, which never
    matched the "data scientist" we were looking for. Normalising costs
    nothing and removes a whole class of silent miss.
    """
    return re.sub(r"\s+", " ", (title or "").lower()).strip()


@dataclass
class Profile:
    years: float = 0.0
    tolerance: float = 0.0
    countries: List[str] = field(default_factory=list)
    preferred_locations: List[str] = field(default_factory=list)
    allow_any_location: bool = False
    want_roles: List[str] = field(default_factory=list)
    avoid_roles: List[str] = field(default_factory=list)
    skills: List[str] = field(default_factory=list)

    @property
    def max_years(self) -> float:
        """The highest stated minimum we will still call APPLY."""
        return self.years + self.tolerance

    def wants_title(self, title: str) -> bool:
        if not self.want_roles:
            return True
        t = _norm(title)
        return any(w.lower() in t for w in self.want_roles)

    def avoids_title(self, title: str) -> str:
        """Return the matching avoid-term, or '' if the title is fine."""
        t = _norm(title)
        for a in self.avoid_roles:
            a_low = a.lower()
            if re.search(rf"\b{re.escape(a_low)}\b", t):
                return a
        return ""

    def for_company(self, overrides: Dict[str, Any] | None) -> "Profile":
        """A copy of this profile with a company's role overrides applied.

        The want-list is a whitelist tuned to one employer's vocabulary, and
        it does not travel. Cisco calls an early-career job "Software
        Engineer"; Qualcomm calls the same thing "Engineer" or "Associate
        Engineer", so Cisco's list silently discards exactly the roles we
        are looking for. A company can therefore set its own list, or set
        `want: []` to drop the title whitelist entirely and let the
        experience parser decide - which is the honest default wherever the
        ATS offers no early-career filter of its own.

        The avoid-list is not overridden by default: it exists to exclude
        whole professions, and that is not employer-specific.
        """
        if not overrides:
            return self
        clone = replace(self)
        if "want" in overrides:
            clone.want_roles = list(overrides.get("want") or [])
        if "avoid" in overrides:
            clone.avoid_roles = list(overrides.get("avoid") or [])
        return clone

    def location_ok(self, job_location: str, job_country: str) -> bool:
        """Is this job somewhere you would take it?

        Matched on word boundaries, not bare substrings: "India" inside
        "Indianapolis, Indiana, United States" made an American job look
        like an Indian one. The adapters filter first, so nothing was
        slipping through today, but this is the gate that has to catch it
        when one of them is wrong.
        """
        if self.allow_any_location:
            return True
        blob = _norm(f"{job_location} {job_country}")
        wanted = list(self.countries) + list(self.preferred_locations)
        if not wanted:
            return True
        return any(re.search(rf"\b{re.escape(w.lower())}\b", blob) for w in wanted)


def load_profile(path: Path | str | None = None) -> Profile:
    p = Path(path) if path else ROOT / "config" / "profile.yaml"
    if not p.exists():
        raise FileNotFoundError(
            f"No profile at {p}. Copy config/profile.yaml from the repo and edit it."
        )
    data: Dict[str, Any] = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    exp = data.get("experience") or {}
    loc = data.get("locations") or {}
    roles = data.get("roles") or {}
    return Profile(
        years=float(exp.get("years", 0) or 0),
        tolerance=float(exp.get("tolerance", 0) or 0),
        countries=list(loc.get("countries") or []),
        preferred_locations=list(loc.get("preferred") or []),
        allow_any_location=bool(loc.get("allow_any", False)),
        want_roles=list(roles.get("want") or []),
        avoid_roles=list(roles.get("avoid") or []),
        skills=list(data.get("skills") or []),
    )
