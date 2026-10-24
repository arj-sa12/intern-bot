"""Writer (LLM): the personalised email, in the student's own plain voice.

Each email gets a randomly picked opening, question and closing style, plus the sentences already
used in this run's other emails, so a batch of drafts does not read like one template.
"""

from __future__ import annotations

import logging
import random

from .. import geo
from ..llm import ChatClient, LLMConfigError, LLMError
from ..models import Candidate
from ..style import BANNED_PHRASES

log = logging.getLogger("coldmail.writer")

VOICE = """How the email must sound:
- Like the student wrote it in ten minutes right after reading the abstract: plain, direct, polite and a little informal. Not a cover letter.
- Short sentences and everyday words. Contractions are fine (I'm, I've, I'd, don't, it's).
- Talk about the paper the way a person would: one or two plain sentences in your own words. Refer to it by a short description ("your paper on cross-slice OCT segmentation"), never by its full title and never in quotation marks.
- Describe the student's own work in your own words with one concrete detail. Never copy phrases from the profile or CV word for word.
- One clear, modest idea of what the student would like to work on in the group. Do not list several options.
- The ask is one or two plain sentences. Mention funding at most once, lightly.
- Professional: no slang, no jokes, no emojis."""

AVOID = """Never do these (they make an email read as AI-written or templated):
- Opening with "I'm a third-year B.Tech Engineering Physics student at IIT Delhi" word for word. Say who the student is in your own words, differently each time.
- Summarising the abstract sentence by sentence, or quoting the paper's title.
- Reviewer-style questions such as "How sensitive was X to Y?", "How did you assess...?", "How do you check...?". If you ask anything, ask like a curious student ("I was wondering whether...").
- Stock lines such as "I could help with...", "might funding be possible", "If funding isn't available, I can apply to external fellowships or host programmes", "Thank you for considering my request", "drawing on my experience", "I believe", "I am confident", "this aligns with".
- Flattery or praise adjectives, lists of three, perfectly parallel paragraphs, semicolons, em or en dashes, " - " used as a dash, exclamation marks, bullet points, bold or headings.
- Any mention of grades, CGPA, weak subjects, courses not taken, lack of publications or experience, or an apology.
- Banned words and phrases: """ + "; ".join(BANNED_PHRASES)

FACTS = """Facts:
- Use only facts from the STUDENT PROFILE. Never invent skills, results, courses, dates or experience; numbers must match exactly.
- Everything said about the paper must be supported by the ABSTRACT. Do not claim to have read more than the title and abstract."""

EXAMPLES = """Two example bodies showing the TONE wanted. They are about made-up students and papers: do not reuse their facts or wording. (The greeting and sign-off are added separately.)

Example body 1:
I came across your paper on estimating soil moisture from Sentinel-1 radar while looking for groups that mix physics with machine learning. Using the radar scattering model as a constraint on the network, instead of learning everything from data, is what made me want to read more.

I'm in my third year of electrical engineering, and over the last year I've built crop classification models from satellite images, so this kind of data is familiar to me. I'd like to spend a summer on a problem like yours, where the physics actually shapes the model.

Would you be able to take a summer intern between June and August next year? Even a small piece of the project would be great. My CV is attached.

Thank you for your time.

Example body 2:
I'm a second-year physics student, and for the past few months I've been writing image processing code for our department's microscopy lab. That's how I found your recent work on self-supervised denoising for cryo-EM. It needs no clean reference images, which is exactly the problem we kept running into. I was wondering whether the same idea holds up at the very low doses you mention.

I'd really like to work on this kind of method properly, and I'm free next summer from June to August. Is there any chance your group could host a student for that time? I've attached my CV, and I'm happy to look for my own funding if that makes it easier."""

OPENINGS = [
    "Start with the paper: how the student came across it and the one thing in it that made them read on. Say who the student is in the next sentence.",
    "Start with who the student is in a few words and what they have been working on, then say how that led to this paper.",
    "Start with a short, direct reason for writing (the student wants to work on this kind of problem this summer), then the paper.",
]
QUESTIONS = [
    "Do not ask any question about the paper.",
    "Do not ask any question about the paper.",
    "You may ask one short question about the paper if it comes naturally, phrased like a curious student (\"I was wondering whether...\"), never like a reviewer.",
]
ASKS = [
    "Ask directly whether they could take the student as a summer intern, and ask plainly whether there is any funding for summer students (if not, the student can look for outside funding).",
    "Ask whether there might be room in the group for a summer student, and say the student would need some funding support but is also happy to apply for outside funding.",
    "Ask if they would consider the student for a summer research internship, and whether a stipend might be possible.",
]
CLOSINGS = [
    "End with a short thank-you line.",
    "End right after the ask, with no extra closing line.",
    "End with one short line saying the student is happy to share more details.",
]

