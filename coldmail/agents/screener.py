"""Screener (LLM): is this research group a realistic, level-appropriate fit for the student?"""

from __future__ import annotations

import logging

from .. import geo
from ..config import DIFFICULTY_ORDER
from ..llm import ChatClient, LLMConfigError, LLMError
from ..models import Candidate
from ..textutil import normalise_for_match

log = logging.getLogger("coldmail.screener")

SYSTEM = """You screen recent research papers for a student who wants a paid summer research internship abroad.
For each paper, decide whether the research group behind it is a realistic and good match for THIS student,
at the student's current level. Be strict and honest. Reply with a JSON object only.
Refer to the student as "the student" or by name; never use he, she, his or her.

What counts as a good match:
- Applied, experimental or computational work where the student's real skills (from the profile) could
  produce something useful within 8 to 10 weeks: deep learning for images and video, segmentation and
  classification, PyTorch pipelines, medical/OCT image data, optics and photonics coursework, signals and
  systems, data and software engineering, solar and energy data.
- The student prefers building and testing things over long theoretical derivations.

What counts as a poor match:
- Mainly theoretical or derivation-heavy work (analytic theory, proofs, heavy many-body or field theory).
- Work needing skills the student clearly lacks: wet-lab biology or chemistry, clinical trials, animal
  studies, cleanroom fabrication from scratch, graduate-level theory.
- Topics far from the profile, consortium-scale projects, reviews or position papers.

Difficulty for this student:
- "easy": the student could start contributing in the first week.
- "medium": needs two or three weeks of reading or ramp-up first.
- "hard": needs graduate-level background or skills the student does not have.

Fields to return:
{
  "fit_score": integer 1-10 (8+ only when the match is clear and specific),
  "difficulty": "easy" | "medium" | "hard",
  "research_type": "applied" | "experimental" | "computational" | "theoretical" | "mixed",
  "reason": one or two sentences,
  "hook_quote": 8 to 25 consecutive words copied EXACTLY from the abstract that state the paper's concrete method, data or finding,
  "contribution": one concrete, modest task the student could realistically do in this group, grounded in the abstract,
  "profile_facts": 1 to 3 short facts copied from the student profile that are most relevant to this paper,
  "topic_tag": one of medical-imaging, computer-vision, computational-imaging, optics-photonics, signal-electronics, solar-energy, materials, ml-systems, other
}"""


def build_user_prompt(profile: str, cand: Candidate) -> str:
    p, pi = cand.paper, cand.pi
    country = geo.country_name(pi.country_code) or pi.country_code or "unknown"
    return f"""STUDENT PROFILE
{profile}

PAPER
Title: {p.title}
Venue: {p.venue or 'unknown'}   Published: {p.publication_date}
Group leader: {pi.name}, {pi.institution.name} ({country}); h-index {pi.h_index}, {pi.works_count} works
Abstract: {p.abstract[:3500]}

Return the JSON object."""


class Screener:
    def __init__(self, llm: ChatClient, profile: str, cfg):
        self.llm = llm
        self.profile = profile
        self.cfg = cfg

    def screen(self, cand: Candidate) -> Candidate:
        try:
            result = self.llm.chat_json(SYSTEM, build_user_prompt(self.profile, cand), max_tokens=2500)
        except LLMConfigError:
            raise
        except LLMError as err:
            cand.status, cand.note = "error", f"screening failed: {err}"
            return cand
        try:
            fit = int(result.get("fit_score") or 0)
        except (TypeError, ValueError):
            fit = 0
        difficulty = str(result.get("difficulty") or "hard").lower().strip()
        research_type = str(result.get("research_type") or "").lower()
        hook = str(result.get("hook_quote") or "").strip().strip('"')
        if hook and normalise_for_match(hook) not in normalise_for_match(cand.paper.abstract):
            hook = ""  # not a real quote; the writer works from the abstract instead
        cand.screen = {
            "fit_score": fit,
            "difficulty": difficulty if difficulty in DIFFICULTY_ORDER else "hard",
            "research_type": research_type,
            "reason": str(result.get("reason") or "")[:400],
            "hook_quote": hook,
            "contribution": str(result.get("contribution") or "")[:300],
            "profile_facts": [str(f)[:200] for f in (result.get("profile_facts") or [])][:3],
            "topic_tag": str(result.get("topic_tag") or cand.paper.topic_tag),
        }
        too_hard = DIFFICULTY_ORDER[cand.screen["difficulty"]] > DIFFICULTY_ORDER[self.cfg.max_difficulty]
        if fit < self.cfg.min_fit_score:
            cand.status, cand.note = "rejected", f"fit {fit}/10: {cand.screen['reason']}"
        elif too_hard:
            cand.status, cand.note = "rejected", f"too hard: {cand.screen['reason']}"
        elif research_type == "theoretical":
            cand.status, cand.note = "rejected", "mainly theoretical"
        else:
            cand.status = "fit"
        return cand
