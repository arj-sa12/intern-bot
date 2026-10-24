"""Editor (LLM + rules): fact-check, make it sound like the student, enforce the format.
Loops until the rule checks pass or the round limit is reached."""

from __future__ import annotations

import logging

from .. import style
from ..llm import ChatClient, LLMConfigError, LLMError
from ..models import Candidate
from .writer import AVOID, FACTS, VOICE, format_avoid_lines

log = logging.getLogger("coldmail.editor")

SYSTEM = """You are the final editor of a student's cold email to a researcher about a summer research internship.
Your job is to make it accurate, professional and natural, so a professor reading it believes the student wrote it themselves.
Reply with a JSON object only.

Read it as the professor would. Then:
1. Accuracy. Every statement about the paper must be supported by the ABSTRACT, and every statement about the student by the
   STUDENT PROFILE. Remove or correct anything unsupported. Never add new facts.
2. Human voice. Rewrite any sentence that sounds templated, like a summary of the abstract, like a resume line, or like AI,
   using plain words the student would actually use. Keep sentences that already sound natural. Keep it short.
3. Variety. If a sentence matches or closely imitates one of the lines from the student's other emails (listed below), rewrite it.
4. No weak points, no flattery, no apologies.
5. Required content: a short reference to the paper with one concrete detail, one or two relevant things the student has done,
   what the student would like to work on, the dates ({availability}), a polite ask about hosting (funding mentioned at most once),
   and that the CV is attached.
6. Format: plain text, {min_words} to {max_words} words in the body, 2 to 4 short paragraphs separated by blank lines,
   no greeting line, no sign-off, no signature. Subject: 4 to 9 plain words naming the topic.

{voice}

{avoid}

{facts}

Lines from the student's other emails today (do not repeat or imitate them):
{avoid_lines}

Return:
{{"approved": true or false, "changes": ["what you changed"], "subject": "final subject", "body": "final body"}}
"subject" and "body" are the final versions (unchanged if already fine).
Set "approved" to false only if the email cannot be made accurate without inventing facts."""


class Editor:
    def __init__(self, llm: ChatClient, profile: str, cfg):
        self.llm = llm
        self.profile = profile
        self.cfg = cfg

    def _lint(self, cand: Candidate, subject: str, body: str, other_lines: list[str]):
        return style.lint(subject, body, min_words=self.cfg.email_min_words, max_words=self.cfg.email_max_words,
                          availability=self.cfg.availability, paper_title=cand.paper.title,
                          mention_cv=self.cfg.attach_cv, profile_text=self.profile, other_lines=other_lines)

    def system_prompt(self, other_lines: list[str]) -> str:
        return SYSTEM.format(availability=self.cfg.availability, min_words=self.cfg.email_min_words,
                             max_words=self.cfg.email_max_words, voice=VOICE, avoid=AVOID, facts=FACTS,
                             avoid_lines=format_avoid_lines(other_lines))

    def system_prompt_for(self, cand: Candidate, other_lines: list[str]) -> str:
        """The prompt for one email; a campaign bot adds facts that hold only for this professor (a funding route)."""
        return self.system_prompt(other_lines)

    def review(self, cand: Candidate, subject: str, body: str, other_lines: list[str]) -> tuple[bool, str, str, list[str]]:
        """Returns (ok, subject, body, notes)."""
        subject = style.sanitize(subject)
        body = style.sanitize(style.strip_greeting_and_signoff(body, self.cfg.sender_name))
        system = self.system_prompt_for(cand, other_lines)
        hard, soft = self._lint(cand, subject, body, other_lines)
        for round_no in range(self.cfg.editor_max_rounds):
            problems = hard + soft
            user = f"""STUDENT PROFILE
{self.profile}

ABSTRACT OF THE PAPER ({cand.paper.title})
{cand.paper.abstract[:3500]}

RESEARCHER: {cand.pi.name}, {cand.pi.institution.name}

PROBLEMS FOUND BY THE AUTOMATIC CHECKER (fix all of them)
{chr(10).join('- ' + p for p in problems) if problems else '- none found; still check accuracy and voice'}

DRAFT SUBJECT
{subject}

DRAFT BODY
{body}

Return the JSON object."""
            try:
                result = self.llm.chat_json(system, user, max_tokens=4000)
            except LLMConfigError:
                raise
            except LLMError as err:
                if round_no == 0 and not hard:
                    return True, subject, body, soft + [f"editor unavailable: {err}"]
                return False, subject, body, [f"editor failed: {err}"]
            if result.get("approved") is False:
                reasons = [str(c) for c in (result.get("changes") or [])][:3] or ["could not make it accurate"]
                return False, subject, body, ["editor rejected it: " + "; ".join(reasons)]
            subject = style.sanitize(str(result.get("subject") or subject))
            body = style.sanitize(style.strip_greeting_and_signoff(str(result.get("body") or body), self.cfg.sender_name))
            hard, soft = self._lint(cand, subject, body, other_lines)
            if not hard:
                return True, subject, body, soft
        return (not hard), subject, body, hard + soft
