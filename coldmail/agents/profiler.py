"""Profiler (LLM): a short, factual brief on the PI so the email can be specific and correctly addressed."""

from __future__ import annotations

import logging

from .. import geo
from ..llm import ChatClient, LLMConfigError, LLMError
from ..models import Candidate
from ..sources import OpenAlex

log = logging.getLogger("coldmail.profiler")

SYSTEM = """You prepare a short brief about a researcher so a student can write them a specific, respectful
internship email. Use only the information provided. Do not guess facts. Reply with a JSON object only.
Refer to the student as "the student" or by name; never use he, she, his or her for the student.

Return:
{
  "salutation": "Professor" if the evidence shows any professor title or the person leads a university group, otherwise "Dr.",
  "greeting_name": the family name to use after the salutation, correctly capitalised with particles (e.g. "van der Berg", "Garcia Lopez"),
  "position": their position if stated, else "unknown",
  "lab_focus": one plain sentence on what the group works on now,
  "recent_threads": 2 or 3 short phrases naming current research directions, taken from the recent titles and homepage,
  "openings": what the page says about interns, students or open positions, or "not mentioned",
  "do_not_contact": true only if the page clearly asks people not to email about internships or positions,
  "personal_angle": one concrete, factual link between the student's background and this group's work, using only the student profile,
  "notes_for_writer": one or two short sentences on anything that would make the email more relevant, or anything to avoid
}"""


class Profiler:
    def __init__(self, llm: ChatClient, openalex: OpenAlex, profile: str):
        self.llm = llm
        self.oa = openalex
        self.profile = profile

    def run(self, cand: Candidate) -> dict:
        pi = cand.pi
        recent = self.oa.recent_works(pi.openalex_id, 6) if pi.openalex_id else []
        recent_lines = "\n".join(f"- {w['date']}: {w['title']}" for w in recent) or "- (none found)"
        homepage = cand.contact.homepage_text[:4500] if cand.contact and cand.contact.homepage_text else "(no homepage found)"
        country = geo.country_name(pi.country_code) or "unknown"
        user = f"""RESEARCHER
Name: {pi.name}
Institution: {pi.institution.name} ({country}), institution type: {pi.institution.type or 'unknown'}
h-index: {pi.h_index}, works: {pi.works_count}
Recent publications:
{recent_lines}

HOMEPAGE TEXT (may be partial or noisy)
{homepage}

PAPER THE STUDENT WILL MENTION
{cand.paper.title} ({cand.paper.publication_date})

STUDENT PROFILE
{self.profile}

Return the JSON object."""
        fallback_salutation = "Professor" if (pi.institution.type or "education") == "education" else "Dr."
        try:
            brief = self.llm.chat_json(SYSTEM, user, max_tokens=2000)
        except LLMConfigError:
            raise
        except LLMError as err:
            log.debug("profiler failed for %s: %s", pi.name, err)
            brief = {}
        brief.setdefault("salutation", fallback_salutation)
        if brief.get("salutation") not in ("Professor", "Dr."):
            brief["salutation"] = fallback_salutation
        if not str(brief.get("greeting_name") or "").strip():
            brief["greeting_name"] = pi.name.split()[-1]
        brief["recent_titles"] = [w["title"] for w in recent]
        brief["do_not_contact"] = bool(brief.get("do_not_contact") is True)
        return brief