SYSTEM = """You write a short cold email from a student to a researcher, asking about a summer research internship.
Reply with a JSON object only.

{voice}

{avoid}

{facts}

{examples}

For THIS email:
- {opening}
- {question}
- {closing}
- Length: about {target_words} words in the body ({min_words} to {max_words}), usually 3 short paragraphs.
- The ask: an internship from {availability}. {ask} {funding_hint} Say the CV is attached, in your own words.
- Do not write the greeting line, the sign-off or the signature; they are added separately.
- Subject: 4 to 9 plain words, the way a person writes a subject line, naming the topic. Do not start it with "Summer 2027 internship on".

Do not reuse or closely imitate these lines from the student's other emails today:
{avoid_lines}

If the abstract gives you nothing concrete and honest to say, return {{"skip": true, "reason": "..."}} instead.
Otherwise return:
{{"subject": "...", "body": "...", "hook_used": "the paper detail you referred to", "facts_used": ["student facts you used"]}}"""


def funding_hint(country_code: str) -> str:
    if (country_code or "").upper() == "FR":
        return ("As the outside funding, name the France Excellence Charpak scholarship, which needs an invitation "
                "letter from the host lab.")
    return ""


def pick_style(rng: random.Random | None = None) -> dict:
    rng = rng or random
    return {"opening": rng.choice(OPENINGS), "question": rng.choice(QUESTIONS), "ask": rng.choice(ASKS),
            "closing": rng.choice(CLOSINGS)}


def format_avoid_lines(lines: list[str]) -> str:
    return "\n".join(f"- {line}" for line in lines[-15:]) or "- (none yet)"


class Writer:
    def __init__(self, llm: ChatClient, profile: str, cfg):
        self.llm = llm
        self.profile = profile
        self.cfg = cfg

    def system_prompt(self, cand: Candidate, style: dict, avoid_lines: list[str]) -> str:
        lo, hi = self.cfg.email_min_words, self.cfg.email_max_words
        return SYSTEM.format(
            voice=VOICE, avoid=AVOID, facts=FACTS, examples=EXAMPLES,
            opening=style["opening"], question=style["question"], ask=style["ask"], closing=style["closing"],
            target_words=random.randint(lo + (hi - lo) // 4, hi - (hi - lo) // 4), min_words=lo, max_words=hi,
            availability=self.cfg.availability, funding_hint=funding_hint(cand.pi.country_code),
            avoid_lines=format_avoid_lines(avoid_lines),
        )

    def write(self, cand: Candidate, style: dict, avoid_lines: list[str]) -> dict:
        p, pi, s, b = cand.paper, cand.pi, cand.screen, cand.profile
        country = geo.country_name(pi.country_code) or "unknown"
        recent = "; ".join(b.get("recent_titles", [])[:4]) or "unknown"
        user = f"""STUDENT PROFILE
{self.profile}

PAPER
Title (do not quote it in the email): {p.title}
Venue: {p.venue or 'unknown'}   Published: {p.publication_date}
Abstract: {p.abstract[:3500]}

SCREENING NOTES
A concrete detail from the abstract: {s.get('hook_quote') or '(pick one yourself from the abstract)'}
What the student could realistically work on: {s.get('contribution') or '(decide from the abstract)'}
Most relevant student facts: {'; '.join(s.get('profile_facts') or []) or '(choose from the profile)'}

RESEARCHER
Name: {pi.name} ({b.get('salutation', 'Professor')} {b.get('greeting_name', pi.name.split()[-1])})
Institution: {pi.institution.name}, {country}
Current focus: {b.get('lab_focus', 'unknown')}
Recent directions: {', '.join(b.get('recent_threads') or []) or 'unknown'}
Recent paper titles: {recent}
Openings mentioned: {b.get('openings', 'not mentioned')}
Personal angle: {b.get('personal_angle', '')}
Notes: {b.get('notes_for_writer', '')}

Write the email and return the JSON object."""
        try:
            return self.llm.chat_json(self.system_prompt(cand, style, avoid_lines), user, max_tokens=4000)
        except LLMConfigError:
            raise
        except LLMError as err:
            return {"skip": True, "reason": f"writer failed: {err}"}
